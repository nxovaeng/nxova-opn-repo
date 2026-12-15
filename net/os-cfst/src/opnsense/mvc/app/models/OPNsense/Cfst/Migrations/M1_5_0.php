<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Cfst\Migrations;

use OPNsense\Base\BaseModelMigration;
use OPNsense\Core\Config;

/**
 * 1.5.0: schedule went from two fixed fields (run_time_1/run_time_2)
 * to an addable list (schedule.entries.entry[]: enabled + run_time).
 * Migrate the legacy pair into two enabled entries; the master
 * sched_enabled switch keeps its meaning. speed_streams (multi-stream
 * probe) was removed in the same version: parent::run() drops the
 * unknown node, a leftover value is simply ignored.
 */
class M1_5_0 extends BaseModelMigration
{
    public function run($model)
    {
        // Read the legacy pair from the raw config first: after
        // parent::run() syncs the model to the new XML the old
        // nodes are gone.
        $legacy = [];
        $cfg = Config::getInstance()->object();
        if (isset($cfg->OPNsense->cfst->schedule)) {
            $sched = $cfg->OPNsense->cfst->schedule;
            foreach (['run_time_1' => '04:00', 'run_time_2' => '20:15'] as $field => $default) {
                $value = isset($sched->$field) ? trim((string)$sched->$field) : '';
                $legacy[] = preg_match('/^([01][0-9]|2[0-3]):[0-5][0-9]$/', $value)
                    ? $value : $default;
            }
        }
        parent::run($model);
        if (!empty($legacy) && $model->schedule->entries->entry->count() == 0) {
            foreach ($legacy as $time) {
                $entry = $model->schedule->entries->entry->add();
                if ($entry !== null) {
                    $entry->enabled = '1';
                    $entry->run_time = $time;
                }
            }
        }
    }
}
