<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Cfst;

use OPNsense\Base\IndexController as BaseIndexController;

class IndexController extends BaseIndexController
{
    public function indexAction()
    {
        $this->view->generalForm = $this->getForm('general');
        $this->view->groupsForm = $this->getForm('groups');
        $this->view->probeForm = $this->getForm('probe');
        $this->view->poolForm = $this->getForm('pool');
        $this->view->scheduleForm = $this->getForm('schedule');
        $this->view->scheduleEntryForm = $this->getForm('schedule_entry');
        $this->view->pick('OPNsense/Cfst/index');
    }
}
