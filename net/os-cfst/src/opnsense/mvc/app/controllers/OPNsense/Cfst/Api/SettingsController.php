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

    public function addGroupAction()
    {
        if ($this->getModel()->groups->group->count() >= self::MAX_GROUPS) {
            return ['result' => 'failed',
                    'validations' => ['group' => '最多 ' . self::MAX_GROUPS . ' 个分组']];
        }
        return $this->addBase('group', 'groups.group');
    }

    public function setGroupAction($uuid)
    {
        return $this->setBase('group', 'groups.group', $uuid);
    }

    public function delGroupAction($uuid)
    {
        return $this->delBase('groups.group', $uuid);
    }
}
