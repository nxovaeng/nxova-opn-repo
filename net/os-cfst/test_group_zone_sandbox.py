#!/usr/bin/env python3
"""Sandbox tests for os-cfst per-group zone override (model 1.6.0).
Run from the plugin dir (net/os-cfst). /tmp state only, CF API and
probing monkeypatched, no network."""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "src", "opnsense", "scripts", "OPNsense", "Cfst")
sys.path.insert(0, SCRIPTS)
os.chdir(SCRIPTS)

TMP = tempfile.mkdtemp(prefix="cfst-zone-test-")
print("tmp:", TMP)

import cf_update
import colo_probe
import resolve_candidates
import run_cfst
import tcping

colo_probe.probe_colos = lambda ips, url, **k: {
    ip: {"ip": ip, "colo": "NRT", "code": "200", "reason": ""}
    for ip in ips}
run_cfst.STATE_DIR = TMP
run_cfst.HISTORY_PATH = os.path.join(TMP, "history.jsonl")
run_cfst.CACHE_PATH = os.path.join(TMP, "latency_cache.json")
run_cfst.POOL_PATH = os.path.join(TMP, "pool.json")
run_cfst.COLO_CACHE_PATH = os.path.join(TMP, "colo_cache.json")
run_cfst.check_test_url = lambda url, timeout=10: (True, "")
run_cfst.speed_probe.probe_one = lambda ip, url, host, port, mt, ct: {
    "time": 1.0, "size": 52428800.0, "speed": 5.0, "code": "200",
    "err": ""}

# ---------- 1. load_groups: inherit / override / legacy ----------
g = run_cfst.load_groups({
    "cf_zone_name": "zro.de5.net",
    "groups": [
        {"name": "tokyo", "test_url": "https://jp/x.bin",
         "record_names": "bestjp.zro.de5.net", "isp": "all"},
        {"name": "eu", "test_url": "https://eu/x.bin",
         "record_names": "best.nxova.eu.cc", "isp": "all",
         "zone_name": " NXOVA.eu.cc. "}]})
assert g[0]["zone_name"] == "", g          # missing = inherit
assert g[1]["zone_name"] == "nxova.eu.cc", g  # normalized
legacy = run_cfst.load_groups({"record_name": "best.example.com"})
assert legacy[0]["zone_name"] == "", legacy
print("1 load_groups OK")

# ---------- 2. _cf_env: override blanks the general zone id ----------
cfg = {"cf_api_token": "tok", "cf_zone_name": "zro.de5.net",
       "cf_zone_id": "general-id"}
env_inh = run_cfst._cf_env(cfg, g[0])
assert env_inh["CF_ZONE_NAME"] == "zro.de5.net"
assert env_inh["CF_ZONE_ID"] == "general-id"
env_ovr = run_cfst._cf_env(cfg, g[1])
assert env_ovr["CF_ZONE_NAME"] == "nxova.eu.cc"
assert env_ovr["CF_ZONE_ID"] == "", "general id must not leak into override"
print("2 _cf_env OK")

# ---------- 3. get_zone_id: by-name, cache, not-found ----------
calls = []
ZONES = {"zro.de5.net": "zid-zro", "nxova.eu.cc": "zid-eu"}


def fake_cf_api(method, path, body=None, max_retries=3):
    calls.append((method, path))
    if path.startswith("/zones?name="):
        name = path.split("=", 1)[1]
        return [{"id": ZONES[name]}] if name in ZONES else []
    raise AssertionError("unexpected API call " + path)


cf_update.cf_api = fake_cf_api
cf_update.clear_zone_cache()
cf_update.set_config({"CF_API_TOKEN": "tok",
                      "CF_ZONE_NAME": "zro.de5.net",
                      "CF_ZONE_ID": "general-id"})
assert cf_update.get_zone_id() == "general-id"      # legacy: id wins
assert cf_update.get_zone_id("nxova.eu.cc") == "zid-eu"
assert cf_update.get_zone_id("NXOVA.eu.cc") == "zid-eu"  # cached
assert len(calls) == 1, calls                       # one lookup total
try:
    cf_update.get_zone_id("nope.example.org")
    raise AssertionError("missing zone must raise")
except RuntimeError as e:
    assert "nope.example.org" in str(e)
print("3 get_zone_id OK")

# ---------- 4. records_outside_zone ----------
assert cf_update.records_outside_zone(
    ["best.nxova.eu.cc", "nxova.eu.cc"], "nxova.eu.cc") == []
assert cf_update.records_outside_zone(
    ["best.zro.de5.net", "evilnxova.eu.cc"], "nxova.eu.cc") == \
    ["best.zro.de5.net", "evilnxova.eu.cc"]
assert cf_update.records_outside_zone(["anything.example.com"], "") == []
print("4 records_outside_zone OK")

# ---------- 5. full shadow round: override + inherit + bad zone --
resolve_candidates.build_candidates = lambda **k: (
    ["104.16.0.10", "104.16.0.11"],
    {"cname": 0, "vps789": 2, "cfpool": 0, "seed": 0, "excluded": 0,
     "isp_tags": {}, "sources": {}})
async def _fake_probes(ips, *a, **k):
    return [{"ip": ip, "loss": 0.0, "latency": 10.0,
             "sent": 4, "recv": 4} for ip in ips]


tcping.run_probes = _fake_probes
calls.clear()
cf_update.clear_zone_cache()
cfg = {
    "enabled": True, "update_enabled": False,   # shadow
    "cf_api_token": "tok", "cf_zone_name": "zro.de5.net",
    "cf_zone_id": "", "test_url": "https://sg.example.com/x.bin",
    "preferred_cnames": "", "use_cfpool": False, "use_vps789": False,
    "groups": [
        {"name": "tokyo", "test_url": "",
         "record_names": "bestjp.zro.de5.net", "isp": "all"},
        {"name": "eu", "test_url": "",
         "record_names": "best.nxova.eu.cc", "isp": "all",
         "zone_name": "nxova.eu.cc"},
        {"name": "badzone", "test_url": "",
         "record_names": "best.nope.example.org", "isp": "all",
         "zone_name": "nope.example.org"},
        {"name": "mismatch", "test_url": "",
         "record_names": "best.zro.de5.net", "isp": "all",
         "zone_name": "nxova.eu.cc"}]}
summary = run_cfst.run_round(cfg, True)
by_name = {x["name"]: x for x in summary["groups"]}
assert by_name["tokyo"]["event"] == "dry_run_would_update", by_name
assert by_name["tokyo"]["zone"] == "zro.de5.net"
assert by_name["eu"]["event"] == "dry_run_would_update", by_name
assert by_name["eu"]["zone"] == "nxova.eu.cc"
assert by_name["badzone"]["event"] == "zone_not_found", by_name
assert by_name["mismatch"]["event"] == "record_zone_mismatch", by_name
# zone lookups: general + eu + badzone, each once (mismatch never
# reaches the API); no DNS write calls in shadow.
zone_lookups = [c for c in calls if c[1].startswith("/zones?name=")]
assert len(zone_lookups) == 3, calls
assert all(c[0] == "GET" for c in calls), calls
hist = [json.loads(l) for l in open(run_cfst.HISTORY_PATH)]
assert {h["group"]: h["zone"] for h in hist} == {
    "tokyo": "zro.de5.net", "eu": "nxova.eu.cc",
    "badzone": "nope.example.org", "mismatch": "nxova.eu.cc"}, hist
print("5 shadow round OK")

# ---------- 6. static wiring ----------
def _read(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


_model = _read("src/opnsense/mvc/app/models/OPNsense/Cfst/Cfst.xml")
assert "<version>1.11.0</version>" in _model
assert "<zone_name type=" in _model
assert "group.zone_name" in _read(
    "src/opnsense/mvc/app/controllers/OPNsense/Cfst/forms/groups.xml")
assert '"zone_name": {{ _g.get(' in _read(
    "src/opnsense/service/templates/OPNsense/Cfst/config.json")
_ctrl = _read("src/opnsense/mvc/app/controllers/OPNsense/Cfst/Api/"
              "SettingsController.php")
assert "'group.zone_name'" in _ctrl and "groupValidation" in _ctrl
_volt = _read("src/opnsense/mvc/app/views/OPNsense/Cfst/index.volt")
assert 'data-column-id="zone_name"' in _volt and "zoneFmt" in _volt
assert os.path.exists(os.path.join(
    HERE, "src/opnsense/mvc/app/models/OPNsense/Cfst/Migrations/"
          "M1_6_0.php"))
print("6 static wiring OK")

print("ALL OK")
