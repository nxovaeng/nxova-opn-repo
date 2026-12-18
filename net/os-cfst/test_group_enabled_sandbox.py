#!/usr/bin/env python3
"""Sandbox tests for os-cfst group enabled switch + per-group manual
run + schedule-entry group selection (model 1.10.0).
Run from the plugin dir (net/os-cfst). No box paths, no network:
candidate build / TCPing / COLO trace / speed probe are stubbed,
all state under a tmp dir, rounds are dry-run (shadow)."""
import io
import json
import os
import sys
import tempfile
import contextlib

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "src", "opnsense", "scripts", "OPNsense", "Cfst")
sys.path.insert(0, SCRIPTS)
os.chdir(SCRIPTS)

TMP = tempfile.mkdtemp(prefix="cfst-group-enabled-test-")
print("tmp:", TMP)

import colo_probe
import resolve_candidates
import run_async
import run_cfst
import tcping

# --- stubs: trace colo depends on the trace host (jp zone -> NRT,
# us zone -> LAX) so a group only passes its own whitelist when ITS
# trace was probed; recorded URLs prove who got probed.
trace_urls = []


def fake_probe_colos(ips, url, **k):
    trace_urls.append(url)
    if "speed.cloudflare.com" in url:
        # official precheck: .10 lands NRT, .11 lands LAX
        return {ip: {"ip": ip,
                     "colo": "NRT" if ip.endswith(".10") else "LAX",
                     "code": "200", "reason": ""} for ip in ips}
    colo = "NRT" if "jp" in url else "LAX"
    return {ip: {"ip": ip, "colo": colo, "code": "200", "reason": ""}
            for ip in ips}


colo_probe.probe_colos = fake_probe_colos
run_cfst.check_test_url = lambda url, timeout=10: (True, "")
run_cfst.speed_probe.probe_one = lambda ip, url, host, port, mt, ct: {
    "time": 1.0, "size": 52428800.0, "speed": 5.0, "code": "200",
    "err": ""}

build_calls = []


def fake_build(**k):
    build_calls.append(k)
    return (["104.16.0.10", "104.16.0.11"],
            {"cname": 0, "vps789": 2, "cfpool": 0, "seed": 0,
             "excluded": 0, "isp_tags": {}, "sources": {}})


resolve_candidates.build_candidates = fake_build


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
    trace_urls.clear()
    build_calls.clear()
    return d


def hist_rows():
    if not os.path.exists(run_cfst.HISTORY_PATH):
        return []
    return [json.loads(l) for l in open(run_cfst.HISTORY_PATH)
            if l.strip()]


def cfg(jp_enabled=True, us_enabled=True):
    return {"preferred_cnames": "", "local_clean_enabled": False,
            "groups": [
                {"enabled": jp_enabled, "name": "jp",
                 "test_url": "https://jp.example.com/x.bin",
                 "record_names": "bestjp.example.com", "isp": "all",
                 "colo_filter": "NRT",
                 "colo_trace_url": "https://trace-jp.example.com/cdn-cgi/trace"},
                {"enabled": us_enabled, "name": "us",
                 "test_url": "https://us.example.com/x.bin",
                 "record_names": "bestus.example.com", "isp": "all",
                 "colo_filter": "LAX",
                 "colo_trace_url": "https://trace-us.example.com/cdn-cgi/trace"}]}


# ---------- 1. load_groups enabled parsing / migration default ----
g = run_cfst.load_groups({"groups": [
    {"name": "a", "record_names": "a.example.com"},
    {"name": "b", "record_names": "b.example.com", "enabled": False},
    {"name": "c", "record_names": "c.example.com", "enabled": "0"},
    {"name": "d", "record_names": "d.example.com", "enabled": "1"},
    {"name": "e", "record_names": "e.example.com", "enabled": ""}]})
assert [x["enabled"] for x in g] == [True, False, False, True, True], g
assert run_cfst.load_groups({})[0]["enabled"] is True
print("1 load_groups enabled OK")

# ---------- 2. global round: disabled group skipped ----------------
fresh_state("s2")
summary = run_cfst.run_round(cfg(us_enabled=False), True)
by = {x["name"]: x for x in summary["groups"]}
print("2 summary:", [(x["name"], x["result"], x["event"])
                     for x in summary["groups"]])
assert [x["name"] for x in summary["groups"]] == ["jp", "us"]
assert by["jp"]["event"] == "dry_run_would_update", by
assert by["us"]["result"] == "skipped"
assert by["us"]["event"] == "group_disabled"
assert summary["result"] == "ok"
assert trace_urls == ["https://speed.cloudflare.com/cdn-cgi/trace",
                      "https://trace-jp.example.com/cdn-cgi/trace"], \
    f"disabled group's trace must not be probed: {trace_urls}"
rows = {r["group"]: r["event"] for r in hist_rows()}
assert rows == {"jp": "dry_run_would_update",
                "us": "group_disabled"}, rows
print("2 OK")

# ---------- 3. all disabled: no probing at all ---------------------
fresh_state("s3")
summary = run_cfst.run_round(cfg(jp_enabled=False, us_enabled=False), True)
assert summary["result"] == "ok" and summary["event"] == "group_disabled"
assert build_calls == [] and trace_urls == []
assert [r["event"] for r in hist_rows()] == ["group_disabled"] * 2
print("3 OK")

# ---------- 4. manual single-group run -----------------------------
fresh_state("s4")
summary = run_cfst.run_round(cfg(), True, only_group="us")
assert [x["name"] for x in summary["groups"]] == ["us"]
assert summary["groups"][0]["event"] == "dry_run_would_update"
assert trace_urls == ["https://speed.cloudflare.com/cdn-cgi/trace",
                      "https://trace-us.example.com/cdn-cgi/trace"], trace_urls
assert [r["group"] for r in hist_rows()] == ["us"]
print("4a single group OK")

# disabled group still runs on explicit manual single run
fresh_state("s4b")
summary = run_cfst.run_round(cfg(us_enabled=False), True, only_group="us")
assert summary["groups"][0]["event"] == "dry_run_would_update", summary
print("4b disabled manual single OK")

# unknown single group: fail before probing
fresh_state("s4c")
summary = run_cfst.run_round(cfg(), True, only_group="nope")
assert summary["result"] == "error"
assert summary["event"] == "group_not_found"
assert build_calls == [] and trace_urls == []
assert hist_rows()[0]["event"] == "group_not_found"
print("4c unknown single OK")

# ---------- 5. schedule selection (only_groups) --------------------
# selected enabled only; unselected not run, no history row for it
fresh_state("s5")
summary = run_cfst.run_round(cfg(), True, trigger="cron",
                             only_groups=["jp"])
assert [x["name"] for x in summary["groups"]] == ["jp"]
assert trace_urls == ["https://speed.cloudflare.com/cdn-cgi/trace",
                      "https://trace-jp.example.com/cdn-cgi/trace"]
assert [r["group"] for r in hist_rows()] == ["jp"]
print("5a schedule selected OK")

# empty selection = all enabled (stock entries unchanged)
fresh_state("s5b")
summary = run_cfst.run_round(cfg(us_enabled=False), True, trigger="cron",
                             only_groups=[])
by = {x["name"]: x["event"] for x in summary["groups"]}
assert by == {"jp": "dry_run_would_update", "us": "group_disabled"}, by
print("5b schedule empty selection OK")

# selected but disabled: skipped row, other selected still runs
fresh_state("s5c")
summary = run_cfst.run_round(cfg(us_enabled=False), True, trigger="cron",
                             only_groups=["jp", "us"])
by = {x["name"]: (x["result"], x["event"]) for x in summary["groups"]}
assert by["jp"][1] == "dry_run_would_update", by
assert by["us"] == ("skipped", "group_disabled"), by
assert summary["result"] == "ok"
assert trace_urls == ["https://speed.cloudflare.com/cdn-cgi/trace",
                      "https://trace-jp.example.com/cdn-cgi/trace"]
print("5c schedule selected-disabled OK")

# unknown selected name: error row, valid selected still runs
fresh_state("s5d")
summary = run_cfst.run_round(cfg(), True, trigger="cron",
                             only_groups=["jp", "ghost"])
by = {x["name"]: x["event"] for x in summary["groups"]}
assert by == {"jp": "dry_run_would_update",
              "ghost": "group_not_found"}, by
assert {r["group"]: r["event"] for r in hist_rows()} == by
print("5d schedule unknown selected OK")

# selection all unknown: no probing, round error
fresh_state("s5e")
summary = run_cfst.run_round(cfg(), True, trigger="cron",
                             only_groups=["ghost"])
assert summary["result"] == "error"
assert summary["event"] == "group_not_found"
assert build_calls == [] and trace_urls == []
print("5e schedule all-unknown OK")

# ---------- 6. run_async pre-flight --------------------------------
state6 = fresh_state("s6")
cfg_path = os.path.join(state6, "config.json")
with open(cfg_path, "w", encoding="utf-8") as f:
    json.dump({"enabled": True,
               "groups": [{"name": "jp"}, {"name": "us"}]}, f)
run_async.CONFIG_PATH = cfg_path
run_async.STATE_DIR = state6
run_async.LOCK_PATH = os.path.join(state6, "run.lock")
spawned = []
_orig_popen = run_async.subprocess.Popen
run_async.subprocess.Popen = lambda cmd, **k: spawned.append(cmd)


def run_starter(argv):
    buf = io.StringIO()
    old = sys.argv
    sys.argv = argv
    try:
        with contextlib.redirect_stdout(buf):
            rc = run_async.main()
    finally:
        sys.argv = old
    assert rc == 0
    return json.loads(buf.getvalue())


try:
    out = run_starter(["run_async.py", "ghost"])
    assert out["result"] == "failed" and out["event"] == "group_not_found", out
    assert spawned == []
    out = run_starter(["run_async.py", "us"])
    assert out["result"] == "started" and out["group"] == "us", out
    assert spawned[0][-2:] == ["--group", "us"], spawned
    out = run_starter(["run_async.py", ""])
    assert out["result"] == "started" and out["group"] == "", out
    assert "--group" not in spawned[1], spawned
finally:
    run_async.subprocess.Popen = _orig_popen
print("6 run_async OK")

# ---------- 7. templates + model wiring ----------------------------
def read(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


model = read("src/opnsense/mvc/app/models/OPNsense/Cfst/Cfst.xml")
assert "<version>1.11.0</version>" in model
assert model.count("<enabled type=\"BooleanField\">") >= 3
assert "<groups type=\"TextField\">" in model
assert os.path.exists(os.path.join(
    HERE, "src/opnsense/mvc/app/models/OPNsense/Cfst/Migrations/M1_10_0.php"))

try:
    import jinja2
except ImportError:
    print("7 jinja2 unavailable, template render skipped")
else:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined)
    ctx = {"OPNsense": {"cfst": {
        "general": {"enabled": "1", "update_enabled": "0"},
        "probe": {},
        "schedule": {"sched_enabled": "1", "entries": {"entry": [
            {"enabled": "1", "run_time": "20:17", "groups": "jp"},
            {"enabled": "1", "run_time": "20:47", "groups": ""},
            {"enabled": "1", "run_time": "21:00", "groups": "o'clock"},
            {"enabled": "1", "run_time": "04:00", "groups": "jp",
             "mode": "precheck"}]}},
        "groups": {"group": [
            {"name": "jp", "enabled": "1",
             "record_names": "bestjp.example.com"},
            {"name": "us", "enabled": "0",
             "record_names": "bestus.example.com"},
            {"name": "old", "record_names": "old.example.com"}]}}}}
    rendered = env.from_string(read(
        "src/opnsense/service/templates/OPNsense/Cfst/config.json")
    ).render(ctx)
    parsed = json.loads(rendered)
    assert [g["enabled"] for g in parsed["groups"]] == [True, False, True], \
        parsed["groups"]
    assert [e["groups"] for e in parsed["schedule_times"]] == \
        ["jp", "", "o'clock", "jp"], parsed["schedule_times"]
    assert [e["mode"] for e in parsed["schedule_times"]] == \
        ["round", "round", "round", "precheck"], parsed["schedule_times"]
    assert parsed["colo_precheck_enabled"] is True
    assert parsed["colo_precheck_hours"] == 24
    assert parsed["colo_precheck_latency_max"] == 600
    cron = env.from_string(read(
        "src/opnsense/service/templates/OPNsense/Cfst/cfst.cron")
    ).render(ctx)
    print("7 cron lines:", [l for l in cron.splitlines() if "run_cfst" in l])
    assert "--groups 'jp'" in cron
    assert cron.count("--groups") == 2, cron  # empty/precheck: no flag
    assert "--groups 'o'\"'\"'clock'" in cron, cron
    assert cron.count("--precheck") == 1, cron
    print("7 templates OK")

# ---------- 8. COLO precheck: subset 1034 judgement + cache --------
# Real probe_colos (cache logic) with trace_one stubbed per host:
# official precheck .10=NRT .11=SIN; jp own trace .10 ok, us own
# trace would say LAX but neither IP prechecks into LAX.
_real_probe_colos = colo_probe.probe_colos
trace_calls = []
jp_own_1034 = {"on": False}


def fake_trace_one(ip, url, timeout=5.0, connect_timeout=3.0):
    trace_calls.append((url, ip))
    if "speed.cloudflare.com" in url:
        colo = "NRT" if ip.endswith(".10") else "SIN"
        return {"ip": ip, "colo": colo, "code": "200", "reason": ""}
    if "trace-jp" in url:
        if jp_own_1034["on"] or not ip.endswith(".10"):
            return {"ip": ip, "colo": "", "code": "403",
                    "reason": "error_1034"}
        return {"ip": ip, "colo": "NRT", "code": "200", "reason": ""}
    return {"ip": ip, "colo": "LAX", "code": "200", "reason": ""}


# restore the real cache-aware probe_colos (module attr was stubbed
# at import time above; reload to get the original function)
import importlib
importlib.reload(colo_probe)
colo_probe.trace_one = fake_trace_one
run_cfst.colo_probe = colo_probe


def calls_for(fragment):
    return sorted(ip for url, ip in trace_calls if fragment in url)


state8 = fresh_state("s8")
trace_calls.clear()
summary = run_cfst.run_round(cfg(), True)
by = {x["name"]: x["event"] for x in summary["groups"]}
print("8a groups:", by, "calls:", trace_calls)
assert by["jp"] == "dry_run_would_update", by
assert by["us"] == "colo_empty", by  # neither IP prechecks into LAX
assert calls_for("speed.cloudflare.com") == \
    ["104.16.0.10", "104.16.0.11"]
assert calls_for("trace-jp") == ["104.16.0.10"], \
    "own-zone trace must probe only the precheck subset"
assert calls_for("trace-us") == [], \
    "empty subset: own trace not probed at all"
cache8 = json.load(open(run_cfst.PRECHECK_CACHE_PATH))
assert set(cache8) == {"speed.cloudflare.com"}, cache8
assert cache8["speed.cloudflare.com"]["104.16.0.10"]["colo"] == "NRT"
print("8a precheck subset OK")

# cache hit: drop own-zone colo cache + history, keep precheck cache
os.unlink(run_cfst.COLO_CACHE_PATH)
os.unlink(run_cfst.HISTORY_PATH)
trace_calls.clear()
summary = run_cfst.run_round(cfg(), True)
assert calls_for("speed.cloudflare.com") == [], \
    "24h precheck cache hit must not re-probe official trace"
assert calls_for("trace-jp") == ["104.16.0.10"]
print("8b precheck cache hit OK")

# expiry: age the precheck entries past 24h -> official re-probed
data = json.load(open(run_cfst.PRECHECK_CACHE_PATH))
for ent in data["speed.cloudflare.com"].values():
    ent["ts"] -= 25 * 3600
json.dump(data, open(run_cfst.PRECHECK_CACHE_PATH, "w"))
trace_calls.clear()
summary = run_cfst.run_round(cfg(), True)
assert calls_for("speed.cloudflare.com") == \
    ["104.16.0.10", "104.16.0.11"], trace_calls
print("8c precheck expiry OK")

# 1034 on the subset: jp empties, non-subset IP never own-probed
fresh_state("s8d")
jp_own_1034["on"] = True
trace_calls.clear()
summary = run_cfst.run_round(cfg(), True)
by = {x["name"]: x["event"] for x in summary["groups"]}
assert by["jp"] == "colo_empty", by
assert calls_for("trace-jp") == ["104.16.0.10"]
jp_own_1034["on"] = False
print("8d subset 1034 OK")

# precheck-only round: refresh cache, no group rows, force re-probe
fresh_state("s8e")
trace_calls.clear()
summary = run_cfst.run_round(cfg(), True, precheck_only=True)
assert summary["event"] == "colo_precheck" and summary["groups"] == []
rows = hist_rows()
assert len(rows) == 1 and rows[0]["event"] == "colo_precheck", rows
assert rows[0]["colo_dist"] == {"NRT": 1, "SIN": 1}, rows
assert calls_for("trace-jp") == [] and calls_for("trace-us") == []
trace_calls.clear()
summary = run_cfst.run_round(cfg(), True, precheck_only=True)
assert calls_for("speed.cloudflare.com") == \
    ["104.16.0.10", "104.16.0.11"], "precheck round force-refreshes"
print("8e precheck-only OK")

# precheck disabled: own trace probes the full pool, no official
fresh_state("s8f")
cfg_off = cfg()
cfg_off["colo_precheck_enabled"] = False
trace_calls.clear()
summary = run_cfst.run_round(cfg_off, True)
assert calls_for("speed.cloudflare.com") == []
assert calls_for("trace-jp") == ["104.16.0.10", "104.16.0.11"]
print("8f precheck disabled OK")

# ---------- 9. precheck refinement: wide gate, dead recheck,
# second-verification overwrite -----------------------------------
# .10 latency 450ms (formal gate 300 rejects, precheck 600 keeps),
# .11 latency 10ms. tcping stub honours the latency_max argument.
_lat = {"104.16.0.10": 450.0, "104.16.0.11": 10.0}


async def fake_probes_gate(ips, port, count, conc, timeout,
                           latency_max, loss_max, *a):
    return [{"ip": ip, "sent": 4, "recv": 4, "loss": 0.0,
             "latency": _lat[ip]} for ip in ips
            if _lat[ip] <= latency_max]


tcping.run_probes = fake_probes_gate
fresh_state("s9")
trace_calls.clear()
summary = run_cfst.run_round(cfg(), True, precheck_only=True)
assert summary["event"] == "colo_precheck"
assert sorted(calls_for("speed.cloudflare.com")) == \
    ["104.16.0.10", "104.16.0.11"], \
    "450ms IP must be prechecked under the wide gate"
rows = hist_rows()
assert rows[0]["colo_dist"] == {"NRT": 1, "SIN": 1}, rows
print("9a precheck wide latency gate OK")

# formal round screens first (jp subset = .10 only), TCPing
# re-verifies with the formal gate: .10 (450ms) rejected, jp
# subset has no qualified IP despite precheck grouping NRT
os.unlink(run_cfst.HISTORY_PATH)
trace_calls.clear()
summary = run_cfst.run_round(cfg(), True, only_group="jp")
assert summary["groups"][0]["event"] == "no_candidates", summary
print("9b formal second verification gate OK")

# dead-IP cooldown bypass: seed a fresh dead mark for .11,
# precheck must still probe it (and clear the mark on success)
fresh_state("s9c")
import time as _time
json.dump({"ts": _time.time(), "results": {},
           "dead": {"104.16.0.11": _time.time()}},
          open(run_cfst.CACHE_PATH, "w"))
trace_calls.clear()
summary = run_cfst.run_round(cfg(), True, precheck_only=True)
assert "104.16.0.11" in calls_for("speed.cloudflare.com"), trace_calls
_lat_cache = json.load(open(run_cfst.CACHE_PATH))
assert "104.16.0.11" not in (_lat_cache.get("dead") or {}), _lat_cache
print("9c precheck dead recheck OK")
tcping.run_probes = fake_probes

# second verification overwrites precheck colo: official says
# .10=NRT, own jp trace says KIX (whitelist NRT,KIX) -> cache
# entry becomes KIX annotated verified_by trace-jp host
_orig_trace_one = colo_probe.trace_one


def fake_trace_kix(ip, url, timeout=5.0, connect_timeout=3.0):
    if "trace-jp" in url and ip.endswith(".10"):
        return {"ip": ip, "colo": "KIX", "code": "200", "reason": ""}
    return _orig_trace_one(ip, url, timeout, connect_timeout)


colo_probe.trace_one = fake_trace_kix
fresh_state("s9d")
cfg_kix = cfg()
cfg_kix["groups"][0]["colo_filter"] = "NRT,KIX"
summary = run_cfst.run_round(cfg_kix, True, only_group="jp")
assert summary["groups"][0]["event"] == "dry_run_would_update", summary
_ent = json.load(open(run_cfst.PRECHECK_CACHE_PATH))[
    "speed.cloudflare.com"]["104.16.0.10"]
assert _ent["colo"] == "KIX", _ent
assert _ent["verified_by"] == "trace-jp.example.com", _ent
colo_probe.trace_one = _orig_trace_one
print("9d verified overwrite OK")

print("ALL OK")
