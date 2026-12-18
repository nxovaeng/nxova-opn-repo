<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Cfst\Api;

use OPNsense\Base\ApiMutableModelControllerBase;
use OPNsense\Core\Backend;

class SettingsController extends ApiMutableModelControllerBase
{
    protected static $internalModelName = 'cfst';
    protected static $internalModelClass = '\OPNsense\Cfst\Cfst';

    /**
     * Max groups: the core ArrayField type has no MaximumItems
     * support (verified against opnsense/core master), so the cap
     * is enforced here instead of in the model.
     */
    const MAX_GROUPS = 16;
    const MAX_SCHEDULE_ENTRIES = 24;

    /**
     * Validate a plain http/https URL (cfpool primary/fallback,
     * COLO trace): no whitespace/control/shell metacharacters, no
     * userinfo, no fragment, a real host. Same rules as the
     * os-xray speed-test URL; the Python side re-validates.
     * Returns an error string, or null when valid.
     */
    private function poolUrlError($url, $allowEmpty)
    {
        if ($url === '') {
            return $allowEmpty ? null : '不能为空（填 IP 列表直链 http/https 地址）';
        }
        if (preg_match('/[\s\x00-\x1F\x7F\\\\"\'`$<>^{|}#]/', $url)) {
            return '含空格或非法字符，只接受 http/https 直链';
        }
        if (!preg_match('#^https?://#i', $url)) {
            return '只接受 http:// 或 https:// 地址';
        }
        $parts = parse_url($url);
        if ($parts === false || empty($parts['host'])) {
            return '地址格式无效，缺少主机名';
        }
        if (isset($parts['user']) || isset($parts['pass'])) {
            return '地址不能带用户名/密码';
        }
        if (isset($parts['port']) && ($parts['port'] < 1 || $parts['port'] > 65535)) {
            return '端口无效';
        }
        $host = $parts['host'];
        if ($host[0] === '[') {
            if (!filter_var(trim($host, '[]'), FILTER_VALIDATE_IP, FILTER_FLAG_IPV6)) {
                return 'IPv6 主机地址无效';
            }
        } elseif (!filter_var($host, FILTER_VALIDATE_IP)
            && !preg_match('/^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)*$/', $host)) {
            return '主机名无效';
        }
        return null;
    }

    /**
     * COLO whitelist value check (global default + per-group):
     * empty is fine (no filtering / inherit), otherwise comma or
     * space separated 3-letter airport codes. Returns an error
     * string, or null when valid. The Python side re-validates
     * and normalizes (uppercase + dedupe).
     */
    private function coloFilterError($filter)
    {
        $filter = trim((string)$filter);
        if ($filter !== ''
            && !preg_match('/^[A-Za-z]{3}([, ]+[A-Za-z]{3})*$/', $filter)) {
            return '只接受逗号分隔的 3 字母机场码，如 NRT,SIN（留空不筛选/继承默认）';
        }
        return null;
    }

    /**
     * COLO trace URL check (global default + per-group override):
     * https://<橙云域名>/cdn-cgi/trace only. Empty is handled by
     * the caller (inherit / derive). Returns an error string, or
     * null when valid. The Python side re-validates.
     */
    private function traceUrlError($trace)
    {
        $err = $this->poolUrlError($trace, true);
        if ($err === null && !preg_match('#^https://#i', $trace)) {
            $err = '追踪 URL 须为 https://<橙云域名>/cdn-cgi/trace';
        }
        if ($err === null) {
            $path = (string)(parse_url($trace)['path'] ?? '');
            if (rtrim($path, '/') !== '/cdn-cgi/trace') {
                $err = '追踪 URL 路径须为 /cdn-cgi/trace（勿填 cfpool 域名）';
            }
        }
        return $err;
    }

    /**
     * Settings save: reject bad cfpool / COLO values with a
     * field-level message before the base class persists anything.
     * Only fields actually present in the POST are checked, so
     * partial tab saves are untouched.
     */
    public function setAction()
    {
        if ($this->request->isPost() && $this->request->hasPost('cfst')) {
            $data = $this->request->getPost('cfst');
            $probe = (is_array($data) && isset($data['probe']) && is_array($data['probe']))
                ? $data['probe'] : [];
            $validations = [];
            foreach (['cfpool_url_primary' => false,
                      'cfpool_url_fallback' => true,
                      'domain_list_url' => true] as $field => $allowEmpty) {
                if (isset($probe[$field])) {
                    $err = $this->poolUrlError((string)$probe[$field], $allowEmpty);
                    if ($err !== null) {
                        $validations['cfst.probe.' . $field] = $err;
                    }
                }
            }
            if (isset($probe['fetch_proxy_url'])) {
                $proxy = trim((string)$probe['fetch_proxy_url']);
                if ($proxy !== ''
                    && !preg_match('#^(socks5h?|http)://[A-Za-z0-9._-]+:[0-9]{1,5}$#', $proxy)) {
                    $validations['cfst.probe.fetch_proxy_url'] =
                        '须为 socks5://主机:端口（如 socks5://127.0.0.1:10808），留空直连拉取';
                }
            }
            if (isset($probe['speed_test_urls'])) {
                // Extra speed-test stations, one URL per line
                // (commas also accepted, same split as the runner).
                foreach (preg_split('/[\s,]+/', (string)$probe['speed_test_urls']) as $line) {
                    $line = trim($line);
                    if ($line === '') {
                        continue;
                    }
                    $err = $this->poolUrlError($line, false);
                    if ($err !== null) {
                        $validations['cfst.probe.speed_test_urls'] =
                            '测速站地址无效: ' . $line . '（' . $err . '）';
                        break;
                    }
                }
            }
            if (isset($probe['colo_filter'])) {
                $err = $this->coloFilterError($probe['colo_filter']);
                if ($err !== null) {
                    $validations['cfst.probe.colo_filter'] = $err;
                }
            }
            if (isset($probe['colo_trace_url'])) {
                $trace = trim((string)$probe['colo_trace_url']);
                if ($trace !== '') {
                    $err = $this->traceUrlError($trace);
                    if ($err !== null) {
                        $validations['cfst.probe.colo_trace_url'] = $err;
                    }
                }
            }
            if (isset($data['sources'])) {
                // Precheck source selection: empty = all enabled
                // sources; every key must be a known source.
                $knownSources = ['cfpool', 'domainlist', 'vps789',
                                 'thirdparty', 'cname', 'seed'];
                foreach (explode(',', (string)$data['sources']) as $key) {
                    $key = trim($key);
                    if ($key === '') {
                        continue;
                    }
                    if (!in_array($key, $knownSources, true)) {
                        $validations['entry.sources'] =
                            '未知来源 ' . $key . '（可选 cfpool/domainlist/vps789/thirdparty/cname/seed）';
                        break;
                    }
                }
            }
            if (!empty($validations)) {
                return ['result' => 'failed', 'validations' => $validations];
            }
        }
        return parent::setAction();
    }

    /**
     * Apply: re-render the configd templates (config.json + cron file).
     * No service to (re)start: cfst is cron-driven + on-demand only.
     * POST /api/cfst/settings/apply
     */
    public function applyAction()
    {
        if (!$this->request->isPost()) {
            return ['status' => 'failed'];
        }
        $backend = new Backend();
        $backend->configdpRun('template reload', ['OPNsense/Cfst']);
        return ['status' => 'ok'];
    }

    /**
     * Group grid endpoints (UIBootgrid + base_dialog, same pattern as
     * os-xray nodes): search/get/add/set/del on groups.group.
     * The dialog form posts fields as group.<field> (see forms/groups.xml).
     */

    public function searchGroupsAction()
    {
        return $this->searchBase('groups.group');
    }

    public function getGroupAction($uuid = null)
    {
        return $this->getBase('group', 'groups.group', $uuid);
    }

    /**
     * Per-group zone override: empty inherits the general zone;
     * otherwise a dotted root domain (nxova.eu.cc). Returns an
     * error string, or null when valid.
     */
    private function zoneNameError($zone)
    {
        $zone = trim((string)$zone);
        if ($zone !== ''
            && !preg_match('/^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)+$/', $zone)) {
            return '填 Zone 根域名，如 nxova.eu.cc（留空继承通用 Zone）';
        }
        return null;
    }

    /**
     * Per-group field checks (COLO whitelist, zone override,
     * trace URL override):
     * reject invalid values with a field-level message before
     * add/set persists anything. When the group pins its own
     * zone, every record name must belong to that zone (suffix
     * match) -- writing another zone's name into this zone would
     * fail at the API or, worse, create a stray record. Empty
     * zone keeps the legacy behaviour (no suffix check against
     * the general zone, so existing configs are never blocked).
     * Returns a failed-result array, or null when valid/absent.
     */
    private function groupValidation()
    {
        if ($this->request->isPost() && $this->request->hasPost('group')) {
            $data = $this->request->getPost('group');
            if (!is_array($data)) {
                return null;
            }
            $validations = [];
            if (isset($data['colo_filter'])) {
                $err = $this->coloFilterError($data['colo_filter']);
                if ($err !== null) {
                    $validations['group.colo_filter'] = $err;
                }
            }
            $zone = isset($data['zone_name'])
                ? strtolower(trim((string)$data['zone_name'])) : '';
            if (isset($data['zone_name'])) {
                $err = $this->zoneNameError($zone);
                if ($err !== null) {
                    $validations['group.zone_name'] = $err;
                }
            }
            if ($zone !== '' && !isset($validations['group.zone_name'])
                && isset($data['record_names'])) {
                foreach (explode(',', (string)$data['record_names']) as $name) {
                    $name = strtolower(trim($name));
                    if ($name === '') {
                        continue;
                    }
                    if ($name !== $zone
                        && substr($name, -strlen($zone) - 1) !== '.' . $zone) {
                        $validations['group.record_names'] =
                            '记录名 ' . $name . ' 不属于本组 Zone ' . $zone;
                        break;
                    }
                }
            }
            $trace = isset($data['colo_trace_url'])
                ? trim((string)$data['colo_trace_url']) : '';
            if ($trace !== '') {
                $err = $this->traceUrlError($trace);
                if ($err !== null) {
                    $validations['group.colo_trace_url'] = $err;
                } elseif ($zone !== ''
                    && !isset($validations['group.zone_name'])) {
                    // 1034 is judged per zone: a trace hostname
                    // outside the group's own zone screens the
                    // wrong zone's permissions. Only checked when
                    // BOTH are pinned -- an empty zone inheriting
                    // the general one with a trace in that zone is
                    // the normal single-zone setup.
                    $host = strtolower((string)(
                        parse_url($trace)['host'] ?? ''));
                    if ($host !== $zone
                        && substr($host, -strlen($zone) - 1)
                            !== '.' . $zone) {
                        $validations['group.colo_trace_url'] =
                            '追踪域名 ' . $host . ' 不属于本组 Zone '
                            . $zone . '（1034 按 zone 判，须填本组 '
                            . 'zone 里的橙云域名）';
                    }
                }
            }
            if (!empty($validations)) {
                return ['result' => 'failed',
                        'validations' => $validations];
            }
        }
        return null;
    }

    public function addGroupAction()
    {
        if ($this->getModel()->groups->group->count() >= self::MAX_GROUPS) {
            return ['result' => 'failed',
                    'validations' => ['group' => '最多 ' . self::MAX_GROUPS . ' 个分组']];
        }
        $invalid = $this->groupValidation();
        if ($invalid !== null) {
            return $invalid;
        }
        return $this->addBase('group', 'groups.group');
    }

    public function setGroupAction($uuid)
    {
        $invalid = $this->groupValidation();
        if ($invalid !== null) {
            return $invalid;
        }
        return $this->setBase('group', 'groups.group', $uuid);
    }

    public function delGroupAction($uuid)
    {
        return $this->delBase('groups.group', $uuid);
    }

    /**
     * Per-group enabled switch (grid rowtoggle, same pattern as
     * schedule entries). Takes effect on the next Apply, which
     * re-renders config.json; scheduled/global rounds then skip
     * disabled groups, the per-group run button still runs one.
     */
    public function toggleGroupAction($uuid, $enabled = null)
    {
        return $this->toggleBase('groups.group', $uuid, $enabled);
    }

    /**
     * Schedule entry grid endpoints: search/get/add/set/del/toggle
     * on schedule.entries.entry (addable daily run times, each with
     * its own enabled switch; sched_enabled stays the master).
     * The dialog form posts fields as entry.<field>.
     */

    public function searchScheduleEntriesAction()
    {
        return $this->searchBase('schedule.entries.entry');
    }

    public function getScheduleEntryAction($uuid = null)
    {
        return $this->getBase('entry', 'schedule.entries.entry', $uuid);
    }

    private function scheduleEntryValidation()
    {
        if ($this->request->isPost() && $this->request->hasPost('entry')) {
            $data = $this->request->getPost('entry');
            if (!is_array($data)) {
                return null;
            }
            $validations = [];
            if (isset($data['run_time'])) {
                $time = trim((string)$data['run_time']);
                if (!preg_match('/^([01][0-9]|2[0-3]):[0-5][0-9]$/', $time)) {
                    $validations['entry.run_time'] =
                        '时间格式须为 HH:MM（00-23:00-59），如 04:00';
                }
            }
            if (isset($data['groups'])) {
                // Group selection: empty = all enabled groups.
                // Every selected name must be an existing group --
                // a stale name (renamed/deleted group) would make
                // the cron round skip it silently, so reject here
                // and let the dialog's stale checkbox be unchecked.
                $known = [];
                foreach ($this->getModel()->groups->group->iterateItems() as $group) {
                    $known[] = trim((string)$group->name);
                }
                foreach (explode(',', (string)$data['groups']) as $name) {
                    $name = trim($name);
                    if ($name === '') {
                        continue;
                    }
                    if (!in_array($name, $known, true)) {
                        $validations['entry.groups'] =
                            '分组 ' . $name . ' 不存在（已改名/删除？取消勾选或先建组）';
                        break;
                    }
                }
            }
            if (!empty($validations)) {
                return ['result' => 'failed',
                        'validations' => $validations];
            }
        }
        return null;
    }

    public function addScheduleEntryAction()
    {
        if ($this->getModel()->schedule->entries->entry->count()
                >= self::MAX_SCHEDULE_ENTRIES) {
            return ['result' => 'failed',
                    'validations' => ['entry' =>
                        '最多 ' . self::MAX_SCHEDULE_ENTRIES . ' 条定时']];
        }
        $invalid = $this->scheduleEntryValidation();
        if ($invalid !== null) {
            return $invalid;
        }
        return $this->addBase('entry', 'schedule.entries.entry');
    }

    public function setScheduleEntryAction($uuid)
    {
        $invalid = $this->scheduleEntryValidation();
        if ($invalid !== null) {
            return $invalid;
        }
        return $this->setBase('entry', 'schedule.entries.entry', $uuid);
    }

    public function delScheduleEntryAction($uuid)
    {
        return $this->delBase('schedule.entries.entry', $uuid);
    }

    public function toggleScheduleEntryAction($uuid, $enabled = null)
    {
        return $this->toggleBase('schedule.entries.entry', $uuid, $enabled);
    }
}
