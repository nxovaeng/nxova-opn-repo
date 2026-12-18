#!/usr/bin/env python3
"""os-cfst manual cleanup: latency cache, or run logs + history.

Two fixed targets, chosen by the configd action definition, never
by the frontend (no path ever crosses the API):

  cleanup.py latency-cache
      Delete /var/db/cfst/latency_cache.json (per-IP latency
      results plus the dead-IP and speed-failure negative-cache
      cooldown marks inside it) and colo_precheck_cache.json
      (long-lived official-trace colo grouping), so the next
      round TCPings the full candidate pool again, dead IPs
      included, speed sampling no longer skips negative-cached
      IPs, and COLO grouping is re-probed from scratch.
  cleanup.py logs
      Delete every *.log file in /var/db/cfst/logs/ and
      /var/db/cfst/history.jsonl (the history tab rows go with
      the logs).

Nothing else is touched: qualified_cache.json, current.json,
previous.json, pool.json, colo_cache.json and the group state
directories all stay.

Locking: the same run.lock a round holds, taken non-blocking and
held for the whole deletion. A round in flight therefore refuses
the cleanup (already_running), and a round starting mid-cleanup
sees the lock held and skips instead of writing into files being
deleted. The hold is milliseconds, so the skip window is tiny.

Output contract (configd script_output): exactly one JSON object
on stdout, exit code always 0; business failures (already
running, unlink errors, bad target) are JSON, not a nonzero exit.
Missing files are fine: removed counts what actually went away.
"""
import fcntl
import json
import os
import sys

STATE_DIR = "/var/db/cfst"
TARGETS = ("latency-cache", "logs")


def out(obj):
    print(json.dumps(obj, ensure_ascii=False))
    return 0


def _unlink(path):
    """(removed, error): missing file is removed=0, no error."""
    try:
        os.unlink(path)
        return 1, None
    except FileNotFoundError:
        return 0, None
    except OSError as e:
        return 0, f"{os.path.basename(path)}: {e}"


def clear_latency_cache(state_dir):
    removed = 0
    errors = []
    for name in ("latency_cache.json", "colo_precheck_cache.json"):
        n, err = _unlink(os.path.join(state_dir, name))
        removed += n
        if err:
            errors.append(err)
    return removed, errors


def clear_logs(state_dir):
    removed = 0
    errors = []
    logs_dir = os.path.join(state_dir, "logs")
    try:
        entries = list(os.scandir(logs_dir))
    except FileNotFoundError:
        entries = []
    except OSError as e:
        entries = []
        errors.append(f"logs/: {e}")
    for entry in entries:
        # Only plain *.log files directly in logs/; subdirectories,
        # symlinks and anything else stay untouched.
        if not entry.name.endswith(".log"):
            continue
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
        except OSError:
            continue
        n, err = _unlink(entry.path)
        removed += n
        if err:
            errors.append(err)
    n, err = _unlink(os.path.join(state_dir, "history.jsonl"))
    if err:
        errors.append(err)
    return removed, errors, bool(n)


def cleanup(target, state_dir=None):
    """Run one cleanup under the run lock; returns the result dict.
    state_dir defaults to the hardcoded STATE_DIR (the parameter
    exists only so sandbox tests can point at a tmp dir; main()
    never passes it)."""
    if state_dir is None:
        state_dir = STATE_DIR
    os.makedirs(state_dir, exist_ok=True)
    lock_path = os.path.join(state_dir, "run.lock")
    lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"result": "failed", "event": "already_running",
                    "error": "有一轮测速正在运行，拒绝清理，等本轮结束再试"}
        try:
            if target == "latency-cache":
                removed, errors = clear_latency_cache(state_dir)
                data = {"removed": removed}
            else:  # logs
                removed, errors, history = clear_logs(state_dir)
                data = {"removed": removed, "history_removed": history}
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
    finally:
        os.close(lock_fd)
    if errors:
        return {"result": "failed", "event": "cleanup_error",
                "error": "；".join(errors), **data}
    return {"result": "ok", "event": "cleaned", **data}


def main(argv):
    if len(argv) != 2 or argv[1] not in TARGETS:
        return out({"result": "failed", "event": "bad_target",
                    "error": "清理目标无效"})
    try:
        return out(cleanup(argv[1]))
    except Exception as e:
        return out({"result": "failed", "event": "cleanup_error",
                    "error": f"清理失败: {e}"})


if __name__ == "__main__":
    sys.exit(main(sys.argv))
