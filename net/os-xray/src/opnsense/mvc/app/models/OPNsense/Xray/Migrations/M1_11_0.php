<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Xray\Migrations;

use OPNsense\Base\BaseModelMigration;

/**
 * 1.11.0: backfill xhttp_mode (added in 1.10.0) from the mode the
 * importer stored in params. Nodes imported before the field
 * existed migrated to the field default 'auto', and the generator
 * treats an explicit 'auto' as negotiate (it must not resurrect
 * the params value), so those nodes silently lost their
 * subscription-specified mode until the next subscription update.
 * Fill the field from params when it is still auto/empty and
 * params carries a legal mode; a concrete value already chosen
 * (by import or by hand) is left alone, as are nodes without a
 * legal params mode. Runs the same whether the box already
 * migrated to 1.10.0 or jumps straight from an older version:
 * parent::run() first syncs the model to the new XML (filling
 * the auto default), then the backfill reads params, which the
 * sync does not touch.
 */
class M1_11_0 extends BaseModelMigration
{
    public function run($model)
    {
        parent::run($model);
        foreach ($model->nodes->node->iterateItems() as $node) {
            $current = strtolower(trim((string)$node->xhttp_mode));
            if ($current !== '' && $current !== 'auto') {
                continue; // concrete mode already set, never overwrite
            }
            $params = json_decode((string)$node->params, true);
            if (!is_array($params)) {
                continue;
            }
            $mode = $params['streamSettings']['xhttpSettings']['mode']
                ?? $params['xhttpSettings']['mode']
                ?? $params['mode']
                ?? null;
            if (is_string($mode)) {
                $mode = strtolower(trim($mode));
                if (in_array($mode, ['packet-up', 'stream-up', 'stream-one'], true)) {
                    $node->xhttp_mode = $mode;
                }
            }
        }
    }
}
