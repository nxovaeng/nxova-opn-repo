#!/usr/bin/env python3
"""Sandbox tests for os-cfst 403 station retry + below-speed-min
keep-current decision.

403 from a speed station is an IP x zone property (the edge judges
IP usability per SNI zone), so the candidate retries on the next
station without cooling it (unlike 429 rate-limiting). And when
nobody meets SPEED_MIN, decide() keeps the current records instead
of writing the fastest-but-bad IP over a working one, unless there
is no current record or the current IP is dead (escape fallback).
Run from the plugin dir (net/os-cfst). No network: probe_fn and the
Cloudflare API are monkeypatched, state lives in /tmp."""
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

TMP = tempfile.mkdtemp(prefix="cfst-403-keep-test-")
print("tmp:", TMP)

sites, errs = run_cfst.build_speed_sites(
    "https://speed.cloudflare.com/__down?bytes=50000000",
    "https://st-a.example.com/512m\nhttps://st-b.example.com/512m")
assert len(sites) == 3 and not errs, (sites, errs)
HOSTS = [s["host"] for s in sites]


def _cand(ip):
    return {"ip": ip, "loss": 0.0, "latency": 50.0}


def _ok(ip, url, host, port, mt, ct):
    return {"time": 1.0, "size": 1048576.0, "speed": 1.0,
            "code": "200", "err": ""}


def _res(code):
    return {"time": 0.1, "size": 0.0, "speed": 0.0,
            "code": code, "err": f"HTTP {code}"}


# ---------- 1. 403 retries on next station and succeeds ----------
calls = []
def _403_first(ip, url, host, port, mt, ct):
    calls.append((ip, host))
    return _res("403") if host == HOSTS[0] else _ok(ip, url, host, port, mt, ct)

logs = []
out = run_cfst.probe_candidates_rotating(
    [_cand("104.16.0.10")], sites, _403_first, 10, 3,
    log_fn=logs.append, group_name="g")
assert out[0]["result"]["speed"] > 0, out
assert out[0]["site"]["host"] == HOSTS[1], out
assert calls == [("104.16.0.10", HOSTS[0]), ("104.16.0.10", HOSTS[1])], calls
assert any("403" in l and "换站重试" in l for l in logs), logs
print("1 403 retry succeeds OK")

# ---------- 2. 403 does not cool the station ----------
# HOSTS[0] 403s only for one IP; later candidates round-robin back
# onto it and measure fine there.
calls = []
def _403_one_ip(ip, url, host, port, mt, ct):
    calls.append((ip, host))
    if host == HOSTS[0] and ip == "104.16.0.10":
        return _res("403")
    return _ok(ip, url, host, port, mt, ct)

sel = [_cand(f"104.16.0.{i}") for i in range(10, 17)]
out = run_cfst.probe_candidates_rotating(
    sel, sites, _403_one_ip, 10, 3, log_fn=lambda m: None, group_name="g")
assert all(o["result"]["speed"] > 0 for o in out), out
a_calls = [c for c in calls if c[1] == HOSTS[0]]
assert len(a_calls) > 1, calls  # station reused after the 403
assert any(o["site"]["host"] == HOSTS[0] for o in out[1:]), out
print("2 403 no cooldown OK")

# ---------- 3. all stations 403 -> candidate fails as 403 ----------
calls = []
def _all403(ip, url, host, port, mt, ct):
    calls.append((ip, host))
    return {"time": 0.1, "size": 0.0, "speed": 0.0, "code": "403",
            "err": "HTTP 403 (边缘 IP 限制/商用段拒绝)"}

out = run_cfst.probe_candidates_rotating(
    sel[:2], sites, _all403, 10, 3, log_fn=lambda m: None, group_name="g")
assert len(calls) == 6, calls  # each candidate tries every station once
for o in out:
    assert o["result"]["speed"] == 0 and o["result"]["code"] == "403", o
    assert "全部测速站均 403" in o["result"]["err"], o
# single station: behaviour unchanged (one try, original err, no log)
logs = []
out = run_cfst.probe_candidates_rotating(
    sel[:1], sites[:1], _all403, 10, 3, log_fn=logs.append, group_name="g")
assert out[0]["result"]["code"] == "403", out
assert out[0]["result"]["err"] == "HTTP 403 (边缘 IP 限制/商用段拒绝)", out
assert logs == [], logs
# mixed 403/429/403: final err is not rewritten to all-403
def _mixed(ip, url, host, port, mt, ct):
    return _res("429" if host == HOSTS[1] else "403")
out = run_cfst.probe_candidates_rotating(
    sel[:1], sites, _mixed, 10, 3, log_fn=lambda m: None, group_name="g")
assert out[0]["result"]["code"] == "403", out
assert "全部测速站均 403" not in out[0]["result"]["err"], out
print("3 all-403 failure OK")

# ---------- 4. 429 behaviour unchanged (cool + retry) ----------
calls = []
def _429_first(ip, url, host, port, mt, ct):
    calls.append((ip, host))
    return _res("429") if host == HOSTS[1] else _ok(ip, url, host, port, mt, ct)

logs = []
out = run_cfst.probe_candidates_rotating(
    sel, sites, _429_first, 10, 3, log_fn=logs.append, group_name="g")
assert all(o["result"]["speed"] > 0 for o in out), out
assert sum(1 for _ip, h in calls if h == HOSTS[1]) == 1, calls
assert any("429" in l and "冷却" in l for l in logs), logs
# all stations 429: each station tried once total, then cooled
calls = []
def _all429(ip, url, host, port, mt, ct):
    calls.append((ip, host))
    return _res("429")
out = run_cfst.probe_candidates_rotating(
    sel[:3], sites, _all429, 10, 3, log_fn=lambda m: None, group_name="g")
assert all(o["result"]["code"] == "429" for o in out), out
assert len(calls) == 3, calls
# other failures still not retried
calls = []
def _500(ip, url, host, port, mt, ct):
    calls.append((ip, host))
    return _res("500")
out = run_cfst.probe_candidates_rotating(
    sel[:2], sites, _500, 10, 3, log_fn=lambda m: None, group_name="g")
assert len(calls) == 2 and all(o["result"]["code"] == "500" for o in out)
print("4 429 regression OK")

# ---------- decide(): below SPEED_MIN keep-current ----------
cf_calls = []
cf_records = []  # what GET dns_records returns (per case)


def fake_cf_api(method, path, body=None, max_retries=3):
    cf_calls.append((method, path, body))
    if method == "GET" and path.startswith("/zones?name="):
        return [{"id": "zone-1"}]
    if method == "GET" and "/dns_records" in path:
        return list(cf_records)
    return {"id": "rec-x"}


def write_calls():
    return [c for c in cf_calls if c[0] in ("PATCH", "POST", "DELETE")]


orig_cf_api = cf_update.cf_api
orig_log = cf_update.log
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
def decide_case(rows, cur_ips=None, dry=False, updated_ago=7200):
    """Fresh state dir; cur_ips=None means no current.json at all."""
    _case[0] += 1
    sdir = os.path.join(TMP, f"state{_case[0]}")
    os.makedirs(sdir, exist_ok=True)
    if cur_ips is not None:
        cf_update.save_json(os.path.join(sdir, "current.json"), {
            "ips": cur_ips, "ip": cur_ips[0],
            "updated_at": int(time.time()) - updated_ago})
    cf_calls.clear()
    logs.clear()
    code, entry = cf_update.decide(
        rows, dry_run=dry, state_dir=sdir, audit=False,
        record_names=["bestus.example.com"])
    assert code == 0, entry
    return sdir, entry


# evening-peak shape: fastest 0.18 < SPEED_MIN 2.0, current alive
ROWS_SLOW = [
    {"ip": "9.9.9.9", "loss": 0.0, "latency": 150.0, "speed": 0.10},
    {"ip": "1.1.1.1", "loss": 0.0, "latency": 160.0, "speed": 0.18},
    {"ip": "2.2.2.2", "loss": 0.0, "latency": 170.0, "speed": 0.06},
]

try:
    # 5. nobody qualified + current alive -> keep, no DNS write.
    # updated_ago=60 (inside cooldown) proves the keep event, not
    # cooldown, is what stops the write.
    sdir, entry = decide_case(ROWS_SLOW, cur_ips=["9.9.9.9"],
                              updated_ago=60)
    assert entry["event"] == "below_speed_min_keep_current", entry
    assert entry["written_ips"] == [], entry
    assert entry["current_ips"] == ["9.9.9.9"], entry
    assert entry["pick_rule"] == "fastest_fallback", entry
    assert entry["best_ip"] == "1.1.1.1", entry
    assert cf_calls == [], cf_calls  # no sync needed, no writes
    assert any("保留现记录" in l and "dry-run" not in l for l in logs), logs
    state = json.load(open(os.path.join(sdir, "current.json")))
    assert state["ips"] == ["9.9.9.9"], state
    print("5 keep current OK")

    # 6. dry-run shadow: same keep decision, log marked as shadow
    _sdir, entry = decide_case(ROWS_SLOW, cur_ips=["9.9.9.9"], dry=True)
    assert entry["event"] == "below_speed_min_keep_current", entry
    assert entry["written_ips"] == [] and not write_calls(), entry
    assert any("[影子/dry-run]" in l and "保留现记录" in l
               for l in logs), logs
    print("6 dry-run keep OK")

    # 7. nobody qualified + no current record -> fallback writes
    # fastest (empty record is worse than a bad IP)
    cf_records = []
    _sdir, entry = decide_case(ROWS_SLOW, cur_ips=None)
    assert entry["event"] == "updated", entry
    assert entry["written_ips"] == ["1.1.1.1"], entry
    assert [c[2]["content"] for c in write_calls()] == ["1.1.1.1"], cf_calls
    print("7 no-record fallback write OK")

    # 8. nobody qualified + current dead -> escape fallback writes.
    # Death classes: speed 0 / loss over / absent from rows; also
    # set semantics (one of two current IPs dead).
    cf_records = [{"id": "rec-cur", "content": "9.9.9.9"}]
    dead_rows = {
        "speed0": [dict(r, speed=0.0) if r["ip"] == "9.9.9.9" else r
                   for r in ROWS_SLOW],
        "loss": [dict(r, loss=0.5) if r["ip"] == "9.9.9.9" else r
                 for r in ROWS_SLOW],
        "absent": [r for r in ROWS_SLOW if r["ip"] != "9.9.9.9"],
    }
    for name, rows in dead_rows.items():
        _sdir, entry = decide_case(rows, cur_ips=["9.9.9.9"])
        assert entry["event"] == "updated", (name, entry)
        assert entry["written_ips"] == ["1.1.1.1"], (name, entry)
        assert write_calls(), (name, cf_calls)
    rows_set = ROWS_SLOW + [{"ip": "8.8.8.8", "loss": 0.0,
                             "latency": 150.0, "speed": 0.0}]
    _sdir, entry = decide_case(rows_set, cur_ips=["9.9.9.9", "8.8.8.8"])
    assert entry["event"] == "updated", entry
    assert entry["written_ips"] == ["1.1.1.1"], entry
    print("8 dead-current escape write OK")

    # 9. current set synced from CF (no local state) also keeps
    cf_records = [{"id": "rec-cur", "content": "9.9.9.9"}]
    _sdir, entry = decide_case(ROWS_SLOW, cur_ips=None)
    assert entry["event"] == "below_speed_min_keep_current", entry
    assert entry["written_ips"] == [] and not write_calls(), entry
    print("9 CF-synced keep OK")

    # 10. qualified round still writes top-2 (regression)
    cf_records = [{"id": "rec-cur", "content": "9.9.9.9"}]
    rows_q = [
        {"ip": "9.9.9.9", "loss": 0.0, "latency": 100.0, "speed": 1.0},
        {"ip": "1.1.1.1", "loss": 0.0, "latency": 80.0, "speed": 5.0},
        {"ip": "2.2.2.2", "loss": 0.0, "latency": 90.0, "speed": 4.0},
    ]
    _sdir, entry = decide_case(rows_q, cur_ips=["9.9.9.9"])
    assert entry["event"] == "updated", entry
    assert entry["written_ips"] == ["1.1.1.1", "2.2.2.2"], entry
    assert entry["pick_rule"] == "weighted_score", entry
    assert write_calls(), cf_calls
    # already_best keeps its event even when nobody qualified
    _sdir, entry = decide_case(ROWS_SLOW, cur_ips=["1.1.1.1"])
    assert entry["event"] == "already_best", entry
    assert not write_calls(), cf_calls
    print("10 qualified write + already_best regression OK")
finally:
    cf_update.cf_api = orig_cf_api
    cf_update.log = orig_log

print("ALL OK")
