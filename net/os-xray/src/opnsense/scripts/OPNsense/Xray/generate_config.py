#!/usr/local/bin/python3
"""
generate_config.py - build /usr/local/etc/xray-os/config.json from the model.

Usage: generate_config.py [--preview|--check]
  Reads /usr/local/etc/xray-os/model.json (dumped by the OPNsense template).
  --preview: print config JSON to stdout instead of writing + testing.
  --check: print one JSON object {"status": "ok"|"unapplied"|"error", ...}
    comparing the config the CURRENT saved model would generate against
    the live config.json, semantically (key order / comments ignored).
    The model is read straight from /conf/config.xml, NOT model.json:
    model.json is only re-dumped by the template reload inside Apply,
    so after a save it still holds the previous model and a check
    against it could never see the unapplied change. A build failure
    reports status "error" (the page shows it on the validation
    banner), never "unapplied". Read-only: writes nothing but a
    result cache in /var/run keyed by the input files' hashes.
  Otherwise: write config.json, run `xray -test -c`, exit 0 on success.

Write discipline (P0-1/P0-2):
  - The write path takes a flock on /var/run/xray-os-gen.lock so two
    concurrent Applies (or Apply vs subscription refresh) cannot interleave.
  - Config is written to tmp_<6 random chars>_config.json, fsynced,
    validated with `xray -test -c <tmp>`, and only then atomically
    renamed over config.json. (The temp name keeps a .json suffix
    because xray sniffs the config format from the extension;
    config.json.tmp failed every test with 'Failed to get format'.) A failed test leaves the previous good config.json
    untouched (the old code wrote first and tested after, so a failed
    test left a broken config.json that killed the next service start).
  - Test/build failures persist to last_validation_error (shown as a
    banner on the settings page); success clears it.

Fail-closed (P0-3): an active_node uuid that no longer resolves to a
node is a hard build error, never a silent fallback to freedom/direct.
Likewise a routing rule whose outbound_tag resolves to no generated
outbound (deleted/disabled node) is a hard build error naming the tag.

Node groups (model 1.8.0): a group is an xray balancer over COPIES of
its member outbounds (tag __grp_<groupuuid>_<nodeuuid>, balancer tag
__balancer_<groupuuid>, selector = the __grp_<groupuuid>_ prefix), so
the original node outbounds stay usable by direct rules / the active
node and one node can join several groups without selector bleed.
Rules and general.default_outbound reference a group as
'group:<uuid>' and emit balancerTag. An empty rule outbound_tag
keeps its historical meaning (the active node, proxy-default);
only when general.default_outbound is itself a group does an empty
rule follow that default group's balancer -- default direct/block
must not silently reroute pre-existing empty rules. Observatory (connectivity/latency
probing only, no bandwidth measurement) is emitted only when at
least one group is generated. Referenced-but-broken groups (missing,
disabled, no buildable member, dangling member/fallback, empty
fallback with no active node) are hard build errors naming the
group; an unreferenced effectively-empty group is a draft and is
skipped silently. leastLoad is deliberately not offered (needs
burstObservatory + settings, judges stability, not bandwidth).

Fixed infrastructure inbounds (always present):
  tun2socks-in  127.0.0.1:10808  socks (udp, sniffing http/tls/quic,
                                  destOverride replaces the target)
  mosdns-in     127.0.0.1:10853  dokodemo-door -> 1.1.1.1:53
  api           127.0.0.1:10085  dokodemo-door (xray stats/handler API, loopback only)
"""
import sys
import os
import copy
import hashlib
import json
import ipaddress
import secrets
import subprocess
import fcntl
import xml.etree.ElementTree as ET

CONF_DIR = '/usr/local/etc/xray-os'
MODEL_JSON = os.path.join(CONF_DIR, 'model.json')
CONFIG_JSON = os.path.join(CONF_DIR, 'config.json')
CONFIG_XML = '/conf/config.xml'
VALIDATION_ERROR = os.path.join(CONF_DIR, 'last_validation_error')
LOCK_FILE = '/var/run/xray-os-gen.lock'
CHECK_CACHE = '/var/run/xray-os-check-cache.json'
XRAY_BIN = '/usr/local/bin/xray-os'
XRAY_ASSET_DIR = '/usr/local/share/xray-os'
API_PORT = 10085

# Node groups (model 1.8.0). References are 'group:<uuid>' in
# general.default_outbound and rules' outbound_tag; a group's
# fallback is '', 'direct', 'block', or 'node:<uuid>'.
GROUP_REF_PREFIX = 'group:'
NODE_REF_PREFIX = 'node:'
# Internal outbound/balancer tags. User node tags must not fall under
# these prefixes (checked when any group is generated): the balancer
# selector is a tag PREFIX match, so a user outbound named
# __grp_<groupuuid>_anything would be silently adopted into that
# group's balancer, and __balancer_* would shadow balancer tags.
INTERNAL_GROUP_PREFIX = '__grp_'
INTERNAL_BALANCER_PREFIX = '__balancer_'
INTERNAL_TAG_PREFIXES = (INTERNAL_GROUP_PREFIX, INTERNAL_BALANCER_PREFIX)
BALANCER_STRATEGIES = ('roundRobin', 'random', 'leastPing')
# probe_interval option value -> seconds (for picking the shortest
# interval across generated groups; the string itself is emitted).
PROBE_INTERVALS = {'30s': 30, '1m': 60, '2m': 120, '5m': 300, '10m': 600}
# observatory_probe_url option key -> generate_204 URL. Same endpoints
# probe_node.py's delay segment uses, plus google.
OBSERVATORY_PROBE_URLS = {
    'gstatic': 'https://www.gstatic.com/generate_204',
    'google': 'https://www.google.com/generate_204',
    'youtube': 'https://www.youtube.com/generate_204',
    'cloudflare': 'https://cp.cloudflare.com/generate_204',
}


def load_model():
    with open(MODEL_JSON) as f:
        return json.load(f)


def iter_items(section):
    """Normalize an ArrayField section from the template dump.

    The OPNsense template engine dumps config.xml to a dict where a
    repeating tag is: missing when 0 items, a single dict (carrying
    @uuid) when 1 item, a list of dicts (each carrying @uuid) when 2+
    items. It NEVER produces a uuid-keyed dict, which is what the old
    code assumed: .items() on a list crashes, and on a single dict it
    iterates field names. Returns [(uuid, fields), ...] in document
    order. (The core's own helpers.toList exists for exactly this
    shape variance; model.json is a raw dump without it.)
    """
    if section is None:
        return []
    if isinstance(section, dict):
        return [(section.get('@uuid') or 'single', section)]
    if isinstance(section, list):
        out = []
        for i, item in enumerate(section):
            if isinstance(item, dict):
                out.append((item.get('@uuid') or f'item-{i}', item))
        return out
    return []


def sniffing_obj(route_only=True):
    # object form (never the bool!) - see sniffing bool bug in old controller
    #
    # route_only=False only for tun2socks-in: that inbound receives
    # bare IPs (tun2socks has no domain to pass), so with routeOnly
    # the sniffed domain picks the route but the destination stays
    # the literal IP. A single-stack node (v4-only Google VPS, or
    # v6-only) then cannot dial an opposite-family target and the
    # connection hangs, even though the same node works by domain.
    # Replacing the target with the sniffed domain lets the server
    # resolve in its own stack. User inbounds keep routeOnly=True:
    # their clients pass domains already, and IP rules still match.
    # Private-IP / port-53 system rules are unaffected either way:
    # such connections carry no sniffable domain, so the target
    # stays the literal IP and the ip/port matchers still fire.
    return {
        'enabled': True,
        'destOverride': ['http', 'tls', 'quic'],
        'routeOnly': route_only,
    }


def build_inbounds(model):
    inbounds = [
        {
            'tag': 'tun2socks-in',
            'protocol': 'socks',
            'listen': '127.0.0.1',
            'port': 10808,
            'settings': {'auth': 'noauth', 'udp': True},
            'sniffing': sniffing_obj(route_only=False),
        },
        {
            'tag': 'mosdns-in',
            'protocol': 'dokodemo-door',
            'listen': '127.0.0.1',
            'port': 10853,
            'settings': {'address': '1.1.1.1', 'port': 53, 'network': 'tcp,udp'},
        },
        {
            # xray stats/handler API entry (P0-6). Loopback only; the
            # routing section's first rule sends inboundTag "api" to the
            # api service. No pf change needed: local traffic never hits
            # LAN ingress rules.
            'tag': 'api',
            'protocol': 'dokodemo-door',
            'listen': '127.0.0.1',
            'port': API_PORT,
            'settings': {'address': '127.0.0.1'},
        },
    ]
    for _uuid, ib in iter_items((model.get('inbounds') or {}).get('inbound')):
        if ib.get('enabled') != '1':
            continue
        entry = {
            'tag': ib.get('tag') or f'in-{ib.get("port")}x',
            'protocol': ib.get('protocol') or 'socks',
            'listen': ib.get('listen') or '127.0.0.1',
            'port': int(ib.get('port') or 0),
            'settings': {'udp': True},
            'sniffing': sniffing_obj() if ib.get('sniffing') == '1' else {'enabled': False},
        }
        if ib.get('username'):
            entry['settings'] = {
                'auth': 'password',
                'accounts': [{'user': ib['username'], 'pass': ib.get('password', '')}],
                'udp': True,
            }
        else:
            entry['settings']['auth'] = 'noauth'
        inbounds.append(entry)
    return inbounds


def build_stream(nd):
    """xray streamSettings from the node's structured stream fields."""
    net = (nd.get('network') or 'tcp').lower()
    sec = (nd.get('security') or 'none').lower()
    sni = nd.get('sni') or ''
    path = nd.get('path') or ''
    host = nd.get('host') or ''
    ss = {'network': net}
    if net == 'ws':
        ws = {'path': path or '/'}
        if host:
            ws['headers'] = {'Host': host}
        ss['wsSettings'] = ws
    elif net == 'xhttp':
        xh = {'path': path or '/'}
        if host:
            xh['host'] = host
        # mode: structured field wins; nodes imported before the field
        # existed have no xhttp_mode key, so fall back to the mode the
        # importer stored in params. An explicit 'auto' (key present)
        # means negotiate and must not resurrect the params value.
        mode = nd.get('xhttp_mode')
        if mode is None:
            try:
                params = json.loads(nd.get('params') or '{}')
            except Exception:
                params = {}
            mode = ((params.get('streamSettings') or {})
                    .get('xhttpSettings') or {}).get('mode')
        if isinstance(mode, str) and mode.lower() in (
                'packet-up', 'stream-up', 'stream-one'):
            xh['mode'] = mode.lower()
        ss['xhttpSettings'] = xh
    elif net == 'grpc':
        ss['grpcSettings'] = {'serviceName': path, 'multiMode': False}
    if sec == 'tls':
        tls = {'serverName': sni}
        if nd.get('allow_insecure') == '1':
            tls['allowInsecure'] = True
        if nd.get('fingerprint'):
            tls['fingerprint'] = nd['fingerprint']
        ss['security'] = 'tls'
        ss['tlsSettings'] = tls
    elif sec == 'reality':
        ss['security'] = 'reality'
        ss['realitySettings'] = {
            'serverName': sni,
            'fingerprint': nd.get('fingerprint') or 'chrome',
            'publicKey': nd.get('public_key') or '',
            'shortId': nd.get('short_id') or '',
            'spiderX': nd.get('spider_x') or '',
        }
    return ss


def structured_ready(nd):
    """True when the node's credential field for its protocol is filled;
    then the structured fields are authoritative over the legacy params JSON."""
    proto = (nd.get('protocol') or '').lower()
    if proto in ('vless', 'vmess'):
        return bool(nd.get('user_id'))
    if proto in ('trojan', 'shadowsocks'):
        return bool(nd.get('password'))
    return False


def build_outbound_from_fields(nd):
    proto = (nd.get('protocol') or '').lower()
    addr = nd.get('address') or ''
    try:
        port = int(nd.get('port') or 0)
    except (TypeError, ValueError):
        port = 0
    if not proto or not addr or not port:
        return None
    ss = build_stream(nd)
    if proto == 'vless':
        user = {'id': nd.get('user_id') or '', 'encryption': 'none'}
        if nd.get('flow'):
            user['flow'] = nd['flow']
        return {'protocol': 'vless',
                'settings': {'vnext': [{'address': addr, 'port': port, 'users': [user]}]},
                'streamSettings': ss}
    if proto == 'vmess':
        try:
            alter = int(nd.get('alter_id') or 0)
        except (TypeError, ValueError):
            alter = 0
        user = {'id': nd.get('user_id') or '', 'alterId': alter,
                'security': nd.get('vmess_cipher') or 'auto'}
        return {'protocol': 'vmess',
                'settings': {'vnext': [{'address': addr, 'port': port, 'users': [user]}]},
                'streamSettings': ss}
    if proto == 'trojan':
        return {'protocol': 'trojan',
                'settings': {'servers': [{'address': addr, 'port': port,
                                          'password': nd.get('password') or ''}]},
                'streamSettings': ss}
    if proto == 'shadowsocks':
        return {'protocol': 'shadowsocks',
                'settings': {'servers': [{'address': addr, 'port': port,
                                          'method': nd.get('ss_method') or 'aes-256-gcm',
                                          'password': nd.get('password') or '',
                                          'uot': True}]}}
    return None


def _group_ref(value):
    """'group:<uuid>' -> uuid, anything else -> None."""
    if isinstance(value, str) and value.startswith(GROUP_REF_PREFIX):
        return value[len(GROUP_REF_PREFIX):]
    return None


def _parse_default_outbound(general):
    """general.default_outbound -> ('group', uuid) | ('outbound', tag).
    Empty/unknown values keep the legacy behavior (proxy-default);
    the model Mask prevents new free-text values, and a group:
    reference is never silently downgraded -- it is validated as a
    referenced group and hard-fails if broken."""
    raw = general.get('default_outbound') or 'proxy-default'
    if not isinstance(raw, str):
        return ('outbound', 'proxy-default')
    ref = _group_ref(raw)
    if ref is not None:
        return ('group', ref)
    if raw in ('proxy-default', 'direct', 'block'):
        return ('outbound', raw)
    return ('outbound', 'proxy-default')


def _csv_values(value):
    """Comma-separated model value -> stripped, deduped list."""
    if not isinstance(value, str):
        return []
    out = []
    for part in value.split(','):
        part = part.strip()
        if part and part not in out:
            out.append(part)
    return out


def _build_node_context(model):
    """Original node outbounds plus the uuid maps group generation
    needs: uuid -> actual generated tag (after dedupe) and uuid ->
    buildable outbound, for member copies and node: fallbacks.
    Outbound order and active/proxy-default/direct/block behavior are
    exactly the pre-group build_outbounds behavior."""
    nodes = iter_items((model.get('nodes') or {}).get('node'))
    active = (model.get('general') or {}).get('active_node', '')
    outbounds = []
    active_out = None
    seen_tags = set()
    nodes_by_uuid = {}
    node_uuid_counts = {}
    for uuid, nd in nodes:
        nodes_by_uuid[uuid] = nd
        node_uuid_counts[uuid] = node_uuid_counts.get(uuid, 0) + 1
    node_tags = {}
    node_outbounds = {}
    for uuid, nd in nodes:
        if nd.get('enabled') != '1':
            continue
        ob = None
        if structured_ready(nd):
            ob = build_outbound_from_fields(nd)
        if ob is None:
            # legacy path: full outbound stored in params (imported nodes)
            try:
                ob = json.loads(nd.get('params') or '{}')
            except Exception:
                continue
            if not ob.get('protocol'):
                continue
        tag = nd.get('tag') or f'node-{uuid[:8]}'
        # dedupe tags
        base, i = tag, 2
        while tag in seen_tags:
            tag = f'{base}-{i}'
            i += 1
        seen_tags.add(tag)
        ob['tag'] = tag
        outbounds.append(ob)
        node_tags[uuid] = tag
        node_outbounds[uuid] = ob
        if uuid == active:
            active_out = copy.deepcopy(ob)
            active_out['tag'] = 'proxy-default'
    if active_out:
        outbounds.append(active_out)
    elif active:
        # Fail closed (P0-3): the active node uuid is set but resolves to
        # no node (stale reference, e.g. after a subscription refresh that
        # removed it). Falling back to freedom here would silently turn
        # ALL proxy traffic direct, so fail the build loudly instead.
        raise ValueError(
            f'active node {active} not found; pick a new active node')
    else:
        # no active node configured at all: proxy-default falls back to direct
        outbounds.append({'tag': 'proxy-default', 'protocol': 'freedom'})
    outbounds.append({'tag': 'direct', 'protocol': 'freedom'})
    outbounds.append({'tag': 'block', 'protocol': 'blackhole'})
    return {
        'outbounds': outbounds,
        'nodes_by_uuid': nodes_by_uuid,
        'node_uuid_counts': node_uuid_counts,
        'node_tags': node_tags,
        'node_outbounds': node_outbounds,
        # True only when proxy-default is a real node copy; with no
        # active node it is freedom (direct), which group fallback=''
        # must not silently inherit.
        'has_active': active_out is not None,
    }


def _referenced_groups(model, default_kind, default_value):
    """[(group uuid, source description)] from default_outbound and
    enabled rules, in that order. Disabled rules do not reference
    (mirrors disabled rules' dangling node tags being ignored)."""
    refs = []
    if default_kind == 'group':
        refs.append((default_value, 'general.default_outbound'))
    for uuid, r in iter_items((model.get('rules') or {}).get('rule')):
        if r.get('enabled') != '1':
            continue
        ref = _group_ref(r.get('outbound_tag') or '')
        if ref is not None:
            refs.append((ref, f'routing rule {uuid}'))
    return refs


def _resolve_group_fallback(label, group_uuid, member_uuids, fallback,
                            node_ctx):
    """Group fallback value -> generated outbound tag (fallbackTag).
    '' means the active node (proxy-default) and hard-fails with no
    active node, where proxy-default would be freedom/direct: only
    an explicit direct/block may send fallback traffic direct or
    drop it. node:<uuid> maps to that node's actual (deduped) tag
    and must be an enabled, buildable non-member."""
    if fallback == '':
        if not node_ctx['has_active']:
            raise ValueError(
                f'{label}: fallback is empty (active node) but no '
                'active node is configured; set an active node or '
                'pick an explicit fallback (direct/block/node) -- '
                'refusing to fall back to direct silently')
        return 'proxy-default'
    if fallback in ('direct', 'block'):
        return fallback
    if fallback in (GROUP_REF_PREFIX + group_uuid,
                    NODE_REF_PREFIX + group_uuid):
        raise ValueError(f'{label}: fallback points at the group itself')
    if fallback.startswith(NODE_REF_PREFIX):
        fuuid = fallback[len(NODE_REF_PREFIX):].strip()
        if not fuuid:
            raise ValueError(
                f'{label}: invalid fallback "{fallback}" (expected '
                'empty, direct, block, or node:<uuid>)')
        if fuuid in member_uuids:
            raise ValueError(
                f'{label}: fallback node {fuuid} is a member of the '
                'group; pick a non-member node')
        if fuuid not in node_ctx['nodes_by_uuid']:
            raise ValueError(f'{label}: fallback node {fuuid} not found')
        if fuuid not in node_ctx['node_tags']:
            raise ValueError(
                f'{label}: fallback node {fuuid} is disabled or '
                'unbuildable')
        if node_ctx['node_uuid_counts'].get(fuuid, 0) > 1:
            raise ValueError(
                f'{label}: fallback node uuid {fuuid} is ambiguous '
                '(duplicate node uuid)')
        return node_ctx['node_tags'][fuuid]
    raise ValueError(
        f'{label}: invalid fallback "{fallback}" (expected empty, '
        'direct, block, or node:<uuid>)')


def _resolve_groups(model, node_ctx, default_kind, default_value):
    """Validate node groups and build member-copy outbounds.
    Returns (generated groups, copy outbounds).

    A group is generated iff it is enabled and at least one member
    is enabled and buildable; disabled/unbuildable members are
    excluded from the copies. Every generated group is fully
    validated (dangling member, strategy, probe interval, fallback)
    whether referenced or not -- emitting a balancer with a broken
    fallback would only surface as an opaque xray -test failure.
    A referenced group that cannot be generated (missing, disabled,
    empty, all members disabled/unbuildable/dangling) is a hard
    error naming the group; an unreferenced effectively-empty
    group is a draft and is skipped without error."""
    group_items = iter_items((model.get('nodegroups') or {}).get('group'))
    groups_by_uuid = {}
    group_order = []
    for uuid, g in group_items:
        if uuid in groups_by_uuid:
            raise ValueError(f'duplicate node group uuid {uuid}')
        groups_by_uuid[uuid] = g
        group_order.append(uuid)
    refs = _referenced_groups(model, default_kind, default_value)
    ref_sources = {}
    for uuid, source in refs:
        if uuid not in groups_by_uuid:
            raise ValueError(
                f'node group {uuid or "(empty uuid)"} referenced by '
                f'{source} not found; fix the reference or recreate '
                'the group')
        ref_sources.setdefault(uuid, []).append(source)

    generated = []
    for uuid in group_order:
        g = groups_by_uuid[uuid]
        name = (g.get('name') or '').strip() if isinstance(
            g.get('name'), str) else ''
        label = f'node group "{name or uuid}" ({uuid})'
        referenced = uuid in ref_sources
        if g.get('enabled') != '1':
            if referenced:
                raise ValueError(
                    f'{label} is disabled but referenced by '
                    + ', '.join(ref_sources[uuid])
                    + '; enable the group or fix the reference')
            continue
        member_uuids = _csv_values(g.get('members'))
        buildable = [u for u in member_uuids
                     if u in node_ctx['node_outbounds']]
        if not buildable:
            if referenced:
                if not member_uuids:
                    reason = 'has no members'
                elif any(u not in node_ctx['nodes_by_uuid']
                         for u in member_uuids):
                    missing = [u for u in member_uuids
                               if u not in node_ctx['nodes_by_uuid']]
                    reason = ('member node(s) not found: '
                              + ', '.join(missing))
                else:
                    reason = ('members are all disabled or '
                              'unbuildable: ' + ', '.join(member_uuids))
                raise ValueError(
                    f'{label} {reason} but is referenced by '
                    + ', '.join(ref_sources[uuid]))
            continue  # unreferenced draft: not generated, no error
        dangling = [u for u in member_uuids
                    if u not in node_ctx['nodes_by_uuid']]
        if dangling:
            raise ValueError(
                f'{label}: member node(s) not found: '
                + ', '.join(dangling))
        ambiguous = [u for u in buildable
                     if node_ctx['node_uuid_counts'].get(u, 0) > 1]
        if ambiguous:
            raise ValueError(
                f'{label}: member node uuid(s) ambiguous (duplicate '
                'node uuid): ' + ', '.join(ambiguous))
        strategy = g.get('strategy') or 'roundRobin'
        if strategy not in BALANCER_STRATEGIES:
            raise ValueError(
                f'{label}: unsupported strategy "{strategy}" '
                '(supported: ' + ', '.join(BALANCER_STRATEGIES)
                + '; leastLoad is not offered)')
        probe_interval = g.get('probe_interval') or '5m'
        if probe_interval not in PROBE_INTERVALS:
            raise ValueError(
                f'{label}: unsupported probe_interval '
                f'"{probe_interval}" (supported: '
                + ', '.join(PROBE_INTERVALS) + ')')
        fallback = g.get('fallback')
        fallback = fallback.strip() if isinstance(fallback, str) else ''
        fallback_tag = _resolve_group_fallback(
            label, uuid, member_uuids, fallback, node_ctx)
        generated.append({
            'uuid': uuid,
            'name': name or uuid,
            'label': label,
            'member_uuids': buildable,
            'strategy': strategy,
            'probe_interval': probe_interval,
            'fallback_tag': fallback_tag,
            'selector_prefix': f'{INTERNAL_GROUP_PREFIX}{uuid}_',
            'balancer_tag': f'{INTERNAL_BALANCER_PREFIX}{uuid}',
            'copy_tags': [],
        })

    if not generated:
        return generated, []

    # Reserved internal prefixes: a user node tag under __grp_ /
    # __balancer_ could be adopted by a balancer selector or shadow
    # a balancer tag. Only enforced when a group is generated, so
    # pre-group configs keep generating byte-identical output.
    for node_uuid, tag in node_ctx['node_tags'].items():
        if tag.startswith(INTERNAL_TAG_PREFIXES):
            raise ValueError(
                f'node {node_uuid} tag "{tag}" uses a reserved '
                'internal prefix (__grp_ / __balancer_) needed for '
                'node group isolation; rename the node')

    copies = []
    for grp in generated:
        for member in grp['member_uuids']:
            ob = copy.deepcopy(node_ctx['node_outbounds'][member])
            ob['tag'] = f'{grp["selector_prefix"]}{member}'
            grp['copy_tags'].append(ob['tag'])
            copies.append(ob)

    existing_tags = [ob.get('tag') for ob in node_ctx['outbounds']]
    internal_tags = [t for grp in generated for t in grp['copy_tags']]
    internal_tags += [grp['balancer_tag'] for grp in generated]
    collisions = sorted(
        {t for t in internal_tags if internal_tags.count(t) > 1}
        | (set(internal_tags) & set(existing_tags)))
    if collisions:
        raise ValueError(
            'internal node group tag(s) collide with existing '
            'outbound tag(s): ' + ', '.join(collisions))

    # Selector isolation: each group's prefix must match exactly its
    # own copies among all outbounds -- nothing else may leak into
    # the balancer (e.g. via a crafted uuid or user tag).
    all_tags = existing_tags + [ob['tag'] for ob in copies]
    for grp in generated:
        matched = {t for t in all_tags
                   if isinstance(t, str)
                   and t.startswith(grp['selector_prefix'])}
        if matched != set(grp['copy_tags']):
            raise ValueError(
                f'{grp["label"]}: selector {grp["selector_prefix"]} '
                'would also match outbound(s) outside the group: '
                + ', '.join(sorted(matched - set(grp['copy_tags']))))
    return generated, copies


def _build_context(model):
    """Shared generation context: outbounds (originals + group
    copies), balancers, observatory, and the routing targets for
    the default outbound and the system paths. Computed once in
    build_config so routing/DNS/outbounds cannot disagree."""
    general = model.get('general') or {}
    default_kind, default_value = _parse_default_outbound(general)
    node_ctx = _build_node_context(model)
    generated, copies = _resolve_groups(
        model, node_ctx, default_kind, default_value)
    if default_kind == 'group' and default_value not in {
            grp['uuid'] for grp in generated}:
        # _resolve_groups already hard-fails referenced groups that
        # cannot be generated; this is a defensive invariant.
        raise ValueError(
            f'node group {default_value} referenced by '
            'general.default_outbound was not generated')
    balancers = [{
        'tag': grp['balancer_tag'],
        'selector': [grp['selector_prefix']],
        'strategy': {'type': grp['strategy']},
        'fallbackTag': grp['fallback_tag'],
    } for grp in generated]
    observatory = None
    if generated:
        probe_key = general.get('observatory_probe_url') or 'gstatic'
        if probe_key not in OBSERVATORY_PROBE_URLS:
            raise ValueError(
                f'unknown observatory_probe_url "{probe_key}" '
                '(supported: '
                + ', '.join(OBSERVATORY_PROBE_URLS) + ')')
        shortest = min(generated,
                       key=lambda grp: PROBE_INTERVALS[
                           grp['probe_interval']])
        observatory = {
            'subjectSelector': [grp['selector_prefix']
                                for grp in generated],
            'probeUrl': OBSERVATORY_PROBE_URLS[probe_key],
            'probeInterval': shortest['probe_interval'],
            'enableConcurrency': True,
        }
    if default_kind == 'group':
        default_target = ('balancerTag',
                          INTERNAL_BALANCER_PREFIX + default_value)
        # System paths follow the default group; otherwise they stay
        # on proxy-default even when the default is direct/block.
        system_target = default_target
        empty_rule_target = default_target
    else:
        default_target = ('outboundTag', default_value)
        system_target = ('outboundTag', 'proxy-default')
        # Empty rule outbound_tag historically means the active node;
        # default direct/block must not change existing empty rules.
        empty_rule_target = ('outboundTag', 'proxy-default')
    return {
        'node_ctx': node_ctx,
        'generated_groups': generated,
        'outbounds': node_ctx['outbounds'] + copies,
        'balancers': balancers,
        'observatory': observatory,
        'default_kind': default_kind,
        'default_value': default_value,
        'default_target': default_target,
        'system_target': system_target,
        'empty_rule_target': empty_rule_target,
    }


def build_outbounds(model):
    return _build_context(model)['outbounds']


# Explicit xray domain match prefixes. A bare value gets `domain:` (P0-4):
# xray treats a bare domain entry as a SUBSTRING match, so `youtube.com`
# would also match `mynot-youtube.com.fake.tld`. mosdns treats a bare
# domain as a suffix (`domain:`) match, so normalize to the same semantic.
DOMAIN_PREFIXES = ('domain:', 'full:', 'keyword:', 'regexp:', 'geosite:')


def normalize_domain(value):
    v = (value or '').strip()
    if v.startswith(DOMAIN_PREFIXES):
        return v
    return 'domain:' + v


# Private ranges that never go through the proxy (P0-5, defense in depth:
# pf/mosdns already keep these off the tun, this is the xray-side backstop).
PRIVATE_CIDRS = [
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8',
    '::1/128', 'fc00::/7', 'fe80::/10',
]


def rule_order(rule):
    try:
        return int(rule.get('order') or 100)
    except (TypeError, ValueError):
        return 100


# DNS/routing linkage (2026-10-25): xray's own DNS must follow the same
# split as its routing, or an IP rule can match a resolution that
# disagrees with the client's (mosdns) answer and misroute to direct
# with a poisoned dial. Two query paths, each user-configurable
# (model 1.7.0: dns_local_servers / dns_remote_servers):
# - local: domestic resolvers, for node domains (a node must be resolved
#   WITHOUT the node, chicken-and-egg) and for domains routed direct
#   (lan-socks direct queries included: the direct leg needs domestic
#   CDN IPs, not foreign/poisoned ones).
# - remote: through the proxy, for domains routed via a node. DoH dials
#   are tagged (DNS_QUERY_TAG) so the routing rule below sends them via
#   proxy-default; a remote server on :53 gets an explicit IP rule
#   before port-53-direct for the same reason. The dns.google host is
#   statically mapped (hosts) so that remote path never depends on
#   local DNS.
# xray DNS must NEVER point at mosdns: mosdns's remote upstream IS
# mosdns-in (xray), so that would be a loop. The linkage is "same
# split logic, separate resolvers", not "xray uses mosdns".
# Empty fields fall back to these defaults, so upgraded configs (which
# lack the fields) keep the previous behavior instead of silently
# dropping the split.
LOCAL_DNS_DEFAULT = ['223.5.5.5', '119.29.29.29']
REMOTE_DNS_DEFAULT = ['https://dns.google/dns-query']
REMOTE_DNS_HOSTS = {'dns.google': ['8.8.8.8', '8.8.4.4']}
DNS_QUERY_TAG = 'dns-query'


def _classify_endpoint(addr):
    """Split a node address into ('domain', normalized) or ('ip', ip)."""
    a = (addr or '').strip().strip('[]')
    if not a or ' ' in a:
        return None
    try:
        return ('ip', str(ipaddress.ip_address(a)))
    except ValueError:
        pass
    return ('domain', normalize_domain(a))


def node_endpoints(model):
    """Node domains/IPs from ENABLED nodes (disabled nodes have no
    outbound, so their endpoints need no protection). Structured nodes
    carry address directly; legacy nodes carry it inside params
    (vnext/servers). Returns (sorted domain matchers, sorted IPs)."""
    domains, ips = set(), set()
    for _uuid, nd in iter_items((model.get('nodes') or {}).get('node')):
        if nd.get('enabled') != '1':
            continue
        addr = nd.get('address') or ''
        if not addr:
            try:
                params = json.loads(nd.get('params') or '{}')
                settings = params.get('settings') or {}
                vnext = settings.get('vnext') or []
                servers = settings.get('servers') or []
                if vnext:
                    addr = vnext[0].get('address') or ''
                elif servers:
                    addr = servers[0].get('address') or ''
                elif settings.get('address'):
                    addr = settings.get('address') or ''
            except Exception:
                continue
        got = _classify_endpoint(addr)
        if not got:
            continue
        kind, value = got
        if kind == 'domain':
            domains.add(value)
        else:
            ips.add(value)
    return sorted(domains), sorted(ips)


def rule_domain_sets(model):
    """Domain matchers from enabled user rules, split by their outbound.
    Mirrors build_routing's domain-type classification (anything that is
    not inbound/protocol/ip/source/port is a domain rule) and its
    normalize_domain, so DNS and routing see identical domain sets.
    block rules carry no DNS relevance (traffic is dropped anyway).
    An empty outbound_tag is the active node (proxy), except when
    general.default_outbound is a group, where it follows that group
    (still proxy) -- same as routing; default direct/block does not
    reclassify pre-existing empty rules. A group:<uuid> outbound
    counts as proxy: its domains resolve via the remote servers like
    any node-routed domain. Returns (sorted direct, sorted proxy)."""
    direct, proxy = set(), set()
    for _uuid, r in iter_items((model.get('rules') or {}).get('rule')):
        if r.get('enabled') != '1':
            continue
        rtype = (r.get('type') or 'domain')
        if rtype in ('inbound', 'protocol', 'ip', 'source', 'port'):
            continue
        values = [normalize_domain(v) for v in
                  (r.get('values') or '').split(',') if v.strip()]
        if not values:
            continue
        out = r.get('outbound_tag') or ''
        if out == '':
            # Active node, or the default group when default is a
            # group: either way node-routed (proxy), never direct or
            # block just because default_outbound says so.
            proxy.update(values)
        elif out == 'direct':
            direct.update(values)
        elif out == 'block':
            continue
        else:  # proxy-default, group:<uuid>, or a node tag: via a node
            proxy.update(values)
    return sorted(direct), sorted(proxy)


def parse_dns_servers(general, field, default):
    vals = [s.strip() for s in (general.get(field) or '').split(',') if s.strip()]
    return vals or list(default)


def split_dns_server(s):
    """Classify one DNS server string.
    Returns ('doh', url, host, host_ip_or_None), ('ip', ip, port), or
    None for a domain-host plain server (it cannot be expressed as a
    routing match; the fallback servers still cover those domains)."""
    v = (s or '').strip()
    if not v:
        return None
    if v.startswith('https://'):
        hostport = v[len('https://'):].split('/')[0]
        host = hostport.split(':')[0]
        try:
            host_ip = str(ipaddress.ip_address(host))
        except ValueError:
            host_ip = None
        return ('doh', v, host, host_ip)
    work = v
    for scheme in ('tcp://', 'udp://', 'tls://'):
        if work.startswith(scheme):
            work = work[len(scheme):]
            break
    hostport = work.split('/')[0]
    if ':' in hostport:
        host, _, port_s = hostport.partition(':')
        try:
            port = int(port_s)
        except ValueError:
            return None
    else:
        host, port = hostport, 53
    try:
        return ('ip', str(ipaddress.ip_address(host)), port)
    except ValueError:
        return None


def dns_split_entries(general, model):
    """Shared by build_dns and build_routing so both see identical
    splits. Returns (local_entries, remote_entries, remote_domains,
    local_doh_hosts, local_ips, remote_53_ips):
    - local/remote_entries: DNS server objects with their domains.
    - local_doh_hosts / local_ips: local servers the port-53 rule does
      NOT already catch (DoH hosts, non-:53 IPs) -> explicit direct
      rules, or the tag rule would send them via proxy.
    - remote_53_ips: remote servers on :53 -> an explicit proxy rule
      before port-53-direct, or the port rule would send them direct.
    Domain-host plain servers are skipped (see split_dns_server)."""
    local_servers = parse_dns_servers(general, 'dns_local_servers', LOCAL_DNS_DEFAULT)
    remote_servers = parse_dns_servers(general, 'dns_remote_servers', REMOTE_DNS_DEFAULT)
    node_domains, _node_ips = node_endpoints(model)
    direct_domains, proxy_domains = rule_domain_sets(model)
    local_domains = sorted(set(node_domains) | set(direct_domains))
    remote_domains = sorted(set(proxy_domains) - set(local_domains))
    local_entries, remote_entries = [], []
    local_doh_hosts, local_ips, remote_ips = set(), set(), set()
    if local_domains:
        for s in local_servers:
            got = split_dns_server(s)
            if not got:
                continue
            if got[0] == 'doh':
                local_entries.append({'address': got[1], 'domains': local_domains})
                if got[3]:
                    local_ips.add(got[3])
                else:
                    local_doh_hosts.add(got[2])
            else:
                local_entries.append({'address': got[1], 'port': got[2], 'domains': local_domains})
                if got[2] != 53:
                    local_ips.add(got[1])
    if remote_domains:
        for s in remote_servers:
            got = split_dns_server(s)
            if not got:
                continue
            if got[0] == 'doh':
                remote_entries.append({'address': got[1], 'domains': remote_domains})
            else:
                remote_entries.append({'address': got[1], 'port': got[2], 'domains': remote_domains})
                if got[2] == 53:
                    remote_ips.add(got[1])
    return (local_entries, remote_entries, remote_domains,
            sorted(local_doh_hosts), sorted(local_ips), sorted(remote_ips))


def build_dns(model, general):
    """DNS servers: domain-specific split entries first, then the user's
    dns_servers list as fallback (unchanged behavior for everything the
    split does not cover). Local wins on overlap: a domain that is both
    a node domain and a proxy-rule domain must resolve locally, or the
    node itself becomes unresolvable."""
    dns_servers = [s.strip() for s in (general.get('dns_servers') or '').split(',') if s.strip()]
    local_entries, remote_entries, _rd, _ldh, _li, _rpi = dns_split_entries(general, model)
    servers = local_entries + remote_entries
    servers.extend(dns_servers or ['tcp://1.1.1.1:53'])
    return {
        'servers': servers,
        'queryStrategy': general.get('dns_query_strategy') or 'UseIP',
        'tag': DNS_QUERY_TAG,
        'hosts': REMOTE_DNS_HOSTS,
    }


def _apply_target(entry, target):
    """target is ('outboundTag', tag) | ('balancerTag', tag); a rule
    carries exactly one of the two, never both."""
    entry[target[0]] = target[1]
    return entry


def _rule_target(value, ctx):
    """User rule outbound_tag -> routing target. group:<uuid> goes
    to the group's balancer; empty is the active node, except when
    general.default_outbound is a group, where empty follows that
    default group's balancer (default direct/block keeps the legacy
    active-node meaning); explicit proxy-default pins the active
    node; everything else is a literal outbound tag (legacy values
    included; dangling ones hard-fail in build_config)."""
    ref = _group_ref(value or '')
    if ref is not None:
        return ('balancerTag', INTERNAL_BALANCER_PREFIX + ref)
    if not value:
        return ctx['empty_rule_target']
    return ('outboundTag', value)


def build_routing(model, ctx=None):
    if ctx is None:
        ctx = _build_context(model)
    # mosdns-in / remote-:53 / dns-query system paths: the default
    # group's balancer when default_outbound is a group, otherwise
    # proxy-default (even when the default is direct/block).
    system_target = ctx['system_target']
    rules = []
    # api service entry must be first (P0-6)
    rules.append({
        'type': 'field',
        'inboundTag': ['api'],
        'outboundTag': 'api',
    })
    # mosdns-in queries must egress via the proxy outbound (the active
    # node, or the default group's balancer), NOT direct: mosdns
    # points its remote upstream at mosdns-in precisely so
    # proxied-domain DNS resolves from the node's network.
    # This rule must stay before the port-53-direct rule below (which
    # protects xray's own resolver dialing, not mosdns-in traffic).
    rules.append(_apply_target({
        'type': 'field',
        'inboundTag': ['mosdns-in'],
    }, system_target))
    general = model.get('general') or {}
    (_le, _re, remote_domains,
     local_doh_hosts, local_ips, remote_53_ips) = dns_split_entries(general, model)
    node_domains, node_ips = node_endpoints(model)
    # Remote :53 servers must beat port-53-direct, or the port rule
    # would send them direct. Node IPs win over remote IPs: a server IP
    # that is also a node IP must stay direct (node safety first).
    remote_proxy_ips = sorted(set(remote_53_ips) - set(node_ips))
    if remote_proxy_ips:
        rules.append(_apply_target({
            'type': 'field',
            'ip': remote_proxy_ips,
        }, system_target))
    # System rules, always before user rules (P0-5):
    # - port 53 -> direct: xray's own DNS dialing goes through the routing
    #   engine too; without this, a catch-all -> proxy rule would drag DNS
    #   dialing into the tunnel and a node outage would kill all DNS.
    # - private ranges -> direct (see PRIVATE_CIDRS).
    rules.append({
        'type': 'field',
        'port': '53',
        'outboundTag': 'direct',
    })
    rules.append({
        'type': 'field',
        'ip': PRIVATE_CIDRS,
        'outboundTag': 'direct',
    })
    # Node endpoints get priority direct rules: a node must never be
    # reached THROUGH itself (the self-referential loop that once
    # timed out proxied sites). Extracted from the enabled nodes, so
    # they track node adds/removes/renames with no manual rule. They
    # sit before all user rules, so no user rule or catch-all can
    # capture node traffic into a proxy.
    if node_domains:
        rules.append({
            'type': 'field',
            'domain': node_domains,
            'outboundTag': 'direct',
        })
    if node_ips:
        rules.append({
            'type': 'field',
            'ip': node_ips,
            'outboundTag': 'direct',
        })
    # Local servers the port-53 rule does not catch (DoH hosts,
    # non-:53 IPs) go direct explicitly, or the tag rule below would
    # send them via proxy.
    if local_doh_hosts:
        rules.append({
            'type': 'field',
            'domain': [normalize_domain(h) for h in local_doh_hosts],
            'outboundTag': 'direct',
        })
    if local_ips:
        rules.append({
            'type': 'field',
            'ip': local_ips,
            'outboundTag': 'direct',
        })
    # xray's own DNS queries (tag dns-query, see build_dns) that are not
    # port 53 go via the proxy: the remote DoH dials. Placed AFTER the
    # port-53 rule on purpose, so :53 dials (local servers) always take
    # the direct path first and only DoH reaches this rule. Emitted only
    # when a remote (proxy-domain) DNS entry exists: without one there
    # is no remote DNS to route, and fallback DoH should follow the
    # catch-all like any other traffic.
    if remote_domains:
        rules.append(_apply_target({
            'type': 'field',
            'inboundTag': [DNS_QUERY_TAG],
        }, system_target))
    user_rules = [
        (uuid, r) for uuid, r in
        iter_items((model.get('rules') or {}).get('rule'))
        if r.get('enabled') == '1'
    ]
    # sort is stable: equal order values keep model insertion order
    user_rules.sort(key=lambda kv: rule_order(kv[1]))
    for _uuid, r in user_rules:
        rtype = (r.get('type') or 'domain')
        entry = _apply_target(
            {'type': 'field'},
            _rule_target(r.get('outbound_tag') or '', ctx))
        # One UI rule carries exactly ONE condition field. Within a
        # single xray rule object, multiple conditions are ANDed, so
        # writing different types into one field would not match as
        # the user expects (user correction 2026-10-24; passwall splits
        # combined entries at generation for the same reason). Domain
        # and IP rules never get an inboundTag: inbound is its own
        # rule type, not a field on other rules.
        if rtype == 'inbound':
            tag = (r.get('inbound_tag') or '').strip()
            if not tag:
                continue
            entry['inboundTag'] = [tag]
        elif rtype == 'protocol':
            values = [v.strip() for v in (r.get('values') or '').split(',') if v.strip()]
            if not values:
                continue
            entry['protocol'] = values
        elif rtype == 'ip':
            values = [v.strip() for v in (r.get('values') or '').split(',') if v.strip()]
            if not values:
                continue
            entry['ip'] = values
        elif rtype == 'source':
            values = [v.strip() for v in (r.get('values') or '').split(',') if v.strip()]
            if not values:
                continue
            entry['source'] = values
        elif rtype == 'port':
            values = [v.strip() for v in (r.get('values') or '').split(',') if v.strip()]
            if not values:
                continue
            # xray port matcher is one string: "53,80,443" or ranges "1000-2000"
            entry['port'] = ','.join(values)
        else:
            values = [v.strip() for v in (r.get('values') or '').split(',') if v.strip()]
            if not values:
                continue
            entry['domain'] = [normalize_domain(v) for v in values]
        rules.append(entry)
    # Catch-all: no rule matched. The target is an explicit setting
    # (general.default_outbound), not a hardcoded proxy: the user must be
    # able to see and choose whether unmatched traffic goes to the
    # active node, direct, block, or a node group's balancer.
    # Unknown/empty values fall back to the previous behavior
    # (proxy-default); see _parse_default_outbound.
    rules.append(_apply_target({
        'type': 'field',
        'network': 'tcp,udp',
    }, ctx['default_target']))
    routing = {
        'domainStrategy': (model.get('general') or {}).get('domain_strategy') or 'IPIfNonMatch',
        'rules': rules,
    }
    # balancers only when at least one group is generated, so
    # group-less configs keep their exact previous shape.
    if ctx['balancers']:
        routing['balancers'] = ctx['balancers']
    return routing


def build_config(model):
    general = model.get('general') or {}
    ctx = _build_context(model)
    outbounds = ctx['outbounds']
    routing = build_routing(model, ctx)
    # Fail closed with a readable error on dangling rule targets: a
    # rule whose outbound_tag names a deleted/disabled node (or a legacy
    # value like 'dns-out') otherwise only surfaces as an opaque xray
    # -test failure. 'api' is the stats service tag, not an outbound.
    # The controller now prevents new dangling references (delete/rename
    # fix-up); this catches pre-existing ones and disabled nodes.
    # balancerTag gets the same treatment (referenced groups are
    # already validated in _resolve_groups; this is the backstop).
    known = {ob.get('tag') for ob in outbounds} | {'api'}
    dangling = sorted(
        {r['outboundTag'] for r in routing['rules']
         if r.get('outboundTag')} - known, key=str)
    known_balancers = {b['tag'] for b in routing.get('balancers', [])}
    dangling_balancers = sorted(
        {r['balancerTag'] for r in routing['rules']
         if r.get('balancerTag')} - known_balancers, key=str)
    errors = []
    if dangling:
        errors.append(
            'routing rule outbound(s) not found: '
            + ', '.join(str(t) for t in dangling)
            + ' (node deleted or disabled? fix the rule outbound '
              'or re-enable the node)')
    if dangling_balancers:
        errors.append(
            'routing rule balancer(s) not found: '
            + ', '.join(str(t) for t in dangling_balancers)
            + ' (node group deleted or disabled? fix the rule '
              'outbound or re-enable the group)')
    if errors:
        raise ValueError('; '.join(errors))
    cfg = {
        'log': {'loglevel': general.get('log_level') or 'warning'},
        'dns': build_dns(model, general),
        # stats/api/policy (P0-6): prerequisite for traffic stats, the
        # handler API (balancer override, statsquery) and sane timeouts.
        # connIdle 3600 replaces xray's 300s default, which kills pooled
        # idle connections on a gateway; the two system stats switches
        # are what make outbound traffic queryable at all.
        'stats': {},
        'api': {
            'tag': 'api',
            'services': ['StatsService', 'HandlerService', 'RoutingService'],
        },
        'policy': {
            'levels': {
                '0': {
                    'handshake': 10,
                    'connIdle': 3600,
                    'uplinkOnly': 0,
                    'downlinkOnly': 0,
                },
            },
            'system': {
                'statsOutboundUplink': True,
                'statsOutboundDownlink': True,
            },
        },
        'inbounds': build_inbounds(model),
        'outbounds': outbounds,
        'routing': routing,
    }
    # observatory only when at least one group is generated, so
    # group-less configs keep their exact previous shape.
    if ctx['observatory'] is not None:
        cfg['observatory'] = ctx['observatory']
    return cfg


def persist_validation_error(text):
    try:
        os.makedirs(CONF_DIR, exist_ok=True)
        with open(VALIDATION_ERROR, 'w') as f:
            f.write(text)
    except OSError:
        pass


def clear_validation_error():
    try:
        os.remove(VALIDATION_ERROR)
    except OSError:
        pass


def _xml_to_dict(el):
    """config.xml element -> the dict shape the template dump produces.

    Mirrors the OPNsense template conversion the generator already
    consumes from model.json: attributes become '@name', a repeated
    child tag becomes a list, a leaf becomes its text, and an empty
    leaf is OMITTED (the template drops it; verified on cloudopn:
    the only xml-vs-model.json differences were empty fields, and
    build_config output was identical either way).
    """
    kids = list(el)
    if not kids:
        attrs = {('@' + k): v for k, v in el.attrib.items()}
        text = el.text or ''
        if attrs:
            if text.strip():
                attrs['#text'] = text
            return attrs
        return text if text.strip() else None
    out = {('@' + k): v for k, v in el.attrib.items()}
    for child in kids:
        value = _xml_to_dict(child)
        if value is None:
            continue
        if child.tag in out:
            if not isinstance(out[child.tag], list):
                out[child.tag] = [out[child.tag]]
            out[child.tag].append(value)
        else:
            out[child.tag] = value
    return out


def load_model_from_config_xml(raw):
    """Saved model dict from config.xml bytes ({} when no xray section)."""
    root = ET.fromstring(raw)
    section = root.find('./OPNsense/xray')
    if section is None:
        return {}
    return _xml_to_dict(section) or {}


def _strip_json_comments(text):
    """Drop // and /* */ comments outside strings (hand-edited live
    config tolerance for the semantic compare; generated config has
    none)."""
    out = []
    i, n = 0, len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == '\\' and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
        elif text.startswith('//', i):
            j = text.find('\n', i)
            i = n if j < 0 else j
        elif text.startswith('/*', i):
            j = text.find('*/', i + 2)
            i = n if j < 0 else j + 2
        else:
            out.append(ch)
            i += 1
    return ''.join(out)


def check_unapplied(config_xml=CONFIG_XML, live_config=CONFIG_JSON,
                    cache_file=CHECK_CACHE):
    """{"status": "ok"|"unapplied"|"error", ...} for the saved model
    vs the live config.json.

    Semantic compare: both sides parsed to objects, so key order,
    whitespace and comments never count as a change; list order
    does (routing/outbound order is meaning). Build failure is
    "error", never "unapplied" -- the page routes it to the
    validation banner. A missing/unparseable live config counts as
    unapplied (nothing generated is running). Result is cached by
    input-content hash so repeated page loads are near-free; any
    save or Apply changes a hash and re-checks for real, which is
    also what makes the banner clear itself after Apply and after
    a subscription auto-reload.
    """
    try:
        with open(config_xml, 'rb') as f:
            xml_raw = f.read()
    except OSError as e:
        return {'status': 'error', 'error': f'cannot read {config_xml}: {e}'}
    try:
        with open(live_config, 'rb') as f:
            live_raw = f.read()
    except OSError:
        live_raw = None
    digest = hashlib.sha256(
        xml_raw + b'\0' + (live_raw if live_raw is not None else b'\x00missing')
    ).hexdigest()
    if cache_file:
        try:
            with open(cache_file) as f:
                cached = json.load(f)
            if cached.get('digest') == digest and 'result' in cached:
                return cached['result']
        except Exception:
            pass
    try:
        model = load_model_from_config_xml(xml_raw)
        cfg = build_config(model)
    except Exception as e:
        result = {'status': 'error', 'error': f'cannot build config: {e}'}
    else:
        if live_raw is None:
            result = {'status': 'unapplied', 'reason': 'live config missing'}
        else:
            try:
                live = json.loads(_strip_json_comments(
                    live_raw.decode('utf-8', 'replace')))
            except Exception:
                result = {'status': 'unapplied',
                          'reason': 'live config unparseable'}
            else:
                result = {'status': 'ok' if live == cfg else 'unapplied'}
    if cache_file:
        try:
            tmp = cache_file + f'.tmp{os.getpid()}'
            with open(tmp, 'w') as f:
                json.dump({'digest': digest, 'result': result}, f)
            os.replace(tmp, cache_file)
        except OSError:
            pass
    return result


def acquire_gen_lock():
    fd = os.open(LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


def main():
    if '--check' in sys.argv:
        # Always exit 0 with one JSON object: the caller is a page
        # banner refresh, which must never fail the page.
        try:
            result = check_unapplied()
        except Exception as e:
            result = {'status': 'error', 'error': str(e)}
        print(json.dumps(result, ensure_ascii=False))
        return
    preview = '--preview' in sys.argv
    try:
        model = load_model()
    except Exception as e:
        print(f'cannot read model: {e}', file=sys.stderr)
        sys.exit(1)
    try:
        cfg = build_config(model)
    except Exception as e:
        # build failure (e.g. stale active node) is also an Apply failure:
        # surface it instead of a traceback, and never write a half config.
        print(f'cannot build config: {e}', file=sys.stderr)
        if not preview:
            persist_validation_error(f'cannot build config: {e}\n')
        sys.exit(1)
    text = json.dumps(cfg, indent=2, ensure_ascii=False)
    if preview:
        print(text)
        return
    os.makedirs(CONF_DIR, exist_ok=True)
    # held for the whole write+test+replace window, released on exit
    # (finally below) so a later in-process call cannot self-deadlock
    lock_fd = acquire_gen_lock()
    try:
        # NOTE: the temp file MUST end in .json: xray sniffs the config
        # format from the filename extension, and config.json.tmp failed
        # every test with 'Failed to get format' (seen on cloudopn).
        # The 6-char random infix keeps concurrent/crashed runs from
        # sharing (or clobbering) one fixed temp name.
        tmp = os.path.join(
            CONF_DIR, f'tmp_{secrets.token_hex(3)}_config.json')
        with open(tmp, 'w') as f:
            f.write(text + '\n')
            f.flush()
            os.fsync(f.fileno())
        # validate the temp file first; only a passing config replaces the live one
        if not os.path.exists(XRAY_BIN):
            print(f'{XRAY_BIN} not found, skipping test', file=sys.stderr)
            os.replace(tmp, CONFIG_JSON)
            clear_validation_error()
            print('OK')
            return
        # validate with the same asset dir the runtime uses, otherwise a
        # config that passes here could fail on start (or vice versa)
        _env = dict(os.environ)
        _env['XRAY_LOCATION_ASSET'] = XRAY_ASSET_DIR
        r = subprocess.run([XRAY_BIN, '-test', '-c', tmp],
                           capture_output=True, text=True, timeout=30, env=_env)
        if r.returncode != 0:
            # xray may report on stdout, stderr, or both; capture both,
            # otherwise the persisted error is empty exactly when the
            # detail is needed (seen on cloudopn: 'xray -test failed:'
            # with nothing after it).
            detail = ((r.stdout or '') + (r.stderr or ''))[-2000:]
            err = f'xray -test failed:\n{detail}'
            print(err, file=sys.stderr)
            persist_validation_error(err + '\n')
            try:
                os.remove(tmp)
            except OSError:
                pass
            sys.exit(1)
        os.replace(tmp, CONFIG_JSON)
        try:
            dfd = os.open(CONF_DIR, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass
        clear_validation_error()
        print('OK')
    finally:
        try:
            os.close(lock_fd)
        except OSError:
            pass


if __name__ == '__main__':
    main()
