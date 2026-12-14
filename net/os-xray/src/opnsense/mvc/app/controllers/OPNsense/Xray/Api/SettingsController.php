<?php

/* Copyright (C) 2026 nxovaeng
 * All rights reserved.
 */

namespace OPNsense\Xray\Api;

use OPNsense\Base\ApiMutableModelControllerBase;
use OPNsense\Core\Backend;

class SettingsController extends ApiMutableModelControllerBase
{
    protected static $internalModelName = 'xray';
    protected static $internalModelClass = '\OPNsense\Xray\Xray';

    /**
     * Find an ArrayField item by its container uuid (iterateItems keys).
     */
    private function findByUuid($collection, $uuid)
    {
        foreach ($collection->iterateItems() as $key => $item) {
            if ($key === $uuid) {
                return $item;
            }
        }
        return null;
    }

    /**
     * Outbound values that are NOT node tags: '' and 'proxy-default' mean
     * the active node, 'direct'/'block' are generator builtins, 'dns-out'
     * is a legacy value no template emits. A rule pointing at one of
     * these never references a node, so node deletion/rename must not
     * rewrite it (and a node literally tagged e.g. 'direct' cannot be
     * referenced unambiguously anyway).
     * general.default_outbound needs no handling here: it is an
     * OptionField limited to proxy-default/direct/block, never a node
     * tag. The only node references in the model are rules'
     * outbound_tag (by tag) and general.active_node (by uuid).
     */
    private function builtinOutbounds()
    {
        return ['', 'direct', 'block', 'dns-out', 'proxy-default'];
    }

    /**
     * Tags that still resolve to an ENABLED node. The generator only
     * emits outbounds for enabled nodes, so a rule pointing at a
     * disabled node's tag dangles exactly like one pointing at a
     * deleted node. $excludeUuids drops nodes that are about to be
     * removed/renamed from the resolution set.
     */
    private function enabledNodeTags($mdl, $excludeUuids = [])
    {
        $tags = [];
        foreach ($mdl->nodes->node->iterateItems() as $nodeUuid => $node) {
            if ((string)$node->enabled != '1') {
                continue;
            }
            if (in_array($nodeUuid, $excludeUuids, true)) {
                continue;
            }
            $tags[(string)$node->tag] = true;
        }
        return $tags;
    }

    private function describeRule($uuid, $rule)
    {
        return [
            'uuid' => $uuid,
            'type' => (string)$rule->type,
            'values' => (string)$rule->type === 'inbound'
                ? (string)$rule->inbound_tag : (string)$rule->values,
            'outbound_tag' => (string)$rule->outbound_tag,
            'enabled' => (string)$rule->enabled,
        ];
    }

    /**
     * Rules that would dangle if nodes carrying $removedTags (tag => true)
     * disappeared: they reference a removed tag that no remaining enabled
     * node carries. Disabled rules count too - re-enabling one later
     * must not resurrect a dangling reference. $excludeUuids are the
     * nodes being removed (not yet deleted from the model).
     */
    private function danglingRules($mdl, $removedTags, $excludeUuids = [])
    {
        $remaining = $this->enabledNodeTags($mdl, $excludeUuids);
        $builtins = $this->builtinOutbounds();
        $out = [];
        foreach ($mdl->rules->rule->iterateItems() as $ruleUuid => $rule) {
            $t = (string)$rule->outbound_tag;
            if (!isset($removedTags[$t]) || in_array($t, $builtins, true)
                || isset($remaining[$t])) {
                continue;
            }
            $out[] = $this->describeRule($ruleUuid, $rule);
        }
        return $out;
    }

    /**
     * Fix rules left dangling by node removal. The nodes must already be
     * deleted from the model. Mode 'default' rewrites the rule outbound
     * to '' (default/active node: traffic stays proxied, never silently
     * direct); mode 'delete_rules' deletes the referencing rules.
     * Returns counts plus the affected rule descriptions.
     */
    private function handleRemovedNodeRefs($mdl, $removedTags, $mode)
    {
        $dangling = $this->danglingRules($mdl, $removedTags);
        $rewritten = 0;
        $deleted = 0;
        foreach ($dangling as $desc) {
            if ($mode === 'delete_rules') {
                if ($mdl->rules->rule->del($desc['uuid'])) {
                    $deleted++;
                }
            } else {
                $rule = $this->findByUuid($mdl->rules->rule, $desc['uuid']);
                if ($rule != null) {
                    $rule->outbound_tag = '';
                    $rewritten++;
                }
            }
        }
        return ['rewritten' => $rewritten, 'deleted_rules' => $deleted,
                'rules' => $dangling];
    }

    /**
     * Remap rule references after node tag renames ($renameMap old => new,
     * $renamedUuids the renamed nodes). Single pass with one map lookup
     * per rule, so tag swaps (A->B, B->A) and chains (A->B, B->C) map
     * each rule to its own node's new tag exactly once. A rule is left
     * alone when another enabled node still carries the old tag (it
     * still resolves; with duplicate tags the reference was ambiguous
     * to begin with). Renames to/from a builtin outbound name are not
     * remapped by callers: the old tag is treated as removed instead.
     * Returns ['remapped' => n, 'remapped_enabled' => n].
     */
    private function remapRenamedNodeRefs($mdl, $renameMap, $renamedUuids)
    {
        if (empty($renameMap)) {
            return ['remapped' => 0, 'remapped_enabled' => 0];
        }
        $remaining = $this->enabledNodeTags($mdl, $renamedUuids);
        $builtins = $this->builtinOutbounds();
        $remapped = 0;
        $remappedEnabled = 0;
        foreach ($mdl->rules->rule->iterateItems() as $rule) {
            $t = (string)$rule->outbound_tag;
            if (!isset($renameMap[$t]) || in_array($t, $builtins, true)
                || isset($remaining[$t])) {
                continue;
            }
            $rule->outbound_tag = $renameMap[$t];
            $remapped++;
            if ((string)$rule->enabled == '1') {
                $remappedEnabled++;
            }
        }
        return ['remapped' => $remapped, 'remapped_enabled' => $remappedEnabled];
    }

    /**
     * Persist the whole model in one save. Deletion paths mutate
     * subscriptions + nodes + rules + active_node together; saving via
     * delBase first and the cascade second (the old delSubscription)
     * left a window where the subscription deletion was already on disk
     * but a failure in the second, validation-enabled serialize lost
     * the node deletions - orphan nodes with a dead sub_id. Validation
     * is disabled like delBase's own save(false, true): a deletion must
     * not be blocked by an unrelated changed field.
     */
    private function saveModel($mdl)
    {
        $mdl->serializeToConfig(false, true);
        \OPNsense\Core\Config::getInstance()->save();
    }

    /**
     * Search nodes/inbounds/rules/subscriptions (bootgrid).
     * GET /api/xray/settings/searchNodes etc. are auto-provided by
     * ApiMutableModelControllerBase via getModel()->nodes->... ?
     * We expose explicit search wrappers for the grids.
     */
    public function searchNodesAction()
    {
        return $this->searchBase('nodes.node');
    }

    public function searchInboundsAction()
    {
        $result = $this->searchBase('inbounds.inbound');
        // Built-in fixed inbounds are generated, not model items, so
        // append them as display rows. The builtin flag hides their
        // edit/delete buttons and their toggle switch in the grid;
        // the generator still emits them unchanged.
        $builtins = [
            ['uuid' => 'builtin-tun2socks-in', 'enabled' => '1', 'tag' => 'tun2socks-in',
             'protocol' => 'socks', 'listen' => '127.0.0.1', 'port' => '10808', 'builtin' => '1'],
            ['uuid' => 'builtin-mosdns-in', 'enabled' => '1', 'tag' => 'mosdns-in',
             'protocol' => 'dokodemo-door', 'listen' => '127.0.0.1', 'port' => '10853', 'builtin' => '1'],
        ];
        $phrase = trim($this->request->get('searchPhrase', 'string', ''));
        if ($phrase !== '') {
            $tokens = array_filter(explode(' ', $phrase));
            $builtins = array_values(array_filter($builtins, function ($row) use ($tokens) {
                $hay = strtolower(implode(' ', $row));
                foreach ($tokens as $tok) {
                    if (strpos($hay, strtolower($tok)) === false) {
                        return false;
                    }
                }
                return true;
            }));
        }
        $result['rows'] = array_merge($result['rows'], $builtins);
        $result['total'] = ($result['total'] ?? 0) + count($builtins);
        $result['rowCount'] = count($result['rows']);
        return $result;
    }

    public function searchRulesAction()
    {
        // Grid default = execution order (priority ascending, matching
        // the generator's sort). A column-header sort from the request
        // overrides this default.
        return $this->searchBase('rules.rule', null, 'order');
    }

    public function searchSubscriptionsAction()
    {
        return $this->searchBase('subscriptions.subscription');
    }

    public function getNodeAction($uuid = null)
    {
        return $this->getBase('node', 'nodes.node', $uuid);
    }

    public function addNodeAction()
    {
        return $this->addBase('node', 'nodes.node');
    }

    public function setNodeAction($uuid)
    {
        \OPNsense\Core\Config::getInstance()->lock();
        $mdl = $this->getModel();
        $node = $this->findByUuid($mdl->nodes->node, $uuid);
        $oldTag = $node != null ? (string)$node->tag : null;
        $result = $this->setBase('node', 'nodes.node', $uuid);
        // Manual rename is the same dangling-reference class as a
        // subscription rename: rules reference the node by tag, so follow
        // the rename instead of leaving them pointing at a dead tag.
        if (($result['result'] ?? '') === 'saved' && $oldTag !== null) {
            $node = $this->findByUuid($mdl->nodes->node, $uuid);
            $newTag = $node != null ? (string)$node->tag : $oldTag;
            if ($newTag !== $oldTag) {
                $builtins = $this->builtinOutbounds();
                if (!in_array($oldTag, $builtins, true)
                    && !in_array($newTag, $builtins, true)) {
                    $remap = $this->remapRenamedNodeRefs(
                        $mdl, [$oldTag => $newTag], [$uuid]);
                    $result['rules_remapped'] = $remap['remapped'];
                } else {
                    // renamed to/from a builtin name: the old tag is gone
                    // as a node reference, rewrite rules to the default
                    // node rather than silently retargeting them at the
                    // builtin (e.g. 'direct').
                    $fix = $this->handleRemovedNodeRefs(
                        $mdl, [$oldTag => true], 'default');
                    $result['rules_rewritten'] = $fix['rewritten'];
                }
                if (($result['rules_remapped'] ?? 0) > 0
                    || ($result['rules_rewritten'] ?? 0) > 0) {
                    $this->saveModel($mdl);
                }
            }
        }
        return $result;
    }

    /**
     * Delete node(s). $uuid may be comma-separated (bootgrid batch
     * delete, same convention as delBase). Body param mode decides what
     * happens to references: '' refuses the deletion when routing rules
     * or the active node reference a node being deleted (the UI prompts
     * with the rule list first, see nodeRefsAction; a direct API delete
     * can therefore never leave a dangling reference), 'default'
     * rewrites referencing rules to the default node, 'delete_rules'
     * deletes them. Either mode clears active_node if it was deleted.
     */
    public function delNodeAction($uuid)
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed'];
        }
        $mode = (string)$this->request->getPost('mode', 'string', '');
        \OPNsense\Core\Config::getInstance()->lock();
        $mdl = $this->getModel();
        $uuids = array_filter(array_map('trim', explode(',', (string)$uuid)));
        $targets = [];
        $removedTags = [];
        foreach ($uuids as $u) {
            $node = $this->findByUuid($mdl->nodes->node, $u);
            if ($node != null) {
                $targets[] = $u;
                $removedTags[(string)$node->tag] = true;
            }
        }
        if (empty($targets)) {
            return ['result' => 'not found'];
        }
        $activeUuid = (string)$mdl->general->active_node;
        $isActive = $activeUuid !== '' && in_array($activeUuid, $targets, true);
        $dangling = $this->danglingRules($mdl, $removedTags, $targets);
        if ($mode !== 'default' && $mode !== 'delete_rules'
            && (!empty($dangling) || $isActive)) {
            return [
                'result' => 'failed',
                'referenced' => true,
                'is_active' => $isActive,
                'rules' => $dangling,
                'error' => '节点被路由规则或活动节点引用，未删除；'
                    . '请先处理引用，或带 mode=default / mode=delete_rules 删除。',
            ];
        }
        foreach ($targets as $u) {
            $mdl->nodes->node->del($u);
        }
        $fix = $this->handleRemovedNodeRefs(
            $mdl, $removedTags, $mode === 'delete_rules' ? 'delete_rules' : 'default');
        $activeCleared = false;
        if ($isActive) {
            $mdl->general->active_node = '';
            $activeCleared = true;
        }
        $this->saveModel($mdl);
        return [
            'result' => 'deleted',
            'nodes_deleted' => count($targets),
            'rules_rewritten' => $fix['rewritten'],
            'rules_deleted' => $fix['deleted_rules'],
            'active_cleared' => $activeCleared,
        ];
    }

    /**
     * Reference check for the delete prompts (read-only). Body:
     * {uuids: [node uuid...]} and/or {subscriptions: [sub uuid...]}.
     * Returns the nodes that would be deleted, the routing rules that
     * would dangle, and whether the active node is among them, so the
     * UI can list exactly what a deletion affects before asking.
     */
    public function nodeRefsAction()
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed'];
        }
        $mdl = $this->getModel();
        $uuids = $this->request->getPost('uuids');
        $uuids = is_array($uuids) ? $uuids
            : array_filter(array_map('trim', explode(',', (string)$uuids)));
        $subs = $this->request->getPost('subscriptions');
        $subs = is_array($subs) ? $subs
            : array_filter(array_map('trim', explode(',', (string)$subs)));
        $subNames = [];
        foreach ($mdl->subscriptions->subscription->iterateItems() as $subUuid => $sub) {
            $subNames[$subUuid] = (string)$sub->name;
        }
        $activeUuid = (string)$mdl->general->active_node;
        $nodes = [];
        $targetUuids = [];
        $removedTags = [];
        foreach ($mdl->nodes->node->iterateItems() as $nodeUuid => $node) {
            if (!in_array($nodeUuid, $uuids, true)
                && !in_array((string)$node->sub_id, $subs, true)) {
                continue;
            }
            $targetUuids[] = $nodeUuid;
            $removedTags[(string)$node->tag] = true;
            $subId = (string)$node->sub_id;
            $nodes[] = [
                'uuid' => $nodeUuid,
                'tag' => (string)$node->tag,
                'sub_id' => $subId,
                'source' => ($subId === '' || $subId === 'manual')
                    ? '手动' : ($subNames[$subId] ?? '订阅已删除'),
                'is_active' => $nodeUuid === $activeUuid,
            ];
        }
        return [
            'result' => 'ok',
            'nodes' => $nodes,
            'node_count' => count($nodes),
            'rules' => $this->danglingRules($mdl, $removedTags, $targetUuids),
            'is_active' => $activeUuid !== ''
                && in_array($activeUuid, $targetUuids, true),
        ];
    }

    public function toggleNodeAction($uuid, $enabled = null)
    {
        return $this->toggleBase('nodes.node', $uuid, $enabled);
    }

    public function getInboundAction($uuid = null)
    {
        return $this->getBase('inbound', 'inbounds.inbound', $uuid);
    }

    public function addInboundAction()
    {
        return $this->addBase('inbound', 'inbounds.inbound');
    }

    public function setInboundAction($uuid)
    {
        return $this->setBase('inbound', 'inbounds.inbound', $uuid);
    }

    public function delInboundAction($uuid)
    {
        if (strpos($uuid, 'builtin-') === 0) {
            return ['status' => 'failed', 'status_msg' => '内置入站不可删除'];
        }
        return $this->delBase('inbounds.inbound', $uuid);
    }

    public function toggleInboundAction($uuid, $enabled = null)
    {
        if (strpos($uuid, 'builtin-') === 0) {
            return ['status' => 'failed', 'status_msg' => '内置入站不可修改'];
        }
        return $this->toggleBase('inbounds.inbound', $uuid, $enabled);
    }

    public function getRuleAction($uuid = null)
    {
        return $this->getBase('rule', 'rules.rule', $uuid);
    }

    public function addRuleAction()
    {
        return $this->addBase('rule', 'rules.rule');
    }

    public function setRuleAction($uuid)
    {
        return $this->setBase('rule', 'rules.rule', $uuid);
    }

    public function delRuleAction($uuid)
    {
        return $this->delBase('rules.rule', $uuid);
    }

    public function toggleRuleAction($uuid, $enabled = null)
    {
        return $this->toggleBase('rules.rule', $uuid, $enabled);
    }

    public function getSubscriptionAction($uuid = null)
    {
        return $this->getBase('subscription', 'subscriptions.subscription', $uuid);
    }

    public function addSubscriptionAction()
    {
        return $this->addBase('subscription', 'subscriptions.subscription');
    }

    /**
     * Delete subscription(s) AND their nodes, in one save. $uuid may be
     * comma-separated (bootgrid batch delete). The old implementation
     * called delBase first (which saved the subscription deletion to
     * disk immediately), then cascaded to nodes and saved again with
     * validation enabled, gated on the subscription row being found:
     * a comma-joined batch uuid never matched findByUuid, and any
     * failure in the second serialize lost the node deletions, leaving
     * orphan nodes whose sub_id points at a deleted subscription.
     * Nodes are matched by sub_id whether or not the subscription row
     * still exists, so deleting by a dead subscription uuid also
     * cleans up its orphans. Reference handling matches delNode:
     * mode '' refuses when rules/active reference the cascaded nodes,
     * 'default' rewrites those rules to the default node,
     * 'delete_rules' deletes them; active_node is cleared if deleted.
     */
    public function delSubscriptionAction($uuid)
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed'];
        }
        $mode = (string)$this->request->getPost('mode', 'string', '');
        \OPNsense\Core\Config::getInstance()->lock();
        $mdl = $this->getModel();
        $subUuids = array_filter(array_map('trim', explode(',', (string)$uuid)));
        // collect first, delete after: never mutate while iterating
        $nodeUuids = [];
        $removedTags = [];
        foreach ($mdl->nodes->node->iterateItems() as $nodeUuid => $node) {
            if (in_array((string)$node->sub_id, $subUuids, true)) {
                $nodeUuids[] = $nodeUuid;
                $removedTags[(string)$node->tag] = true;
            }
        }
        $existingSubs = [];
        foreach ($subUuids as $u) {
            if ($this->findByUuid($mdl->subscriptions->subscription, $u) != null) {
                $existingSubs[] = $u;
            }
        }
        if (empty($existingSubs) && empty($nodeUuids)) {
            return ['result' => 'not found'];
        }
        $activeUuid = (string)$mdl->general->active_node;
        $isActive = $activeUuid !== '' && in_array($activeUuid, $nodeUuids, true);
        $dangling = $this->danglingRules($mdl, $removedTags, $nodeUuids);
        if ($mode !== 'default' && $mode !== 'delete_rules'
            && (!empty($dangling) || $isActive)) {
            return [
                'result' => 'failed',
                'referenced' => true,
                'is_active' => $isActive,
                'node_count' => count($nodeUuids),
                'rules' => $dangling,
                'error' => '该订阅的节点被路由规则或活动节点引用，未删除；'
                    . '请先处理引用，或带 mode=default / mode=delete_rules 删除。',
            ];
        }
        foreach ($existingSubs as $u) {
            $mdl->subscriptions->subscription->del($u);
        }
        foreach ($nodeUuids as $u) {
            $mdl->nodes->node->del($u);
        }
        $fix = $this->handleRemovedNodeRefs(
            $mdl, $removedTags, $mode === 'delete_rules' ? 'delete_rules' : 'default');
        $activeCleared = false;
        if ($isActive) {
            $mdl->general->active_node = '';
            $activeCleared = true;
        }
        $this->saveModel($mdl);
        return [
            'result' => 'deleted',
            'subscriptions_deleted' => count($existingSubs),
            'nodes_deleted' => count($nodeUuids),
            'rules_rewritten' => $fix['rewritten'],
            'rules_deleted' => $fix['deleted_rules'],
            'active_cleared' => $activeCleared,
        ];
    }

    /**
     * Set the default (active) node by uuid.
     */
    public function setActiveNodeAction($uuid)
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed'];
        }
        $mdl = $this->getModel();
        $node = $this->findByUuid($mdl->nodes->node, $uuid);
        if ($node == null) {
            return ['result' => 'failed', 'error' => 'node not found'];
        }
        $mdl->general->active_node = $uuid;
        $mdl->serializeToConfig();
        \OPNsense\Core\Config::getInstance()->save();
        return ['result' => 'saved'];
    }

    /**
     * Return the active node (uuid + tag). POST-friendly replacement for
     * reading settings/get: ApiMutableModelControllerBase::getAction only
     * returns data for GET, so a POST via ajaxCall returns [] and the
     * nodes page banner/star could never resolve the active node.
     */
    public function getActiveNodeAction()
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed'];
        }
        $mdl = $this->getModel();
        $uuid = (string)$mdl->general->active_node;
        $tag = '';
        if ($uuid !== '') {
            $node = $this->findByUuid($mdl->nodes->node, $uuid);
            if ($node != null) {
                $tag = (string)$node->tag;
            }
        }
        return ['result' => 'ok', 'uuid' => $uuid, 'tag' => $tag];
    }

    /**
     * Import nodes from pasted links (vless/vmess/trojan/ss), one per line.
     * Body: {links: "...", sub_id: "..."}.
     */
    public function importNodesAction()
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed'];
        }
        $links = $this->request->getPost('links', 'string', '');
        $subId = $this->request->getPost('sub_id', 'string', 'manual');
        $backend = new Backend();
        $raw = $backend->configdpRun('xray import_nodes', [$links, $subId]);
        $nodes = json_decode(trim($raw), true);
        if (!is_array($nodes)) {
            return ['result' => 'failed', 'error' => trim($raw)];
        }
        $mdl = $this->getModel();
        $added = 0;
        foreach ($nodes as $ndata) {
            $node = $mdl->nodes->node->add();
            foreach (['tag', 'protocol', 'address', 'port', 'network', 'security', 'sni', 'path', 'user_id', 'password', 'ss_method', 'vmess_cipher', 'flow', 'alter_id', 'host', 'fingerprint', 'allow_insecure', 'public_key', 'short_id', 'spider_x', 'params', 'sub_id'] as $f) {
                if (isset($ndata[$f])) {
                    $node->$f = $ndata[$f];
                }
            }
            $added++;
        }
        // first import sets the active node if none set
        if (empty((string)$mdl->general->active_node) && $added > 0) {
            $items = $mdl->nodes->node->iterateItems();
            $first = array_key_first($items);
            if ($first) {
                $mdl->general->active_node = $first;
            }
        }
        $mdl->serializeToConfig();
        \OPNsense\Core\Config::getInstance()->save();
        return ['result' => 'saved', 'added' => $added];
    }

    /**
     * Node identity fingerprint for subscription upsert (P0-3).
     * protocol|address|port|credential|transport|tls|sni|path|host.
     * SNI, path and host ARE routing keys, not decoration: behind one
     * front address, nginx routes by SNI to a backend port and xhttp/ws
     * routes by path/vhost, so links that differ only in SNI/path/host
     * are DIFFERENT services and must not collapse (a feed of 3 links
     * sharing address+credential but with different SNIs used to upsert
     * into a single node, the other two skipped as "duplicates").
     * sni/host are lowercased (domain case-insensitive); path is kept
     * verbatim (URL paths are case-sensitive). Tag is NOT identity:
     * renaming a node must update it in place. NOTE: this is NOT the
     * TLS `fingerprint` field on the node model.
     * Accepts either a parsed node array or a model item.
     */
    private function nodeFingerprint($d)
    {
        if (is_array($d)) {
            $proto = strtolower((string)($d['protocol'] ?? ''));
            $addr = (string)($d['address'] ?? '');
            $port = (string)($d['port'] ?? '');
            $cred = (string)($d['user_id'] ?? '');
            if ($cred === '') {
                $cred = (string)($d['password'] ?? '');
            }
            $net = strtolower((string)($d['network'] ?? ''));
            $sec = strtolower((string)($d['security'] ?? ''));
            $sni = strtolower((string)($d['sni'] ?? ''));
            $path = (string)($d['path'] ?? '');
            $host = strtolower((string)($d['host'] ?? ''));
        } else {
            $proto = strtolower((string)$d->protocol);
            $addr = (string)$d->address;
            $port = (string)$d->port;
            $cred = (string)$d->user_id;
            if ($cred === '') {
                $cred = (string)$d->password;
            }
            $net = strtolower((string)$d->network);
            $sec = strtolower((string)$d->security);
            $sni = strtolower((string)$d->sni);
            $path = (string)$d->path;
            $host = strtolower((string)$d->host);
        }
        return implode('|', [$proto, $addr, $port, $cred, $net, $sec, $sni, $path, $host]);
    }

    /**
     * Fetch a subscription URL, parse links, sync that subscription's nodes.
     * Body: {uuid: "..."}.
     *
     * Upsert by fingerprint (P0-3), NOT drop-all + re-add: the old code
     * deleted every node of the subscription and re-inserted them, so all
     * UUIDs changed and general.active_node pointed at a deleted UUID.
     * The generator then fell back proxy-default to freedom (direct) and
     * one refresh + one Apply silently turned ALL traffic direct.
     * Surviving nodes keep their UUIDs here, so active_node and rule
     * references stay valid across refreshes.
     */
    public function updateSubscriptionAction()
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed'];
        }
        $uuid = $this->request->getPost('uuid', 'string', '');
        $mdl = $this->getModel();
        $sub = $this->findByUuid($mdl->subscriptions->subscription, $uuid);
        if ($sub == null) {
            return ['result' => 'failed', 'error' => 'subscription not found'];
        }
        $backend = new Backend();
        $raw = $backend->configdpRun('xray fetch_subscription', [(string)$sub->url]);
        $nodes = json_decode(trim($raw), true);
        if (!is_array($nodes)) {
            return ['result' => 'failed', 'error' => trim($raw)];
        }

        $mutable = ['tag', 'protocol', 'address', 'port', 'network', 'security',
            'sni', 'path', 'user_id', 'password', 'ss_method', 'vmess_cipher',
            'flow', 'alter_id', 'host', 'fingerprint', 'allow_insecure',
            'public_key', 'short_id', 'spider_x', 'params'];
        // snapshot old rows of this subscription before touching anything
        $oldRows = [];
        foreach ($mdl->nodes->node->iterateItems() as $nodeUuid => $node) {
            if ((string)$node->sub_id != $uuid) {
                continue;
            }
            $fields = [];
            foreach ($mutable as $f) {
                $fields[$f] = (string)$node->$f;
            }
            $oldRows[$nodeUuid] = [
                'fp' => $this->nodeFingerprint($node),
                'tag' => (string)$node->tag,
                'fields' => $fields,
            ];
        }
        $activeUuid = (string)$mdl->general->active_node;
        $activeFp = isset($oldRows[$activeUuid]) ? $oldRows[$activeUuid]['fp'] : null;

        // config-referenced tags: enabled rules pointing at a node tag
        // (builtins are not node tags and never count as referenced)
        $builtins = ['', 'direct', 'block', 'dns-out', 'proxy-default'];
        $refTags = [];
        foreach ($mdl->rules->rule->iterateItems() as $rule) {
            if ((string)$rule->enabled != '1') {
                continue;
            }
            $t = (string)$rule->outbound_tag;
            if (!in_array($t, $builtins, true)) {
                $refTags[$t] = true;
            }
        }

        $byFp = [];
        foreach ($oldRows as $nodeUuid => $row) {
            if (!isset($byFp[$row['fp']])) {
                $byFp[$row['fp']] = $nodeUuid; // first row wins on duplicates
            }
        }
        $added = 0; $updated = 0; $removed = 0; $skipped = 0;
        $touched = false;
        $seenFp = [];
        // tag renames / removals in this refresh, for rule reference
        // fix-up below: rules reference nodes by tag, so a feed rename
        // or a vanished node must not leave them dangling
        $renameMap = [];
        $renamedUuids = [];
        $removedTags = [];
        foreach ($nodes as $ndata) {
            $ndata['sub_id'] = $uuid;
            $fp = $this->nodeFingerprint($ndata);
            if (isset($seenFp[$fp])) {
                $skipped++; // duplicate link inside one feed
                continue;
            }
            $seenFp[$fp] = true;
            if (isset($byFp[$fp])) {
                $nodeUuid = $byFp[$fp];
                unset($byFp[$fp]);
                $node = $this->findByUuid($mdl->nodes->node, $nodeUuid);
                $changed = false;
                foreach ($mutable as $f) {
                    if (!isset($ndata[$f])) {
                        continue;
                    }
                    if ((string)$ndata[$f] !== $oldRows[$nodeUuid]['fields'][$f]) {
                        $changed = true;
                    }
                    $node->$f = $ndata[$f];
                }
                $node->sub_id = $uuid;
                if ($changed) {
                    $updated++;
                    $newTag = isset($ndata['tag']) ? (string)$ndata['tag'] : $oldRows[$nodeUuid]['tag'];
                    if ($nodeUuid === $activeUuid
                        || isset($refTags[$oldRows[$nodeUuid]['tag']])
                        || isset($refTags[$newTag])) {
                        $touched = true;
                    }
                    $oldTag = $oldRows[$nodeUuid]['tag'];
                    if ($newTag !== $oldTag) {
                        $builtins = $this->builtinOutbounds();
                        if (!in_array($oldTag, $builtins, true)
                            && !in_array($newTag, $builtins, true)
                            && !isset($renameMap[$oldTag])) {
                            $renameMap[$oldTag] = $newTag;
                            $renamedUuids[] = $nodeUuid;
                        } else {
                            // rename to/from a builtin name (or a second
                            // node renamed away from the same tag): the
                            // old tag stops being this node's reference,
                            // rules fall back to the default node below
                            $removedTags[$oldTag] = true;
                        }
                    }
                }
            } else {
                $node = $mdl->nodes->node->add();
                foreach ($mutable as $f) {
                    if (isset($ndata[$f])) {
                        $node->$f = $ndata[$f];
                    }
                }
                $node->sub_id = $uuid;
                $added++;
                if (isset($ndata['tag']) && isset($refTags[(string)$ndata['tag']])) {
                    $touched = true; // a rule already points at this tag
                }
            }
        }
        // rows left in $byFp disappeared from the feed
        foreach ($byFp as $nodeUuid => $fp) {
            if ($nodeUuid === $activeUuid || isset($refTags[$oldRows[$nodeUuid]['tag']])) {
                $touched = true;
            }
            $removedTags[$oldRows[$nodeUuid]['tag']] = true;
            $mdl->nodes->node->del($nodeUuid);
            $removed++;
        }

        // Rule reference fix-up, against the post-refresh node set:
        // renamed tags remap to the new tag; tags whose node vanished
        // (and that no remaining enabled node carries) rewrite to the
        // default node, so traffic stays proxied instead of the rule
        // pointing at a nonexistent outbound and failing generation.
        $remap = $this->remapRenamedNodeRefs($mdl, $renameMap, $renamedUuids);
        $fix = $this->handleRemovedNodeRefs($mdl, $removedTags, 'default');
        $rulesRewrittenEnabled = 0;
        foreach ($fix['rules'] as $desc) {
            if ($desc['enabled'] == '1') {
                $rulesRewrittenEnabled++;
            }
        }
        if ($remap['remapped_enabled'] > 0 || $rulesRewrittenEnabled > 0) {
            $touched = true;
        }

        // Active node remap / clear (defense: with upsert the active row
        // is only deleted when it disappeared from the feed, e.g. it was
        // the second of two duplicate-fingerprint rows).
        $activeCleared = false;
        $warning = '';
        if ($activeUuid !== '' && $this->findByUuid($mdl->nodes->node, $activeUuid) == null) {
            $remapped = null;
            if ($activeFp !== null) {
                foreach ($mdl->nodes->node->iterateItems() as $nodeUuid => $node) {
                    if ($this->nodeFingerprint($node) === $activeFp) {
                        $remapped = $nodeUuid;
                        break;
                    }
                }
            }
            if ($remapped !== null) {
                $mdl->general->active_node = $remapped;
                $touched = true;
            } else {
                $mdl->general->active_node = '';
                $activeCleared = true;
                $warning = '活动节点已从订阅中消失，请重新选择活动节点并应用。';
            }
        }

        $mdl->serializeToConfig();
        \OPNsense\Core\Config::getInstance()->save();

        $result = [
            'result' => 'saved',
            'added' => $added,
            'updated' => $updated,
            'removed' => $removed,
            'skipped' => $skipped,
            'touched' => $touched,
            'reloaded' => false,
            'active_cleared' => $activeCleared,
            'rules_remapped' => $remap['remapped'],
            'rules_rewritten' => $fix['rewritten'],
        ];
        if ($warning !== '') {
            $result['warning'] = $warning;
        }

        // Conditional reload (P0-3): only when a config-referenced node
        // changed, and never when the active node was just cleared
        // (reloading with no active node would silently fall back to
        // freedom/direct). The running xray keeps the old config until
        // the user picks a new active node and applies.
        if ($touched && !$activeCleared) {
            $status = trim($backend->configdRun('xray status'));
            if (strpos($status, 'is running as pid') !== false) {
                $backend->configdpRun('template reload', ['OPNsense/Xray']);
                $gen = trim($backend->configdRun('xray generate_config'));
                if ($gen === 'OK') {
                    $backend->configdRun('xray restart');
                    $result['reloaded'] = true;
                } else {
                    $result['reload_error'] = '配置生成失败，未重启（旧配置仍在运行）。';
                }
            }
        }
        return $result;
    }

    /**
     * TCP ping test for nodes. Body: {uuids: [...]} or empty for all.
     */
    public function pingNodesAction()
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed'];
        }
        $uuids = $this->request->getPost('uuids');
        $mdl = $this->getModel();
        $targets = [];
        foreach ($mdl->nodes->node->iterateItems() as $nodeUuid => $node) {
            if (empty($uuids) || in_array($nodeUuid, (array)$uuids)) {
                $targets[] = ['uuid' => $nodeUuid, 'address' => (string)$node->address, 'port' => (string)$node->port];
            }
        }
        $backend = new Backend();
        $raw = $backend->configdpRun('xray ping_nodes', [json_encode($targets)]);
        $result = json_decode(trim($raw), true);
        return ['result' => 'ok', 'pings' => is_array($result) ? $result : []];
    }

    /**
     * Probe one node as a single egress (temp config): egress IP + speed.
     * Body: {uuid}. Node fields come from the live model, not the dumped
     * model.json, so a node saved but not yet Applied still probes.
     */
    public function probeNodeAction()
    {
        if (!$this->request->isPost()) {
            return ['ok' => false, 'error' => '需要 POST'];
        }
        $uuid = $this->request->getPost('uuid');
        $mdl = $this->getModel();
        $fields = ['protocol', 'address', 'port', 'network', 'security', 'sni',
            'path', 'host', 'user_id', 'password', 'ss_method', 'vmess_cipher',
            'flow', 'alter_id', 'fingerprint', 'allow_insecure', 'public_key',
            'short_id', 'spider_x', 'tag', 'params'];
        $nd = null;
        foreach ($mdl->nodes->node->iterateItems() as $nodeUuid => $node) {
            if ($nodeUuid === $uuid) {
                $nd = [];
                foreach ($fields as $f) {
                    $nd[$f] = (string)$node->$f;
                }
                break;
            }
        }
        if ($nd === null) {
            return ['ok' => false, 'error' => '节点不存在'];
        }
        // Probe endpoint is an allowlisted key, never a raw URL from
        // the client (the temp xray would fetch it through the node).
        $probe = $this->request->getPost('probe');
        if (!in_array($probe, ['cloudflare', 'ifconfig', 'ipify', 'ipsb', 'ipinfo', 'checkip', 'icanhazip'], true)) {
            $probe = 'cloudflare';
        }
        $backend = new Backend();
        $raw = trim($backend->configdpRun('xray probe_node', [json_encode($nd), $probe]));
        $data = json_decode($raw, true);
        if (is_array($data)) {
            return $data;
        }
        return ['ok' => false, 'error' => $raw !== '' ? $raw : '探针无输出'];
    }
}
