#!/usr/bin/env python3
"""Sandbox tests: pipeline reorder (2026-12-18 home round).
TCPing -> precheck colo filter -> band sampling -> own-zone
trace on sampled subset only (1034 drop + refill) -> speed.
No global/union 1034 prescreen tracing the whole pool."""
import contextlib
import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "src", "opnsense", "scripts",
                       "OPNsense", "Cfst")
sys.path.insert(0, SCRIPTS)
os.chdir(SCRIPTS)
TMP = tempfile.mkdtemp(prefix="cfst-pipeline-test-")
print("tmp:", TMP)

import colo_probe
import resolve_candidates
import run_cfst
import tcping

IPS = [f"104.16.0.{i}" for i in range(100)]
trace_calls = []
speed_calls = []


def fake_trace_one(ip, url, timeout=5.0, connect_timeout=3.0):
    trace_calls.append((url, ip))
    if "speed.cloudflare.com" in url:
        return {"ip": ip, "colo": "NRT", "code": "200", "reason": ""}
    # own zone refuses the ten lowest-latency picks with 1034
    if int(ip.rsplit(".", 1)[1]) < 10:
        return {"ip": ip, "colo": "", "code": "403",
                "reason": "error_1034"}
    return {"ip": ip, "colo": "NRT", "code": "200", "reason": ""}


colo_probe.trace_one = fake_trace_one
run_cfst.check_test_url = lambda url, timeout=10: (True, "")


def fake_speed(ip, url, host, port, mt, ct):
    speed_calls.append(ip)
    return {"time": 1.0, "size": 52428800.0, "speed": 5.0,
            "code": "200", "err": ""}


run_cfst.speed_probe.probe_one = fake_speed
resolve_candidates.build_candidates = lambda **k: (
    list(IPS),
    {"cname": 0, "vps789": len(IPS), "cfpool": 0, "seed": 0,
     "excluded": 0, "isp_tags": {}, "sources": {}})


async def fake_probes(ips, *a, **k):
    return [{"ip": ip, "sent": 2, "recv": 2, "loss": 0.0,
             "latency": 10.0 + int(ip.rsplit(".", 1)[1])}
            for ip in ips]


tcping.run_probes = fake_probes
run_cfst.STATE_DIR = TMP
run_cfst.HISTORY_PATH = os.path.join(TMP, "history.jsonl")
run_cfst.CACHE_PATH = os.path.join(TMP, "latency_cache.json")
run_cfst.POOL_PATH = os.path.join(TMP, "pool.json")
run_cfst.COLO_CACHE_PATH = os.path.join(TMP, "colo_cache.json")
run_cfst.PRECHECK_CACHE_PATH = os.path.join(
    TMP, "colo_precheck_cache.json")

cfg = {"preferred_cnames": "", "groups": [
    {"enabled": True, "name": "jp",
     "test_url": "https://jp.example.com/x.bin",
     "record_names": "bestjp.example.com", "isp": "all",
     "colo_filter": "NRT",
     "colo_trace_url": "https://trace-jp.example.com/cdn-cgi/trace"}]}
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    summary = run_cfst.run_round(cfg, True)
log = buf.getvalue()
own = [ip for url, ip in trace_calls if "trace-jp" in url]
print(f"own-trace probed {len(own)}, speed probed {len(speed_calls)}")
assert "本地清洗 1034 预筛" not in log, log
assert "管线: TCPing 合格 100 -> 预检 colo 过滤(NRT) 100" in log, log
# sampled 20, 1034 drops refill: bounded probes, far below pool 100
assert 20 < len(own) <= 35, own
assert len(speed_calls) == 20, speed_calls
assert all(int(ip.rsplit(".", 1)[1]) >= 10 for ip in speed_calls)
assert "trace 二验:" in log and "1034 剔" in log and "补抽" in log, log
hist = [json.loads(l) for l in open(run_cfst.HISTORY_PATH) if l.strip()]
assert hist[0]["trace_probed"] == len(own), hist
assert hist[0]["trace_1034"] >= 1, hist
assert summary["groups"][0]["event"] == "dry_run_would_update", summary
print("ALL OK")
