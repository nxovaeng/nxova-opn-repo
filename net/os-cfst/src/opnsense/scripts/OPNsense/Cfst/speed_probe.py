#!/usr/bin/env python3
"""
固定大小下载计时探针 (省流量、防抖增强版):
1. 延迟筛选后的候选 IP, 用 curl --resolve 直连 Cloudflare 边缘 IP 下载真实测速文件;
2. 测速策略:
   - 下满固定大小 (默认 50MB) 立即停止, 记录总耗时;
   - 超过 --max-time (默认 10s) 自动截断, 按已下载字节/耗时折算等效速度参与排名;
   - 单 IP 流量消耗硬上限 = 50MB (对比限时跑满模式极大节约流量);
3. 防抖基准保障:
   - 支持传入 --current-ip (当前正在使用的灰云解析 IP);
   - 当前在用 IP 无论延迟排名是否在前 N, 都会被纳入测速队列测试真实吞吐,
     确保 cf_update.py 拥有真实的当前吞吐做基准对比, 杜绝因当前 IP 延迟微小浮动掉出前 N 而误判为劣化的 Bug;
4. 增强诊断:
   - 自动采集 TCP 连接耗时、TLS 握手耗时与 TTFB 首包耗时, 便于分析链路瓶颈;
   - 支持跟随安全重定向 (-L), 自动清理各类代理环境变量.
"""
import argparse
import csv
import ipaddress
import os
import subprocess
import sys
from urllib.parse import urlparse

# 默认跳过的商用/限制网段 (普通域名访问会返回 HTTP 403 / Error 1034)
DEFAULT_COMMERCIAL_V4_RANGES = [
    "162.159.0.0/16",      # Cloudflare Enterprise / 百度云加速 / Pages 专用段
    "198.41.128.0/24",     # 1.1.1.1 / DNS 解析基础设施
    "198.41.129.0/24",     # 1.0.0.1 / DNS 解析基础设施
    "198.41.130.0/24",     # DoH / DNS 递归服务节点
]


def parse_latency_csv(path, loss_max):
    """解析延迟轮 CSV, 返回按延迟升序排序的候选列表与 IP 索引映射"""
    valid_rows = []
    all_by_ip = {}
    if not os.path.exists(path):
        return valid_rows, all_by_ip

    with open(path, newline="", encoding="utf-8", errors="ignore") as f:
        reader = csv.reader(f)
        for i, r in enumerate(reader):
            if i == 0 or len(r) < 5:
                continue
            ip = r[0].strip()
            if not ip:
                continue
            try:
                loss = float(r[3])
                latency = float(r[4])
            except ValueError:
                continue
            info = {"ip": ip, "loss": loss, "latency": latency}
            all_by_ip[ip] = info
            if loss <= loss_max:
                valid_rows.append(info)

    valid_rows.sort(key=lambda x: x["latency"])
    return valid_rows, all_by_ip


def probe_one(ip, url, host, port, max_time, connect_timeout):
    """使用 curl --resolve 针对单个边缘 IP 执行固定文件下载计时与指标采集"""
    clean_env = {
        k: v for k, v in os.environ.items()
        if k.lower() not in (
            "http_proxy", "https_proxy", "all_proxy",
            "socks_proxy", "socks5_proxy", "no_proxy"
        )
    }
    # 格式: time_total size_download http_code time_connect time_appconnect time_starttransfer
    fmt = "%{time_total} %{size_download} %{http_code} %{time_connect} %{time_appconnect} %{time_starttransfer}"
    cmd = [
        "curl", "-s", "-L", "--max-redirs", "3", "-o", "/dev/null", "--noproxy", "*",
        "--resolve", f"{host}:{port}:{ip}",
        "--connect-timeout", str(connect_timeout),
        "--max-time", str(max_time),
        "-w", fmt,
        url,
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, env=clean_env)
    parts = p.stdout.strip().split()
    if len(parts) < 6:
        # curl 可能非正常崩溃或严重网络错误
        err_msg = p.stderr.strip().replace("\n", " ")[:120] if p.stderr else f"curl returncode {p.returncode}"
        return {
            "time": 0.0, "size": 0.0, "speed": 0.0, "code": "000",
            "time_connect": 0.0, "time_appconnect": 0.0, "time_starttransfer": 0.0,
            "err": err_msg
        }

    try:
        t = float(parts[0])
        size = float(parts[1])
        code = parts[2]
        t_conn = float(parts[3])
        t_appconn = float(parts[4])
        t_start = float(parts[5])
    except ValueError:
        return {
            "time": 0.0, "size": 0.0, "speed": 0.0, "code": "000",
            "time_connect": 0.0, "time_appconnect": 0.0, "time_starttransfer": 0.0,
            "err": "parse error"
        }

    if code not in ("200", "206") or t <= 0:
        err_desc = f"HTTP {code}"
        if code == "403":
            err_desc = "HTTP 403 (边缘 IP 限制/商用段拒绝)"
        return {
            "time": t, "size": size, "speed": 0.0, "code": code,
            "time_connect": t_conn, "time_appconnect": t_appconn, "time_starttransfer": t_start,
            "err": err_desc
        }

    speed_mb = size / t / 1048576.0
    return {
        "time": t, "size": size, "speed": speed_mb, "code": code,
        "time_connect": t_conn, "time_appconnect": t_appconn, "time_starttransfer": t_start,
        "err": ""
    }


def probe_multi(ip, url, host, port, max_time, connect_timeout, streams):
    """Parallel-stream download probe for one edge IP.

    Runs `streams` concurrent curl downloads of the same file and sums
    their speeds (each stream is capped by max_time, same as the
    single-stream probe). The aggregate is closer to real multi-
    connection usage (browser/app) than a single stream, so history
    records both: single-stream ranks candidates, multi-stream shows
    whether the measured speed actually translates.
    Returns a dict like probe_one's, with speed = summed MB/s and
    per-stream detail in "streams".
    """
    from concurrent.futures import ThreadPoolExecutor

    streams = max(1, int(streams))
    if streams == 1:
        r = probe_one(ip, url, host, port, max_time, connect_timeout)
        r["streams"] = [r["speed"]]
        return r
    with ThreadPoolExecutor(max_workers=streams) as ex:
        results = list(ex.map(
            lambda _: probe_one(ip, url, host, port, max_time, connect_timeout),
            range(streams)))
    ok = [r for r in results if r["speed"] > 0]
    total_speed = sum(r["speed"] for r in ok)
    worst_code = results[0]["code"] if results else "000"
    return {
        "time": max((r["time"] for r in results), default=0.0),
        "size": sum(r["size"] for r in results),
        "speed": total_speed,
        "code": worst_code if total_speed <= 0 else "200",
        "time_connect": max((r["time_connect"] for r in results), default=0.0),
        "time_appconnect": max((r["time_appconnect"] for r in results), default=0.0),
        "time_starttransfer": max((r["time_starttransfer"] for r in results), default=0.0),
        "err": "" if ok else "; ".join(sorted({r["err"] for r in results if r["err"]}))[:200],
        "streams": [r["speed"] for r in results],
    }


def main():
    ap = argparse.ArgumentParser(description="固定大小下载计时测速探针")
    ap.add_argument("--latency-csv", required=True, help="延迟筛选轮产生的 CSV 路径")
    ap.add_argument("--url", required=True, help="源站测速文件 URL (绕过 CF 缓存)")
    ap.add_argument("--count", type=int, default=5, help="取延迟最低的前 N 个候选进行测速")
    ap.add_argument("--max-time", type=float, default=10, help="单 IP 下载限时截断(秒)")
    ap.add_argument("--connect-timeout", type=float, default=3, help="连接建立超时(秒)")
    ap.add_argument("--file-size-mb", type=float, default=50, help="测速文件大小 (MB)")
    ap.add_argument("--loss-max", type=float, default=0.2, help="丢包率上限阈值")
    ap.add_argument("--current-ip", default="", help="当前在用 IP (将作为基准必定参与测速)")
    ap.add_argument("--out", required=True, help="输出测速 CSV 路径")
    ap.add_argument("--skip-commercial", dest="skip_commercial", action="store_true", default=True,
                    help="自动跳过 Cloudflare 商用/限制网段 (162.159.* 等, 默认启用)")
    ap.add_argument("--no-skip-commercial", dest="skip_commercial", action="store_false",
                    help="禁用商用网段过滤")
    ap.add_argument("--exclude-ranges", default="",
                    help="自定义额外排除的 CIDR 网段, 多个用逗号分隔")
    args = ap.parse_args()

    u = urlparse(args.url)
    host = u.hostname
    port = u.port or (443 if u.scheme == "https" else 80)
    file_bytes = args.file_size_mb * 1048576

    valid_cands, all_by_ip = parse_latency_csv(args.latency_csv, args.loss_max)

    # 构建排除网段
    exclude_nets = []
    if args.skip_commercial:
        for r in DEFAULT_COMMERCIAL_V4_RANGES:
            try:
                exclude_nets.append(ipaddress.ip_network(r))
            except ValueError:
                pass
    if args.exclude_ranges:
        for item in args.exclude_ranges.split(","):
            item = item.strip()
            if item:
                try:
                    exclude_nets.append(ipaddress.ip_network(item))
                except ValueError:
                    pass

    def is_excluded(ip_str):
        try:
            addr = ipaddress.ip_address(ip_str)
            return any(addr in net for net in exclude_nets)
        except ValueError:
            return False

    clean_valid = []
    skipped_commercial_count = 0
    for c in valid_cands:
        if is_excluded(c["ip"]):
            skipped_commercial_count += 1
            continue
        clean_valid.append(c)

    if skipped_commercial_count > 0:
        print(f"  [商用网段过滤] 延迟榜中已跳过 {skipped_commercial_count} 个商用/限制段 IP (如 162.159.*), 杜绝 HTTP 403", flush=True)

    selected_cands = clean_valid[:args.count]

    cur_ip = args.current_ip.strip()
    # 如果指定了当前在用 IP，确保它一定在待测列表内
    if cur_ip:
        if is_excluded(cur_ip):
            print(f"  [安全警告] 当前在用 IP {cur_ip} 属于商用限制网段 (可能报 403), 建议优选替换!", flush=True)
        already_in = any(c["ip"] == cur_ip for c in selected_cands)
        if not already_in:
            if cur_ip in all_by_ip:
                cur_info = dict(all_by_ip[cur_ip])
            else:
                cur_info = {"ip": cur_ip, "loss": 0.0, "latency": 0.0}
            cur_info["is_current"] = True
            selected_cands.append(cur_info)
        else:
            for c in selected_cands:
                if c["ip"] == cur_ip:
                    c["is_current"] = True

    if not selected_cands:
        print("提示: 延迟结果中无满足条件的可用候选", flush=True)
        # 写出空表头, 避免后续脚本找不到文件
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["IP 地址", "已发送", "已接收", "丢包率", "平均延迟", "下载速度 (MB/s)", "地区码"])
        return 0

    print(f"开始固定文件测速: 候选数={len(selected_cands)}, 单 IP 上限={args.file_size_mb}MB / {args.max_time}s", flush=True)

    results = []
    for c in selected_cands:
        r = probe_one(c["ip"], args.url, host, port, args.max_time, args.connect_timeout)
        is_cur_tag = " [当前在用]" if c.get("is_current") else ""
        if r["speed"] > 0:
            done_desc = "下完" if r["size"] >= file_bytes * 0.98 else ("限时截断" if r["time"] >= args.max_time - 0.08 else "提前断开")
            tls_ms = int(r["time_appconnect"] * 1000)
            ttfb_ms = int(r["time_starttransfer"] * 1000)
            print(f"  {c['ip']}: {r['time']:.2f}s, {r['size']/1048576:.1f}MB, {r['speed']:.2f}MB/s "
                  f"({done_desc}, TLS: {tls_ms}ms, TTFB: {ttfb_ms}ms){is_cur_tag}", flush=True)
            results.append({**c, "speed": r["speed"]})
        else:
            err_reason = r["err"] or f"code={r['code']}"
            print(f"  {c['ip']}: 测速失败 ({err_reason}){is_cur_tag}", flush=True)
            results.append({**c, "speed": 0.0})

    results.sort(key=lambda x: x["speed"], reverse=True)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["IP 地址", "已发送", "已接收", "丢包率", "平均延迟", "下载速度 (MB/s)", "地区码"])
        for r in results:
            w.writerow([r["ip"], 4, 4, r["loss"], r["latency"], f"{r['speed']:.2f}", ""])

    best = results[0] if results else None
    if best and best["speed"] > 0:
        print(f"测速完成! 最优 IP: {best['ip']} ({best['speed']:.2f} MB/s, 延迟 {best['latency']:.0f}ms)", flush=True)
    else:
        print("测速完成: 本轮无有效测速数据 (速度均为 0)", flush=True)

    return 0


if __name__ == "__main__":
    sys.exit(main())
