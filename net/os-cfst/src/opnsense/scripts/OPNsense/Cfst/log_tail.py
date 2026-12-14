#!/usr/bin/env python3
"""os-cfst run-log reader: latest-log tail, or one round's full log.

Per-round logs live in /var/db/cfst/logs/<run_id>.log (see
runlog.py). Two call shapes, one configd parameter:

  log_tail.py [limit]    last N lines of the NEWEST log file
                         (manual-run live panel, polled every 15s)
  log_tail.py <run_id>   full text of that round's log (history
                         tab "日志" button); run_id is whitelist
                         validated before it ever becomes a path

Always prints one JSON object {"lines", "total", "run_id"} and
exits 0 (empty lines when there is no log yet / unknown run_id).
"""
import json
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import runlog

LOGS_DIR = "/var/db/cfst/logs"
DEFAULT_LIMIT = 80
MAX_FULL_LINES = 5000


def read_lines(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return [line.rstrip("\n") for line in f]
    except OSError:
        return []


def main():
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if runlog.valid_run_id(arg):
        path = runlog.log_path(LOGS_DIR, arg)
        lines = read_lines(path) if path else []
        print(json.dumps({"lines": lines[-MAX_FULL_LINES:],
                          "total": len(lines), "run_id": arg},
                         ensure_ascii=False))
        return 0
    try:
        limit = int(arg) if arg else DEFAULT_LIMIT
    except ValueError:
        limit = DEFAULT_LIMIT
    limit = max(1, min(limit, 500))
    run_id, path = runlog.latest_log(LOGS_DIR)
    lines = read_lines(path) if path else []
    print(json.dumps({"lines": lines[-limit:], "total": len(lines),
                      "run_id": run_id or ""}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
