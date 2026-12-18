#!/usr/bin/env python3
"""Sandbox tests for the os-cfst async + per-IP cache fixes.
Run from the scripts dir. Uses only /tmp state, no box paths.
"""
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
os.chdir(HERE)

import fcntl

TMP = tempfile.mkdtemp(prefix="cfst-fix-test-")
print("tmp:", TMP)

# ---------- 1. run_async.py: started fast, detached process runs ----------
import run_async
run_async.STATE_DIR = TMP
run_async.LOCK_PATH = os.path.join(TMP, "run.lock")
# run_async pre-flight reads the rendered config.json: point it at a
# temp enabled config, otherwise it refuses with config_error.
run_async.CONFIG_PATH = os.path.join(TMP, "config.json")
with open(run_async.CONFIG_PATH, "w") as f:
    json.dump({"enabled": True}, f)
# stub runner: record invocation, sleep 2s, write a marker
STUB = os.path.join(TMP, "run_cfst.py")
with open(STUB, "w") as f:
    f.write("import sys, time\n"
            "open(%r, 'w').write('stub ran ' + ' '.join(sys.argv[1:]))\n"
            "time.sleep(2)\n" % os.path.join(TMP, "stub.out"))
run_async.BASE = TMP
sys.argv = ["run_async.py"]
t0 = time.time()
rc = run_async.main()
dt = time.time() - t0
print(f"1a starter rc={rc} dt={dt:.2f}s (must be <1s, rc 0)")
assert rc == 0 and dt < 1.0, "starter must return immediately"
time.sleep(3)
print("1b stub marker:", open(os.path.join(TMP, "stub.out")).read())
assert "stub ran --trigger manual" in open(os.path.join(TMP, "stub.out")).read()
print("1c no shared run.log:", not os.path.exists(os.path.join(TMP, "run.log")))

# ---------- 2. run_async.py: already_running when lock held ----------
lock_fd = os.open(run_async.LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o600)
fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
sys.argv = ["run_async.py"]
import io, contextlib
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc2 = run_async.main()
print("2 already_running output:", buf.getvalue().strip(), "rc=", rc2)
assert json.loads(buf.getvalue())["event"] == "already_running"
fcntl.flock(lock_fd, fcntl.LOCK_UN)
os.close(lock_fd)
print("2 OK")

# ---------- 3. per-IP cache: old-format migration + partial reuse ----------
import run_cfst
run_cfst.CACHE_PATH = os.path.join(TMP, "latency_cache.json")
now = time.time()
old_results = [
    {"ip": "1.1.1.1", "sent": 4, "recv": 4, "loss": 0.0, "latency": 12.0},
    {"ip": "2.2.2.2", "sent": 4, "recv": 4, "loss": 0.0, "latency": 300.0},  # over max
    {"ip": "3.3.3.3", "sent": 4, "recv": 0, "loss": 1.0, "latency": 9999.0},  # dead
]
with open(run_cfst.CACHE_PATH, "w") as f:
    json.dump({"ts": now, "candidates": ["1.1.1.1", "2.2.2.2", "3.3.3.3"],
               "results": old_results}, f)
cands = ["1.1.1.1", "2.2.2.2", "3.3.3.3", "4.4.4.4"]  # one new IP
cached, to_probe, dead = run_cfst.load_latency_cache(cands, 3600, 250, 0.2)
print("3 cached:", [c["ip"] for c in cached], "to_probe:", to_probe, "dead:", dead)
assert [c["ip"] for c in cached] == ["1.1.1.1"], "only the qualified IP is reused"
assert to_probe == ["2.2.2.2", "3.3.3.3", "4.4.4.4"], "over-max/dead/new must be probed"
assert dead == {}, "old-format cache without a dead key behaves as dead={}"

# simulate probing to_probe, then save merged and reload
fresh = [{"ip": "2.2.2.2", "sent": 4, "recv": 4, "loss": 0.0, "latency": 50.0},
         {"ip": "4.4.4.4", "sent": 4, "recv": 4, "loss": 0.0, "latency": 20.0}]
merged = sorted(cached + fresh, key=lambda x: x["latency"])
run_cfst.save_latency_cache(merged)
cached2, to_probe2, dead2 = run_cfst.load_latency_cache(cands, 3600, 250, 0.2)
print("3b reload cached:", [c["ip"] for c in cached2], "to_probe:", to_probe2)
assert to_probe2 == ["3.3.3.3"], "only the still-dead IP needs probing now"
assert [c["ip"] for c in cached2] == ["1.1.1.1", "4.4.4.4", "2.2.2.2"]
saved = json.load(open(run_cfst.CACHE_PATH))
assert isinstance(saved["results"], dict), "new format stores results as dict"
assert "candidates" not in saved, "new format drops the candidates list"
assert saved.get("dead") == {}, "save without dead writes an empty dead section"

# stale cache -> full re-probe (per-entry ts aged too)
_stale = {ip: dict(r, ts=now - 7200)
          for ip, r in saved["results"].items()}
with open(run_cfst.CACHE_PATH, "w") as f:
    json.dump({"ts": now - 7200, "results": _stale}, f)
cached3, to_probe3, dead3 = run_cfst.load_latency_cache(cands, 3600, 250, 0.2)
assert cached3 == [] and to_probe3 == cands and dead3 == {}, "stale cache must re-probe all"
print("3c stale -> full re-probe OK")

# threshold change -> previously-qualified IP no longer reused
with open(run_cfst.CACHE_PATH, "w") as f:
    json.dump({"ts": now, "results": saved["results"]}, f)
cached4, to_probe4, dead4 = run_cfst.load_latency_cache(cands, 3600, 10, 0.2)
assert "1.1.1.1" in to_probe4, "12ms entry must not be reused under a 10ms max"
print("3d threshold re-filter OK")

# ---------- 3e. dead marks: in-cooldown skipped, expired re-probed ----------
# 5.5.5.5 failed just now (still in its 24h cooldown), 6.6.6.6 failed
# 25h ago (expired). Both must be handled by the cooldown, not by the
# results-cache freshness window.
with open(run_cfst.CACHE_PATH, "w") as f:
    json.dump({"ts": now, "results": saved["results"],
               "dead": {"5.5.5.5": now, "6.6.6.6": now - 90000}}, f)
cands5 = ["1.1.1.1", "5.5.5.5", "6.6.6.6"]
cached5, to_probe5, dead5 = run_cfst.load_latency_cache(cands5, 3600, 250, 0.2)
print("3e cached:", [c["ip"] for c in cached5], "to_probe:", to_probe5, "dead:", dead5)
assert "5.5.5.5" in dead5 and "6.6.6.6" not in dead5, "expired dead entry must be pruned"
assert "5.5.5.5" not in to_probe5 and "5.5.5.5" not in [c["ip"] for c in cached5], \
    "in-cooldown dead IP is neither probed nor reused"
assert "6.6.6.6" in to_probe5, "expired dead IP re-enters to_probe"
assert [c["ip"] for c in cached5] == ["1.1.1.1"]

# save round-trips dead marks
run_cfst.save_latency_cache(cached5, dead5)
saved5 = json.load(open(run_cfst.CACHE_PATH))
assert saved5["dead"] == dead5, "dead section must survive a save/load round-trip"
# stale results file still honors dead marks (dead has its own 24h
# cooldown, independent of the 60-minute results window; otherwise
# scheduled rounds 16h apart would drop every dead mark).
with open(run_cfst.CACHE_PATH, "w") as f:
    json.dump({"ts": now - 7200, "results": _stale,
               "dead": {"5.5.5.5": now}}, f)
cached6, to_probe6, dead6 = run_cfst.load_latency_cache(cands5, 3600, 250, 0.2)
assert cached6 == [] and "5.5.5.5" not in to_probe6 and "5.5.5.5" in dead6, \
    "stale file discards results but keeps in-cooldown dead marks"
print("3e dead cooldown OK")
print("ALL SANDBOX TESTS PASSED")
