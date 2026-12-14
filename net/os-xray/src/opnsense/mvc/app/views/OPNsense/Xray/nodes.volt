{#
 # Copyright (C) 2026 nxovaeng
 # All rights reserved.
 #}

<script>
    function escHtml(s) {
        return $('<div>').text(s == null ? '' : String(s)).html();
    }

    $(document).ready(function() {
        window.__pings = {};
        window.__subCounts = {};
        window.__subCountsLoaded = false;
        window.__activeUuid = '';

        // ---- validation error banner (P0-2) ----
        function refreshValidationBanner() {
            ajaxCall(url="/api/xray/service/getValidationError", sendData={}, callback=function(data, status) {
                var err = (data['error'] || '').trim();
                if (err) {
                    $("#validationBanner").removeClass("hidden").text("上次配置生成失败（旧配置仍在运行）：" + err);
                } else {
                    $("#validationBanner").addClass("hidden").text("");
                }
            });
        }
        refreshValidationBanner();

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
                    // own commands column: edit/copy keep the core
                    // command-* classes, delete is ours so the prompt can
                    // list referencing rules before anything is deleted
                    nodeCommandsFmt: function(column, row) {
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
                    subCommandsFmt: function(column, row) {
                        return '<button type="button" class="btn btn-xs btn-default sub-del" data-uuid="' + row.uuid + '" title="删除"><span class="fa fa-fw fa-trash-o"></span></button>';
                    }
                }
            }        });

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
                    $("#responseMsg").removeClass("hidden alert-danger alert-info").addClass("alert-success")
                        .html("活动节点已切换，点底部「应用」生效。");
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
                    msg += '点底部「应用」生效。';
                    if (isSub) {
                        $("#subResult").removeClass("text-danger").addClass("text-success").text(msg);
                    } else {
                        $("#responseMsg").removeClass("hidden alert-danger alert-info")
                            .addClass("alert-success").html(escHtml(msg));
                    }
                    $("#grid-nodes").bootgrid("reload");
                    $("#grid-subscriptions").bootgrid("reload");
                    refreshSubCounts();
                    refreshSubNames();
                    updateActiveUI();
                } else {
                    var err = '删除失败：' + ((data && data['error']) || '未知错误');
                    if (isSub) {
                        $("#subResult").removeClass("text-success").addClass("text-danger").text(err);
                    } else {
                        $("#responseMsg").removeClass("hidden alert-success alert-info")
                            .addClass("alert-danger").html(escHtml(err));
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
                var referenced = (data.rules && data.rules.length) || data.is_active;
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
                        {label: '删除，引用规则改走默认节点', cssClass: 'btn-warning',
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
                '#grid-nodes .command-delete-selected, #grid-subscriptions .command-delete-selected');
            if (!btn) return;
            e.preventDefault();
            e.stopPropagation();
            var isSub = !!e.target.closest('#grid-subscriptions');
            var ids = $(isSub ? '#grid-subscriptions' : '#grid-nodes')
                .bootgrid('getSelectedRows') || [];
            confirmDelete(isSub, ids);
        }, true);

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
                    if (data['reloaded']) {
                        msg += "命中配置的节点有变化，已自动重载生效。";
                    } else if (data['warning']) {
                        msg += data['warning'];
                    } else if (data['reload_error']) {
                        msg += data['reload_error'];
                    } else {
                        msg += "点底部「应用」生效。";
                    }
                    $r.addClass("text-success").text(msg);
                    $("#grid-nodes").bootgrid("reload");
                    updateActiveUI();
                    refreshSubCounts();
                    refreshSubNames();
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
                var ok = 0, added = 0, updated = 0, removed = 0, rulesRemapped = 0, rulesRewritten = 0, anyReloaded = false, anyWarning = '';
                var chain = $.Deferred().resolve();
                $.each(rows, function(i, row) {
                    chain = chain.then(function() {
                        var d = $.Deferred();
                        updateSub(row.uuid, function(data) {
                            if (data['result'] === 'saved') {
                                ok++; added += (data['added'] || 0); updated += (data['updated'] || 0); removed += (data['removed'] || 0);
                                rulesRemapped += (data['rules_remapped'] || 0); rulesRewritten += (data['rules_rewritten'] || 0);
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
                    if (anyReloaded) { msg += "命中配置的改动已自动重载生效。"; }
                    else if (anyWarning) { msg += anyWarning; }
                    else { msg += "点底部「应用」生效。"; }
                    $r.addClass("text-success").text(msg);
                    $("#grid-nodes").bootgrid("reload");
                    updateActiveUI();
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
                $("#responseMsg").removeClass("hidden alert-success alert-danger alert-info").addClass(cls).html(escHtml(msg));
                updateServiceControlUI('xray');
                refreshValidationBanner();
            });
        });

        updateServiceControlUI('xray');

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
</script>

<div id="validationBanner" class="alert alert-danger hidden" role="alert" style="white-space: pre-wrap;"></div>
<ul class="nav nav-tabs" data-tabs="tabs" id="maintabs">
    <li class="active"><a data-toggle="tab" href="#nodes">节点</a></li>
    <li><a data-toggle="tab" href="#subscriptions">订阅</a></li>
    <li><a data-toggle="tab" href="#import">快捷导入</a></li>
</ul>
<div class="tab-content content-box tab-content">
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
            <small class="text-muted">默认出站为“默认节点”时，未命中规则的流量走活动节点；点节点行里的 ☆ 设为活动，设好后点底部「应用」生效。</small>
        </div>
        <table id="grid-nodes" class="table table-condensed table-hover table-striped" data-editDialog="DialogNode">
            <thead>
                <tr>
                    <th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
                    <th data-column-id="enabled" data-width="6em" data-type="string" data-formatter="rowtoggle">启用</th>
                    <th data-column-id="tag" data-type="string">标签</th>
                    <th data-column-id="protocol" data-type="string" data-formatter="protocolFmt">协议</th>
                    <th data-column-id="address" data-type="string">地址</th>
                    <th data-column-id="port" data-type="string" data-width="6em">端口</th>
                    <th data-column-id="network" data-type="string" data-width="6em">传输</th>
                    <th data-column-id="security" data-type="string" data-width="6em">安全</th>
                    <th data-column-id="sub_id" data-type="string" data-width="6em" data-formatter="sourceFmt">来源</th>
                    <th data-column-id="latency" data-type="string" data-width="7em" data-sortable="false" data-formatter="latencyFmt">延迟</th>
                    <th data-column-id="active" data-type="string" data-width="4em" data-sortable="false" data-formatter="activeFmt">活动</th>
                    <th data-column-id="ping" data-type="string" data-width="6em" data-sortable="false" data-formatter="pingFmt">连通测试</th>
                    <th data-column-id="probe" data-type="string" data-width="8em" data-sortable="false" data-formatter="probeFmt">出口探测</th>
                    <th data-column-id="commands" data-width="7em" data-formatter="nodeCommandsFmt" data-sortable="false">操作</th>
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
                            <th data-column-id="commands" data-width="7em" data-formatter="subCommandsFmt" data-sortable="false">操作</th>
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
    <div class="col-md-12">
        <button class="btn btn-primary" id="reconfigureAct" type="button">
            <b>应用</b> <i id="reconfigureAct_progress"></i>
        </button>
    </div>
    <div class="col-md-12" style="margin-top: 10px;">
        <div id="responseMsg" class="alert hidden" role="alert"></div>
    </div>
</div>

{{ partial("layout_partials/base_dialog",['fields':nodeForm,'id':'DialogNode','label':lang._('编辑节点')])}}
{{ partial("layout_partials/base_dialog",['fields':subscriptionForm,'id':'DialogSubscription','label':lang._('编辑订阅')])}}
