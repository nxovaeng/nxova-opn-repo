#!/usr/bin/env python3
"""Sandbox tests: debounce fill-second + speed negative cache.

1. decide(): current set 1 record, target top-2, new best latency
   advantage <20% -> fill proceeds (debounce/cooldown do not block
   completing the set); current 2 records switching the primary
   with <20% advantage still debounce-blocked.
2. probe_candidates_rotating all_sites_failed flag: all-403 marks,
   403-then-success / 429-then-success / all-429 / first-station
   timeout with untried stations do not.
3. speed_dead persistence in latency_cache.json: load prunes
   expired/non-candidate, save_latency_cache preserves marks,
   deleting the file (clear-latency-cache) clears them.
Run from the plugin dir (net/os-cfst). No network."""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "src", "opnsense", "scripts", "OPNsense", "Cfst")
sys.path.insert(0, SCRIPTS)
os.chdir(SCRIPTS)

import cf_update
import run_cfst

TMP = tempfile.mkdtemp(prefix="cfst-fill-dead-test-")
print("tmp:", TMP)

# ---------- decide(): fill second vs debounce ----------
cf_calls = []
cf_records = []


def fake_cf_api(method, path, body=None, max_retries=3):
    cf_calls.append((method, path, body))
    if method == "GET" and path.startswith("/zones?name="):
        return [{"id": "zone-1"}]
    if method == "GET" and "/dns_records" in path:
        return list(cf_records)
    return {"id": "rec-x"}


def write_calls():
    return [c for c in cf_calls if c[0] in ("PATCH", "POST", "DELETE")]


orig_cf_api, orig_log = cf_update.cf_api, cf_update.log
cf_update.cf_api = fake_cf_api
logs = []
cf_update.log = logs.append
cf_update.set_config({
    "CF_API_TOKEN": "test-token", "CF_ZONE_NAME": "example.com",
    "CF_ZONE_ID": "", "CF_RECORD_NAME": "", "CF_RECORD_TTL": "1",
    "UPDATE_ENABLED": "true", "MIN_IMPROVE_RATIO": "0.20",
    "UPDATE_COOLDOWN_SECONDS": "3600", "SPEED_MIN": "2.0",
    "LOSS_MAX": "0.2", "NOTIFY_URL": "",
})

_case = [0]


def decide_case(rows, cur_ips, dry=False, updated_ago=7200):
    _case[0] += 1
    sdir = os.path.join(TMP, f"state{_case[0]}")
    os.makedirs(sdir, exist_ok=True)
    cf_update.save_json(os.path.join(sdir, "current.json"), {
        "ips": cur_ips, "ip": cur_ips[0],
        "updated_at": int(time.time()) - updated_ago})
    cf_calls.clear()
    logs.clear()
    code, entry = cf_update.decide(
        rows, dry_run=dry, state_dir=sdir, audit=False,
        record_names=["bestjp.example.com"])
    assert code == 0, entry
    return sdir, entry


# bestjp shape: current .88 96ms single record; new top-2 .129 94ms
# / .161 97ms, all qualified. 94 vs 96 = 2% advantage < 20%.
ROWS = [
    {"ip": "172.64.229.88", "loss": 0.0, "latency": 96.0, "speed": 10.0},
    {"ip": "172.64.229.129", "loss": 0.0, "latency": 94.0, "speed": 18.15},
    {"ip": "172.64.229.161", "loss": 0.0, "latency": 97.0, "speed": 17.84},
    {"ip": "172.64.229.173", "loss": 0.0, "latency": 93.0, "speed": 16.18},
]

try:
    # 1. cur 1 record -> fill top-2 despite <20% advantage
    cf_records = [{"id": "rec-cur", "content": "172.64.229.88"}]
    sdir, entry = decide_case(ROWS, ["172.64.229.88"])
    assert entry["event"] == "updated", entry
    assert entry.get("fill_second") is True, entry
    assert len(entry["written_ips"]) == 2, entry
    assert entry["written_ips"][0] == "172.64.229.129", entry
    assert any("补齐" in l for l in logs), logs
    state = json.load(open(os.path.join(sdir, "current.json")))
    assert len(state["ips"]) == 2, state
    print("1 fill second past debounce OK")

    # 2. fill also bypasses cooldown (updated 60s ago)
    cf_records = [{"id": "rec-cur", "content": "172.64.229.88"}]
    _sdir, entry = decide_case(ROWS, ["172.64.229.88"], updated_ago=60)
    assert entry["event"] == "updated", entry
    print("2 fill bypasses cooldown OK")

    # 3. cur 2 records, primary switch <20% -> still debounce
    cf_records = [{"id": "r1", "content": "172.64.229.88"},
                  {"id": "r2", "content": "172.64.229.173"}]
    _sdir, entry = decide_case(ROWS, ["172.64.229.88", "172.64.229.173"])
    assert entry["event"] == "improve_below_threshold", entry
    assert not write_calls(), cf_calls
    print("3 primary switch still debounced OK")

    # 4. cur 2 records inside cooldown, primary unchanged second
    # rotates -> cooldown still applies (fill only when short)
    rows_rot = [
        {"ip": "172.64.229.129", "loss": 0.0, "latency": 94.0,
         "speed": 18.15},
        {"ip": "172.64.229.161", "loss": 0.0, "latency": 97.0,
         "speed": 17.84},
        {"ip": "172.64.229.173", "loss": 0.0, "latency": 93.0,
         "speed": 16.18},
    ]
    _sdir, entry = decide_case(
        rows_rot, ["172.64.229.129", "172.64.229.173"], updated_ago=60)
    assert entry["event"] == "cooldown", entry
    assert not write_calls(), cf_calls
    print("4 cooldown regression OK")

    # 5. dry-run fill: would update, log explains fill
    cf_records = [{"id": "rec-cur", "content": "172.64.229.88"}]
    _sdir, entry = decide_case(ROWS, ["172.64.229.88"], dry=True)
    assert entry["event"] == "dry_run_would_update", entry
    assert any("补齐" in l for l in logs), logs
    assert not write_calls(), cf_calls
    print("5 dry-run fill OK")
finally:
    cf_update.cf_api = orig_cf_api
    cf_update.log = orig_log

# ---------- all_sites_failed flag ----------
sites, errs = run_cfst.build_speed_sites(
    "https://speed.cloudflare.com/__down?bytes=50000000",
    "https://st-a.example.com/512m\nhttps://st-b.example.com/512m")
assert len(sites) == 3 and not errs
HOSTS = [s["host"] for s in sites]


def _cand(ip):
    return {"ip": ip, "loss": 0.0, "latency": 50.0}


def _ok(ip, url, host, port, mt, ct):
    return {"time": 1.0, "size": 1048576.0, "speed": 1.0,
            "code": "200", "err": ""}


def _res(code):
    return {"time": 0.1, "size": 0.0, "speed": 0.0,
            "code": code, "err": f"HTTP {code}"}


def probe1(fn, ip="172.65.233.206"):
    out = run_cfst.probe_candidates_rotating(
        [_cand(ip)], sites, fn, 10, 3, log_fn=lambda m: None,
        group_name="g")
    return out[0]


# 6. all stations 403 -> mark
o = probe1(lambda *a: _res("403"))
assert o["all_sites_failed"] is True and o["codes"] == ["403"] * 3, o
print("6 all-403 marks OK")

# 7. 403 then success / 429 then success -> no mark
o = probe1(lambda ip, url, host, *a: _res("403")
           if host == HOSTS[0] else _ok(ip, url, host, *a))
assert o["all_sites_failed"] is False and o["result"]["speed"] > 0, o
o = probe1(lambda ip, url, host, *a: _res("429")
           if host == HOSTS[0] else _ok(ip, url, host, *a))
assert o["all_sites_failed"] is False and o["result"]["speed"] > 0, o
print("7 retry-success no mark OK")

# 8. all 429 -> station problem, no mark; later candidate with all
# stations pre-cooled -> no mark either
out = run_cfst.probe_candidates_rotating(
    [_cand("1.0.0.1"), _cand("1.0.0.2")], sites,
    lambda *a: _res("429"), 10, 3, log_fn=lambda m: None, group_name="g")
assert [o["all_sites_failed"] for o in out] == [False, False], out
print("8 all-429 no mark OK")

# 9. first-station timeout, other stations untried -> no mark
o = probe1(lambda *a: _res("000"))
assert o["all_sites_failed"] is False and o["codes"] == ["000"], o
# 403, 403, timeout on last station -> every station failed -> mark
o = probe1(lambda ip, url, host, *a: _res("000")
           if host == HOSTS[2] else _res("403"))
assert o["all_sites_failed"] is True, o
print("9 partial vs full failure OK")

# ---------- speed_dead persistence ----------
run_cfst.CACHE_PATH = os.path.join(TMP, "latency_cache.json")
now = time.time()
run_cfst.save_speed_dead({"172.65.233.206": now,
                          "1.0.0.9": now - 90000,      # expired
                          "9.9.9.9": now})             # not candidate
loaded = run_cfst.load_speed_dead(["172.65.233.206", "1.0.0.9"], 86400)
assert list(loaded) == ["172.65.233.206"], loaded
print("10 load prunes expired/non-candidate OK")

# save_latency_cache rewrite preserves marks
run_cfst.save_latency_cache(
    [{"ip": "172.65.233.206", "sent": 2, "recv": 2, "loss": 0.0,
      "latency": 50.0}], dead={})
loaded = run_cfst.load_speed_dead(["172.65.233.206"], 86400)
assert "172.65.233.206" in loaded, loaded
cache = json.load(open(run_cfst.CACHE_PATH))
assert cache["results"] and "speed_dead" in cache, cache
print("11 latency-cache rewrite preserves marks OK")

# clear latency cache (delete file) clears marks too
os.unlink(run_cfst.CACHE_PATH)
assert run_cfst.load_speed_dead(["172.65.233.206"], 86400) == {}
print("12 clear cache clears marks OK")

print("ALL OK")
