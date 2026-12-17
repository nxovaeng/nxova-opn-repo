{#
 # Copyright (C) 2026 nxovaeng
 # All rights reserved.
 #}

<style>
    .help-block { overflow-wrap: anywhere; word-break: break-word; }
    /* UIBootgrid replaces the <table> with a Tabulator div; theme CSS
       (.tabulator-row .tabulator-cell) defaults cells to
       nowrap+ellipsis. Wrap instead so long tag/address/member text
       stays fully visible. Column widths below are em for fixed
       columns only: core measures data-width via outerWidth() at
       init, so % collapses in the hidden node-groups tab and
       overflows by the per-column margin in the visible one.
       Tag/address/source/members carry no data-width and flex-share
       the remaining width under layout:'fitColumns'. */
    .tabulator-row .tabulator-cell {
        white-space: normal;
        overflow: visible;
        text-overflow: clip;
        overflow-wrap: anywhere;
    }

    /* Description paragraphs sit directly in the pane, outside the 15px
       column padding forms/grids get; pad them to the same left line. */
    .tab-pane > p.text-muted, .content-box > p.text-muted, .content-box > p {
        padding-left: 15px; padding-right: 15px;
    }
</style>

<script>

    // Result banners: success/info auto-hide after 3s (delayMs
    // overrides; 0 = stay), danger/warning stay until the next
    // message. The timer lives on the element and is cleared on
    // every show, so repeat clicks are never hidden by a stale one.
    function showAlertMsg(el, cls, content, isHtml, delayMs) {
        var $el = $(el);
        clearTimeout($el.data('alertTimer'));
        $el.removeClass('hidden alert-success alert-danger alert-info alert-warning')
           .addClass(cls);
        if (isHtml) { $el.html(content); } else { $el.text(content); }
        var delay = (delayMs === undefined)
            ? ((cls === 'alert-success' || cls === 'alert-info') ? 3000 : 0)
            : delayMs;
        if (delay > 0) {
            $el.data('alertTimer', setTimeout(function() {
                $el.addClass('hidden');
            }, delay));
        }
    }
    function escHtml(s) {
        return $('<div>').text(s == null ? '' : String(s)).html();
    }

    $(document).ready(function() {
        window.__pings = {};
        window.__subCounts = {};
        window.__subCountsLoaded = false;
        window.__activeUuid = '';

        // ---- validation error + unapplied-changes banners ----
        // The runtime config is a generated copy: saving a node/rule/
        // setting does not change what xray runs until Apply. The
        // check compares the saved model (read from config.xml by
        // the backend) against the live config.json, so the banner
        // survives page refresh, appears right after any save, and
        // clears itself after Apply or a subscription auto-reload.
        // A build failure is NOT "unapplied": it goes to the
        // validation banner with the generator's error.
        var validationErr = "";
        var checkErr = "";
        function renderValidationBanner() {
            var msgs = [];
            if (validationErr) {
                msgs.push("上次配置生成失败（旧配置仍在运行）：" + validationErr);
            }
            if (checkErr && checkErr !== validationErr) {
                msgs.push("当前配置生成失败（旧配置仍在运行）：" + checkErr);
            }
            if (msgs.length) {
                $("#validationBanner").removeClass("hidden").text(msgs.join("\n"));
            } else {
                $("#validationBanner").addClass("hidden").text("");
            }
        }
        function refreshValidationBanner() {
            ajaxCall(url="/api/xray/service/getValidationError", sendData={}, callback=function(data, status) {
                validationErr = ((data && data['error']) || '').trim();
                renderValidationBanner();
            });
        }
        function refreshUnappliedBanner() {
            ajaxCall(url="/api/xray/service/checkConfig", sendData={}, callback=function(data, status) {
                var st = data && data['status'];
                if (st === 'unapplied') {
                    checkErr = "";
                    $("#unappliedBanner").removeClass("hidden")
                        .text("有未应用更改，运行时仍是旧配置。点底部「应用」生效。");
                } else if (st === 'error') {
                    $("#unappliedBanner").addClass("hidden").text("");
                    checkErr = ((data && data['error']) || '未知错误').trim();
                } else {
                    // ok, or unknown (check itself failed): never
                    // block the page on the banner refresh.
                    checkErr = "";
                    $("#unappliedBanner").addClass("hidden").text("");
                }
                renderValidationBanner();
            });
        }
        function refreshBanners() {
            refreshValidationBanner();
            refreshUnappliedBanner();
        }
        refreshBanners();
        // Any settings mutation (dialog save/delete, import,
        // subscription update, set-active) re-checks shortly after,
        // so the banner appears without a page refresh. Debounced;
        // the check/validation calls themselves are excluded.
        var bannerTimer = null;
        $(document).ajaxComplete(function(event, xhr, settings) {
            var url = (settings && settings.url) || '';
            if (url.indexOf('/api/xray/settings/') < 0) return;
            if (/\/(search|get)/.test(url)) return;  // read-only loads
            clearTimeout(bannerTimer);
            bannerTimer = setTimeout(refreshBanners, 400);
        });

        // ---- formatters ----
        var protoColors = {vless: 'label-primary', vmess: 'label-info', trojan: 'label-warning', shadowsocks: 'label-success'};

        // ---- grids ----
        $("#grid-nodes").UIBootgrid({
            search: '/api/xray/settings/searchNodes',
            get: '/api/xray/settings/getNode/',
            set: '/api/xray/settings/setNode/',
            add: '/api/xray/settings/addNode/',
            del: '/api/xray/settings/delNode/',
            toggle: '/api/xray/settings/toggleNode/',
            options: {
                formatters: {
                    protocolFmt: function(column, row) {
                        var p = row.protocol || '';
                        return '<span class="label ' + (protoColors[p] || 'label-default') + '">' + escHtml(p) + '</span>';
                    },
                    sourceFmt: function(column, row) {
                        if (!row.sub_id || row.sub_id === 'manual') {
                            return '<span class="label label-default">手动</span>';
                        }
                        var name = (window.__subNames || {})[row.sub_id];
                        return '<span class="label label-default">' + escHtml(name || '订阅') + '</span>';
                    },
                    latencyFmt: function(column, row) {
                        var rtt = window.__pings[row.uuid];
                        if (rtt === undefined) return '<span class="text-muted">—</span>';
                        if (rtt < 0) return '<span class="label label-danger">超时</span>';
                        var cls = rtt < 150 ? 'label-success' : (rtt < 300 ? 'label-warning' : 'label-danger');
                        return '<span class="label ' + cls + '">' + rtt + ' ms</span>';
                    },
                    activeFmt: function(column, row) {
                        if (row.uuid === window.__activeUuid) {
                            return '<i class="fa fa-star text-warning" title="活动节点"></i>';
                        }
                        return '<button type="button" class="btn btn-xs btn-link set-active" data-uuid="' + row.uuid + '" title="设为活动节点"><i class="fa fa-star-o"></i></button>';
                    },
                    pingFmt: function(column, row) {
                        return '<button type="button" class="btn btn-xs btn-default node-ping" data-uuid="' + row.uuid + '" data-tag="' + escHtml(row.tag || row.uuid.substring(0, 8)) + '">连通测试</button>';
                    },
                    probeFmt: function(column, row) {
                        return '<button type="button" class="btn btn-xs btn-default node-probe" data-uuid="' + row.uuid + '" data-tag="' + escHtml(row.tag || row.uuid.substring(0, 8)) + '">出口探测</button>';
                    },
                    // own commands column: the formatter MUST be named
                    // "commands" -- core opnsense_bootgrid.js only looks
                    // up that name for the commands column and ignores
                    // data-formatter there, so a custom name never runs
                    // and core's default delete silently swallows the
                    // referenced-delete refusal. Edit/copy keep the core
                    // command-* classes, delete is ours so the prompt can
                    // list referencing rules before anything is deleted
                    commands: function(column, row) {
                        return '<button type="button" class="btn btn-xs btn-default command-edit bootgrid-tooltip" data-row-id="' + row.uuid + '" title="编辑"><span class="fa fa-fw fa-pencil"></span></button>' +
                            '<button type="button" class="btn btn-xs btn-default command-copy bootgrid-tooltip" data-row-id="' + row.uuid + '" title="克隆"><span class="fa fa-fw fa-clone"></span></button>' +
                            '<button type="button" class="btn btn-xs btn-default node-del" data-uuid="' + row.uuid + '" title="删除"><span class="fa fa-fw fa-trash-o"></span></button>';
                    }
                }
            }        });
        $("#grid-subscriptions").UIBootgrid({
            search: '/api/xray/settings/searchSubscriptions',
            get: '/api/xray/settings/getSubscription/',
            add: '/api/xray/settings/addSubscription/',
            del: '/api/xray/settings/delSubscription/',
            options: {
                formatters: {
                    subUpdateFmt: function(column, row) {
                        return '<button type="button" class="btn btn-xs btn-default sub-update" data-uuid="' + row.uuid + '" title="拉取订阅并替换其节点"><i class="fa fa-refresh"></i> 更新</button>';
                    },
                    subCountFmt: function(column, row) {
                        if (!window.__subCountsLoaded) return '<span class="text-muted">—</span>';
                        return String(window.__subCounts[row.uuid] || 0);
                    },
                    // delete is ours: deleting a subscription cascades to
                    // its nodes, so the prompt must say how many nodes go
                    // and what happens to referencing rules
                    commands: function(column, row) {
                        return '<button type="button" class="btn btn-xs btn-default sub-del" data-uuid="' + row.uuid + '" title="删除"><span class="fa fa-fw fa-trash-o"></span></button>';
                    }
                }
            }        });

        // ---- node groups grid ----
        // Member/fallback display resolves uuids through this map;
        // refreshed whenever nodes change (delete/import/sub update).
        window.__nodesByUuid = {};
        var strategyNames = {roundRobin: 'roundRobin 轮换', random: 'random 随机', leastPing: 'leastPing 最低延迟'};
        function csvList(v) {
            return $.map(String(v || '').split(','), function(p) { return $.trim(p); })
                .filter(function(p) { return p !== ''; });
        }
        function nodeLabel(uuid) {
            var n = window.__nodesByUuid[uuid];
            if (!n) return uuid.substring(0, 8) + '（节点已不存在）';
            return (n.tag || uuid.substring(0, 8)) + (n.enabled === '1' ? '' : '（已停用）');
        }
        $("#grid-nodegroups").UIBootgrid({
            search: '/api/xray/settings/searchNodeGroups',
            get: '/api/xray/settings/getNodeGroup/',
            set: '/api/xray/settings/setNodeGroup/',
            add: '/api/xray/settings/addNodeGroup/',
            del: '/api/xray/settings/delNodeGroup/',
            toggle: '/api/xray/settings/toggleNodeGroup/',
            options: {
                formatters: {
                    // own toggle (not core rowtoggle) so a refused
                    // disable (group still referenced) can show why
                    groupToggleFmt: function(column, row) {
                        var on = parseInt(row.enabled, 10) === 1;
                        return '<span style="cursor: pointer;" class="fa fa-fw ' +
                            (on ? 'fa-check-square-o' : 'fa-square-o') +
                            ' group-toggle bootgrid-tooltip" data-value="' + (on ? '1' : '0') +
                            '" data-uuid="' + row.uuid + '" title="' + (on ? '停用' : '启用') + '"></span>';
                    },
                    membersFmt: function(column, row) {
                        var members = csvList(row.members);
                        if (!members.length) {
                            return '<span class="label label-danger">无成员</span>';
                        }
                        var names = $.map(members, function(u) { return nodeLabel(u); });
                        return escHtml(members.length + ' 个：' + names.join('、'));
                    },
                    strategyFmt: function(column, row) {
                        return escHtml(strategyNames[row.strategy] || row.strategy || '');
                    },
                    fallbackFmt: function(column, row) {
                        var fb = $.trim(row.fallback || '');
                        if (fb === '') return '活动节点';
                        if (fb === 'direct') return '直连（显式）';
                        if (fb === 'block') return '拦截（显式）';
                        if (fb.indexOf('node:') === 0) return escHtml(nodeLabel(fb.substring(5)));
                        return escHtml(fb);
                    },
                    // delete is ours: a referenced group needs the
                    // three-way prompt (cancel / rewrite / delete rules)
                    commands: function(column, row) {
                        return '<button type="button" class="btn btn-xs btn-default command-edit bootgrid-tooltip" data-row-id="' + row.uuid + '" title="编辑"><span class="fa fa-fw fa-pencil"></span></button>' +
                            '<button type="button" class="btn btn-xs btn-default command-copy bootgrid-tooltip" data-row-id="' + row.uuid + '" title="克隆"><span class="fa fa-fw fa-clone"></span></button>' +
                            '<button type="button" class="btn btn-xs btn-default group-del" data-uuid="' + row.uuid + '" title="删除"><span class="fa fa-fw fa-trash-o"></span></button>';
                    }
                }
            }        });
        function refreshNodeMap() {
            fetchAll('/api/xray/settings/searchNodes').done(function(rows) {
                var map = {};
                $.each(rows, function(i, r) { map[r.uuid] = r; });
                window.__nodesByUuid = map;
                $("#grid-nodegroups").bootgrid("reload");
            });
        }
        // group toggle with refusal message
        $(document).on('click', '.group-toggle', function() {
            var uuid = $(this).data('uuid');
            var target = String($(this).data('value')) === '1' ? '0' : '1';
            ajaxCall(url='/api/xray/settings/toggleNodeGroup/' + uuid + '/' + target,
                sendData={}, callback=function(data, status) {
                    if (data && (data['result'] === 'failed' || data['status'] === 'failed')) {
                        $("#groupResult").removeClass("text-success").addClass("text-danger")
                            .text(data['error'] || data['status_msg'] || '切换失败。');
                    } else {
                        $("#groupResult").removeClass("text-danger").addClass("text-success")
                            .text((target === '1' ? '节点组已启用' : '节点组已停用') + '，点底部「应用」生效。');
                    }
                    $("#grid-nodegroups").bootgrid("reload");
                });
        });
        // node toggle intercept: disabling the last enabled member of a
        // routed group is refused by the backend; core rowtoggle would
        // swallow that refusal, so handle the click ourselves (capture
        // phase, same pattern as batch delete below)
        document.addEventListener('click', function(e) {
            if (!e.target || !e.target.closest) return;
            var btn = e.target.closest('#grid-nodes .command-toggle');
            if (!btn) return;
            var uuid = btn.getAttribute('data-row-id');
            if (!uuid) return; // unknown markup: let core handle it
            e.preventDefault();
            e.stopPropagation();
            var target = btn.getAttribute('data-value') === '1' ? '0' : '1';
            ajaxCall(url='/api/xray/settings/toggleNode/' + uuid + '/' + target,
                sendData={}, callback=function(data, status) {
                    if (data && (data['result'] === 'failed' || data['status'] === 'failed')) {
                        showAlertMsg("#responseMsg", "alert-danger", data['error'] || data['status_msg'] || '切换失败。');
                    }
                    $("#grid-nodes").bootgrid("reload");
                    refreshNodeMap();
                });
        }, true);

        // ---- helpers ----
        function fetchAll(url) {
            var d = $.Deferred();
            ajaxCall(url=url, sendData={current: 1, rowCount: -1, searchPhrase: '', sort: {}}, callback=function(data, status) {
                d.resolve(data['rows'] || []);
            });
            return d.promise();
        }

        // ---- subscription node counts (a node's sub_id is its subscription uuid) ----
        function refreshSubCounts() {
            fetchAll('/api/xray/settings/searchNodes').done(function(rows) {
                var counts = {};
                $.each(rows, function(i, r) {
                    if (r.sub_id && r.sub_id !== 'manual') {
                        counts[r.sub_id] = (counts[r.sub_id] || 0) + 1;
                    }
                });
                window.__subCounts = counts;
                window.__subCountsLoaded = true;
                $("#grid-subscriptions").bootgrid("reload");
            });
        }
        refreshSubCounts();
        refreshNodeMap();
        $('a[href="#nodegroups"]').on('shown.bs.tab', function() { refreshNodeMap(); });
        $('a[href="#subscriptions"]').on('shown.bs.tab', function() { refreshSubCounts(); });

        // ---- subscription names for the node list "source" column ----
        // a node's sub_id is its subscription uuid; the formatter above
        // renders the subscription name from this map, falling back to
        // the generic "订阅" until the map loads or the subscription is gone.
        window.__subNames = {};
        function refreshSubNames() {
            fetchAll('/api/xray/settings/searchSubscriptions').done(function(rows) {
                var names = {};
                $.each(rows, function(i, r) { names[r.uuid] = r.name; });
                window.__subNames = names;
                $("#grid-nodes").bootgrid("reload");
            });
        }
        refreshSubNames();
        $('a[href="#nodes"]').on('shown.bs.tab', function() { refreshSubNames(); });

        function setActive(uuid) {
            if (!uuid) return;
            ajaxCall(url="/api/xray/settings/setActiveNode/" + uuid, sendData={}, callback=function(data, status) {
                if (data['result'] === 'saved') {
                    window.__activeUuid = uuid;
                    updateActiveUI();
                    showAlertMsg("#responseMsg", "alert-success", "活动节点已切换，点底部「应用」生效。", true);
                }
            });
        }

        function updateActiveUI() {
            ajaxCall(url="/api/xray/settings/getActiveNode", sendData={}, callback=function(data, status) {
                window.__activeUuid = (data && data['uuid']) || '';
                var activeTag = (data && data['tag']) || '';
                $("#activeNodeTag").text(activeTag || '未设置');
                $("#grid-nodes").bootgrid("reload");
            });
        }
        updateActiveUI();

        $(document).on('click', '.set-active', function() { setActive($(this).data('uuid')); });

        // ---- delete node/subscription with reference prompt ----
        // Rules reference nodes by tag and the active node by uuid, so a
        // deletion first asks the backend what it would affect
        // (nodeRefs), lists the referencing rules, and lets the user pick
        // how to handle them. The backend refuses a modeless delete of a
        // referenced node, so skipping this prompt cannot dangle a rule.
        var ruleTypeNames = {domain: '域名', ip: 'IP', source: '来源', port: '端口', inbound: '入站', protocol: '协议'};
        function trunc(s, n) {
            s = String(s == null ? '' : s);
            return s.length > n ? s.substring(0, n) + '…' : s;
        }
        function deleteMessageLines(data, isSub, subCount) {
            var lines = [];
            if (isSub) {
                lines.push('将删除 ' + subCount + ' 个订阅及其全部 ' + (data.node_count || 0) + ' 个节点。');
            } else {
                lines.push('将删除 ' + (data.node_count || 0) + ' 个节点。');
            }
            if (data.nodes && data.nodes.length) {
                var tags = $.map(data.nodes.slice(0, 10), function(n) {
                    return n.tag + '（' + n.source + '）' + (n.is_active ? '★活动' : '');
                });
                lines.push('节点：' + tags.join('、') +
                    (data.nodes.length > 10 ? ' 等共 ' + data.nodes.length + ' 个' : ''));
            }
            if (data.is_active) {
                lines.push('其中包含当前活动节点，删除后活动节点将被清空，需重新选择并应用（在此之前旧配置继续运行）。');
            }
            if (data.rules && data.rules.length) {
                lines.push('以下 ' + data.rules.length + ' 条路由规则引用了这些节点，删除后引用将失效，请选择处理方式：');
                $.each(data.rules.slice(0, 10), function(i, r) {
                    lines.push('· [' + (ruleTypeNames[r.type] || r.type) + '] ' +
                        trunc(r.values, 60) + ' → ' + r.outbound_tag +
                        (r.enabled === '1' ? '' : '（已停用）'));
                });
                if (data.rules.length > 10) {
                    lines.push('· …等共 ' + data.rules.length + ' 条');
                }
            }
            if (data.groups && data.groups.length) {
                lines.push('以下 ' + data.groups.length + ' 个节点组包含这些节点，删除时将同步清理（成员移除、fallback 重置为活动节点）：');
                $.each(data.groups, function(i, g) {
                    var parts = [];
                    if (g.is_member) {
                        parts.push('成员：' + $.map(g.member_nodes || [], function(n) { return n.tag; }).join('、'));
                    }
                    if (g.is_fallback) {
                        parts.push('fallback 指向：' + $.map(g.fallback_nodes || [], function(n) { return n.tag; }).join('、'));
                    }
                    lines.push('· 节点组「' + g.name + '」' + (g.enabled === '1' ? '' : '（已停用）') +
                        '（' + parts.join('；') + '），删除后剩余成员 ' + g.remaining_members + ' 个' +
                        (g.remaining_members === 0 ? '——组将变空，引用它的规则/默认出站将按所选方式同步处理' : ''));
                });
            }
            return lines;
        }
        function doDelete(isSub, ids, mode) {
            var url = (isSub ? '/api/xray/settings/delSubscription/'
                             : '/api/xray/settings/delNode/') + ids.join(',');
            ajaxCall(url=url, sendData={mode: mode}, callback=function(data, status) {
                if (data && data['result'] === 'deleted') {
                    var msg = isSub
                        ? '订阅已删除，连带删除 ' + (data['nodes_deleted'] || 0) + ' 个节点。'
                        : '已删除 ' + (data['nodes_deleted'] || 0) + ' 个节点。';
                    if (data['rules_rewritten']) {
                        msg += data['rules_rewritten'] + ' 条引用规则已改走默认节点。';
                    }
                    if (data['rules_deleted']) {
                        msg += data['rules_deleted'] + ' 条引用规则已连带删除。';
                    }
                    if (data['active_cleared']) {
                        msg += '活动节点已清空，请重新选择活动节点。';
                    }
                    if (data['groups_updated']) {
                        msg += '已同步清理 ' + data['groups_updated'] + ' 个节点组（成员移除/fallback 重置）。';
                    }
                    if (data['emptied_groups'] && data['emptied_groups'].length) {
                        msg += '节点组「' + data['emptied_groups'].join('、') + '」已无成员，引用它的规则/默认出站已同步处理。';
                    }
                    if (data['default_reset']) {
                        msg += '默认出站原指向变空的节点组，已重置为活动节点。';
                    }
                    msg += '点底部「应用」生效。';
                    if (isSub) {
                        $("#subResult").removeClass("text-danger").addClass("text-success").text(msg);
                    } else {
                        showAlertMsg("#responseMsg", "alert-success", escHtml(msg), true);
                    }
                    $("#grid-nodes").bootgrid("reload");
                    $("#grid-subscriptions").bootgrid("reload");
                    $("#grid-nodegroups").bootgrid("reload");
                    refreshSubCounts();
                    refreshSubNames();
                    refreshNodeMap();
                    updateActiveUI();
                } else {
                    var err = '删除失败：' + ((data && data['error']) || '未知错误');
                    if (isSub) {
                        $("#subResult").removeClass("text-success").addClass("text-danger").text(err);
                    } else {
                        showAlertMsg("#responseMsg", "alert-danger", escHtml(err), true);
                    }
                }
            });
        }
        function confirmDelete(isSub, ids) {
            if (!ids.length) return;
            var send = isSub ? {subscriptions: ids} : {uuids: ids};
            ajaxCall(url="/api/xray/settings/nodeRefs", sendData=send, callback=function(data, status) {
                var title = isSub ? '删除订阅' : '删除节点';
                if (!data || data['result'] !== 'ok') {
                    // reference check failed: still confirm, but delete
                    // modeless so the backend refuses if referenced
                    stdDialogConfirm(title, '引用检查失败，确定删除？（若节点被规则引用，后端将拒绝删除）',
                        '删除', '取消', function() { doDelete(isSub, ids, ''); }, 'danger');
                    return;
                }
                var html = $.map(deleteMessageLines(data, isSub, ids.length),
                    function(l) { return escHtml(l); }).join('<br>');
                var referenced = (data.rules && data.rules.length) || data.is_active || (data.groups && data.groups.length);
                if (!referenced) {
                    stdDialogConfirm(title, html + '<br>确定删除？', '删除', '取消',
                        function() { doDelete(isSub, ids, 'default'); }, 'danger');
                    return;
                }
                BootstrapDialog.show({
                    title: title,
                    message: html,
                    type: BootstrapDialog.TYPE_WARNING,
                    buttons: [
                        {label: '取消', action: function(d) { d.close(); }},
                        {label: '删除，引用改走默认（组同步清理）', cssClass: 'btn-warning',
                         action: function(d) { d.close(); doDelete(isSub, ids, 'default'); }},
                        {label: '删除，并连带删除引用规则', cssClass: 'btn-danger',
                         action: function(d) { d.close(); doDelete(isSub, ids, 'delete_rules'); }}
                    ]
                });
            });
        }
        $(document).on('click', '.node-del', function() {
            confirmDelete(false, [$(this).data('uuid')]);
        });
        $(document).on('click', '.sub-del', function() {
            confirmDelete(true, [$(this).data('uuid')]);
        });
        // Batch delete-selected: intercept in the capture phase, before
        // UIBootgrid's own handler, so the same reference prompt runs.
        // If core ever renames the class this stops intercepting and the
        // backend refusal still prevents dangling references.
        document.addEventListener('click', function(e) {
            if (!e.target || !e.target.closest) return;
            var btn = e.target.closest(
                '#grid-nodes .command-delete-selected, #grid-subscriptions .command-delete-selected, #grid-nodegroups .command-delete-selected');
            if (!btn) return;
            e.preventDefault();
            e.stopPropagation();
            if (e.target.closest('#grid-nodegroups')) {
                confirmDeleteGroup($('#grid-nodegroups').bootgrid('getSelectedRows') || []);
                return;
            }
            var isSub = !!e.target.closest('#grid-subscriptions');
            var ids = $(isSub ? '#grid-subscriptions' : '#grid-nodes')
                .bootgrid('getSelectedRows') || [];
            confirmDelete(isSub, ids);
        }, true);


        // ---- delete node group with reference prompt ----
        // First confirm, then delete modeless: an unreferenced group
        // goes away; a referenced one is refused with the reference
        // list, and the three-way dialog picks how to handle it.
        function doDeleteGroup(ids, mode) {
            ajaxCall(url='/api/xray/settings/delNodeGroup/' + ids.join(','),
                sendData={mode: mode}, callback=function(data, status) {
                    if (data && data['result'] === 'deleted') {
                        var msg = '已删除 ' + (data['groups_deleted'] || 0) + ' 个节点组。';
                        if (data['rules_rewritten']) {
                            msg += data['rules_rewritten'] + ' 条引用规则已改走默认（活动节点/默认组）。';
                        }
                        if (data['rules_deleted']) {
                            msg += data['rules_deleted'] + ' 条引用规则已连带删除。';
                        }
                        if (data['default_reset']) {
                            msg += '默认出站原指向被删组，已重置为活动节点。';
                        }
                        msg += '点底部「应用」生效。';
                        $("#groupResult").removeClass("text-danger").addClass("text-success").text(msg);
                        $("#grid-nodegroups").bootgrid("reload");
                    } else if (data && data['referenced']) {
                        var lines = ['以下引用指向要删除的节点组，请选择处理方式：'];
                        $.each(data.groups || [], function(i, g) {
                            var parts = [];
                            if (g.rules && g.rules.length) {
                                parts.push(g.rules.length + ' 条路由规则');
                            }
                            if (g.is_default) {
                                parts.push('默认出站');
                            }
                            lines.push('· 节点组「' + g.name + '」被' + parts.join('、') + '引用');
                        });
                        $.each((data.rules || []).slice(0, 10), function(i, r) {
                            lines.push('· [' + (ruleTypeNames[r.type] || r.type) + '] ' +
                                trunc(r.values, 60) + ' → 节点组' +
                                (r.enabled === '1' ? '' : '（已停用）'));
                        });
                        if (data.rules && data.rules.length > 10) {
                            lines.push('· …等共 ' + data.rules.length + ' 条规则');
                        }
                        if (data.is_default) {
                            lines.push('默认出站正指向被删组：无论选哪种处理，默认出站都会重置为活动节点。');
                        }
                        var html = $.map(lines, function(l) { return escHtml(l); }).join('<br>');
                        BootstrapDialog.show({
                            title: '删除节点组',
                            message: html,
                            type: BootstrapDialog.TYPE_WARNING,
                            buttons: [
                                {label: '取消', action: function(d) { d.close(); }},
                                {label: '删除，引用规则改走默认', cssClass: 'btn-warning',
                                 action: function(d) { d.close(); doDeleteGroup(ids, 'default'); }},
                                {label: '删除，并连带删除引用规则', cssClass: 'btn-danger',
                                 action: function(d) { d.close(); doDeleteGroup(ids, 'delete_rules'); }}
                            ]
                        });
                    } else {
                        $("#groupResult").removeClass("text-success").addClass("text-danger")
                            .text('删除失败：' + ((data && data['error']) || '未知错误'));
                    }
                });
        }
        function confirmDeleteGroup(ids) {
            if (!ids.length) return;
            stdDialogConfirm('删除节点组',
                '确定删除 ' + ids.length + ' 个节点组？若被路由规则或默认出站引用，会再提示选择处理方式。',
                '删除', '取消', function() { doDeleteGroup(ids, ''); }, 'danger');
        }
        $(document).on('click', '.group-del', function() {
            confirmDeleteGroup([$(this).data('uuid')]);
        });

        // ---- import nodes ----
        $("#importNodesAct").click(function() {
            var links = $("#importLinks").val();
            if (!links.trim()) return;
            ajaxCall(url="/api/xray/settings/importNodes", sendData={links: links, sub_id: 'manual'}, callback=function(data, status) {
                var $r = $("#importResult");
                if (data['result'] === 'saved') {
                    $r.removeClass("text-danger").addClass("text-success")
                      .text("成功导入 " + (data['added'] || 0) + " 个节点。");
                    $("#importLinks").val('');
                    $("#grid-nodes").bootgrid("reload");
                    refreshNodeMap();
                    updateActiveUI();
                } else {
                    $r.removeClass("text-success").addClass("text-danger")
                      .text("导入失败：" + (data['error'] || '没有可解析的链接'));
                }
            });
        });

        // ---- subscriptions ----
        function updateSub(uuid, done) {
            ajaxCall(url="/api/xray/settings/updateSubscription", sendData={uuid: uuid}, callback=function(data, status) {
                done(data);
            });
        }
        $(document).on('click', '.sub-update', function() {
            var uuid = $(this).data('uuid');
            var $r = $("#subResult");
            $r.removeClass("text-success text-danger").text("更新中…");
            updateSub(uuid, function(data) {
                if (data['result'] === 'saved') {
                    var msg = "订阅已更新，新增 " + (data['added'] || 0) + " 个，更新 " + (data['updated'] || 0) + " 个，删除 " + (data['removed'] || 0) + " 个。";
                    if (data['rules_remapped']) {
                        msg += data['rules_remapped'] + " 条规则已跟随节点改名更新出站。";
                    }
                    if (data['rules_rewritten']) {
                        msg += data['rules_rewritten'] + " 条规则引用的节点已消失，已改走默认节点。";
                    }
                    if (data['groups_updated']) {
                        msg += "已同步清理 " + data['groups_updated'] + " 个节点组（成员移除/fallback 重置）。";
                    }
                    if (data['reloaded']) {
                        msg += "命中配置的节点有变化，已自动重载生效。";
                    } else if (data['reload_error']) {
                        msg += data['reload_error'];
                    }
                    if (data['warning']) {
                        msg += data['warning'];
                    } else if (!data['reloaded'] && !data['reload_error']) {
                        msg += "点底部「应用」生效。";
                    }
                    $r.addClass("text-success").text(msg);
                    $("#grid-nodes").bootgrid("reload");
                    $("#grid-nodegroups").bootgrid("reload");
                    updateActiveUI();
                    refreshSubCounts();
                    refreshSubNames();
                    refreshNodeMap();
                    refreshValidationBanner();
                } else {
                    $r.addClass("text-danger").text("更新失败：" + (data['error'] || '拉取或解析失败'));
                }
            });
        });
        $("#addSubAct").click(function(e) {
            // Do NOT click the grid's tfoot add button: UIBootgrid
            // replaces the original <table> with a <div> at init, so
            // the tfoot button is detached and that click hits an
            // empty set (silent no-op). Call the grid instance's add
            // command instead (the same method its own toolbar button
            // calls), which opens DialogSubscription.
            var bg = $("#grid-subscriptions").data('UIBootgrid');
            if (bg) { bg.command_add(e); }
        });
        $("#updateAllSubsAct").click(function() {
            var $r = $("#subResult");
            fetchAll('/api/xray/settings/searchSubscriptions').done(function(rows) {
                if (!rows.length) { $r.text("没有订阅。"); return; }
                $r.removeClass("text-success text-danger").text("更新中…（0/" + rows.length + "）");
                var ok = 0, added = 0, updated = 0, removed = 0, rulesRemapped = 0, rulesRewritten = 0, groupsUpdated = 0, anyReloaded = false, anyWarning = '';
                var chain = $.Deferred().resolve();
                $.each(rows, function(i, row) {
                    chain = chain.then(function() {
                        var d = $.Deferred();
                        updateSub(row.uuid, function(data) {
                            if (data['result'] === 'saved') {
                                ok++; added += (data['added'] || 0); updated += (data['updated'] || 0); removed += (data['removed'] || 0);
                                rulesRemapped += (data['rules_remapped'] || 0); rulesRewritten += (data['rules_rewritten'] || 0); groupsUpdated += (data['groups_updated'] || 0);
                                if (data['reloaded']) { anyReloaded = true; }
                                if (data['warning']) { anyWarning = data['warning']; }
                            }
                            $r.text("更新中…（" + (i + 1) + "/" + rows.length + "）");
                            d.resolve();
                        });
                        return d.promise();
                    });
                });
                chain.done(function() {
                    var msg;
                    if (added === 0 && updated === 0 && removed === 0) {
                        msg = "全部更新完成：" + ok + "/" + rows.length + " 个订阅，节点未变化。";
                    } else {
                        msg = "全部更新完成：" + ok + "/" + rows.length + " 个订阅，新加 " + added + " 个，更新 " + updated + " 个，删除 " + removed + " 个。";
                    }
                    if (rulesRemapped) { msg += rulesRemapped + " 条规则已跟随节点改名更新出站。"; }
                    if (rulesRewritten) { msg += rulesRewritten + " 条规则引用的节点已消失，已改走默认节点。"; }
                    if (groupsUpdated) { msg += "已同步清理 " + groupsUpdated + " 个节点组。"; }
                    if (anyReloaded) { msg += "命中配置的改动已自动重载生效。"; }
                    if (anyWarning) { msg += anyWarning; }
                    else if (!anyReloaded) { msg += "点底部「应用」生效。"; }
                    $r.addClass("text-success").text(msg);
                    $("#grid-nodes").bootgrid("reload");
                    $("#grid-nodegroups").bootgrid("reload");
                    updateActiveUI();
                    refreshNodeMap();
                    refreshValidationBanner();
                });
            });
        });

        // ---- ping ----
        $("#pingNodesAct").click(function() {
            var $btn = $(this);
            $btn.prop("disabled", true);
            ajaxCall(url="/api/xray/settings/pingNodes", sendData={uuids: []}, callback=function(data, status) {
                $btn.prop("disabled", false);
                window.__pings = data['pings'] || {};
                var total = 0, alive = 0, best = null;
                $.each(window.__pings, function(uuid, rtt) {
                    total++;
                    if (rtt >= 0) { alive++; if (best === null || rtt < best) best = rtt; }
                });
                $("#pingResult").text(total ? ("共 " + total + " 个节点，" + alive + " 个可达" + (best !== null ? "，最低延迟 " + best + " ms" : "") + "。") : "没有节点。");
                $("#grid-nodes").bootgrid("reload");
            });
        });

        // ---- single-node ping (same pingNodes endpoint, one uuid) ----
        $(document).on('click', '.node-ping', function() {
            var $btn = $(this);
            var uuid = $btn.data('uuid');
            var tag = $btn.data('tag') || uuid;
            $btn.prop('disabled', true).text('测试中…');
            ajaxCall(url="/api/xray/settings/pingNodes", sendData={uuids: [uuid]}, callback=function(data, status) {
                $btn.prop('disabled', false).text('连通测试');
                var pings = data['pings'] || {};
                if (pings[uuid] !== undefined) {
                    window.__pings[uuid] = pings[uuid];
                    $("#pingResult").text(tag + '：' + (pings[uuid] >= 0 ? pings[uuid] + ' ms' : '超时') + '。');
                    $("#grid-nodes").bootgrid("reload");
                }
            });
        });

        // ---- single-node egress probe: 204 delay + egress IP + speed,
        // three independent segments, partial failure shown per segment ----
        $(document).on('click', '.node-probe', function() {
            var $btn = $(this);
            var uuid = $btn.data('uuid');
            var tag = $btn.data('tag') || uuid;
            var $r = $("#probeResult");
            $btn.prop('disabled', true).text('探测中…');
            ajaxCall(url="/api/xray/settings/probeNode", sendData={uuid: uuid, probe: $("#probeAddrSel").val()}, callback=function(data, status) {
                $btn.prop('disabled', false).text('出口探测');
                data = data || {};
                var segs = [], failed = 0;
                if (data['delay_ms'] !== null && data['delay_ms'] !== undefined) {
                    segs.push('204 延迟 ' + data['delay_ms'] + ' ms' + (data['delay_source'] ? '（' + data['delay_source'] + '）' : ''));
                } else {
                    failed++;
                    segs.push('204 延迟失败' + (data['delay_error'] ? '（' + data['delay_error'] + '）' : ''));
                }
                if (data['ip']) {
                    var ipSeg = '出口 ' + data['ip'];
                    var ipMeta = [];
                    if (data['loc']) ipMeta.push(data['loc']);
                    if (data['ip_source']) ipMeta.push(data['ip_source']);
                    if (ipMeta.length) ipSeg += '（' + ipMeta.join('，') + '）';
                    segs.push(ipSeg);
                } else {
                    failed++;
                    segs.push('出口未知' + (data['ip_error'] ? '（' + data['ip_error'] + '）' : ''));
                }
                if (data['speed_mbps'] !== null && data['speed_mbps'] !== undefined) {
                    var spSeg = '下载 ' + data['speed_mbps'] + ' Mbps';
                    var spMeta = [];
                    if (data['speed_source']) spMeta.push(data['speed_source']);
                    if (data['speed_bytes']) spMeta.push((data['speed_bytes'] / 1048576).toFixed(1) + ' MB');
                    if (spMeta.length) spSeg += '（' + spMeta.join('，') + '）';
                    segs.push(spSeg);
                } else {
                    failed++;
                    segs.push('速度未测到' + (data['speed_error'] ? '（' + data['speed_error'] + '）' : ''));
                }
                // Failure before all segments (temp xray start etc.)
                // carries one top-level error and no segment errors.
                if (failed === 3 && !data['delay_error'] && !data['ip_error'] && !data['speed_error'] && data['error']) {
                    segs = ['探测失败：' + data['error']];
                }
                // .text() escapes everything; segment errors carry raw
                // curl/endpoint text and must never become markup.
                var cls = failed === 0 ? 'alert-success' : (failed === 3 ? 'alert-danger' : 'alert-warning');
                $r.removeClass("hidden alert-success alert-warning alert-danger")
                  .addClass("alert " + cls)
                  .text(tag + '：' + segs.join('；') + '。');
            });
        });

        // ---- outbound test (live config path via socks inbound, 204 + latency) ----
        $("#testOutboundAct").click(function() {
            var $btn = $(this);
            var $r = $("#outboundTestResult");
            $btn.prop("disabled", true);
            $r.removeClass("text-success text-danger").text("测试中…");
            ajaxCall(url="/api/xray/service/testOutbound", sendData={}, callback=function(data, status) {
                $btn.prop("disabled", false);
                if (data && data['ok']) {
                    $r.addClass("text-success").text("通，" + (data['ms'] || 0) + " ms（经当前配置的默认出站）。");
                } else {
                    $r.addClass("text-danger").text("断：" + ((data && data['error']) || '探针失败'));
                }
            });
        });

        // ---- apply ----
        $("#reconfigureAct").click(function() {
            $("#reconfigureAct_progress").addClass("fa fa-spinner fa-pulse");
            ajaxCall(url="/api/xray/service/reconfigure", sendData={}, callback=function(data, status) {
                $("#reconfigureAct_progress").removeClass("fa fa-spinner fa-pulse");
                var msg = data['status'] == 'ok' ? "配置已应用。" : (data['status_msg'] || "应用失败。");
                var cls = data['status'] == 'ok' ? "alert-success" : "alert-danger";
                showAlertMsg("#responseMsg", cls, escHtml(msg), true);
                updateServiceControlUI('xray');
                refreshBanners();
            });
        });

        updateServiceControlUI('xray');


        // ---- node group dialog: members multi-select + fallback dropdown ----
        // Model fields stay TextFields (members = comma uuids, fallback =
        // ''/direct/block/node:<uuid>); the original inputs stay hidden
        // and are what gets submitted, the selects next to them are the
        // editors. Node options carry source subscription, address and
        // a disabled marker; stale uuids stay selectable so editing
        // never silently drops them (backend validation reports them).
        function groupField(name) {
            return $('#DialogGroup').find('input,select,textarea').filter(function() {
                return this.id && (this.id === name || this.id.endsWith('.' + name));
            });
        }
        function buildGroupDialog() {
            var $members = groupField('members');
            var $fallback = groupField('fallback');
            if (!$members.length || !$fallback.length) return;
            var curMembers = csvList($members.val());
            var curFallback = $.trim($fallback.val() || '');
            $.when(fetchAll('/api/xray/settings/searchNodes'),
                   fetchAll('/api/xray/settings/searchSubscriptions'))
            .done(function(rows, subs) {
                var subNames = {};
                $.each(subs, function(i, r) { subNames[r.uuid] = r.name; });
                function optText(r) {
                    var label = (!r.sub_id || r.sub_id === 'manual')
                        ? '手动' : (subNames[r.sub_id] || '订阅已删除');
                    var text = (r.tag || r.uuid.substring(0, 8)) + '（' + label + '）';
                    if (r.address) text += ' ' + r.address + ':' + (r.port || '');
                    if (r.enabled !== '1') text += '（已停用）';
                    return text;
                }
                var known = {};
                $.each(rows, function(i, r) { known[r.uuid] = true; });

                // checkbox list instead of a <select multiple>: no
                // Ctrl/Cmd-click needed, selected count always visible
                var $msel = $('#groupMembersSelect');
                if (!$msel.length) {
                    $msel = $('<div id="groupMembersSelect" style="border:1px solid #ccc;border-radius:4px;padding:6px 10px;max-height:220px;overflow-y:auto;"></div>');
                    $members.hide().after($msel);
                }
                $msel.empty();
                var $mcount = $('<div class="text-muted" style="margin-bottom:4px;"></div>');
                $msel.append($mcount);
                function memberCheckbox(uuid, text) {
                    var $label = $('<label style="display:block;font-weight:normal;margin:2px 0;cursor:pointer;"></label>');
                    var $cb = $('<input type="checkbox" class="group-member-cb">').val(uuid);
                    if ($.inArray(uuid, curMembers) !== -1) $cb.prop('checked', true);
                    $label.append($cb).append(document.createTextNode(' ' + text));
                    return $label;
                }
                $.each(rows, function(i, r) {
                    $msel.append(memberCheckbox(r.uuid, optText(r)));
                });
                $.each(curMembers, function(i, u) {
                    if (!known[u]) {
                        $msel.append(memberCheckbox(u, u + '（节点已不存在）'));
                    }
                });
                function selectedMembers() {
                    return $msel.find('.group-member-cb:checked').map(function() {
                        return $(this).val();
                    }).get();
                }
                function refreshMemberCount() {
                    $mcount.text('勾选成员（至少 1 个），已选 ' + selectedMembers().length + ' 个');
                }
                refreshMemberCount();

                var $fsel = $('#groupFallbackSelect');
                if (!$fsel.length) {
                    $fsel = $('<select class="form-control" id="groupFallbackSelect"></select>');
                    $fallback.hide().after($fsel);
                }
                function buildFallbackOptions() {
                    var selected = selectedMembers();
                    var cur = $fsel.data('cur');
                    if (cur === undefined) cur = curFallback;
                    $fsel.empty();
                    $fsel.append($('<option>').val('').text('活动节点（默认）'));
                    $fsel.append($('<option>').val('direct').text('直连（显式）'));
                    $fsel.append($('<option>').val('block').text('拦截（显式）'));
                    var $group = $('<optgroup>').attr('label', '指定节点（非成员）');
                    $.each(rows, function(i, r) {
                        if ($.inArray(r.uuid, selected) !== -1) return;
                        $group.append($('<option>').val('node:' + r.uuid).text(optText(r)));
                    });
                    $fsel.append($group);
                    // keep a now-invalid current value visible instead of
                    // silently switching it (member / deleted node)
                    if (cur && $fsel.find('option').filter(function() {
                            return $(this).val() === cur;
                        }).length === 0) {
                        var staleText = cur;
                        if (cur.indexOf('node:') === 0) {
                            var fu = cur.substring(5);
                            staleText = ($.inArray(fu, selected) !== -1)
                                ? nodeLabel(fu) + '（已是成员，请改选）'
                                : cur + '（节点已不存在）';
                        }
                        $fsel.append($('<option>').val(cur).text(staleText));
                    }
                    $fsel.val(cur);
                    $fallback.val($fsel.val() || '');
                }
                $fsel.data('cur', curFallback);
                buildFallbackOptions();
                $msel.off('change.groupdlg').on('change.groupdlg', '.group-member-cb', function() {
                    $members.val(selectedMembers().join(','));
                    refreshMemberCount();
                    $fsel.data('cur', $fsel.val() || '');
                    buildFallbackOptions();
                });
                $fsel.off('change.groupdlg').on('change.groupdlg', function() {
                    $fsel.data('cur', $fsel.val() || '');
                    $fallback.val($fsel.val() || '');
                });
                $members.val(curMembers.join(','));
            });
        }
        $(document).on('shown.bs.modal', '#DialogGroup', function() { setTimeout(buildGroupDialog, 60); });
        // save (or cancel) -> grid reflects the stored group either way
        $(document).on('hidden.bs.modal', '#DialogGroup', function() {
            $("#grid-nodegroups").bootgrid("reload");
        });

        // ---- node dialog cascade (3x-ui style: protocol -> credentials, network/security -> stream fields) ----
        function nodeField(name) {
            return $('#DialogNode').find('input,select,textarea').filter(function() {
                return this.id && (this.id === name || this.id.endsWith('.' + name));
            });
        }
        function showRow($f, show) { if ($f.length) $f.closest('tr').toggle(!!show); }
        function cascadeNode() {
            var proto = nodeField('protocol').val() || '';
            var net = nodeField('network').val() || '';
            var sec = nodeField('security').val() || '';
            showRow(nodeField('user_id'), proto === 'vless' || proto === 'vmess');
            showRow(nodeField('password'), proto === 'trojan' || proto === 'shadowsocks');
            showRow(nodeField('ss_method'), proto === 'shadowsocks');
            showRow(nodeField('vmess_cipher'), proto === 'vmess');
            showRow(nodeField('flow'), proto === 'vless');
            showRow(nodeField('alter_id'), proto === 'vmess');
            showRow(nodeField('path'), net === 'ws' || net === 'xhttp' || net === 'grpc');
            showRow(nodeField('host'), net === 'ws' || net === 'xhttp');
            showRow(nodeField('xhttp_mode'), net === 'xhttp');
            showRow(nodeField('sni'), sec === 'tls' || sec === 'reality');
            showRow(nodeField('fingerprint'), sec === 'tls' || sec === 'reality');
            showRow(nodeField('allow_insecure'), sec === 'tls');
            showRow(nodeField('public_key'), sec === 'reality');
            showRow(nodeField('short_id'), sec === 'reality');
            showRow(nodeField('spider_x'), sec === 'reality');
        }
        $(document).on('change', '#DialogNode select', cascadeNode);
        $(document).on('shown.bs.modal', '#DialogNode', function() { setTimeout(cascadeNode, 60); });
    });
    // Long subscription URL ellipsis-truncates in the dialog input;
    // full value on hover.
    $(document).on('mouseover focus', 'input[id="subscription.url"]',
        function() { this.title = this.value; });
</script>

<div id="validationBanner" class="alert alert-danger hidden" role="alert" style="white-space: pre-wrap;"></div>
<div id="unappliedBanner" class="alert alert-warning hidden" role="alert"></div>
<ul class="nav nav-tabs" data-tabs="tabs" id="maintabs">
    <li class="active"><a data-toggle="tab" href="#nodes">节点</a></li>
    <li><a data-toggle="tab" href="#nodegroups">节点组</a></li>
    <li><a data-toggle="tab" href="#subscriptions">订阅</a></li>
    <li><a data-toggle="tab" href="#import">快捷导入</a></li>
</ul>
<div class="tab-content content-box">
    <div id="nodes" class="tab-pane fade in active">
        <div class="alert alert-info" style="padding: 8px 12px; margin-bottom: 10px;">
            <div class="pull-right">
                <button class="btn btn-default btn-sm" id="testOutboundAct" type="button">测试出站</button>
            </div>
            <div style="line-height: 30px;">
                当前活动节点：<b id="activeNodeTag">未设置</b>
                <span id="outboundTestResult" style="margin-left: 10px;"></span>
            </div>
            <div class="clearfix"></div>
            <small class="text-muted">默认出站为“活动节点”时，未命中规则的流量走活动节点；默认出站也可设为某个节点组（见「节点组」页与「设置」页）。点节点行里的 ☆ 设为活动，设好后点底部「应用」生效。</small>
        </div>
        <table id="grid-nodes" class="table table-condensed table-hover table-striped" data-editDialog="DialogNode">
            <thead>
                <tr>
                    <th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
                    <th data-column-id="enabled" data-width="4em" data-type="string" data-formatter="rowtoggle">启用</th>
                    <th data-column-id="tag" data-min-width="70" data-type="string">标签</th>
                    <th data-column-id="protocol" data-width="8em" data-type="string" data-formatter="protocolFmt">协议</th>
                    <th data-column-id="address" data-min-width="70" data-type="string">地址</th>
                    <th data-column-id="port" data-width="4em" data-type="string">端口</th>
                    <th data-column-id="network" data-width="4.5em" data-type="string">传输</th>
                    <th data-column-id="security" data-width="5em" data-type="string">安全</th>
                    <th data-column-id="sub_id" data-min-width="70" data-type="string" data-formatter="sourceFmt">来源</th>
                    <th data-column-id="latency" data-width="5.5em" data-type="string" data-sortable="false" data-formatter="latencyFmt">延迟</th>
                    <th data-column-id="active" data-width="3em" data-type="string" data-sortable="false" data-formatter="activeFmt">活动</th>
                    <th data-column-id="ping" data-width="6em" data-type="string" data-sortable="false" data-formatter="pingFmt">连通测试</th>
                    <th data-column-id="probe" data-width="6em" data-type="string" data-sortable="false" data-formatter="probeFmt">出口探测</th>
                    <th data-column-id="commands" data-width="6.5em" data-formatter="commands" data-sortable="false">操作</th>
                </tr>
            </thead>
            <tbody></tbody>
            <tfoot>
                <tr>
                    <td></td>
                    <td>
                        <button data-action="add" type="button" class="btn btn-xs btn-default"><span class="fa fa-plus"></span></button>
                        <button data-action="deleteSelected" type="button" class="btn btn-xs btn-default"><span class="fa fa-trash-o"></span></button>
                    </td>
                </tr>
            </tfoot>
        </table>
        <div style="margin-top: 10px;" class="clearfix">
            <span>出口探测首选地址（失败自动换其他端点）：
                <select id="probeAddrSel" class="form-control input-sm" style="display: inline-block; width: auto;">
                    <option value="cloudflare">Cloudflare trace（带地区）</option>
                    <option value="ifconfig">ifconfig.me（纯 IP）</option>
                    <option value="ipify">api.ipify.org（纯 IP）</option>
                    <option value="ipsb">ip.sb（带地区）</option>
                    <option value="ipinfo">ipinfo.io（带地区）</option>
                    <option value="checkip">checkip.amazonaws.com（纯 IP）</option>
                    <option value="icanhazip">icanhazip.com（纯 IP）</option>
                </select>
            </span>
            <button class="btn btn-default btn-sm pull-right" id="pingNodesAct" type="button">全部连通测试</button>
        </div>
        <div style="margin-top: 10px;">
            <span id="pingResult" class="text-muted"></span>
            <div id="probeResult" class="hidden" style="margin-top: 5px; margin-bottom: 0; overflow-wrap: anywhere;"></div>
        </div>
    </div>
    <div id="nodegroups" class="tab-pane fade">
        <div class="panel panel-default">
            <div class="panel-heading"><b>节点组</b> <span class="text-muted">— 把多个节点组成一组，路由规则或默认出站指向组时按策略选路：roundRobin 按连接轮换、random 随机、leastPing 粘最低探测延迟。典型场景：多个 CDN 域名节点放一组轮换，某个域名挂掉时 observatory 探测自动剔除、恢复后加回（只测连通延迟，不测带宽）。成员全部不可用时走组内 fallback（默认活动节点，直连/拦截须显式选）。在「路由」页把规则出站选为节点组，或在「设置」页把默认出站设为节点组。</span></div>
            <div class="panel-body">
                <table id="grid-nodegroups" class="table table-condensed table-hover table-striped" data-editDialog="DialogGroup">
                    <thead>
                        <tr>
                            <th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
                            <th data-column-id="enabled" data-width="4em" data-type="string" data-formatter="groupToggleFmt">启用</th>
                            <th data-column-id="name" data-width="12em" data-type="string">组名</th>
                            <th data-column-id="members" data-min-width="120" data-type="string" data-formatter="membersFmt">成员</th>
                            <th data-column-id="strategy" data-width="10.5em" data-type="string" data-formatter="strategyFmt">策略</th>
                            <th data-column-id="probe_interval" data-width="6em" data-type="string">探测间隔</th>
                            <th data-column-id="fallback" data-width="9em" data-type="string" data-formatter="fallbackFmt">兜底</th>
                            <th data-column-id="commands" data-width="6.5em" data-formatter="commands" data-sortable="false">操作</th>
                        </tr>
                    </thead>
                    <tbody></tbody>
                    <tfoot>
                        <tr>
                            <td></td>
                            <td>
                                <button data-action="add" type="button" class="btn btn-xs btn-default"><span class="fa fa-plus"></span></button>
                                <button data-action="deleteSelected" type="button" class="btn btn-xs btn-default"><span class="fa fa-trash-o"></span></button>
                            </td>
                        </tr>
                    </tfoot>
                </table>
                <div class="clearfix">
                    <span id="groupResult"></span>
                </div>
            </div>
        </div>
    </div>
    <div id="subscriptions" class="tab-pane fade">
        <div class="panel panel-default">
            <div class="panel-heading"><b>订阅管理</b> <span class="text-muted">— 更新会拉取订阅并按指纹同步该订阅的节点（更新已有的、新增没有的、删除订阅里已消失的），节点改名/消失时引用它的路由规则会自动同步；删除订阅会连带删除其全部节点；命中活动节点或规则的改动会自动重载生效</span></div>
            <div class="panel-body">
                <table id="grid-subscriptions" class="table table-condensed table-hover table-striped" data-editDialog="DialogSubscription">
                    <thead>
                        <tr>
                            <th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
                            <th data-column-id="name" data-type="string">名称</th>
                            <th data-column-id="url" data-type="string">订阅链接</th>
                            <th data-column-id="count" data-type="numeric" data-width="6em" data-sortable="false" data-formatter="subCountFmt">条数</th>
                            <th data-column-id="update" data-type="string" data-width="8em" data-sortable="false" data-formatter="subUpdateFmt">更新</th>
                            <th data-column-id="commands" data-width="7em" data-formatter="commands" data-sortable="false">操作</th>
                        </tr>
                    </thead>
                    <tbody></tbody>
                    <tfoot>
                        <tr>
                            <td></td>
                            <td>
                                <button data-action="add" type="button" class="btn btn-xs btn-default"><span class="fa fa-plus"></span></button>
                                <button data-action="deleteSelected" type="button" class="btn btn-xs btn-default"><span class="fa fa-trash-o"></span></button>
                            </td>
                        </tr>
                    </tfoot>
                </table>
                <div class="clearfix">
                    <span id="subResult"></span>
                    <span class="pull-right">
                        <button class="btn btn-default btn-sm" id="addSubAct" type="button">添加订阅</button>
                        <button class="btn btn-default btn-sm" id="updateAllSubsAct" type="button">全部更新</button>
                    </span>
                </div>
            </div>
        </div>
    </div>
    <div id="import" class="tab-pane fade">
        <div class="panel panel-default">
            <div class="panel-heading"><b>导入节点</b> <span class="text-muted">— 粘贴 vless / vmess / trojan / ss 链接，一行一个；也可以整段粘贴订阅内容（明文或 Base64）</span></div>
            <div class="panel-body">
                <div class="row">
                    <div class="col-md-10">
                        <textarea id="importLinks" rows="10" class="form-control" style="width: 100%; max-width: none; font-family: monospace;" placeholder="vless://…&#10;vmess://…"></textarea>
                    </div>
                    <div class="col-md-2">
                        <button class="btn btn-primary btn-sm" id="importNodesAct" type="button">导入</button>
                    </div>
                </div>
                <div style="margin-top: 10px;">
                    <span id="importResult"></span>
                </div>
            </div>
        </div>
    </div>
</div>

<div class="content-box" style="margin-top: 20px; padding: 15px 0;">
    <table style="table-layout: fixed; width: 100%;">
        <colgroup><col style="width: 25%;"/><col style="width: 40%;"/><col style="width: 35%;"/></colgroup>
        <tbody><tr><td></td>
        <td>
        <button class="btn btn-primary" id="reconfigureAct" type="button">
                <b>应用</b> <i id="reconfigureAct_progress"></i>
            </button>
        </td>
        <td></td></tr></tbody>
    </table>
    <div class="col-md-12" style="margin-top: 10px;">
        <div id="responseMsg" class="alert hidden" role="alert"></div>
    </div>
</div>

{{ partial("layout_partials/base_dialog",['fields':nodeForm,'id':'DialogNode','label':lang._('编辑节点')])}}
{{ partial("layout_partials/base_dialog",['fields':groupForm,'id':'DialogGroup','label':lang._('编辑节点组')])}}
{{ partial("layout_partials/base_dialog",['fields':subscriptionForm,'id':'DialogSubscription','label':lang._('编辑订阅')])}}
