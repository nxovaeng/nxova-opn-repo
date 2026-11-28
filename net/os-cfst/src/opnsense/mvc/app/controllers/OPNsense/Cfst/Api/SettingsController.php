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
}
