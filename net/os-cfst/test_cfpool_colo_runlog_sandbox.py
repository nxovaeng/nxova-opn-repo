#!/usr/bin/env python3
"""Sandbox tests: cfpool source, COLO stage, per-round logs.
Run from the plugin dir (net/os-cfst). No network, no box paths.
"""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "src", "opnsense", "scripts", "OPNsense", "Cfst")
sys.path.insert(0, SCRIPTS)
os.chdir(SCRIPTS)
TMP = tempfile.mkdtemp(prefix="cfst-cfpool-test-")
print("tmp:", TMP)

import colo_probe
import resolve_candidates as rc
import run_cfst
import runlog

# Full rounds only (latency-only mode removed in 1.5.0): stub the
# speed station pre-flight + probe so tests never touch network.
run_cfst.check_test_url = lambda url, timeout=10: (True, "")
run_cfst.speed_probe.probe_one = lambda ip, url, host, port, mt, ct: {
    "time": 1.0, "size": 52428800.0, "speed": 5.0, "code": "200",
    "err": ""}

# ---------- 1. pool URL validation ----------
for bad in ("ftp://x.example/p.txt", "https://x.example/p txt",
            "https://user:pw@x.example/p.txt",
            "https://x.example/p.txt#frag", "https://x.example/$(id)",
            "https://", "-oProxyCommand=id", ""):
    assert rc.pool_url_error(bad), bad
assert rc.pool_url_error("", allow_empty=True) is None
assert rc.pool_url_error("https://cfpool.nxova.de5.net/pool/ipv4.txt") is None
assert rc.pool_url_error("http://127.0.0.1:8080/p.txt") is None
print("1 URL validation OK")

# ---------- 2. cfpool primary/fallback order ----------
attempts = []
def fake_fetch(url, timeout=4.0, proxy_url=None):
    attempts.append(url)
    if "primary" in url:
        return None
    return "# cfst-ip-pool count=3\n104.16.0.10\n104.16.0.11\n104.16.0.10\n"
orig_fetch = rc._fetch_list_text
rc._fetch_list_text = fake_fetch
try:
    ips, tags = rc.fetch_cfpool_ips(
        primary="https://primary.example/p.txt",
        fallback="https://fallback.example/p.txt")
    assert ips == ["104.16.0.10", "104.16.0.11"], ips
    assert attempts == ["https://primary.example/p.txt",
                        "https://fallback.example/p.txt"], attempts
    # primary success: fallback never touched
    attempts.clear()
    rc._fetch_list_text = lambda url, timeout=4.0, proxy_url=None: (
        attempts.append(url), "104.16.0.20\n")[1]
    ips, _ = rc.fetch_cfpool_ips(
        primary="https://primary.example/p.txt",
        fallback="https://fallback.example/p.txt")
    assert ips == ["104.16.0.20"] and len(attempts) == 1, attempts
    # both down: empty, no crash
    rc._fetch_list_text = lambda url, timeout=4.0, proxy_url=None: None
    ips, _ = rc.fetch_cfpool_ips(
        primary="https://primary.example/p.txt",
        fallback="https://fallback.example/p.txt")
    assert ips == []
    # empty fallback = no fallback attempt
    attempts.clear()
    rc._fetch_list_text = fake_fetch
    ips, _ = rc.fetch_cfpool_ips(
        primary="https://primary.example/p.txt", fallback="")
    assert ips == [] and len(attempts) == 1, attempts
finally:
    rc._fetch_list_text = orig_fetch
print("2 cfpool primary/fallback OK")

# ---------- 3. COLO filter parsing + trace URL derivation ----------
codes, err = colo_probe.parse_colo_filter("nrt, SIN nrt")
assert codes == ["NRT", "SIN"] and err is None, codes
assert colo_probe.parse_colo_filter("")[0] == []
for bad in ("NR", "NRT1", "N-T", "NRT;SIN"):
    assert colo_probe.parse_colo_filter(bad)[1], bad
url, err = colo_probe.derive_trace_url(
    {"test_url": "https://jp-speed.example.com/speedtest/50mb.bin"},
    [{"test_url": "https://sg-speed.example.com/x.bin"}])
assert url == "https://sg-speed.example.com/cdn-cgi/trace", url
url, err = colo_probe.derive_trace_url({"cf_zone_name": "example.com"}, [])
assert url == "https://example.com/cdn-cgi/trace", url
url, err = colo_probe.derive_trace_url({}, [])
assert url == "" and err
url, err = colo_probe.derive_trace_url(
    {"colo_trace_url": "https://cfpool.nxova.de5.net/pool/ipv4.txt"}, [])
assert url == "" and err, (url, err)
print("3 colo parse/derive OK")

# ---------- 4. trace body / 1034 / filter application ----------
assert colo_probe.parse_trace_body("fl=1\ncolo=NRT\nloc=JP\n") == "NRT"
assert colo_probe.parse_trace_body("error code: 1034\n") == ""
rows = [{"ip": "104.16.0.10"}, {"ip": "104.16.0.11"},
        {"ip": "104.16.0.12"}, {"ip": "104.16.0.13"}]
results = {
    "104.16.0.10": {"ip": "104.16.0.10", "colo": "NRT", "reason": ""},
    "104.16.0.11": {"ip": "104.16.0.11", "colo": "SIN", "reason": ""},
    "104.16.0.12": {"ip": "104.16.0.12", "colo": "", "reason": "error_1034"},
    "104.16.0.13": {"ip": "104.16.0.13", "colo": "", "reason": "timeout"},
}
kept, dist, reasons = colo_probe.apply_colo_filter(rows, results, ["NRT"])
assert [r["ip"] for r in kept] == ["104.16.0.10"], kept
assert dist == {"NRT": 1, "SIN": 1}, dist
assert reasons == {"error_1034": 1, "timeout": 1,
                   "not_in_whitelist": 1}, reasons
kept, dist, reasons = colo_probe.apply_colo_filter(rows, results, [])
assert len(kept) == 4, "no whitelist keeps all (distribution mode)"
print("4 colo filter OK")

# ---------- 5. colo cache ----------
cache_path = os.path.join(TMP, "colo_cache.json")
colo_probe.save_colo_cache(cache_path, "h.example.com",
                           [{"ip": "104.16.0.10", "colo": "NRT"},
                            {"ip": "104.16.0.11", "colo": ""}], 3600)
got = colo_probe.load_colo_cache(cache_path, "h.example.com", 3600)
assert got == {"104.16.0.10": "NRT"}, got
assert colo_probe.load_colo_cache(cache_path, "other.example.com", 3600) == {}
print("5 colo cache OK")

# ---------- 6. run_id / retention ----------
logs_dir = os.path.join(TMP, "logs")
os.makedirs(logs_dir)
now = time.mktime((2026, 12, 15, 1, 2, 3, 0, 0, -1))
rid = runlog.make_run_id("latency", "manual", logs_dir, now=now)
assert rid == "20261215-010203-latency-manual", rid
open(os.path.join(logs_dir, rid + ".log"), "w").write("x\n")
rid2 = runlog.make_run_id("latency", "manual", logs_dir, now=now)
assert rid2 == rid + "-2", rid2
assert runlog.valid_run_id(rid2)
for bad in ("../etc/passwd", "20261215-010203-full-manual.log",
            "20261215-010203-full-shell", ""):
    assert not runlog.valid_run_id(bad), bad
    assert runlog.log_path(logs_dir, bad) is None
for i in range(12):
    name = f"202612{i + 1:02d}-000000-full-cron.log"
    path = os.path.join(logs_dir, name)
    open(path, "w").write("x\n")
    os.utime(path, (1000 + i, 1000 + i))
removed = runlog.prune_logs(logs_dir, keep=10)
left = sorted(os.listdir(logs_dir))
assert len(left) == 10, left
assert "20261201-000000-full-cron.log" not in left
print("6 run_id/prune logs OK, removed", removed)

hist_path = os.path.join(TMP, "history.jsonl")
with open(hist_path, "w") as f:
    f.write(json.dumps({"ts": 1, "group": "legacy-a"}) + "\n")
    f.write(json.dumps({"ts": 2, "group": "legacy-b"}) + "\n")
    for i in range(12):
        for g in ("tokyo", "singapore"):
            f.write(json.dumps(
                {"ts": 100 + i, "run_id": f"202612{i + 1:02d}-000000-full-cron",
                 "group": g}) + "\n")
kept_rounds = runlog.prune_history(hist_path, keep=10)
rows = [json.loads(l) for l in open(hist_path) if l.strip()]
assert kept_rounds == 10 and len(rows) == 20, (kept_rounds, len(rows))
assert all(r.get("run_id") for r in rows), "legacy round pushed out whole"
assert rows[0]["run_id"] == "20261203-000000-full-cron", rows[0]
# under the cap: untouched
assert runlog.prune_history(hist_path, keep=10) == 10
print("6b prune history OK")

# ---------- 7. run_round colo_empty is fail-closed ----------
import tcping as _tcping
async def _fake_probes(ips, *a, **k):
    return [{"ip": ip, "sent": 4, "recv": 4, "loss": 0.0,
             "latency": 10.0} for ip in ips]
_orig_build = run_cfst.resolve_candidates.build_candidates
_orig_probes = _tcping.run_probes
_orig_colo = colo_probe.probe_colos
run_cfst.resolve_candidates.build_candidates = lambda **k: (
    ["104.16.0.10", "104.16.0.11"],
    {"cname": 0, "vps789": 0, "cfpool": 2, "thirdparty": 0, "seed": 0,
     "excluded": 0, "skipped_dot1": 0, "skipped_dot0": 0,
     "isp_tags": {}, "sources": {"104.16.0.10": "cfpool",
                                 "104.16.0.11": "cfpool"}})
_tcping.run_probes = _fake_probes
colo_probe.probe_colos = lambda ips, url, **k: {
    ip: {"ip": ip, "colo": "SIN", "code": "200", "reason": ""}
    for ip in ips}
run_cfst.STATE_DIR = TMP
run_cfst.HISTORY_PATH = os.path.join(TMP, "history2.jsonl")
run_cfst.CACHE_PATH = os.path.join(TMP, "latency_cache.json")
run_cfst.POOL_PATH = os.path.join(TMP, "pool.json")
run_cfst.COLO_CACHE_PATH = os.path.join(TMP, "colo_cache2.json")
try:
    cfg = {"preferred_cnames": "", "colo_filter": "NRT",
           "colo_trace_url": "https://orange.example.com/cdn-cgi/trace",
           "groups": [{"name": "tokyo",
                       "test_url": "https://jp.example.com/x.bin",
                       "record_names": "a.example.com", "isp": "all"}]}
    summary = run_cfst.run_round(cfg, True,
                                 run_id="20261215-010203-full-manual")
finally:
    run_cfst.resolve_candidates.build_candidates = _orig_build
    _tcping.run_probes = _orig_probes
    colo_probe.probe_colos = _orig_colo
assert summary["event"] == "colo_empty" and summary["result"] == "error", summary
hist = [json.loads(l) for l in open(run_cfst.HISTORY_PATH) if l.strip()]
assert hist[-1]["event"] == "colo_empty", hist
assert hist[-1]["run_id"] == "20261215-010203-full-manual"
assert hist[-1]["colo_dist"] == {"SIN": 2} and hist[-1]["colo_kept"] == 0
pool = json.load(open(run_cfst.POOL_PATH))
assert {r["colo"] for r in pool["ips"]} == {"SIN"}, pool
print("7 colo_empty fail-closed OK")

# ---------- 8. per-group colo_filter: inherit / override / empty ----------
# Old config without the group field = inherit (load_groups default).
_old = run_cfst.load_groups({"groups": [
    {"name": "tokyo", "test_url": "https://jp/x.bin",
     "record_names": "a.example.com", "isp": "all"}]})
assert _old[0]["colo_filter"] == "", _old

_IPS = ["104.16.0.10", "104.16.0.11", "104.16.0.12", "104.16.0.13"]
_COLOS = {"104.16.0.10": "NRT", "104.16.0.11": "SIN",
          "104.16.0.12": "LAX", "104.16.0.13": "SIN"}
_probe_calls = []
def _fake_colo(ips, url, **k):
    _probe_calls.append(list(ips))
    return {ip: {"ip": ip, "colo": _COLOS[ip], "code": "200",
                 "reason": ""} for ip in ips}
run_cfst.resolve_candidates.build_candidates = lambda **k: (
    list(_IPS),
    {"cname": 0, "vps789": 0, "cfpool": 4, "thirdparty": 0, "seed": 0,
     "excluded": 0, "skipped_dot1": 0, "skipped_dot0": 0,
     "isp_tags": {}, "sources": {ip: "cfpool" for ip in _IPS}})
_tcping.run_probes = _fake_probes
colo_probe.probe_colos = _fake_colo
run_cfst.HISTORY_PATH = os.path.join(TMP, "history3.jsonl")
run_cfst.CACHE_PATH = os.path.join(TMP, "latency_cache3.json")
def _grp(name, colo=None):
    g = {"name": name, "test_url": f"https://{name}.example.com/x.bin",
         "record_names": f"{name}.example.com", "isp": "all"}
    if colo is not None:
        g["colo_filter"] = colo
    return g
try:
    # global SIN; tokyo overrides NRT, singapore inherits (no field),
    # uswest overrides LAX. Own trace probes once for the round
    # (plus the official precheck probe; union whitelist here
    # covers every colo, so the subset is the full pool).
    cfg = {"preferred_cnames": "", "colo_filter": "SIN",
           "colo_trace_url": "https://orange.example.com/cdn-cgi/trace",
           "groups": [_grp("tokyo", "nrt"), _grp("singapore"),
                      _grp("uswest", "LAX,SJC")]}
    summary = run_cfst.run_round(cfg, True,
                                 run_id="20261215-020000-full-manual")
    assert len(_probe_calls) == 2 and all(len(c) == 4 for c in _probe_calls), _probe_calls
    hist = [json.loads(l) for l in open(run_cfst.HISTORY_PATH) if l.strip()]
    by_group = {r["group"]: r for r in hist}
    assert by_group["tokyo"]["colo_filter"] == "NRT"
    assert by_group["tokyo"]["colo_kept"] == 1
    assert by_group["tokyo"]["best_ip"] == "104.16.0.10"
    assert by_group["tokyo"]["best_colo"] == "NRT"
    assert by_group["singapore"]["colo_filter"] == "SIN", "inherit global"
    assert by_group["singapore"]["colo_kept"] == 2
    assert by_group["uswest"]["colo_filter"] == "LAX,SJC"
    assert by_group["uswest"]["colo_kept"] == 1
    for r in hist:
        assert r["colo_dist"] == {"NRT": 1, "SIN": 2, "LAX": 1}, r
        assert r["event"] == "dry_run_would_update", r
    assert summary["result"] == "ok", summary

    # One group filtered empty (XXX): only it is skipped.
    run_cfst.HISTORY_PATH = os.path.join(TMP, "history4.jsonl")
    cfg = {"preferred_cnames": "", "colo_filter": "",
           "colo_trace_url": "https://orange.example.com/cdn-cgi/trace",
           "groups": [_grp("tokyo", "XXX"), _grp("singapore", "SIN")]}
    summary = run_cfst.run_round(cfg, True,
                                 run_id="20261215-020100-full-manual")
    hist = [json.loads(l) for l in open(run_cfst.HISTORY_PATH) if l.strip()]
    by_group = {r["group"]: r for r in hist}
    assert by_group["tokyo"]["event"] == "colo_empty", by_group["tokyo"]
    assert by_group["tokyo"]["colo_kept"] == 0
    assert by_group["singapore"]["event"] == "dry_run_would_update"
    assert by_group["singapore"]["colo_kept"] == 2
    assert summary["result"] == "ok", summary

    # All groups empty: round errors, no group proceeds.
    run_cfst.HISTORY_PATH = os.path.join(TMP, "history5.jsonl")
    cfg["groups"] = [_grp("tokyo", "XXX"), _grp("singapore", "YYY")]
    summary = run_cfst.run_round(cfg, True,
                                 run_id="20261215-020200-full-manual")
    assert summary["result"] == "error" and summary["event"] == "colo_empty", summary
    hist = [json.loads(l) for l in open(run_cfst.HISTORY_PATH) if l.strip()]
    assert [r["event"] for r in hist] == ["colo_empty", "colo_empty"], hist

    # No whitelist anywhere: local clean (default on) still probes
    # once for colo annotation + 1034 prescreen, no filtering.
    _probe_calls.clear()
    run_cfst.HISTORY_PATH = os.path.join(TMP, "history6.jsonl")
    cfg = {"preferred_cnames": "", "colo_filter": "",
           "groups": [_grp("tokyo"), _grp("singapore", "")]}
    summary = run_cfst.run_round(cfg, True,
                                 run_id="20261215-020300-full-manual")
    hist = [json.loads(l) for l in open(run_cfst.HISTORY_PATH) if l.strip()]
    assert all(r["colo_filter"] == "" and r["colo_kept"] is None
               for r in hist), hist
    assert len(_probe_calls) == 1, "local clean annotation probe once"

    # Multi-code region set: any hit keeps the IP (NRT,SIN -> 1+2),
    # full list recorded in history.
    run_cfst.HISTORY_PATH = os.path.join(TMP, "history8.jsonl")
    cfg = {"preferred_cnames": "", "colo_filter": "",
           "colo_trace_url": "https://orange.example.com/cdn-cgi/trace",
           "groups": [_grp("tokyo", "nrt, SIN, nrt"),
                      _grp("uswest", "LAX,SJC,SEA")]}
    summary = run_cfst.run_round(cfg, True,
                                 run_id="20261215-020500-full-manual")
    hist = [json.loads(l) for l in open(run_cfst.HISTORY_PATH) if l.strip()]
    by_group = {r["group"]: r for r in hist}
    assert by_group["tokyo"]["colo_filter"] == "NRT,SIN", by_group["tokyo"]
    assert by_group["tokyo"]["colo_kept"] == 3, by_group["tokyo"]
    assert by_group["uswest"]["colo_filter"] == "LAX,SJC,SEA"
    assert by_group["uswest"]["colo_kept"] == 1, by_group["uswest"]

    # Invalid group code at runtime: config error naming the group.
    run_cfst.HISTORY_PATH = os.path.join(TMP, "history7.jsonl")
    cfg["groups"] = [_grp("tokyo", "NR"), _grp("singapore")]
    summary = run_cfst.run_round(cfg, True,
                                 run_id="20261215-020400-full-manual")
    assert summary["event"] == "colo_config_error", summary
    assert "tokyo" in summary["error"], summary
finally:
    run_cfst.resolve_candidates.build_candidates = _orig_build
    _tcping.run_probes = _orig_probes
    colo_probe.probe_colos = _orig_colo
print("8 per-group colo_filter OK")

# ---------- 9. static wiring: model/form/template/controller ----------
def _read(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()
_model = _read("src/opnsense/mvc/app/models/OPNsense/Cfst/Cfst.xml")
assert "<version>1.10.0</version>" in _model
assert "<speed_test_urls type=" in _model
assert "cfst.probe.speed_test_urls" in _read(
    "src/opnsense/mvc/app/controllers/OPNsense/Cfst/forms/probe.xml")
assert '"speed_test_urls": {{ _p.get(' in _read(
    "src/opnsense/service/templates/OPNsense/Cfst/config.json")
assert _model.count("<colo_filter type=") == 2, "global + group field"
assert "group.colo_filter" in _read(
    "src/opnsense/mvc/app/controllers/OPNsense/Cfst/forms/groups.xml")
assert '"colo_filter": {{ _g.colo_filter' in _read(
    "src/opnsense/service/templates/OPNsense/Cfst/config.json")
_ctrl = _read("src/opnsense/mvc/app/controllers/OPNsense/Cfst/Api/"
              "SettingsController.php")
assert "'group.colo_filter'" in _ctrl and "groupValidation" in _ctrl
assert 'data-column-id="colo_filter"' in _read(
    "src/opnsense/mvc/app/views/OPNsense/Cfst/index.volt")
print("9 static wiring OK")

print("ALL OK")
