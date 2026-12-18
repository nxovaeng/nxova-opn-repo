#!/usr/bin/env python3
"""os-cfst runner: one preferred-IP round on the OPNsense box.

Orchestrates the ported tool modules (resolve_candidates ->
tcping -> speed_probe -> cf_update.decide) using the JSON config
rendered by the configd template (/usr/local/etc/cfst/config.json).
No config.env file is read anywhere.

Locking: ONE lock for the whole run, taken here only
(/var/db/cfst/run.lock, fcntl.flock, non-blocking). Sub-steps take
no locks. This deliberately avoids the nested-flock bug of the
standalone tool, where run_all.sh held the lock while
run_instance.sh tried to re-lock the same file and skipped the
instance after a 120s wait.

Output contract (configd script_output): progress goes to stderr;
exactly ONE JSON object goes to stdout; exit code is always 0
(business failures are JSON, not a nonzero exit).
"""
import argparse
import asyncio
import contextlib
import fcntl
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import cf_update
import colo_probe
import resolve_candidates
import runlog
import speed_probe
import tcping

STATE_DIR = "/var/db/cfst"
LOCK_PATH = os.path.join(STATE_DIR, "run.lock")
CONFIG_PATH = "/usr/local/etc/cfst/config.json"
CACHE_PATH = os.path.join(STATE_DIR, "latency_cache.json")
HISTORY_PATH = os.path.join(STATE_DIR, "history.jsonl")
POOL_PATH = os.path.join(STATE_DIR, "pool.json")
LOGS_DIR = os.path.join(STATE_DIR, "logs")
COLO_CACHE_PATH = os.path.join(STATE_DIR, "colo_cache.json")
# COLO precheck (model 1.10.0): official-domain trace reads colo
# only (never judges 1034 -- the official zone refuses nobody),
# cached per IP long-lived in its OWN file, keyed by source trace
# host, never mixed with the own-zone colo_cache judgement above.
# Colo is a path property: the cache is only valid from this
# gateway's vantage, which is exactly where it is probed.
OFFICIAL_TRACE_URL = "https://speed.cloudflare.com/cdn-cgi/trace"
OFFICIAL_TRACE_HOST = "speed.cloudflare.com"
PRECHECK_CACHE_PATH = os.path.join(STATE_DIR, "colo_precheck_cache.json")


def log(msg):
    print(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg, flush=True)


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError("config.json 不是 JSON 对象")
    return cfg


def log_keep_rounds(cfg):
    """Retention rounds from config, clamped to the model range
    (10-500, default 50) so a hand-edited/old config.json can
    never prune everything or keep unbounded logs."""
    try:
        keep = int(cfg.get("log_keep_rounds", 50))
    except (TypeError, ValueError):
        keep = 50
    return max(10, min(500, keep))


def cfg_float(cfg, key, default):
    try:
        return float(cfg.get(key, default))
    except (TypeError, ValueError):
        return float(default)


def cfg_int(cfg, key, default):
    try:
        return int(cfg.get(key, default))
    except (TypeError, ValueError):
        return int(default)


def split_list(text):
    return [p.strip() for p in (text or "").split(",") if p.strip()]


def split_lines(text):
    """Split on commas AND any whitespace (one URL per line in a
    textbox, commas also accepted). URLs never contain whitespace,
    so splitting on it is safe even if a model default's newlines
    ever collapse to spaces."""
    return [p.strip() for p in re.split(r"[,\s]+", text or "") if p.strip()]


def load_cnames(cfg):
    """Preferred CNAME domains: from the rendered config
    (probe.preferred_cnames, default = the shipped cnames.txt
    contents). The cnames.txt file is only read when the config
    predates the setting (key missing entirely, i.e. config.json
    rendered before the upgrade). The old general.extra_cnames
    field was removed (probe.preferred_cnames already covers it)."""
    if "preferred_cnames" in cfg:
        return split_list(cfg.get("preferred_cnames", ""))
    domains = []
    cname_file = os.path.join(BASE, "cnames.txt")
    if os.path.exists(cname_file):
        with open(cname_file, "r", encoding="utf-8") as f:
            domains = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    return domains


def cfg_bool(cfg, key, default):
    """JSON boolean / legacy string toggle with a default for
    configs rendered before the field existed."""
    return cfg.get(key, default) not in (
        False, "0", 0, "false", "False", "")


def effective_tcping_params(cfg, local_clean):
    """(concurrency, count) for the latency round. Local-clean
    mode raises concurrency to 20-30 and cuts attempts 4 -> 2
    (2026-12-17 home round: 660 targets x 4 at concurrency 6
    took ~9 min, UI reported no-response). Legacy mode keeps the
    configured concurrency and 4 attempts."""
    concurrency = cfg_int(cfg, "tcping_concurrency", 6)
    if local_clean:
        return min(30, max(concurrency, 20)), 2
    return max(1, concurrency), 4


def drop_1034_rows(rows, results):
    """Local-clean 1034 prescreen: drop latency rows the trace
    probe rejected with error_1034 (this zone cannot use them).
    Other failures (timeout etc.) stay: only 1034 is a definite
    per-zone refusal. Returns (kept_rows, dropped_count)."""
    kept = [r for r in rows
            if (results.get(r["ip"], {}) or {}).get("reason")
            != "error_1034"]
    return kept, len(rows) - len(kept)


def load_latency_cache(candidates, max_age_s, latency_max, loss_max,
                       dead_cooldown_s=86400):
    """Per-IP latency cache: return (cached, to_probe, dead).

    The old cache required the whole candidate SET to be identical
    between runs, which almost never happens (CNAME answers and the
    VPS789 API shift a few IPs every round: 204 -> 198 in 5 minutes
    on the test box), so every round re-probed everything. Now each
    IP's result is reused individually while the cache file is fresh,
    re-filtered through the CURRENT thresholds; only new or
    previously-unqualified IPs are probed. Old format (results as a
    list, plus a candidates list) is migrated on read.

    dead is {ip: fail_epoch} for IPs that failed probing in an
    earlier round (all handshakes timed out, or latency/loss over
    the thresholds) and are still inside their cooldown: they are
    neither reused nor re-probed until the cooldown expires, then
    they re-enter to_probe automatically. Dead marks live in the
    same file but are judged by their own cooldown, NOT by the
    results-cache freshness window: the file can be stale (results
    discarded, full re-probe of the live IPs) while a dead mark is
    still valid — otherwise scheduled rounds 16h apart would drop
    every dead mark, since the results window is only 60 minutes.
    A cache file without a "dead" key (pre-upgrade) behaves as
    dead={}.
    """
    now = time.time()
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            cache = json.load(f)
        if not isinstance(cache, dict):
            raise ValueError("cache is not an object")
    except Exception:
        return [], list(candidates), {}
    # Dead marks: prune expired + IPs no longer in the candidate set.
    dead = {}
    raw_dead = cache.get("dead", {})
    if isinstance(raw_dead, dict):
        cand_set = set(candidates)
        for ip, fail_ts in raw_dead.items():
            try:
                fail_ts = float(fail_ts)
            except (TypeError, ValueError):
                continue
            if ip in cand_set and now - fail_ts <= dead_cooldown_s:
                dead[ip] = fail_ts
    # Results: reuse per entry while fresh. Entries carry their
    # own ts (subset rounds preserve non-subset results without
    # extending their life); legacy entries without ts fall back
    # to the file ts. Dead IPs never enter cached or to_probe.
    try:
        file_ts = float(cache.get("ts", 0))
    except (TypeError, ValueError):
        file_ts = 0
    raw = cache.get("results", [])
    by_ip = {}
    if isinstance(raw, dict):
        by_ip = raw
    elif isinstance(raw, list):
        for r in raw:
            if isinstance(r, dict) and r.get("ip"):
                by_ip[r["ip"]] = r
    cached, to_probe = [], []
    for ip in candidates:
        if ip in dead:
            continue
        r = by_ip.get(ip)
        try:
            entry_ts = float(r.get("ts", file_ts)) \
                if isinstance(r, dict) else 0
        except (TypeError, ValueError):
            entry_ts = 0
        if (isinstance(r, dict) and now - entry_ts <= max_age_s
                and int(r.get("recv", 0)) > 0
                and float(r.get("latency", 9999.0)) <= latency_max
                and float(r.get("loss", 1.0)) <= loss_max):
            cached.append({"ip": ip, "sent": int(r.get("sent", 0)),
                           "recv": int(r.get("recv", 0)),
                           "loss": float(r.get("loss", 0.0)),
                           "latency": float(r.get("latency", 9999.0)),
                           "ts": entry_ts})
        else:
            to_probe.append(ip)
    cached.sort(key=lambda x: x["latency"])
    return cached, to_probe, dead


def _read_cache_file():
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            cache = json.load(f)
        return cache if isinstance(cache, dict) else {}
    except Exception:
        return {}


def save_latency_cache(results, dead=None):
    """Store per-IP results (only IPs in the current candidate set;
    IPs that dropped out of the set are forgotten and re-probed if
    they come back). `results` is the merged qualified list; `dead`
    is the merged dead dict {ip: fail_epoch}, already pruned to the
    current candidate set by the caller. The speed_dead negative
    cache (below) lives in the same file and is carried over
    untouched -- this rewrite must not wipe it."""
    try:
        by_ip = {}
        for r in results:
            if isinstance(r, dict) and r.get("ip"):
                ent = dict(r)
                ent.setdefault("ts", time.time())
                by_ip[r["ip"]] = ent
        speed_dead = _read_cache_file().get("speed_dead", {})
        with open(CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "results": by_ip,
                       "dead": dead or {},
                       "speed_dead": speed_dead
                       if isinstance(speed_dead, dict) else {}}, f)
    except Exception as e:
        log(f"延迟缓存写入失败 (忽略): {e}")


# 测速负缓存: 全站失败 (每站都试过且速度=0, 典型全站 403 --
# IP x zone 对各测速站均不可用) 的 IP 记冷却, 冷却内抽样跳过
# 不占测速名额。单站 403/429 换站成功不记; 全站 429 是测速站
# 限流不是 IP 的问题, 不记。存 latency_cache.json 的 speed_dead
# 键 {ip: fail_epoch}: 清延迟缓存删整文件, 负缓存一并清; 冷却
# 时长复用 dead_cooldown (默认 24h), 与死 IP 标记同口径。
def load_speed_dead(candidates, cooldown_s=86400):
    """Return {ip: fail_epoch} still inside cooldown, pruned to
    the candidate set (expired / dropped-out marks forgotten)."""
    raw = _read_cache_file().get("speed_dead", {})
    if not isinstance(raw, dict):
        return {}
    now = time.time()
    cand_set = set(candidates)
    out = {}
    for ip, fail_ts in raw.items():
        try:
            fail_ts = float(fail_ts)
        except (TypeError, ValueError):
            continue
        if ip in cand_set and now - fail_ts <= cooldown_s:
            out[ip] = fail_ts
    return out


def save_speed_dead(speed_dead):
    """Persist the merged speed_dead dict into latency_cache.json,
    preserving ts/results/dead. A missing file (cache cleared
    mid-round) is recreated with ts=0 so no stale results revive."""
    try:
        cache = _read_cache_file()
        cache.setdefault("ts", 0)
        cache.setdefault("results", {})
        cache.setdefault("dead", {})
        cache["speed_dead"] = speed_dead or {}
        with open(CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump(cache, f)
    except Exception as e:
        log(f"测速负缓存写入失败 (忽略): {e}")


def check_test_url(url, timeout=10):
    """HEAD-ish reachability check for the speedtest file.

    Uses GET with Range bytes=0-0 (some servers dislike HEAD); 200 or
    206 both pass. Returns (ok, error_text). Proxy env vars are
    stripped: the probe must measure the direct path, not a proxy.
    """
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception as e:
        return False, f"测速 URL 解析失败: {e}"
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False, "测速 URL 无效 (须为 http(s) 且带域名)"
    clean_env = {k: v for k, v in os.environ.items()
                 if k.lower() not in ("http_proxy", "https_proxy", "all_proxy",
                                      "socks_proxy", "socks5_proxy", "no_proxy")}
    old_env = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(clean_env)
        req = urllib.request.Request(url, method="GET",
                                     headers={"Range": "bytes=0-0",
                                              "User-Agent": "cfst-check/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status in (200, 206):
                return True, ""
            return False, f"测速 URL 返回 HTTP {resp.status}"
    except urllib.error.HTTPError as e:
        return False, f"测速 URL 返回 HTTP {e.code}"
    except Exception as e:
        return False, f"测速 URL 不可达: {e}"
    finally:
        os.environ.clear()
        os.environ.update(old_env)


def build_speed_sites(group_test_url, extra_text):
    """Effective speed-test station table for one group:
    [group test_url] + probe.speed_test_urls lines, deduped in
    order. Rotating candidates across stations spreads the
    download requests so no single station (speed.cloudflare.com
    in particular) rate-limits the round with HTTP 429 when the
    box is fast; the file stays 50MB. Empty extra list = the
    single group station, behavior unchanged. Invalid lines are
    collected as errors (save-time validation rejects them, this
    is the runtime re-check) and skipped. Returns (sites, errors)
    with sites = [{url, host, port}]."""
    urls = []
    seen = set()
    errors = []
    candidates = [(group_test_url or "").strip()]
    candidates += split_lines(extra_text or "")
    for url in candidates:
        if not url or url in seen:
            continue
        seen.add(url)
        err = resolve_candidates.pool_url_error(url)
        if err:
            errors.append(f"{url} ({err})")
            continue
        parsed = urllib.parse.urlparse(url)
        label = parsed.hostname
        if parsed.query:
            label = f"{label}?{parsed.query}"[:64]
        urls.append({
            "url": url,
            "host": parsed.hostname,
            "port": parsed.port or (443 if parsed.scheme == "https" else 80),
            "label": label,
        })
    return urls, errors


def filter_speed_sites(sites, check_fn=None, log_fn=None):
    """Pre-flight each station (Range GET via check_test_url);
    unreachable stations are dropped for this round. Returns the
    surviving sites; empty = caller reports url_unreachable."""
    check_fn = check_fn or check_test_url
    log_fn = log_fn or log
    alive = []
    for site in sites:
        ok, err = check_fn(site["url"])
        if ok:
            alive.append(site)
        else:
            log_fn(f"  测速站不可达, 本轮剔除: {site['url']} ({err})")
    return alive


def probe_candidates_rotating(selected, sites, probe_fn, max_time,
                              connect_timeout, log_fn=None,
                              group_name=""):
    """Speed-probe candidates round-robin across stations.

    Candidate i starts at station i % len(sites) (skipping cooled
    stations). A 429 cools that station for the rest of the round
    and the candidate retries on the next available station
    (each station at most once per candidate); if every station
    is cooled/429 the candidate fails with reason 429 and the
    round carries on. A 403 also retries on the next station but
    does NOT cool it: the edge judges IP usability per SNI zone,
    so 403 is an IP x zone property (this candidate may be fine
    on the user's own zone) while other candidates can still
    measure on that station. Other failures are the candidate's
    own problem and are not retried. Single station = unchanged
    behaviour. Returns a list parallel to `selected`:
    {candidate, result, site}."""
    log_fn = log_fn or log
    cooled = set()
    out = []
    n = len(sites)
    for idx, cand in enumerate(selected):
        result = None
        used = None
        tried = []
        codes = []
        cooled_before = set(cooled)
        for step in range(n):
            site = sites[(idx + step) % n]
            if site["url"] in cooled or site["url"] in tried:
                continue
            tried.append(site["url"])
            r = probe_fn(cand["ip"], site["url"], site["host"],
                         site["port"], max_time, connect_timeout)
            code = str(r.get("code"))
            codes.append(code)
            if code in ("429", "403"):
                if code == "429":
                    cooled.add(site["url"])
                more = any(s["url"] not in cooled
                           and s["url"] not in tried for s in sites)
                if code == "429":
                    log_fn(f"  [{group_name}] 测速站 {site['label']} "
                           f"返回 429, 本轮冷却不再分配"
                           + (f", {cand['ip']} 换站重试" if more else ""))
                elif n > 1:
                    log_fn(f"  [{group_name}] {cand['ip']} 在测速站 "
                           f"{site['label']} 返回 403 "
                           f"(该 IP 对此 zone 不可用, 不冷却该站)"
                           + (", 换站重试" if more else ""))
                result, used = r, site
                continue
            result, used = r, site
            break
        if result is None:
            # Every station already cooled before this candidate.
            result = {"time": 0.0, "size": 0.0, "speed": 0.0,
                      "code": "429", "err": "HTTP 429 (全部测速站冷却)"}
            used = sites[idx % n]
        elif str(result.get("code")) == "429" and not result.get("err"):
            result = dict(result, err="HTTP 429 (全部测速站限流)")
        elif (str(result.get("code")) == "403" and len(codes) > 1
                and all(c == "403" for c in codes)):
            result = dict(result, err="HTTP 403 (全部测速站均 403, "
                                      "该 IP 对各站 zone 均不可用)")
        # 全站失败判定 (测速负缓存依据): 速度=0, 至少真试过一站,
        # 不是全站 429 (站限流非 IP 问题), 且没有未试的可用站
        # (未试的只剩本候选开始前已冷却的站 -- 那些站本轮对谁
        # 都不可用, 不算漏试)。单站失败后还有可用站没试 (如首站
        # 超时不重试) 不算全站失败, 不记负缓存。
        untried_available = [s for s in sites
                             if s["url"] not in tried
                             and s["url"] not in cooled_before]
        all_sites_failed = bool(
            (result.get("speed") or 0.0) <= 0 and codes
            and not all(c == "429" for c in codes)
            and not untried_available)
        out.append({"candidate": cand, "result": result, "site": used,
                    "codes": codes,
                    "all_sites_failed": all_sites_failed})
    return out


def current_ips(state_dir):
    return cf_update.state_ips(
        cf_update.load_json(os.path.join(state_dir, "current.json")))


def current_ip(state_dir):
    ips = current_ips(state_dir)
    return ips[0] if ips else ""


# 达标候选缓存: 完整测速轮里达标但未入选 DNS 前 2 的候选存组
# 状态目录, 下轮抽样优先测 (仍须过本轮 COLO/ISP 筛)。上限 20
# 个按 score 降序, 7 天过期。
QUALIFIED_CACHE_MAX = 20
QUALIFIED_CACHE_TTL = 7 * 86400
QUALIFIED_PRIORITY_MAX = 10
# 抽样测速后达标太少补测: 达标 <3 (DNS 前 2 + 1 个储备) 时
# 从剩余 trace 后候选按分档顺序补测至多 10 个, 合并排序。
SPEED_QUALIFIED_MIN = 3
SPEED_SUPPLEMENT_MAX = 10


def load_qualified_cache(state_dir, now=None):
    now = time.time() if now is None else now
    data = cf_update.load_json(
        os.path.join(state_dir, "qualified_cache.json"))
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return []
    fresh = [e for e in entries if isinstance(e, dict) and e.get("ip")
             and now - float(e.get("ts", 0)) <= QUALIFIED_CACHE_TTL]
    fresh.sort(key=lambda e: e.get("score") or 0.0, reverse=True)
    return fresh[:QUALIFIED_CACHE_MAX]


def refresh_qualified_cache(state_dir, rows, speed_min, written_ips,
                            now=None):
    """Merge this round's qualified-but-not-written rows into the
    cache (dedupe by IP, newest wins), prune expired, cap 20 by
    score. Returns the stored entries."""
    now = int(time.time()) if now is None else now
    merged = {e["ip"]: e for e in load_qualified_cache(state_dir, now)}
    for r in rows:
        if (r.get("speed") or 0.0) >= speed_min \
                and r["ip"] not in written_ips:
            merged[r["ip"]] = {
                "ip": r["ip"],
                "score": round(cf_update.weighted_score(r), 4),
                "latency": r.get("latency"),
                "speed": round(r["speed"], 2),
                "colo": r.get("colo", ""),
                "ts": now,
            }
    entries = sorted(merged.values(),
                     key=lambda e: e.get("score") or 0.0,
                     reverse=True)[:QUALIFIED_CACHE_MAX]
    os.makedirs(state_dir, exist_ok=True)
    cf_update.save_json(
        os.path.join(state_dir, "qualified_cache.json"),
        {"entries": entries, "updated_at": now})
    return entries


def append_history_row(row):
    """Write one history row to the top-level history.jsonl.

    NOT cf_update.append_history: decide(state_dir=<group dir>)
    repoints cf_update's module-global STATE_DIR at the group dir,
    so the shared append_history would land the row in the group's
    history.jsonl instead of /var/db/cfst/history.jsonl.
    """
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(HISTORY_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as e:
        log(f"历史写入失败 (忽略): {e}")


def normalize_isp(isp):
    isp = (isp or "all").strip().lower()
    return isp if isp in ("all", "ct", "cu", "cm") else "all"


def group_enabled(value):
    """Group enabled switch (model 1.10.0): missing/empty = enabled
    (pre-1.10.0 configs and unmigrated items stay on), only an
    explicit false/0/'0'/'false' disables."""
    if value is None or value == "":
        return True
    return value not in (False, 0, "0", "false", "False")


def load_groups(cfg):
    """Normalize cfg['groups'] (Jinja-rendered array) to a list of
    group dicts {enabled, name, test_url, record_names[list], isp,
    colo_filter, zone_name, colo_trace_url}. enabled missing =
    True (old configs); a disabled group is skipped by scheduled
    and global manual rounds but still runs on an explicit
    per-group manual run. colo_filter
    missing/empty = inherit
    the global probe.colo_filter default; test_url empty = inherit
    the general default test_url (both empty -> the group is
    skipped at speed time, named in log/history); zone_name
    empty = inherit the general cf_zone_name/cf_zone_id, set =
    this group writes its records into that zone (looked up by
    name; the general zone id is never reused for it);
    colo_trace_url empty = inherit the global probe trace URL
    (then the derived one), set = screen 1034/colo with a trace
    hostname inside this group's own zone.

    The template renders a clean JSON array, but the loader also
    tolerates the other shapes an OPNsense ArrayField can take in
    rendered JSON: a single item as a plain dict, or {uuid: {...}}
    wrappers (single dict or list of them). Empty/missing groups ->
    one legacy 'default' group from general.test_url / record_name /
    isp, so old configs work unchanged after upgrade.
    """
    raw = cfg.get("groups")
    groups = []
    if isinstance(raw, dict):
        raw = [raw] if "name" in raw else list(raw.values())
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and "name" not in item and len(item) == 1:
                item = next(iter(item.values()))
            if not isinstance(item, dict):
                continue
            name = (item.get("name") or "").strip()
            test_url = (item.get("test_url") or "").strip() \
                or (cfg.get("test_url") or "").strip()
            records = split_list(item.get("record_names", ""))
            isp = normalize_isp(item.get("isp", "all"))
            colo_filter = (item.get("colo_filter") or "").strip()
            zone_name = cf_update.normalize_zone_name(
                item.get("zone_name") or "")
            colo_trace_url = (item.get("colo_trace_url") or "").strip()
            if not name and not records:
                continue
            groups.append({"enabled": group_enabled(item.get("enabled")),
                           "name": name, "test_url": test_url,
                           "record_names": records, "isp": isp,
                           "colo_filter": colo_filter,
                           "zone_name": zone_name,
                           "colo_trace_url": colo_trace_url})
    if groups:
        return groups
    return [{"enabled": True, "name": "default",
             "test_url": (cfg.get("test_url") or "").strip(),
             "record_names": split_list(cfg.get("record_name", "")),
             "isp": normalize_isp(cfg.get("isp", "all")),
             "colo_filter": "", "zone_name": "",
             "colo_trace_url": ""}]


def filter_by_isp(rows, isp_tags, group_isp):
    """Keep latency rows usable by a group: group isp 'all' passes
    everything; otherwise keep untagged IPs, or IPs tagged 'all',
    or IPs tagged with the group's isp. Untagged = CNAME / official
    / offline-seed IPs (not in isp_tags), usable by every group."""
    group_isp = normalize_isp(group_isp)
    if group_isp == "all":
        return list(rows)
    out = []
    for r in rows:
        tags = (isp_tags or {}).get(r["ip"])
        if not tags or "all" in tags or group_isp in tags:
            out.append(r)
    return out


def write_pool(candidates, latency_results, isp_tags, sources,
               precheck_results=None):
    """Write pool.json: the current round's candidate pool with the
    latest latency/loss (null when unqualified), ISP tags and source,
    for the IP池 tab and the pool API. Untagged IPs are stored as
    ["all"] (usable by every group), matching filter_by_isp.
    precheck_colo is the official-trace precheck grouping per IP
    ("" when unknown), shown/filterable in the IP池 tab; colo stays
    the own-zone trace annotation."""
    by_ip = {r["ip"]: r for r in latency_results}
    pre = precheck_results or {}
    ips = []
    for ip in candidates:
        r = by_ip.get(ip)
        tags = (isp_tags or {}).get(ip)
        ips.append({
            "ip": ip,
            "latency": (r["latency"] if r else None),
            "loss": (r["loss"] if r else None),
            "isp": sorted(tags) if tags else ["all"],
            "source": (sources or {}).get(ip, "seed"),
            "colo": (r.get("colo", "") if r else ""),
            "precheck_colo": (pre.get(ip, {}) or {}).get("colo", ""),
        })
    try:
        with open(POOL_PATH, "w", encoding="utf-8") as f:
            json.dump({"ts": int(time.time()), "total": len(ips), "ips": ips},
                      f, ensure_ascii=False)
    except OSError as e:
        log(f"写 pool.json 失败: {e}")


def sanitize_group_dir(name):
    """State-dir name for a group: alphanumerics + _ -, max 32 chars."""
    return "".join(c for c in (name or "") if c.isalnum() or c in "_-")[:32]


def resolve_group_dirs(groups):
    """Per-group state dirs under STATE_DIR/groups/<sanitized name>/.
    Empty name -> group index; name collisions get a -<index>
    suffix. Returns a list of dirs parallel to `groups`."""
    used = set()
    dirs = []
    for idx, group in enumerate(groups):
        base = sanitize_group_dir(group.get("name")) or str(idx)
        cand = base
        if cand in used:
            cand = f"{base}-{idx}"
        used.add(cand)
        dirs.append(os.path.join(STATE_DIR, "groups", cand))
    return dirs


# Precheck source keys (schedule entry sources selection).
# Empty selection = all enabled sources; a selection is
# intersected with the probe source toggles, so selecting a
# source that is disabled in IP源配置 never enables it.
PRECHECK_SOURCES = ("cfpool", "domainlist", "vps789",
                    "thirdparty", "cname", "seed")
SOURCE_LABELS = {"cfpool": "cfpool", "domainlist": "域名列表",
                 "vps789": "VPS789", "thirdparty": "第三方",
                 "cname": "优选CNAME", "seed": "种子IP"}


def run_round(cfg, dry_run_flag, run_id="", trigger="manual",
              only_group="", only_groups=None, precheck_only=False,
              precheck_sources=None):
    """One round. Returns the summary dict (also appended to history).

    The candidate pool and the latency round are shared by all
    groups (built once, always with the full union, isp='all');
    after that each group is processed in order: ISP filter ->
    test-URL check -> speed probes -> decide, with its own state
    dir and its own history row (field "group"). A group that
    fails (no candidates, URL down, no speed) writes its own row
    and the round continues with the next group.

    Group selection (model 1.10.0): a global round runs only
    enabled groups -- disabled ones get a log line and a history
    row (event group_disabled), no probing, no DNS write, and
    their trace URL is not probed either. only_group (the
    per-group manual button) runs just the named group, pool /
    TCPing / COLO trace included, even when that group is
    disabled: the explicit click wins over the switch; an unknown
    name fails the round before any probing. only_groups (a
    schedule entry's group selection) runs the named groups that
    are enabled -- selected-but-disabled groups get the
    group_disabled row, unknown names a group_not_found row, the
    rest still run; unselected groups are only logged. Empty
    selection = all enabled groups, exactly as before.
    """
    started = int(time.time())
    only_group = (only_group or "").strip()
    # only_groups: None/empty = no selection (all enabled);
    # a list = schedule-entry selection. only_group wins if both.
    selection = [str(n).strip() for n in (only_groups or [])
                 if str(n).strip()]
    if only_group:
        selection = [only_group]
    manual_single = bool(only_group)
    if precheck_only:
        # Precheck refreshes the colo cache for the whole pool;
        # group selection/enabled state do not apply, no speed
        # probe, no DNS write (returns after the COLO stage).
        # Source selection (schedule entry) DOES apply: only the
        # selected enabled sources build the pool.
        selection = []
        manual_single = False
    src_selection = [str(s).strip() for s in (precheck_sources or [])
                     if str(s).strip() in PRECHECK_SOURCES] \
        if precheck_only else []
    all_groups = load_groups(cfg)
    all_dirs = resolve_group_dirs(all_groups)
    unknown_names = []
    if precheck_only:
        selected_idx = list(range(len(all_groups)))
        disabled_idx = []
    elif selection:
        known = {g["name"] for g in all_groups}
        unknown_names = [n for n in dict.fromkeys(selection)
                         if n not in known]
        if manual_single:
            selected_idx = [i for i, g in enumerate(all_groups)
                            if g["name"] in selection]
            disabled_idx = []
        else:
            selected_idx = [i for i, g in enumerate(all_groups)
                            if g["name"] in selection
                            and g.get("enabled", True)]
            disabled_idx = [i for i, g in enumerate(all_groups)
                            if g["name"] in selection
                            and not g.get("enabled", True)]
    else:
        selected_idx = [i for i, g in enumerate(all_groups)
                        if g.get("enabled", True)]
        disabled_idx = [i for i, g in enumerate(all_groups)
                        if not g.get("enabled", True)]
    groups = [all_groups[i] for i in selected_idx]
    group_dirs = [all_dirs[i] for i in selected_idx]
    isp_tags = {}
    summary = {
        "result": "ok",
        "event": "",
        "trigger": trigger,
        "only_group": only_group,
        "only_groups": selection,
        "sources": src_selection,
        "run_id": run_id,
        "ts": started,
        "isp": groups[0]["isp"] if len(groups) == 1 else "all",
        "candidates_tested": 0,
        "best_ip": "",
        "best_latency": None,
        "best_score": None,
        "speed_single": None,
        "changed": False,
        "previous_ip": "",
        "error": "",
        "groups": [],
    }
    hist_base = {
        "ts": started,
        "run_id": run_id,
        "trigger": trigger,
        "mode": "precheck" if precheck_only else "full",
        "group": "",
        "isp": summary["isp"],
        "candidates_tested": 0,
        "candidates_total": 0,
        "colo_filter": "",
        "zone": "",
        "sources": src_selection,
        "colo_kept": None,
        "precheck_hit": None,
        "precheck_unknown": None,
        "precheck_subset": None,
        "colo_dist": {},
        "best_colo": "",
        "best_ip": "",
        "second_ip": "",
        "written_ips": [],
        "best_latency": None,
        "best_score": None,
        "previous_ip": "",
        "speed_single": None,
        "changed": False,
        "error": "",
    }

    def write_hist(row):
        append_history_row(row)

    def finish(event, error=""):
        """Pool-level failure: one round-level row (group '')."""
        hist = dict(hist_base)
        hist["event"] = event
        hist["error"] = error
        summary["event"] = event
        summary["error"] = error
        summary["groups"].sort(key=lambda g: g.pop("_order", 0))
        write_hist(hist)
        return summary

    def effective_zone(group):
        """The zone this group writes into: its own zone_name
        override, else the general cf_zone_name (may be '' when
        only cf_zone_id is configured)."""
        return group.get("zone_name") or cf_update.normalize_zone_name(
            cfg.get("cf_zone_name", ""))

    def group_hist(group, group_dir):
        row = dict(hist_base)
        row["group"] = group["name"]
        row["isp"] = group["isp"]
        row["zone"] = effective_zone(group)
        row["previous_ip"] = current_ip(group_dir)
        return row

    def group_summary(group, group_dir):
        return {
            "name": group["name"],
            "isp": group["isp"],
            "zone": effective_zone(group),
            "result": "ok",
            "event": "",
            "best_ip": "",
            "best_latency": None,
            "best_score": None,
            "speed_single": None,
            "changed": False,
            "previous_ip": current_ip(group_dir),
            "candidates_tested": 0,
            "error": "",
        }

    # --- group selection outcomes that need no probing ---
    if manual_single and not groups:
        names = ", ".join(g["name"] for g in all_groups) or "(无分组)"
        error = (f"分组 {only_group} 不存在（现有分组: {names}），"
                 f"本轮未运行；改过分组后先点「应用」再生配置")
        log(error)
        hist = dict(hist_base)
        hist["group"] = only_group
        hist["event"] = "group_not_found"
        hist["error"] = error
        write_hist(hist)
        summary["result"] = "error"
        summary["event"] = "group_not_found"
        summary["error"] = error
        return summary
    if manual_single:
        for group in groups:
            log(f"单组运行: 只跑分组 {group['name']}"
                f"{'（该组已停用，手动单组运行照常执行）' if not group.get('enabled', True) else ''}"
                f"，其余分组本轮不跑")
    elif selection:
        log(f"本条定时选组运行: {', '.join(selection)}"
            f"（只跑所选启用组）")
        for name in unknown_names:
            error = (f"定时所选分组 {name} 不存在（分组已改名/删除"
                     f"或未点「应用」），跳过该组")
            log(error)
            hist = dict(hist_base)
            hist["group"] = name
            hist["event"] = "group_not_found"
            hist["error"] = error
            write_hist(hist)
            summary["groups"].append({
                "name": name, "isp": "all", "zone": "",
                "result": "error", "event": "group_not_found",
                "best_ip": "", "best_latency": None,
                "best_score": None, "speed_single": None,
                "changed": False, "previous_ip": "",
                "candidates_tested": 0, "error": error,
                "_order": len(all_groups) + len(summary["groups"])})
        unselected = [g["name"] for g in all_groups
                      if g["name"] not in selection]
        if unselected:
            log(f"未被本条定时选中的分组本轮不跑: "
                f"{', '.join(unselected)}")
    for i in disabled_idx:
        group, gdir = all_groups[i], all_dirs[i]
        gsum = group_summary(group, gdir)
        gsum["result"] = "skipped"
        gsum["event"] = "group_disabled"
        gsum["_order"] = i
        summary["groups"].append(gsum)
        hist = group_hist(group, gdir)
        hist["event"] = "group_disabled"
        write_hist(hist)
        log(f"  [{group['name']}] 分组已停用，整轮跳过不更新 DNS"
            f"（手动点「运行本组」可单独跑）")
    if not groups:
        # Nothing runnable (all disabled, or the schedule
        # selection is all disabled/unknown): no pool, no probing,
        # no DNS. Unknown selection names fail the round; plain
        # disabled skips do not.
        if unknown_names and not disabled_idx:
            log("定时所选分组均不存在，本轮不探测、不更新 DNS")
            summary["result"] = "error"
            summary["event"] = "group_not_found"
            summary["error"] = summary["groups"][0]["error"] \
                if summary["groups"] else ""
        elif selection:
            log("定时所选分组均已停用，本轮不探测、不更新 DNS")
            summary["event"] = "group_disabled"
        else:
            log("全部分组已停用，本轮不探测、不更新 DNS")
            summary["event"] = "group_disabled"
        summary["groups"].sort(key=lambda g: g.pop("_order", 0))
        return summary

    # --- 1. candidate pool (allowlist + commercial exclusion) ---
    # Always the full union (isp='all'); each group filters it by
    # its own isp afterwards (filter_by_isp).
    cnames = load_cnames(cfg)
    # Third-party API toggle + URL come from the IP池 tab (probe
    # model fields). The template renders use_vps789 as a JSON
    # boolean; old configs without the key default to enabled.
    use_vps789 = cfg.get("use_vps789", True) not in (
        False, "0", 0, "false", "False", "")
    # Third-party lists: same pattern, but default OFF (old configs
    # without the key stay off); URLs are one per line in the textbox.
    use_third_party = cfg.get("use_third_party", False) not in (
        False, "0", 0, "false", "False", "")
    # cfpool self-hosted pool: default ON (old configs without the
    # keys get the default primary/fallback URLs); an explicitly
    # empty fallback means no fallback, an empty primary falls back
    # to the default primary inside fetch_cfpool_ips.
    use_cfpool = cfg.get("use_cfpool", True) not in (
        False, "0", 0, "false", "False", "")
    # Local clean (1.9.0, default ON for old configs): source
    # lists fetched via proxy (direct fallback), domain sources
    # resolved locally only, domain-passthrough list ingested,
    # TCPing concurrency/attempts raised, 1034 prescreened.
    local_clean = cfg_bool(cfg, "local_clean_enabled", True)
    fetch_proxy = (cfg.get("fetch_proxy_url") or "").strip() \
        if local_clean else ""
    if fetch_proxy and resolve_candidates.proxy_url_error(fetch_proxy):
        log(f"本地清洗代理地址无效，来源改直连拉取: {fetch_proxy}")
        fetch_proxy = ""
    use_domain_list = local_clean and cfg_bool(
        cfg, "use_domain_list", True)
    if src_selection:
        # Precheck entry source selection: intersect with the
        # enabled toggles above; selected-but-disabled sources
        # are skipped and logged, never silently enabled.
        _enabled = {"cfpool": use_cfpool, "domainlist": use_domain_list,
                    "vps789": use_vps789, "thirdparty": use_third_party,
                    "cname": bool(cnames),
                    "seed": bool(str(cfg.get("extra_ips", "")).strip())}
        _skipped = [s for s in src_selection if not _enabled.get(s)]
        use_cfpool = use_cfpool and "cfpool" in src_selection
        use_domain_list = use_domain_list and "domainlist" in src_selection
        use_vps789 = use_vps789 and "vps789" in src_selection
        use_third_party = use_third_party and "thirdparty" in src_selection
        if "cname" not in src_selection:
            cnames = []
        log("COLO 预检来源选择: 只拉 "
            + "、".join(SOURCE_LABELS[s] for s in src_selection)
            + (f"（所选未启用跳过: "
               + "、".join(SOURCE_LABELS[s] for s in _skipped) + "）"
               if _skipped else ""))
    if local_clean:
        log(f"本地清洗: 来源经代理拉取"
            f"{' (' + fetch_proxy + ')' if fetch_proxy else ' (无代理直连)'}"
            f"，域名本地解析"
            f"{'，域名列表源开' if use_domain_list else ''}")
    candidates, stats = resolve_candidates.build_candidates(
        cnames=cnames, isp="all",
        cf_ranges=cfg.get("official_ranges", ""),
        extra_ips=(cfg.get("extra_ips", "")
                   if not src_selection or "seed" in src_selection
                   else ""),
        exclude_cidrs=cfg.get("exclude_cidrs", ""),
        use_vps789=use_vps789, skip_commercial=True,
        vps789_urls=split_list(cfg.get("vps789_api_url", "")),
        use_third_party=use_third_party,
        third_party_urls=split_lines(cfg.get("third_party_urls", "")),
        use_cfpool=use_cfpool,
        cfpool_url_primary=cfg.get("cfpool_url_primary"),
        cfpool_url_fallback=cfg.get("cfpool_url_fallback"),
        proxy_url=fetch_proxy or None,
        local_resolve=local_clean,
        use_domain_list=use_domain_list,
        domain_list_url=cfg.get("domain_list_url"))
    isp_tags = stats.get("isp_tags", {}) or {}
    hist_base["candidates_total"] = len(candidates)
    _skip_tail = stats.get('skipped_dot1', 0) + stats.get('skipped_dot0', 0)
    _wl_tail = stats.get('rejected_non_cf', 0)
    log(f"候选池: {len(candidates)} 个 (CNAME {stats['cname']} / 域名列表 {stats.get('domainlist', 0)}"
        f"（域名 {stats.get('domainlist_domains', 0)} 解析成 {stats.get('domainlist_resolved', 0)}）"
        f" / VPS789 {stats['vps789']} / "
        f"cfpool {stats.get('cfpool', 0)} / 第三方 {stats.get('thirdparty', 0)} / 种子 {stats['seed']}，白名单外粗筛 {_wl_tail} 个，商用段排除 {stats['excluded']} 个"
        f"{'，.1/.0 跳过 ' + str(_skip_tail) + ' 个' if _skip_tail else ''})")
    if not candidates:
        summary["result"] = "error"
        return finish("no_candidates", "候选池为空 (CNAME 解析与 VPS789 API 均无结果)")

    # --- 2. COLO screening BEFORE TCPing (2026-12-19: 先筛后测).
    # Pipeline: pool -> precheck colo grouping (fresh cache hits
    # screen directly, unknown IPs retained fail-open) -> each
    # group's colo_filter subset -> TCPing only the union of the
    # runnable groups' subsets (deduped; a no-whitelist group's
    # subset is the whole pool) -> own-zone trace on the group
    # subset judging 1034 -> band sampling 20 -> speed ->
    # qualified <3 supplements up to 10. Screening first means
    # a JP round TCPings ~40 NRT/unknown IPs, not the whole
    # 610-candidate pool. A precheck-only round is unchanged:
    # whole pool, wide latency gate, official trace refresh.
    global_codes, colo_err = colo_probe.parse_colo_filter(
        cfg.get("colo_filter", ""))
    hist_base["colo_filter"] = ",".join(global_codes)
    if colo_err:
        summary["result"] = "error"
        return finish("colo_config_error", colo_err)
    group_codes = []
    for group in groups:
        raw = (group.get("colo_filter") or "").strip()
        if raw:
            codes, err = colo_probe.parse_colo_filter(raw)
            if err:
                summary["result"] = "error"
                return finish(
                    "colo_config_error",
                    f"分组 {group['name']} COLO 白名单无效: {err}")
            group_codes.append(codes)
        else:
            group_codes.append(list(global_codes))
    # Per-group trace URL: a group's own colo_trace_url wins,
    # empty inherits the global probe trace, both empty derives
    # from a test_url host. 1034 is judged per zone, so groups
    # writing into different zones must screen with different
    # trace hostnames. An invalid trace skips ONLY that group.
    group_traces = []
    for idx, group in enumerate(groups):
        url, err, source = colo_probe.effective_trace_url(
            cfg, group, groups)
        group_traces.append({"url": url or "", "error": err or "",
                             "source": source})
    precheck_enabled = cfg_bool(cfg, "colo_precheck_enabled", True)
    precheck_hours = min(168, max(1, cfg_int(
        cfg, "colo_precheck_hours", 24)))
    # Fresh precheck cache only -- formal rounds never official-
    # trace cache misses here (unknown stays fail-open and the
    # own-zone trace judges it; verified results then refresh
    # the precheck cache). No fresh entry at all keeps the old
    # auto-precheck below, after TCPing, to repopulate the cache.
    _fresh_pre = colo_probe.load_colo_cache(
        PRECHECK_CACHE_PATH, OFFICIAL_TRACE_HOST,
        precheck_hours * 3600) if precheck_enabled else {}
    precheck_results = {
        ip: {"ip": ip, "colo": _fresh_pre[ip], "cached": True}
        for ip in candidates if ip in _fresh_pre}
    precheck_dist = {}
    for r in precheck_results.values():
        precheck_dist[r["colo"]] = precheck_dist.get(r["colo"], 0) + 1
    # Per-group pre-TCP subset + candidate-level precheck stats
    # (hit/unknown counted over the group's ISP candidates).
    group_subsets = []
    group_pre_stats = []
    for idx, group in enumerate(groups):
        codes = group_codes[idx]
        isp_cands = [ip for ip in candidates
                     if not isp_tags.get(ip)
                     or group["isp"] == "all"
                     or group["isp"] in isp_tags.get(ip, [])]
        hit = sum(1 for ip in isp_cands if ip in precheck_results)
        if codes and precheck_enabled:
            subset = [ip for ip in isp_cands
                      if ip not in precheck_results
                      or precheck_results[ip]["colo"] in codes]
        else:
            subset = list(isp_cands)
        group_subsets.append(subset)
        group_pre_stats.append({"hit": hit,
                                "unknown": len(isp_cands) - hit,
                                "subset": len(subset),
                                "isp_cands": len(isp_cands)})
    if precheck_only:
        tcp_targets = list(candidates)
    else:
        # Groups that will certainly skip (invalid trace with a
        # whitelist, no test URL, record outside its zone) do
        # not pull their subset into the TCP union.
        _union = set()
        for idx, group in enumerate(groups):
            if group_codes[idx] and (group_traces[idx]["error"]
                                     or not group_traces[idx]["url"]):
                continue
            if not group["test_url"]:
                continue
            if cf_update.records_outside_zone(
                    group["record_names"], group.get("zone_name", "")):
                continue
            _union.update(group_subsets[idx])
        tcp_targets = [ip for ip in candidates if ip in _union]
        _dist_txt = " / ".join(
            f"{c} {n}" for c, n in sorted(
                precheck_dist.items(), key=lambda kv: -kv[1])) or "无"
        _sub_txt = ", ".join(
            f"{groups[i]['name']} 子集 {len(group_subsets[i])}"
            f"({','.join(group_codes[i]) if group_codes[i] else '未设白名单=全量'})"
            for i in range(len(groups)))
        log(f"预检 colo 分组先筛: 候选 {len(candidates)} 个, "
            f"缓存命中 {len(precheck_results)}, "
            f"未知保留 {len(candidates) - len(precheck_results)}"
            f"（fail-open）, 分布 {_dist_txt}; {_sub_txt}; "
            f"TCPing 目标并集去重 {len(tcp_targets)} 个")
        if not precheck_enabled:
            log("COLO 预检已关闭: 不先筛, TCPing 全量候选, "
                "组内 trace 判 colo/1034")

    # --- 3. latency round on the screened subset only ---
    concurrency, tcping_count = effective_tcping_params(cfg, local_clean)
    connect_timeout = cfg_float(cfg, "connect_timeout", 3)
    latency_max = cfg_int(cfg, "latency_max", 300)
    if precheck_only:
        # Precheck is a coarse first screen: wider latency gate
        # (preset 600ms = 2x the formal 300) so borderline IPs
        # still get grouped; each group's formal round re-verifies
        # with the formal gate (TCP + own-zone trace + speed).
        # Never narrower than the formal gate.
        latency_max = max(latency_max, cfg_int(
            cfg, "colo_precheck_latency_max", 600))
        log(f"COLO 预检轮: 延迟门限放宽到 {latency_max}ms 初筛分组"
            f"（正式轮按正式门限二验）")
    loss_max = cfg_float(cfg, "loss_max", 0.2)
    cache_min = cfg_int(cfg, "latency_cache_minutes", 60)
    dead_cooldown_s = cfg_int(cfg, "dead_cooldown_hours", 24) * 3600
    cached, to_probe, dead = load_latency_cache(
        tcp_targets, cache_min * 60, latency_max, loss_max,
        dead_cooldown_s)
    if precheck_only and dead:
        # Daily precheck is the dead-IP recheck opportunity: probe
        # cooldown IPs too under the wider gate; failures get a
        # fresh dead mark below, successes clear it.
        log(f"COLO 预检绕过死 IP 冷却复测 {len(dead)} 个")
        to_probe = to_probe + [ip for ip in tcp_targets if ip in dead]
        dead = {}
    elif dead:
        log(f"跳过冷却期内死 IP {len(dead)} 个")
    # 测速负缓存 (全站失败冷却): 抽样时跳过, 不占测速名额;
    # 当前在用 IP 不跳过 (须实测判劣化逃生)。
    speed_dead = load_speed_dead(candidates, dead_cooldown_s)
    if speed_dead:
        log(f"测速负缓存冷却中 {len(speed_dead)} 个 "
            f"(全站测速失败, 抽样跳过)")
    if to_probe:
        fresh = asyncio.run(tcping.run_probes(
            to_probe, 443, tcping_count, concurrency, connect_timeout,
            latency_max, loss_max, 0.05))
        # Only IPs actually probed this round can be marked dead:
        # probed but not qualified (timeout or over threshold).
        # Cached-qualified IPs were never probed and must not be
        # marked, nor may a candidate outside the screened subset.
        qualified = {r["ip"] for r in fresh}
        now = time.time()
        for r in fresh:
            r.setdefault("ts", now)
        for ip in to_probe:
            if ip not in qualified:
                dead[ip] = now
        latency_results = sorted(cached + fresh, key=lambda x: x["latency"])
        # Preserve still-fresh results / dead marks for pool IPs
        # outside this round's subset (another group's candidates)
        # without extending their life (per-entry ts).
        _old = _read_cache_file()
        _target_set = set(tcp_targets)
        _preserved = []
        _raw_old = _old.get("results", {})
        if isinstance(_raw_old, list):
            _raw_old = {r["ip"]: r for r in _raw_old
                        if isinstance(r, dict) and r.get("ip")}
        if isinstance(_raw_old, dict):
            for ip in candidates:
                if ip in _target_set:
                    continue
                ent = _raw_old.get(ip)
                if not isinstance(ent, dict):
                    continue
                try:
                    ent_ts = float(ent.get("ts", _old.get("ts", 0)))
                except (TypeError, ValueError):
                    continue
                if now - ent_ts <= cache_min * 60:
                    _preserved.append(dict(ent, ts=ent_ts))
        _dead_merged = dict(dead)
        _raw_dead = _old.get("dead", {})
        if isinstance(_raw_dead, dict):
            for ip, fail_ts in _raw_dead.items():
                if ip in _target_set or ip not in candidates:
                    continue
                try:
                    fail_ts = float(fail_ts)
                except (TypeError, ValueError):
                    continue
                if now - fail_ts <= dead_cooldown_s:
                    _dead_merged[ip] = fail_ts
        save_latency_cache(latency_results + _preserved, _dead_merged)
        log(f"延迟缓存：子集复用 {len(cached)} 个，实测 "
            f"{len(to_probe)} 个，合格 {len(latency_results)} 个"
            f"（TCPing 目标 {len(tcp_targets)}/{len(candidates)}）")
    else:
        latency_results = cached
        log(f"复用延迟缓存 ({len(latency_results)} 个合格 IP, {cache_min} 分钟内，全部命中)")
    for r in latency_results:
        r["latency"] = int(round(r["latency"]))
    hist_base["candidates_tested"] = len(latency_results)
    summary["candidates_tested"] = len(latency_results)

    # --- 4. COLO precheck refresh (official trace, colo only) ---
    # Precheck-only rounds force-refresh the whole latency-
    # qualified pool and return here. Formal rounds only auto-
    # refresh when NO fresh precheck entry exists at all (the
    # screened subset was then the whole pool anyway); with a
    # usable cache, misses stay unknown for the own-zone trace.
    precheck_auto = False
    if latency_results and (precheck_only or (
            precheck_enabled and any(group_codes)
            and not _fresh_pre)):
        precheck_auto = not precheck_only
        if precheck_auto:
            log(f"无最近 COLO 预检结果（缓存缺失/超 "
                f"{precheck_hours}h），自动预检更新一次，"
                f"后续组复用")
        precheck_results = colo_probe.probe_colos(
            [r["ip"] for r in latency_results], OFFICIAL_TRACE_URL,
            concurrency=20, timeout=5.0,
            cache_path=PRECHECK_CACHE_PATH, cache_ttl_s=0)
        _all, _dist, _reasons = colo_probe.apply_colo_filter(
            [dict(r) for r in latency_results], precheck_results, [])
        _dist_txt = " / ".join(
            f"{c} {n}" for c, n in sorted(
                _dist.items(), key=lambda kv: -kv[1])) or "无"
        _reason_txt = " / ".join(
            f"{r} {n}" for r, n in sorted(
                _reasons.items(), key=lambda kv: -kv[1]))
        log(f"COLO 预检[{'自动·' if precheck_auto else ''}官方 "
            f"{OFFICIAL_TRACE_HOST}]: 延时合格 "
            f"{len(latency_results)} 个, 实测 "
            f"{len(latency_results)}, 分布 {_dist_txt}"
            f"{'; 探测失败 ' + _reason_txt if _reason_txt else ''}"
            f"（只读 colo 不判 1034, 缓存 {precheck_hours}h）")
        precheck_dist = _dist
        if not _dist:
            log("COLO 预检全失败，回落组内 trace 子集二验")
            precheck_results = {}
        if precheck_only:
            colo_probe.apply_colo_filter(
                latency_results, precheck_results, [])
            write_pool(candidates, latency_results, isp_tags,
                       stats.get("sources", {}) or {},
                       precheck_results)
            hist = dict(hist_base)
            hist["event"] = "colo_precheck"
            hist["colo_dist"] = _dist
            hist["candidates_tested"] = len(latency_results)
            if not _dist:
                hist["error"] = "COLO 预检全失败（官方 trace 无结果）"
                summary["result"] = "error"
                summary["error"] = hist["error"]
            write_hist(hist)
            summary["event"] = "colo_precheck"
            summary["groups"] = []
            log("COLO 预检完成: 缓存已刷新，不测速、不更新 DNS")
            return summary
    if precheck_results:
        colo_probe.apply_colo_filter(
            latency_results, precheck_results, [])
    if precheck_dist:
        hist_base["colo_dist"] = precheck_dist

    def group_trace_error(idx):
        """'' when the group may proceed, else skip reason. An
        invalid trace URL only blocks whitelist groups (their
        colo judgement depends on it); a no-whitelist group
        proceeds and merely skips its subset 1034 check.
        Probe-all-failed is judged per group after sampling."""
        trace = group_traces[idx]
        if not group_codes[idx]:
            return ""
        if trace["error"] or not trace["url"]:
            return (f"分组 {groups[idx]['name']} COLO 追踪 URL 无效: "
                    f"{trace['error'] or '无法派生'}; "
                    f"跳过该组不更新 DNS")
        return ""

    def group_rows(idx, group, hist):
        """Rows for one group BEFORE sampling/trace: ISP filter,
        then precheck-colo grouping filter (colo in whitelist,
        or precheck-unknown fail-open to be resolved by the
        own-trace subset second verification). Without usable
        precheck results every ISP row passes here and the
        subset trace alone judges colo/1034. Fills history
        colo_filter/colo_kept/colo_dist + precheck counts.
        Returns (rows, isp_rows)."""
        codes = group_codes[idx]
        hist["colo_filter"] = ",".join(codes)
        isp_rows = filter_by_isp(latency_results, isp_tags, group["isp"])
        trace = group_traces[idx]
        src_txt = {"group": "本组覆盖", "global": "继承全局",
                   "derived": "派生"}.get(trace["source"], trace["source"])
        if trace["url"]:
            log(f"  [{group['name']}] COLO 追踪 {trace['url']} ({src_txt})"
                f"（组过滤后全子集判 1034）")
        # Hit/unknown are candidate-level (pre-TCP screening);
        # after an auto-precheck they reflect the refreshed cache.
        if precheck_auto and precheck_results:
            _hit = sum(1 for r in isp_rows
                       if precheck_results.get(r["ip"], {}).get("colo"))
            _unknown = len(isp_rows) - _hit
        else:
            _hit = group_pre_stats[idx]["hit"]
            _unknown = group_pre_stats[idx]["unknown"]
        if codes and precheck_results:
            kept = [dict(r) for r in isp_rows
                    if not precheck_results.get(r["ip"], {}).get("colo")
                    or precheck_results[r["ip"]]["colo"] in codes]
        else:
            kept = [dict(r) for r in isp_rows]
        for r in kept:
            r["colo"] = precheck_results.get(r["ip"], {}).get("colo", "")
        hist["precheck_hit"] = _hit
        hist["precheck_unknown"] = _unknown
        hist["precheck_subset"] = len(kept) if codes else len(isp_rows)
        if precheck_results:
            log(f"  [{group['name']}] COLO 预检: 命中 {_hit} / "
                f"未知 {_unknown} / 筛后子集 {hist['precheck_subset']}"
                f"（自有 trace 全子集判 1034）")
        elif codes:
            log(f"  [{group['name']}] COLO 预检: 无可用预检结果，"
                f"自有 trace 全子集判 colo/1034")
        hist["colo_dist"] = precheck_dist
        hist["colo_kept"] = len(kept) if codes else None
        log(f"  [{group['name']}] 管线: 候选 "
            f"{group_pre_stats[idx]['isp_cands']} -> 预检 colo 过滤"
            f"({','.join(codes) if codes else '未设白名单=全量'})"
            f" 子集 {group_pre_stats[idx]['subset']} -> TCPing 合格"
            f" {len(kept)} -> trace 子集判 1034 -> 分档抽样 20"
            f" -> 测速 -> 达标<{SPEED_QUALIFIED_MIN} 补测"
            f"{SPEED_SUPPLEMENT_MAX}")
        return kept, isp_rows

    # Persist the pool for the IP池 tab + /api/cfst/run/pool: every
    # candidate with its latest latency (null when unqualified),
    # ISP tags (untagged = usable by every group) and source. The
    # pool is built inside the runner each round; without this file
    # there is no way to inspect it per ISP. Written before the
    # empty-pool early return so a round with zero qualified IPs
    # still refreshes the pool (all latencies null) instead of
    # leaving a stale one behind.
    _pool_pre = precheck_results
    if not _pool_pre:
        _pool_pre = {ip: {"ip": ip, "colo": colo}
                     for ip, colo in colo_probe.load_colo_cache(
                         PRECHECK_CACHE_PATH, OFFICIAL_TRACE_HOST,
                         precheck_hours * 3600).items()}
    write_pool(candidates, latency_results, isp_tags,
               stats.get("sources", {}) or {}, _pool_pre)
    if precheck_only and not latency_results:
        hist = dict(hist_base)
        hist["event"] = "colo_precheck"
        hist["error"] = "COLO 预检延迟轮无合格 IP (全部超时或超阈值)"
        summary["result"] = "error"
        summary["event"] = "colo_precheck"
        summary["error"] = hist["error"]
        summary["groups"] = []
        write_hist(hist)
        return summary
    # Formal round with zero latency-qualified IPs falls through:
    # each group logs its own skip event (colo_empty when screened
    # to nothing, no_candidates when its subset TCPed unqualified,
    # trace/zone config errors) instead of a round-level error
    # hiding which group failed why.

    # --- per-group speed probe + decide ---
    max_time = cfg_float(cfg, "max_time", 10)
    file_size_mb = cfg_float(cfg, "file_size_mb", 50)
    speed_min = cfg_float(cfg, "speed_min", 2.0)

    for idx, group in enumerate(groups):
        gdir = group_dirs[idx]
        gsum = group_summary(group, gdir)
        gsum["_order"] = selected_idx[idx]
        summary["groups"].append(gsum)
        hist = group_hist(group, gdir)
        # --- zone gate (before any probing for this group) ---
        # Log the effective zone every round, shadow included.
        # A group pinning its own zone must keep its record names
        # inside it; a zone that cannot be resolved (not found /
        # token has no rights) skips ONLY this group -- never fall
        # back to the general zone and write into the wrong place.
        # Resolution is a read-only GET, so shadow mode checks it
        # too when a token is configured; tokenless shadow keeps
        # the old behaviour (decision only, nothing to verify).
        zone = effective_zone(group)
        log(f"  [{group['name']}] Zone: {zone or '(未配, 用通用 zone id)'}"
            f"{' (本组覆盖)' if group.get('zone_name') else ' (继承通用)'}")
        outside = cf_update.records_outside_zone(
            group["record_names"], group.get("zone_name", ""))
        zone_error = ""
        zone_event = ""
        if outside:
            zone_event = "record_zone_mismatch"
            zone_error = (f"分组 {group['name']} 记录名 "
                          f"{', '.join(outside)} 不属于本组 Zone "
                          f"{group['zone_name']}, 跳过该组不更新 DNS")
        elif (cfg.get("cf_api_token") or "").strip():
            cf_update.set_config(_cf_env(cfg, group))
            try:
                cf_update.get_zone_id(group.get("zone_name") or None)
            except Exception as e:
                zone_event = "zone_not_found"
                zone_error = (f"分组 {group['name']} Zone "
                              f"{zone or '(通用)'} 解析失败: {e}; "
                              f"跳过该组不更新 DNS")
        if zone_event:
            gsum["result"] = "error"
            gsum["event"] = zone_event
            gsum["error"] = zone_error
            hist["event"] = zone_event
            hist["error"] = zone_error
            log(f"  [{group['name']}] {zone_error}")
            write_hist(hist)
            continue
        trace_error = group_trace_error(idx)
        if trace_error:
            gsum["result"] = "error"
            gsum["event"] = "colo_trace_error"
            gsum["error"] = trace_error
            hist["event"] = "colo_trace_error"
            hist["error"] = trace_error
            hist["colo_filter"] = ",".join(group_codes[idx])
            log(f"  [{group['name']}] {trace_error}")
            write_hist(hist)
            continue
        rows_f, isp_rows = group_rows(idx, group, hist)
        hist["candidates_tested"] = len(rows_f)
        gsum["candidates_tested"] = len(rows_f)
        if not rows_f:
            gsum["result"] = "error"
            if group_codes[idx] and (
                    group_pre_stats[idx]["subset"] == 0
                    and group_pre_stats[idx]["isp_cands"]):
                gsum["event"] = "colo_empty"
                gsum["error"] = (
                    f"分组 {group['name']} COLO 筛选后为空 "
                    f"(白名单 {','.join(group_codes[idx])}), "
                    f"跳过该组不更新 DNS")
            elif group_codes[idx] and isp_rows:
                # Auto-precheck refreshed grouping filtered the
                # TCP-qualified rows to nothing for this group.
                gsum["event"] = "colo_empty"
                gsum["error"] = (
                    f"分组 {group['name']} COLO 筛选后为空 "
                    f"(白名单 {','.join(group_codes[idx])}), "
                    f"跳过该组不更新 DNS")
            else:
                gsum["event"] = "no_candidates"
                gsum["error"] = (
                    f"分组 {group['name']} 筛后子集 "
                    f"{group_pre_stats[idx]['subset']} 个 TCPing "
                    f"无合格 IP (运营商 {group['isp']}), "
                    f"跳过该组不更新 DNS")
            hist["event"] = gsum["event"]
            hist["error"] = gsum["error"]
            write_hist(hist)
            continue

        # --- 3. speedtest stations must be reachable ---
        # Station table = [group test_url] + probe.speed_test_urls,
        # candidates rotate across stations so a fast box does not
        # hammer one station into HTTP 429. Each station is
        # pre-flighted; unreachable ones drop out for this round,
        # only all-down is a group-level url_unreachable.
        test_url = group["test_url"]
        if not test_url:
            gsum["result"] = "error"
            gsum["event"] = "no_test_url"
            gsum["error"] = (f"分组 {group['name']} 测速地址为空"
                             f" (组与通用默认都未填), 跳过该组不更新 DNS")
            hist["event"] = "no_test_url"
            hist["error"] = gsum["error"]
            log(f"  [{group['name']}] {gsum['error']}")
            write_hist(hist)
            continue
        sites, site_errors = build_speed_sites(
            test_url, cfg.get("speed_test_urls", ""))
        for e in site_errors:
            log(f"  [{group['name']}] 测速站地址无效, 跳过: {e}")
        if not sites:
            gsum["result"] = "error"
            gsum["event"] = "url_unreachable"
            gsum["error"] = f"分组 {group['name']} 测速站地址无效"
            hist["event"] = "url_unreachable"
            hist["error"] = gsum["error"]
            write_hist(hist)
            continue
        sites = filter_speed_sites(sites)
        if not sites:
            gsum["result"] = "error"
            gsum["event"] = "url_unreachable"
            gsum["error"] = f"分组 {group['name']}: 全部测速站不可达"
            hist["event"] = "url_unreachable"
            hist["error"] = gsum["error"]
            write_hist(hist)
            continue
        if len(sites) > 1:
            log(f"  [{group['name']}] 测速站轮换 {len(sites)} 个: " +
                ", ".join(s["label"] for s in sites))

        # --- 4. own-zone trace on the whole group subset, then
        # band sampling, then speed. Colo filtering already cut
        # the pool to a small subset (JP2: 37), so tracing every
        # subset IP for the 1034 judgement is cheap (colo cache
        # amortizes repeats) and sampling afterwards never picks
        # a 1034-refused IP. TCPing ran first, so unconnectable
        # IPs are already out and trace cannot stall on them.
        cache = load_qualified_cache(gdir)
        cache_ips = [e["ip"] for e in cache]
        cur_ips = current_ips(gdir)
        cur = cur_ips[0] if cur_ips else ""
        # 负缓存冷却中的 IP 不进 trace/抽样池 (不占名额);
        # 当前在用 IP 例外, 仍须实测。
        selectable = [r for r in rows_f
                      if r["ip"] not in speed_dead
                      or r["ip"] in cur_ips]
        skipped_dead = len(rows_f) - len(selectable)
        if skipped_dead:
            log(f"  [{group['name']}] 测速负缓存跳过 {skipped_dead} 个")
        trace_candidates = list(selectable)
        for cur_one in cur_ips:
            if any(c["ip"] == cur_one for c in trace_candidates):
                continue
            cur_info = next((r for r in rows_f if r["ip"] == cur_one), None)
            if cur_info is not None:
                trace_candidates.append(dict(cur_info))
            elif group_codes[idx]:
                # Fail-closed: a current IP that did not pass this
                # group's COLO whitelist is not speed-tested.
                log(f"  [{group['name']}] 当前 IP {cur_one} 未过 COLO 筛选, "
                    f"不纳入测速")
            else:
                trace_candidates.append({"ip": cur_one, "loss": 0.0,
                                         "latency": 0.0, "sent": 0,
                                         "recv": 0})
        trace_empty_event = ""
        verified = []
        if trace_candidates:
            _trace = group_traces[idx]
            _codes = group_codes[idx]
            _ips = [c["ip"] for c in trace_candidates]
            _results = {}
            _probed_n = _cached_n = 0
            if _trace["url"]:
                _host = urllib.parse.urlparse(
                    _trace["url"]).hostname or ""
                if _host == OFFICIAL_TRACE_HOST:
                    _results = colo_probe.probe_colos(
                        _ips, _trace["url"], concurrency=10,
                        timeout=5.0,
                        cache_path=PRECHECK_CACHE_PATH,
                        cache_ttl_s=precheck_hours * 3600)
                else:
                    _results = colo_probe.probe_colos(
                        _ips, _trace["url"], concurrency=10,
                        timeout=5.0, cache_path=COLO_CACHE_PATH,
                        cache_ttl_s=cache_min * 60)
                    _ok = [r for r in _results.values()
                           if r.get("colo")]
                    if _ok and precheck_enabled:
                        colo_probe.save_colo_cache(
                            PRECHECK_CACHE_PATH,
                            OFFICIAL_TRACE_HOST, _ok,
                            precheck_hours * 3600,
                            verified_by=_host)
                _probed_n = len(_ips)
                _cached_n = sum(
                    1 for r in _results.values() if r.get("cached"))
            _drop = {"error_1034": 0, "colo_mismatch": 0, "failed": 0}
            for c in trace_candidates:
                r = _results.get(c["ip"], {})
                colo = r.get("colo", "")
                reason = r.get("reason", "")
                if colo:
                    c["colo"] = colo
                if reason == "error_1034":
                    _drop["error_1034"] += 1
                    continue
                if _codes:
                    if colo in _codes:
                        verified.append(c)
                    elif colo:
                        _drop["colo_mismatch"] += 1
                    else:
                        _drop["failed"] += 1
                else:
                    # No whitelist: only a definite 1034 refusal
                    # drops the candidate; transport failures
                    # stay (fail-open, as the old prescreen
                    # behaved).
                    verified.append(c)
            verified = sorted(verified, key=lambda x: x["latency"])
            hist["trace_probed"] = _probed_n
            hist["trace_1034"] = _drop["error_1034"]
            log(f"  [{group['name']}] trace 二验: 子集探 "
                f"{_probed_n} 个 (缓存命中 {_cached_n}), "
                f"1034 剔 {_drop['error_1034']} / colo 不符 "
                f"{_drop['colo_mismatch']} / 探测失败 "
                f"{_drop['failed']}, 剩 {len(verified)} 个 "
                f"-> 分档抽样 -> 测速")
            if not verified:
                # All refused/mismatched = colo_empty; all
                # transport-failed = the trace itself is broken.
                trace_empty_event = (
                    "colo_trace_error"
                    if _drop["failed"] and not (
                        _drop["error_1034"]
                        or _drop["colo_mismatch"])
                    else "colo_empty")
        # --- 5. band sampling 20 from the trace-verified subset
        # (<=20 all probed, more sampled across latency bands
        # 10/6/4 + qualified-cache priority; current IP forced
        # in on top). Lowest-latency IPs are the most crowded
        # at peak hours, so sample across bands.
        selected = cf_update.select_bands(
            verified, priority_ips=cache_ips,
            priority_max=QUALIFIED_PRIORITY_MAX)
        # 优先名额只算缓存顺序前 QUALIFIED_PRIORITY_MAX 个命中;
        # 分档补入的缓存成员不占优先名额, 名单里也不标记
        verified_ip_set = {r["ip"] for r in verified}
        prio_hit = [ip for ip in cache_ips
                    if ip in verified_ip_set][:QUALIFIED_PRIORITY_MAX]
        prio_set = set(prio_hit)
        how = "全测" if len(verified) <= cf_update.SPEED_SAMPLE_MAX \
            else f"抽样 {len(selected)} 个"
        log(f"  [{group['name']}] 筛后 {len(rows_f)} 个, "
            f"trace 后 {len(verified)} 个, {how}"
            f" (缓存优先纳入 {len(prio_hit)} 个): " +
            ", ".join(f"{c['ip']}({c['latency']:.0f}ms)"
                      f"{'[缓存]' if c['ip'] in prio_set else ''}"
                      for c in selected))
        for cur_one in cur_ips:
            if any(c["ip"] == cur_one for c in selected):
                continue
            cur_info = next((r for r in verified
                             if r["ip"] == cur_one), None)
            if cur_info is not None:
                selected.append(dict(cur_info))
        if not selected:
            # 筛后 IP 全在测速负缓存冷却中 (且无当前 IP 可测),
            # 或 trace 子集全被剔: 本组无可测候选, 不写 DNS。
            gsum["result"] = "error"
            if trace_empty_event:
                gsum["event"] = trace_empty_event
                gsum["error"] = (
                    f"分组 {group['name']} trace 二验后无可用 IP "
                    f"(白名单 {','.join(group_codes[idx])}), "
                    f"跳过该组不更新 DNS")
                hist["event"] = gsum["event"]
                hist["error"] = gsum["error"]
                log(f"  [{group['name']}] {gsum['error']}")
                write_hist(hist)
                continue
            gsum["event"] = "speed_dead_all"
            gsum["error"] = (f"分组 {group['name']} 筛后 IP 全在测速"
                             f"负缓存冷却中, 本轮无可测候选, 不更新 DNS")
            hist["event"] = gsum["event"]
            hist["error"] = gsum["error"]
            log(f"  [{group['name']}] {gsum['error']}")
            write_hist(hist)
            continue
        rows = []
        site_by_ip = {}

        def probe_batch(batch):
            """Speed-probe one batch, append to rows, maintain
            the speed_dead negative cache. Used for the sampled
            batch and the qualified-too-few supplement."""
            probed = probe_candidates_rotating(
                batch, sites, speed_probe.probe_one, max_time,
                connect_timeout, group_name=group["name"])
            for entry in probed:
                c, r, site = (entry["candidate"], entry["result"],
                              entry["site"])
                site_by_ip[c["ip"]] = site
                tag = " [当前在用]" if c["ip"] in cur_ips else ""
                via = f" @{site['label']}" if len(sites) > 1 else ""
                if r["speed"] > 0:
                    done = "下完" if r["size"] >= file_size_mb * 1048576 * 0.98 else "限时截断"
                    log(f"  [{group['name']}] {c['ip']}: {r['time']:.2f}s, {r['size']/1048576:.1f}MB, "
                        f"{r['speed']:.2f}MB/s ({done}){via}{tag}")
                else:
                    log(f"  [{group['name']}] {c['ip']}: 测速失败 ({r['err'] or 'code=' + str(r['code'])}){via}{tag}")
                rows.append({"ip": c["ip"], "loss": c["loss"],
                             "latency": c["latency"],
                             "speed": r["speed"],
                             "colo": c.get("colo", "")})
            # 测速负缓存记标记: 全站失败记冷却 (后续组本轮也
            # 跳过); 测出速度的摘掉旧标记 (当前 IP 例外实测
            # 成功时)。
            _dead_changed = False
            for entry in probed:
                ip = entry["candidate"]["ip"]
                if entry.get("all_sites_failed"):
                    speed_dead[ip] = time.time()
                    _dead_changed = True
                    log(f"  [{group['name']}] {ip} 全站测速失败, "
                        f"记负缓存冷却 {dead_cooldown_s // 3600}h "
                        f"(抽样跳过, 清延迟缓存可清)")
                elif (entry["result"].get("speed") or 0.0) > 0 \
                        and ip in speed_dead:
                    del speed_dead[ip]
                    _dead_changed = True
            if _dead_changed:
                save_speed_dead(speed_dead)
            return probed

        probe_batch(selected)
        qualified_n = sum(1 for r in rows
                          if r["speed"] >= speed_min)
        hist["speed_probed"] = len(rows)
        hist["speed_qualified"] = qualified_n
        hist["speed_supplement"] = 0
        remaining = [r for r in verified
                     if r["ip"] not in {c["ip"] for c in selected}]
        if qualified_n < SPEED_QUALIFIED_MIN and remaining:
            supplement = cf_update.select_bands(
                remaining, sample_max=SPEED_SUPPLEMENT_MAX,
                priority_ips=cache_ips,
                priority_max=QUALIFIED_PRIORITY_MAX)
            log(f"  [{group['name']}] 测速达标 {qualified_n} 个 "
                f"(<{SPEED_QUALIFIED_MIN}, DNS 前 2 + 储备), "
                f"补测剩余 {len(supplement)} 个: " +
                ", ".join(f"{c['ip']}({c['latency']:.0f}ms)"
                          for c in supplement))
            probe_batch(supplement)
            qualified_n = sum(1 for r in rows
                              if r["speed"] >= speed_min)
            hist["speed_probed"] = len(rows)
            hist["speed_qualified"] = qualified_n
            hist["speed_supplement"] = len(supplement)
            log(f"  [{group['name']}] 补测后达标 {qualified_n} 个"
                f" (共测速 {len(rows)} 个, 合并排序)")
        elif qualified_n < SPEED_QUALIFIED_MIN:
            if len(verified) <= cf_update.SPEED_SAMPLE_MAX:
                log(f"  [{group['name']}] trace 后子集 "
                    f"{len(verified)} 个 (<=20) 已全测, "
                    f"无剩余候选, 不补测 "
                    f"(达标 {qualified_n} 个 "
                    f"<{SPEED_QUALIFIED_MIN})")
            else:
                log(f"  [{group['name']}] 测速达标 {qualified_n} 个 "
                    f"(<{SPEED_QUALIFIED_MIN}), 无剩余候选可补测")
        else:
            log(f"  [{group['name']}] 测速达标 {qualified_n} 个 "
                f"(>={SPEED_QUALIFIED_MIN}), 不补测")
        # 选优与 decide() 同规则: 速度达标的里面按延时+速度加权分
        # 排序取最高, 无人达标时最快者为回落候选 (历史以这个 best
        # 为准; 是否真写入由 decide() 决定, 现记录可用时保留不写)。
        ranked, qualified = cf_update.rank_rows(rows, speed_min)
        best = ranked[0]
        top = "; ".join(
            f"{i + 1}. {r['ip']} {r['latency']:.0f}ms "
            f"{r['speed']:.2f}MB/s score={cf_update.weighted_score(r):.3f}"
            f"{' [达标]' if r['speed'] >= speed_min else ''}"
            for i, r in enumerate(ranked[:3]))
        if qualified:
            log(f"  [{group['name']}] 加权排序前 {min(3, len(ranked))}: {top}")
        else:
            log(f"  [{group['name']}] 无 IP 速度达标 (>= {speed_min:.1f}MB/s), "
                f"是否回落写入见决策日志; 前 {min(3, len(ranked))}: {top}")
        if not best or best["speed"] <= 0:
            gsum["result"] = "error"
            gsum["event"] = "best_speed_zero"
            gsum["error"] = f"分组 {group['name']} 测速轮无有效速度 (请排查测速 URL 或源站)"
            hist["event"] = "best_speed_zero"
            hist["error"] = gsum["error"]
            write_hist(hist)
            continue

        gsum["best_ip"] = best["ip"]
        gsum["best_latency"] = best["latency"]
        gsum["best_score"] = round(cf_update.weighted_score(best), 4)
        gsum["speed_single"] = round(best["speed"], 2)
        hist["best_ip"] = best["ip"]
        hist["best_latency"] = best["latency"]
        hist["best_score"] = round(cf_update.weighted_score(best), 4)
        hist["best_colo"] = best.get("colo", "")
        hist["speed_single"] = round(best["speed"], 2)

        # --- 6. decide + optional DNS update ---
        cf_update.set_config(_cf_env(cfg, group))
        dry = True if dry_run_flag else None  # None: follow UPDATE_ENABLED
        try:
            code, entry = cf_update.decide(rows, dry_run=dry,
                                           state_dir=gdir, audit=False,
                                           record_names=group["record_names"])
        except Exception as e:
            gsum["result"] = "error"
            gsum["event"] = "decide_error"
            gsum["error"] = f"分组 {group['name']} 决策/DNS 更新失败: {e}"
            hist["event"] = "decide_error"
            hist["error"] = gsum["error"]
            write_hist(hist)
            continue

        changed = entry.get("event") == "updated"
        gsum["changed"] = changed
        gsum["event"] = entry.get("event", "")
        gsum["pick_rule"] = entry.get("pick_rule", "")
        hist["changed"] = changed
        hist["event"] = entry.get("event", "")
        hist["pick_rule"] = entry.get("pick_rule", "")
        hist["written_ips"] = entry.get("written_ips", [])
        hist["second_ip"] = entry.get("second_ip", "")
        gsum["written_ips"] = hist["written_ips"]
        hist["current_speed"] = next(
            (r["speed"] for r in rows if r["ip"] == cur), None)
        # 达标未入选前 2 的候选进缓存, 下轮优先测
        try:
            cached = refresh_qualified_cache(
                gdir, rows, speed_min, set(hist["written_ips"]))
            log(f"  [{group['name']}] 达标候选缓存 {len(cached)} 个"
                f" (下轮优先测, 上限 {QUALIFIED_PRIORITY_MAX} 个)")
        except Exception as e:
            log(f"  [{group['name']}] 达标候选缓存写入失败 (忽略): {e}")
        write_hist(hist)

    summary["groups"].sort(key=lambda g: g.pop("_order", 0))
    # Disabled (skipped) groups never fail the round: only when
    # every group that actually ran errored is the round an error.
    active = [g for g in summary["groups"] if g["result"] != "skipped"]
    failed = [g for g in active if g["result"] == "error"]
    if active and len(failed) == len(active):
        summary["result"] = "error"
    summary["changed"] = any(g["changed"] for g in summary["groups"])
    first_ok = next((g for g in summary["groups"] if g["best_ip"]), None)
    if first_ok:
        summary["best_ip"] = first_ok["best_ip"]
        summary["best_latency"] = first_ok["best_latency"]
        summary["best_score"] = first_ok["best_score"]
        summary["speed_single"] = first_ok["speed_single"]
        summary["event"] = first_ok["event"]
    elif active:
        summary["event"] = active[0]["event"]
        summary["error"] = active[0]["error"]
    if active:
        summary["previous_ip"] = active[0]["previous_ip"]
    return summary


def _cf_env(cfg, group=None):
    """Map the rendered config.json to the CF_* names cf_update expects.
    CF_RECORD_NAME is the group's first record name (the primary for
    the current-IP sync); the full list goes to decide() directly."""
    record_name = (cfg.get("record_name", "") or "").strip()
    if group is not None and group.get("record_names"):
        record_name = group["record_names"][0]
    # Group zone override: pin CF_ZONE_NAME to the group's zone and
    # blank CF_ZONE_ID (that id is the general zone's; reusing it
    # would write this group's records into the wrong zone).
    zone_name = cf_update.normalize_zone_name(
        (group or {}).get("zone_name", ""))
    return {
        "CF_API_TOKEN": cfg.get("cf_api_token", ""),
        "CF_ZONE_NAME": zone_name or cfg.get("cf_zone_name", ""),
        "CF_ZONE_ID": "" if zone_name else cfg.get("cf_zone_id", ""),
        "CF_RECORD_NAME": record_name,
        "CF_RECORD_TTL": "1",
        "UPDATE_ENABLED": "true" if cfg.get("update_enabled") else "false",
        "MIN_IMPROVE_RATIO": str(cfg.get("min_improve_ratio", 0.20)),
        "UPDATE_COOLDOWN_SECONDS": str(cfg.get("cooldown_seconds", 3600)),
        "SPEED_MIN": str(cfg.get("speed_min", 2.0)),
        "LOSS_MAX": str(cfg.get("loss_max", 0.2)),
        "NOTIFY_URL": "",
    }


def main():
    ap = argparse.ArgumentParser(description="os-cfst: one preferred-IP round")
    ap.add_argument("--config", default=CONFIG_PATH,
                    help="渲染好的 config.json 路径")
    ap.add_argument("--scheduled", action="store_true",
                    help="标记为定时触发 (等价 --trigger cron, 旧 cron 文件兼容)")
    ap.add_argument("--trigger", choices=["manual", "cron"],
                    default="manual",
                    help="触发方式, 进 log 文件名与 run_id")
    ap.add_argument("--dry-run", action="store_true",
                    help="强制影子模式, 不调用 Cloudflare API")
    ap.add_argument("--group", default="",
                    help="只跑指定分组 (手动单组运行; 停用组也照常跑), "
                         "留空跑全部启用组")
    ap.add_argument("--groups", default="",
                    help="定时选组: 逗号分隔的分组名, 只跑所选启用组 "
                         "(cron 按条目生成); 留空跑全部启用组")
    ap.add_argument("--sources", default="",
                    help="预检选来源: 逗号分隔来源键 "
                         "(cfpool/domainlist/vps789/thirdparty/cname/seed), "
                         "只拉所选启用来源建池 (cron 按预检条目生成); "
                         "留空全部启用来源, 正式轮忽略")
    ap.add_argument("--precheck", action="store_true",
                    help="只跑 COLO 预检: 建池+TCPing+官方 trace "
                         "强制刷新预检缓存, 不测速不写 DNS")
    args = ap.parse_args()

    real_stdout = sys.stdout
    try:
        cfg = load_config(args.config)
    except Exception as e:
        print(json.dumps({"result": "error", "event": "config_error",
                          "error": f"读取配置失败: {e}"}, ensure_ascii=False),
              file=real_stdout)
        return 0

    if not cfg.get("enabled"):
        print(json.dumps({"result": "failed", "event": "disabled",
                          "error": "插件未启用 (general.enabled)"}, ensure_ascii=False),
              file=real_stdout)
        return 0

    os.makedirs(STATE_DIR, exist_ok=True)
    cf_update.set_state_dir(STATE_DIR)

    # Single lock for the whole run (see module docstring). Non-blocking:
    # a second run (cron vs 手动) reports "already running" instead of
    # queueing behind the first one for 120s and skipping work.
    lock_fd = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(lock_fd)
        print(json.dumps({"result": "failed", "event": "already_running",
                          "error": "另一轮测速正在执行中, 本轮跳过"}, ensure_ascii=False),
              file=real_stdout)
        return 0

    trigger = "cron" if args.scheduled else args.trigger
    # Per-round log file: progress (stderr, incl. stdout redirected
    # there) is Tee'd into logs/<run_id>.log; manual rounds also
    # mirror to the real stderr, cron rounds stay quiet (no cron
    # mail). The final JSON summary goes to the real stdout for
    # manual/configd callers and into the log either way.
    run_id = ""
    logf = None
    real_stderr = sys.stderr
    summary = None
    try:
        os.makedirs(LOGS_DIR, exist_ok=True)
        run_id = runlog.make_run_id(
            "precheck" if args.precheck else "full",
            trigger, LOGS_DIR)
        logf = open(os.path.join(LOGS_DIR, run_id + ".log"), "a",
                    encoding="utf-8")
        sys.stderr = runlog.Tee(
            logf, real_stderr if trigger == "manual" else None)
        log(f"本轮开始 run_id={run_id} trigger={trigger}"
            f"{' group=' + args.group if args.group else ''}"
            f"{' groups=' + args.groups if args.groups else ''}"
            f"{' precheck' if args.precheck else ''}"
            f"{' sources=' + args.sources if args.sources else ''}")
        try:
            with contextlib.redirect_stdout(sys.stderr):
                summary = run_round(cfg, args.dry_run,
                                    run_id=run_id, trigger=trigger,
                                    only_group=args.group,
                                    only_groups=split_list(args.groups),
                                    precheck_only=args.precheck,
                                    precheck_sources=split_list(
                                        args.sources))
        except Exception as e:
            # Last-resort guard: never crash, never leave configd
            # hanging. Record the failure in history so the UI
            # shows it.
            log(f"本轮异常: {e}")
            try:
                append_history_row({
                    "ts": int(time.time()), "run_id": run_id,
                    "trigger": trigger,
                    "mode": "full", "event": "error",
                    "group": "",
                    "isp": cfg.get("isp", "all"), "candidates_tested": 0,
                    "best_ip": "", "previous_ip": current_ip(STATE_DIR),
                    "speed_single": None,
                    "changed": False, "error": f"本轮异常: {e}",
                })
            except Exception:
                pass
            summary = {"result": "error", "event": "error",
                       "trigger": trigger, "run_id": run_id,
                       "error": f"本轮异常: {e}",
                       "ts": int(time.time()), "isp": cfg.get("isp", "all"),
                       "candidates_tested": 0, "best_ip": "",
                       "best_latency": None, "speed_single": None,
                       "changed": False,
                       "previous_ip": current_ip(STATE_DIR)}
        summary.setdefault("run_id", run_id)
        log("本轮汇总: " + json.dumps(summary, ensure_ascii=False))
        # Retention, still under the run lock: newest
        # log_keep_rounds log files and history rounds
        # (legacy rows = one round).
        try:
            keep = log_keep_rounds(cfg)
            runlog.prune_logs(LOGS_DIR, keep=keep)
            runlog.prune_history(HISTORY_PATH, keep=keep)
        except Exception as e:
            log(f"日志/历史清理失败 (忽略): {e}")
    finally:
        sys.stderr = real_stderr
        if logf is not None:
            try:
                logf.close()
            except Exception:
                pass
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except Exception:
            pass
        os.close(lock_fd)

    if trigger == "manual":
        print(json.dumps(summary, ensure_ascii=False), file=real_stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
