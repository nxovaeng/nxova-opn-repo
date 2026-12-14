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
  3. download speed: cachefly 100mb.test with a Range cap (20 MB) and
     a time cap, falling back to Cloudflare __down (10 MB). Speed is
     bytes / (total - time-to-first-byte), dropping handshake and slow
     start; a timeout with enough partial bytes still yields a usable
     average. Total downloaded bytes per probe are capped (~30 MB).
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
Output: one JSON object. Backward-compatible fields: ok, ip, loc,
  trace_ms (successful egress endpoint ms), speed_mbps, error.
  New fields: partial, delay_ms, delay_source, delay_error,
  ip_source, ip_error, ip_errors, speed_source, speed_bytes,
  speed_error. ok=true when at least one segment succeeded (partial
  = some other segment failed, error then summarizes the failures);
  ok=false only when every segment failed or the temp xray could not
  start. Always exits 0 so the controller can pass it straight through.
"""
import ipaddress
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time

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

# Segment 3: (source, url, range cap or None, timeout seconds).
SPEED_ATTEMPTS = [
    ('cachefly', 'https://cachefly.cachefly.net/100mb.test',
     '0-20971519', 12),
    ('cloudflare', 'https://speed.cloudflare.com/__down?bytes=10000000',
     None, 8),
]
SPEED_MIN_BYTES = 262144      # below this a partial download is noise
SPEED_MIN_WINDOW = 0.5        # seconds after first byte for the ratio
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


def compute_speed_mbps(size_bytes, time_total, time_ttfb, speed_download):
    """Mbps from a (possibly partial) download, or None when unusable.

    Prefers bytes/(total-ttfb) to drop handshake + slow start; falls
    back to curl's speed_download when the post-first-byte window is
    too small to divide by. Tiny downloads are noise, not a speed.
    """
    try:
        size = float(size_bytes)
        total = float(time_total)
        ttfb = float(time_ttfb)
        spd = float(speed_download)
    except (TypeError, ValueError):
        return None
    if size < SPEED_MIN_BYTES:
        return None
    window = total - ttfb
    if window >= SPEED_MIN_WINDOW:
        mbps = size * 8 / window / 1e6
    elif spd > 0:
        mbps = spd * 8 / 1e6
    else:
        return None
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
    """Segment 1: first generate_204 that answers 204 wins."""
    errors = []
    for name, url in DELAY_ENDPOINTS:
        rc, out, err = run_curl(
            ['-sS', '-o', '/dev/null', '-w', '%{http_code} %{time_total}',
             '-A', USER_AGENT, '--proxy', proxy,
             '--max-time', str(DELAY_TIMEOUT), url],
            DELAY_TIMEOUT)
        parts = (out or '').strip().split()
        code = parts[0] if parts else ''
        try:
            ms = round(float(parts[1]) * 1000) if len(parts) > 1 else 0
        except ValueError:
            ms = 0
        if rc == 0 and code == '204':
            return {'delay_ms': ms, 'delay_source': name, 'delay_error': ''}
        if code and code != '000':
            errors.append('%s: HTTP %s' % (name, code))
        else:
            errors.append('%s: %s' % (name, curl_error(rc, err, DELAY_TIMEOUT)))
    return {'delay_ms': None, 'delay_source': '',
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


def probe_speed(proxy):
    """Segment 3: cachefly Range-capped, Cloudflare __down fallback."""
    errors = []
    for name, url, range_cap, timeout in SPEED_ATTEMPTS:
        args = ['-sS', '-o', '/dev/null',
                '-w', '%{http_code} %{time_total} %{time_starttransfer} '
                      '%{size_download} %{speed_download}',
                '-A', USER_AGENT, '--proxy', proxy,
                '--max-time', str(timeout)]
        if range_cap:
            args += ['-r', range_cap]
        args.append(url)
        rc, out, err = run_curl(args, timeout)
        parts = (out or '').strip().split()
        code = parts[0] if parts else ''
        nums = parts[1:5] if len(parts) >= 5 else []
        size = 0
        try:
            size = int(float(nums[2])) if len(nums) > 2 else 0
        except ValueError:
            size = 0
        # An error page's bytes are not a speed, whatever curl counted.
        if code not in ('200', '206'):
            if code and code != '000':
                errors.append('%s: HTTP %s' % (name, code))
            else:
                errors.append('%s: %s' % (name, curl_error(rc, err, timeout)))
            continue
        mbps = compute_speed_mbps(nums[2], nums[0], nums[1], nums[3]) \
            if len(nums) == 4 else None
        if mbps is not None and rc in (0, 28):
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
            'delay_ms': None, 'delay_source': '', 'delay_error': '',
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
        result.update(probe_speed(proxy))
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
