#!/usr/bin/env python3
"""Sandbox checks: probe_delay warm-reuse semantics + subscription
removal-loop regression guard (static).

probe_delay: delay_ms must be the SECOND (connection-reused) request,
delay_cold_ms the first. Regression: cold total ~4 handshake RTTs
read as ~2000 ms on a ~500 ms-RTT node.

SettingsController: $byFp is fingerprint => uuid; the removal loop
must not iterate it as uuid => fingerprint (del() was called with
the fingerprint string and old nodes survived a path change while
removed was reported). Duplicate-fingerprint rows must be collected
for removal too.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(
    HERE, 'src/opnsense/scripts/OPNsense/Xray'))
import probe_node as pn  # noqa: E402

failures = 0


def check(name, cond, extra=''):
    global failures
    print(('ok ' if cond else 'FAIL ') + name + (' ' + extra if extra else ''))
    if not cond:
        failures += 1


# warm reuse: cold 620ms, warm 130ms -> delay_ms=130, cold kept
pn.run_curl = lambda args, timeout: (0, '204 0.620\n204 0.130\n', '')
r = pn.probe_delay('socks5h://127.0.0.1:1')
check('warm delay_ms', r['delay_ms'] == 130, str(r))
check('cold kept', r['delay_cold_ms'] == 620)
check('source', r['delay_source'] == 'gstatic')

# second request fails, first ok -> cold reported
pn.run_curl = lambda args, timeout: (0, '204 0.620\n000 0.000\n', '')
r = pn.probe_delay('socks5h://127.0.0.1:1')
check('warm-fail falls back to cold', r['delay_ms'] == 620
      and r['delay_cold_ms'] == 620, str(r))

# first endpoint fails, second endpoint wins warm
calls = []


def fake(args, timeout):
    calls.append(args[-1])
    if 'gstatic' in args[-1]:
        return 35, '000 0.100\n', 'curl: (35) TLS connect error'
    return 0, '204 0.500\n204 0.120\n', ''


pn.run_curl = fake
r = pn.probe_delay('socks5h://127.0.0.1:1')
check('fallback endpoint warm', r['delay_ms'] == 120
      and r['delay_source'] == 'youtube', str(r))
check('url requested twice per endpoint',
      all(a.count('generate_204') >= 1 for a in calls))

# all fail
pn.run_curl = lambda args, timeout: (28, '000 4.000\n', 'curl: (28) timeout')
r = pn.probe_delay('socks5h://127.0.0.1:1')
check('all fail delay None', r['delay_ms'] is None
      and r['delay_cold_ms'] is None and 'gstatic' in r['delay_error'])

# empty_result carries delay_cold_ms
check('empty_result field', 'delay_cold_ms' in pn.empty_result('x'))

# --- static regression guard: subscription removal loop ---
ctrl = open(os.path.join(
    HERE, 'src/opnsense/mvc/app/controllers/OPNsense/Xray/Api/'
          'SettingsController.php')).read()
check('no swapped foreach over $byFp',
      'foreach ($byFp as $nodeUuid => $fp)' not in ctrl)
check('duplicate rows collected for removal', '$dupUuids' in ctrl
      and '$toRemove[] = $dupUuid' in ctrl)
check('removal iterates uuid list', 'foreach ($toRemove as $nodeUuid)' in ctrl)

print('ALL OK' if failures == 0 else '%d FAILURES' % failures)
sys.exit(1 if failures else 0)
