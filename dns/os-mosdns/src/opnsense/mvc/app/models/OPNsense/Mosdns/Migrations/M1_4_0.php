<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Mosdns\Migrations;

use OPNsense\Base\BaseModelMigration;

/**
 * 1.4.0: general gained block_https_rr (default off). When on, the
 * rendered config answers HTTPS RR queries (qtype 65) with an empty
 * response, stripping the ECH config so browsers fall back to
 * plaintext SNI and xray domain rules match again.
 * No data to move: parent::run() syncs the new node with its
 * default; existing configs keep current behaviour until the
 * user turns it on.
 */
class M1_4_0 extends BaseModelMigration
{
    public function run($model)
    {
        parent::run($model);
    }
}
