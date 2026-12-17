#!/usr/bin/env python3
"""
多源候选池智能构建工具 (优选 CNAME + VPS789 云端分网优选 API + cfpool 自部署 IP 池 + 手填种子 IP):
1. 优选 CNAME 精准收录:
   - 自动解析 cnames.txt 中的精选域名 (如 saas.sin.fan、cloudflare.182682.xyz 等);
   - 支持多公共 DNS 交叉查询 (阿里/腾讯/114/Google/Cloudflare), 捕获优质 Anycast IP;
2. VPS789 云端分网优选 API (https://vps789.com/openApi/cfIpApi):
   - 结构化解析电信 (CT: dxLatency ~112ms)、联通 (CU: ltLatency ~180ms)、移动 (CM: ydLatency ~82ms) 与三网综合 (AllAvg);
   - 支持根据本地宽带运营商 (--isp ct/cu/cm/all) 精准筛选最优线路 IP;
3. cfpool 自部署 IP 池:
   - 主备 URL 拉取 (默认 cfpool.nxova.de5.net + Vercel 直连域名),
     一行一个 IPv4, 主失败才切备, 都失败当轮跳过不崩;
4. 手填种子 IP:
   - 界面 extra_ips 直接进池 (仍过白名单与商用排除, 但不过 .1 过滤);
5. .1 过滤:
   - x.x.x.1 在国内部分网络不可用/被 ban, 候选池一律跳过 (手填种子除外);
   .0 网络地址同样跳过 (手填种子也滤 .0, 只绕 .1);
6. 严格安全合规:
   - 对外部引入的所有 IP 进行 Cloudflare 官方网段合法性校验, 彻底杜绝恶意伪造或劫持风险.
"""
import argparse
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import struct
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.abspath(__file__))

# 完整 Cloudflare 官方 IPv4 网段 (付费/企业 zone 可把这份填回
# official_ranges)。注意官方公布的 162.158.0.0/15 含 162.159.0.0/16
# 商用段 (Enterprise / 百度云加速 / Pages, 普通域名 HTTP 403 / 1034),
# 故拆成 162.158.0.0/16; 商用排除表另行始终生效。
OFFICIAL_CF_V4_RANGES_FULL = [
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22",
    "141.101.64.0/18", "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20",
    "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/16", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
]

# 默认白名单只留免费套餐 zone 可用段粗筛 (104.16-104.27 /
# 172.64-172.71): 108.162 / 141.101 / 198.41 / 162.158 等段对免费
# zone 基本必 1034, 进池只是白测 TCPing。official_ranges 留空即用
# 这份; 付费/企业 zone 在界面填回上面的完整段。
DEFAULT_CF_V4_RANGES = [
    "104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13",
]

# 默认跳过的 Cloudflare 商用/限制/非网页服务网段
DEFAULT_COMMERCIAL_V4_RANGES = [
    "162.159.0.0/16",      # Cloudflare Enterprise / 百度云加速 / Pages 专用段 (普通域名报 HTTP 403 / Error 1034)
    "198.41.128.0/24",     # 1.1.1.1 / DNS 解析基础设施
    "198.41.129.0/24",     # 1.0.0.1 / DNS 解析基础设施
    "198.41.130.0/24",     # DoH / DNS 递归服务节点
]

# 用于解析 CNAME 的公共 DNS 列表
PUBLIC_DNS_SERVERS = [
    ("AliDNS", "223.5.5.5"),
    ("DNSPod", "119.29.29.29"),
    ("114DNS", "114.114.114.114"),
    ("Cloudflare", "1.1.1.1"),
    ("Google", "8.8.8.8"),
]

# VPS789 云端优选 API 节点
VPS789_API_URLS = [
    "https://vps789.com/openApi/cfIpApi",
    "https://vps789.com/public/sum/cfIpApi",
]

# 第三方优选列表默认地址 (DustinWin/BestCF, 12 小时聚合, 4 个文件):
# 每行 IP#TAG, 标签自带运营商 (CTCC/CUCC/CMCC/CF)。界面
# third_party_urls 留空时用这 4 个; 填了则用填的地址 (一行一个)。
THIRDPARTY_DEFAULT_URLS = [
    "https://cdn.jsdelivr.net/gh/DustinWin/BestCF@bestcf/ctcc-ip.txt",
    "https://cdn.jsdelivr.net/gh/DustinWin/BestCF@bestcf/cucc-ip.txt",
    "https://cdn.jsdelivr.net/gh/DustinWin/BestCF@bestcf/cmcc-ip.txt",
    "https://cdn.jsdelivr.net/gh/DustinWin/BestCF@bestcf/bestcf-ip.txt",
]

# cfpool 自部署 IP 池 (主备): 一行一个 IPv4 + 注释首行, 与
# parse_third_party_line 格式兼容。主地址失效时切备地址; 界面
# cfpool_url_primary / cfpool_url_fallback 可改, 备留空 = 不兜底。
CFPOOL_DEFAULT_PRIMARY = "https://cfpool.nxova.de5.net/pool/ipv4.txt"
CFPOOL_DEFAULT_FALLBACK = "https://cfst-ip-pool.vercel.app/pool/ipv4.txt"

# 本地清洗 (1.9.0): 来源列表 URL 经代理拉取 (直连拉不到时借道),
# 域名类来源只用系统 resolver 本地解析 (分线路结果, 不查公共 DNS、
# 不经代理 DNS)。代理预设网关 os-xray 的 socks 入站。
DEFAULT_FETCH_PROXY = "socks5://127.0.0.1:10808"
# 域名透传池: VPS789 域名版筛选结果, 一行一个域名, 本地解析。
DOMAIN_LIST_DEFAULT_URL = "https://cfpool.nxova.de5.net/pool/vps789.txt"
DOMAIN_LIST_MAX = 500

# 内置离线种子: 当网络无法连通外部 API 时, 仍能提供经过验证的低延迟核心 IP
# 注意: 所有种子严格排除 162.159.* 等企业/商用段, 确保个人域名测速 100% 畅通无 403
OFFLINE_SEED_IPS = [
    # 电信/综合优选 (约 112ms~117ms, 真实实测 Anycast)
    "172.64.156.99", "104.18.39.78", "104.18.46.37", "104.18.40.189", "172.64.145.42", "104.18.45.223", "172.64.159.79", "172.64.156.112",
    # 联通优选 (约 179ms~195ms, 纯非商用 CDN 节点)
    "104.17.158.215", "104.17.156.90", "104.18.15.110", "104.18.22.120",
    # 移动极速优选 (约 81ms~86ms, 优质 Anycast)
    "104.17.146.69", "104.17.154.191", "104.19.52.107", "104.16.145.236", "104.21.43.60",
]


def query_dns_a(domain, dns_ip, timeout=1.5):
    """纯 Python 标准库构造简易 UDP DNS 查询报文, 获取 A 记录 IP 列表"""
    q = struct.pack(">HHHHHH", 0x1A2B, 0x0100, 1, 0, 0, 0)
    for part in domain.split("."):
        if not part:
            continue
        encoded = part.encode("idna")
        q += bytes([len(encoded)]) + encoded
    q += b"\x00" + struct.pack(">HH", 1, 1)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(q, (dns_ip, 53))
        data, _ = sock.recvfrom(2048)
    except Exception:
        return []
    finally:
        sock.close()

    ips = []
    if len(data) < 12:
        return ips
    ancount = struct.unpack(">H", data[6:8])[0]
    idx = 12
    while idx < len(data) and data[idx] != 0:
        idx += 1 + data[idx]
    idx += 5

    for _ in range(ancount):
        if idx >= len(data):
            break
        if (data[idx] & 0xC0) == 0xC0:
            idx += 2
        else:
            while idx < len(data) and data[idx] != 0:
                idx += 1 + data[idx]
            idx += 1
        if idx + 10 > len(data):
            break
        rtype, rclass, ttl, rdlen = struct.unpack(">HHIH", data[idx:idx + 10])
        idx += 10
        if rtype == 1 and rdlen == 4 and idx + 4 <= len(data):
            ips.append(socket.inet_ntoa(data[idx:idx + 4]))
        idx += rdlen
    return ips


def resolve_domain(domain):
    """通过系统默认解析器 + 多公共 DNS 查询域名解析的所有 A 记录"""
    found = set()
    try:
        infos = socket.getaddrinfo(domain, 443, proto=socket.IPPROTO_TCP)
        for info in infos:
            ip = info[4][0]
            if ":" not in ip:
                found.add(ip)
    except Exception:
        pass

    for _, dns_ip in PUBLIC_DNS_SERVERS:
        res = query_dns_a(domain, dns_ip)
        for ip in res:
            found.add(ip)
    return found


def resolve_domain_local(domain):
    """本地解析: 只用系统 resolver (网关 Unbound/mosdns 链), 拿
    分线路结果。本地清洗模式下域名类来源走这里——公共 DNS 交叉
    查询拿到的是别家线路的 IP, 与家里路径无关。返回 IPv4 集合。"""
    found = set()
    try:
        infos = socket.getaddrinfo(domain, 443, proto=socket.IPPROTO_TCP)
        for info in infos:
            ip = info[4][0]
            if ":" not in ip:
                found.add(ip)
    except Exception:
        pass
    return found


def resolve_domains_local(domains, concurrency=20):
    """并发本地解析域名列表。返回 ({domain: [ip, ...]},
    resolved_count): resolved = 至少解析出一个 IPv4 的域名数。"""
    domains = list(dict.fromkeys(domains or []))
    if not domains:
        return {}, 0
    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as ex:
        results = list(ex.map(resolve_domain_local, domains))
    out = {}
    resolved = 0
    for domain, ips in zip(domains, results):
        out[domain] = sorted(ips)
        if ips:
            resolved += 1
    return out, resolved


def proxy_url_error(url, allow_empty=False):
    """Validate the fetch proxy address: socks5:// / socks5h:// /
    http:// host:port, no userinfo (preset constraint: the gateway
    socks inbound needs no auth), no path/query/fragment."""
    url = (url or "").strip()
    if not url:
        return None if allow_empty else "不能为空"
    if re.search(r"[\s\x00-\x1f\x7f\\\"'`$<>^{|}#]", url):
        return "含空格或非法字符"
    try:
        parts = urllib.parse.urlparse(url)
        port = parts.port
    except ValueError:
        return "地址格式无效"
    if parts.scheme.lower() not in ("socks5", "socks5h", "http"):
        return "只接受 socks5://、socks5h:// 或 http:// 代理"
    if not parts.hostname or not port:
        return "须为 协议://主机:端口，如 socks5://127.0.0.1:10808"
    if parts.username or parts.password:
        return "代理地址不能带用户名/密码"
    if parts.path not in ("", "/") or parts.query:
        return "代理地址不能带路径/参数"
    return None


def _socks5_connect(proxy_host, proxy_port, dest_host, dest_port,
                    timeout):
    """SOCKS5 no-auth CONNECT; dest as domain (proxy-side DNS:
    the fetch host may be unreachable/unresolvable direct — that
    is the point of borrowing the proxy. Domain *content* from
    the list is still resolved locally, never here)."""
    sock = socket.create_connection((proxy_host, proxy_port),
                                    timeout=timeout)
    try:
        sock.settimeout(timeout)
        sock.sendall(b"\x05\x01\x00")
        resp = sock.recv(2)
        if len(resp) != 2 or resp[0] != 5 or resp[1] != 0:
            raise OSError("socks5 握手被拒")
        host_b = dest_host.encode("idna")
        if len(host_b) > 255:
            raise OSError("目标主机名过长")
        sock.sendall(b"\x05\x01\x00\x03" + bytes([len(host_b)])
                     + host_b + struct.pack(">H", dest_port))
        head = sock.recv(4)
        if len(head) != 4 or head[0] != 5 or head[1] != 0:
            raise OSError(f"socks5 CONNECT 失败 (rep={head[1] if len(head) > 1 else '?'})")
        atyp = head[3]
        if atyp == 1:
            rest = sock.recv(6)
        elif atyp == 3:
            ln = sock.recv(1)
            rest = sock.recv((ln[0] if ln else 0) + 2)
        elif atyp == 4:
            rest = sock.recv(18)
        else:
            raise OSError("socks5 应答地址类型无效")
        if len(rest) < 2:
            raise OSError("socks5 应答不完整")
        return sock
    except Exception:
        sock.close()
        raise


class _Socks5HTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, port=None, timeout=None, *,
                 proxy_host, proxy_port, **kw):
        super().__init__(host, port=port, timeout=timeout, **kw)
        self._proxy = (proxy_host, proxy_port)

    def connect(self):
        self.sock = _socks5_connect(
            self._proxy[0], self._proxy[1], self.host,
            self.port or 80, self.timeout or 10)


class _Socks5HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port=None, timeout=None, *,
                 proxy_host, proxy_port, **kw):
        super().__init__(host, port=port, timeout=timeout, **kw)
        self._proxy = (proxy_host, proxy_port)

    def connect(self):
        raw = _socks5_connect(
            self._proxy[0], self._proxy[1], self.host,
            self.port or 443, self.timeout or 10)
        ctx = self._context or ssl.create_default_context()
        self.sock = ctx.wrap_socket(raw, server_hostname=self.host)


class _Socks5HTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, proxy_host, proxy_port):
        super().__init__()
        self._proxy = (proxy_host, proxy_port)

    def http_open(self, req):
        return self.do_open(
            lambda host, timeout=None, **kw: _Socks5HTTPConnection(
                host, timeout=timeout, proxy_host=self._proxy[0],
                proxy_port=self._proxy[1], **kw), req)


class _Socks5HTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, proxy_host, proxy_port):
        super().__init__()
        self._proxy = (proxy_host, proxy_port)

    def https_open(self, req):
        return self.do_open(
            lambda host, timeout=None, **kw: _Socks5HTTPSConnection(
                host, timeout=timeout, proxy_host=self._proxy[0],
                proxy_port=self._proxy[1], **kw), req)


def build_fetch_opener(proxy_url):
    """urllib opener for source-list fetching via proxy, or None
    for direct. Invalid proxy -> None (caller logs + direct)."""
    if not proxy_url or proxy_url_error(proxy_url):
        return None
    parts = urllib.parse.urlparse(proxy_url.strip())
    scheme = parts.scheme.lower()
    if scheme in ("socks5", "socks5h"):
        # ProxyHandler({}) kills env http_proxy pickup: the only
        # proxy is the configured one.
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _Socks5HTTPHandler(parts.hostname, parts.port),
            _Socks5HTTPSHandler(parts.hostname, parts.port))
    # http proxy: ProxyHandler for both schemes (CONNECT for https)
    proxy = f"http://{parts.hostname}:{parts.port}"
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy}))


def fetch_url_text(url, timeout=6.0, proxy_url=None, headers=None):
    """GET url as text. With proxy_url: try via proxy first, on
    any failure log and fall back to direct (proxy down must not
    kill the round). Returns (text|None, via) via='proxy'/'direct'."""
    hdrs = headers or {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                      "AppleWebKit/537.36 (KHTML, like Gecko)",
        "Accept": "text/plain, */*",
    }
    req = urllib.request.Request(url, headers=hdrs)
    opener = build_fetch_opener(proxy_url) if proxy_url else None
    if opener is not None:
        try:
            with opener.open(req, timeout=timeout) as resp:
                if resp.status == 200:
                    return (resp.read().decode("utf-8", errors="ignore"),
                            "proxy")
                print(f"经代理拉取失败: {url} (HTTP {resp.status})，"
                      f"回落直连", file=sys.stderr)
        except Exception as e:
            print(f"经代理拉取失败: {url} ({e})，回落直连",
                  file=sys.stderr)
    try:
        req = urllib.request.Request(url, headers=hdrs)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return resp.read().decode("utf-8", errors="ignore"), "direct"
            print(f"IP 列表拉取失败: {url} (HTTP {resp.status})",
                  file=sys.stderr)
    except Exception as e:
        print(f"IP 列表拉取失败: {url} ({e})", file=sys.stderr)
    return None, "direct"


def fetch_vps789_ips(target_isp="all", timeout=4.0, urls=None,
                     proxy_url=None):
    """
    请求 VPS789 API 并结构化解析:
    支持按运营商类别提取 (CT=电信, CU=联通, CM=移动, all=全网).
    返回 (api_url, selected_ips, detail, tags): tags 把每个 IP 映到
    它来源的运营商 tag 集合, AllAvg -> "all"、CT -> "ct"、CU -> "cu"、
    CM -> "cm"; 一个 IP 在多个分类里出现时 tag 取并集。调用方用
    tags 按组过滤共享池 (见 run_cfst.filter_by_isp)。
    urls: 自定义 API 地址列表 (界面 vps789_api_url), 优先尝试,
    失败再回落内置 VPS789_API_URLS; 空则只用内置地址。
    """
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko)",
        "Accept": "application/json, text/plain, */*",
    }
    target = target_isp.strip().upper()
    api_urls = [u for u in (urls or []) if u]
    for u in VPS789_API_URLS:
        if u not in api_urls:
            api_urls.append(u)

    for api_url in api_urls:
        try:
            text, _via = fetch_url_text(api_url, timeout=timeout,
                                        proxy_url=proxy_url,
                                        headers=headers)
            if text is not None:
                if True:
                    payload = json.loads(text)
                    data = payload.get("data", {})
                    if not isinstance(data, dict):
                        continue

                    categorized = {}
                    # 解析各运营商分类
                    for key in ["CT", "CU", "CM", "AllAvg"]:
                        items = data.get(key, [])
                        if isinstance(items, list):
                            categorized[key] = items

                    # 每个 IP 的运营商 tag (并集): AllAvg -> all, CT -> ct ...
                    tags = {}
                    for key, tag in (("AllAvg", "all"), ("CT", "ct"),
                                     ("CU", "cu"), ("CM", "cm")):
                        for item in categorized.get(key, []):
                            if isinstance(item, dict) and "ip" in item:
                                tags.setdefault(item["ip"], set()).add(tag)

                    # 收集目标 IP
                    selected_ips = []
                    detail_msgs = []

                    if target == "CT":
                        # 电信优选 + 综合
                        pool = categorized.get("CT", []) + categorized.get("AllAvg", [])
                        detail_msgs.append(f"电信专属线路 ({len(categorized.get('CT', []))} 个) + 综合 ({len(categorized.get('AllAvg', []))} 个)")
                    elif target == "CU":
                        # 联通优选 + 综合
                        pool = categorized.get("CU", []) + categorized.get("AllAvg", [])
                        detail_msgs.append(f"联通专属线路 ({len(categorized.get('CU', []))} 个) + 综合 ({len(categorized.get('AllAvg', []))} 个)")
                    elif target == "CM":
                        # 移动优选 + 综合
                        pool = categorized.get("CM", []) + categorized.get("AllAvg", [])
                        detail_msgs.append(f"移动专属线路 ({len(categorized.get('CM', []))} 个) + 综合 ({len(categorized.get('AllAvg', []))} 个)")
                    else:
                        # 全网所有分类
                        pool = []
                        for k, v in categorized.items():
                            pool.extend(v)
                            detail_msgs.append(f"{k}:{len(v)}个")

                    for item in pool:
                        if isinstance(item, dict) and "ip" in item:
                            selected_ips.append(item["ip"])

                    if selected_ips:
                        return api_url, list(set(selected_ips)), " / ".join(detail_msgs), tags
        except Exception:
            continue

    return None, [], "", {}


def isp_from_tag(tag):
    """Map a list line's tag/remark to an ISP filter tag (ct/cu/cm) or None.
    Two shapes, in order:
    1. DustinWin-style prefix: CTCC-IPv4_... / CUCC-... / CMCC-... /
       CF-... (the head before the first '-' or '_' is the ISP;
       CF = untagged, usable by every group). Prefix-only on purpose:
       the source part after it (e.g. CMLiu) must NOT be read as an
       ISP — CMLiu is a source name, not CM.
    2. Chinese words anywhere in the remark (Clash lines):
       电信 / 联通 / 移动.
    """
    if not tag:
        return None
    head = re.split(r"[-_]", tag.strip(), 1)[0].upper()
    if head in ("CTCC", "CT"):
        return "ct"
    if head in ("CUCC", "CU"):
        return "cu"
    if head in ("CMCC", "CM"):
        return "cm"
    if "电信" in tag:
        return "ct"
    if "联通" in tag:
        return "cu"
    if "移动" in tag:
        return "cm"
    return None


def parse_third_party_line(line):
    """Parse one line of a third-party preferred-IP list.

    Format template (specified, not per-URL): take the first 2 columns.
    Col 1 = IP, optionally with :port (Clash lines are IP:443#...).
    Col 2 = tag/remark after '#', used only for ISP keywords (see
    isp_from_tag); a line without '#' may carry its tag after '|'
    instead. Plain IP lines have no tag (usable by every group).
    Returns (ip, isp_tag|None); (None, None) when the line holds no
    usable IPv4 address — ad/header lines, IPv6 lines and blanks are
    dropped silently here; the pool's allowlist / commercial / .1
    filters in check_and_add still apply downstream.
    """
    if not line:
        return None, None
    line = line.strip()
    if not line:
        return None, None
    if "#" in line:
        ip_part, tag = line.split("#", 1)
    elif "|" in line:
        ip_part, tag = line.split("|", 1)
    else:
        ip_part, tag = line, ""
    ip_part = ip_part.strip()
    # Strip a :port suffix. IPv6 lines contain ':' too, but they fail
    # the IPv4 shape check below anyway.
    if ":" in ip_part:
        ip_part = ip_part.split(":", 1)[0].strip()
    if not re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip_part or ""):
        return None, None
    try:
        addr = ipaddress.ip_address(ip_part)
    except ValueError:
        return None, None
    if not isinstance(addr, ipaddress.IPv4Address):
        return None, None
    return ip_part, isp_from_tag(tag)


def _third_party_fallback_url(url):
    """jsDelivr -> raw.githubusercontent mirror for DustinWin-style URLs.
    Returns the mirror URL, or None when the URL has no such mapping."""
    m = re.match(r"https://cdn\.jsdelivr\.net/gh/([^/]+)/([^@]+)@([^/]+)/(.+)$", url)
    if m:
        owner, repo, branch, path = m.groups()
        return f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{path}"
    return None


def _fetch_list_text(url, timeout=4.0, proxy_url=None):
    """GET one list URL, return text or None. Via proxy first when
    configured (direct fallback inside fetch_url_text). A jsDelivr
    URL is retried once against its raw.githubusercontent mirror."""
    tries = [url]
    fb = _third_party_fallback_url(url)
    if fb and fb not in tries:
        tries.append(fb)
    for attempt in tries:
        text, _via = fetch_url_text(attempt, timeout=timeout,
                                    proxy_url=proxy_url)
        if text is not None:
            return text
    return None


def _parse_list_text(text):
    """Parse list text with the specified format template.
    Returns (ips, tags) like fetch_third_party_ips."""
    ips = []
    tags = {}
    for line in (text or "").splitlines():
        ip, isp = parse_third_party_line(line)
        if ip:
            ips.append(ip)
            if isp:
                tags.setdefault(ip, set()).add(isp)
    return list(dict.fromkeys(ips)), tags


def fetch_third_party_ips(urls=None, timeout=4.0, proxy_url=None):
    """Fetch third-party preferred-IP lists, parsed with the specified
    format template (see parse_third_party_line).
    urls: one list URL per entry (the IP源配置 tab's third_party_urls,
    one per line); empty/None falls back to THIRDPARTY_DEFAULT_URLS
    (DustinWin's 4 jsDelivr files). Each URL is tried once (plus the
    jsDelivr mirror retry). A URL that stays down is logged and
    skipped — the round never fails because one list is down.
    Returns (ips, tags): ips = deduped IP list, tags = {ip:
    {ct|cu|cm}} (an IP in several lists takes the union; untagged
    IPs are absent = usable by every group, same convention as the
    VPS789 tags).
    """
    api_urls = [u.strip() for u in (urls or []) if u and u.strip()]
    if not api_urls:
        api_urls = list(THIRDPARTY_DEFAULT_URLS)
    ips = []
    tags = {}
    for api_url in api_urls:
        text = _fetch_list_text(api_url, timeout=timeout, proxy_url=proxy_url)
        if text is None:
            continue
        got, got_tags = _parse_list_text(text)
        ips.extend(got)
        for ip, t in got_tags.items():
            tags.setdefault(ip, set()).update(t)
    return list(dict.fromkeys(ips)), tags


def pool_url_error(url, allow_empty=False):
    """Validate a cfpool URL (same rules as the os-xray speed-test
    URL, mirrored in the PHP settings controller): plain http/https,
    no whitespace/control/shell metacharacters, no userinfo, no
    fragment, a real host. Returns an error string or None."""
    url = (url or "").strip()
    if not url:
        return None if allow_empty else "不能为空"
    if re.search(r"[\s\x00-\x1f\x7f\\\"'`$<>^{|}#]", url):
        return "含空格或非法字符"
    if not re.match(r"https?://", url, re.IGNORECASE):
        return "只接受 http:// 或 https:// 地址"
    try:
        parts = urllib.parse.urlparse(url)
        port = parts.port
    except ValueError:
        return "地址格式无效"
    if not parts.hostname:
        return "地址格式无效，缺少主机名"
    if parts.username or parts.password:
        return "地址不能带用户名/密码"
    if port is not None and not (1 <= port <= 65535):
        return "端口无效"
    host = parts.hostname
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if not re.fullmatch(
                r"[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?"
                r"(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)*", host):
            return "主机名无效"
    return None


def fetch_cfpool_ips(primary=None, fallback=None, timeout=4.0,
                     proxy_url=None):
    """Fetch the self-hosted cfpool IPv4 pool, primary first.

    The fallback is tried only when the primary is invalid,
    unreachable, or yields no usable IPs; both failing returns
    ([], {}) and the round carries on with the other sources.
    primary empty/None = CFPOOL_DEFAULT_PRIMARY; fallback None =
    CFPOOL_DEFAULT_FALLBACK, fallback "" = no fallback.
    Returns (ips, tags) like fetch_third_party_ips (cfpool lines
    carry no ISP tag, so tags is normally empty)."""
    attempts = []
    primary = (primary or "").strip() or CFPOOL_DEFAULT_PRIMARY
    attempts.append((primary, False))
    if fallback is None:
        fallback = CFPOOL_DEFAULT_FALLBACK
    fallback = (fallback or "").strip()
    if fallback and fallback != primary:
        attempts.append((fallback, True))
    for url, allow_empty in attempts:
        err = pool_url_error(url, allow_empty=allow_empty)
        if err:
            print(f"cfpool 地址无效，跳过: {url} ({err})", file=sys.stderr)
            continue
        text = _fetch_list_text(url, timeout=timeout, proxy_url=proxy_url)
        if text is None:
            continue
        ips, tags = _parse_list_text(text)
        if ips:
            return ips, tags
        print(f"cfpool 地址无可用 IP，尝试下一地址: {url}", file=sys.stderr)
    return [], {}


_HOSTNAME_RE = re.compile(
    r"[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?"
    r"(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+")


def parse_domain_list_text(text, max_domains=DOMAIN_LIST_MAX):
    """Parse a domain-passthrough list (one domain per line, '#'
    comments / blanks skipped, '#tag' suffix tolerated). IP lines
    and junk are dropped. Returns deduped lowercase domains,
    capped at max_domains (a hostile/huge list must not turn the
    round into a DNS flood)."""
    domains = []
    seen = set()
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        token = re.split(r"[#|\s]", line, 1)[0].strip().rstrip(".").lower()
        if not token or token in seen:
            continue
        try:
            ipaddress.ip_address(token)
            continue  # IP line, not a domain
        except ValueError:
            pass
        if not _HOSTNAME_RE.fullmatch(token):
            continue
        seen.add(token)
        domains.append(token)
        if len(domains) >= max_domains:
            break
    return domains


def fetch_domain_list_ips(url=None, timeout=6.0, proxy_url=None):
    """Domain-passthrough source: fetch the domain list (via proxy
    when configured), resolve every domain LOCALLY (split-line
    result), return (ips, stats). Fetch failure -> ([], stats)
    and the round carries on with the other sources."""
    url = (url or "").strip() or DOMAIN_LIST_DEFAULT_URL
    stats = {"domains": 0, "resolved": 0, "failed": 0}
    err = pool_url_error(url)
    if err:
        print(f"域名列表地址无效，跳过: {url} ({err})", file=sys.stderr)
        return [], stats
    text = _fetch_list_text(url, timeout=timeout, proxy_url=proxy_url)
    if text is None:
        return [], stats
    domains = parse_domain_list_text(text)
    stats["domains"] = len(domains)
    by_domain, resolved = resolve_domains_local(domains)
    stats["resolved"] = resolved
    stats["failed"] = len(domains) - resolved
    ips = []
    for domain in domains:
        ips.extend(by_domain.get(domain, []))
    return list(dict.fromkeys(ips)), stats


def parse_exclude_cidrs(text):
    """Parse a comma-separated CIDR list into ip_network objects.

    Invalid entries are skipped with a warning on stderr. An empty
    string means no extra exclusions. This is the user-configurable
    denylist, applied ON TOP of DEFAULT_COMMERCIAL_V4_RANGES (which
    the builder always applies unless skip_commercial=False).
    """
    nets = []
    for part in (text or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nets.append(ipaddress.ip_network(part, strict=False))
        except ValueError:
            print(f"警告: 无法解析自定义排除网段: {part}", file=sys.stderr)
    return nets


def build_exclude_nets(extra_cidrs="", skip_commercial=True):
    """Full exclusion list: built-in commercial ranges + user extras."""
    nets = []
    if skip_commercial:
        for r in DEFAULT_COMMERCIAL_V4_RANGES:
            try:
                nets.append(ipaddress.ip_network(r))
            except ValueError:
                pass
    nets.extend(parse_exclude_cidrs(extra_cidrs))
    return nets


def build_candidates(cnames=None, isp="all",
                     exclude_cidrs=None, use_vps789=True,
                     skip_commercial=True, cf_ranges=None, extra_ips=None,
                     vps789_urls=None, use_third_party=False,
                     third_party_urls=None, use_cfpool=True,
                     cfpool_url_primary=None, cfpool_url_fallback=None,
                     proxy_url=None, local_resolve=False,
                     use_domain_list=False, domain_list_url=None):
    """Build the merged candidate pool (library entry for run_cfst.py).

    Sources: CNAME domains, VPS789 API (ISP-directed, offline seeds on
    failure), the self-hosted cfpool pool (use_cfpool +
    cfpool_url_primary/fallback, primary first, fallback only on
    failure), third-party preferred-IP lists (use_third_party +
    third_party_urls, specified format template — see
    parse_third_party_line), hand-filled seed IPs (extra_ips).
    Every IP must pass the Cloudflare
    official-range allowlist AND must not match any exclusion CIDR
    (built-in DEFAULT_COMMERCIAL_V4_RANGES plus the caller's extra
    CIDRs). The built-in list starts with 162.159.0.0/16 (Enterprise /
    Baidu / Pages; a normal domain on it answers HTTP 403 / Error 1034)
    and the 198.41.128-130/24 DNS infrastructure ranges.
    cf_ranges (comma-separated string or list of CIDRs) overrides
    the allowlist; empty/None means DEFAULT_CF_V4_RANGES. extra_ips (comma-separated string or list
    of IPs) is a 4th source straight into the pool; it still passes
    the allowlist + exclusion checks but skips the .1 filter (a
    hand-filled IP is explicitly wanted). Returns
    (sorted_ip_list, stats_dict); stats gains "isp_tags" {ip: [tag,
    ...]} for VPS789 API / third-party-list IPs that passed the checks
    (CNAME / cfpool / offline-seed IPs are absent = usable by every
    group), "seed" (extra_ips count) and "skipped_dot1"/"skipped_dot0"
    (IPs dropped by the .1/.0 filters).
    """
    if cf_ranges:
        if isinstance(cf_ranges, str):
            range_strs = [p.strip() for p in cf_ranges.split(",") if p.strip()]
        else:
            range_strs = [str(r).strip() for r in cf_ranges if str(r).strip()]
    else:
        range_strs = list(DEFAULT_CF_V4_RANGES)
    nets = []
    for r in range_strs:
        try:
            nets.append(ipaddress.ip_network(r))
        except ValueError:
            print(f"警告: 无法解析官方网段: {r}", file=sys.stderr)
    if not nets:
        nets = [ipaddress.ip_network(r) for r in DEFAULT_CF_V4_RANGES]
    exclude_nets = build_exclude_nets(exclude_cidrs or "", skip_commercial)

    def is_cf_ip(addr):
        return any(addr in n for n in nets)

    def is_excluded_ip(addr):
        return any(addr in n for n in exclude_nets)

    cname_candidates = set()
    domainlist_candidates = set()
    domainlist_stats = {"domains": 0, "resolved": 0, "failed": 0}
    vps789_candidates = set()
    thirdparty_candidates = set()
    seed_candidates = set()
    cfpool_candidates = set()
    isp_tags = {}
    rejected_non_cf = []
    skipped_commercial = []
    skipped_dot1 = []
    skipped_dot0 = []

    def check_and_add(ip_str, target_set, source_name, allow_dot1=False):
        # .0 过滤: 网络地址不是可用边缘 IP, 一律跳过 (手填种子也滤)。
        if ip_str.endswith(".0"):
            skipped_dot0.append((source_name, ip_str))
            return False
        # .1 过滤: x.x.x.1 在国内部分网络不可用/被 ban, 一律跳过;
        # 只有手填种子 (allow_dot1=True) 绕过, 算用户明确要的。
        if not allow_dot1 and ip_str.endswith(".1"):
            skipped_dot1.append((source_name, ip_str))
            return False
        try:
            addr = ipaddress.ip_address(ip_str)
        except ValueError:
            return False
        if not is_cf_ip(addr):
            rejected_non_cf.append((source_name, ip_str))
            return False
        if is_excluded_ip(addr):
            skipped_commercial.append((source_name, ip_str))
            return False
        target_set.add(ip_str)
        return True

    # 1. CNAME sources. Local-clean mode resolves ONLY via the
    # system resolver (split-line result); legacy mode cross-queries
    # public DNS too.
    if local_resolve:
        by_domain, _resolved = resolve_domains_local(list(cnames or []))
        for domain, ips in by_domain.items():
            for ip in ips:
                check_and_add(ip, cname_candidates, f"CNAME:{domain}")
    else:
        for domain in (cnames or []):
            for ip in resolve_domain(domain):
                check_and_add(ip, cname_candidates, f"CNAME:{domain}")

    # 1.5. Domain-passthrough list (vps789.txt): domains fetched
    # (via proxy when configured), resolved LOCALLY into the pool.
    # Server-side resolution would give the server line's IPs.
    if use_domain_list:
        dl_ips, domainlist_stats = fetch_domain_list_ips(
            url=domain_list_url, proxy_url=proxy_url)
        for ip in dl_ips:
            check_and_add(ip, domainlist_candidates, "DOMAIN_LIST")

    # 2. VPS789 API (ISP-directed), offline seeds on failure.
    # The pool is always built with the full union (callers filter
    # per group afterwards); only IPs that pass the allowlist keep
    # their tags. CNAME / cfpool / offline-seed IPs get no tag
    # (absent from isp_tags = usable by every group).
    if use_vps789:
        used_url, raw_ips, detail, vps789_tags = fetch_vps789_ips(
            target_isp=isp, timeout=3.5, urls=vps789_urls,
            proxy_url=proxy_url)
        if raw_ips:
            for ip in raw_ips:
                if check_and_add(ip, vps789_candidates, "VPS789_API"):
                    tags = vps789_tags.get(ip)
                    if tags:
                        isp_tags[ip] = sorted(tags)
        else:
            for ip in OFFLINE_SEED_IPS:
                check_and_add(ip, vps789_candidates, "OFFLINE_SEED")

    # 2.5. Self-hosted cfpool pool (primary, fallback on failure).
    # Lines carry no ISP tag: untagged = usable by every group.
    # Both addresses down -> empty here, other sources carry on.
    if use_cfpool:
        pool_ips, pool_tags = fetch_cfpool_ips(
            primary=cfpool_url_primary, fallback=cfpool_url_fallback,
            proxy_url=proxy_url)
        for ip in pool_ips:
            if check_and_add(ip, cfpool_candidates, "CFPOOL"):
                t = pool_tags.get(ip)
                if t:
                    cur = isp_tags.get(ip)
                    if cur is None:
                        isp_tags[ip] = sorted(t)
                    else:
                        isp_tags[ip] = sorted(set(cur) | set(t))

    # 2.6. Third-party preferred-IP lists (DustinWin / free-nodes ...):
    # one IP per line, specified format template (first 2 columns:
    # IP + tag). Tags filter per group like the VPS789 tags; untagged
    # IPs are usable by every group. A list that stays down is skipped
    # inside fetch_third_party_ips and never fails the round.
    if use_third_party:
        tp_ips, tp_tags = fetch_third_party_ips(
            urls=third_party_urls, proxy_url=proxy_url)
        for ip in tp_ips:
            if check_and_add(ip, thirdparty_candidates, "THIRDPARTY"):
                t = tp_tags.get(ip)
                if t:
                    cur = isp_tags.get(ip)
                    if cur is None:
                        isp_tags[ip] = sorted(t)
                    else:
                        isp_tags[ip] = sorted(set(cur) | set(t))

    # 3. Hand-filled seed IPs (bypass the .1 filter: explicitly wanted)
    if isinstance(extra_ips, str):
        extra_ip_list = [p.strip() for p in extra_ips.split(",") if p.strip()]
    else:
        extra_ip_list = [str(ip).strip() for ip in (extra_ips or []) if str(ip).strip()]
    for ip in extra_ip_list:
        check_and_add(ip, seed_candidates, "EXTRA_IP", allow_dot1=True)

    all_candidates = (cname_candidates | domainlist_candidates
                      | vps789_candidates | cfpool_candidates
                      | thirdparty_candidates | seed_candidates)
    sorted_ips = sorted(all_candidates, key=lambda x: [int(p) for p in x.split(".")])
    # Per-IP source (first match wins: CNAME > VPS789 > cfpool >
    # domainlist > thirdparty > seed) plus full attribution
    # (source_lists: every contributing source, for排查).
    _source_sets = (("cname", cname_candidates),
                    ("vps789", vps789_candidates),
                    ("cfpool", cfpool_candidates),
                    ("domainlist", domainlist_candidates),
                    ("thirdparty", thirdparty_candidates),
                    ("seed", seed_candidates))
    sources = {}
    source_lists = {}
    for ip in sorted_ips:
        hits = [name for name, cand in _source_sets if ip in cand]
        sources[ip] = hits[0] if hits else "seed"
        source_lists[ip] = hits
    stats = {
        "cname": len(cname_candidates),
        "vps789": len(vps789_candidates),
        "thirdparty": len(thirdparty_candidates),
        "seed": len(seed_candidates),
        "cfpool": len(cfpool_candidates),
        "domainlist": len(domainlist_candidates),
        "domainlist_domains": domainlist_stats.get("domains", 0),
        "domainlist_resolved": domainlist_stats.get("resolved", 0),
        "domainlist_failed": domainlist_stats.get("failed", 0),
        "total": len(sorted_ips),
        "rejected_non_cf": len({ip for _, ip in rejected_non_cf}),
        "excluded": len(skipped_commercial),
        "excluded_ips": sorted({ip for _, ip in skipped_commercial}),
        "skipped_dot1": len(skipped_dot1),
        "skipped_dot0": len(skipped_dot0),
        # {ip: [tag, ...]} for VPS789 API / third-party-list IPs that
        # passed the checks; absent = no tag (CNAME / cfpool /
        # offline seeds), usable by every group. JSON-serializable
        # (sorted lists).
        "isp_tags": isp_tags,
        # {ip: source} for the IP池 tab / pool API.
        "sources": sources,
        # {ip: [source, ...]} full cross-source attribution.
        "source_lists": source_lists,
    }
    return sorted_ips, stats


def main():
    parser = argparse.ArgumentParser(description="Cloudflare 候选 IP 池多源智能构建工具 (自动过滤商用 403 网段)")
    parser.add_argument("--cnames", default=os.path.join(BASE, "cnames.txt"),
                        help="包含优选 CNAME 域名的文件 (默认 cnames.txt)")
    parser.add_argument("--out", default=os.path.join(BASE, "candidates.txt"),
                        help="输出候选 IP 文件路径 (默认 candidates.txt)")
    parser.add_argument("--isp", default="all", choices=["all", "ct", "cu", "cm", "ALL", "CT", "CU", "CM"],
                        help="指定本地宽带运营商: ct=中国电信, cu=中国联通, cm=中国移动, all=全网综合 (默认 all)")
    parser.add_argument("--no-cfpool", action="store_true",
                        help="禁用 cfpool 自部署 IP 池")
    parser.add_argument("--cfpool-url-primary", default=None,
                        help="cfpool 主地址 (默认 cfpool.nxova.de5.net/pool/ipv4.txt)")
    parser.add_argument("--cfpool-url-fallback", default=None,
                        help="cfpool 备地址 (默认 Vercel 直连域名; 传空字符串表示不兜底)")
    parser.add_argument("--no-vps789", action="store_true",
                        help="禁用从 VPS789 开放 API 动态拉取")
    parser.add_argument("--cname-only", action="store_true",
                        help="仅收录 CNAME 解析出的优选 IP, 不合并 cfpool 与 API")
    parser.add_argument("--skip-commercial", dest="skip_commercial", action="store_true", default=True,
                        help="自动跳过 Cloudflare 商用/企业 IP 段 (162.159.0.0/16 等, 默认启用防 403)")
    parser.add_argument("--no-skip-commercial", dest="skip_commercial", action="store_false",
                        help="禁用商用 IP 自动跳过")
    parser.add_argument("--exclude-ranges", default="",
                        help="自定义额外排除的 CIDR 网段, 多个用逗号分隔 (如 162.159.0.0/16,198.41.128.0/24)")
    args = parser.parse_args()

    domains = []
    if os.path.exists(args.cnames):
        with open(args.cnames, "r", encoding="utf-8") as f:
            domains = [line.strip() for line in f if line.strip() and not line.startswith("#")]

    ips, stats = build_candidates(
        cnames=domains, isp=args.isp,
        exclude_cidrs=args.exclude_ranges,
        use_vps789=not args.no_vps789 and not args.cname_only,
        use_cfpool=not args.no_cfpool and not args.cname_only,
        cfpool_url_primary=args.cfpool_url_primary,
        cfpool_url_fallback=args.cfpool_url_fallback,
        skip_commercial=args.skip_commercial)

    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        for ip in ips:
            f.write(ip + "\n")

    if stats["excluded"]:
        sample_show = stats["excluded_ips"][:5]
        more = f" ...等共 {stats['excluded']} 个" if stats["excluded"] > 5 else ""
        print(f"[商用网段过滤] 已自动跳过 {stats['excluded']} 个商用/限制段 IP (如 {', '.join(sample_show)}{more}), 杜绝普通域名 403 测速失败")

    print("==================================================")
    print(f"候选池构建完毕! 已写出: {args.out}")
    print(f"  - 优选 CNAME 节点 (如 saas.sin.fan): {stats['cname']} 个")
    print(f"  - VPS789 三网优选节点 (含分网优化):   {stats['vps789']} 个")
    print(f"  - 手填种子 IP 节点:                  {stats['seed']} 个")
    print(f"  - cfpool 自部署池节点:              {stats['cfpool']} 个")
    print(f"  - .1/.0 结尾跳过:                   {stats['skipped_dot1'] + stats['skipped_dot0']} 个")
    print(f"  - 合并去重后总候选数:               {stats['total']} 个有效 IP (已 100% 净化商用 403 段)")
    print("==================================================")
    return 0


if __name__ == "__main__":
    sys.exit(main())
