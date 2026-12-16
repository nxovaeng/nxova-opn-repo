<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Cfst\Migrations;

use OPNsense\Base\BaseModelMigration;

/**
 * 1.8.0: groups gained an optional colo_trace_url override (empty =
 * inherit the global probe.colo_trace_url, then the derived trace
 * URL; same inherit pattern as group zone_name / colo_filter).
 * Error 1034 is judged per zone, so a group writing into its own
 * zone needs a trace hostname inside that zone. No data to move:
 * existing groups simply have no colo_trace_url node yet and keep
 * using the global trace exactly as before.
 */
class M1_8_0 extends BaseModelMigration
{
    public function run($model)
    {
        parent::run($model);
    }
}
