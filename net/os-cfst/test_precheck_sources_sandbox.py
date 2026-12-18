#!/usr/bin/env python3
"""Sandbox test: precheck schedule-entry source selection.

Precheck entries select sources (not groups): empty = all enabled
sources, selection intersected with probe toggles, selected-but-
disabled skipped+logged. Formal rounds ignore sources. Model /
form / cron / config template / volt / controller wiring.
"""
import contextlib
import io
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "src", "opnsense", "scripts",
                       "OPNsense", "Cfst")
sys.path.insert(0, SCRIPTS)
os.chdir(SCRIPTS)
TMP = tempfile.mkdtemp(prefix="cfst-precheck-src-test-")

import colo_probe  # noqa: E402
import resolve_candidates  # noqa: E402
import run_cfst  # noqa: E402
import tcping  # noqa: E402

colo_probe.trace_one = lambda ip, url, timeout=5.0, connect_timeout=3.0: {
    "ip": ip, "colo": "NRT", "code": "200", "reason": ""}
run_cfst.check_test_url = lambda url, timeout=10: (True, "")
build_calls = []


def fake_build(**k):
    build_calls.append(k)
    return (["104.16.0.10"],
            {"cname": 0, "vps789": 0, "cfpool": 1, "seed": 0,
             "excluded": 0, "isp_tags": {}, "sources": {}})


resolve_candidates.build_candidates = fake_build


async def fake_probes(ips, *a, **k):
    return [{"ip": ip, "sent": 2, "recv": 2, "loss": 0.0,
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
    build_calls.clear()
    return d


def cfg():
    return {"preferred_cnames": "saas.sin.fan",
            "extra_ips": "104.16.0.99",
            "local_clean_enabled": True,
            "use_cfpool": True, "use_domain_list": True,
            "use_vps789": True, "use_third_party": False,
            "groups": [{"enabled": True, "name": "jp",
                        "test_url": "https://jp.example.com/x.bin",
                        "record_names": "bestjp.example.com",
                        "isp": "all", "colo_filter": "NRT",
                        "colo_trace_url":
                            "https://trace-jp.example.com/cdn-cgi/trace"}]}


def run_captured(**kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        summary = run_cfst.run_round(cfg(), True, **kw)
    return summary, buf.getvalue()


# 1. selection cfpool+thirdparty: thirdparty disabled -> skipped,
#    only cfpool pulled; cname/seed/domainlist/vps789 off.
fresh_state("sel")
summary, out = run_captured(precheck_only=True,
                            precheck_sources=["cfpool", "thirdparty"])
k = build_calls[-1]
assert k["use_cfpool"] is True, k
assert k["use_third_party"] is False, k
assert k["use_vps789"] is False and k["use_domain_list"] is False, k
assert k["cnames"] == [] and k["extra_ips"] == "", k
assert "只拉 cfpool" in out and "所选未启用跳过: 第三方" in out, out
assert summary["sources"] == ["cfpool", "thirdparty"], summary
print("1 selection intersect + disabled skipped OK")

# 2. empty selection = all enabled sources (thirdparty stays off).
fresh_state("empty")
summary, out = run_captured(precheck_only=True, precheck_sources=[])
k = build_calls[-1]
assert k["use_cfpool"] and k["use_vps789"] and k["use_domain_list"], k
assert k["use_third_party"] is False, k
assert k["cnames"] == ["saas.sin.fan"] and k["extra_ips"], k
print("2 empty = all enabled OK")

# 3. cname+seed selection keeps only those.
fresh_state("cnseed")
summary, out = run_captured(precheck_only=True,
                            precheck_sources=["cname", "seed"])
k = build_calls[-1]
assert k["cnames"] == ["saas.sin.fan"] and k["extra_ips"], k
assert not k["use_cfpool"] and not k["use_vps789"], k
print("3 cname+seed selection OK")

# 4. formal round ignores sources selection.
fresh_state("formal")
summary, out = run_captured(precheck_only=False,
                            precheck_sources=["cfpool"])
k = build_calls[-1]
assert k["use_vps789"] and k["cnames"], k
assert summary["sources"] == [], summary
print("4 formal round ignores sources OK")


def read(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


# 5. wiring
model = read("src/opnsense/mvc/app/models/OPNsense/Cfst/Cfst.xml")
assert '<sources type="TextField">' in model
assert "cfpool|domainlist|vps789|thirdparty|cname|seed" in model
form = read("src/opnsense/mvc/app/controllers/OPNsense/Cfst/forms/"
            "schedule_entry.xml")
assert "entry.sources" in form and "预检来源" in form
cron = read("src/opnsense/service/templates/OPNsense/Cfst/cfst.cron")
assert "--sources" in cron and "_es" in cron
tpl = read("src/opnsense/service/templates/OPNsense/Cfst/config.json")
assert '"sources"' in tpl
volt = read("src/opnsense/mvc/app/views/OPNsense/Cfst/index.volt")
assert "entrySourcesSelect" in volt and "refreshEntryModeRows" in volt
assert "来源: 全部启用" in volt
ctrl = read("src/opnsense/mvc/app/controllers/OPNsense/Cfst/Api/"
            "SettingsController.php")
assert "knownSources" in ctrl and "entry.sources" in ctrl
print("5 wiring model/form/cron/template/volt/controller OK")
print("ALL OK")
