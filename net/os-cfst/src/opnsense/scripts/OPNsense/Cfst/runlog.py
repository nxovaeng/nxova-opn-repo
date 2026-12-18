#!/usr/bin/env python3
"""Per-round run logs + history retention for os-cfst.

One round = one log file under /var/db/cfst/logs/, named
<YYYYMMDD-HHMMSS>-<full|latency|precheck>-<manual|cron>.log
(precheck = a COLO-precheck-only round, own log file); the filename
prefix is the run_id stamped into every history row of that round,
so the history tab can open the exact log. Only the newest
The newest log_keep_rounds log files and history rounds are
retained (configurable, default KEEP_ROUNDS=50, pruned at the
end of each round, under the run lock).

History rows written before run_ids existed have no run_id: they
count as ONE "legacy" round for retention and are dropped as a
whole once pushed out of the newest retained rounds.
"""
import json
import os
import re
import time

KEEP_ROUNDS = 50
RUN_ID_RE = re.compile(
    r"^\d{8}-\d{6}-(full|latency|precheck)-(manual|cron)(-\d+)?$")
LOG_NAME_RE = re.compile(
    r"^(\d{8}-\d{6}-(?:full|latency|precheck)-(?:manual|cron)(?:-\d+)?)\.log$")


def valid_run_id(run_id):
    """Strict whitelist: the only run_ids ever turned into a path."""
    return bool(run_id) and bool(RUN_ID_RE.match(run_id))


def make_run_id(mode, trigger, logs_dir, now=None):
    """Timestamped run_id; same-second collisions (the lock makes
    rounds serial, but a round can end and the next start within
    one second) get a -2/-3 suffix instead of overwriting."""
    stamp = time.strftime("%Y%m%d-%H%M%S",
                          time.localtime(now if now is not None else time.time()))
    base = f"{stamp}-{mode}-{trigger}"
    run_id = base
    n = 2
    while os.path.exists(os.path.join(logs_dir, run_id + ".log")):
        run_id = f"{base}-{n}"
        n += 1
    return run_id


def log_path(logs_dir, run_id):
    if not valid_run_id(run_id):
        return None
    return os.path.join(logs_dir, run_id + ".log")


def list_logs(logs_dir):
    """[(run_id, path)] of well-formed log files, oldest first.
    Name order is chronological (timestamp prefix); the -N suffix
    of a same-second collision sorts before the bare name, so sort
    by mtime then name to be exact."""
    out = []
    try:
        names = os.listdir(logs_dir)
    except OSError:
        return out
    for name in names:
        m = LOG_NAME_RE.match(name)
        if m:
            out.append((m.group(1), os.path.join(logs_dir, name)))
    out.sort(key=lambda t: (os.path.getmtime(t[1])
                            if os.path.exists(t[1]) else 0, t[0]))
    return out


def latest_log(logs_dir):
    """(run_id, path) of the newest log, or (None, None)."""
    logs = list_logs(logs_dir)
    return logs[-1] if logs else (None, None)


def prune_logs(logs_dir, keep=KEEP_ROUNDS):
    """Delete all but the newest `keep` log files. Returns count."""
    logs = list_logs(logs_dir)
    removed = 0
    for _run_id, path in logs[:-keep] if keep > 0 else logs:
        try:
            os.unlink(path)
            removed += 1
        except OSError:
            pass
    return removed


def prune_history(history_path, keep=KEEP_ROUNDS):
    """Truncate history.jsonl to the newest `keep` rounds.

    A round is the set of rows sharing one run_id; rows without a
    run_id (pre-upgrade) form a single legacy round. Rounds are
    ordered by first appearance in the file. Original line text
    and order are preserved; the rewrite is atomic (tmp + replace)
    and skipped entirely when nothing needs dropping. Malformed
    lines ride along with the legacy round. Returns rounds kept.
    """
    try:
        with open(history_path, "r", encoding="utf-8") as f:
            lines = [l.rstrip("\n") for l in f if l.strip()]
    except OSError:
        return 0
    keys = []
    seen = []
    for line in lines:
        key = "legacy"
        try:
            row = json.loads(line)
            if isinstance(row, dict) and row.get("run_id"):
                key = str(row["run_id"])
        except ValueError:
            pass
        keys.append(key)
        if key not in seen:
            seen.append(key)
    if len(seen) <= keep:
        return len(seen)
    keep_keys = set(seen[-keep:]) if keep > 0 else set()
    kept = [l for l, k in zip(lines, keys) if k in keep_keys]
    tmp = history_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for line in kept:
            f.write(line + "\n")
    os.replace(tmp, history_path)
    return len(keep_keys)


class Tee:
    """Write to several streams at once (log file + real stderr).
    A dead stream never breaks the round."""

    def __init__(self, *streams):
        self.streams = [s for s in streams if s is not None]

    def write(self, data):
        for s in self.streams:
            try:
                s.write(data)
            except Exception:
                pass
        return len(data)

    def flush(self):
        for s in self.streams:
            try:
                s.flush()
            except Exception:
                pass

    def isatty(self):
        return False
