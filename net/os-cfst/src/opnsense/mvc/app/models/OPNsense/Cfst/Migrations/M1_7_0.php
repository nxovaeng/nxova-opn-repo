<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Cfst\Migrations;

use OPNsense\Base\BaseModelMigration;

/**
 * 1.7.0: the official_ranges allowlist default shrank from the full
 * 15 official Cloudflare ranges to the 3 free-plan-usable ranges
 * (104.16.0.0/13, 104.24.0.0/14, 172.64.0.0/13). The other ranges
 * answer Error 1034 on free zones, so candidates from them only
 * wasted TCPing probes. Existing configs still holding the old
 * default verbatim (order/whitespace-insensitive) are moved to the
 * new default; a hand-edited value is left alone, and an empty
 * value keeps meaning "built-in default" (now the new one). Paid /
 * enterprise zones can paste the full 15 ranges back (listed in
 * the field help).
 */
class M1_7_0 extends BaseModelMigration
{
    private static $oldDefault = [
        '173.245.48.0/20', '103.21.244.0/22', '103.22.200.0/22',
        '103.31.4.0/22', '141.101.64.0/18', '108.162.192.0/18',
        '190.93.240.0/20', '188.114.96.0/20', '197.234.240.0/22',
        '198.41.128.0/17', '162.158.0.0/16', '104.16.0.0/13',
        '104.24.0.0/14', '172.64.0.0/13', '131.0.72.0/22',
    ];

    private static $newDefault = '104.16.0.0/13,104.24.0.0/14,172.64.0.0/13';

    public function run($model)
    {
        parent::run($model);
        $current = trim((string)$model->probe->official_ranges);
        if ($current === '') {
            return; // empty = built-in default, already the new one
        }
        $parts = array_filter(array_map(
            'trim',
            preg_split('/[,\s]+/', $current)
        ));
        sort($parts);
        $old = self::$oldDefault;
        sort($old);
        if ($parts === $old) {
            $model->probe->official_ranges = self::$newDefault;
        }
    }
}
