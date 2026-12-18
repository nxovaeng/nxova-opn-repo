#!/usr/bin/env python3
"""Sandbox tests for os-cfst per-group COLO trace URL (model 1.8.0).
Run from the plugin dir (net/os-cfst). /tmp state only, probing
monkeypatched, no network."""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "src", "opnsense", "scripts", "OPNsense", "Cfst")
sys.path.insert(0, SCRIPTS)
os.chdir(SCRIPTS)

TMP = tempfile.mkdtemp(prefix="cfst-trace-test-")
print("tmp:", TMP)

import colo_probe
import resolve_candidates
import run_cfst
import tcping

# ---------- 1. effective_trace_url: override/inherit/derive/bad --
cfg = {"colo_trace_url": "https://trace.zro.de5.net/cdn-cgi/trace",
       "test_url": "https://speed.example.com/x.bin",
       "cf_zone_name": "zro.de5.net"}
url, err, src = colo_probe.effective_trace_url(
    cfg, {"colo_trace_url": "https://trace.nxova.cyou/cdn-cgi/trace"})
assert (url, err, src) == (
    "https://trace.nxova.cyou/cdn-cgi/trace", None, "group"), (url, err, src)
url, err, src = colo_probe.effective_trace_url(cfg, {"colo_trace_url": ""})
assert (url, src) == ("https://trace.zro.de5.net/cdn-cgi/trace",
                      "global"), (url, src)
url, err, src = colo_probe.effective_trace_url(
    {"test_url": "https://speed.example.com/x.bin"}, {})
assert (url, src) == ("https://speed.example.com/cdn-cgi/trace",
                      "derived"), (url, src)
url, err, src = colo_probe.effective_trace_url(
    cfg, {"colo_trace_url": "https://trace.nxova.cyou/wrong"})
assert url == "" and err and src == "group", (url, err, src)
url, err, src = colo_probe.effective_trace_url(
    cfg, {"colo_trace_url": "http://trace.nxova.cyou/cdn-cgi/trace"})
assert url == "" and err, (url, err)
print("1 effective_trace_url OK")

# ---------- 2. cache isolation per trace host (real probe_colos) -
trace_calls = []


def fake_trace_one(ip, url, timeout=5.0, connect_timeout=3.0):
    trace_calls.append(url)
    colo = "NRT" if "nxova.cyou" in url else "SIN"
    return {"ip": ip, "colo": colo, "code": "200", "reason": ""}


colo_probe.trace_one = fake_trace_one
cache_path = os.path.join(TMP, "colo_cache.json")
r1 = colo_probe.probe_colos(
    ["104.16.0.10"], "https://trace.nxova.cyou/cdn-cgi/trace",
    cache_path=cache_path)
assert r1["104.16.0.10"]["colo"] == "NRT" and len(trace_calls) == 1
r2 = colo_probe.probe_colos(
    ["104.16.0.10"], "https://trace.nxova.cyou/cdn-cgi/trace",
    cache_path=cache_path)
assert r2["104.16.0.10"]["colo"] == "NRT" and len(trace_calls) == 1, \
    "same host must hit cache"
r3 = colo_probe.probe_colos(
    ["104.16.0.10"], "https://trace.zro.de5.net/cdn-cgi/trace",
    cache_path=cache_path)
assert r3["104.16.0.10"]["colo"] == "SIN" and len(trace_calls) == 2, \
    "other zone's trace must not reuse cached colo"
print("2 cache isolation OK")

# ---------- 3. load_groups carries the override ------------------
g = run_cfst.load_groups({"groups": [
    {"name": "a", "record_names": "best.example.com"},
    {"name": "b", "record_names": "best.example.org",
     "colo_trace_url": " https://trace.example.org/cdn-cgi/trace "}]})
assert g[0]["colo_trace_url"] == "" and \
    g[1]["colo_trace_url"] == "https://trace.example.org/cdn-cgi/trace", g
assert run_cfst.load_groups({})[0]["colo_trace_url"] == ""
print("3 load_groups OK")

# ---------- 4. full shadow round: per-trace probing --------------
probe_calls = []
RESULTS = {
    "https://speed.cloudflare.com/cdn-cgi/trace": "NRT",
    "https://trace.zro.de5.net/cdn-cgi/trace": "NRT",
    "https://trace.shared.example.net/cdn-cgi/trace": "NRT",
    "https://trace.sin.example.net/cdn-cgi/trace": "SIN",
}


def fake_probe_colos(ips, url, **k):
    probe_calls.append(url)
    if "fail.example.net" in url:
        return {ip: {"ip": ip, "colo": "", "code": "000",
                     "reason": "timeout"} for ip in ips}
    return {ip: {"ip": ip, "colo": RESULTS[url], "code": "200",
                 "reason": ""} for ip in ips}


colo_probe.probe_colos = fake_probe_colos
run_cfst.STATE_DIR = TMP
run_cfst.HISTORY_PATH = os.path.join(TMP, "history.jsonl")
run_cfst.CACHE_PATH = os.path.join(TMP, "latency_cache.json")
run_cfst.POOL_PATH = os.path.join(TMP, "pool.json")
run_cfst.COLO_CACHE_PATH = os.path.join(TMP, "colo_cache2.json")
run_cfst.check_test_url = lambda url, timeout=10: (True, "")
run_cfst.speed_probe.probe_one = lambda ip, url, host, port, mt, ct: {
    "time": 1.0, "size": 52428800.0, "speed": 5.0, "code": "200",
    "err": ""}
resolve_candidates.build_candidates = lambda **k: (
    ["104.16.0.10", "104.16.0.11"],
    {"cname": 0, "vps789": 2, "cfpool": 0, "seed": 0, "excluded": 0,
     "isp_tags": {}, "sources": {}})


async def _fake_probes(ips, *a, **k):
    return [{"ip": ip, "loss": 0.0, "latency": 10.0,
             "sent": 4, "recv": 4} for ip in ips]


tcping.run_probes = _fake_probes


def grp(name, trace=""):
    d = {"name": name, "test_url": "", "isp": "all",
         "record_names": f"best-{name}.zro.de5.net",
         "colo_filter": "NRT"}
    if trace:
        d["colo_trace_url"] = trace
    return d


cfg = {
    "enabled": True, "update_enabled": False,   # shadow
    "cf_api_token": "", "cf_zone_name": "zro.de5.net",
    "cf_zone_id": "", "test_url": "https://sg.example.com/x.bin",
    "colo_trace_url": "https://trace.zro.de5.net/cdn-cgi/trace",
    "preferred_cnames": "", "use_cfpool": False, "use_vps789": False,
    "groups": [
        grp("inherit"),
        grp("shared1", "https://trace.shared.example.net/cdn-cgi/trace"),
        grp("shared2", "https://trace.shared.example.net/cdn-cgi/trace"),
        grp("sinonly", "https://trace.sin.example.net/cdn-cgi/trace"),
        grp("badtrace", "https://trace.bad.example.net/nope"),
        grp("allfail", "https://trace.fail.example.net/cdn-cgi/trace"),
    ]}
summary = run_cfst.run_round(cfg, True)
by_name = {x["name"]: x for x in summary["groups"]}
assert by_name["inherit"]["event"] == "dry_run_would_update", by_name
assert by_name["shared1"]["event"] == "dry_run_would_update", by_name
assert by_name["shared2"]["event"] == "dry_run_would_update", by_name
assert by_name["sinonly"]["event"] == "colo_empty", by_name
assert by_name["badtrace"]["event"] == "colo_trace_error", by_name
assert by_name["allfail"]["event"] == "colo_trace_error", by_name
# sampled-subset probe per group (+ official precheck); shared
# trace probed once per group (colo cache dedupes in production);
# invalid trace never probed
assert sorted(probe_calls) == sorted([
    "https://speed.cloudflare.com/cdn-cgi/trace",
    "https://trace.zro.de5.net/cdn-cgi/trace",
    "https://trace.shared.example.net/cdn-cgi/trace",
    "https://trace.shared.example.net/cdn-cgi/trace",
    "https://trace.sin.example.net/cdn-cgi/trace",
    "https://trace.fail.example.net/cdn-cgi/trace"]), probe_calls
hist = {h["group"]: h for h in
        (json.loads(l) for l in open(run_cfst.HISTORY_PATH))}
assert hist["inherit"]["colo_dist"] == {"NRT": 2}, hist["inherit"]
assert hist["sinonly"]["colo_dist"] == {"NRT": 2}, hist["sinonly"]  # precheck dist
assert hist["inherit"]["best_colo"] == "NRT", hist["inherit"]
print("4 shadow round OK")

# ---------- 5. static wiring --------------------------------------
def _read(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


_model = _read("src/opnsense/mvc/app/models/OPNsense/Cfst/Cfst.xml")
assert "<version>1.11.0</version>" in _model
assert _model.count("<colo_trace_url type=") == 2, "global + group field"
assert "group.colo_trace_url" in _read(
    "src/opnsense/mvc/app/controllers/OPNsense/Cfst/forms/groups.xml")
assert "colo_trace_url" in _read(
    "src/opnsense/service/templates/OPNsense/Cfst/config.json")
_ctl = _read("src/opnsense/mvc/app/controllers/OPNsense/Cfst/Api/"
             "SettingsController.php")
assert "traceUrlError" in _ctl and "group.colo_trace_url" in _ctl
assert "不属于本组 Zone" in _ctl
assert os.path.exists(os.path.join(
    HERE, "src/opnsense/mvc/app/models/OPNsense/Cfst/Migrations/"
          "M1_8_0.php"))
print("5 static wiring OK")
print("ALL OK")
