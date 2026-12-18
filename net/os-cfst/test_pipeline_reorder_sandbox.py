#!/usr/bin/env python3
"""Sandbox tests: pipeline order (2026-12-18 home rounds).
precheck colo filter -> TCPing subset -> own-zone trace on the WHOLE
group subset (1034 drop) -> band sampling 20 -> speed ->
qualified <3 supplements up to 10 more from the remainder.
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

import colo_probe
import resolve_candidates
import run_cfst
import tcping

IPS = [f"104.16.0.{i}" for i in range(100)]
cur_ips = list(IPS)
trace_calls = []
speed_calls = []
qualified_idx = set()


def fake_trace_one(ip, url, timeout=5.0, connect_timeout=3.0):
    trace_calls.append((url, ip))
    if "speed.cloudflare.com" in url:
        return {"ip": ip, "colo": "NRT", "code": "200", "reason": ""}
    # own zone refuses the ten lowest-latency IPs with 1034
    if int(ip.rsplit(".", 1)[1]) < 10:
        return {"ip": ip, "colo": "", "code": "403",
                "reason": "error_1034"}
    return {"ip": ip, "colo": "NRT", "code": "200", "reason": ""}


colo_probe.trace_one = fake_trace_one
run_cfst.check_test_url = lambda url, timeout=10: (True, "")


def fake_speed(ip, url, host, port, mt, ct):
    speed_calls.append(ip)
    idx = int(ip.rsplit(".", 1)[1])
    return {"time": 1.0, "size": 52428800.0,
            "speed": 5.0 if idx in qualified_idx else 1.0,
            "code": "200", "err": ""}


run_cfst.speed_probe.probe_one = fake_speed
resolve_candidates.build_candidates = lambda **k: (
    list(cur_ips),
    {"cname": 0, "vps789": len(cur_ips), "cfpool": 0, "seed": 0,
     "excluded": 0, "isp_tags": {}, "sources": {}})


async def fake_probes(ips, *a, **k):
    return [{"ip": ip, "sent": 2, "recv": 2, "loss": 0.0,
             "latency": 10.0 + int(ip.rsplit(".", 1)[1])}
            for ip in ips]


tcping.run_probes = fake_probes

CFG = {"preferred_cnames": "", "groups": [
    {"enabled": True, "name": "jp",
     "test_url": "https://jp.example.com/x.bin",
     "record_names": "bestjp.example.com", "isp": "all",
     "colo_filter": "NRT",
     "colo_trace_url": "https://trace-jp.example.com/cdn-cgi/trace"}]}


def run_scenario(qidx, n_ips=100):
    global qualified_idx, cur_ips
    qualified_idx = set(qidx)
    cur_ips = IPS[:n_ips]
    trace_calls.clear()
    speed_calls.clear()
    tmp = tempfile.mkdtemp(prefix="cfst-pipeline-test-")
    run_cfst.STATE_DIR = tmp
    run_cfst.HISTORY_PATH = os.path.join(tmp, "history.jsonl")
    run_cfst.CACHE_PATH = os.path.join(tmp, "latency_cache.json")
    run_cfst.POOL_PATH = os.path.join(tmp, "pool.json")
    run_cfst.COLO_CACHE_PATH = os.path.join(tmp, "colo_cache.json")
    run_cfst.PRECHECK_CACHE_PATH = os.path.join(
        tmp, "colo_precheck_cache.json")
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        summary = run_cfst.run_round(CFG, True)
    hist = [json.loads(l) for l in open(run_cfst.HISTORY_PATH)
            if l.strip()]
    own = [ip for url, ip in trace_calls if "trace-jp" in url]
    return summary, buf.getvalue(), hist, own


# --- 1. subset trace all + qualified enough: no supplement ---
summary, log, hist, own = run_scenario(range(100))
print(f"1: own-trace {len(own)}, speed {len(speed_calls)}")
assert "本地清洗 1034 预筛" not in log, log
assert "管线: 候选 100 -> 预检 colo 过滤(NRT) 子集 100 -> TCPing 合格 100" in log, log
assert "trace 子集判 1034 -> 分档抽样 20 -> 测速" in log, log
# whole group subset traced (100), 1034 ten dropped, sample 20
assert len(own) == 100, own
assert len(speed_calls) == 20, speed_calls
assert all(int(ip.rsplit(".", 1)[1]) >= 10 for ip in speed_calls)
assert "trace 二验: 子集探 100 个" in log and "1034 剔 10" in log, log
assert "剩 90 个" in log and "不补测" in log, log
assert hist[0]["trace_probed"] == 100, hist
assert hist[0]["trace_1034"] == 10, hist
assert hist[0]["speed_supplement"] == 0, hist
assert summary["groups"][0]["event"] == "dry_run_would_update", summary
print("1 subset-trace-all + no supplement OK")

# --- 2. qualified too few (1 of 20): supplement 10 remainder ---
# band-sampled batch: idx 10..23 + 90..95; only idx10 qualifies
# there, supplement (next band picks) includes idx30/96.
summary, log, hist, own = run_scenario({10, 30, 96})
print(f"2: own-trace {len(own)}, speed {len(speed_calls)}")
assert len(own) == 100, own
assert len(speed_calls) == 30, speed_calls
assert "测速达标 1 个 (<3" in log and "补测剩余 10 个" in log, log
assert "补测后达标 3 个" in log, log
supp = speed_calls[20:]
assert not set(supp) & set(speed_calls[:20]), supp
assert all(int(ip.rsplit(".", 1)[1]) >= 10 for ip in supp), supp
assert hist[0]["speed_probed"] == 30, hist
assert hist[0]["speed_qualified"] == 3, hist
assert hist[0]["speed_supplement"] == 10, hist
print("2 supplement-10 OK")

# --- 3. exactly 3 qualified: threshold met, no supplement ---
summary, log, hist, own = run_scenario({10, 11, 12})
print(f"3: own-trace {len(own)}, speed {len(speed_calls)}")
assert len(speed_calls) == 20, speed_calls
assert "测速达标 3 个 (>=3), 不补测" in log, log
assert hist[0]["speed_supplement"] == 0, hist
print("3 threshold-met OK")
# --- 4. small subset (trace-verified 15 <=20): all probed,
# no remainder, no supplement even though qualified <3 ---
summary, log, hist, own = run_scenario({10}, n_ips=25)
print(f"4: own-trace {len(own)}, speed {len(speed_calls)}")
assert len(own) == 25, own
assert len(speed_calls) == 15, speed_calls
assert "trace 后 15 个, 全测" in log, log
assert "trace 后子集 15 个 (<=20) 已全测, 无剩余候选, 不补测" in log, log
assert hist[0]["speed_supplement"] == 0, hist
print("4 small-subset all-probed no-supplement OK")
print("ALL OK")
