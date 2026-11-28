#!/usr/bin/env python3
"""os-cfst run-log tail: print the last N lines of the run log as JSON.

Reads /var/db/cfst/run.log (appended by run_async.py + run_cfst.py,
one round writes ~50-100 lines). Used by the manual-run live log
panel: the UI polls this every 15s while a round started from the
page is in flight. Scheduled (cron) rounds only append to the file;
they never touch this endpoint.

Usage: log_tail.py [limit]   (default 80)
Always prints valid JSON and exits 0 (empty lines when there is no
log yet).
"""
import json
import os
import sys

LOG_PATH = "/var/db/cfst/run.log"
DEFAULT_LIMIT = 80


def main():
    try:
        limit = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_LIMIT
    except ValueError:
        limit = DEFAULT_LIMIT
    limit = max(1, min(limit, 500))

    lines = []
    try:
        with open(LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                lines.append(line.rstrip("\n"))
    except FileNotFoundError:
        lines = []
    except OSError:
        lines = []

    print(json.dumps({"lines": lines[-limit:], "total": len(lines)},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
