#!/usr/bin/env python3
"""
优选 IP 决策引擎 + Cloudflare DNS 智能更新 (防抖、容灾、告警增强版):
1. 结果解析与防抖决策:
   - 延时与速度加权排序: 测速轮先在速度 >= SPEED_MIN 的里面按
     加权分 (0.6 速度 + 0.4 延时, 饱和归一) 取最高者, 延迟优势
     须达到阈值 (默认比当前低 20%) 才允许触发
     切换; 无人达标时最快者仅为回落候选: 当前在用 IP 未彻底死亡
     则保留现记录不写 (晚高峰不拿烂 IP 覆盖可用记录), 无现记录
     或当前 IP 已死亡才回落写入逃生;
   - 冷却时间保护 (默认 1 小时), 避免频繁 DNS 震荡;
   - 劣化逃生通道: 当检测到当前 IP 丢包超标、连接中断或速度跌破最低底线 (SPEED_MIN) 时, 立即绕过冷却期强行切到最优 IP;
2. 状态与审计自愈:
   - 首次运行或状态丢失时, 自动向 Cloudflare 查询真实解析 IP, 自动恢复 current.json;
   - 修复 rollback 重复覆盖 Bug: 仅在真实发生 IP 变更时才更新 previous.json;
   - 完善每轮决策审计写入 state/history.jsonl;
3. 网络与接口弹性:
   - 针对 Cloudflare API 请求增加指数退避重试 (防范瞬时 429 限流或 50x 网络抖动);
   - 仅依赖 Python 标准库 (urllib), 无需额外第三方依赖;
4. 告警推送扩展:
   - 支持 NOTIFY_URL (支持 Server酱 / Pushplus / Bark / 飞书 / 钉钉 / 企业微信 / 通用 Webhook), 仅在 IP 变更或严重告警时通知.

os-cfst 移植说明: 本文件既可作独立 CLI (从环境变量读配置, 与原版行为一致),
也可作库被 run_cfst.py 调用: 调用方用 set_config(cfg_dict) 注入配置
(替代 config.env)、set_state_dir(path) 指定状态目录, 再调 decide(rows)。
"""
import argparse
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(BASE, "state")
API = "https://api.cloudflare.com/client/v4"

# Library mode: run_cfst.py injects the rendered config.json here so the
# plugin never reads a config.env file. CLI mode leaves _CFG empty and
# env() falls back to os.environ (original behaviour).
_CFG = {}


def set_config(cfg):
    """Inject settings (dict) for library use; replaces env-var lookup."""
    global _CFG
    _CFG = dict(cfg or {})


def set_state_dir(path):
    """Override the state directory (plugin uses /var/db/cfst)."""
    global STATE_DIR
    STATE_DIR = path


def env(name, default=""):
    if name in _CFG:
        return str(_CFG[name]).strip()
    return os.environ.get(name, default).strip()


def log(msg):
    print(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg, flush=True)


def load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_json(path, obj):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def append_history(obj):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(os.path.join(STATE_DIR, "history.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def send_notify(title, content):
    """通用 Webhook 通知推送 (兼容主流推送渠道)"""
    notify_url = env("NOTIFY_URL")
    if not notify_url:
        return

    try:
        parsed = urllib.parse.urlparse(notify_url)
        # 根据 URL 特征自适应 payload
        netloc = parsed.netloc.lower()
        if "sctapi.ftqq.com" in netloc or "pushplus.plus" in netloc:
            # Server酱 / pushplus
            data = json.dumps({"title": title, "content": content}).encode("utf-8")
        elif "open.feishu.cn" in netloc:
            # 飞书机器人
            data = json.dumps({
                "msg_type": "text",
                "content": {"text": f"【{title}】\n{content}"}
            }).encode("utf-8")
        elif "oapi.dingtalk.com" in netloc:
            # 钉钉机器人
            data = json.dumps({
                "msgtype": "text",
                "text": {"content": f"【{title}】\n{content}"}
            }).encode("utf-8")
        elif "api.telegram.org" in netloc:
            # Telegram Bot webhook (URL 已包含 chat_id 或参数)
            data = json.dumps({"text": f"*{title}*\n{content}", "parse_mode": "Markdown"}).encode("utf-8")
        else:
            # 通用 Webhook
            data = json.dumps({"title": title, "content": content, "timestamp": int(time.time())}).encode("utf-8")

        req = urllib.request.Request(
            notify_url, data=data, method="POST",
            headers={"Content-Type": "application/json", "User-Agent": "cfst-notifier/2.0"}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            pass
    except Exception as e:
        log(f"通知推送失败: {e}")


def parse_csv(path):
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, newline="", encoding="utf-8", errors="ignore") as f:
        for i, r in enumerate(csv.reader(f)):
            if i == 0 or len(r) < 6:
                continue
            try:
                rows.append({
                    "ip": r[0].strip(),
                    "loss": float(r[3]),
                    "latency": float(r[4]),
                    "speed": float(r[5]) if r[5].strip() else 0.0,
                })
            except ValueError:
                continue
    return rows


def cf_api(method, path, body=None, max_retries=3):
    token = env("CF_API_TOKEN")
    if not token or token.startswith("填"):
        raise RuntimeError("CF_API_TOKEN 未配置或无效")

    data = json.dumps(body).encode("utf-8") if body is not None else None
    url = API + path

    for attempt in range(1, max_retries + 1):
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "cfst-preferred-ip/2.0",
        })
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                out = json.load(resp)
            if not out.get("success"):
                raise RuntimeError(f"Cloudflare API 业务失败: {out.get('errors')}")
            return out.get("result")
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")[:250]
            if e.code in (429, 500, 502, 503, 504) and attempt < max_retries:
                sleep_s = attempt * 2
                log(f"Cloudflare API HTTP {e.code}, {sleep_s}s 后重试 ({attempt}/{max_retries})...")
                time.sleep(sleep_s)
                continue
            raise RuntimeError(f"Cloudflare API {method} {path} -> HTTP {e.code}: {err_body}")
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < max_retries:
                sleep_s = attempt * 2
                log(f"Cloudflare API 连接异常 ({e}), {sleep_s}s 后重试 ({attempt}/{max_retries})...")
                time.sleep(sleep_s)
                continue
            raise RuntimeError(f"Cloudflare API 网络错误: {e}")


def normalize_zone_name(zone):
    """Lowercase, strip whitespace and the trailing dot."""
    return (zone or "").strip().lower().rstrip(".")


def records_outside_zone(names, zone):
    """Record names that do not belong to `zone` (suffix match;
    the zone apex itself counts as inside). Empty zone = no check
    (legacy behaviour, never blocks existing configs)."""
    zone = normalize_zone_name(zone)
    if not zone:
        return []
    out = []
    for name in names or []:
        n = normalize_zone_name(name)
        if n and n != zone and not n.endswith("." + zone):
            out.append(name)
    return out


# Zone name/id -> zone id, cached for the whole round: several
# groups may share one zone (inherited or the same override) and
# must not each re-query it. One process = one round, so no TTL.
_ZONE_CACHE = {}


def clear_zone_cache():
    _ZONE_CACHE.clear()


def get_zone_id(zone_name=None):
    """Resolve the effective zone id.

    zone_name given (a group's own override): look it up by name,
    ignoring CF_ZONE_ID -- that id belongs to the general zone and
    using it here would silently write into the wrong zone.
    zone_name None: legacy general behaviour (CF_ZONE_ID wins,
    else CF_ZONE_NAME lookup). Raises RuntimeError when the zone
    is unconfigured, not found, or the token cannot see it.
    """
    if zone_name is not None:
        name = normalize_zone_name(zone_name)
        if not name:
            raise RuntimeError("未配置 Zone 名称")
        key = ("name", name)
        if key in _ZONE_CACHE:
            return _ZONE_CACHE[key]
        zones = cf_api("GET", "/zones?name="
                       + urllib.parse.quote(name, safe=""))
        if not zones:
            raise RuntimeError(
                f"Cloudflare 账户下未找到域名托管区域: {name}"
                "（或 API token 无该 zone 权限）")
        _ZONE_CACHE[key] = zones[0]["id"]
        return _ZONE_CACHE[key]
    zid = env("CF_ZONE_ID")
    if zid:
        return zid
    return get_zone_id(env("CF_ZONE_NAME"))


def get_records(zone_id, name):
    return cf_api("GET", f"/zones/{zone_id}/dns_records?type=A&name={name}")


def patch_record(zone_id, record_id, name, ip):
    body = {
        "type": "A",
        "name": name,
        "content": ip,
        "ttl": int(env("CF_RECORD_TTL", "1")),
        "proxied": False,
    }
    return cf_api("PATCH", f"/zones/{zone_id}/dns_records/{record_id}", body)


def create_record(zone_id, name, ip):
    body = {
        "type": "A",
        "name": name,
        "content": ip,
        "ttl": int(env("CF_RECORD_TTL", "1")),
        "proxied": False,
    }
    return cf_api("POST", f"/zones/{zone_id}/dns_records", body)


def delete_record(zone_id, record_id):
    return cf_api("DELETE", f"/zones/{zone_id}/dns_records/{record_id}")


def reconcile_records(zone_id, name, ips):
    """Make the A-record set under `name` exactly `ips` (the name
    is plugin-managed): keep records already pointing at a wanted
    IP, patch surplus records onto missing IPs, create the rest,
    delete leftovers. All proxied=false. Returns the old IP list."""
    recs = get_records(zone_id, name)
    old_ips = [r["content"] for r in recs]
    want = list(dict.fromkeys(ips))
    have = {}
    surplus = []
    for r in recs:
        if r["content"] in want and r["content"] not in have:
            have[r["content"]] = r
        else:
            surplus.append(r)
    for ip in want:
        if ip in have:
            continue
        if surplus:
            patch_record(zone_id, surplus.pop(0)["id"], name, ip)
        else:
            create_record(zone_id, name, ip)
    for r in surplus:
        delete_record(zone_id, r["id"])
    return old_ips


def state_ips(state):
    """Current/previous IP set from a state dict: new `ips` list,
    legacy single `ip` wrapped. Order preserved, deduped."""
    ips = state.get("ips") if isinstance(state, dict) else None
    if isinstance(ips, list) and ips:
        return list(dict.fromkeys(str(i) for i in ips if i))
    ip = state.get("ip") if isinstance(state, dict) else None
    return [ip] if ip else []


# 延迟分档抽查 (与 run_cfst.py 的测速选人配套):
# 只能筛选客户端到边缘这一段, 边缘到源站无法干预, 样本太小容易
# 挑到当下挤的 IP, 所以多测一些: 筛后有效候选 <=20 个全部测速;
# >20 个按延迟分档抽样 20 个 (<100ms 抽 10 个, 100~160ms 抽 6 个,
# 160~300ms 抽 4 个; 延迟最低的 IP 大家都挑、晚上高峰带宽被挤低,
# 分档保留多样性而不是只取最低延迟前 20)。某档不够缺额向下一档
# 顺延; 三档合计仍不足 20 (如大量 >300ms) 时从剩余按延迟升序
# 补足到 20。
SPEED_BANDS = ((100, 10), (160, 6), (300, 4))
SPEED_SAMPLE_MAX = 20


def select_bands(rows, bands=SPEED_BANDS, sample_max=SPEED_SAMPLE_MAX,
                 priority_ips=(), priority_max=10):
    """Speed-probe sample from latency-ascending rows.

    At most `sample_max` rows: all of them. More: cached
    qualified IPs from last round (`priority_ips`, best first)
    that still pass this round's filters take up to
    `priority_max` slots; the rest is filled by lowest-latency
    `quota` from each band, a band that cannot fill its quota
    passing the shortfall to the next band; if the bands still
    yield too few (e.g. most rows >300ms), fill from the
    remainder latency-ascending. Returns latency-ascending."""
    if len(rows) <= sample_max:
        return list(rows)
    by_ip = {r["ip"]: r for r in rows}
    prio = [by_ip[ip] for ip in dict.fromkeys(priority_ips)
            if ip in by_ip][:priority_max]
    if prio:
        chosen = {id(r) for r in prio}
        rest = [r for r in rows if id(r) not in chosen]
        fill = select_bands(rest, bands, sample_max - len(prio))
        return sorted(prio + fill, key=lambda r: r["latency"])
    # Scale band quotas when filling a smaller remainder (cache
    # priority took some slots): 10 slots -> 5/3/2, etc.
    total_quota = sum(q for _u, q in bands)
    if sample_max != total_quota:
        scaled = []
        used = 0
        for i, (upper, quota) in enumerate(bands):
            if i == len(bands) - 1:
                q = sample_max - used
            else:
                q = round(quota * sample_max / total_quota)
                used += q
            scaled.append((upper, max(q, 0)))
        bands = tuple(scaled)
    selected = []
    carry = 0
    for i, (upper, quota) in enumerate(bands):
        lower = bands[i - 1][0] if i else 0
        in_band = [r for r in rows if lower <= r["latency"] < upper]
        need = quota + carry
        take = in_band[:need]
        selected.extend(take)
        carry = need - len(take)
    if len(selected) < sample_max:
        chosen = {id(r) for r in selected}
        rest = sorted((r for r in rows if id(r) not in chosen),
                      key=lambda r: r["latency"])
        selected.extend(rest[:sample_max - len(selected)])
    return sorted(selected, key=lambda r: r["latency"])


# 延时与速度加权排序 (预设写死, 不加配置字段): 饱和归一避免极端值
# 主导。速度在代码里是 MB/s, 公式按 Mbps 计 (x8): 20Mbps 处
# speed_norm=0.5; 延时 100ms 处 latency_norm=0.5。
# score = 0.6*speed_norm + 0.4*latency_norm, 越高越好。
SCORE_SPEED_WEIGHT = 0.6
SCORE_LATENCY_WEIGHT = 0.4
SCORE_SPEED_HALF_MBPS = 20.0
SCORE_LATENCY_HALF_MS = 100.0


def weighted_score(row):
    """Weighted latency+speed score in (0, 1). Unknown latency
    (<=0, e.g. a forced-in current IP that missed the latency
    round) counts as the 100ms neutral point instead of a free
    perfect score."""
    speed_mbps = max(row.get("speed") or 0.0, 0.0) * 8.0
    latency = row.get("latency") or 0.0
    if latency <= 0:
        latency = SCORE_LATENCY_HALF_MS
    speed_norm = speed_mbps / (speed_mbps + SCORE_SPEED_HALF_MBPS)
    latency_norm = SCORE_LATENCY_HALF_MS / (SCORE_LATENCY_HALF_MS + latency)
    return (SCORE_SPEED_WEIGHT * speed_norm
            + SCORE_LATENCY_WEIGHT * latency_norm)


def rank_rows(rows, speed_min=2.0):
    """Selection order for the speed-probed candidates. The
    speed_min floor comes first: qualified rows rank by weighted
    score descending (unqualified rows trail, also by score, for
    the top-3 log). If nobody is qualified the order is fastest
    first, matching the pick_best fallback. Returns
    (ordered_rows, any_qualified)."""
    qualified = [r for r in rows if (r.get("speed") or 0.0) >= speed_min]
    if qualified:
        qids = {id(r) for r in qualified}
        rest = [r for r in rows if id(r) not in qids]
        ordered = (sorted(qualified, key=weighted_score, reverse=True)
                   + sorted(rest, key=weighted_score, reverse=True))
        return ordered, True
    return sorted(rows, key=lambda r: r.get("speed") or 0.0,
                  reverse=True), False


def pick_best(rows, speed_min=2.0):
    """Among speed-qualified rows (speed >= speed_min) take the
    highest weighted latency+speed score. If nobody meets the
    floor, fall back to the fastest row so the round still tries
    to improve on a bad path. Returns
    (best_row, speed_qualified_bool)."""
    ordered, qualified = rank_rows(rows, speed_min)
    return ordered[0], qualified


# DNS 每组写加权排序前 2 个 (两条 A 记录); 其余达标候选进
# qualified_cache 下轮优先测 (run_cfst.py)。
DNS_WRITE_COUNT = 2


def pick_top(rows, speed_min=2.0, count=DNS_WRITE_COUNT):
    """Rows to write to DNS: top `count` speed-qualified by
    weighted score (1 when only one qualifies); nobody qualified
    -> fastest one only. Returns (target_rows, qualified_bool)."""
    ordered, qualified = rank_rows(rows, speed_min)
    if not qualified:
        return ordered[:1], False
    return [r for r in ordered
            if (r.get("speed") or 0.0) >= speed_min][:count], True


def decide(rows, dry_run=None, rollback=False, state_dir=None,
             audit=True, record_names=None):
    """Decision engine (library entry).

    rows: list of {ip, loss, latency, speed}.
    Returns (exit_code, entry_dict). With audit=True (default, CLI
    behaviour) entry is appended to history.jsonl (except the
    rollback-missing-previous case, which returns 1 without appending).
    With audit=False the caller owns the history line (run_cfst.py
    appends one enriched line per run instead).
    dry_run=None means: follow UPDATE_ENABLED (false = dry run).
    record_names=None means: the single legacy record from
    CF_RECORD_NAME. When a list is given, the decision runs once and
    the update step applies it to every name (all proxied=false
    grey-cloud A records, top-2 IPs per name, reconciled as a
    set); state is still one file per group (previous.json keeps
    the FIRST record name's old IP set).
    """
    if state_dir:
        set_state_dir(state_dir)

    def _audit(e):
        if audit:
            append_history(e)

    record_name = env("CF_RECORD_NAME")
    # Target record names: an explicit list (multi-group) wins,
    # otherwise the single legacy name. `primary` (first name) is
    # used for the current-IP sync and rollback; the update step
    # reconciles every name to the same target IP set.
    names = list(record_names) if record_names else (
        [record_name] if record_name else [])
    primary = names[0] if names else record_name
    state_file = os.path.join(STATE_DIR, "current.json")
    prev_file = os.path.join(STATE_DIR, "previous.json")
    state = load_json(state_file)

    if dry_run is None:
        dry = env("UPDATE_ENABLED", "false").lower() != "true"
    else:
        dry = bool(dry_run)

    # === 回滚处理 ===
    if rollback:
        prev = load_json(prev_file)
        prev_ips = state_ips(prev)
        if not prev_ips:
            log(f"没有可回滚的旧记录 (未在 {prev_file} 找到有效 IP)")
            return 1, {"event": "rollback_no_previous"}
        if dry:
            log(f"[dry-run] 将把 {primary} 回滚为上一次的在用 IP 集合: "
                f"{', '.join(prev_ips)}")
            return 0, {"event": "rollback_dry_run", "to": prev_ips}
        zid = get_zone_id()
        old_ips = reconcile_records(zid, primary, prev_ips)
        log(f"已成功回滚: {primary} 从 {', '.join(old_ips) or '(无)'} "
            f"-> {', '.join(prev_ips)}")
        # 将原当前集合暂存为 previous 以支持反复对滚
        if old_ips:
            save_json(prev_file, {"ips": old_ips, "ip": old_ips[0],
                                  "rolled_back_at": int(time.time())})
        save_json(state_file, {"ips": prev_ips, "ip": prev_ips[0],
                               "updated_at": int(time.time()),
                               "event": "rollback"})
        entry = {"ts": int(time.time()), "event": "rollback",
                 "from": old_ips, "to": prev_ips}
        _audit(entry)
        send_notify(f"优选 IP 已回滚: {primary}",
                    f"域名 {primary} 已从 {', '.join(old_ips)} "
                    f"回滚至 {', '.join(prev_ips)}")
        return 0, entry

    rows = rows or []
    if not rows:
        log("结果数据为空, 本轮跳过 (可能候选池为空或测试超时)")
        entry = {"ts": int(time.time()), "event": "empty_result"}
        _audit(entry)
        return 0, entry

    entry = {"ts": int(time.time()), "rows": len(rows),
             "zone": normalize_zone_name(env("CF_ZONE_NAME"))}

    # === 测速轮 ===
    # 选优: 速度达标 (>= SPEED_MIN) 的里面按延时+速度加权分排序取
    # 最高; 无人达标时最快者为回落候选, 是否写入见下方第 3 步
    # (现记录可用则保留不写, 无记录/当前已死亡才回落写入)。
    speed_min = float(env("SPEED_MIN", "2.0"))  # 速度达标底线 MB/s
    targets, speed_qualified = pick_top(rows, speed_min)
    best = targets[0]
    target_ips = [r["ip"] for r in targets]
    entry.update({"best_ip": best["ip"], "best_speed": best["speed"], "best_latency": best["latency"],
                  "best_score": round(weighted_score(best), 4),
                  "second_ip": target_ips[1] if len(target_ips) > 1 else "",
                  "written_ips": target_ips,
                  "records": names,
                  "pick_rule": "weighted_score" if speed_qualified else "fastest_fallback"})

    if best["speed"] <= 0:
        entry["event"] = "best_speed_zero"
        _audit(entry)
        log("最优 IP 下载速度为 0, 本轮不更新 (请优先排查源站测速 URL 是否可访问或被安全策略拦截)")
        return 0, entry

    cur_ips = state_ips(state)
    # 如果本地没有当前 IP 状态记录, 尝试自动向 Cloudflare 查询以同步基准
    if not cur_ips and primary and not dry:
        try:
            zid = get_zone_id()
            recs = get_records(zid, primary)
            if recs:
                cur_ips = list(dict.fromkeys(r["content"] for r in recs))
                log(f"检测到本地缺少 current.json 记录, 已从 Cloudflare "
                    f"同步当前在用 IP 集合: {', '.join(cur_ips)}")
                state["ips"] = cur_ips
        except Exception as e:
            log(f"查询 Cloudflare 现有解析失败 ({e}), 本轮将以首个最优 IP 为准")
    cur_ip = cur_ips[0] if cur_ips else None
    cur_rows = [next((r for r in rows if r["ip"] == ip), None)
                for ip in cur_ips]
    # 防抖比较的代表行: 在用集合里本轮测到的最优者
    measured_cur = [r for r in cur_rows if r is not None]
    cur_row = max(measured_cur, key=weighted_score) if measured_cur else None

    # 1. 目标集合与当前在用集合相同 -> 不更新
    if cur_ips and set(cur_ips) == set(target_ips):
        entry["event"] = "already_best"
        _audit(entry)
        save_json(state_file, {
            "ips": target_ips,
            "ip": best["ip"],
            "speed": best["speed"],
            "latency": best["latency"],
            "updated_at": state.get("updated_at", int(time.time()))
        })
        log(f"当前在用 IP 集合 {', '.join(cur_ips)} 依然是最优选择, 维持不变")
        return 0, entry

    # 2. 判断当前 IP 是否发生明显劣化 (集合语义: 任一在用 IP
    # 劣化即放行更新, 把坏的那条换掉)
    loss_max = float(env("LOSS_MAX", "0.2"))
    degraded = False
    degrade_reason = ""

    for ip, row in zip(cur_ips, cur_rows):
        if row is None:
            degraded = True
            degrade_reason = f"当前在用 IP {ip} 彻底无法连通 (丢包或超时)"
        elif row["loss"] > loss_max:
            degraded = True
            degrade_reason = f"当前在用 IP {ip} 丢包率超标 ({row['loss']:.0%} > {loss_max:.0%})"
        elif row["speed"] <= 0:
            degraded = True
            degrade_reason = f"当前在用 IP {ip} 下载失败 (速度=0)"
        elif row["speed"] < speed_min and (
                speed_qualified or best["speed"] >= speed_min * 2):
            # 速度已达标的 best 一定 >= SPEED_MIN, 逃生条件直接成立;
            # 无人达标时仍沿用旧条件 (最快者须 >= 2 倍底线才值得逃生)。
            degraded = True
            degrade_reason = f"当前在用 IP {ip} 速度发生断崖式下跌 ({row['speed']:.2f} < {speed_min:.1f} MB/s)"
        if degraded:
            break

    # 3. 无人达标且当前在用 IP 未彻底死亡 -> 保留现记录, 不写 DNS。
    # 晚高峰全组低于 SPEED_MIN 时回落取最快只会把烂 IP 写进记录
    # 覆盖现有可用记录; 当前 IP 还活着就等下一轮。判定复用
    # degraded: 无人达标时 best < SPEED_MIN, 上面速度断崖条件
    # (best >= 2*SPEED_MIN) 不可能成立, 故 degraded 恰等价于任一
    # 在用 IP 死亡类劣化 (本轮未测到/丢包超标/速度=0, 集合语义
    # 与劣化逃生一致); degraded 时不走这里, 落到下方逃生回落
    # 写入。无当前记录 (cur_ips 空, 含 dry-run 无本地 state 又
    # 不能向 CF 同步时) 同样回落写入, 空记录比烂 IP 更差。
    # already_best 在第 1 步已处理, 目标即当前集合时事件不变;
    # 本步在防抖/冷却之前, 无人达标时以本事件说明不写原因
    # (三者都不写, 本事件最贴近根因)。dry-run 影子同样保留,
    # 只在 log 标注。written_ips 置空明确表示本轮未写 DNS
    # (already_best/cooldown 等旧事件沿用 target_ips 不动);
    # pick_rule 仍 fastest_fallback 描述 best 的选取方式, 是否
    # 写入由 event 表达。state 不动, updated_at 不刷新, 下一轮
    # 达标更新不受冷却拖累。
    if not speed_qualified and cur_ips and not degraded:
        entry["event"] = "below_speed_min_keep_current"
        entry["written_ips"] = []
        entry["current_ips"] = cur_ips
        _audit(entry)
        log(f"{'[影子/dry-run] ' if dry else ''}全组无人速度达标 "
            f"(最快 {best['ip']} {best['speed']:.2f} MB/s < "
            f"{speed_min:.1f} MB/s), 当前在用 IP "
            f"{', '.join(cur_ips)} 未彻底死亡, 保留现记录不更新 DNS")
        return 0, entry

    # 4. 防抖检查: 若当前 IP 健康且新 IP 延迟优势未达到阈值, 拒绝更新。
    # 选优是加权分排序, 防抖仍比较延迟 (健康当前 IP 不轻易切换)。
    # 当前 IP 延迟未知 (latency=0, 未进延迟轮) 时跳过本步。
    ratio = float(env("MIN_IMPROVE_RATIO", "0.20"))
    # 主 IP 未变、只是第二名轮换时不套延时优势阈值 (集合语义);
    # 冷却仍适用, 劣化逃生仍优先。
    primary_unchanged = best["ip"] in cur_ips
    # 现记录集合条数少于目标 (目标 2 条现 1 条) 时放行对账补齐:
    # 防抖只拦第一名切换, 不该拦补第二条 -- 否则单条记录会因
    # 每轮第一名延迟优势不足 20% 永远补不进第二条 (2026-12-18
    # bestjp 实测: 现 .88 96ms, 新最优 .129 94ms 整轮不写)。
    # 补齐同样不受下方冷却拦: 集合不完整本身就是待修复状态,
    # 写满后条数相等, 不会反复触发。第一名切换防抖本身保留
    # (现 2 条目标 2 条换第一名仍走防抖)。
    need_fill = bool(cur_ips) and len(cur_ips) < len(target_ips)
    if need_fill:
        entry["fill_second"] = True
    if not degraded and not primary_unchanged and not need_fill \
            and cur_row and cur_row["latency"] > 0:
        if best["latency"] >= cur_row["latency"] * (1.0 - ratio):
            entry["event"] = "improve_below_threshold"
            entry["current_latency"] = cur_row["latency"]
            _audit(entry)
            log(f"新最优 {best['ip']} ({best['latency']:.0f}ms) 对比当前在用 {cur_ip} "
                f"({cur_row['latency']:.0f}ms) 延迟优势不足 {ratio:.0%}, 保持当前解析避免抖动")
            return 0, entry

    # 5. 冷却保护: 离上次更新时间太短且当前在用 IP 未劣化, 拒绝更新
    cooldown = int(env("UPDATE_COOLDOWN_SECONDS", "3600"))
    last_update = state.get("updated_at", 0)
    if not degraded and not need_fill and last_update \
            and (time.time() - last_update < cooldown):
        entry["event"] = "cooldown"
        _audit(entry)
        remaining = int(cooldown - (time.time() - last_update))
        log(f"处于更新冷却期 (剩余 {remaining}s) 且当前在用 IP 健康, 本轮不更新")
        return 0, entry

    if degraded:
        log(f"触发应急逃生: {degrade_reason}, 立即放行更新!")
    elif need_fill:
        log(f"现记录集合 {len(cur_ips)} 条少于目标 {len(target_ips)} 条, "
            f"放行对账补齐 (防抖/冷却不拦补齐)")

    # 6. 执行更新 (或 dry-run 模拟)
    if dry:
        entry["event"] = "dry_run_would_update"
        _audit(entry)
        log(f"[影子/dry-run] Zone {entry['zone'] or '(未配)'}: "
            f"将把 {', '.join(names) or '(未配记录名)'} 从 "
            f"{', '.join(cur_ips) or '(无)'} 更新为 {', '.join(target_ips)} "
            f"(最优 {best['speed']:.2f} MB/s, {best['latency']:.0f}ms), "
            f"未调用 Cloudflare API")
        return 0, entry

    if not names:
        entry["event"] = "no_record"
        _audit(entry)
        log("未配置要更新的记录名, 本轮不更新 DNS (只测速)")
        return 0, entry

    zid = get_zone_id()
    # 决策只跑一次, 更新步骤对每个记录名做集合对账 (增/改/删多余,
    # 均为 proxied=false 灰云 A 记录)。previous.json 只记首条
    # 记录名的旧集合。
    first_old_ips = []
    for idx, nm in enumerate(names):
        old_ips = reconcile_records(zid, nm, target_ips)
        if idx == 0:
            first_old_ips = old_ips
        log(f"{nm}: {', '.join(old_ips) or '(新建)'} -> "
            f"{', '.join(target_ips)}")
    old_ip = first_old_ips[0] if first_old_ips else None

    # 仅当集合发生实质性变更时才写入 previous.json
    if first_old_ips and set(first_old_ips) != set(target_ips):
        save_json(prev_file, {"ips": first_old_ips, "ip": old_ip,
                              "replaced_at": int(time.time())})

    save_json(state_file, {
        "ips": target_ips,
        "ip": best["ip"],
        "speed": best["speed"],
        "latency": best["latency"],
        "updated_at": int(time.time()),
    })

    entry["event"] = "updated"
    entry["old_ip"] = old_ip
    _audit(entry)

    log_msg = f"DNS 更新成功 (Zone {entry['zone'] or '(未配)'}): " \
              f"{', '.join(names)} " \
              f"{', '.join(first_old_ips) or '(新建)'} -> {', '.join(target_ips)} " \
              f"({best['speed']:.2f} MB/s, {best['latency']:.0f}ms, proxied=false, ttl={env('CF_RECORD_TTL', '1')})"
    log(log_msg)
    send_notify(f"优选 IP 已切换: {', '.join(names)}", log_msg)
    return 0, entry


def main():
    ap = argparse.ArgumentParser(description="优选 IP 结果处理与 DNS 自动更新引擎")
    ap.add_argument("--csv", help="测速或延迟结果 CSV 文件路径")
    ap.add_argument("--dry-run", action="store_true", help="演练模式, 仅计算决策不调用 DNS 接口")
    ap.add_argument("--rollback", action="store_true", help="回滚到上一次使用的 IP")
    ap.add_argument("--state-dir", default="", help="状态存储目录 (如 state/tokyo)")
    args = ap.parse_args()

    state_dir = None
    if args.state_dir:
        state_dir = args.state_dir if os.path.isabs(args.state_dir) else os.path.join(BASE, args.state_dir)

    rows = parse_csv(args.csv) if args.csv else []
    code, _entry = decide(rows,
                          dry_run=args.dry_run if args.dry_run else None,
                          rollback=args.rollback, state_dir=state_dir)
    return code


if __name__ == "__main__":
    sys.exit(main())
