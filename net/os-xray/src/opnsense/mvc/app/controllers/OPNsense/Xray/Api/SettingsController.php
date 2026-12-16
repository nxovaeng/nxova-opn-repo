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
     * Validate a speed-test URL from general settings. The URL is
     * fetched through the probed node by curl in probe_node.py, so it
     * must be a plain http/https URL: no whitespace/control chars, no
     * shell/curl-option metacharacters, no userinfo, a real host.
     * Returns an error string, or null when valid. probe_node.py
     * re-validates with the same rules (defense in depth); the model
     * Mask is the first line at save time.
     */
    private function speedUrlError($url, $allowEmpty)
    {
        if ($url === '') {
            return $allowEmpty ? null : '不能为空（填大文件直链 http/https 地址）';
        }
        if (preg_match('/[\s\x00-\x1F\x7F\\\\"\'`$<>^{|}#]/', $url)) {
            return '含空格或非法字符，只接受不带参数注入风险的 http/https 直链';
        }
        if (!preg_match('#^https?://#i', $url)) {
            return '只接受 http:// 或 https:// 地址';
        }
        $parts = parse_url($url);
        if ($parts === false || empty($parts['host'])) {
            return '地址格式无效，缺少主机名';
        }
        if (isset($parts['user']) || isset($parts['pass'])) {
            return '地址不能带用户名/密码';
        }
        if (isset($parts['port']) && ($parts['port'] < 1 || $parts['port'] > 65535)) {
            return '端口无效';
        }
        $host = $parts['host'];
        if ($host[0] === '[') {
            if (!filter_var(trim($host, '[]'), FILTER_VALIDATE_IP, FILTER_FLAG_IPV6)) {
                return 'IPv6 主机地址无效';
            }
        } elseif (!filter_var($host, FILTER_VALIDATE_IP)
            && !preg_match('/^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)*$/', $host)) {
            return '主机名无效';
        }
        return null;
    }

    /**
     * Settings save: reject bad speed-test URLs with a field-level
     * message before the base class persists anything. Only fields
     * actually present in the POST are checked, so unrelated saves
     * are untouched.
     */
    public function setAction()
    {
        if ($this->request->isPost() && $this->request->hasPost('xray')) {
            $data = $this->request->getPost('xray');
            $general = (is_array($data) && isset($data['general']) && is_array($data['general']))
                ? $data['general'] : [];
            $validations = [];
            foreach (['speed_test_url_primary' => false,
                      'speed_test_url_fallback' => true] as $field => $allowEmpty) {
                if (isset($general[$field])) {
                    $err = $this->speedUrlError((string)$general[$field], $allowEmpty);
                    if ($err !== null) {
                        $validations['xray.general.' . $field] = $err;
                    }
                }
            }
            if (!empty($validations)) {
                return ['result' => 'failed', 'validations' => $validations];
            }
        }
        return parent::setAction();
    }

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
     * Outbound values that are NOT node tags: '' means the active node
     * (or the default group when general.default_outbound is a group),
     * 'proxy-default' pins the active node, 'direct'/'block' are
     * generator builtins, 'dns-out' is a legacy value no template
     * emits. A rule pointing at one of these never references a node,
     * so node deletion/rename must not rewrite it (and a node
     * literally tagged e.g. 'direct' cannot be referenced
     * unambiguously anyway).
     *
     * Reference surface (model 1.8.0, four places):
     *  1. rules' outbound_tag: node tag, 'group:<uuid>', builtin, or
     *     '' (active node / default group);
     *  2. general.active_node: node uuid;
     *  3. general.default_outbound: proxy-default/direct/block or
     *     'group:<uuid>' (never a node tag);
     *  4. nodegroups' members (comma-separated node uuids) and
     *     fallback (''/direct/block/'node:<uuid>').
     * Node deletion/rename must keep all four consistent; group
     * deletion must fix 1 and 3. 'group:<uuid>' is never a node tag:
     * danglingRules/remapRenamedNodeRefs skip it explicitly.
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
            if (strpos($t, 'group:') === 0) {
                continue; // node-group reference, never a node tag
            }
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
            if (strpos($t, 'group:') === 0) {
                continue; // node-group reference, never a node tag
            }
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


    // ---- node groups (model 1.8.0) ----

    /** Comma-separated model value -> trimmed, deduped list. */
    private function parseCsv($value)
    {
        $out = [];
        foreach (explode(',', (string)$value) as $part) {
            $part = trim($part);
            if ($part !== '' && !in_array($part, $out, true)) {
                $out[] = $part;
            }
        }
        return $out;
    }

    private function groupMembers($group)
    {
        return $this->parseCsv((string)$group->members);
    }

    /**
     * Who references a node group: routing rules whose outbound_tag is
     * 'group:<uuid>' (enabled or not -- a disabled rule re-enabled
     * later must not resurrect a dangling reference, same convention
     * as danglingRules) and general.default_outbound.
     * Returns ['rules' => [describeRule...], 'is_default' => bool].
     */
    private function groupRefs($mdl, $groupUuid)
    {
        $ref = 'group:' . $groupUuid;
        $rules = [];
        foreach ($mdl->rules->rule->iterateItems() as $ruleUuid => $rule) {
            if ((string)$rule->outbound_tag === $ref) {
                $rules[] = $this->describeRule($ruleUuid, $rule);
            }
        }
        return [
            'rules' => $rules,
            'is_default' => (string)$mdl->general->default_outbound === $ref,
        ];
    }

    private function groupIsReferenced($refs)
    {
        return !empty($refs['rules']) || !empty($refs['is_default']);
    }

    /**
     * Groups an enabled rule or the default outbound actually routes
     * through right now (group enabled + referenced by an enabled
     * rule or default_outbound). This is the set whose member changes
     * alter the generated config (subscription-update touched check,
     * toggleNode guard); disabled rules/groups do not route.
     * Returns group uuid => member uuid list.
     */
    private function routedGroupMembers($mdl)
    {
        $referenced = [];
        $default = (string)$mdl->general->default_outbound;
        if (strpos($default, 'group:') === 0) {
            $referenced[substr($default, 6)] = true;
        }
        foreach ($mdl->rules->rule->iterateItems() as $rule) {
            if ((string)$rule->enabled != '1') {
                continue;
            }
            $t = (string)$rule->outbound_tag;
            if (strpos($t, 'group:') === 0) {
                $referenced[substr($t, 6)] = true;
            }
        }
        $out = [];
        foreach ($mdl->nodegroups->group->iterateItems() as $groupUuid => $group) {
            if (isset($referenced[$groupUuid])
                && (string)$group->enabled == '1') {
                $out[$groupUuid] = $this->groupMembers($group);
            }
        }
        return $out;
    }

    /**
     * How deleting $nodeUuids affects node groups: per affected group,
     * which of the nodes are members, which the fallback points at,
     * and how many members remain afterwards. Drives the delete
     * prompts (nodeRefs) and the modeless-delete refusal.
     */
    private function nodeGroupRefs($mdl, $nodeUuids)
    {
        $tags = [];
        foreach ($mdl->nodes->node->iterateItems() as $nodeUuid => $node) {
            $tags[$nodeUuid] = (string)$node->tag;
        }
        $out = [];
        foreach ($mdl->nodegroups->group->iterateItems() as $groupUuid => $group) {
            $members = $this->groupMembers($group);
            $memberNodes = [];
            foreach ($members as $memberUuid) {
                if (in_array($memberUuid, $nodeUuids, true)) {
                    $memberNodes[] = [
                        'uuid' => $memberUuid,
                        'tag' => $tags[$memberUuid] ?? $memberUuid,
                    ];
                }
            }
            $fallback = trim((string)$group->fallback);
            $fallbackNodes = [];
            if (strpos($fallback, 'node:') === 0) {
                $fallbackUuid = substr($fallback, 5);
                if (in_array($fallbackUuid, $nodeUuids, true)) {
                    $fallbackNodes[] = [
                        'uuid' => $fallbackUuid,
                        'tag' => $tags[$fallbackUuid] ?? $fallbackUuid,
                    ];
                }
            }
            if (empty($memberNodes) && empty($fallbackNodes)) {
                continue;
            }
            $out[] = [
                'uuid' => $groupUuid,
                'name' => (string)$group->name,
                'enabled' => (string)$group->enabled,
                'is_member' => !empty($memberNodes),
                'member_nodes' => $memberNodes,
                'is_fallback' => !empty($fallbackNodes),
                'fallback_nodes' => $fallbackNodes,
                'remaining_members' => count($members) - count($memberNodes),
            ];
        }
        return $out;
    }

    /**
     * Remove deleted nodes from every group: members lists lose the
     * uuid, a fallback pointing at a deleted node resets to '' (the
     * active node -- never silently direct/block). The nodes may
     * already be deleted from the model; this only edits groups.
     * Returns ['updated' => groups changed, 'changed' => [uuid...],
     * 'emptied' => [uuid...] groups whose members became empty].
     * Caller saves.
     */
    private function cleanupGroupsForRemovedNodes($mdl, $nodeUuids)
    {
        $updated = 0;
        $changed = [];
        $emptied = [];
        if (empty($nodeUuids)) {
            return ['updated' => 0, 'changed' => [], 'emptied' => []];
        }
        foreach ($mdl->nodegroups->group->iterateItems() as $groupUuid => $group) {
            $members = $this->groupMembers($group);
            $kept = array_values(array_diff($members, $nodeUuids));
            $fallback = trim((string)$group->fallback);
            $fallbackReset = strpos($fallback, 'node:') === 0
                && in_array(substr($fallback, 5), $nodeUuids, true);
            if ($kept === $members && !$fallbackReset) {
                continue;
            }
            $group->members = implode(',', $kept);
            if ($fallbackReset) {
                $group->fallback = '';
            }
            $updated++;
            $changed[] = $groupUuid;
            if (!empty($members) && empty($kept)) {
                $emptied[] = $groupUuid;
            }
        }
        return ['updated' => $updated, 'changed' => $changed,
                'emptied' => $emptied];
    }


    /**
     * Fix references to groups emptied by node removal (delNode /
     * delSubscription cleanup). An enabled empty group still pointed
     * at by a routing rule or general.default_outbound hard-fails
     * generation at Apply time, so the references are handled with
     * the same semantics as delNodeGroup: mode 'default' rewrites
     * referencing rules to '' (active node / default group), mode
     * 'delete_rules' deletes them, and a default_outbound pointing
     * at an emptied group resets to 'proxy-default' either way.
     * The group itself stays (now empty) so the user can refill it.
     * Returns counts + emptied group names for the UI message.
     * Caller saves.
     */
    private function handleEmptiedGroupRefs($mdl, $emptiedUuids, $mode)
    {
        $rewritten = 0;
        $deleted = 0;
        $defaultReset = false;
        $names = [];
        foreach ($emptiedUuids as $groupUuid) {
            $refs = $this->groupRefs($mdl, $groupUuid);
            if (!$this->groupIsReferenced($refs)) {
                continue;
            }
            $group = $this->findByUuid($mdl->nodegroups->group, $groupUuid);
            $names[] = $group != null ? (string)$group->name : $groupUuid;
            foreach ($refs['rules'] as $desc) {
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
            if ($refs['is_default']) {
                $mdl->general->default_outbound = 'proxy-default';
                $defaultReset = true;
            }
        }
        return ['rewritten' => $rewritten, 'deleted_rules' => $deleted,
                'default_reset' => $defaultReset, 'emptied_groups' => $names];
    }

    /**
     * Validate node-group POST data BEFORE addBase/setBase runs (both
     * persist immediately, so validating afterwards would leave bad
     * data on disk). $data is the raw 'group' POST array; $selfUuid is
     * the group being edited (null on add). Returns null when valid,
     * or ['field' => ..., 'error' => '中文说明'].
     * Members may be disabled nodes (they just do not route); the
     * fallback node must exist and not be a member.
     */
    private function validateGroupData($mdl, $data, $selfUuid = null)
    {
        foreach (['name', 'members', 'strategy', 'fallback',
                  'probe_interval', 'enabled'] as $field) {
            if (isset($data[$field]) && !is_scalar($data[$field])) {
                return ['field' => $field,
                        'error' => '节点组字段 ' . $field . ' 格式非法。'];
            }
        }
        $name = trim((string)($data['name'] ?? ''));
        if ($name === '') {
            return ['field' => 'name', 'error' => '节点组名称不能为空。'];
        }
        foreach ($mdl->nodegroups->group->iterateItems() as $groupUuid => $group) {
            if ($groupUuid !== $selfUuid
                && trim((string)$group->name) === $name) {
                return ['field' => 'name',
                        'error' => '已存在同名节点组「' . $name . '」，请换一个名称。'];
            }
        }
        $members = $this->parseCsv((string)($data['members'] ?? ''));
        if (empty($members)) {
            return ['field' => 'members',
                    'error' => '节点组至少需要 1 个成员节点。'];
        }
        $nodeUuids = [];
        foreach ($mdl->nodes->node->iterateItems() as $nodeUuid => $node) {
            $nodeUuids[$nodeUuid] = true;
        }
        foreach ($members as $memberUuid) {
            if (!isset($nodeUuids[$memberUuid])) {
                return ['field' => 'members',
                        'error' => '成员节点不存在（' . $memberUuid . '），请重新选择成员。'];
            }
        }
        if (isset($data['strategy'])
            && !in_array((string)$data['strategy'],
                         ['roundRobin', 'random', 'leastPing'], true)) {
            return ['field' => 'strategy',
                    'error' => '选路策略只能是 roundRobin（轮询）、random（随机）或 leastPing（最低探测延迟）。'];
        }
        if (isset($data['probe_interval'])
            && !in_array((string)$data['probe_interval'],
                         ['30s', '1m', '2m', '5m', '10m'], true)) {
            return ['field' => 'probe_interval',
                    'error' => '探测间隔只能是 30s、1m、2m、5m 或 10m。'];
        }
        $fallback = trim((string)($data['fallback'] ?? ''));
        if ($fallback === '' || $fallback === 'direct'
            || $fallback === 'block') {
            return null;
        }
        if (strpos($fallback, 'group:') === 0) {
            return ['field' => 'fallback',
                    'error' => 'fallback 不能指向节点组（包括本组），只能是活动节点、直连、拦截或某个非成员节点。'];
        }
        if (strpos($fallback, 'node:') !== 0) {
            return ['field' => 'fallback',
                    'error' => 'fallback 取值非法：只能留空（活动节点）、direct、block 或 node:<节点 uuid>。'];
        }
        $fallbackUuid = substr($fallback, 5);
        if ($selfUuid !== null && $fallbackUuid === $selfUuid) {
            return ['field' => 'fallback',
                    'error' => 'fallback 不能指向本组自身。'];
        }
        if (!isset($nodeUuids[$fallbackUuid])) {
            return ['field' => 'fallback',
                    'error' => 'fallback 节点不存在，请重新选择。'];
        }
        if (in_array($fallbackUuid, $members, true)) {
            return ['field' => 'fallback',
                    'error' => 'fallback 节点不能同时是本组成员，请选一个非成员节点。'];
        }
        return null;
    }

    /**
     * Normalize a just-saved group in place (trimmed name/fallback,
     * deduped members) so storage matches what validation saw; the
     * raw POST may carry spaces/duplicates. Returns true when the
     * model changed and needs another save.
     */
    private function normalizeGroup($group)
    {
        $changed = false;
        $name = trim((string)$group->name);
        if ($name !== (string)$group->name) {
            $group->name = $name;
            $changed = true;
        }
        $members = implode(',', $this->groupMembers($group));
        if ($members !== (string)$group->members) {
            $group->members = $members;
            $changed = true;
        }
        $fallback = trim((string)$group->fallback);
        if ($fallback !== (string)$group->fallback) {
            $group->fallback = $fallback;
            $changed = true;
        }
        return $changed;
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

    public function searchNodeGroupsAction()
    {
        return $this->searchBase('nodegroups.group');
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
     * Node-group membership/fallback references count the same way:
     * mode '' refuses when a group contains (or falls back to) a node
     * being deleted; either mode removes the nodes from all groups
     * and resets such fallbacks to '' (active node).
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
        $groupRefs = $this->nodeGroupRefs($mdl, $targets);
        if ($mode !== 'default' && $mode !== 'delete_rules'
            && (!empty($dangling) || $isActive || !empty($groupRefs))) {
            return [
                'result' => 'failed',
                'referenced' => true,
                'is_active' => $isActive,
                'rules' => $dangling,
                'groups' => $groupRefs,
                'error' => '节点被路由规则、活动节点或节点组引用，未删除；'
                    . '请先处理引用，或带 mode=default / mode=delete_rules 删除。',
            ];
        }
        foreach ($targets as $u) {
            $mdl->nodes->node->del($u);
        }
        $groupFix = $this->cleanupGroupsForRemovedNodes($mdl, $targets);
        $fix = $this->handleRemovedNodeRefs(
            $mdl, $removedTags, $mode === 'delete_rules' ? 'delete_rules' : 'default');
        $emptyFix = $this->handleEmptiedGroupRefs(
            $mdl, $groupFix['emptied'],
            $mode === 'delete_rules' ? 'delete_rules' : 'default');
        $activeCleared = false;
        if ($isActive) {
            $mdl->general->active_node = '';
            $activeCleared = true;
        }
        $this->saveModel($mdl);
        return [
            'result' => 'deleted',
            'nodes_deleted' => count($targets),
            'rules_rewritten' => $fix['rewritten'] + $emptyFix['rewritten'],
            'rules_deleted' => $fix['deleted_rules'] + $emptyFix['deleted_rules'],
            'active_cleared' => $activeCleared,
            'groups_updated' => $groupFix['updated'],
            'emptied_groups' => $emptyFix['emptied_groups'],
            'default_reset' => $emptyFix['default_reset'],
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
            'groups' => $this->nodeGroupRefs($mdl, $targetUuids),
        ];
    }

    /**
     * Toggle a node. Disabling is refused when it would leave a
     * routed node group (enabled, referenced by an enabled rule or
     * default_outbound) with no enabled member -- generation would
     * hard-fail on that group. Enabling always goes through.
     */
    public function toggleNodeAction($uuid, $enabled = null)
    {
        if ($this->request->isPost()) {
            $mdl = $this->getModel();
            $node = $this->findByUuid($mdl->nodes->node, $uuid);
            if ($node != null && (string)$node->enabled == '1') {
                $target = $enabled === null ? '0'
                    : ((string)$enabled == '1' ? '1' : '0');
                if ($target === '0') {
                    $enabledNodes = [];
                    foreach ($mdl->nodes->node->iterateItems() as $nodeUuid => $n) {
                        if ((string)$n->enabled == '1') {
                            $enabledNodes[$nodeUuid] = true;
                        }
                    }
                    $blocking = [];
                    foreach ($this->routedGroupMembers($mdl) as $groupUuid => $members) {
                        if (!in_array($uuid, $members, true)) {
                            continue;
                        }
                        $remaining = 0;
                        foreach ($members as $memberUuid) {
                            if ($memberUuid !== $uuid
                                && isset($enabledNodes[$memberUuid])) {
                                $remaining++;
                            }
                        }
                        if ($remaining === 0) {
                            $group = $this->findByUuid(
                                $mdl->nodegroups->group, $groupUuid);
                            $blocking[] = [
                                'uuid' => $groupUuid,
                                'name' => $group != null
                                    ? (string)$group->name : $groupUuid,
                            ];
                        }
                    }
                    if (!empty($blocking)) {
                        $names = implode('、', array_map(function ($g) {
                            return '「' . $g['name'] . '」';
                        }, $blocking));
                        $error = '停用该节点会使被规则/默认出站引用的节点组'
                            . $names . '没有启用的成员，未停用；'
                            . '请先给组添加其他启用成员，或改掉引用。';
                        return [
                            'result' => 'failed',
                            'status' => 'failed',
                            'status_msg' => $error,
                            'groups' => $blocking,
                            'error' => $error,
                        ];
                    }
                }
            }
        }
        return $this->toggleBase('nodes.node', $uuid, $enabled);
    }

    public function getNodeGroupAction($uuid = null)
    {
        return $this->getBase('group', 'nodegroups.group', $uuid);
    }

    /**
     * Add a node group. Validation runs on the POST data BEFORE
     * addBase, because addBase persists immediately -- validating
     * afterwards would leave a bad group on disk. The validations
     * map (group.<field>) is what the base_dialog renders inline;
     * error carries the same message for API callers.
     */
    public function addNodeGroupAction()
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed'];
        }
        \OPNsense\Core\Config::getInstance()->lock();
        $mdl = $this->getModel();
        $data = $this->request->getPost('group');
        $data = is_array($data) ? $data : [];
        $invalid = $this->validateGroupData($mdl, $data);
        if ($invalid !== null) {
            return [
                'result' => 'failed',
                'error' => $invalid['error'],
                'validations' => ['group.' . $invalid['field'] => $invalid['error']],
            ];
        }
        $result = $this->addBase('group', 'nodegroups.group');
        if (($result['result'] ?? '') === 'saved'
            && !empty($result['uuid'])) {
            $group = $this->findByUuid($mdl->nodegroups->group, $result['uuid']);
            if ($group != null && $this->normalizeGroup($group)) {
                $this->saveModel($mdl);
            }
        }
        return $result;
    }

    /**
     * Edit a node group; same pre-validation as addNodeGroup. A group
     * referenced by rules/default_outbound additionally may not be
     * disabled or emptied here (that would break generation): the
     * refusal lists the references. Use toggleNodeGroup/delNodeGroup
     * semantics for the referenced paths.
     */
    public function setNodeGroupAction($uuid)
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed'];
        }
        \OPNsense\Core\Config::getInstance()->lock();
        $mdl = $this->getModel();
        $group = $this->findByUuid($mdl->nodegroups->group, $uuid);
        if ($group == null) {
            return ['result' => 'failed', 'error' => '节点组不存在。'];
        }
        $data = $this->request->getPost('group');
        $data = is_array($data) ? $data : [];
        $refs = $this->groupRefs($mdl, $uuid);
        if ($this->groupIsReferenced($refs)) {
            $disabling = isset($data['enabled'])
                && (string)$data['enabled'] != '1'
                && (string)$group->enabled == '1';
            $emptying = isset($data['members'])
                && empty($this->parseCsv((string)$data['members']));
            if ($disabling || $emptying) {
                return [
                    'result' => 'failed',
                    'referenced' => true,
                    'rules' => $refs['rules'],
                    'is_default' => $refs['is_default'],
                    'error' => '该节点组被路由规则或默认出站引用，不能'
                        . ($disabling ? '停用' : '清空成员')
                        . '；请先改掉引用（规则出站/默认出站），再修改本组。',
                ];
            }
        }
        $invalid = $this->validateGroupData($mdl, $data, $uuid);
        if ($invalid !== null) {
            return [
                'result' => 'failed',
                'error' => $invalid['error'],
                'validations' => ['group.' . $invalid['field'] => $invalid['error']],
            ];
        }
        $result = $this->setBase('group', 'nodegroups.group', $uuid);
        if (($result['result'] ?? '') === 'saved') {
            $group = $this->findByUuid($mdl->nodegroups->group, $uuid);
            if ($group != null && $this->normalizeGroup($group)) {
                $this->saveModel($mdl);
            }
        }
        return $result;
    }

    /**
     * Delete node group(s); $uuid may be comma-separated (bootgrid
     * batch delete). mode '' refuses when any target is referenced by
     * a routing rule (enabled or not) or general.default_outbound and
     * returns the reference list; mode 'default' rewrites referencing
     * rules to '' (active node / default group) and resets a default
     * pointing at a deleted group to proxy-default; mode
     * 'delete_rules' deletes the referencing rules instead. One save.
     */
    public function delNodeGroupAction($uuid)
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed'];
        }
        $mode = (string)$this->request->getPost('mode', 'string', '');
        \OPNsense\Core\Config::getInstance()->lock();
        $mdl = $this->getModel();
        $uuids = array_filter(array_map('trim', explode(',', (string)$uuid)));
        $targets = [];
        foreach ($uuids as $u) {
            $group = $this->findByUuid($mdl->nodegroups->group, $u);
            if ($group != null) {
                $targets[$u] = $group;
            }
        }
        if (empty($targets)) {
            return ['result' => 'not found'];
        }
        $groups = [];
        $allRules = [];
        $isDefault = false;
        foreach ($targets as $u => $group) {
            $refs = $this->groupRefs($mdl, $u);
            $groups[] = [
                'uuid' => $u,
                'name' => (string)$group->name,
                'rules' => $refs['rules'],
                'is_default' => $refs['is_default'],
            ];
            $allRules = array_merge($allRules, $refs['rules']);
            $isDefault = $isDefault || $refs['is_default'];
        }
        if ($mode !== 'default' && $mode !== 'delete_rules'
            && (!empty($allRules) || $isDefault)) {
            return [
                'result' => 'failed',
                'referenced' => true,
                'groups' => $groups,
                'rules' => $allRules,
                'is_default' => $isDefault,
                'error' => '节点组被路由规则或默认出站引用，未删除；'
                    . '请先处理引用，或带 mode=default / mode=delete_rules 删除。',
            ];
        }
        $rewritten = 0;
        $deletedRules = 0;
        foreach ($allRules as $desc) {
            if ($mode === 'delete_rules') {
                if ($mdl->rules->rule->del($desc['uuid'])) {
                    $deletedRules++;
                }
            } else {
                $rule = $this->findByUuid($mdl->rules->rule, $desc['uuid']);
                if ($rule != null) {
                    $rule->outbound_tag = '';
                    $rewritten++;
                }
            }
        }
        $defaultReset = false;
        if ($isDefault) {
            $mdl->general->default_outbound = 'proxy-default';
            $defaultReset = true;
        }
        foreach (array_keys($targets) as $u) {
            $mdl->nodegroups->group->del($u);
        }
        $this->saveModel($mdl);
        return [
            'result' => 'deleted',
            'groups_deleted' => count($targets),
            'rules_rewritten' => $rewritten,
            'rules_deleted' => $deletedRules,
            'default_reset' => $defaultReset,
        ];
    }

    /**
     * Toggle a node group. Disabling a group referenced by rules or
     * default_outbound is refused (no mode: fix the references
     * first); enabling always goes through.
     */
    public function toggleNodeGroupAction($uuid, $enabled = null)
    {
        if (!$this->request->isPost()) {
            return ['result' => 'failed'];
        }
        $mdl = $this->getModel();
        $group = $this->findByUuid($mdl->nodegroups->group, $uuid);
        if ($group == null) {
            return ['result' => 'failed', 'error' => '节点组不存在。'];
        }
        $target = $enabled === null
            ? ((string)$group->enabled == '1' ? '0' : '1')
            : ((string)$enabled == '1' ? '1' : '0');
        if ($target === '0' && (string)$group->enabled == '1') {
            $refs = $this->groupRefs($mdl, $uuid);
            if ($this->groupIsReferenced($refs)) {
                $error = '该节点组被路由规则或默认出站引用，不能停用；'
                    . '请先改掉引用（规则出站/默认出站），再停用本组。';
                return [
                    'result' => 'failed',
                    'status' => 'failed',
                    'status_msg' => $error,
                    'referenced' => true,
                    'rules' => $refs['rules'],
                    'is_default' => $refs['is_default'],
                    'error' => $error,
                ];
            }
        }
        return $this->toggleBase('nodegroups.group', $uuid, $enabled);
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
     * Node-group membership/fallback references count the same way
     * as in delNode (mode '' refuses; either mode cleans the groups).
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
        $groupRefs = $this->nodeGroupRefs($mdl, $nodeUuids);
        if ($mode !== 'default' && $mode !== 'delete_rules'
            && (!empty($dangling) || $isActive || !empty($groupRefs))) {
            return [
                'result' => 'failed',
                'referenced' => true,
                'is_active' => $isActive,
                'node_count' => count($nodeUuids),
                'rules' => $dangling,
                'groups' => $groupRefs,
                'error' => '该订阅的节点被路由规则、活动节点或节点组引用，未删除；'
                    . '请先处理引用，或带 mode=default / mode=delete_rules 删除。',
            ];
        }
        foreach ($existingSubs as $u) {
            $mdl->subscriptions->subscription->del($u);
        }
        foreach ($nodeUuids as $u) {
            $mdl->nodes->node->del($u);
        }
        $groupFix = $this->cleanupGroupsForRemovedNodes($mdl, $nodeUuids);
        $fix = $this->handleRemovedNodeRefs(
            $mdl, $removedTags, $mode === 'delete_rules' ? 'delete_rules' : 'default');
        $emptyFix = $this->handleEmptiedGroupRefs(
            $mdl, $groupFix['emptied'],
            $mode === 'delete_rules' ? 'delete_rules' : 'default');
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
            'rules_rewritten' => $fix['rewritten'] + $emptyFix['rewritten'],
            'rules_deleted' => $fix['deleted_rules'] + $emptyFix['deleted_rules'],
            'active_cleared' => $activeCleared,
            'groups_updated' => $groupFix['updated'],
            'emptied_groups' => $emptyFix['emptied_groups'],
            'default_reset' => $emptyFix['default_reset'],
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
            foreach (['tag', 'protocol', 'address', 'port', 'network', 'security', 'sni', 'path', 'user_id', 'password', 'ss_method', 'vmess_cipher', 'flow', 'alter_id', 'host', 'xhttp_mode', 'fingerprint', 'allow_insecure', 'public_key', 'short_id', 'spider_x', 'params', 'sub_id'] as $f) {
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
            'flow', 'alter_id', 'host', 'xhttp_mode', 'fingerprint',
            'allow_insecure', 'public_key', 'short_id', 'spider_x',
            'params'];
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
            if (!in_array($t, $builtins, true)
                && strpos($t, 'group:') !== 0) {
                $refTags[$t] = true;
            }
        }

        // Routed node groups (enabled + referenced by an enabled rule
        // or default_outbound) snapshot before the refresh: a member
        // whose fields change, or a member removed from the feed,
        // changes the generated balancer copies, so it counts as
        // touched. A pure rename does not (groups reference uuids).
        $routedGroups = $this->routedGroupMembers($mdl);
        $routedMemberUuids = [];
        foreach ($routedGroups as $members) {
            foreach ($members as $memberUuid) {
                $routedMemberUuids[$memberUuid] = true;
            }
        }

        $byFp = [];
        $dupUuids = [];
        foreach ($oldRows as $nodeUuid => $row) {
            if (!isset($byFp[$row['fp']])) {
                $byFp[$row['fp']] = $nodeUuid; // first row wins on duplicates
            } else {
                // duplicate-fingerprint row: same identity as the row
                // kept in $byFp, so it can never match a feed entry of
                // its own -- it is always removed below, whether or
                // not the fingerprint survives in the feed
                $dupUuids[] = $nodeUuid;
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
                $changedNonTag = false;
                foreach ($mutable as $f) {
                    if (!isset($ndata[$f])) {
                        continue;
                    }
                    if ((string)$ndata[$f] !== $oldRows[$nodeUuid]['fields'][$f]) {
                        $changed = true;
                        if ($f !== 'tag') {
                            $changedNonTag = true;
                        }
                    }
                    $node->$f = $ndata[$f];
                }
                if ($changedNonTag && isset($routedMemberUuids[$nodeUuid])) {
                    $touched = true; // routed group member fields changed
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
        // rows left in $byFp disappeared from the feed, plus every
        // duplicate-fingerprint row collected above. NOTE: $byFp is
        // fingerprint => node uuid; iterating it as uuid => fingerprint
        // (the old code) called del() with the fingerprint string,
        // which matches no row -- removed was counted and reported
        // but the old node stayed (e.g. after a path change).
        $removedUuids = [];
        $toRemove = array_values($byFp);
        foreach ($dupUuids as $dupUuid) {
            if (!in_array($dupUuid, $toRemove, true)) {
                $toRemove[] = $dupUuid;
            }
        }
        foreach ($toRemove as $nodeUuid) {
            if ($nodeUuid === $activeUuid || isset($refTags[$oldRows[$nodeUuid]['tag']])
                || isset($routedMemberUuids[$nodeUuid])) {
                $touched = true;
            }
            $removedTags[$oldRows[$nodeUuid]['tag']] = true;
            $removedUuids[] = $nodeUuid;
            $mdl->nodes->node->del($nodeUuid);
            $removed++;
        }

        // Node-group cleanup for vanished nodes (same as delNode):
        // members lose the uuid, a fallback pointing at one resets to
        // '' (active node). Renames need nothing -- groups hold uuids.
        $groupFix = $this->cleanupGroupsForRemovedNodes($mdl, $removedUuids);
        foreach ($groupFix['changed'] as $groupUuid) {
            if (isset($routedGroups[$groupUuid])) {
                $touched = true;
            }
        }
        // A referenced group emptied by this refresh cannot generate;
        // warn and keep the old config running instead of reloading
        // into a generation failure.
        $emptiedReferenced = [];
        foreach ($groupFix['emptied'] as $groupUuid) {
            $refs = $this->groupRefs($mdl, $groupUuid);
            $referenced = $refs['is_default'];
            foreach ($refs['rules'] as $desc) {
                if ($desc['enabled'] == '1') {
                    $referenced = true;
                }
            }
            if ($referenced) {
                $group = $this->findByUuid($mdl->nodegroups->group, $groupUuid);
                $emptiedReferenced[] = $group != null
                    ? (string)$group->name : $groupUuid;
            }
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
        if (!empty($emptiedReferenced)) {
            $warning .= '节点组「' . implode('、', $emptiedReferenced)
                . '」的成员已全部从订阅中消失且仍被规则/默认出站引用，'
                . '未自动重载（旧配置继续运行）；请给组补成员或改掉引用后应用。';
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
            'groups_updated' => $groupFix['updated'],
        ];
        if ($warning !== '') {
            $result['warning'] = $warning;
        }

        // Conditional reload (P0-3): only when a config-referenced node
        // changed, and never when the active node was just cleared
        // (reloading with no active node would silently fall back to
        // freedom/direct) or a referenced node group was emptied
        // (generation would hard-fail). The running xray keeps the old
        // config until the user fixes the reference and applies.
        if ($touched && !$activeCleared && empty($emptiedReferenced)) {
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
            'flow', 'alter_id', 'xhttp_mode', 'fingerprint',
            'allow_insecure', 'public_key', 'short_id', 'spider_x',
            'tag', 'params'];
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
        // Speed-test primary/fallback URLs come from general settings
        // (never from the client). Validate here and again in the
        // script; an invalid configured value is an explicit error,
        // never silently replaced by the built-in default. They ride
        // inside the node JSON parameter, so no URL is ever spliced
        // into a shell command line.
        $speedPrimary = (string)$mdl->general->speed_test_url_primary;
        $speedFallback = (string)$mdl->general->speed_test_url_fallback;
        $err = $this->speedUrlError($speedPrimary, false);
        if ($err !== null) {
            return ['ok' => false, 'error' => '测速主地址配置非法：' . $err . '（在设置页修正）'];
        }
        $err = $this->speedUrlError($speedFallback, true);
        if ($err !== null) {
            return ['ok' => false, 'error' => '测速备地址配置非法：' . $err . '（在设置页修正）'];
        }
        $nd['_speed_primary'] = $speedPrimary;
        $nd['_speed_fallback'] = $speedFallback;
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
