#!/usr/bin/env python3
"""
纯 Python 异步轻量 TCPing 引擎 (os-cfst 移植, 源自 cfst-preferred-ip): (零外部依赖、低并发防风控版):
1. 核心原理:
   - 发送 TCP SYN 握手报文至目标 IP 的 443 端口, 测量收到 SYN-ACK 的精确往返时间 (RTT);
   - 纯 Python 标准库 (asyncio + socket) 实现, 无需 root 权限, 无需编译下载任何第三方外部二进制;
2. 防风控与极低并发:
   - 默认限制并发协程数为 6 (可在 4~8 之间自由调节), 彻底杜绝海外突发 SYN 扫描告警;
   - 发包间隙平滑延时 (默认 0.05s), 流量特征完全融入常规网页轻量访问;
3. 兼容性:
   - 输入兼容 candidates.txt / 内置官方抽样段;
   - 输出标准 CSV, 供 speed_probe.py 与 cf_update.py 消费.
"""
import argparse
import asyncio
import csv
import ipaddress
import os
import socket
import sys
import time

BASE = os.path.dirname(os.path.abspath(__file__))

DEFAULT_CF_V4_RANGES = [
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22",
    "141.101.64.0/18", "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20",
    "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/16", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
]

# 默认跳过的商用/限制/DNS基础设施网段 (普通域名报 HTTP 403 / Error 1034)
DEFAULT_COMMERCIAL_V4_RANGES = [
    "162.159.0.0/16",      # Cloudflare Enterprise / 百度云加速 / Pages 专用段
    "198.41.128.0/24",     # 1.1.1.1 / DNS 解析基础设施
    "198.41.129.0/24",     # 1.0.0.1 / DNS 解析基础设施
    "198.41.130.0/24",     # DoH / DNS 递归服务节点
]


def filter_commercial_ips(ips, skip_commercial=True, exclude_ranges=""):
    """过滤列表中的商用/黑名单 IP"""
    if not skip_commercial and not exclude_ranges:
        return list(ips), 0

    exclude_nets = []
    if skip_commercial:
        for r in DEFAULT_COMMERCIAL_V4_RANGES:
            try:
                exclude_nets.append(ipaddress.ip_network(r))
            except ValueError:
                pass

    if exclude_ranges:
        for item in exclude_ranges.split(","):
            item = item.strip()
            if item:
                try:
                    exclude_nets.append(ipaddress.ip_network(item))
                except ValueError:
                    pass

    clean_ips = []
    skipped_count = 0
    for ip in ips:
        try:
            addr = ipaddress.ip_address(ip)
            if any(addr in net for net in exclude_nets):
                skipped_count += 1
                continue
            clean_ips.append(ip)
        except ValueError:
            continue
    return clean_ips, skipped_count


def load_default_candidates(step=32, skip_commercial=True, exclude_ranges=""):
    """
    智能载入默认候选池:
    1. 若已生成 candidates.txt, 优先直接使用 (并自动二次过滤商用段);
    2. 若存在 cnames.txt (如 saas.sin.fan 等), 自动解析并优先加入队列;
    3. 合并官方网段低密度抽样 (约 190 个代表 IP), 形成高精尖 + 广域覆盖双轨候选.
    """
    cand_file = os.path.join(BASE, "candidates.txt")
    if os.path.exists(cand_file):
        try:
            with open(cand_file, "r", encoding="utf-8") as f:
                raw_ips = [line.strip() for line in f if line.strip() and not line.startswith("#")]
            clean_ips, skipped = filter_commercial_ips(raw_ips, skip_commercial=skip_commercial, exclude_ranges=exclude_ranges)
            if clean_ips:
                extra = f" (自动剔除 {skipped} 个商用 403 段)" if skipped else ""
                print(f"自动载入本地现有候选池: {cand_file} ({len(clean_ips)} 个有效 IP){extra}")
                return clean_ips
        except Exception:
            pass

    cname_ips = set()
    cname_file = os.path.join(BASE, "cnames.txt")
    if os.path.exists(cname_file):
        try:
            with open(cname_file, "r", encoding="utf-8") as f:
                domains = [line.strip() for line in f if line.strip() and not line.startswith("#")]
            for d in domains:
                try:
                    infos = socket.getaddrinfo(d, 443, proto=socket.IPPROTO_TCP)
                    for info in infos:
                        ip = info[4][0]
                        if ":" not in ip:
                            cname_ips.add(ip)
                except Exception:
                    pass
            clean_cname_ips, skipped = filter_commercial_ips(list(cname_ips), skip_commercial=skip_commercial, exclude_ranges=exclude_ranges)
            cname_ips = set(clean_cname_ips)
            if cname_ips:
                print(f"已自动解析并补充 cnames.txt 优选节点 (含 saas.sin.fan 等): 获得 {len(cname_ips)} 个高质非商用边缘 IP")
        except Exception:
            pass

    sampled = []
    for r in DEFAULT_CF_V4_RANGES:
        net = ipaddress.ip_network(r)
        if net.prefixlen <= 24:
            subnets = list(net.subnets(new_prefix=24))
            for i in range(0, len(subnets), step):
                sampled.append(str(subnets[i].network_address + 1))
        else:
            hosts = list(net.hosts())
            if hosts:
                sampled.append(str(hosts[0]))

    clean_sampled, _ = filter_commercial_ips(sampled, skip_commercial=skip_commercial, exclude_ranges=exclude_ranges)
    merged = list(cname_ips) + [ip for ip in clean_sampled if ip not in cname_ips]
    return merged


async def tcp_ping_once(ip, port, timeout):
    """执行单次 TCP 握手并计算耗时 (毫秒)"""
    t0 = time.perf_counter()
    try:
        conn = asyncio.open_connection(ip, port)
        reader, writer = await asyncio.wait_for(conn, timeout=timeout)
        rtt = (time.perf_counter() - t0) * 1000.0
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return True, rtt
    except Exception:
        return False, 0.0


async def probe_ip(sem, ip, port, count, timeout, delay):
    """针对单个 IP 探测 count 次, 统计丢包率与平均延迟"""
    async with sem:
        success = 0
        latencies = []
        for _ in range(count):
            ok, rtt = await tcp_ping_once(ip, port, timeout)
            if ok:
                success += 1
                latencies.append(rtt)
            if delay > 0:
                await asyncio.sleep(delay)

        loss = (count - success) / count
        avg_lat = sum(latencies) / len(latencies) if latencies else 9999.0
        return {
            "ip": ip,
            "sent": count,
            "recv": success,
            "loss": loss,
            "latency": avg_lat,
        }


async def run_probes(ips, port, count, concurrency, timeout, latency_max, loss_max, delay):
    sem = asyncio.Semaphore(concurrency)
    tasks = [probe_ip(sem, ip, port, count, timeout, delay=delay) for ip in ips]

    total = len(tasks)
    done_count = 0
    results = []

    print(f"启动纯 Python TCPing: 目标数={total}, 端口={port}, 低并发={concurrency} 协程 (安全防风控), 单目标次数={count}", flush=True)

    for f in asyncio.as_completed(tasks):
        res = await f
        done_count += 1
        if res["recv"] > 0 and res["latency"] <= latency_max and res["loss"] <= loss_max:
            results.append(res)
        if done_count % 20 == 0 or done_count == total:
            print(f"  探测进度: [{done_count}/{total}] 已完成 ({len(results)} 个 IP 符合延迟门限)", flush=True)

    results.sort(key=lambda x: x["latency"])
    return results


def main():
    parser = argparse.ArgumentParser(description="纯 Python 异步轻量 TCPing 引擎 (零依赖、低并发防风控版)")
    parser.add_argument("-f", "--file", default="", help="候选 IP 文本文件路径 (每行一个 IP)")
    parser.add_argument("-o", "--out", default="result.csv", help="输出 CSV 结果路径")
    parser.add_argument("-t", "--count", type=int, default=4, help="每个 IP 探测握手次数 (默认 4)")
    parser.add_argument("-tp", "--port", type=int, default=443, help="探测端口 (默认 443)")
    parser.add_argument("-n", "--concurrency", type=int, default=6, help="并发探测协程数 (默认 6, 超低并发防风控)")
    parser.add_argument("-tl", "--latency-max", type=float, default=300.0, help="延迟上限门限 (ms)")
    parser.add_argument("-tlr", "--loss-max", type=float, default=0.25, help="丢包率上限门限")
    parser.add_argument("--timeout", type=float, default=1.5, help="单次握手超时 (秒)")
    parser.add_argument("--delay", type=float, default=0.05, help="单 IP 探测间隙延时 (秒)")
    parser.add_argument("--skip-commercial", dest="skip_commercial", action="store_true", default=True,
                        help="自动跳过 Cloudflare 商用/限制网段 (162.159.* 等, 默认启用)")
    parser.add_argument("--no-skip-commercial", dest="skip_commercial", action="store_false",
                        help="禁用商用网段过滤")
    parser.add_argument("--exclude-ranges", default="",
                        help="自定义额外排除的 CIDR 网段, 多个用逗号分隔")
    args = parser.parse_args()

    # 1. 载入候选列表
    ips = []
    if args.file and os.path.exists(args.file):
        with open(args.file, "r", encoding="utf-8") as f:
            raw_ips = [line.strip() for line in f if line.strip() and not line.startswith("#")]
        clean_ips, skipped = filter_commercial_ips(raw_ips, skip_commercial=args.skip_commercial, exclude_ranges=args.exclude_ranges)
        ips = clean_ips
        extra = f" (已过滤 {skipped} 个商用/黑名单 IP)" if skipped else ""
        print(f"从 {args.file} 载入 {len(ips)} 个候选 IP{extra}")
    else:
        ips = load_default_candidates(step=32, skip_commercial=args.skip_commercial, exclude_ranges=args.exclude_ranges)
        print(f"使用内置官方抽样网段, 共 {len(ips)} 个候选 IP")

    if not ips:
        print("错误: 候选池为空!", file=sys.stderr)
        return 1

    # 2. 异步低并发探测
    results = asyncio.run(run_probes(
        ips, args.port, args.count, args.concurrency, args.timeout, args.latency_max, args.loss_max, args.delay
    ))

    # 3. 输出写入 CSV
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["IP 地址", "已发送", "已接收", "丢包率", "平均延迟", "下载速度 (MB/s)", "地区码"])
        for r in results:
            w.writerow([r["ip"], r["sent"], r["recv"], f"{r['loss']:.2f}", f"{r['latency']:.1f}", "0.00", ""])

    print(f"探测完毕! 共有 {len(results)} 个合格 IP 写入 {args.out}")
    if results:
        print(f"最优前 3: {results[0]['ip']} ({results[0]['latency']:.1f}ms)" +
              (f", {results[1]['ip']} ({results[1]['latency']:.1f}ms)" if len(results) > 1 else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
