#!/usr/bin/env python3
"""Sandbox tests: local clean MVP (1.9.0) — proxy fetch with
direct fallback, domain-passthrough list locally resolved,
local-only CNAME resolution, source attribution, TCPing params,
1034 prescreen. No external network: local fake socks5 + http
servers on loopback, monkeypatched DNS/fetchers.
Run from the plugin dir (net/os-cfst)."""
import http.server
import os
import socket
import struct
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "src", "opnsense", "scripts", "OPNsense", "Cfst")
sys.path.insert(0, SCRIPTS)
os.chdir(SCRIPTS)

import resolve_candidates as rc
import run_cfst

# ---------- 1. proxy URL validation ----------
for bad in ("ftp://127.0.0.1:1080", "socks5://127.0.0.1",
            "socks5://user:pw@127.0.0.1:1080",
            "socks5://127.0.0.1:1080/path", "127.0.0.1:1080", ""):
    assert rc.proxy_url_error(bad), bad
assert rc.proxy_url_error("", allow_empty=True) is None
assert rc.proxy_url_error("socks5://127.0.0.1:10808") is None
assert rc.proxy_url_error("http://127.0.0.1:8080") is None
print("1 proxy URL validation OK")

# ---------- 2. domain list parsing ----------
text = """# header
BestJP.Example.com
bestjp.example.com
saas.sin.fan #tag
104.16.1.2
not a domain!!
singlelabel
ok-domain.example.org.
"""
doms = rc.parse_domain_list_text(text)
assert doms == ["bestjp.example.com", "saas.sin.fan",
                "ok-domain.example.org"], doms
many = "\n".join(f"d{i}.example.com" for i in range(600))
assert len(rc.parse_domain_list_text(many)) == rc.DOMAIN_LIST_MAX
print("2 domain list parse OK")

# ---------- 3. local resolution (system resolver only) ----------
real_getaddrinfo = socket.getaddrinfo
fake_dns = {
    "a.example.com": ["104.16.10.10", "172.64.229.7"],
    "b.example.com": ["104.17.10.10"],
}
def fake_getaddrinfo(host, port, proto=0, *a, **kw):
    ips = fake_dns.get(host)
    if not ips:
        raise socket.gaierror("nxdomain")
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
            for ip in ips]
rc.socket.getaddrinfo = fake_getaddrinfo
try:
    assert rc.resolve_domain_local("a.example.com") == {
        "104.16.10.10", "172.64.229.7"}
    by_domain, resolved = rc.resolve_domains_local(
        ["a.example.com", "b.example.com", "dead.example.com"])
    assert resolved == 2 and by_domain["dead.example.com"] == []
finally:
    rc.socket.getaddrinfo = real_getaddrinfo
print("3 local resolve OK")

# ---------- 4. socks5 fetch + direct fallback ----------
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"104.16.20.20\n104.17.20.20\n"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass

httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
http_port = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()

# minimal socks5 server: no-auth, CONNECT domain -> 127.0.0.1:http_port
socks_srv = socket.socket()
socks_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
socks_srv.bind(("127.0.0.1", 0))
socks_srv.listen(5)
socks_port = socks_srv.getsockname()[1]
socks_hits = []

def socks_loop():
    while True:
        try:
            conn, _ = socks_srv.accept()
        except OSError:
            return
        def handle(c=conn):
            try:
                c.recv(3)                      # greeting
                c.sendall(b"\x05\x00")
                head = c.recv(4)               # CONNECT head
                atyp = head[3]
                if atyp == 3:
                    ln = c.recv(1)[0]
                    host = c.recv(ln).decode()
                else:
                    host = socket.inet_ntoa(c.recv(4))
                port = struct.unpack(">H", c.recv(2))[0]
                socks_hits.append((host, port))
                upstream = socket.create_connection(
                    ("127.0.0.1", http_port), timeout=5)
                c.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
                def pump(a, b):
                    try:
                        while True:
                            data = a.recv(65536)
                            if not data:
                                break
                            b.sendall(data)
                    except OSError:
                        pass
                    finally:
                        try:
                            b.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass
                threading.Thread(target=pump, args=(c, upstream),
                                 daemon=True).start()
                pump(upstream, c)
            except OSError:
                pass
            finally:
                c.close()
        threading.Thread(target=handle, daemon=True).start()

threading.Thread(target=socks_loop, daemon=True).start()

url = f"http://list.example.test:{http_port}/pool.txt"
text, via = rc.fetch_url_text(
    url, timeout=5, proxy_url=f"socks5://127.0.0.1:{socks_port}")
assert via == "proxy" and "104.16.20.20" in text, (via, text)
assert socks_hits and socks_hits[0][0] == "list.example.test", socks_hits

# dead proxy -> direct fallback (127.0.0.1 URL reachable direct)
direct_url = f"http://127.0.0.1:{http_port}/pool.txt"
text, via = rc.fetch_url_text(
    direct_url, timeout=5, proxy_url="socks5://127.0.0.1:1")
assert via == "direct" and "104.17.20.20" in text, (via, text)
print("4 socks5 fetch + fallback OK")

# ---------- 5. build_candidates: domain list + attribution ----------
rc.socket.getaddrinfo = fake_getaddrinfo
orig_fetch_domain = rc.fetch_domain_list_ips
orig_fetch_cfpool = rc.fetch_cfpool_ips
try:
    rc.fetch_domain_list_ips = lambda url=None, timeout=6.0, proxy_url=None: (
        ["104.16.10.10", "104.18.30.30", "8.8.8.8"],
        {"domains": 3, "resolved": 2, "failed": 1})
    rc.fetch_cfpool_ips = lambda primary=None, fallback=None, timeout=4.0, proxy_url=None: (
        ["104.16.10.10"], {})
    ips, stats = rc.build_candidates(
        cnames=["a.example.com"], use_vps789=False, use_cfpool=True,
        local_resolve=True, use_domain_list=True)
    assert stats["domainlist"] == 2, stats          # 8.8.8.8 whitelist-out
    assert stats["domainlist_domains"] == 3
    assert stats["domainlist_resolved"] == 2
    assert stats["rejected_non_cf"] >= 1
    # attribution: shared IP lists every contributing source
    assert stats["source_lists"]["104.16.10.10"] == [
        "cname", "cfpool", "domainlist"], stats["source_lists"]
    assert stats["sources"]["104.18.30.30"] == "domainlist"
finally:
    rc.socket.getaddrinfo = real_getaddrinfo
    rc.fetch_domain_list_ips = orig_fetch_domain
    rc.fetch_cfpool_ips = orig_fetch_cfpool
print("5 build_candidates domain list + attribution OK")

# ---------- 6. TCPing params + 1034 prescreen ----------
assert run_cfst.effective_tcping_params({}, True) == (20, 2)
assert run_cfst.effective_tcping_params(
    {"tcping_concurrency": 6}, True) == (20, 2)
assert run_cfst.effective_tcping_params(
    {"tcping_concurrency": 50}, True) == (30, 2)
assert run_cfst.effective_tcping_params(
    {"tcping_concurrency": 6}, False) == (6, 4)
rows = [{"ip": "104.16.1.10"}, {"ip": "104.16.1.11"},
        {"ip": "104.16.1.12"}]
results = {
    "104.16.1.10": {"colo": "NRT", "reason": ""},
    "104.16.1.11": {"colo": "", "reason": "error_1034"},
    "104.16.1.12": {"colo": "", "reason": "timeout"},
}
kept, dropped = run_cfst.drop_1034_rows(rows, results)
assert dropped == 1 and [r["ip"] for r in kept] == [
    "104.16.1.10", "104.16.1.12"]
print("6 tcping params + 1034 prescreen OK")

# ---------- 7. model/template/form wiring ----------
model = open(os.path.join(
    HERE, "src/opnsense/mvc/app/models/OPNsense/Cfst/Cfst.xml")).read()
assert "<version>1.11.0</version>" in model
for field in ("local_clean_enabled", "fetch_proxy_url",
              "use_domain_list", "domain_list_url"):
    assert f"<{field} " in model or f"<{field}>" in model, field
assert os.path.exists(os.path.join(
    HERE, "src/opnsense/mvc/app/models/OPNsense/Cfst/Migrations/M1_9_0.php"))
tmpl = open(os.path.join(
    HERE, "src/opnsense/service/templates/OPNsense/Cfst/config.json")).read()
for key in ("local_clean_enabled", "fetch_proxy_url",
            "use_domain_list", "domain_list_url"):
    assert f'"{key}"' in tmpl, key
form = open(os.path.join(
    HERE, "src/opnsense/mvc/app/controllers/OPNsense/Cfst/forms/pool.xml")).read()
for field in ("local_clean_enabled", "fetch_proxy_url",
              "use_domain_list", "domain_list_url"):
    assert f"cfst.probe.{field}" in form, field
print("7 wiring OK")

httpd.shutdown()
socks_srv.close()
print("ALL OK")
