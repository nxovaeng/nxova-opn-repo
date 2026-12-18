<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Cfst\Migrations;

use OPNsense\Base\BaseModelMigration;

/**
 * 1.11.0: general.log_keep_rounds (default 50, range 10-500).
 * Log/history retention was hardcoded to the newest 10 rounds;
 * with staggered dual groups plus precheck rounds that rolled
 * away within a day. Existing installs sync to the default 50
 * (parent::run()); the backfill below covers any node the sync
 * left empty so retention never falls back to a blank value.
 *
 * Schedule entries also gained sources (precheck entries only:
 * comma-separated source keys, empty = all enabled sources).
 * Existing entries sync to empty, so precheck behaviour is
 * unchanged; the dialog hides group selection for precheck
 * entries and shows source selection instead.
 */
class M1_11_0 extends BaseModelMigration
{
    public function run($model)
    {
        parent::run($model);
        if (trim((string)$model->general->log_keep_rounds) === '') {
            $model->general->log_keep_rounds = '50';
        }
    }
}
