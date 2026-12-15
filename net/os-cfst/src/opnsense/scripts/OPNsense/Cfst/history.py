#!/usr/bin/env python3
"""os-cfst history reader: print the last N history rows as one JSON array.

Reads /var/db/cfst/history.jsonl (one JSON object per run, newest last),
returns newest first. Malformed lines are skipped. Always prints valid
JSON and exits 0 (empty array when there is no history yet).

Usage: history.py [limit]   (default 500)
"""
import json
import os
import sys

HISTORY_PATH = "/var/db/cfst/history.jsonl"
DEFAULT_LIMIT = 500


def main():
    try:
        limit = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_LIMIT
    except ValueError:
        limit = DEFAULT_LIMIT
    limit = max(1, min(limit, 5000))

    rows = []
    try:
        with open(HISTORY_PATH, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except FileNotFoundError:
        rows = []
    except OSError:
        rows = []

    rows = [r for r in rows if isinstance(r, dict)]
    for r in rows:
        # UI 事件列只分手动/定时: 新行带 trigger 字段; legacy 行
        # 从 run_id 后缀 (-manual/-cron) 推导, 推导不出按手动。
        # 详细 event 原样保留供诊断 (备注列小字展示)。
        if r.get("trigger") not in ("manual", "cron"):
            run_id = str(r.get("run_id") or "")
            r["trigger"] = "cron" if run_id.endswith("-cron") else "manual"
    rows.sort(key=lambda r: r.get("ts", 0), reverse=True)
    print(json.dumps(rows[:limit], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
