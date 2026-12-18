<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Cfst\Migrations;

use OPNsense\Base\BaseModelMigration;

/**
 * 1.10.0: groups gained an enabled switch (default on). Disabled
 * groups are skipped by scheduled rounds and the global manual
 * round (logged + one history row, no DNS write); the per-group
 * "run this group" button still runs a disabled group on explicit
 * request. Existing groups must stay enabled after upgrade:
 * parent::run() syncs the new node with its default, and the loop
 * below backfills any item the sync left empty, so a pre-1.10.0
 * group never silently turns off.
 *
 * Schedule entries also gained a groups selection (comma-separated
 * group names, empty = all enabled groups). Existing entries sync
 * to empty, so their behaviour is unchanged; selecting groups per
 * entry lets two groups run staggered instead of in one round.
 *
 * COLO precheck: probe.colo_precheck_enabled (default on) +
 * colo_precheck_hours (default 24) and schedule entry mode
 * (round/precheck, existing entries sync to round). The official
 * trace only reads colo into a long-lived per-IP cache; formal
 * rounds screen by cached colo first and probe the own-zone trace
 * only for the surviving subset (1034 judgement).
 */
class M1_10_0 extends BaseModelMigration
{
    public function run($model)
    {
        parent::run($model);
        foreach ($model->groups->group->iterateItems() as $group) {
            if (trim((string)$group->enabled) === '') {
                $group->enabled = '1';
            }
        }
    }
}
