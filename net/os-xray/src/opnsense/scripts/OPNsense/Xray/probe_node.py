#!/usr/local/bin/python3
"""Probe one node as a single egress: 204 delay + egress IP + speed.

A temporary xray config is built with a socks inbound on a loopback port
and that node as the ONLY outbound. Three independent segments share
this one temp config (and one temp xray process, terminated afterwards);
a segment failing never blocks the others, so the result tells apart
"node/tunnel down" from "echo endpoint refused" from "speed endpoint
refused":
  1. delay: GET generate_204 endpoints (gstatic, youtube, cloudflare
     cp) through the node, first HTTP 204 wins. Proves the tunnel +
     TLS + HTTP path works and measures a small-request round trip;
     carries no egress IP and almost no traffic.
  2. egress IP: the user-selected echo endpoint first, then the rest
     in order, each with a short timeout and a browser UA. The final
     HTTP status must be 2xx and the parsed IP must be a valid IPv4 or
     IPv6 address, so an error page (e.g. a 403 HTML body) is reported
     as a failure instead of surfacing as a bogus egress IP. All
     endpoints failing only marks the egress unknown; speed still runs.
  3. download speed: primary URL from general settings
     (speed_test_url_primary, default cachefly 100mb.test), falling
     back to speed_test_url_fallback (default Cloudflare __down;
     empty = no fallback) only when the primary fails or downloads
     too little; a primary success never runs the fallback. Each
     attempt is byte-capped (primary 20 MB, fallback 10 MB) by
     streaming the body and stopping at the cap -- a Range request
     is sent, but the cap holds even when the server ignores Range
     (--max-filesize cannot do this: with a Content-Length it
     rejects the whole transfer instead of truncating it). Speed is
     bytes / (end - first body byte), dropping handshake; a timeout
     with enough partial bytes still yields a usable average.
The temp xray is terminated and the temp dir removed in all cases.
This is an on-demand, single-node probe (no bulk probing, so no
rate-limit concern on the echo/speed endpoints).

Worst-case wall time (dead node, everything timing out):
  start wait 10 + delay 3x4 + egress 5+6x4 + speed 12+8 = ~69 s,
  typically far less (first success short-circuits each segment).
  actions_xray.conf sets no configd timeout override for probe_node.

Usage: probe_node.py '<json node fields>' [endpoint-key]
  endpoint-key: cloudflare (default), ifconfig, ipify, ipsb, ipinfo,
    checkip, icanhazip. It is only the FIRST egress endpoint tried.
  Speed URLs ride in the node JSON as _speed_primary/_speed_fallback
  (from general settings, validated in PHP and again here); absent
  keys mean the built-in defaults. An invalid configured URL is an
  explicit speed-segment error, never silently replaced.
Output: one JSON object. Backward-compatible fields: ok, ip, loc,
  trace_ms (successful egress endpoint ms), speed_mbps, error.
  New fields: partial, delay_ms (warm, connection-reused),
  delay_cold_ms (first request incl. handshake chain), delay_source,
  delay_error,
  ip_source, ip_error, ip_errors, speed_source, speed_bytes,
  speed_error. ok=true when at least one segment succeeded (partial
  = some other segment failed, error then summarizes the failures);
  ok=false only when every segment failed or the temp xray could not
  start. Always exits 0 so the controller can pass it straight through.
"""
import ipaddress
import json
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from generate_config import (  # noqa: E402
    XRAY_ASSET_DIR,
    XRAY_BIN,
    build_outbound_from_fields,
    structured_ready,
)

USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
              'AppleWebKit/537.36 (KHTML, like Gecko) '
              'Chrome/124.0 Safari/537.36')

# Segment 1: generate_204 endpoints, tried in order, first 204 wins.
DELAY_ENDPOINTS = [
    ('gstatic', 'https://www.gstatic.com/generate_204'),
    ('youtube', 'https://www.youtube.com/generate_204'),
    ('cloudflare', 'https://cp.cloudflare.com/generate_204'),
]
DELAY_TIMEOUT = 4

# Segment 2: endpoint key -> (url, parser): 'trace' parses ip=/loc=
# lines, 'plain' takes the body itself as the IP (no loc), 'json'
# parses an ip.sb-style geoip object (ip + country_code as loc).
# Dict order is the fallback order after the user-selected endpoint.
PROBE_ENDPOINTS = {
    'cloudflare': ('https://www.cloudflare.com/cdn-cgi/trace', 'trace'),
    'ifconfig': ('https://ifconfig.me', 'plain'),
    'ipify': ('https://api.ipify.org', 'plain'),
    'ipsb': ('https://api.ip.sb/geoip', 'json'),
    'ipinfo': ('https://ipinfo.io/json', 'json'),
    'checkip': ('https://checkip.amazonaws.com', 'plain'),
    'icanhazip': ('https://icanhazip.com', 'plain'),
}
IP_TIMEOUT_FIRST = 5
IP_TIMEOUT_REST = 4

# Segment 3: primary/fallback speed URLs are configurable in general
# settings; these are the defaults (also the model defaults).
SPEED_DEFAULT_PRIMARY = 'https://cachefly.cachefly.net/100mb.test'
SPEED_DEFAULT_FALLBACK = 'https://speed.cloudflare.com/__down?bytes=10000000'
SPEED_PRIMARY_CAP = 20 * 1024 * 1024
SPEED_PRIMARY_TIMEOUT = 12
SPEED_FALLBACK_CAP = 10 * 1024 * 1024
SPEED_FALLBACK_TIMEOUT = 8
SPEED_MIN_BYTES = 262144      # below this a partial download is noise
SPEED_MIN_WINDOW = 0.1        # seconds after first byte for the ratio
START_TIMEOUT = 10


def find_curl():
    for p in ('/usr/local/bin/curl', '/usr/bin/curl'):
        if os.path.exists(p):
            return p
    return 'curl'


def free_port():
    s = socket.socket()
    try:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]
    finally:
        s.close()


def parse_trace(text):
    """Return (ip, loc) from a cdn-cgi/trace body, '' when absent."""
    ip, loc = '', ''
    for line in (text or '').splitlines():
        if line.startswith('ip='):
            ip = line[3:].strip()
        elif line.startswith('loc='):
            loc = line[4:].strip()
    return ip, loc


def is_ip(s):
    try:
        ipaddress.ip_address((s or '').strip())
        return True
    except ValueError:
        return False


def parse_probe_body(kind, body):
    """Return (ip, loc, error); error is '' on success.

    Every body is validated: an error page (e.g. a 403 HTML body)
    must never surface as an egress IP.
    """
    if kind == 'plain':
        stripped = (body or '').strip()
        token = stripped.split()[0] if stripped else ''
        if not token:
            return '', '', '端点返回为空'
        if not is_ip(token):
            return '', '', '端点返回内容不是 IP'
        return token, '', ''
    if kind == 'json':
        try:
            data = json.loads(body or '')
        except ValueError:
            return '', '', '端点返回内容不是 JSON'
        if not isinstance(data, dict):
            return '', '', '端点返回内容不是 JSON 对象'
        ip = str(data.get('ip') or '')
        loc = str(data.get('country_code') or data.get('country') or '')
        if not ip:
            return '', '', 'JSON 中未找到 ip'
        if not is_ip(ip):
            return '', '', 'JSON 中的 ip 格式无效'
        return ip, loc, ''
    ip, loc = parse_trace(body)
    if not ip:
        return '', '', 'trace 中未找到 ip'
    if not is_ip(ip):
        return '', '', 'trace 中的 ip 格式无效'
    return ip, loc, ''


def endpoint_order(selected):
    """Selected egress endpoint first, then the rest in defined order."""
    keys = list(PROBE_ENDPOINTS)
    if selected in PROBE_ENDPOINTS:
        keys.remove(selected)
        keys.insert(0, selected)
    return keys


def validate_speed_url(url, allow_empty):
    """Error string for a configured speed URL, or None when valid.

    Mirrors SettingsController::speedUrlError. The URL is fetched by
    curl through the node; only plain http/https direct links pass:
    no whitespace/control/shell metacharacters, no userinfo, a real
    host. It is also passed to curl after '--' with --proto pinned,
    so it can never be read as an option or another scheme.
    """
    if not isinstance(url, str):
        return '不是文本地址'
    if url == '':
        return None if allow_empty else '不能为空（填大文件直链 http/https 地址）'
    if re.search(r'[\s\x00-\x1f\x7f\\\\"\'`$<>^{|}#]', url):
        return '含空格或非法字符，只接受不带参数注入风险的 http/https 直链'
    if not re.match(r'^https?://', url, re.I):
        return '只接受 http:// 或 https:// 地址'
    try:
        parts = urlsplit(url)
        host = parts.hostname or ''
        port = parts.port
    except ValueError:
        return '地址格式无效'
    if not host:
        return '地址格式无效，缺少主机名'
    if parts.username or parts.password:
        return '地址不能带用户名/密码'
    if port is not None and not 1 <= port <= 65535:
        return '端口无效'
    if ':' in host:  # IPv6 literal (urlsplit strips the brackets)
        if not is_ip(host):
            return 'IPv6 主机地址无效'
    elif not is_ip(host) and not re.fullmatch(
            r'[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?'
            r'(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)*', host):
        return '主机名无效'
    return None


def speed_attempts(primary, fallback):
    """[(label, url, byte cap, timeout)] in try order.

    Labels name the actual source: the built-in defaults keep their
    familiar names, a custom URL is labelled by role + host so the
    result shows which configured address produced the number.
    """
    def label(role, url, default, default_name):
        if url == default:
            return default_name
        return '%s（%s）' % (role, urlsplit(url).hostname or url)
    attempts = [(label('主地址', primary, SPEED_DEFAULT_PRIMARY, 'cachefly'),
                 primary, SPEED_PRIMARY_CAP, SPEED_PRIMARY_TIMEOUT)]
    if fallback:
        attempts.append(
            (label('备地址', fallback, SPEED_DEFAULT_FALLBACK, 'cloudflare'),
             fallback, SPEED_FALLBACK_CAP, SPEED_FALLBACK_TIMEOUT))
    return attempts


def compute_speed_mbps(size_bytes, window_seconds):
    """Mbps from bytes over the post-first-byte window, or None.

    Tiny downloads and near-zero windows are noise, not a speed.
    """
    try:
        size = float(size_bytes)
        window = float(window_seconds)
    except (TypeError, ValueError):
        return None
    if size < SPEED_MIN_BYTES or window < SPEED_MIN_WINDOW:
        return None
    mbps = size * 8 / window / 1e6
    if mbps <= 0:
        return None
    return round(mbps, 2) if mbps < 10 else round(mbps, 1)


def build_probe_config(nd):
    """Return (config dict, port) or (None, 0) when no outbound builds."""
    ob = None
    if structured_ready(nd):
        ob = build_outbound_from_fields(nd)
    if ob is None:
        try:
            ob = json.loads(nd.get('params') or '{}')
        except Exception:
            ob = None
        if not ob or not ob.get('protocol'):
            return None, 0
    ob['tag'] = 'probe-node'
    port = free_port()
    cfg = {
        'log': {'loglevel': 'warning'},
        'dns': {'servers': ['1.1.1.1']},
        'inbounds': [{
            'tag': 'probe-in',
            'port': port,
            'listen': '127.0.0.1',
            'protocol': 'socks',
            'settings': {'auth': 'noauth', 'udp': True},
        }],
        'outbounds': [ob],
    }
    return cfg, port


def wait_for_port(port, timeout, proc=None):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            return False  # temp xray already exited (bad outbound etc.)
        try:
            s = socket.create_connection(('127.0.0.1', port), timeout=1)
            s.close()
            return True
        except OSError:
            time.sleep(0.2)
    return False


def run_curl(args, timeout):
    """Return (returncode, stdout, stderr); never raises."""
    try:
        r = subprocess.run(
            [find_curl()] + args,
            capture_output=True, text=True, timeout=timeout + 5)
        return r.returncode, r.stdout or '', r.stderr or ''
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode('utf-8', 'replace') if isinstance(e.stdout, bytes) else (e.stdout or '')
        return 28, out, 'curl 执行超时'
    except OSError as e:
        return -1, '', str(e)


def curl_error(rc, stderr, timeout):
    if rc == 28:
        return '超时（%ds）' % timeout
    lines = (stderr or '').strip().splitlines()
    detail = lines[-1].strip() if lines else ''
    # curl -S prefixes "curl: (7) ..." -- keep it, it is diagnostic,
    # but cap the length so one endpoint cannot flood the result.
    return detail[:120] if detail else 'curl 退出码 %d' % rc


def probe_delay(proxy):
    """Segment 1: first generate_204 that answers 204 wins.

    Each endpoint is requested twice in ONE curl invocation so the
    second request reuses the connection (socks + tunnel transport +
    target TLS all stay up). delay_ms is the SECOND request's total:
    one HTTP round trip through the node. The first (cold) request
    pays the whole handshake chain -- measured on cloudopn through a
    ws node: appconnect alone ~500 ms, cold total ~620 ms, reused
    request ~130 ms -- so reporting the cold number as "delay"
    mostly reports handshake RTT count, not latency (a ~500 ms-RTT
    node reads ~2000 ms). delay_cold_ms keeps the cold number for
    diagnosis. If the second request fails but the first answered
    204, the cold number is reported (delay_ms == delay_cold_ms).
    """
    errors = []
    for name, url in DELAY_ENDPOINTS:
        rc, out, err = run_curl(
            ['-sS', '-o', '/dev/null', '-w', '%{http_code} %{time_total}\n',
             '-o', '/dev/null', '-w', '%{http_code} %{time_total}\n',
             '-A', USER_AGENT, '--proxy', proxy,
             '--max-time', str(DELAY_TIMEOUT), url, url],
            DELAY_TIMEOUT)
        attempts = []
        for line in (out or '').strip().splitlines():
            parts = line.strip().split()
            if len(parts) != 2:
                continue
            try:
                attempts.append((parts[0], round(float(parts[1]) * 1000)))
            except ValueError:
                continue
        if attempts and attempts[0][0] == '204':
            cold_ms = attempts[0][1]
            warm_ms = attempts[1][1] if len(attempts) > 1 \
                and attempts[1][0] == '204' else cold_ms
            return {'delay_ms': warm_ms, 'delay_cold_ms': cold_ms,
                    'delay_source': name, 'delay_error': ''}
        code = attempts[0][0] if attempts else ''
        if code and code != '000':
            errors.append('%s: HTTP %s' % (name, code))
        else:
            errors.append('%s: %s' % (name, curl_error(rc, err, DELAY_TIMEOUT)))
    return {'delay_ms': None, 'delay_cold_ms': None, 'delay_source': '',
            'delay_error': '; '.join(errors)}


def probe_egress(proxy, selected):
    """Segment 2: selected echo endpoint first, then fallbacks."""
    errors = []
    for idx, key in enumerate(endpoint_order(selected)):
        url, kind = PROBE_ENDPOINTS[key]
        timeout = IP_TIMEOUT_FIRST if idx == 0 else IP_TIMEOUT_REST
        rc, out, err = run_curl(
            ['-sS', '-L', '--max-filesize', '65536',
             '-w', '\n%{http_code} %{time_total}',
             '-A', USER_AGENT, '--proxy', proxy,
             '--max-time', str(timeout), url],
            timeout)
        body, _, last = (out or '').rpartition('\n')
        parts = (last or '').strip().split()
        code = parts[0] if parts else ''
        try:
            ms = round(float(parts[1]) * 1000) if len(parts) > 1 else 0
        except ValueError:
            ms = 0
        if rc != 0:
            errors.append('%s: %s' % (key, curl_error(rc, err, timeout)))
            continue
        if not code.startswith('2'):
            errors.append('%s: HTTP %s' % (key, code or '?'))
            continue
        ip, loc, parse_err = parse_probe_body(kind, body)
        if parse_err:
            errors.append('%s: %s' % (key, parse_err))
            continue
        return {'ip': ip, 'loc': loc, 'trace_ms': ms, 'ip_source': key,
                'ip_error': '', 'ip_errors': errors}
    return {'ip': '', 'loc': '', 'trace_ms': 0, 'ip_source': '',
            'ip_error': '; '.join(errors), 'ip_errors': errors}


def download_capped(proxy, url, cap, timeout):
    """Stream a download through the proxy, hard-capped at cap bytes.

    Sends a Range request for the first cap bytes, but enforces the
    cap while reading, so a server that ignores Range (200 + full
    file) is cut off at the cap instead of downloading unbounded
    until the time cap. Returns (http_code, size, window, rc, err);
    window is first-body-byte to end, the speed denominator.
    """
    hdr = tempfile.NamedTemporaryFile(prefix='xray-probe-hdr-',
                                      delete=False)
    hdr_path = hdr.name
    hdr.close()
    args = ['-sS', '-L', '--proto', '=http,https',
            '--proto-redir', '=http,https',
            '-D', hdr_path, '-r', '0-%d' % (cap - 1),
            '-A', USER_AGENT, '--proxy', proxy,
            '--max-time', str(timeout), '--', url]
    size = 0
    first_at = None
    end_at = None
    rc = -1
    err = ''
    proc = None
    try:
        proc = subprocess.Popen([find_curl()] + args,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        fd = proc.stdout.fileno()
        deadline = time.monotonic() + timeout + 5
        while size < cap:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            ready, _, _ = select.select([fd], [], [], min(remaining, 1.0))
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break  # EOF
            now = time.monotonic()
            if first_at is None:
                first_at = now
            size += len(chunk)
            end_at = now
            if size >= cap:
                size = cap
                break
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        rc = proc.returncode
        err = proc.stderr.read().decode('utf-8', 'replace')
    except OSError as e:
        err = str(e)
    finally:
        code = ''
        try:
            with open(hdr_path, 'rb') as f:
                heads = f.read().decode('utf-8', 'replace')
            codes = re.findall(r'^HTTP/\S+ (\d{3})', heads, re.M)
            if codes:
                code = codes[-1]  # after redirects, the final response
        except OSError:
            pass
        try:
            os.unlink(hdr_path)
        except OSError:
            pass
    window = (end_at - first_at) if (first_at is not None
                                     and end_at is not None) else 0
    # A single-chunk download has end == first; give it the time from
    # process start is not known here, so window stays 0 and the
    # min-window guard rejects it unless more chunks arrived.
    return code, size, window, rc, err


def probe_speed(proxy, primary, fallback):
    """Segment 3: configured primary, fallback only on failure."""
    err = validate_speed_url(primary, False)
    if err:
        return {'speed_mbps': None, 'speed_source': '', 'speed_bytes': 0,
                'speed_error': '测速主地址配置非法：%s（在设置页修正）' % err}
    err = validate_speed_url(fallback, True)
    if err:
        return {'speed_mbps': None, 'speed_source': '', 'speed_bytes': 0,
                'speed_error': '测速备地址配置非法：%s（在设置页修正）' % err}
    errors = []
    for name, url, cap, timeout in speed_attempts(primary, fallback):
        code, size, window, rc, err = download_capped(proxy, url, cap,
                                                      timeout)
        # An error page's bytes are not a speed, whatever was counted.
        if code not in ('200', '206'):
            if code and code != '000':
                errors.append('%s: HTTP %s' % (name, code))
            else:
                errors.append('%s: %s' % (name, curl_error(rc, err, timeout)))
            continue
        mbps = compute_speed_mbps(size, window)
        if mbps is not None:
            return {'speed_mbps': mbps, 'speed_source': name,
                    'speed_bytes': size, 'speed_error': ''}
        if size > 0:
            errors.append('%s: 仅下载 %d 字节，不足以测速' % (name, size))
        else:
            errors.append('%s: %s' % (name, curl_error(rc, err, timeout)))
    return {'speed_mbps': None, 'speed_source': '', 'speed_bytes': 0,
            'speed_error': '; '.join(errors)}


def empty_result(error):
    # Segment errors stay empty: the failure is before all segments
    # (outbound build / temp xray start), error carries it once.
    return {'ok': False, 'partial': False, 'ip': '', 'loc': '',
            'trace_ms': 0, 'speed_mbps': None, 'error': error,
            'delay_ms': None, 'delay_cold_ms': None, 'delay_source': '',
            'delay_error': '',
            'ip_source': '', 'ip_error': '', 'ip_errors': [],
            'speed_source': '', 'speed_bytes': 0, 'speed_error': ''}


def main():
    try:
        nd = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
    except Exception:
        nd = {}
    selected = sys.argv[2] if len(sys.argv) > 2 else 'cloudflare'
    if selected not in PROBE_ENDPOINTS:
        selected = 'cloudflare'
    speed_primary = nd.pop('_speed_primary', SPEED_DEFAULT_PRIMARY)
    speed_fallback = nd.pop('_speed_fallback', SPEED_DEFAULT_FALLBACK)
    cfg, port = build_probe_config(nd)
    if cfg is None:
        print(json.dumps(empty_result('节点出站构建失败')))
        return
    tmpdir = tempfile.mkdtemp(prefix='xray-probe-')
    proc = None
    try:
        cfg_path = os.path.join(tmpdir, 'config.json')
        with open(cfg_path, 'w') as f:
            json.dump(cfg, f)
        err_path = os.path.join(tmpdir, 'xray.err')
        env = dict(os.environ)
        env['XRAY_LOCATION_ASSET'] = XRAY_ASSET_DIR
        with open(err_path, 'wb') as errf:
            proc = subprocess.Popen(
                [XRAY_BIN, 'run', '-c', cfg_path],
                stdout=errf, stderr=subprocess.STDOUT, env=env)
        proxy = 'socks5h://127.0.0.1:%d' % port
        if not wait_for_port(port, START_TIMEOUT, proc):
            tail = ''
            try:
                with open(err_path, 'rb') as f:
                    tail = f.read().decode('utf-8', 'replace')[-200:].strip()
            except OSError:
                pass
            print(json.dumps(empty_result(
                '临时 xray 未能启动' + ('：' + tail if tail else ''))))
            return
        result = {}
        result.update(probe_delay(proxy))
        result.update(probe_egress(proxy, selected))
        result.update(probe_speed(proxy, speed_primary, speed_fallback))
        failures = []
        if result['delay_ms'] is None:
            failures.append('204 延迟失败（%s）' % result['delay_error'])
        if not result['ip']:
            failures.append('出口 IP 未测到（%s）' % result['ip_error'])
        if result['speed_mbps'] is None:
            failures.append('测速失败（%s）' % result['speed_error'])
        result['ok'] = len(failures) < 3
        result['partial'] = result['ok'] and bool(failures)
        result['error'] = '；'.join(failures)
        print(json.dumps(result))
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        print(json.dumps(empty_result(f'探针异常：{e}')))
