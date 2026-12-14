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
def fake_fetch(url, timeout=4.0):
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
    rc._fetch_list_text = lambda url, timeout=4.0: (
        attempts.append(url), "104.16.0.20\n")[1]
    ips, _ = rc.fetch_cfpool_ips(
        primary="https://primary.example/p.txt",
        fallback="https://fallback.example/p.txt")
    assert ips == ["104.16.0.20"] and len(attempts) == 1, attempts
    # both down: empty, no crash
    rc._fetch_list_text = lambda url, timeout=4.0: None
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
    summary = run_cfst.run_round(cfg, "full", True,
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

print("ALL OK")
