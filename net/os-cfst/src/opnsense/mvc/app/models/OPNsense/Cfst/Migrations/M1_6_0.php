<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Cfst\Migrations;

use OPNsense\Base\BaseModelMigration;

/**
 * 1.6.0: groups gained an optional zone_name override (empty =
 * inherit the general cf_zone_name/cf_zone_id, same inherit pattern
 * as group test_url / colo_filter). No data to move: existing
 * groups simply have no zone_name node yet and keep writing to the
 * general zone exactly as before.
 */
class M1_6_0 extends BaseModelMigration
{
    public function run($model)
    {
        parent::run($model);
    }
}
