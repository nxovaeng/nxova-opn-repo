#!/usr/bin/env python3
"""Sandbox test: unapplied-changes check (--check).

The runtime config is a generated copy; saving a model change does
not touch it until Apply. check_unapplied() compares the config the
saved model (read from config.xml, not the Apply-time model.json)
would generate against the live config.json, semantically.

Run: python3 test_unapplied_check_sandbox.py
"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(
    os.path.dirname(__file__),
    'src/opnsense/scripts/OPNsense/Xray'))
import generate_config as gc  # noqa: E402

UUID = '11111111-2222-3333-4444-555555555555'
NODE_UUID = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'


def config_xml(address='a.example.com', active=NODE_UUID):
    return f'''<?xml version="1.0"?>
<opnsense>
  <OPNsense>
    <xray version="1.11.0">
      <general>
        <enabled>1</enabled>
        <active_node>{active}</active_node>
      </general>
      <nodes>
        <node uuid="{NODE_UUID}">
          <enabled>1</enabled>
          <tag>test-node</tag>
          <protocol>vless</protocol>
          <address>{address}</address>
          <port>443</port>
          <user_id>{UUID}</user_id>
          <transport>tcp</transport>
          <security>tls</security>
          <sni>{address}</sni>
          <password/>
          <host/>
        </node>
      </nodes>
    </xray>
  </OPNsense>
</opnsense>
'''


tmp = tempfile.mkdtemp(prefix='xray-check-test-')
xml_path = os.path.join(tmp, 'config.xml')
live_path = os.path.join(tmp, 'config.json')
cache_path = os.path.join(tmp, 'cache.json')


def write(path, text):
    with open(path, 'w') as f:
        f.write(text)


def check():
    return gc.check_unapplied(xml_path, live_path, cache_path)


# live config = what the current model generates ("applied" state)
write(xml_path, config_xml())
model = gc.load_model_from_config_xml(open(xml_path, 'rb').read())
live = gc.build_config(model)
write(live_path, json.dumps(live, indent=2))

# 1. consistent: no banner
r = check()
assert r['status'] == 'ok', r

# 2. key order / whitespace / comments in live config: still ok
reordered = dict(reversed(list(live.items())))
write(live_path, '// hand note\n' + json.dumps(reordered) + '\n/* tail */')
r = check()
assert r['status'] == 'ok', r

# 3. saved address change, not applied: banner
write(xml_path, config_xml(address='b.example.com'))
r = check()
assert r['status'] == 'unapplied', r

# 4. apply (live regenerated from the new model): banner clears
model = gc.load_model_from_config_xml(open(xml_path, 'rb').read())
write(live_path, json.dumps(gc.build_config(model), indent=2))
r = check()
assert r['status'] == 'ok', r

# 5. build failure (dangling active node): error, never unapplied
write(xml_path, config_xml(active='deadbeef-0000-0000-0000-000000000000'))
r = check()
assert r['status'] == 'error', r
assert 'active node' in r['error'], r

# 6. missing live config: unapplied (nothing generated is running)
write(xml_path, config_xml())
os.remove(live_path)
r = check()
assert r['status'] == 'unapplied', r

# 7. unparseable live config: unapplied, not a crash
write(live_path, '{not json')
r = check()
assert r['status'] == 'unapplied', r

# 8. cache: same inputs hit the cache file; changed input re-checks
write(live_path, json.dumps(live, indent=2))
r1 = check()
assert r1['status'] == 'ok', r1
assert os.path.exists(cache_path)
cached = json.load(open(cache_path))
assert cached['result'] == r1, cached
write(xml_path, config_xml(address='c.example.com'))
r2 = check()
assert r2['status'] == 'unapplied', r2

# 9. xml conversion mirrors the template dump: empty leaves omitted,
#    @uuid kept, repeated tags become lists
model = gc.load_model_from_config_xml(config_xml().encode())
node = model['nodes']['node']
assert node['@uuid'] == NODE_UUID, node
assert 'password' not in node and 'host' not in node, node
assert node['address'] == 'a.example.com', node

# 10. comment stripper respects strings
assert json.loads(gc._strip_json_comments(
    '{"a": "http://x", /* c */ "b": 1} // tail')) == {
        'a': 'http://x', 'b': 1}

print('all unapplied-check tests passed')
