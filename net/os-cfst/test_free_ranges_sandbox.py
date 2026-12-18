#!/usr/bin/env python3
"""Sandbox tests for os-cfst free-plan allowlist default (model 1.7.0).
Run from the plugin dir (net/os-cfst). No network: sources disabled,
hand-filled seeds only."""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "src", "opnsense", "scripts", "OPNsense", "Cfst")
sys.path.insert(0, SCRIPTS)
os.chdir(SCRIPTS)

import resolve_candidates
import tcping

NEW = ["104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13"]
OLD15 = [
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22",
    "103.31.4.0/22", "141.101.64.0/18", "108.162.192.0/18",
    "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22",
    "198.41.128.0/17", "162.158.0.0/16", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
]

# 1. defaults: resolve + tcping in sync, full list retained
assert resolve_candidates.DEFAULT_CF_V4_RANGES == NEW
assert tcping.DEFAULT_CF_V4_RANGES == NEW
assert resolve_candidates.OFFICIAL_CF_V4_RANGES_FULL == OLD15
# commercial exclusion table untouched
assert "162.159.0.0/16" in resolve_candidates.DEFAULT_COMMERCIAL_V4_RANGES
print("1 defaults OK")

# 2. new default filters free-zone-1034 ranges, keeps 104/172
seeds = ("108.162.198.123,141.101.115.191,198.41.208.224,162.158.10.5,"
         "104.21.43.60,172.67.10.5,104.27.255.5,172.71.255.5,"
         "104.28.0.5,172.72.0.5")
ips, stats = resolve_candidates.build_candidates(
    cnames=[], use_vps789=False, use_cfpool=False, extra_ips=seeds)
assert ips == ["104.21.43.60", "104.27.255.5",
               "172.67.10.5", "172.71.255.5"], ips
assert stats["rejected_non_cf"] == 6, stats
print("2 free-range filter OK", ips, "rejected", stats["rejected_non_cf"])

# 3. empty cf_ranges follows the new built-in default
ips, stats = resolve_candidates.build_candidates(
    cnames=[], use_vps789=False, use_cfpool=False, cf_ranges="",
    extra_ips="108.162.198.123,104.21.43.60")
assert ips == ["104.21.43.60"] and stats["rejected_non_cf"] == 1
print("3 empty follows new default OK")

# 4. rejected count is unique IPs (same IP from two sources counts once)
resolve_candidates.resolve_domain = lambda d: {"108.162.198.123"}
try:
    ips, stats = resolve_candidates.build_candidates(
        cnames=["x.example.com"], use_vps789=False, use_cfpool=False,
        extra_ips="108.162.198.123,141.101.115.191")
finally:
    del resolve_candidates.resolve_domain
assert ips == [] and stats["rejected_non_cf"] == 2, stats
print("4 unique rejected count OK")

# 5. adding the full ranges back re-admits 108.162 etc, but the
#    commercial exclusion still blocks 162.159 / DNS infra
ips, stats = resolve_candidates.build_candidates(
    cnames=[], use_vps789=False, use_cfpool=False,
    cf_ranges=",".join(OLD15),
    extra_ips="108.162.198.123,162.159.10.5,198.41.128.5,162.158.10.5")
assert ips == ["108.162.198.123", "162.158.10.5"], ips
# 162.159 is outside even the full allowlist (162.158/16 only);
# 198.41.128.5 passes the allowlist but hits commercial exclusion
assert stats["excluded"] == 1 and stats["rejected_non_cf"] == 1, stats
print("5 full ranges back + commercial still excluded OK")

# 6. model XML: version, default, help carries full list for copy-paste
xml = open(os.path.join(
    HERE, "src/opnsense/mvc/app/models/OPNsense/Cfst/Cfst.xml")).read()
assert "<version>1.10.0</version>" in xml
assert "<default>%s</default>" % ",".join(NEW) in xml
assert ", ".join(OLD15) in xml, "help must carry the full 15 for copy-paste"
pool = open(os.path.join(
    HERE, "src/opnsense/mvc/app/controllers/OPNsense/Cfst/forms/pool.xml")).read()
assert ", ".join(OLD15) in pool
print("6 model/form help OK")

# 7. migration file: old-default list + new default + normalize compare
mig = open(os.path.join(
    HERE, "src/opnsense/mvc/app/models/OPNsense/Cfst/Migrations/M1_7_0.php")).read()
for r in OLD15:
    assert "'%s'" % r in mig, r
assert ",".join(NEW) in mig
assert "preg_split" in mig and "sort($parts)" in mig

def migrate(current):
    """Mirror of M1_7_0::run normalization for logic checking."""
    current = current.strip()
    if current == "":
        return current
    parts = sorted(p for p in re.split(r"[,\s]+", current) if p)
    return ",".join(NEW) if parts == sorted(OLD15) else current

assert migrate(",".join(OLD15)) == ",".join(NEW)
assert migrate(", ".join(reversed(OLD15))) == ",".join(NEW)  # order/space
assert migrate("104.16.0.0/13") == "104.16.0.0/13"          # custom kept
assert migrate(",".join(OLD15[:-1])) == ",".join(OLD15[:-1])  # near-miss kept
assert migrate("") == ""                                      # empty stays
assert migrate(",".join(NEW)) == ",".join(NEW)                # already new
print("7 migration logic OK")

# 8. run log carries the coarse-filter count
run_src = open(os.path.join(SCRIPTS, "run_cfst.py")).read()
assert "白名单外粗筛" in run_src and "rejected_non_cf" in run_src
print("8 log count OK")

print("ALL OK")
