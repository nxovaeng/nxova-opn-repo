#!/usr/bin/env python3
"""os-cfst pool reader: print the persisted candidate pool filtered
by ISP as one JSON object.

Reads /var/db/cfst/pool.json (written by run_cfst.py each round:
every candidate with its latest latency, ISP tags and source).
Filter semantics = run_cfst.filter_by_isp: isp=all passes
everything; otherwise keep IPs tagged 'all' or with the isp tag
(untagged IPs are stored as ["all"] in pool.json).

Usage: pool.py [isp]   (isp = all/ct/cu/cm, default all)
Always prints valid JSON and exits 0 (empty list when no pool
has been written yet, e.g. before the first round).
"""
import json
import sys

POOL_PATH = "/var/db/cfst/pool.json"


def load_pool():
    try:
        with open(POOL_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"ts": 0, "total": 0, "ips": []}


def filter_pool(pool, isp):
    isp = (isp or "all").strip().lower()
    ips = pool.get("ips", []) or []
    if isp == "all":
        out = list(ips)
    else:
        out = [r for r in ips if "all" in (r.get("isp") or ["all"])
               or isp in (r.get("isp") or [])]
    # lowest latency first; unqualified (latency null) last
    out.sort(key=lambda r: (r.get("latency") is None, r.get("latency") or 0))
    return out


def main():
    isp = sys.argv[1] if len(sys.argv) > 1 else "all"
    pool = load_pool()
    rows = filter_pool(pool, isp)
    print(json.dumps({"ts": pool.get("ts", 0), "total": len(rows),
                      "ips": rows}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
