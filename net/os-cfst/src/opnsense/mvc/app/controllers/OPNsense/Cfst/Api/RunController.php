<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Cfst\Api;

use OPNsense\Base\ApiControllerBase;
use OPNsense\Core\Backend;

class RunController extends ApiControllerBase
{
    /**
     * Start one full round in the background (candidates -> tcping ->
     * speed probe -> decide -> optional DNS update -> history). The
     * round takes a few minutes, longer than configd's ~120s action
     * timeout, so the configd action only starts it detached and
     * returns {"result": "started"} at once; the UI polls the history
     * API until the new row appears. POST /api/cfst/run/run
     * Optional POST field group=<name>: run only that group (the
     * per-row button; a disabled group still runs on this explicit
     * request). Empty = all enabled groups. The starter pre-flights
     * the name against the applied config and fails at once when it
     * is unknown, instead of leaving the UI polling.
     */
    public function runAction()
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed', 'error' => '需要 POST'];
        }
        $group = trim((string)$this->request->getPost('group', 'string', ''));
        if ($group !== ''
            && (strlen($group) > 64
                || preg_match('/[\x00-\x1F\x7F]/', $group))) {
            return ['result' => 'failed', 'error' => '分组名无效'];
        }
        $backend = new Backend();
        $raw = trim($backend->configdpRun('cfst run', [$group]));
        $data = json_decode($raw, true);
        if (!is_array($data)) {
            return ['result' => 'failed', 'error' => $raw !== '' ? $raw : '本轮无输出'];
        }
        return $data;
    }

    /**
     * Start a COLO precheck round in the background: build pool +
     * TCPing + official-domain trace, force-refreshing the
     * long-lived precheck cache (colo grouping only, no 1034
     * judgement, no speed probe, no DNS write). Same async +
     * history-poll contract as runAction.
     * POST /api/cfst/run/precheck
     */
    public function precheckAction()
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed', 'error' => '需要 POST'];
        }
        $backend = new Backend();
        $raw = trim($backend->configdRun('cfst precheck'));
        $data = json_decode($raw, true);
        if (!is_array($data)) {
            return ['result' => 'failed', 'error' => $raw !== '' ? $raw : '本轮无输出'];
        }
        return $data;
    }

    /**
     * Whether a round is currently running: non-blocking flock probe
     * on /var/db/cfst/run.lock via configd. GET /api/cfst/run/status
     * -> {"running": bool}
     */
    public function statusAction()
    {
        $backend = new Backend();
        $raw = trim($backend->configdRun('cfst status'));
        $data = json_decode($raw, true);
        if (!is_array($data)) {
            return ['running' => false, 'error' => $raw !== '' ? $raw : '本轮无输出'];
        }
        return $data;
    }

    /**
     * Run log: without parameters, the tail of the newest per-round
     * log for the manual-run live panel (polled every 15s).
     * With ?run=<run_id>, the full log of that round (history tab).
     * GET /api/cfst/run/log[?run=...] -> {"lines", "total", "run_id"}
     */
    public function logAction()
    {
        $run = trim((string)$this->request->get('run', 'string', ''));
        if ($run !== '' && !preg_match(
                '/^\d{8}-\d{6}-(full|latency)-(manual|cron)(-\d+)?$/', $run)) {
            return ['lines' => [], 'total' => 0, 'run_id' => '',
                    'error' => 'run_id 格式无效'];
        }
        $backend = new Backend();
        $raw = trim($backend->configdpRun('cfst log', [$run !== '' ? $run : '80']));
        $data = json_decode($raw, true);
        if (!is_array($data) || !isset($data['lines'])) {
            return ['lines' => [], 'total' => 0,
                    'error' => $raw !== '' ? $raw : '日志无输出'];
        }
        return $data;
    }

    /**
     * Clear the latency cache (latency_cache.json, incl. dead-IP
     * cooldown marks) so the next round TCPings the full pool.
     * The path is fixed in cleanup.py; the frontend sends no path.
     * Refused while a round is running. POST /api/cfst/run/clearCache
     */
    public function clearCacheAction()
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed', 'error' => '需要 POST'];
        }
        $backend = new Backend();
        $raw = trim($backend->configdRun('cfst clearcache'));
        $data = json_decode($raw, true);
        if (!is_array($data)) {
            return ['result' => 'failed', 'error' => $raw !== '' ? $raw : '清理无输出'];
        }
        return $data;
    }

    /**
     * Clear all per-round log files and history.jsonl. The paths
     * are fixed in cleanup.py; the frontend sends no path.
     * Refused while a round is running. POST /api/cfst/run/clearLogs
     */
    public function clearLogsAction()
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed', 'error' => '需要 POST'];
        }
        $backend = new Backend();
        $raw = trim($backend->configdRun('cfst clearlogs'));
        $data = json_decode($raw, true);
        if (!is_array($data)) {
            return ['result' => 'failed', 'error' => $raw !== '' ? $raw : '清理无输出'];
        }
        return $data;
    }

    /**
     * Candidate pool for the IP池 tab, filtered by ISP.
     * GET /api/cfst/run/pool?isp=ct&current=&rowCount=&searchPhrase=
     * -> {"rows": [...], "total": N, "current": N, "ts": N}.
     * Rows: {ip, latency, loss, isp[], source}, latency-ascending
     * (unqualified last). The pool is persisted to pool.json by
     * run_cfst.py each round; before the first round it is empty.
     * Filter semantics = filter_by_isp: isp=all passes everything,
     * otherwise IPs tagged 'all' or with the isp tag (untagged IPs
     * are stored as ["all"]).
     */
    public function poolAction()
    {
        $isp = trim((string)$this->request->get('isp', 'string', 'all'));
        if (!in_array($isp, ['all', 'ct', 'cu', 'cm'], true)) {
            $isp = 'all';
        }
        $current = max(1, (int)$this->request->get('current', 'int', 1));
        $rowCount = (int)$this->request->get('rowCount', 'int', 50);
        $phrase = trim((string)$this->request->get('searchPhrase', 'string', ''));
        $backend = new Backend();
        $raw = trim($backend->configdpRun('cfst pool', [$isp]));
        $data = json_decode($raw, true);
        $rows = (is_array($data) && isset($data['ips'])) ? $data['ips'] : [];
        $ts = (is_array($data) && isset($data['ts'])) ? (int)$data['ts'] : 0;
        if ($phrase !== '') {
            $tokens = array_filter(explode(' ', strtolower($phrase)));
            $rows = array_values(array_filter($rows, function ($row) use ($tokens) {
                $hay = strtolower(json_encode($row));
                foreach ($tokens as $tok) {
                    if (strpos($hay, $tok) === false) {
                        return false;
                    }
                }
                return true;
            }));
        }
        $total = count($rows);
        if ($rowCount === -1) {
            $rowCount = $total > 0 ? $total : 1;
        } else {
            $rowCount = max(1, min(200, $rowCount));
        }
        $offset = ($current - 1) * $rowCount;
        $page = array_slice($rows, $offset, $rowCount);
        return [
            'rows' => $page,
            'rowCount' => count($page),
            'total' => $total,
            'current' => $current,
            'ts' => $ts,
        ];
    }

    /**
     * History for the bootgrid: last rows first, bootgrid paging shape.
     * GET /api/cfst/run/history?current=&rowCount=&searchPhrase=
     * (rowCount -1 = all, capped at 500).
     */
    public function historyAction()
    {
        $current = max(1, (int)$this->request->get('current', 'int', 1));
        $rowCount = (int)$this->request->get('rowCount', 'int', 50);
        $phrase = trim((string)$this->request->get('searchPhrase', 'string', ''));
        $backend = new Backend();
        $raw = trim($backend->configdpRun('cfst history', ['500']));
        $rows = json_decode($raw, true);
        if (!is_array($rows)) {
            $rows = [];
        }
        if ($phrase !== '') {
            $tokens = array_filter(explode(' ', strtolower($phrase)));
            $rows = array_values(array_filter($rows, function ($row) use ($tokens) {
                $hay = strtolower(json_encode($row));
                foreach ($tokens as $tok) {
                    if (strpos($hay, $tok) === false) {
                        return false;
                    }
                }
                return true;
            }));
        }
        $total = count($rows);
        if ($rowCount === -1) {
            $rowCount = $total > 0 ? $total : 1;
        } else {
            $rowCount = max(1, min(100, $rowCount));
        }
        $offset = ($current - 1) * $rowCount;
        $page = array_slice($rows, $offset, $rowCount);
        return [
            'rows' => $page,
            'rowCount' => count($page),
            'total' => $total,
            'current' => $current,
        ];
    }
}
