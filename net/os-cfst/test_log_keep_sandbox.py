#!/usr/bin/env python3
"""Sandbox test: configurable log/history retention (model 1.11.0).

general.log_keep_rounds default 50 (range 10-500); runner clamps
config values; prune_logs/prune_history honour keep=50; model /
template / form / migration / volt wiring present.
"""
import json
import os
import sys
import tempfile

BASE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                    "src/opnsense/scripts/OPNsense/Cfst")
sys.path.insert(0, BASE)
import run_cfst  # noqa: E402
import runlog  # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


# 1. clamp/default resolution
assert run_cfst.log_keep_rounds({}) == 50
assert run_cfst.log_keep_rounds({"log_keep_rounds": 50}) == 50
assert run_cfst.log_keep_rounds({"log_keep_rounds": "120"}) == 120
assert run_cfst.log_keep_rounds({"log_keep_rounds": 1}) == 10
assert run_cfst.log_keep_rounds({"log_keep_rounds": 9999}) == 500
assert run_cfst.log_keep_rounds({"log_keep_rounds": "junk"}) == 50
assert run_cfst.log_keep_rounds({"log_keep_rounds": None}) == 50
print("1 log_keep_rounds clamp/default OK")

# 2. prune honours keep=50 (60 rounds -> newest 50 survive)
with tempfile.TemporaryDirectory() as td:
    logs = os.path.join(td, "logs")
    os.makedirs(logs)
    for i in range(60):
        name = f"20261218-{i:06d}-full-manual.log"
        p = os.path.join(logs, name)
        with open(p, "w") as f:
            f.write("x\n")
        os.utime(p, (1000000 + i, 1000000 + i))
    removed = runlog.prune_logs(logs, keep=50)
    left = sorted(os.listdir(logs))
    assert removed == 10 and len(left) == 50, (removed, len(left))
    assert left[0] == "20261218-000010-full-manual.log", left[0]

    hist = os.path.join(td, "history.jsonl")
    with open(hist, "w", encoding="utf-8") as f:
        for i in range(60):
            f.write(json.dumps({"run_id": f"20261218-{i:06d}-full-manual",
                                "group": "g"}) + "\n")
    assert runlog.prune_history(hist, keep=50) == 50
    rows = [json.loads(l) for l in open(hist, encoding="utf-8")]
    assert len(rows) == 50
    assert rows[0]["run_id"] == "20261218-000010-full-manual"
print("2 prune keep=50 logs+history OK")

# 3. default constant raised
assert runlog.KEEP_ROUNDS == 50
print("3 KEEP_ROUNDS default 50 OK")

# 4. wiring: model/template/form/migration/volt/runner
model = read("src/opnsense/mvc/app/models/OPNsense/Cfst/Cfst.xml")
assert "<version>1.11.0</version>" in model
assert '<log_keep_rounds type="IntegerField">' in model
assert "<default>50</default>" in model
assert "<MinimumValue>10</MinimumValue>" in model
assert "<MaximumValue>500</MaximumValue>" in model
tpl = read("src/opnsense/service/templates/OPNsense/Cfst/config.json")
assert '"log_keep_rounds"' in tpl and "log_keep_rounds" in tpl
form = read("src/opnsense/mvc/app/controllers/OPNsense/Cfst/forms/general.xml")
assert "cfst.general.log_keep_rounds" in form
mig = read("src/opnsense/mvc/app/models/OPNsense/Cfst/Migrations/M1_11_0.php")
assert "log_keep_rounds" in mig and "'50'" in mig
volt = read("src/opnsense/mvc/app/views/OPNsense/Cfst/index.volt")
assert 'id="logKeepRounds"' in volt
assert "只保留最近 <span" in volt
assert "refreshLogKeepRounds" in volt
runner = read("src/opnsense/scripts/OPNsense/Cfst/run_cfst.py")
assert "prune_logs(LOGS_DIR, keep=keep)" in runner
assert "prune_history(HISTORY_PATH, keep=keep)" in runner
print("4 wiring model/template/form/migration/volt/runner OK")

print("ALL OK")
