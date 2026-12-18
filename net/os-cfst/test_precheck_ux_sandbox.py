#!/usr/bin/env python3
"""Sandbox tests: COLO precheck UX (pool precheck_colo, per-group
precheck log line, auto-precheck when cache missing/expired,
precheck-only round own log type). Run from plugin dir."""
import contextlib
import io
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "src", "opnsense", "scripts",
                       "OPNsense", "Cfst")
sys.path.insert(0, SCRIPTS)
os.chdir(SCRIPTS)
TMP = tempfile.mkdtemp(prefix="cfst-precheck-ux-test-")
print("tmp:", TMP)

import colo_probe
import resolve_candidates
import run_cfst
import runlog
import tcping

trace_calls = []


def fake_trace_one(ip, url, timeout=5.0, connect_timeout=3.0):
    trace_calls.append((url, ip))
    if "speed.cloudflare.com" in url:
        colo = "NRT" if ip.endswith(".10") else "SIN"
        return {"ip": ip, "colo": colo, "code": "200", "reason": ""}
    colo = "NRT" if "jp" in url else "LAX"
    return {"ip": ip, "colo": colo, "code": "200", "reason": ""}


colo_probe.trace_one = fake_trace_one
run_cfst.check_test_url = lambda url, timeout=10: (True, "")
run_cfst.speed_probe.probe_one = lambda ip, url, host, port, mt, ct: {
    "time": 1.0, "size": 52428800.0, "speed": 5.0, "code": "200",
    "err": ""}
resolve_candidates.build_candidates = lambda **k: (
    ["104.16.0.10", "104.16.0.11"],
    {"cname": 0, "vps789": 2, "cfpool": 0, "seed": 0,
     "excluded": 0, "isp_tags": {}, "sources": {}})


async def fake_probes(ips, *a, **k):
    return [{"ip": ip, "sent": 4, "recv": 4, "loss": 0.0,
             "latency": 10.0} for ip in ips]


tcping.run_probes = fake_probes


def fresh_state(name):
    d = os.path.join(TMP, name)
    os.makedirs(d, exist_ok=True)
    run_cfst.STATE_DIR = d
    run_cfst.HISTORY_PATH = os.path.join(d, "history.jsonl")
    run_cfst.CACHE_PATH = os.path.join(d, "latency_cache.json")
    run_cfst.POOL_PATH = os.path.join(d, "pool.json")
    run_cfst.COLO_CACHE_PATH = os.path.join(d, "colo_cache.json")
    run_cfst.PRECHECK_CACHE_PATH = os.path.join(
        d, "colo_precheck_cache.json")
    trace_calls.clear()
    return d


def cfg():
    return {"preferred_cnames": "", "local_clean_enabled": False,
            "groups": [
                {"enabled": True, "name": "jp",
                 "test_url": "https://jp.example.com/x.bin",
                 "record_names": "bestjp.example.com", "isp": "all",
                 "colo_filter": "NRT",
                 "colo_trace_url":
                     "https://trace-jp.example.com/cdn-cgi/trace"},
                {"enabled": True, "name": "us",
                 "test_url": "https://us.example.com/x.bin",
                 "record_names": "bestus.example.com", "isp": "all",
                 "colo_filter": "LAX",
                 "colo_trace_url":
                     "https://trace-us.example.com/cdn-cgi/trace"}]}


def run_captured(**kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        summary = run_cfst.run_round(cfg(), True, **kw)
    return summary, buf.getvalue()


def hist_rows():
    return [json.loads(l) for l in open(run_cfst.HISTORY_PATH)
            if l.strip()]


def pool_rows():
    return {r["ip"]: r for r in
            json.load(open(run_cfst.POOL_PATH))["ips"]}


def calls_for(fragment):
    return sorted(ip for url, ip in trace_calls if fragment in url)


# 1. cache missing -> formal single-group round auto-prechecks,
#    pool.json carries precheck_colo, group log shows hit/subset
fresh_state("s1")
summary, log = run_captured(only_group="jp")
assert "自动预检更新一次" in log, log
assert calls_for("speed.cloudflare.com") == \
    ["104.16.0.10", "104.16.0.11"], trace_calls
assert calls_for("trace-jp") == ["104.16.0.10"], trace_calls
assert "[jp] COLO 预检: 命中 2 / 未知 0 / 筛后子集 1" in log, log
rows = pool_rows()
assert rows["104.16.0.10"]["precheck_colo"] == "NRT", rows
assert rows["104.16.0.11"]["precheck_colo"] == "SIN", rows
hist = [r for r in hist_rows() if r.get("group") == "jp"]
assert hist and hist[0]["precheck_hit"] == 2, hist
assert hist[0]["precheck_unknown"] == 0, hist
assert hist[0]["precheck_subset"] == 1, hist
print("1 auto-precheck on missing cache + pool + group log OK")

# 2. fresh cache -> no auto, official not re-probed, groups reuse
trace_calls.clear()
os.unlink(run_cfst.COLO_CACHE_PATH)
summary, log = run_captured()
assert "自动预检" not in log, log
assert calls_for("speed.cloudflare.com") == [], trace_calls
assert "[jp] COLO 预检: 命中 2" in log, log
assert "[us] COLO 预检: 命中 2 / 未知 0 / 筛后子集 0" in log, log
print("2 fresh cache reuse OK")

# 3. expired cache -> auto-precheck force refresh
data = json.load(open(run_cfst.PRECHECK_CACHE_PATH))
for ent in data["speed.cloudflare.com"].values():
    ent["ts"] -= 25 * 3600
json.dump(data, open(run_cfst.PRECHECK_CACHE_PATH, "w"))
trace_calls.clear()
summary, log = run_captured(only_group="jp")
assert "自动预检更新一次" in log, log
assert calls_for("speed.cloudflare.com") == \
    ["104.16.0.10", "104.16.0.11"], trace_calls
print("3 auto-precheck on expired cache OK")

# 4. precheck failure -> fail-open full own-trace, round proceeds
fresh_state("s4")
_orig = colo_probe.trace_one


def failing_official(ip, url, timeout=5.0, connect_timeout=3.0):
    trace_calls.append((url, ip))
    if "speed.cloudflare.com" in url:
        return {"ip": ip, "colo": "", "code": "0",
                "reason": "timeout"}
    return {"ip": ip, "colo": "NRT", "code": "200", "reason": ""}


colo_probe.trace_one = failing_official
summary, log = run_captured(only_group="jp")
colo_probe.trace_one = _orig
assert "回落组内抽样后 trace 二验" in log, log
assert calls_for("trace-jp") == ["104.16.0.10", "104.16.0.11"], \
    trace_calls
assert "[jp] COLO 预检: 无可用预检结果" in log, log
by = {x["name"]: x["event"] for x in summary["groups"]}
assert by["jp"] == "dry_run_would_update", by
print("4 precheck failure fail-open OK")

# 5. precheck-only round: pool precheck_colo + own log type
fresh_state("s5")
summary, log = run_captured(precheck_only=True)
assert summary["event"] == "colo_precheck", summary
rows = pool_rows()
assert rows["104.16.0.10"]["precheck_colo"] == "NRT", rows
hist = hist_rows()
assert hist[0]["mode"] == "precheck", hist
logs_dir = os.path.join(TMP, "logs")
os.makedirs(logs_dir)
rid = runlog.make_run_id("precheck", "manual", logs_dir,
                         now=time.time())
assert "-precheck-manual" in rid, rid
assert runlog.valid_run_id(rid)
open(os.path.join(logs_dir, rid + ".log"), "w").write("x\n")
assert runlog.latest_log(logs_dir)[0] == rid
assert runlog.log_path(logs_dir, rid).endswith(rid + ".log")
print("5 precheck-only pool + log type OK")

# 6. volt: pool tab precheck column + colo filter wired
volt = open(os.path.join(
    HERE, "src", "opnsense", "mvc", "app", "views", "OPNsense",
    "Cfst", "index.volt")).read()
assert "precheck_colo" in volt and "poolColo" in volt
assert "预检 COLO" in volt
print("6 volt pool precheck column/filter OK")
print("ALL OK")
