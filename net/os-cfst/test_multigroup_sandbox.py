#!/usr/bin/env python3
"""Sandbox tests for the os-cfst multi-group work + configurable
candidate sources + the .1 filter.
Run from the plugin dir (net/os-cfst). Uses only /tmp state, no box
paths, no network (VPS789 API and DNS are monkeypatched).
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

import fcntl
import io
import contextlib

TMP = tempfile.mkdtemp(prefix="cfst-multigroup-test-")
print("tmp:", TMP)

import resolve_candidates
import run_cfst
import cf_update
import run_async
import colo_probe

# Stub the COLO trace so tests never touch the network / box paths.
colo_probe.probe_colos = lambda ips, url, **k: {
    ip: {"ip": ip, "colo": "NRT", "code": "200", "reason": ""}
    for ip in ips}
run_cfst.COLO_CACHE_PATH = os.path.join(TMP, "colo_cache.json")
# Full rounds only (latency-only mode removed in 1.5.0): stub the
# speed station pre-flight + probe so tests never touch network.
run_cfst.check_test_url = lambda url, timeout=10: (True, "")
run_cfst.speed_probe.probe_one = lambda ip, url, host, port, mt, ct: {
    "time": 1.0, "size": 52428800.0, "speed": 5.0, "code": "200",
    "err": ""}


# ---------- helpers ----------
class FakeResp:
    def __init__(self, payload):
        self.payload = payload
        self.status = 200
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
    def read(self):
        return json.dumps(self.payload).encode("utf-8")


VPS789_PAYLOAD = {"data": {
    "AllAvg": [{"ip": "104.16.0.10"}, {"ip": "104.16.0.14"}],
    "CT": [{"ip": "104.16.0.11"}, {"ip": "104.16.0.14"}],
    "CU": [{"ip": "104.16.0.12"}],
    "CM": [{"ip": "104.16.0.13"}],
}}


def fake_urlopen(req, timeout=None):
    return FakeResp(VPS789_PAYLOAD)


# ---------- 1. ISP tags: fetch + build_candidates stats ----------
orig_urlopen = resolve_candidates.urllib.request.urlopen
resolve_candidates.urllib.request.urlopen = fake_urlopen
try:
    url, ips, detail, tags = resolve_candidates.fetch_vps789_ips("all")
    print("1a fetch tags:", {k: sorted(v) for k, v in tags.items()})
    assert tags["104.16.0.10"] == {"all"}, "AllAvg IP must be tagged all"
    assert tags["104.16.0.11"] == {"ct"}, "CT IP must be tagged ct"
    assert tags["104.16.0.14"] == {"all", "ct"}, "IP in two categories gets the union"
    assert tags["104.16.0.12"] == {"cu"} and tags["104.16.0.13"] == {"cm"}

    ips, stats = resolve_candidates.build_candidates(
        cnames=[], use_vps789=True, use_cfpool=False)
    print("1b stats isp_tags:", stats["isp_tags"])
    assert stats["isp_tags"] == {
        "104.16.0.10": ["all"], "104.16.0.11": ["ct"],
        "104.16.0.12": ["cu"], "104.16.0.13": ["cm"],
        "104.16.0.14": ["all", "ct"]}, "stats must carry per-IP tags as sorted lists"
    assert sorted(ips) == ["104.16.0.10", "104.16.0.11", "104.16.0.12",
                           "104.16.0.13", "104.16.0.14"]
finally:
    resolve_candidates.urllib.request.urlopen = orig_urlopen

# ---------- 2. filter_by_isp ----------
rows = [{"ip": ip, "loss": 0.0, "latency": 10.0} for ip in
        ["104.16.0.10", "104.16.0.11", "104.16.0.12", "104.16.0.14", "104.16.0.99"]]
tags = stats["isp_tags"]  # .99 is untagged (not in the dict)
got_all = [r["ip"] for r in run_cfst.filter_by_isp(rows, tags, "all")]
assert got_all == [r["ip"] for r in rows], "all group passes everything"
got_ct = [r["ip"] for r in run_cfst.filter_by_isp(rows, tags, "ct")]
print("2 ct filter:", got_ct)
assert got_ct == ["104.16.0.10", "104.16.0.11", "104.16.0.14", "104.16.0.99"], \
    "ct group: AllAvg + CT + untagged, no CU-only IP"
got_cu = [r["ip"] for r in run_cfst.filter_by_isp(rows, tags, "cu")]
print("2 cu filter:", got_cu)
assert got_cu == ["104.16.0.10", "104.16.0.12", "104.16.0.14", "104.16.0.99"], \
    "cu group: AllAvg + CU + untagged, no CT-only IP"
print("2 OK")

# ---------- 3. load_groups: legacy fallback + parsing ----------
assert run_cfst.load_groups({}) == [
    {"enabled": True, "name": "default", "test_url": "",
     "record_names": [], "isp": "all",
     "colo_filter": "", "zone_name": "", "colo_trace_url": ""}]
legacy = run_cfst.load_groups({"test_url": "https://x.example.com/f.bin",
                               "record_name": "best.example.com", "isp": "ct"})
assert legacy == [{"enabled": True, "name": "default",
                   "test_url": "https://x.example.com/f.bin",
                   "record_names": ["best.example.com"], "isp": "ct",
                   "colo_filter": "", "zone_name": "", "colo_trace_url": ""}], legacy
two = run_cfst.load_groups({"groups": [
    {"name": "tokyo", "test_url": "https://jp/x.bin",
     "record_names": "a.example.com, b.example.com", "isp": "ct"},
    {"name": "singapore", "test_url": "https://sg/x.bin",
     "record_names": "c.example.com", "isp": "all"}]})
assert [g["name"] for g in two] == ["tokyo", "singapore"]
assert two[0]["record_names"] == ["a.example.com", "b.example.com"]
assert two[1]["isp"] == "all"
# single {uuid: {...}} wrapper dict form
wrapped = run_cfst.load_groups({"groups": {"u1": {
    "name": "tokyo", "test_url": "https://jp/x.bin",
    "record_names": "a.example.com", "isp": "ct"}}})
assert [g["name"] for g in wrapped] == ["tokyo"]
# group dir sanitization + collision handling
dirs = run_cfst.resolve_group_dirs(
    [{"name": "Tokyo/West 1"}, {"name": "Tokyo West 1"}, {"name": ""}])
print("3 group dirs:", [os.path.basename(d) for d in dirs])
assert [os.path.basename(d) for d in dirs] == ["TokyoWest1", "TokyoWest1-1", "2"]
print("3 OK")

# ---------- 4. multi-record decide (mocked CF API, no network) ----------
calls = []


def fake_cf_api(method, path, body=None, max_retries=3):
    calls.append((method, path, body))
    if method == "GET" and path.startswith("/zones?name="):
        return [{"id": "zone-1"}]
    if method == "GET" and "/dns_records" in path:
        if "name=a.example.com" in path:
            return [{"id": "rec-a", "content": "1.2.3.4"}]
        return []
    if method == "PATCH":
        return {"id": "rec-a"}
    if method == "POST":
        return {"id": "rec-new"}
    raise AssertionError(f"unexpected CF call {method} {path}")


orig_cf_api = cf_update.cf_api
cf_update.cf_api = fake_cf_api
try:
    state1 = os.path.join(TMP, "state1")
    cf_update.set_config({
        "CF_API_TOKEN": "test-token", "CF_ZONE_NAME": "example.com",
        "CF_ZONE_ID": "", "CF_RECORD_NAME": "",
        "CF_RECORD_TTL": "1", "UPDATE_ENABLED": "true",
        "MIN_IMPROVE_RATIO": "0.20", "UPDATE_COOLDOWN_SECONDS": "3600",
        "SPEED_MIN": "2.0", "LOSS_MAX": "0.2", "NOTIFY_URL": "",
    })
    rows = [{"ip": "104.16.0.10", "loss": 0.0, "latency": 10.0, "speed": 10.0},
            {"ip": "104.16.0.11", "loss": 0.0, "latency": 20.0, "speed": 5.0}]
    code, entry = cf_update.decide(rows, dry_run=False,
                                   state_dir=state1, audit=False,
                                   record_names=["a.example.com", "b.example.com"])
    print("4 decide entry:", entry["event"], "calls:", [(m, p) for m, p, _ in calls])
    assert entry["event"] == "updated", entry
    patches = [c for c in calls if c[0] == "PATCH"]
    creates = [c for c in calls if c[0] == "POST"]
    # top-2 set per name: a has one old record -> patch + create;
    # b has none -> create x2
    assert len(patches) == 1 and len(creates) == 3, calls
    assert "rec-a" in patches[0][1] and patches[0][2]["name"] == "a.example.com"
    assert patches[0][2]["content"] == "104.16.0.10" and patches[0][2]["proxied"] is False
    assert creates[0][2]["name"] == "a.example.com"
    assert creates[0][2]["content"] == "104.16.0.11"
    assert [c[2]["name"] for c in creates[1:]] == ["b.example.com"] * 2
    assert [c[2]["content"] for c in creates[1:]] == ["104.16.0.10", "104.16.0.11"]
    assert all(c[2]["proxied"] is False for c in creates)
    assert entry["written_ips"] == ["104.16.0.10", "104.16.0.11"]
    cur_state = json.load(open(os.path.join(state1, "current.json")))
    assert cur_state["ips"] == ["104.16.0.10", "104.16.0.11"]
    assert cur_state["ip"] == "104.16.0.10"
    prev_state = json.load(open(os.path.join(state1, "previous.json")))
    assert prev_state["ips"] == ["1.2.3.4"] and prev_state["ip"] == "1.2.3.4"

    # 4b dry-run: no PATCH/POST at all
    calls.clear()
    state2 = os.path.join(TMP, "state2")
    code, entry = cf_update.decide(rows, dry_run=True,
                                   state_dir=state2, audit=False,
                                   record_names=["a.example.com", "b.example.com"])
    assert entry["event"] == "dry_run_would_update", entry
    assert not [c for c in calls if c[0] in ("PATCH", "POST", "DELETE")], "dry-run must not call the API"
    assert entry["written_ips"] == ["104.16.0.10", "104.16.0.11"]

    # 4c legacy single-record path (record_names=None -> CF_RECORD_NAME)
    calls.clear()
    state3 = os.path.join(TMP, "state3")
    cf_update.set_config({
        "CF_API_TOKEN": "test-token", "CF_ZONE_NAME": "example.com",
        "CF_ZONE_ID": "", "CF_RECORD_NAME": "c.example.com",
        "CF_RECORD_TTL": "1", "UPDATE_ENABLED": "true",
        "MIN_IMPROVE_RATIO": "0.20", "UPDATE_COOLDOWN_SECONDS": "3600",
        "SPEED_MIN": "2.0", "LOSS_MAX": "0.2", "NOTIFY_URL": "",
    })
    code, entry = cf_update.decide(rows, dry_run=False,
                                   state_dir=state3, audit=False)
    assert entry["event"] == "updated", entry
    assert len([c for c in calls if c[0] == "PATCH"]) == 0
    creates = [c for c in calls if c[0] == "POST"]
    assert len(creates) == 2
    assert [c[2]["name"] for c in creates] == ["c.example.com"] * 2
    assert [c[2]["content"] for c in creates] == ["104.16.0.10", "104.16.0.11"]
    print("4 OK")
finally:
    cf_update.cf_api = orig_cf_api

# ---------- 5. .1 filter ----------
orig_resolve = resolve_candidates.resolve_domain
resolve_candidates.resolve_domain = lambda d: {"104.16.0.1", "104.16.0.2"}
try:
    ips, stats = resolve_candidates.build_candidates(
        cnames=["x.example.com"], use_vps789=False, use_cfpool=False)
finally:
    resolve_candidates.resolve_domain = orig_resolve
print("5 pool size:", len(ips), "skipped_dot1:", stats["skipped_dot1"])
assert "104.16.0.1" not in ips, "CNAME .1 IP must not enter the pool"
assert "104.16.0.2" in ips
assert stats["skipped_dot1"] >= 1, "the dropped .1 must be counted"
assert not any(ip.endswith(".1") for ip in ips), "no pool IP may end with .1"
print("5 OK")

# ---------- 6. extra_ips ----------
ips, stats = resolve_candidates.build_candidates(
    cnames=[], use_vps789=False, use_cfpool=False, extra_ips="104.16.0.5")
assert ips == ["104.16.0.5"] and stats["seed"] == 1, (ips, stats)
# without the seed the pool is empty (no official sampling anymore)
ips2, _ = resolve_candidates.build_candidates(
    cnames=[], use_vps789=False, use_cfpool=False)
assert ips2 == [], ips2
# hand-filled .1 bypasses the filter
ips3, stats3 = resolve_candidates.build_candidates(
    cnames=[], use_vps789=False, use_cfpool=False, extra_ips="104.16.0.1")
assert ips3 == ["104.16.0.1"] and stats3["seed"] == 1
assert stats3["skipped_dot1"] == 0, "seed .1 must not be counted as skipped"
# non-CF / commercial seeds are still rejected by allowlist + exclusion
ips4, stats4 = resolve_candidates.build_candidates(
    cnames=[], use_vps789=False, use_cfpool=False,
    extra_ips="8.8.8.8, 162.159.0.5")
assert ips4 == [] and stats4["seed"] == 0, (ips4, stats4)
print("6 OK")

# ---------- 7. custom official_ranges (allowlist only) ----------
ips, stats = resolve_candidates.build_candidates(
    cnames=[], use_vps789=False, use_cfpool=False,
    cf_ranges="104.16.0.0/24", extra_ips="104.16.0.5,104.17.0.5")
print("7 custom range pool:", ips)
assert ips == ["104.16.0.5"], "only the in-range seed survives the allowlist"
resolve_candidates.resolve_domain = lambda d: {"104.18.0.5"}
try:
    ips2, _ = resolve_candidates.build_candidates(
        cnames=["x.example.com"], use_vps789=False, use_cfpool=False,
        cf_ranges="104.16.0.0/24")
finally:
    resolve_candidates.resolve_domain = orig_resolve
assert ips2 == [], "CNAME IP outside the custom range must be rejected"
print("7 OK")

# ---------- 8. load_cnames: config-driven, file fallback ----------
# The old general.extra_cnames field was removed (probe.preferred_
# cnames already covers it); a stale extra_cnames key is ignored.
assert run_cfst.load_cnames({
    "preferred_cnames": "a.example.com, b.example.com",
    "extra_cnames": "c.example.com"}) == [
        "a.example.com", "b.example.com"]
fallback = run_cfst.load_cnames({})
assert "saas.sin.fan" in fallback and "speed.cloudflare.com" in fallback, fallback
print("8 OK")

# ---------- 9. run_async --status ----------
run_async.STATE_DIR = TMP
run_async.LOCK_PATH = os.path.join(TMP, "run.lock")
buf = io.StringIO()
sys.argv = ["run_async.py", "--status"]
with contextlib.redirect_stdout(buf):
    rc = run_async.main()
print("9 no lock file:", buf.getvalue().strip(), "rc=", rc)
assert json.loads(buf.getvalue())["running"] is False
lock_fd = os.open(run_async.LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
buf = io.StringIO()
sys.argv = ["run_async.py", "--status"]
with contextlib.redirect_stdout(buf):
    rc = run_async.main()
print("9 lock held:", buf.getvalue().strip(), "rc=", rc)
assert json.loads(buf.getvalue())["running"] is True
fcntl.flock(lock_fd, fcntl.LOCK_UN)
os.close(lock_fd)
buf = io.StringIO()
sys.argv = ["run_async.py", "--status"]
with contextlib.redirect_stdout(buf):
    rc = run_async.main()
assert json.loads(buf.getvalue())["running"] is False
print("9 OK")

# ---------- 10. run_round full: history rows land in the top-level
# history.jsonl even though decide() repoints cf_update.STATE_DIR
# at each group dir (regression: shared append_history would have
# written them into groups/<name>/history.jsonl) ----------
import asyncio as _asyncio
import tcping as _tcping


async def _fake_probes(ips, *a, **k):
    return [{"ip": ip, "sent": 4, "recv": 4, "loss": 0.0,
             "latency": 10.0 if ip.endswith(".10") else 20.0} for ip in ips]


_orig_build = resolve_candidates.build_candidates
_orig_probes = _tcping.run_probes
resolve_candidates.build_candidates = lambda **k: (
    ["104.16.0.10", "104.16.0.11"],
    {"cname": 0, "vps789": 2, "cfpool": 0, "seed": 0, "excluded": 0,
     "isp_tags": {}, "sources": {}})
_tcping.run_probes = _fake_probes
run_cfst.STATE_DIR = TMP
run_cfst.HISTORY_PATH = os.path.join(TMP, "history.jsonl")
run_cfst.CACHE_PATH = os.path.join(TMP, "latency_cache.json")
try:
    cfg = {"preferred_cnames": "",
           "groups": [
               {"name": "tokyo", "test_url": "https://jp/x.bin",
                "record_names": "a.example.com", "isp": "ct"},
               {"name": "singapore", "test_url": "https://sg/x.bin",
                "record_names": "c.example.com", "isp": "all"}]}
    summary = run_cfst.run_round(cfg, True)
finally:
    resolve_candidates.build_candidates = _orig_build
    _tcping.run_probes = _orig_probes
print("10 summary groups:", [(g["name"], g["event"]) for g in summary["groups"]])
assert [g["name"] for g in summary["groups"]] == ["tokyo", "singapore"]
assert all(g["event"] == "dry_run_would_update" for g in summary["groups"]), summary
top_hist = [json.loads(l) for l in open(run_cfst.HISTORY_PATH) if l.strip()]
print("10 top-level history rows:", [(r["group"], r["best_ip"]) for r in top_hist])
assert len(top_hist) == 2
assert {r["group"] for r in top_hist} == {"tokyo", "singapore"}
assert all(r["best_ip"] == "104.16.0.10" for r in top_hist)
for gname in ("tokyo", "singapore"):
    assert not os.path.exists(os.path.join(TMP, "groups", gname, "history.jsonl")), \
        f"history must not leak into groups/{gname}/"
print("10 OK")

# ---------- 11. run_async refuses immediately when disabled ----------
# (home-box report 2026-11-28: plugin not enabled, clicked full round,
# UI polled history for 8 min and found nothing, because the starter
# returned "started" while the runner exited at once with the
# disabled message only in the round log.)
run_async.CONFIG_PATH = os.path.join(TMP, "config.json")
run_async.BASE = TMP
if os.path.exists(run_async.LOCK_PATH):
    os.unlink(run_async.LOCK_PATH)
_marker = os.path.join(TMP, "stub.out")
if os.path.exists(_marker):
    os.unlink(_marker)
with open(os.path.join(TMP, "run_cfst.py"), "w") as f:
    f.write("import sys\nopen(%r, 'w').write('stub ran ' + ' '.join(sys.argv[1:]))\n" % _marker)
with open(run_async.CONFIG_PATH, "w") as f:
    json.dump({"enabled": False}, f)
buf = io.StringIO()
sys.argv = ["run_async.py"]
with contextlib.redirect_stdout(buf):
    rc = run_async.main()
res = json.loads(buf.getvalue())
print("11 disabled:", res)
assert res["result"] == "failed" and res["event"] == "disabled"
assert not os.path.exists(_marker), "disabled must not spawn the runner"
os.unlink(run_async.CONFIG_PATH)
buf = io.StringIO()
sys.argv = ["run_async.py"]
with contextlib.redirect_stdout(buf):
    rc = run_async.main()
res = json.loads(buf.getvalue())
print("11 missing config:", res)
assert res["result"] == "failed" and res["event"] == "config_error"
with open(run_async.CONFIG_PATH, "w") as f:
    json.dump({"enabled": True}, f)
buf = io.StringIO()
sys.argv = ["run_async.py"]
with contextlib.redirect_stdout(buf):
    rc = run_async.main()
res = json.loads(buf.getvalue())
print("11 enabled:", res)
assert res["result"] == "started"
time.sleep(2)
assert open(_marker).read() == "stub ran --trigger manual"
print("11 OK")

# ---------- 12. log_tail: newest-log tail + per-round full log ----------
import log_tail
log_tail.LOGS_DIR = os.path.join(TMP, "logs")
os.makedirs(log_tail.LOGS_DIR, exist_ok=True)
buf = io.StringIO()
sys.argv = ["log_tail.py"]
with contextlib.redirect_stdout(buf):
    rc = log_tail.main()
res = json.loads(buf.getvalue())
print("12 missing logs:", res)
assert res == {"lines": [], "total": 0, "run_id": ""} and rc == 0
with open(os.path.join(log_tail.LOGS_DIR,
                       "20261215-010000-latency-manual.log"), "w") as f:
    f.write("\n".join(f"old {i}" for i in range(5)) + "\n")
with open(os.path.join(log_tail.LOGS_DIR,
                       "20261215-020000-full-cron.log"), "w") as f:
    f.write("\n".join(f"line {i}" for i in range(120)) + "\n")
buf = io.StringIO()
sys.argv = ["log_tail.py", "80"]
with contextlib.redirect_stdout(buf):
    log_tail.main()
res = json.loads(buf.getvalue())
assert res["run_id"] == "20261215-020000-full-cron", res
assert res["lines"] == [f"line {i}" for i in range(40, 120)] and res["total"] == 120
buf = io.StringIO()
sys.argv = ["log_tail.py", "20261215-010000-latency-manual"]
with contextlib.redirect_stdout(buf):
    log_tail.main()
res = json.loads(buf.getvalue())
assert res["lines"] == [f"old {i}" for i in range(5)] and res["total"] == 5
buf = io.StringIO()
sys.argv = ["log_tail.py", "../../etc/passwd"]
with contextlib.redirect_stdout(buf):
    log_tail.main()
res = json.loads(buf.getvalue())
assert res["lines"][-1] == "line 119", "bad run_id must not traverse paths"
print("12 OK")

# ---------- 13. latency-banded sampling + pick_best ----------
# <=20 filtered rows: all probed (15 here, incl. >300ms rows)
rows = [{"ip": f"10.0.0.{i}", "latency": lat, "loss": 0.0, "speed": 0.0}
        for i, lat in enumerate([75, 80, 90, 95, 110, 130, 170, 200,
                                 320, 340, 360, 380, 400, 420, 440])]
sel = cf_update.select_bands(rows)
assert [r["latency"] for r in sel] == [r["latency"] for r in rows], sel
# exactly 20: still all
rows20 = [{"ip": f"10.0.1.{i}", "latency": 50.0 + i * 20, "loss": 0.0,
           "speed": 0.0} for i in range(20)]
assert len(cf_update.select_bands(rows20)) == 20
# 100 rows across bands: quotas 10/6/4 = 20, lowest latency per band
lats = ([60 + i for i in range(40)] + [100 + i * 2 for i in range(30)]
        + [160 + i * 4 for i in range(30)])
rows100 = [{"ip": f"10.0.2.{i}", "latency": float(lat), "loss": 0.0,
            "speed": 0.0} for i, lat in enumerate(lats)]
sel = cf_update.select_bands(rows100)
assert len(sel) == 20, len(sel)
assert [r["latency"] for r in sel] == (
    [float(60 + i) for i in range(10)]
    + [float(100 + i * 2) for i in range(6)]
    + [float(160 + i * 4) for i in range(4)]), [r["latency"] for r in sel]
# shortfall cascades: band1 has 3, band2 quota 6+7=13, band3 4
lats = [70, 80, 90] + [100 + i * 3 for i in range(20)] \
    + [170 + i * 5 for i in range(10)]
rows_c = [{"ip": f"10.0.3.{i}", "latency": float(lat), "loss": 0.0,
           "speed": 0.0} for i, lat in enumerate(lats)]
sel = cf_update.select_bands(rows_c)
assert len(sel) == 20
assert [r["latency"] for r in sel] == (
    [70.0, 80.0, 90.0] + [float(100 + i * 3) for i in range(13)]
    + [float(170 + i * 5) for i in range(4)]), [r["latency"] for r in sel]
# empty first bands: shortfall cascades down to band3, then fill
# from the remainder (>300ms) latency-ascending up to 20
lats = [170 + i * 5 for i in range(10)] + [310 + i * 10 for i in range(20)]
rows_d = [{"ip": f"10.0.4.{i}", "latency": float(lat), "loss": 0.0,
           "speed": 0.0} for i, lat in enumerate(lats)]
sel = cf_update.select_bands(rows_d)
assert len(sel) == 20
assert [r["latency"] for r in sel] == (
    [float(170 + i * 5) for i in range(10)]
    + [float(310 + i * 10) for i in range(10)]), [r["latency"] for r in sel]
# nearly all >300ms: bands yield a handful, fill rest to 20
lats = [80, 120, 200] + [305 + i * 5 for i in range(50)]
rows_e = [{"ip": f"10.0.5.{i}", "latency": float(lat), "loss": 0.0,
           "speed": 0.0} for i, lat in enumerate(lats)]
sel = cf_update.select_bands(rows_e)
assert len(sel) == 20
assert [r["latency"] for r in sel] == (
    [80.0, 120.0, 200.0]
    + [float(305 + i * 5) for i in range(17)]), [r["latency"] for r in sel]
print("13a select_bands OK")

# pick_best: qualified -> highest weighted score (0.6 speed + 0.4
# latency, saturated norms; speed MB/s -> Mbps x8). 80ms/5MB/s
# scores 0.6222 > 60ms/3MB/s 0.5773, so the faster-but-slower-
# latency row wins (old lowest-latency rule picked 2.2.2.2).
rows5 = [{"ip": "1.1.1.1", "latency": 80.0, "speed": 5.0},
         {"ip": "2.2.2.2", "latency": 60.0, "speed": 3.0},
         {"ip": "3.3.3.3", "latency": 50.0, "speed": 1.0}]
best, q = cf_update.pick_best(rows5, 2.0)
assert best["ip"] == "1.1.1.1" and q is True
assert abs(cf_update.weighted_score(rows5[0]) - 0.6222) < 1e-4
assert abs(cf_update.weighted_score(rows5[1]) - 0.5773) < 1e-4
# high speed + high latency beats low speed + low latency when the
# speed gap is big: 250ms/10MB/s 0.5943 > 60ms/3MB/s 0.5773
hi = [{"ip": "1.0.0.1", "latency": 250.0, "speed": 10.0},
      {"ip": "1.0.0.2", "latency": 60.0, "speed": 3.0}]
best, q = cf_update.pick_best(hi, 2.0)
assert best["ip"] == "1.0.0.1" and q is True
# ...but a moderate speed edge does not overcome a big latency
# gap: 300ms/6MB/s 0.5235 < 70ms/4MB/s 0.6045
lo = [{"ip": "1.0.0.3", "latency": 300.0, "speed": 6.0},
      {"ip": "1.0.0.4", "latency": 70.0, "speed": 4.0}]
best, q = cf_update.pick_best(lo, 2.0)
assert best["ip"] == "1.0.0.4" and q is True
# speed_min floor beats score: unqualified 30ms/1.9MB/s scores
# 0.5668, qualified 290ms/2.0MB/s only 0.3692, qualified still wins
floor = [{"ip": "1.0.0.5", "latency": 30.0, "speed": 1.9},
         {"ip": "1.0.0.6", "latency": 290.0, "speed": 2.0}]
best, q = cf_update.pick_best(floor, 2.0)
assert best["ip"] == "1.0.0.6" and q is True
ranked, q = cf_update.rank_rows(floor, 2.0)
assert [r["ip"] for r in ranked] == ["1.0.0.6", "1.0.0.5"] and q is True
# score monotonicity: faster is better, lower latency is better,
# saturation keeps extremes bounded in (0, 1)
base = {"ip": "x", "latency": 100.0, "speed": 2.5}  # 20Mbps/100ms
assert abs(cf_update.weighted_score(base) - 0.5) < 1e-9
assert cf_update.weighted_score({**base, "speed": 5.0}) > 0.5
assert cf_update.weighted_score({**base, "speed": 1.25}) < 0.5
assert cf_update.weighted_score({**base, "latency": 50.0}) > 0.5
assert cf_update.weighted_score({**base, "latency": 200.0}) < 0.5
extreme = cf_update.weighted_score({"ip": "x", "latency": 1.0, "speed": 125.0})
assert 0.9 < extreme < 1.0
# unknown latency (0) is neutral 100ms, not a perfect score
assert abs(cf_update.weighted_score({"ip": "x", "latency": 0.0, "speed": 2.5})
           - 0.5) < 1e-9
# nobody qualified -> fastest fallback
rows6 = [{"ip": "1.1.1.1", "latency": 50.0, "speed": 1.5},
         {"ip": "2.2.2.2", "latency": 80.0, "speed": 1.0}]
best, q = cf_update.pick_best(rows6, 2.0)
assert best["ip"] == "1.1.1.1" and q is False
print("13b pick_best OK")

# decide() speed mode: dry-run, current IP healthy
gdir = os.path.join(TMP, "groups", "bandtest")
os.makedirs(gdir, exist_ok=True)
cf_update.save_json(os.path.join(gdir, "current.json"),
                    {"ip": "9.9.9.9", "speed": 5.0, "latency": 100.0,
                     "updated_at": int(time.time()) - 7200})
cf_update.set_config({"SPEED_MIN": "2.0", "MIN_IMPROVE_RATIO": "0.20",
                      "UPDATE_COOLDOWN_SECONDS": "3600", "LOSS_MAX": "0.2",
                      "UPDATE_ENABLED": "false", "CF_RECORD_NAME": "t.example.com"})
# candidate 70ms/6.0 outscores current 100ms/5.0 (0.6588 > 0.6000)
# and latency is 30% lower -> switch
rows7 = [{"ip": "9.9.9.9", "loss": 0.0, "latency": 100.0, "speed": 5.0},
         {"ip": "2.2.2.2", "loss": 0.0, "latency": 70.0, "speed": 6.0},
         {"ip": "4.4.4.4", "loss": 0.0, "latency": 90.0, "speed": 4.0}]
code, entry = cf_update.decide(rows7, dry_run=True,
                               state_dir=gdir, audit=False)
print("13c decide:", entry.get("event"), entry.get("best_ip"), entry.get("pick_rule"))
assert entry["event"] == "dry_run_would_update" and entry["best_ip"] == "2.2.2.2"
assert entry["pick_rule"] == "weighted_score" and entry["best_score"] == 0.6588
# weighted best only 5% lower latency, but current set has 1 record
# vs target top-2 -> fill-second bypasses debounce (2026-12-18)
rows8 = [{"ip": "9.9.9.9", "loss": 0.0, "latency": 100.0, "speed": 3.0},
         {"ip": "3.3.3.3", "loss": 0.0, "latency": 95.0, "speed": 6.0}]
code, entry = cf_update.decide(rows8, dry_run=True,
                               state_dir=gdir, audit=False)
print("13d decide:", entry.get("event"), entry.get("best_ip"))
assert entry["event"] == "dry_run_would_update" and entry["best_ip"] == "3.3.3.3"
assert entry.get("fill_second") is True
# same shape with a full 2-record current set -> debounce still blocks
cf_update.save_json(os.path.join(gdir, "current.json"),
                    {"ips": ["9.9.9.9", "8.8.8.8"], "ip": "9.9.9.9",
                     "updated_at": int(time.time()) - 7200})
rows8b = rows8 + [{"ip": "8.8.8.8", "loss": 0.0, "latency": 100.0,
                   "speed": 2.5}]
code, entry = cf_update.decide(rows8b, dry_run=True,
                               state_dir=gdir, audit=False)
print("13d2 decide:", entry.get("event"), entry.get("best_ip"))
assert entry["event"] == "improve_below_threshold" and entry["best_ip"] == "3.3.3.3"
cf_update.save_json(os.path.join(gdir, "current.json"),
                    {"ip": "9.9.9.9", "speed": 5.0, "latency": 100.0,
                     "updated_at": int(time.time()) - 7200})
# current IP collapsed below floor -> degrade escape to the qualified best
rows9 = [{"ip": "9.9.9.9", "loss": 0.0, "latency": 100.0, "speed": 1.0},
         {"ip": "2.2.2.2", "loss": 0.0, "latency": 70.0, "speed": 5.0}]
code, entry = cf_update.decide(rows9, dry_run=True,
                               state_dir=gdir, audit=False)
print("13e decide:", entry.get("event"), entry.get("best_ip"))
assert entry["event"] == "dry_run_would_update" and entry["best_ip"] == "2.2.2.2"
print("13 OK")

# ---------- 14. pool.json + pool.py: per-ISP pool API ----------
import pool as _pool
import resolve_candidates as _rc
_orig_resolve2 = _rc.resolve_domain
_orig_fetch_pool = _rc.fetch_cfpool_ips
_rc.resolve_domain = lambda d: {"104.16.0.55"} if d == "x.example.com" else set()
_rc.fetch_cfpool_ips = lambda primary=None, fallback=None, timeout=4.0, proxy_url=None: (
    ["104.16.0.66", "104.16.0.55", "104.16.0.1", "104.16.0.0"], {})
try:
    ips, st = _rc.build_candidates(
        cnames=["x.example.com"], isp="all",
        cf_ranges="104.16.0.0/24", use_vps789=False, use_cfpool=True)
finally:
    _rc.resolve_domain = _orig_resolve2
    _rc.fetch_cfpool_ips = _orig_fetch_pool
print("14 build_candidates sources:", st["sources"])
assert st["sources"]["104.16.0.55"] == "cname"
assert st["sources"]["104.16.0.66"] == "cfpool"
assert st["cfpool"] == 2, st
assert "104.16.0.1" not in st["sources"], ".1 must be filtered"
assert "104.16.0.0" not in st["sources"], ".0 must be filtered"

_pool.POOL_PATH = os.path.join(TMP, "pool.json")
with open(_pool.POOL_PATH, "w") as f:
    json.dump({"ts": 1700000000, "total": 4, "ips": [
        {"ip": "1.1.1.1", "latency": 12.0, "loss": 0.0, "isp": ["all"], "source": "cname"},
        {"ip": "2.2.2.2", "latency": 90.0, "loss": 0.0, "isp": ["ct"], "source": "vps789"},
        {"ip": "3.3.3.3", "latency": 150.0, "loss": 0.1, "isp": ["cu"], "source": "vps789"},
        {"ip": "4.4.4.4", "latency": None, "loss": None, "isp": ["cm"], "source": "cfpool"},
    ]}, f)
# missing file -> empty
_pool.POOL_PATH = os.path.join(TMP, "no-such-pool.json")
buf = io.StringIO()
sys.argv = ["pool.py"]
with contextlib.redirect_stdout(buf):
    _pool.main()
assert json.loads(buf.getvalue()) == {"ts": 0, "total": 0, "ips": []}
_pool.POOL_PATH = os.path.join(TMP, "pool.json")
for isp, want in (("all", ["1.1.1.1", "2.2.2.2", "3.3.3.3", "4.4.4.4"]),
                  ("ct", ["1.1.1.1", "2.2.2.2"]),
                  ("cu", ["1.1.1.1", "3.3.3.3"]),
                  ("cm", ["1.1.1.1", "4.4.4.4"])):
    buf = io.StringIO()
    sys.argv = ["pool.py", isp]
    with contextlib.redirect_stdout(buf):
        _pool.main()
    res = json.loads(buf.getvalue())
    got = [r["ip"] for r in res["ips"]]
    print(f"14 pool isp={isp}:", got)
    assert got == want, (isp, got)
    assert res["total"] == len(want) and res["ts"] == 1700000000
# unqualified (latency null) sorts last within its filter
assert [r["ip"] for r in json.loads(buf.getvalue())["ips"]][-1] == "4.4.4.4"

# run_round (section-10 fakes) writes pool.json
run_cfst.POOL_PATH = os.path.join(TMP, "pool.json")
if os.path.exists(run_cfst.POOL_PATH):
    os.remove(run_cfst.POOL_PATH)
resolve_candidates.build_candidates = lambda **k: (
    ["104.16.0.10", "104.16.0.11"],
    {"cname": 0, "vps789": 2, "cfpool": 2, "seed": 0, "excluded": 0,
     "isp_tags": {}, "sources": {"104.16.0.10": "cfpool",
                                 "104.16.0.11": "cfpool"}})
_tcping.run_probes = _fake_probes
try:
    cfg = {"preferred_cnames": "",
           "groups": [{"name": "tokyo", "test_url": "https://jp/x.bin",
                       "record_names": "a.example.com", "isp": "ct"}]}
    summary = run_cfst.run_round(cfg, True)
finally:
    resolve_candidates.build_candidates = _orig_build
    _tcping.run_probes = _orig_probes
pj = json.load(open(run_cfst.POOL_PATH))
print("14 pool.json:", [(r["ip"], r["latency"], r["isp"], r["source"]) for r in pj["ips"]])
assert pj["total"] == 2
assert pj["ips"][0] == {"ip": "104.16.0.10", "latency": 10, "loss": 0.0,
                        "isp": ["all"], "source": "cfpool", "colo": "",  # no whitelist/precheck: pool colo unannotated, sampled trace only
                        "precheck_colo": ""}
assert pj["ips"][1]["ip"] == "104.16.0.11" and pj["ips"][1]["latency"] == 20.0
print("14 OK")

# ---------- 15. third-party API toggle + custom URL ----------
import urllib.request as _urlreq
class _FakeResp:
    def __init__(self, text):
        self.text = text
        self.status = 200
    def read(self):
        return self.text.encode()
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False
_orig_urlopen = _urlreq.urlopen
def _fake_urlopen(req, timeout=None):
    assert "custom.example.com" in req.full_url, req.full_url
    return _FakeResp(json.dumps({"data": {
        "CT": [{"ip": "104.16.0.9"}],
        "AllAvg": [{"ip": "104.16.0.8"}]}}))
_urlreq.urlopen = _fake_urlopen
try:
    url, ips, detail, tags = _rc.fetch_vps789_ips(
        urls=["https://custom.example.com/api"])
finally:
    _urlreq.urlopen = _orig_urlopen
print("15 custom api url:", url, tags)
assert url == "https://custom.example.com/api"
# fetch_vps789_ips returns tag SETS; build_candidates sorts them
# into lists for isp_tags.
assert tags == {"104.16.0.9": {"ct"}, "104.16.0.8": {"all"}}, tags

# use_vps789=False never touches the API (fake fetch would explode)
_orig_fetch = _rc.fetch_vps789_ips
def _boom_fetch(**k):
    raise AssertionError("API must not be called when disabled")
_rc.fetch_vps789_ips = _boom_fetch
try:
    ips, st = _rc.build_candidates(
        cnames=[], isp="all",
        cf_ranges="104.16.0.0/24", use_vps789=False, use_cfpool=False)
finally:
    _rc.fetch_vps789_ips = _orig_fetch
assert ips == [], ips
assert st["vps789"] == 0 and st["isp_tags"] == {}

# run_round passes cfg use_vps789 through to build_candidates
_seen = {}
def _spy_build(**k):
    _seen.update(k)
    return (["104.16.0.10", "104.16.0.11"],
            {"cname": 0, "vps789": 0, "cfpool": 0, "seed": 0, "excluded": 0,
             "isp_tags": {}})
resolve_candidates.build_candidates = _spy_build
_tcping.run_probes = _fake_probes
try:
    for flag in (False, True):
        cfg = {"preferred_cnames": "", "use_vps789": flag,
               "vps789_api_url": "https://custom.example.com/api",
               "groups": [{"name": "tokyo", "test_url": "https://jp/x.bin",
                           "record_names": "a.example.com", "isp": "ct"}]}
        run_cfst.run_round(cfg, True)
        assert _seen.get("use_vps789") is flag, (_seen, flag)
        assert _seen.get("vps789_urls") == ["https://custom.example.com/api"], _seen
finally:
    resolve_candidates.build_candidates = _orig_build
    _tcping.run_probes = _orig_probes
print("15 OK")

# ---------- 16. dead IPs: 24h cooldown, only actually-probed failures marked ----------
# Round 1: .12 fails probing -> marked dead in the cache file.
# Round 2: .12 is skipped (never handed to run_probes), cached .10/.11
# are NOT marked dead (they were never probed); the skip is logged.
# Round 3: dead entry aged 25h -> expired, .12 re-enters to_probe.
_probed16 = []
async def _probes16(ips, *a, **k):
    _probed16.append(list(ips))
    return [{"ip": ip, "sent": 4, "recv": 4, "loss": 0.0, "latency": 10.0}
            for ip in ips if not ip.endswith(".12")]
resolve_candidates.build_candidates = lambda **k: (
    ["104.16.0.10", "104.16.0.11", "104.16.0.12"],
    {"cname": 0, "vps789": 0, "cfpool": 0, "seed": 0, "excluded": 0,
     "isp_tags": {}})
_tcping.run_probes = _probes16
run_cfst.STATE_DIR = TMP
run_cfst.HISTORY_PATH = os.path.join(TMP, "history16.jsonl")
run_cfst.CACHE_PATH = os.path.join(TMP, "latency_cache16.json")
run_cfst.POOL_PATH = os.path.join(TMP, "pool16.json")
for _p in (run_cfst.CACHE_PATH, run_cfst.HISTORY_PATH, run_cfst.POOL_PATH):
    if os.path.exists(_p):
        os.remove(_p)
_cfg16 = {"preferred_cnames": "",
          "groups": [{"name": "tokyo", "test_url": "https://jp/x.bin",
                      "record_names": "a.example.com", "isp": "ct"}]}
try:
    run_cfst.run_round(_cfg16, True)
    cache16 = json.load(open(run_cfst.CACHE_PATH))
    print("16 after round 1 dead:", cache16.get("dead"))
    assert set(cache16.get("dead", {})) == {"104.16.0.12"}, cache16.get("dead")
    assert _probed16[0] == ["104.16.0.10", "104.16.0.11", "104.16.0.12"]
    # round 2: .12 skipped, .10/.11 reused from cache (not probed,
    # not marked); the skip is logged
    _probed16.clear()
    buf16 = io.StringIO()
    with contextlib.redirect_stdout(buf16):
        run_cfst.run_round(_cfg16, True)
    print("16 round 2 probed:", _probed16,
          "skip logged:", "跳过冷却期内死 IP" in buf16.getvalue())
    assert _probed16 == [], "in-cooldown dead IP must not be probed"
    assert "跳过冷却期内死 IP 1 个" in buf16.getvalue()
    cache16b = json.load(open(run_cfst.CACHE_PATH))
    assert set(cache16b.get("dead", {})) == {"104.16.0.12"}, \
        "cached-qualified IPs must never be marked dead"
    # round 3: age the dead entry past the 24h cooldown -> .12 probed again
    cache16b["dead"]["104.16.0.12"] = time.time() - 25 * 3600
    with open(run_cfst.CACHE_PATH, "w") as f:
        json.dump(cache16b, f)
    _probed16.clear()
    run_cfst.run_round(_cfg16, True)
    print("16 round 3 probed:", _probed16)
    assert _probed16 == [["104.16.0.12"]], "expired dead IP must re-enter to_probe"
    cache16c = json.load(open(run_cfst.CACHE_PATH))
    assert set(cache16c.get("dead", {})) == {"104.16.0.12"}, \
        "re-probed failure is marked dead again with a fresh timestamp"
finally:
    resolve_candidates.build_candidates = _orig_build
    _tcping.run_probes = _orig_probes
print("16 OK")

# ---------- 17. third-party preferred-IP lists (specified format template) ----------
# 17a parse_third_party_line: first 2 columns only (IP + tag)
_rc17 = resolve_candidates
assert _rc17.parse_third_party_line("104.16.0.10#CTCC-IPv4_CMLiu_1") == ("104.16.0.10", "ct")
assert _rc17.parse_third_party_line("104.16.0.11#CUCC-IPv4_CMLiu_1") == ("104.16.0.11", "cu")
assert _rc17.parse_third_party_line("104.16.0.12#CMCC-IPv4_VPS789_1") == ("104.16.0.12", "cm")
# CF prefix = untagged (usable by every group); the source part after
# the prefix (CMLiu) must NOT be read as an ISP
assert _rc17.parse_third_party_line("104.16.0.13#CF-IPv4_VPS789_1") == ("104.16.0.13", None)
assert _rc17.parse_third_party_line("104.16.0.10#CTCC-IPv4_CMLiu_1")[1] == "ct"
# Clash lines: IP:port#remark, ISP from Chinese words in the remark
assert _rc17.parse_third_party_line("104.16.0.14:443#CFYes优选IPv4 | 电信 | 11-29 08:35") == ("104.16.0.14", "ct")
assert _rc17.parse_third_party_line("104.16.0.15:443#CFYes优选IPv4 | 联通") == ("104.16.0.15", "cu")
assert _rc17.parse_third_party_line("104.16.0.16:443#CFYes优选IPv4 | 移动") == ("104.16.0.16", "cm")
assert _rc17.parse_third_party_line("104.16.0.17") == ("104.16.0.17", None)
assert _rc17.parse_third_party_line("104.16.0.18|电信") == ("104.16.0.18", "ct")
# unparsable lines -> (None, None): ad/header lines, IPv6, blanks
assert _rc17.parse_third_party_line("ipv4.list.updated.at#Upd20261129_00:32") == (None, None)
assert _rc17.parse_third_party_line("[240e:123::1]#CTCC-IPv4_X_1") == (None, None)
assert _rc17.parse_third_party_line("") == (None, None)
assert _rc17.parse_third_party_line("   ") == (None, None)
# ad .1 line still parses (the pool filters drop it, not the parser)
assert _rc17.parse_third_party_line(
    "162.159.198.1:443#天诚优选1 SG版 | 11-29 07:36 | bestcf.tools12345.com") == ("162.159.198.1", None)
print("17a parse_third_party_line OK")

# 17b fetch_third_party_ips: per-URL text, dead URL skipped,
# jsDelivr failure falls back to the raw.githubusercontent mirror
class _TextResp:
    def __init__(self, text):
        self.text = text
        self.status = 200
    def read(self):
        return self.text.encode()
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False


_TP_TEXTS = {
    "https://raw.githubusercontent.com/DustinWin/BestCF/bestcf/ctcc-ip.txt":
        "104.16.0.10#CTCC-IPv4_CMLiu_1\n104.16.0.11#CTCC-IPv4_VPS789_1\n",
    "https://bestcf.tools12345.com/cfyes/ipv4.txt":
        "162.159.198.1:443#CFYes优选IPv4 | 11-29 08:35 | bestcf.tools12345.com\n"
        "104.16.0.12:443#CFYes优选IPv4 | 电信 | 11-29 08:35\n"
        "104.16.0.13:443#CFYes优选IPv4 | 联通\n"
        "104.16.0.14\n8.8.8.8:443#CFYes优选\n",
}
_tp_attempted = []


def _tp_fake(req, timeout=None):
    url = getattr(req, "full_url", str(req))
    _tp_attempted.append(url)
    if "dead.example.com" in url or "cdn.jsdelivr.net" in url:
        raise Exception("boom")
    if url in _TP_TEXTS:
        return _TextResp(_TP_TEXTS[url])
    raise Exception("unexpected url " + url)


_orig_tp_urlopen = resolve_candidates.urllib.request.urlopen
resolve_candidates.urllib.request.urlopen = _tp_fake
try:
    _tp_attempted.clear()
    ips, tags = _rc17.fetch_third_party_ips(urls=[
        "https://cdn.jsdelivr.net/gh/DustinWin/BestCF@bestcf/ctcc-ip.txt",
        "https://bestcf.tools12345.com/cfyes/ipv4.txt",
        "https://dead.example.com/list.txt"])
    # jsDelivr raised -> raw mirror was tried and served the payload
    assert "https://raw.githubusercontent.com/DustinWin/BestCF/bestcf/ctcc-ip.txt" in _tp_attempted, _tp_attempted
    assert "https://dead.example.com/list.txt" in _tp_attempted
    assert ips == ["104.16.0.10", "104.16.0.11", "162.159.198.1",
                   "104.16.0.12", "104.16.0.13", "104.16.0.14", "8.8.8.8"], ips
    assert tags == {"104.16.0.10": {"ct"}, "104.16.0.11": {"ct"},
                    "104.16.0.12": {"ct"}, "104.16.0.13": {"cu"}}, tags
    # empty urls -> the 4 DustinWin defaults (fake serves the same line
    # for ctcc's raw mirror; the other 3 mirrors 404 in the fake and
    # are skipped — 8 attempts = 4 primaries + 4 mirrors)
    _tp_attempted.clear()
    ips2, tags2 = _rc17.fetch_third_party_ips(urls=[])
    assert len(_tp_attempted) == 8 and sorted(
        {u for u in _tp_attempted if "cdn.jsdelivr.net" in u}) == sorted(
            _rc17.THIRDPARTY_DEFAULT_URLS), _tp_attempted
    assert ips2 == ["104.16.0.10", "104.16.0.11"], ips2
finally:
    resolve_candidates.urllib.request.urlopen = _orig_tp_urlopen
print("17b fetch_third_party_ips OK")

# 17c build_candidates integration: .1 / commercial / non-CF filtered,
# tags + sources recorded, disabled never touches the network
resolve_candidates.urllib.request.urlopen = _tp_fake
try:
    ips, st = _rc17.build_candidates(
        cnames=[], isp="all",
        cf_ranges="104.16.0.0/24", use_vps789=False, use_cfpool=False,
        use_third_party=True,
        third_party_urls=[
            "https://cdn.jsdelivr.net/gh/DustinWin/BestCF@bestcf/ctcc-ip.txt",
            "https://bestcf.tools12345.com/cfyes/ipv4.txt"])
    assert ips == ["104.16.0.10", "104.16.0.11", "104.16.0.12",
                   "104.16.0.13", "104.16.0.14"], ips
    assert st["thirdparty"] == 5, st
    assert st["isp_tags"] == {"104.16.0.10": ["ct"], "104.16.0.11": ["ct"],
                              "104.16.0.12": ["ct"], "104.16.0.13": ["cu"]}, st["isp_tags"]
    assert st["sources"]["104.16.0.10"] == "thirdparty"
    assert st["skipped_dot1"] == 1 and st["excluded"] == 0, st
    assert st["rejected_non_cf"] == 1, st
finally:
    resolve_candidates.urllib.request.urlopen = _orig_tp_urlopen

_orig_tp_fetch = _rc17.fetch_third_party_ips


def _tp_boom_fetch(**k):
    raise AssertionError("API must not be called when disabled")


_rc17.fetch_third_party_ips = _tp_boom_fetch
try:
    ips, st = _rc17.build_candidates(
        cnames=[], isp="all",
        cf_ranges="104.16.0.0/24", use_vps789=False, use_cfpool=False,
        use_third_party=False)
finally:
    _rc17.fetch_third_party_ips = _orig_tp_fetch
assert st["thirdparty"] == 0 and st["isp_tags"] == {}
print("17c build_candidates thirdparty OK")

# 17d run_round passes cfg use_third_party / third_party_urls through
assert run_cfst.split_lines(
    "https://a.example.com/x.txt\nhttps://b.example.com/y.txt") == [
        "https://a.example.com/x.txt", "https://b.example.com/y.txt"]
assert run_cfst.split_lines("a,b c\nd") == ["a", "b", "c", "d"]
_seen17 = {}


def _spy_build17(**k):
    _seen17.update(k)
    return (["104.16.0.10", "104.16.0.11"],
            {"cname": 0, "vps789": 0, "cfpool": 0, "seed": 0, "excluded": 0,
             "isp_tags": {}})


resolve_candidates.build_candidates = _spy_build17
_tcping.run_probes = _fake_probes
try:
    for flag in (False, True):
        cfg = {"preferred_cnames": "", "use_third_party": flag,
               "third_party_urls": "https://a.example.com/x.txt\nhttps://b.example.com/y.txt",
               "groups": [{"name": "tokyo", "test_url": "https://jp/x.bin",
                           "record_names": "a.example.com", "isp": "ct"}]}
        run_cfst.run_round(cfg, True)
        assert _seen17.get("use_third_party") is flag, (_seen17, flag)
        assert _seen17.get("third_party_urls") == [
            "https://a.example.com/x.txt", "https://b.example.com/y.txt"], _seen17
finally:
    resolve_candidates.build_candidates = _orig_build
    _tcping.run_probes = _orig_probes
print("17 OK")

# ---------- 18. history trigger: manual/cron persisted, legacy
# rows derive from run_id suffix in history.py ----------
resolve_candidates.build_candidates = lambda **k: (
    ["104.16.0.10", "104.16.0.11"],
    {"cname": 0, "vps789": 2, "cfpool": 0, "seed": 0, "excluded": 0,
     "isp_tags": {}, "sources": {}})
_tcping.run_probes = _fake_probes
run_cfst.HISTORY_PATH = os.path.join(TMP, "history18.jsonl")
try:
    cfg = {"preferred_cnames": "",
           "groups": [{"name": "tokyo", "test_url": "https://jp/x.bin",
                       "record_names": "a.example.com", "isp": "ct"}]}
    s1 = run_cfst.run_round(cfg, True,
                            run_id="20261215-030000-full-manual",
                            trigger="manual")
    s2 = run_cfst.run_round(cfg, True,
                            run_id="20261215-040000-full-cron",
                            trigger="cron")
finally:
    resolve_candidates.build_candidates = _orig_build
    _tcping.run_probes = _orig_probes
assert s1["trigger"] == "manual" and s2["trigger"] == "cron"
hist18 = [json.loads(l) for l in open(run_cfst.HISTORY_PATH) if l.strip()]
assert [r["trigger"] for r in hist18] == ["manual", "cron"], hist18
assert all(r["event"] == "dry_run_would_update" for r in hist18), \
    "detailed event kept in data"
assert all("speed_multi" not in r for r in hist18), \
    "multi-stream field no longer written"
# legacy rows: no trigger field -> history.py derives from run_id
import history as _history
legacy = os.path.join(TMP, "history18-legacy.jsonl")
with open(legacy, "w") as f:
    for row in ({"ts": 1, "run_id": "20261214-010000-full-cron",
                 "event": "dry_run_would_update"},
                {"ts": 2, "run_id": "20261214-020000-full-manual",
                 "event": "colo_empty"},
                {"ts": 3, "event": "latency_round"},
                {"ts": 4, "run_id": "20261214-030000-full-cron",
                 "trigger": "manual", "event": "updated"}):
        f.write(json.dumps(row) + "\n")
_history.HISTORY_PATH = legacy
buf = io.StringIO()
sys.argv = ["history.py", "10"]
with contextlib.redirect_stdout(buf):
    _history.main()
rows18 = json.loads(buf.getvalue())
by_ts = {r["ts"]: r for r in rows18}
assert by_ts[1]["trigger"] == "cron", by_ts[1]
assert by_ts[2]["trigger"] == "manual", by_ts[2]
assert by_ts[3]["trigger"] == "manual", by_ts[3]
assert by_ts[4]["trigger"] == "manual", "explicit trigger wins"
assert by_ts[1]["event"] == "dry_run_would_update"
print("18 OK")

# ---------- 19. DNS top-2 + qualified cache ----------
# pick_top: two qualified by score; one qualified -> one; none ->
# fastest one only
rows19 = [{"ip": "1.0.0.1", "latency": 80.0, "speed": 5.0, "loss": 0.0},
          {"ip": "1.0.0.2", "latency": 60.0, "speed": 3.0, "loss": 0.0},
          {"ip": "1.0.0.3", "latency": 50.0, "speed": 2.5, "loss": 0.0},
          {"ip": "1.0.0.4", "latency": 40.0, "speed": 1.0, "loss": 0.0}]
top, q = cf_update.pick_top(rows19, 2.0)
assert q and [r["ip"] for r in top] == ["1.0.0.1", "1.0.0.2"], top
top, q = cf_update.pick_top(rows19[:1] + rows19[3:], 2.0)
assert q and [r["ip"] for r in top] == ["1.0.0.1"], top
top, q = cf_update.pick_top(
    [{"ip": "1.0.0.4", "latency": 40.0, "speed": 1.0, "loss": 0.0},
     {"ip": "1.0.0.5", "latency": 30.0, "speed": 1.5, "loss": 0.0}], 2.0)
assert not q and [r["ip"] for r in top] == ["1.0.0.5"], top

# decide dry-run writes top-2 in entry; legacy single-IP state read
gdir19 = os.path.join(TMP, "groups", "top2test")
os.makedirs(gdir19, exist_ok=True)
cf_update.save_json(os.path.join(gdir19, "current.json"),
                    {"ip": "9.9.9.9", "updated_at": int(time.time()) - 7200})
assert cf_update.state_ips({"ip": "9.9.9.9"}) == ["9.9.9.9"]
assert cf_update.state_ips({"ips": ["1.1.1.1", "2.2.2.2"],
                            "ip": "1.1.1.1"}) == ["1.1.1.1", "2.2.2.2"]
code, entry = cf_update.decide(
    [{"ip": "9.9.9.9", "loss": 0.0, "latency": 100.0, "speed": 1.0},
     {"ip": "2.2.2.2", "loss": 0.0, "latency": 70.0, "speed": 6.0},
     {"ip": "4.4.4.4", "loss": 0.0, "latency": 90.0, "speed": 4.0},
     {"ip": "5.5.5.5", "loss": 0.0, "latency": 95.0, "speed": 3.0}],
    dry_run=True, state_dir=gdir19, audit=False)
assert entry["event"] == "dry_run_would_update", entry
assert entry["written_ips"] == ["2.2.2.2", "4.4.4.4"], entry
assert entry["second_ip"] == "4.4.4.4"
# set already current -> already_best, no update
cf_update.save_json(os.path.join(gdir19, "current.json"),
                    {"ips": ["4.4.4.4", "2.2.2.2"], "ip": "2.2.2.2",
                     "updated_at": int(time.time()) - 7200})
code, entry = cf_update.decide(
    [{"ip": "2.2.2.2", "loss": 0.0, "latency": 70.0, "speed": 6.0},
     {"ip": "4.4.4.4", "loss": 0.0, "latency": 90.0, "speed": 4.0}],
    dry_run=True, state_dir=gdir19, audit=False)
assert entry["event"] == "already_best", entry

# reconcile_records against a mock CF API: patch surplus, create
# missing, delete extras, keep matching
_mock_recs = [{"id": "r1", "content": "1.1.1.1"},
              {"id": "r2", "content": "8.8.8.8"},
              {"id": "r3", "content": "7.7.7.7"}]
_calls = []
_orig = (cf_update.get_records, cf_update.patch_record,
         cf_update.create_record, cf_update.delete_record)
cf_update.get_records = lambda zid, name: list(_mock_recs)
cf_update.patch_record = lambda zid, rid, name, ip: _calls.append(
    ("patch", rid, ip))
cf_update.create_record = lambda zid, name, ip: _calls.append(
    ("create", ip))
cf_update.delete_record = lambda zid, rid: _calls.append(("delete", rid))
try:
    old = cf_update.reconcile_records("z", "t.example.com",
                                      ["1.1.1.1", "2.2.2.2"])
    assert old == ["1.1.1.1", "8.8.8.8", "7.7.7.7"], old
    assert _calls == [("patch", "r2", "2.2.2.2"), ("delete", "r3")], _calls
    _calls.clear()
    cf_update.get_records = lambda zid, name: []
    cf_update.reconcile_records("z", "t.example.com",
                                ["1.1.1.1", "2.2.2.2"])
    assert _calls == [("create", "1.1.1.1"), ("create", "2.2.2.2")], _calls
finally:
    (cf_update.get_records, cf_update.patch_record,
     cf_update.create_record, cf_update.delete_record) = _orig

# qualified cache: merge/dedupe/cap/expire, written excluded
cdir = os.path.join(TMP, "groups", "cachetest")
os.makedirs(cdir, exist_ok=True)
now19 = int(time.time())
rows_c19 = [{"ip": f"10.1.0.{i}", "latency": 50.0 + i, "speed": 5.0,
             "colo": "NRT", "loss": 0.0} for i in range(30)]
entries = run_cfst.refresh_qualified_cache(
    cdir, rows_c19, 2.0, {"10.1.0.0", "10.1.0.1"}, now=now19)
assert len(entries) == 20, len(entries)
assert "10.1.0.0" not in [e["ip"] for e in entries]
assert entries[0]["score"] >= entries[-1]["score"]
# expired entries pruned on load (8 days later)
assert run_cfst.load_qualified_cache(cdir, now=now19 + 8 * 86400) == []
assert len(run_cfst.load_qualified_cache(cdir, now=now19 + 3600)) == 20
# unqualified rows never cached
entries = run_cfst.refresh_qualified_cache(
    cdir, [{"ip": "10.2.0.1", "latency": 50.0, "speed": 1.0,
            "colo": "", "loss": 0.0}], 2.0, set(), now=now19 + 60)
assert "10.2.0.1" not in [e["ip"] for e in entries]

# priority sampling: cached IPs take <=10 slots, bands fill to 20;
# cached IP absent from filtered rows (COLO/ISP fail) not forced in
lats = [60 + i for i in range(40)] + [100 + i * 2 for i in range(30)] \
    + [160 + i * 4 for i in range(30)]
rows_p = [{"ip": f"10.3.0.{i}", "latency": float(lat), "loss": 0.0,
           "speed": 0.0} for i, lat in enumerate(lats)]
prio = [f"10.3.0.{i}" for i in range(85, 100)] + ["10.9.9.9"]
sel = cf_update.select_bands(rows_p, priority_ips=prio)
assert len(sel) == 20, len(sel)
sel_ips = [r["ip"] for r in sel]
assert all(f"10.3.0.{i}" in sel_ips for i in range(85, 95)), sel_ips
assert "10.3.0.95" not in sel_ips and "10.9.9.9" not in sel_ips
print("19 OK")

# ---------- 20. multi-station speed-test rotation (429 spread) ----------
# Station table: [group test_url] + extra lines, deduped in order;
# invalid lines collected as errors and skipped; empty extra =
# single station (behavior unchanged).
sites, errs = run_cfst.build_speed_sites(
    "https://speed.cloudflare.com/__down?bytes=50000000",
    "https://a.example.com/50mb.bin\n"
    "https://speed.cloudflare.com/__down?bytes=50000000\n"
    "ftp://bad.example.com/x, https://b.example.com:8443/50mb.bin")
assert [s["host"] for s in sites] == [
    "speed.cloudflare.com", "a.example.com", "b.example.com"], sites
assert sites[2]["port"] == 8443 and len(errs) == 1, (sites, errs)
sites1, errs1 = run_cfst.build_speed_sites(
    "https://speed.cloudflare.com/__down?bytes=50000000", "")
assert len(sites1) == 1 and not errs1
sites0, _ = run_cfst.build_speed_sites("", "")
assert sites0 == []
# URL validation rules shared with cfpool (userinfo/fragment/shell)
for bad in ("https://user:pw@a.example.com/x",
            "https://a.example.com/x#frag",
            "https://a.example.com/$(x)"):
    _s, e = run_cfst.build_speed_sites("", bad)
    assert _s == [] and len(e) == 1, bad

def _cand(ip):
    return {"ip": ip, "loss": 0.0, "latency": 50.0}

def _ok(ip, url, host, port, mt, ct):
    return {"time": 1.0, "size": 1048576.0, "speed": 1.0,
            "code": "200", "err": ""}

# Round-robin assignment order across 3 stations
sel = [_cand(f"104.16.0.{i}") for i in range(10, 17)]
logs = []
out = run_cfst.probe_candidates_rotating(
    sel, sites, _ok, 10, 3, log_fn=logs.append, group_name="g")
assert [o["site"]["host"] for o in out] == [
    "speed.cloudflare.com", "a.example.com", "b.example.com",
    "speed.cloudflare.com", "a.example.com", "b.example.com",
    "speed.cloudflare.com"], out
assert all(o["result"]["speed"] > 0 for o in out)

# 429: station cools for the round, candidate retries next station;
# later candidates never get the cooled station again
calls = []
def _flaky(ip, url, host, port, mt, ct):
    calls.append((ip, host))
    if host == "a.example.com":
        return {"time": 0.1, "size": 0.0, "speed": 0.0,
                "code": "429", "err": "HTTP 429"}
    return _ok(ip, url, host, port, mt, ct)
logs = []
out = run_cfst.probe_candidates_rotating(
    sel, sites, _flaky, 10, 3, log_fn=logs.append, group_name="g")
assert all(o["result"]["speed"] > 0 for o in out), out
assert sum(1 for _ip, h in calls if h == "a.example.com") == 1, calls
assert any("429" in l and "冷却" in l for l in logs), logs

# All stations 429: candidate fails with 429, round does not crash,
# cooled stations are not re-tried for later candidates
calls = []
def _all429(ip, url, host, port, mt, ct):
    calls.append((ip, host))
    return {"time": 0.1, "size": 0.0, "speed": 0.0,
            "code": "429", "err": "HTTP 429"}
out = run_cfst.probe_candidates_rotating(
    sel[:3], sites, _all429, 10, 3, log_fn=lambda m: None,
    group_name="g")
assert all(o["result"]["speed"] == 0 and o["result"]["code"] == "429"
           for o in out), out
assert len(calls) == 3, calls  # each station tried once total

# Non-429/403 failure: no retry on another station (403 retries
# without cooling, covered in test_403_keep_current_sandbox.py)
calls = []
def _fail(ip, url, host, port, mt, ct):
    calls.append((ip, host))
    return {"time": 0.1, "size": 0.0, "speed": 0.0,
            "code": "500", "err": "HTTP 500"}
out = run_cfst.probe_candidates_rotating(
    sel[:2], sites, _fail, 10, 3, log_fn=lambda m: None, group_name="g")
assert len(calls) == 2 and all(o["result"]["code"] == "500" for o in out)

# Pre-flight filter: unreachable station dropped, all-down -> []
alive = run_cfst.filter_speed_sites(
    sites, check_fn=lambda u: (False, "HTTP 503")
    if "a.example" in u else (True, ""),
    log_fn=lambda m: None)
assert [s["host"] for s in alive] == ["speed.cloudflare.com",
                                      "b.example.com"]
assert run_cfst.filter_speed_sites(
    sites, check_fn=lambda u: (False, "down"),
    log_fn=lambda m: None) == []
print("20 OK")

# ---------- 21. group test_url inherit / double-empty skip +
# 1.5.0 deletions (multi-stream, latency-only) + schedule list ----
_inh = run_cfst.load_groups({
    "test_url": "https://default.example.com/50mb.bin",
    "groups": [{"name": "tokyo", "test_url": "",
                "record_names": "a.example.com", "isp": "all"},
               {"name": "uswest", "test_url": "https://us.example.com/x.bin",
                "record_names": "b.example.com", "isp": "all"}]})
assert _inh[0]["test_url"] == "https://default.example.com/50mb.bin", _inh
assert _inh[1]["test_url"] == "https://us.example.com/x.bin", _inh
# double-empty: group skipped with no_test_url, other group proceeds
resolve_candidates.build_candidates = lambda **k: (
    ["104.16.0.10", "104.16.0.11"],
    {"cname": 0, "vps789": 2, "cfpool": 0, "seed": 0, "excluded": 0,
     "isp_tags": {}, "sources": {}})
_tcping.run_probes = _fake_probes
run_cfst.HISTORY_PATH = os.path.join(TMP, "history21.jsonl")
run_cfst.CACHE_PATH = os.path.join(TMP, "latency_cache21.json")
try:
    cfg = {"preferred_cnames": "", "test_url": "",
           "groups": [{"name": "tokyo", "test_url": "",
                       "record_names": "a.example.com", "isp": "all"},
                      {"name": "singapore",
                       "test_url": "https://sg.example.com/x.bin",
                       "record_names": "c.example.com", "isp": "all"}]}
    summary = run_cfst.run_round(cfg, True)
finally:
    resolve_candidates.build_candidates = _orig_build
    _tcping.run_probes = _orig_probes
by21 = {g["name"]: g for g in summary["groups"]}
assert by21["tokyo"]["event"] == "no_test_url", by21
assert "tokyo" in by21["tokyo"]["error"], by21
assert by21["singapore"]["event"] == "dry_run_would_update", by21
hist21 = [json.loads(l) for l in open(run_cfst.HISTORY_PATH) if l.strip()]
assert {r["group"]: r["event"] for r in hist21} == {
    "tokyo": "no_test_url", "singapore": "dry_run_would_update"}, hist21
# deletions are really gone from the shipped code
def _read21(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()
_model21 = _read21("src/opnsense/mvc/app/models/OPNsense/Cfst/Cfst.xml")
assert "<version>1.11.0</version>" in _model21
assert "speed_streams" not in _model21 and "run_time_1" not in _model21
assert '<entry type="ArrayField">' in _model21
assert "probe_multi" not in _read21(
    "src/opnsense/scripts/OPNsense/Cfst/speed_probe.py")
assert "run-latency" not in _read21(
    "src/opnsense/service/conf/actions.d/actions_cfst.conf")
_volt21 = _read21("src/opnsense/mvc/app/views/OPNsense/Cfst/index.volt")
assert "runLatencyAct" not in _volt21 and "speed_multi" not in _volt21
assert "grid-schedule" in _volt21 and "继承默认" in _volt21
_mig21 = _read21("src/opnsense/mvc/app/models/OPNsense/Cfst/"
                 "Migrations/M1_5_0.php")
assert "run_time_1" in _mig21 and "entries->entry->add()" in _mig21
_ctrl21 = _read21("src/opnsense/mvc/app/controllers/OPNsense/Cfst/"
                  "Api/SettingsController.php")
assert "schedule.entries.entry" in _ctrl21
assert "entry.run_time" in _ctrl21
_cron21 = _read21("src/opnsense/service/templates/OPNsense/Cfst/cfst.cron")
assert "entries" in _cron21 and "--trigger cron" in _cron21
print("21 OK")

print("ALL SANDBOX TESTS PASSED")
