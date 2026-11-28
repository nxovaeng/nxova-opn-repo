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
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import cf_update
import resolve_candidates
import speed_probe
import tcping

STATE_DIR = "/var/db/cfst"
LOCK_PATH = os.path.join(STATE_DIR, "run.lock")
CONFIG_PATH = "/usr/local/etc/cfst/config.json"
CACHE_PATH = os.path.join(STATE_DIR, "latency_cache.json")
HISTORY_PATH = os.path.join(STATE_DIR, "history.jsonl")


def log(msg):
    print(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg, flush=True)


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ValueError("config.json 不是 JSON 对象")
    return cfg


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


def load_cnames(cfg):
    domains = []
    cname_file = os.path.join(BASE, "cnames.txt")
    if os.path.exists(cname_file):
        with open(cname_file, "r", encoding="utf-8") as f:
            domains = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    for extra in split_list(cfg.get("extra_cnames", "")):
        if extra not in domains:
            domains.append(extra)
    return domains


def load_latency_cache(candidates, max_age_s, latency_max, loss_max):
    """Per-IP latency cache: return (cached, to_probe).

    The old cache required the whole candidate SET to be identical
    between runs, which almost never happens (CNAME answers and the
    VPS789 API shift a few IPs every round: 204 -> 198 in 5 minutes
    on the test box), so every round re-probed everything. Now each
    IP's result is reused individually while the cache file is fresh,
    re-filtered through the CURRENT thresholds; only new or
    previously-unqualified IPs are probed. Old format (results as a
    list, plus a candidates list) is migrated on read.
    """
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as f:
            cache = json.load(f)
        if time.time() - float(cache.get("ts", 0)) > max_age_s:
            return [], list(candidates)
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
            r = by_ip.get(ip)
            if (isinstance(r, dict) and int(r.get("recv", 0)) > 0
                    and float(r.get("latency", 9999.0)) <= latency_max
                    and float(r.get("loss", 1.0)) <= loss_max):
                cached.append({"ip": ip, "sent": int(r.get("sent", 0)),
                               "recv": int(r.get("recv", 0)),
                               "loss": float(r.get("loss", 0.0)),
                               "latency": float(r.get("latency", 9999.0))})
            else:
                to_probe.append(ip)
        cached.sort(key=lambda x: x["latency"])
        return cached, to_probe
    except Exception:
        return [], list(candidates)


def save_latency_cache(results):
    """Store per-IP results (only IPs in the current candidate set;
    IPs that dropped out of the set are forgotten and re-probed if
    they come back). `results` is the merged qualified list."""
    try:
        by_ip = {}
        for r in results:
            if isinstance(r, dict) and r.get("ip"):
                by_ip[r["ip"]] = r
        with open(CACHE_PATH, "w", encoding="utf-8") as f:
            json.dump({"ts": time.time(), "results": by_ip}, f)
    except Exception as e:
        log(f"延迟缓存写入失败 (忽略): {e}")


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


def current_ip(state_dir):
    return cf_update.load_json(os.path.join(state_dir, "current.json")).get("ip") or ""


def run_round(cfg, mode, dry_run_flag):
    """One round. Returns the summary dict (also appended to history)."""
    started = int(time.time())
    prev_ip = current_ip(STATE_DIR)
    # isp 来自模型 OptionField（正常恒为 all/ct/cu/cm）；空串或非法值归一为 all，
    # 避免空值透传到 VPS789 提取分支。
    isp = (cfg.get("isp") or "all").strip().lower()
    if isp not in ("all", "ct", "cu", "cm"):
        isp = "all"
    summary = {
        "result": "ok",
        "event": "",
        "ts": started,
        "isp": isp,
        "candidates_tested": 0,
        "best_ip": "",
        "best_latency": None,
        "speed_single": None,
        "speed_multi": None,
        "changed": False,
        "previous_ip": prev_ip,
        "error": "",
    }
    hist = {
        "ts": started,
        "mode": mode,
        "isp": isp,
        "candidates_tested": 0,
        "candidates_total": 0,
        "best_ip": "",
        "previous_ip": prev_ip,
        "speed_single": None,
        "speed_multi": None,
        "changed": False,
        "error": "",
    }

    def finish(event, error=""):
        hist["event"] = event
        hist["error"] = error
        summary["event"] = event
        summary["error"] = error
        try:
            cf_update.append_history(hist)
        except Exception as e:
            log(f"历史写入失败 (忽略): {e}")
        return summary

    test_url = (cfg.get("test_url") or "").strip()
    record_name = (cfg.get("record_name") or "").strip()

    # --- 1. candidate pool (allowlist + commercial exclusion) ---
    cnames = load_cnames(cfg)
    candidates, stats = resolve_candidates.build_candidates(
        cnames=cnames, isp=isp,
        official_step=32,
        exclude_cidrs=cfg.get("exclude_cidrs", ""),
        use_vps789=True, use_official=True, skip_commercial=True)
    hist["candidates_total"] = len(candidates)
    log(f"候选池: {len(candidates)} 个 (CNAME {stats['cname']} / VPS789 {stats['vps789']} / "
        f"官方抽样 {stats['official']}，商用段排除 {stats['excluded']} 个)")
    if not candidates:
        summary["result"] = "error"
        return finish("no_candidates", "候选池为空 (CNAME 解析与 VPS789 API 均无结果)")

    # --- 2. latency round (cached when fresh) ---
    concurrency = cfg_int(cfg, "tcping_concurrency", 6)
    connect_timeout = cfg_float(cfg, "connect_timeout", 3)
    latency_max = cfg_int(cfg, "latency_max", 250)
    loss_max = cfg_float(cfg, "loss_max", 0.2)
    cache_min = cfg_int(cfg, "latency_cache_minutes", 60)
    cached, to_probe = load_latency_cache(candidates, cache_min * 60,
                                          latency_max, loss_max)
    if to_probe:
        fresh = asyncio.run(tcping.run_probes(
            to_probe, 443, 4, concurrency, connect_timeout,
            latency_max, loss_max, 0.05))
        latency_results = sorted(cached + fresh, key=lambda x: x["latency"])
        save_latency_cache(latency_results)
        log(f"延迟缓存：复用 {len(cached)} 个，实测 {len(to_probe)} 个，"
            f"合格 {len(latency_results)} 个")
    else:
        latency_results = cached
        log(f"复用延迟缓存 ({len(latency_results)} 个合格 IP, {cache_min} 分钟内，全部命中)")
    hist["candidates_tested"] = len(latency_results)
    summary["candidates_tested"] = len(latency_results)
    if not latency_results:
        summary["result"] = "error"
        return finish("no_candidates", "延迟轮无合格 IP (全部超时或超阈值)")

    best_lat = latency_results[0]
    hist["best_ip"] = best_lat["ip"]
    hist["best_latency"] = best_lat["latency"]
    summary["best_ip"] = best_lat["ip"]
    summary["best_latency"] = best_lat["latency"]

    if mode == "latency":
        cf_update.set_config(_cf_env(cfg))
        code, entry = cf_update.decide(
            [{"ip": r["ip"], "loss": r["loss"], "latency": r["latency"], "speed": 0.0}
             for r in latency_results],
            mode="latency", state_dir=STATE_DIR, audit=False)
        hist["event"] = "latency_round"
        summary["event"] = "latency_round"
        try:
            cf_update.append_history(hist)
        except Exception as e:
            log(f"历史写入失败 (忽略): {e}")
        return summary

    # --- 3. speedtest URL must be reachable ---
    if not test_url:
        summary["result"] = "error"
        return finish("url_unreachable", "未配置测速文件 URL")
    ok, err = check_test_url(test_url)
    if not ok:
        summary["result"] = "error"
        return finish("url_unreachable", err)

    # --- 4. single-stream speed probe (top N + current IP forced in) ---
    parsed = urllib.parse.urlparse(test_url)
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    max_time = cfg_float(cfg, "max_time", 10)
    download_count = cfg_int(cfg, "download_count", 5)
    file_size_mb = cfg_float(cfg, "file_size_mb", 50)
    streams = cfg_int(cfg, "speed_streams", 1)

    selected = list(latency_results[:download_count])
    cur = prev_ip
    if cur and not any(c["ip"] == cur for c in selected):
        cur_info = next((r for r in latency_results if r["ip"] == cur), None)
        if cur_info is not None:
            selected.append(dict(cur_info))
        else:
            selected.append({"ip": cur, "loss": 0.0, "latency": 0.0,
                             "sent": 0, "recv": 0})
    rows = []
    for c in selected:
        r = speed_probe.probe_one(c["ip"], test_url, host, port,
                                  max_time, connect_timeout)
        tag = " [当前在用]" if c["ip"] == cur else ""
        if r["speed"] > 0:
            done = "下完" if r["size"] >= file_size_mb * 1048576 * 0.98 else "限时截断"
            log(f"  {c['ip']}: {r['time']:.2f}s, {r['size']/1048576:.1f}MB, "
                f"{r['speed']:.2f}MB/s ({done}){tag}")
        else:
            log(f"  {c['ip']}: 测速失败 ({r['err'] or 'code=' + str(r['code'])}){tag}")
        rows.append({"ip": c["ip"], "loss": c["loss"], "latency": c["latency"],
                     "speed": r["speed"]})
    rows.sort(key=lambda x: x["speed"], reverse=True)
    best = rows[0] if rows else None
    if not best or best["speed"] <= 0:
        summary["result"] = "error"
        return finish("best_speed_zero", "测速轮无有效速度 (请排查测速 URL 或源站)")

    # --- 5. multi-stream probe (best + current only, bounds traffic) ---
    best_multi = None
    cur_multi = None
    if streams > 1:
        targets = [best["ip"]]
        if cur and cur != best["ip"]:
            targets.append(cur)
        for tip in targets:
            m = speed_probe.probe_multi(tip, test_url, host, port,
                                        max_time, connect_timeout, streams)
            log(f"  {tip}: 多流 x{streams} = {m['speed']:.2f} MB/s "
                f"({', '.join(f'{s:.2f}' for s in m['streams'])} MB/s 各流)")
            if tip == best["ip"]:
                best_multi = m["speed"]
            if tip == cur:
                cur_multi = m["speed"]
        for row in rows:
            if row["ip"] == best["ip"]:
                row["speed_multi"] = best_multi
            if cur and row["ip"] == cur:
                row["speed_multi"] = cur_multi

    summary["best_ip"] = best["ip"]
    summary["best_latency"] = best["latency"]
    summary["speed_single"] = round(best["speed"], 2)
    summary["speed_multi"] = (round(best_multi, 2) if best_multi is not None else None)
    hist["best_ip"] = best["ip"]
    hist["best_latency"] = best["latency"]
    hist["speed_single"] = round(best["speed"], 2)
    hist["speed_multi"] = (round(best_multi, 2) if best_multi is not None else None)

    # --- 6. decide + optional DNS update ---
    cf_update.set_config(_cf_env(cfg))
    dry = True if dry_run_flag else None  # None: follow UPDATE_ENABLED
    try:
        code, entry = cf_update.decide(rows, mode="speed", dry_run=dry,
                                       state_dir=STATE_DIR, audit=False)
    except Exception as e:
        summary["result"] = "error"
        return finish("decide_error", f"决策/DNS 更新失败: {e}")

    changed = entry.get("event") == "updated"
    summary["changed"] = changed
    summary["event"] = entry.get("event", "")
    hist["changed"] = changed
    hist["current_speed"] = next(
        (r["speed"] for r in rows if r["ip"] == cur), None)
    return finish(entry.get("event", ""))


def _cf_env(cfg):
    """Map the rendered config.json to the CF_* names cf_update expects."""
    return {
        "CF_API_TOKEN": cfg.get("cf_api_token", ""),
        "CF_ZONE_NAME": cfg.get("cf_zone_name", ""),
        "CF_ZONE_ID": cfg.get("cf_zone_id", ""),
        "CF_RECORD_NAME": cfg.get("record_name", ""),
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
    ap.add_argument("--mode", choices=["full", "latency"], default="full",
                    help="full=完整轮 (延迟+测速+决策), latency=只测延迟")
    ap.add_argument("--scheduled", action="store_true",
                    help="标记为定时触发 (行为与 full 相同)")
    ap.add_argument("--dry-run", action="store_true",
                    help="强制影子模式, 不调用 Cloudflare API")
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

    try:
        with contextlib.redirect_stdout(sys.stderr):
            summary = run_round(cfg, args.mode, args.dry_run)
    except Exception as e:
        # Last-resort guard: never crash, never leave configd hanging.
        # Record the failure in history so the UI shows it.
        try:
            cf_update.append_history({
                "ts": int(time.time()), "mode": args.mode, "event": "error",
                "isp": cfg.get("isp", "all"), "candidates_tested": 0,
                "best_ip": "", "previous_ip": current_ip(STATE_DIR),
                "speed_single": None, "speed_multi": None,
                "changed": False, "error": f"本轮异常: {e}",
            })
        except Exception:
            pass
        summary = {"result": "error", "event": "error",
                   "error": f"本轮异常: {e}",
                   "ts": int(time.time()), "isp": cfg.get("isp", "all"),
                   "candidates_tested": 0, "best_ip": "",
                   "best_latency": None, "speed_single": None,
                   "speed_multi": None, "changed": False,
                   "previous_ip": current_ip(STATE_DIR)}
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except Exception:
            pass
        os.close(lock_fd)

    print(json.dumps(summary, ensure_ascii=False), file=real_stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
