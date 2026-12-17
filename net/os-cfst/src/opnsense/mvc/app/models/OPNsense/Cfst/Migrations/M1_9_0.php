<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Cfst\Migrations;

use OPNsense\Base\BaseModelMigration;

/**
 * 1.9.0: local clean (本地拉取清洗 MVP). probe gained
 * local_clean_enabled (default on), fetch_proxy_url (preset
 * socks5://127.0.0.1:10808), use_domain_list (default on) and
 * domain_list_url (cfpool VPS789 domain-passthrough pool).
 * No data to move: parent::run() syncs the new nodes with
 * defaults; existing configs get local clean on upgrade
 * (proxy fetch falls back to direct when unreachable).
 */
class M1_9_0 extends BaseModelMigration
{
    public function run($model)
    {
        parent::run($model);
    }
}
