#!/usr/bin/env python3
"""Sandbox tests for os-cfst cleanup buttons (clear latency cache /
clear logs+history). Run from the plugin dir (net/os-cfst).
/tmp state only, no network, no box files touched."""
import fcntl
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "src", "opnsense", "scripts", "OPNsense", "Cfst")
sys.path.insert(0, SCRIPTS)

import cleanup

TMP = tempfile.mkdtemp(prefix="cfst-cleanup-test-")
print("tmp:", TMP)

KEEP = ["qualified_cache.json", "current.json", "previous.json",
        "pool.json", "colo_cache.json"]


def seed(state):
    os.makedirs(os.path.join(state, "logs", "subdir"), exist_ok=True)
    for name in KEEP + ["latency_cache.json", "colo_precheck_cache.json", "history.jsonl"]:
        with open(os.path.join(state, name), "w") as f:
            f.write("{}")
    for name in ["20261216-120000-full-manual.log",
                 "20261216-130000-full-cron.log",
                 "notes.txt"]:
        with open(os.path.join(state, "logs", name), "w") as f:
            f.write("x")
    with open(os.path.join(state, "logs", "subdir", "keep.log"), "w") as f:
        f.write("x")
    os.symlink(os.path.join(state, "pool.json"),
               os.path.join(state, "logs", "link.log"))


def exists(state, *parts):
    return os.path.lexists(os.path.join(state, *parts))


# ---------- 1. clear latency cache: latency + precheck cache go ----------
s1 = os.path.join(TMP, "s1")
seed(s1)
r = cleanup.cleanup("latency-cache", s1)
assert r == {"result": "ok", "event": "cleaned", "removed": 2}, r
assert not exists(s1, "latency_cache.json")
assert not exists(s1, "colo_precheck_cache.json")
for name in KEEP + ["history.jsonl"]:
    assert exists(s1, name), name
assert exists(s1, "logs", "20261216-120000-full-manual.log")
# idempotent: second clear is ok with removed=0
r = cleanup.cleanup("latency-cache", s1)
assert r["result"] == "ok" and r["removed"] == 0, r
print("1 clear latency cache OK")

# ---------- 2. clear logs: *.log + history, nothing else ----------
r = cleanup.cleanup("logs", s1)
assert r == {"result": "ok", "event": "cleaned", "removed": 2,
             "history_removed": True}, r
assert not exists(s1, "history.jsonl")
assert not exists(s1, "logs", "20261216-120000-full-manual.log")
assert not exists(s1, "logs", "20261216-130000-full-cron.log")
# non-log file, subdirectory contents, symlink and state files stay
assert exists(s1, "logs", "notes.txt")
assert exists(s1, "logs", "subdir", "keep.log")
assert exists(s1, "logs", "link.log")
for name in KEEP:
    assert exists(s1, name), name
r = cleanup.cleanup("logs", s1)
assert r["result"] == "ok" and r["removed"] == 0 \
    and r["history_removed"] is False, r
print("2 clear logs+history OK")

# ---------- 3. running round (lock held) refuses both ----------
s2 = os.path.join(TMP, "s2")
seed(s2)
lock_fd = os.open(os.path.join(s2, "run.lock"), os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
for target in ("latency-cache", "logs"):
    r = cleanup.cleanup(target, s2)
    assert r["result"] == "failed" and r["event"] == "already_running", r
assert exists(s2, "latency_cache.json") and exists(s2, "history.jsonl")
assert exists(s2, "logs", "20261216-120000-full-manual.log")
fcntl.flock(lock_fd, fcntl.LOCK_UN)
os.close(lock_fd)
# lock released: cleanup works again
assert cleanup.cleanup("latency-cache", s2)["removed"] == 2
print("3 already-running refusal OK")

# ---------- 4. paths are hardcoded: no frontend path accepted ----
# main() takes only the fixed target names; a path as target, an
# extra path argument, or no argument are all refused with JSON
# and exit 0 (script_output contract), deleting nothing.
s3 = os.path.join(TMP, "s3")
seed(s3)
cleanup.STATE_DIR = s3  # point the hardcoded dir at the sandbox
import io
from contextlib import redirect_stdout
for argv in (["cleanup.py", "/etc/passwd"],
             ["cleanup.py", "logs", "/etc"],
             ["cleanup.py", "latency-cache", s3],
             ["cleanup.py"],
             ["cleanup.py", "everything"]):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cleanup.main(argv)
    data = json.loads(buf.getvalue())
    assert rc == 0 and data["result"] == "failed" \
        and data["event"] == "bad_target", (argv, rc, data)
assert exists(s3, "latency_cache.json") and exists(s3, "history.jsonl")
# the real target names go through main() to the hardcoded dir
buf = io.StringIO()
with redirect_stdout(buf):
    rc = cleanup.main(["cleanup.py", "latency-cache"])
assert rc == 0 and json.loads(buf.getvalue())["removed"] == 2
assert not exists(s3, "latency_cache.json")
print("4 hardcoded paths / bad target OK")

# ---------- 5. CLI contract: one JSON object, exit 0 ----------
p = subprocess.run([sys.executable, os.path.join(SCRIPTS, "cleanup.py"),
                    "bogus"], capture_output=True, text=True)
assert p.returncode == 0, p
assert json.loads(p.stdout)["event"] == "bad_target", p.stdout
print("5 CLI JSON contract OK")

print("ALL CLEANUP TESTS PASSED")
