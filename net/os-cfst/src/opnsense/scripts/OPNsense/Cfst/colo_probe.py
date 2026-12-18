#!/usr/bin/env python3
"""COLO stage: pin each latency-qualified candidate IP to the
trace URL (curl --resolve, SNI/Host = trace domain, cert verify
on) and read colo= from /cdn-cgi/trace.

This is the cfst-gui funnel step between latency and download
speed: an IP can ping fast yet land on a far edge (or be refused
by this zone with Error 1034); only IPs whose colo is in the
user's whitelist go on to the speed probe. Non-200 (incl. 1034),
timeout and missing colo= all count as rejected, with the reason
tallied for the log. Successful colo answers are cached per
trace host (IP -> colo, TTL like the latency cache); failures
are never cached.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import resolve_candidates

COLO_RE = re.compile(r"^[A-Z]{3}$")


def parse_colo_filter(text):
    """Parse the whitelist: comma/space separated 3-letter codes,
    uppercased + deduped. Returns (codes, error); empty text is
    ([], None) = stage disabled."""
    codes = []
    for part in re.split(r"[,\s]+", (text or "").strip()):
        if not part:
            continue
        code = part.upper()
        if not COLO_RE.match(code):
            return [], f"COLO 代码无效: {part}（须为 3 字母机场码，如 NRT,SIN）"
        if code not in codes:
            codes.append(code)
    return codes, None


def trace_url_error(url):
    """Explicit trace URL must be https://<橙云域名>/cdn-cgi/trace."""
    err = resolve_candidates.pool_url_error(url, allow_empty=False)
    if err:
        return err
    parts = urllib.parse.urlparse(url.strip())
    if parts.scheme.lower() != "https":
        return "追踪 URL 须为 https://<橙云域名>/cdn-cgi/trace"
    if parts.path.rstrip("/") != "/cdn-cgi/trace":
        return "追踪 URL 路径须为 /cdn-cgi/trace"
    return None


def derive_trace_url(cfg, groups=None):
    """Trace URL: explicit colo_trace_url wins; otherwise derive
    https://<host>/cdn-cgi/trace from the first group test_url,
    else the general test_url, else the zone name. Returns
    (url, error); url empty + error when nothing derivable."""
    explicit = (cfg.get("colo_trace_url") or "").strip()
    if explicit:
        err = trace_url_error(explicit)
        return (explicit, None) if not err else ("", err)
    candidates = []
    for group in (groups or []):
        if group.get("test_url"):
            candidates.append(group["test_url"])
    if cfg.get("test_url"):
        candidates.append(cfg["test_url"])
    for cand in candidates:
        host = urllib.parse.urlparse(cand.strip()).hostname
        if host:
            return f"https://{host}/cdn-cgi/trace", None
    zone = (cfg.get("cf_zone_name") or "").strip()
    if zone:
        return f"https://{zone}/cdn-cgi/trace", None
    return "", "无法派生追踪 URL（无测速 URL / 域名），请在 IP源配置填 colo 追踪 URL"


def effective_trace_url(cfg, group, groups=None):
    """One group's trace URL. Returns (url, error, source) with
    source 'group' (own colo_trace_url override), 'global'
    (probe.colo_trace_url) or 'derived' (from a test_url host /
    zone name). Error 1034 is judged per zone, so a group writing
    into its own zone must screen with a trace hostname inside
    that zone; an invalid override is an error for THIS group
    only, never a silent fall-back to the global trace."""
    own = ((group or {}).get("colo_trace_url") or "").strip()
    if own:
        err = trace_url_error(own)
        return ("", err, "group") if err else (own, None, "group")
    url, err = derive_trace_url(cfg, groups)
    source = "global" if (cfg.get("colo_trace_url") or "").strip() \
        else "derived"
    return url, err, source


def parse_trace_body(body):
    """colo= value from a /cdn-cgi/trace body, or ''."""
    for line in (body or "").splitlines():
        if line.startswith("colo="):
            return line[5:].strip().upper()
    return ""


def trace_one(ip, url, timeout=5.0, connect_timeout=3.0):
    """One pinned trace request. Returns {ip, colo, code, reason};
    colo non-empty only on HTTP 200 with a colo= line. reason is
    '' on success, else error_1034 / http_<code> / timeout /
    curl_<rc> / no_colo."""
    parts = urllib.parse.urlparse(url)
    host = parts.hostname
    port = parts.port or 443
    clean_env = {k: v for k, v in os.environ.items()
                 if k.lower() not in ("http_proxy", "https_proxy",
                                      "all_proxy", "socks_proxy",
                                      "socks5_proxy", "no_proxy")}
    cmd = ["curl", "-s", "--noproxy", "*",
           "--resolve", f"{host}:{port}:{ip}",
           "--connect-timeout", str(connect_timeout),
           "--max-time", str(timeout),
           "-w", "\n%{http_code}", url]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           env=clean_env, timeout=timeout + 5)
    except subprocess.TimeoutExpired:
        return {"ip": ip, "colo": "", "code": "000", "reason": "timeout"}
    out = p.stdout or ""
    body, _, code = out.rpartition("\n")
    code = code.strip() or "000"
    if "1034" in body:
        return {"ip": ip, "colo": "", "code": code, "reason": "error_1034"}
    if code != "200":
        if p.returncode == 28:
            reason = "timeout"
        elif code == "000":
            reason = f"curl_{p.returncode}"
        else:
            reason = f"http_{code}"
        return {"ip": ip, "colo": "", "code": code, "reason": reason}
    colo = parse_trace_body(body)
    if not colo:
        return {"ip": ip, "colo": "", "code": code, "reason": "no_colo"}
    return {"ip": ip, "colo": colo, "code": code, "reason": ""}


def load_colo_cache(path, host, ttl_s, now=None):
    """{ip: colo} still fresh for this trace host."""
    now = time.time() if now is None else now
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        entries = data.get(host, {}) if isinstance(data, dict) else {}
    except Exception:
        return {}
    out = {}
    for ip, ent in entries.items():
        if isinstance(ent, dict) and ent.get("colo") \
                and now - float(ent.get("ts", 0)) <= ttl_s:
            out[ip] = ent["colo"]
    return out


def save_colo_cache(path, host, results, ttl_s, now=None,
                    verified_by=""):
    """Merge successful results into the cache file (per host),
    pruning expired entries for that host. verified_by annotates
    entries overwritten by a later verification probe (own-zone
    trace confirming/correcting the official precheck colo), so
    the source of the current value stays explicit."""
    now = time.time() if now is None else now
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    entries = data.get(host, {})
    if not isinstance(entries, dict):
        entries = {}
    entries = {ip: e for ip, e in entries.items()
               if isinstance(e, dict)
               and now - float(e.get("ts", 0)) <= ttl_s}
    for r in results:
        if r.get("colo"):
            ent = {"colo": r["colo"], "ts": now}
            if verified_by:
                ent["verified_by"] = verified_by
            entries[r["ip"]] = ent
    data[host] = entries
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
    except OSError:
        pass


def probe_colos(ips, url, concurrency=10, timeout=5.0,
                cache_path=None, cache_ttl_s=3600):
    """Trace every IP (cache first). Returns {ip: result}."""
    host = urllib.parse.urlparse(url).hostname or ""
    cached = load_colo_cache(cache_path, host, cache_ttl_s) \
        if cache_path else {}
    results = {}
    todo = []
    for ip in ips:
        if ip in cached:
            results[ip] = {"ip": ip, "colo": cached[ip],
                           "code": "200", "reason": "", "cached": True}
        else:
            todo.append(ip)
    if todo:
        with ThreadPoolExecutor(max_workers=max(1, concurrency)) as ex:
            for r in ex.map(lambda ip: trace_one(ip, url, timeout), todo):
                results[r["ip"]] = r
        if cache_path:
            save_colo_cache(cache_path, host,
                            [results[ip] for ip in todo], cache_ttl_s)
    return results


def apply_colo_filter(rows, results, whitelist):
    """Annotate rows with colo; keep only whitelisted when the
    whitelist is non-empty. Returns (kept_rows, distribution,
    reject_reasons) — distribution counts every successful colo,
    reject_reasons tallies failures plus not-in-whitelist."""
    dist = Counter()
    reasons = Counter()
    kept = []
    for row in rows:
        r = results.get(row["ip"], {})
        colo = r.get("colo", "")
        row["colo"] = colo
        if colo:
            dist[colo] += 1
        else:
            reasons[r.get("reason") or "no_colo"] += 1
        if not whitelist:
            kept.append(row)
        elif colo in whitelist:
            kept.append(row)
        elif colo:
            reasons["not_in_whitelist"] += 1
    return kept, dict(dist), dict(reasons)
