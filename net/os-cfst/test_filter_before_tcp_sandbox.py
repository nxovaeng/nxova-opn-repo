#!/usr/bin/env python3
"""Sandbox tests: screen before TCPing (2026-12-19).
Pool -> precheck colo grouping (cache hits screen, unknown
fail-open) -> group colo_filter subset -> TCPing only the union
of runnable groups' subsets -> own trace 1034 -> sample/speed.
No-whitelist group subset = whole pool. Precheck-only round
still whole-pool wide-gate + official trace."""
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
TMP = tempfile.mkdtemp(prefix="cfst-filter-tcp-test-")

import colo_probe
import resolve_candidates
import run_cfst
import tcping

IPS = [f"104.16.0.{i}" for i in range(100)]
tcp_calls = []
trace_calls = []
dead_tcp = set()


def fake_trace_one(ip, url, timeout=5.0, connect_timeout=3.0):
    trace_calls.append((url, ip))
    if "speed.cloudflare.com" in url:
        return {"ip": ip, "colo": "NRT", "code": "200", "reason": ""}
    colo = "NRT" if "jp" in url else "LAX"
    return {"ip": ip, "colo": colo, "code": "200", "reason": ""}


colo_probe.trace_one = fake_trace_one
run_cfst.check_test_url = lambda url, timeout=10: (True, "")
run_cfst.speed_probe.probe_one = lambda ip, url, host, port, mt, ct: {
    "time": 1.0, "size": 52428800.0, "speed": 5.0, "code": "200",
    "err": ""}
resolve_candidates.build_candidates = lambda **k: (
    list(IPS),
    {"cname": 0, "vps789": len(IPS), "cfpool": 0, "seed": 0,
     "excluded": 0, "isp_tags": {}, "sources": {}})


async def fake_probes(ips, *a, **k):
    tcp_calls.append(list(ips))
    return [{"ip": ip, "sent": 2, "recv": 2, "loss": 0.0,
             "latency": 50.0} for ip in ips if ip not in dead_tcp]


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
    tcp_calls.clear()
    trace_calls.clear()
    dead_tcp.clear()
    return d


def seed_precheck(mapping):
    now = time.time()
    json.dump({"speed.cloudflare.com": {
        ip: {"colo": colo, "ts": now} for ip, colo in mapping.items()}},
        open(run_cfst.PRECHECK_CACHE_PATH, "w"))


def group(name, codes):
    return {"enabled": True, "name": name,
            "test_url": f"https://{name}.example.com/x.bin",
            "record_names": f"best{name}.example.com", "isp": "all",
            "colo_filter": codes,
            "colo_trace_url":
                f"https://trace-{name}.example.com/cdn-cgi/trace"}


def run_cfg(groups, **kw):
    cfg = {"preferred_cnames": "", "local_clean_enabled": False,
           "groups": groups}
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        summary = run_cfst.run_round(cfg, True, **kw)
    return summary, buf.getvalue()


# 1. cache: 30 NRT + 60 SIN known, 10 unknown. jp(NRT) subset
#    40, us(LAX) subset 10 (unknown only), TCP union = 40 not 100.
fresh_state("s1")
seed_precheck({**{IPS[i]: "NRT" for i in range(30)},
               **{IPS[i]: "SIN" for i in range(30, 90)}})
summary, log = run_cfg([group("jp", "NRT"), group("us", "LAX")])
assert len(tcp_calls) == 1 and len(tcp_calls[0]) == 40, tcp_calls
assert set(tcp_calls[0]) == set(IPS[:30]) | set(IPS[90:]), tcp_calls
assert "预检 colo 分组先筛: 候选 100 个, 缓存命中 90, 未知保留 10" in log, log
assert "jp 子集 40(NRT), us 子集 10(LAX)" in log, log
assert "TCPing 目标并集去重 40 个" in log, log
assert "[jp] COLO 预检: 命中 90 / 未知 10 / 筛后子集 40" in log, log
# official trace not probed for misses; own trace only subsets
assert not [1 for u, _ in trace_calls if "speed.cloudflare" in u]
assert len([1 for u, _ in trace_calls if "trace-jp" in u]) == 40
assert len([1 for u, _ in trace_calls if "trace-us" in u]) == 10
print("1 screen-before-tcp union OK")

# 2. latency cache scoped to subset; non-subset results/dead kept
cache = json.load(open(run_cfst.CACHE_PATH))
assert set(cache["results"]) == set(IPS[:30]) | set(IPS[90:]), cache
# seed a fresh result + dead mark outside next subset, rerun jp
now = time.time()
cache["results"][IPS[50]] = {"ip": IPS[50], "sent": 2, "recv": 2,
                             "loss": 0.0, "latency": 80.0, "ts": now}
cache["dead"] = {IPS[51]: now}
json.dump(cache, open(run_cfst.CACHE_PATH, "w"))
tcp_calls.clear()
summary, log = run_cfg([group("jp", "NRT")], only_group="jp")
# subset all latency-cached: no TCP probe at all
assert tcp_calls == [], tcp_calls
cache = json.load(open(run_cfst.CACHE_PATH))
assert IPS[50] in cache["results"], cache
assert cache["dead"].get(IPS[51]) == now, cache
print("2 subset latency cache + preserve OK")

# 3. no-whitelist group: subset = whole pool, TCP all
fresh_state("s3")
seed_precheck({IPS[i]: "SIN" for i in range(90)})
summary, log = run_cfg([group("any", "")])
assert len(tcp_calls[0]) == 100, tcp_calls
assert "any 子集 100(未设白名单=全量)" in log, log
print("3 no-whitelist full pool OK")

# 4. no precheck cache: unknown all retained, TCP all, then
#    auto-precheck repopulates cache for later rounds
fresh_state("s4")
summary, log = run_cfg([group("jp", "NRT")])
assert len(tcp_calls[0]) == 100, tcp_calls
assert "未知保留 100" in log and "自动预检更新一次" in log, log
assert len([1 for u, _ in trace_calls
            if "speed.cloudflare" in u]) == 100
print("4 no-cache fail-open + auto-precheck OK")

# 5. all known mismatch: subset empty, no TCP, colo_empty skip
fresh_state("s5")
seed_precheck({ip: "SIN" for ip in IPS})
summary, log = run_cfg([group("jp", "NRT")])
assert tcp_calls == [], tcp_calls
assert summary["groups"][0]["event"] == "colo_empty", summary
print("5 screened-empty colo_empty OK")

# 6. precheck-only: whole pool TCP wide gate + official refresh
fresh_state("s6")
summary, log = run_cfg([group("jp", "NRT")], precheck_only=True)
assert len(tcp_calls[0]) == 100, tcp_calls
assert summary["event"] == "colo_precheck", summary
assert len([1 for u, _ in trace_calls
            if "speed.cloudflare" in u]) == 100
print("6 precheck-only unchanged OK")
print("ALL OK")
