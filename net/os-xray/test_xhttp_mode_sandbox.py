#!/usr/bin/env python3
"""Sandbox test: xhttp mode survives import -> node fields -> generator.

Run: python3 test_xhttp_mode_sandbox.py
"""
import json
import os
import sys

sys.path.insert(0, os.path.join(
    os.path.dirname(__file__),
    'src/opnsense/scripts/OPNsense/Xray'))
import generate_config as gc  # noqa: E402
import import_nodes as imp  # noqa: E402

UUID = '11111111-2222-3333-4444-555555555555'


def link(mode_qs):
    return (f'vless://{UUID}@cdn.example.com:443?encryption=none'
            f'&security=tls&type=xhttp&sni=node.example.com'
            f'&path=%2Fxh{mode_qs}#test-node')


def gen_xh(node):
    ob = gc.build_outbound_from_fields(node)
    assert ob, node
    return ob['streamSettings']['xhttpSettings']


# 1. import packet-up: structured field + params + generated config
n = imp.parse_link(link('&mode=packet-up'), 'sub1')
assert n['xhttp_mode'] == 'packet-up', n
assert json.loads(n['params'])['streamSettings']['xhttpSettings']['mode'] \
    == 'packet-up'
assert gen_xh(n) == {'path': '/xh', 'mode': 'packet-up'}, gen_xh(n)

# 2. stream-one via xhttp_mode alias
n = imp.parse_link(link('&xhttp_mode=stream-one'), 'sub1')
assert n['xhttp_mode'] == 'stream-one'
assert gen_xh(n)['mode'] == 'stream-one'

# 3. no mode / mode=auto: auto, generated config omits mode
for qs in ('', '&mode=auto'):
    n = imp.parse_link(link(qs), 'sub1')
    assert n['xhttp_mode'] == 'auto', (qs, n)
    assert 'mode' not in gen_xh(n), gen_xh(n)

# 4. illegal mode ignored at import and generation
n = imp.parse_link(link('&mode=bogus'), 'sub1')
assert n['xhttp_mode'] == 'auto'
assert 'mode' not in gen_xh(n)
bad = dict(n, xhttp_mode='bogus')
assert 'mode' not in gen_xh(bad)

# 5. pre-field node (no xhttp_mode key): params fallback recovers mode
n = imp.parse_link(link('&mode=packet-up'), 'sub1')
legacy = {k: v for k, v in n.items() if k != 'xhttp_mode'}
assert gen_xh(legacy)['mode'] == 'packet-up', gen_xh(legacy)

# 6. explicit auto after edit must not resurrect params mode
edited = dict(n, xhttp_mode='auto')
assert 'mode' not in gen_xh(edited), gen_xh(edited)

# 7. structured field wins over stale params
edited = dict(n, xhttp_mode='stream-up')
assert gen_xh(edited)['mode'] == 'stream-up'

# 8. trojan xhttp also carries mode
t = imp.parse_link(
    'trojan://pw@cdn.example.com:443?security=tls&type=xhttp'
    '&sni=node.example.com&path=%2Fxh&mode=stream-one#t', 'sub1')
assert t['xhttp_mode'] == 'stream-one', t
assert gen_xh(t)['mode'] == 'stream-one'

# 9. non-xhttp node unaffected
w = imp.parse_link(
    f'vless://{UUID}@cdn.example.com:443?security=tls&type=ws'
    '&sni=node.example.com&path=%2Fws&host=node.example.com#w', 'sub1')
ob = gc.build_outbound_from_fields(w)
assert 'xhttpSettings' not in ob['streamSettings']

# 10. M1_11_0 backfill: nodes migrated to 1.10.0 got xhttp_mode=auto
# (field default) while params still holds the subscription mode, and
# explicit auto blocks the generator fallback. Mirror the PHP
# migration logic and check the shipped files carry it.
def backfill(node):
    current = (node.get('xhttp_mode') or '').strip().lower()
    if current not in ('', 'auto'):
        return node
    try:
        params = json.loads(node.get('params') or '')
    except Exception:
        return node
    if not isinstance(params, dict):
        return node
    mode = ((params.get('streamSettings') or {}).get('xhttpSettings')
            or {}).get('mode')
    if mode is None:
        mode = (params.get('xhttpSettings') or {}).get('mode')
    if mode is None:
        mode = params.get('mode')
    if isinstance(mode, str) and mode.strip().lower() in (
            'packet-up', 'stream-up', 'stream-one'):
        node = dict(node, xhttp_mode=mode.strip().lower())
    return node


n = imp.parse_link(link('&mode=packet-up'), 'sub1')
migrated = dict(n, xhttp_mode='auto')  # 1.10.0 default fill
assert 'mode' not in gen_xh(migrated)  # the bug: explicit auto
fixed = backfill(migrated)
assert fixed['xhttp_mode'] == 'packet-up'
assert gen_xh(fixed)['mode'] == 'packet-up'
# concrete value never overwritten
assert backfill(dict(n, xhttp_mode='stream-one'))['xhttp_mode'] \
    == 'stream-one'
# empty field also backfills; no/illegal params mode keeps auto
assert backfill(dict(n, xhttp_mode=''))['xhttp_mode'] == 'packet-up'
assert backfill(dict(n, xhttp_mode='auto', params='{}'))['xhttp_mode'] \
    == 'auto'
assert backfill(dict(n, xhttp_mode='auto', params='not json'))[
    'xhttp_mode'] == 'auto'
bad_params = json.dumps(
    {'streamSettings': {'xhttpSettings': {'mode': 'bogus'}}})
assert backfill(dict(n, xhttp_mode='auto', params=bad_params))[
    'xhttp_mode'] == 'auto'

here = os.path.dirname(__file__)
mig = open(os.path.join(
    here, 'src/opnsense/mvc/app/models/OPNsense/Xray/Migrations/'
    'M1_11_0.php')).read()
assert 'namespace OPNsense\\Xray\\Migrations;' in mig
assert 'class M1_11_0 extends BaseModelMigration' in mig
xml = open(os.path.join(
    here, 'src/opnsense/mvc/app/models/OPNsense/Xray/Xray.xml')).read()
assert '<version>1.11.0</version>' in xml

print('xhttp mode sandbox: all 10 sections passed')
