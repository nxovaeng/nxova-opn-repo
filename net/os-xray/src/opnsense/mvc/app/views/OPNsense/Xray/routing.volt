{#
 # Copyright (C) 2026 nxovaeng
 # All rights reserved.
 #}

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
        var typeNames = {domain: '域名', ip: 'IP', source: '来源', port: '端口', inbound: '入站', protocol: '协议'};
        var strategyNames = {roundRobin: 'roundRobin 轮换', random: 'random 随机', leastPing: 'leastPing 最低延迟'};
        function memberCount(v) {
            return $.map(String(v || '').split(','), function(p) { return $.trim(p); })
                .filter(function(p) { return p !== ''; }).length;
        }
        function groupOptionText(g) {
            return g.name + '（' + (strategyNames[g.strategy] || g.strategy || '') +
                '，' + memberCount(g.members) + ' 个成员）' +
                (g.enabled === '1' ? '' : '（已停用）');
        }

        // ---- grids ----
        $("#grid-rules").UIBootgrid({
            search: '/api/xray/settings/searchRules',
            get: '/api/xray/settings/getRule/',
            set: '/api/xray/settings/setRule/',
            add: '/api/xray/settings/addRule/',
            del: '/api/xray/settings/delRule/',
            toggle: '/api/xray/settings/toggleRule/',
            options: {
                formatters: {
                    typeFmt: function(column, row) {
                        return typeNames[row.type] || row.type || '';
                    },
                    valuesFmt: function(column, row) {
                        // inbound-type rules carry no values; show their inbound tag instead
                        if (row.type === 'inbound') return escHtml(row.inbound_tag || '');
                        return escHtml(row.values || '');
                    },
                    outboundFmt: function(column, row) {
                        var t = row.outbound_tag || '';
                        if (t === 'direct') return '<span class="label label-success">直连</span>';
                        if (t === 'block') return '<span class="label label-danger">拦截</span>';
                        if (t === '') return '<span class="label label-primary">默认（活动节点/默认组）</span>';
                        if (t === 'proxy-default') return '<span class="label label-primary">活动节点</span>';
                        if (t.indexOf('group:') === 0) {
                            var groups = window.__nodeGroups;
                            if (!groups) {
                                return '<span class="label label-info">节点组</span>';
                            }
                            var g = groups[t.substring(6)];
                            if (!g) {
                                return '<span class="label label-danger">节点组已不存在（' +
                                    escHtml(t.substring(6, 14)) + '…）</span>';
                            }
                            return '<span class="label label-info">' + escHtml(g.name) +
                                '（节点组 · ' + escHtml(strategyNames[g.strategy] || g.strategy || '') +
                                ' · ' + memberCount(g.members) + ' 个成员' +
                                (g.enabled === '1' ? '' : ' · 已停用') + '）</span>';
                        }
                        // node tag: show which subscription it came from
                        // (same tag can exist in several subscriptions);
                        // a tag with no node left is a dangling reference
                        var sources = window.__nodeSources;
                        if (!sources) {
                            return '<span class="label label-info">' + escHtml(t) + '</span>';
                        }
                        var labels = sources[t];
                        if (!labels || !labels.length) {
                            return '<span class="label label-danger">' + escHtml(t) + '（节点已不存在）</span>';
                        }
                        return '<span class="label label-info">' + escHtml(t) +
                            '（' + escHtml(labels.join('/')) + '）</span>';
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

        // ---- node sources (tag -> subscription labels) ----
        // A node's sub_id is its subscription uuid ('manual'/empty for
        // hand-made nodes). Same tag in several subscriptions is told
        // apart by these labels in the grid and the outbound dropdown.
        window.__nodeSources = null;
        window.__nodeGroups = null;
        function nodeSourceLabel(row, subNames) {
            if (!row.sub_id || row.sub_id === 'manual') return '手动';
            return subNames[row.sub_id] || '订阅已删除';
        }
        function loadNodeSources() {
            $.when(fetchAll('/api/xray/settings/searchNodes'),
                   fetchAll('/api/xray/settings/searchSubscriptions'),
                   fetchAll('/api/xray/settings/searchNodeGroups'))
            .done(function(nodes, subs, groups) {
                var groupMap = {};
                $.each(groups, function(i, g) { groupMap[g.uuid] = g; });
                window.__nodeGroups = groupMap;
                var subNames = {};
                $.each(subs, function(i, r) { subNames[r.uuid] = r.name; });
                var sources = {};
                $.each(nodes, function(i, r) {
                    if (!r.tag) return;
                    var label = nodeSourceLabel(r, subNames);
                    sources[r.tag] = sources[r.tag] || [];
                    if ($.inArray(label, sources[r.tag]) === -1) {
                        sources[r.tag].push(label);
                    }
                });
                window.__nodeSources = sources;
                $("#grid-rules").bootgrid("reload");
            });
        }
        loadNodeSources();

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

        // ---- rule templates ----
        function addTemplateRules(templates) {
            var chain = $.Deferred().resolve();
            templates.forEach(function(t) {
                chain = chain.then(function() {
                    return ajaxCall(url="/api/xray/settings/addRule", sendData={rule: $.extend({enabled: '1'}, t)});
                });
            });
            chain.done(function() { $("#grid-rules").bootgrid("reload"); });
        }
        $("#addTemplateAI").click(function() {
            addTemplateRules([{type: 'domain', values: 'openai.com,chatgpt.com,anthropic.com,claude.ai,gemini.google.com', outbound_tag: ''}]);
        });
        $("#addTemplateMedia").click(function() {
            addTemplateRules([{type: 'domain', values: 'netflix.com,nflxvideo.net,disneyplus.com,youtube.com,googlevideo.com,hbo.com,spotify.com', outbound_tag: ''}]);
        });
        $("#addTemplateCN").click(function() {
            addTemplateRules([
                {type: 'domain', values: 'geosite:cn', outbound_tag: 'direct'},
                {type: 'ip', values: 'geoip:cn,geoip:private', outbound_tag: 'direct'}
            ]);
        });
        $("#addTemplateAds").click(function() {
            addTemplateRules([{type: 'domain', values: 'geosite:category-ads-all', outbound_tag: 'block'}]);
        });
        $("#addTemplateSocial").click(function() {
            addTemplateRules([{type: 'domain', values: 'x.com,twitter.com,telegram.org,t.me,discord.com,discord.gg,discordapp.com,instagram.com,cdninstagram.com,facebook.com,fb.com,fbcdn.net', outbound_tag: ''}]);
        });
        $("#addTemplateDev").click(function() {
            addTemplateRules([{type: 'domain', values: 'github.com,githubusercontent.com,gitlab.com,stackoverflow.com,stackexchange.com,docker.com,docker.io,hub.docker.com,npmjs.com,pypi.org,files.pythonhosted.org', outbound_tag: ''}]);
        });
        $("#addTemplateGame").click(function() {
            addTemplateRules([{type: 'domain', values: 'steampowered.com,steamcommunity.com,steamstatic.com,epicgames.com,epicgames.dev,battle.net,blizzard.com', outbound_tag: ''}]);
        });
        $("#addTemplateMediaPlus").click(function() {
            addTemplateRules([{type: 'domain', values: 'twitch.tv,ttvnw.net,tiktok.com,tiktokcdn.com', outbound_tag: ''}]);
        });

        // ---- rule dialog outbound: linked dropdown (live node tags) ----
        // The model field stays a TextField (an OptionField cannot list
        // nodes dynamically), so the dialog swaps the text input for a
        // <select> on open, fed by the current node list. The hidden
        // input keeps its name and is what gets submitted, so save
        // behavior is unchanged; a fetch failure just leaves the
        // plain text input in place.
        function ruleOutboundField() {
            return $('#DialogRule').find('input,select,textarea').filter(function() {
                return this.id && (this.id === 'outbound_tag' || this.id.endsWith('.outbound_tag'));
            });
        }
        function buildOutboundSelect() {
            var $input = ruleOutboundField();
            if (!$input.length) return;
            var cur = $input.val() || '';
            var $sel = $('#ruleOutboundSelect');
            if (!$sel.length) {
                $sel = $('<select class="form-control" id="ruleOutboundSelect"></select>');
                $input.hide().after($sel);
                $sel.on('change', function() { $input.val($sel.val()); });
            }
            $sel.empty();
            $sel.append($('<option>').val('').text('默认（活动节点/默认组）'));
            $sel.append($('<option>').val('proxy-default').text('活动节点'));
            $sel.append($('<option>').val('direct').text('直连'));
            $sel.append($('<option>').val('block').text('拦截'));
            $.when(fetchAll('/api/xray/settings/searchNodes'),
                   fetchAll('/api/xray/settings/searchSubscriptions'),
                   fetchAll('/api/xray/settings/searchNodeGroups'))
            .done(function(rows, subs, nodeGroups) {
                var subNames = {};
                $.each(subs, function(i, r) { subNames[r.uuid] = r.name; });
                // group nodes by source subscription (manual last) so a
                // tag that exists in several subscriptions is told apart;
                // the submitted value stays the plain tag either way
                var groups = {};
                var groupOrder = [];
                var tagCounts = {};
                $.each(rows, function(i, r) {
                    if (r.tag) tagCounts[r.tag] = (tagCounts[r.tag] || 0) + 1;
                });
                $.each(rows, function(i, r) {
                    if (!r.tag) return;
                    var label = nodeSourceLabel(r, subNames);
                    if (!groups[label]) {
                        groups[label] = [];
                        groupOrder.push(label);
                    }
                    var text = r.tag + '（' + label + '）';
                    if (tagCounts[r.tag] > 1 && r.address) {
                        text += ' ' + r.address + ':' + (r.port || '');
                    }
                    if (r.enabled !== '1') text += '（已停用）';
                    groups[label].push($('<option>').val(r.tag).text(text));
                });
                groupOrder.sort(function(a, b) {
                    if (a === '手动') return 1;
                    if (b === '手动') return -1;
                    return a < b ? -1 : (a > b ? 1 : 0);
                });
                $.each(groupOrder, function(i, label) {
                    var $group = $('<optgroup>').attr('label', label);
                    $.each(groups[label], function(j, $opt) { $group.append($opt); });
                    $sel.append($group);
                });
                if (nodeGroups && nodeGroups.length) {
                    var $gGroup = $('<optgroup>').attr('label', '节点组');
                    $.each(nodeGroups, function(i, g) {
                        $gGroup.append($('<option>').val('group:' + g.uuid).text(groupOptionText(g)));
                    });
                    $sel.append($gGroup);
                }
                // stale tag/group (renamed/deleted since the rule was saved): keep it selectable so editing doesn't silently drop it
                if (cur && $sel.find('option').filter(function() { return $(this).val() === cur; }).length === 0) {
                    $sel.append($('<option>').val(cur).text(cur +
                        (cur.indexOf('group:') === 0 ? '（节点组已不存在）' : '（节点已不存在）')));
                }
                $sel.val(cur);
            });
        }
        $(document).on('shown.bs.modal', '#DialogRule', function() { setTimeout(buildOutboundSelect, 60); });

        // ---- rule dialog cascade + inbound dropdown (inbound is a rule TYPE, never a field on domain/IP rules) ----
        function ruleField(name) {
            return $('#DialogRule').find('input,select,textarea').filter(function() {
                return this.id && (this.id === name || this.id.endsWith('.' + name));
            });
        }
        function showRuleRow($f, show) { if ($f.length) $f.closest('tr').toggle(!!show); }
        function buildInboundSelect() {
            var $input = ruleField('inbound_tag');
            if (!$input.length) return;
            var cur = $input.val() || '';
            var $sel = $('#ruleInboundSelect');
            if (!$sel.length) {
                $sel = $('<select class="form-control" id="ruleInboundSelect"></select>');
                $input.hide().after($sel);
                $sel.on('change', function() { $input.val($sel.val()); });
            }
            $sel.empty();
            // fixed inbounds are built into the generator, not the model, so list them explicitly
            // (mosdns-in and api are left out on purpose: each is reserved
            // for its system rule, so a user rule on either could never fire)
            ['tun2socks-in'].forEach(function(t) {
                $sel.append($('<option>').val(t).text(t));
            });
            fetchAll('/api/xray/settings/searchInbounds').done(function(rows) {
                $.each(rows, function(i, r) {
                    // skip tags already listed above (the search also
                    // returns the built-in rows) to avoid duplicates,
                    // and skip mosdns-in: reserved for the system rule
                    if (r.tag === 'mosdns-in') return;
                    if (r.tag && $sel.find('option').filter(function() { return $(this).val() === r.tag; }).length === 0) {
                        $sel.append($('<option>').val(r.tag).text(r.tag));
                    }
                });
                if (cur && $sel.find('option').filter(function() { return $(this).val() === cur; }).length === 0) {
                    $sel.append($('<option>').val(cur).text(cur + '（入站已不存在）'));
                }
                $sel.val(cur);
            });
        }
        function cascadeRule() {
            var isInbound = (ruleField('type').val() || '') === 'inbound';
            showRuleRow(ruleField('values'), !isInbound);
            showRuleRow(ruleField('inbound_tag'), isInbound);
            if (isInbound) buildInboundSelect();
        }
        $(document).on('change', '#DialogRule select', function() {
            var id = this.id || '';
            if (id === 'type' || id.endsWith('.type')) cascadeRule();
        });
        $(document).on('shown.bs.modal', '#DialogRule', function() { setTimeout(cascadeRule, 60); });

        // ---- rule dialog values textarea (core has no TextAreaField, so
        // mirror the outbound/inbound select pattern: the original text
        // input stays hidden and is what gets submitted (comma-separated),
        // the textarea next to it is the one-per-line editor for
        // copy-paste of domain/IP lists) ----
        function buildValuesTextarea() {
            var $input = ruleField('values');
            if (!$input.length) return;
            var cur = $input.val() || '';
            var $ta = $('#ruleValuesTextarea');
            if (!$ta.length) {
                $ta = $('<textarea class="form-control" id="ruleValuesTextarea" rows="6"></textarea>');
                $input.hide().after($ta);
                $ta.on('input', function() {
                    var vals = [];
                    $.each($ta.val().split(/\r?\n/), function(i, ln) {
                        ln = $.trim(ln);
                        if (ln) vals.push(ln);
                    });
                    $input.val(vals.join(','));
                });
            }
            // one value per line; split legacy comma-separated values too
            var parts = [];
            $.each(cur.split(/[\r\n,]+/), function(i, p) {
                p = $.trim(p);
                if (p) parts.push(p);
            });
            $ta.val(parts.join('\n'));
        }
        $(document).on('shown.bs.modal', '#DialogRule', function() { setTimeout(buildValuesTextarea, 60); });
    });
</script>

<style>
    .help-block { overflow-wrap: anywhere; word-break: break-word; }
    /* UIBootgrid/Tabulator defaults cells to nowrap+ellipsis; wrap so
       long values stay fully visible. Fixed columns use em widths only
       (percentages collapse in hidden tabs); long-text columns flex. */
    .tabulator-row .tabulator-cell { white-space: normal; overflow: visible; text-overflow: clip; overflow-wrap: anywhere; }

    /* Description paragraphs sit directly in the pane, outside the 15px
       column padding forms/grids get; pad them to the same left line. */
    .tab-pane > p.text-muted, .content-box > p.text-muted, .content-box > p {
        padding-left: 15px; padding-right: 15px;
    }
    /* Few-column grid: Tabulator still renders a grey horizontal scroll
       track; columns flex/wrap, so no horizontal scroll is needed. */
    .tabulator .tabulator-tableholder { overflow-x: hidden; }
</style>

<div id="validationBanner" class="alert alert-danger hidden" role="alert" style="white-space: pre-wrap;"></div>
<div id="unappliedBanner" class="alert alert-warning hidden" role="alert"></div>
<div class="content-box">
    <p>
        <button class="btn btn-default btn-xs" id="addTemplateAI" type="button">＋ AI 服务走代理</button>
        <button class="btn btn-default btn-xs" id="addTemplateMedia" type="button">＋ 流媒体走代理</button>
        <button class="btn btn-default btn-xs" id="addTemplateMediaPlus" type="button">＋ 流媒体补充（Twitch / TikTok）</button>
        <button class="btn btn-default btn-xs" id="addTemplateSocial" type="button">＋ 社交走代理</button>
        <button class="btn btn-default btn-xs" id="addTemplateDev" type="button">＋ 开发者走代理</button>
        <button class="btn btn-default btn-xs" id="addTemplateGame" type="button">＋ 游戏走代理</button>
        <button class="btn btn-default btn-xs" id="addTemplateCN" type="button">＋ 国内直连（geosite/geoip）</button>
        <button class="btn btn-default btn-xs" id="addTemplateAds" type="button">＋ 广告拦截</button>
    </p>
    <p class="text-muted">规则按「顺序」值自小到大匹配，命中即止；都没命中走设置里的默认出站（活动节点/直连/拦截/节点组）。出站留空历史含义是活动节点，仅当默认出站设为节点组时留空规则才跟随默认组。系统规则永远排在最前：<br>· mosdns-in 走活动节点（默认出站为节点组时走默认组，远端 DNS 等系统路径同）<br>· 本地 DNS 查询直连<br>· 私网直连<br>· 节点域名/IP 优先直连</p>
    <p class="text-muted">xray 自身 DNS 也按路由分流：节点域名与直连规则的域名走本地 DNS 服务器，代理规则的域名走远端 DNS 服务器（经节点解析）；其余域名走设置里的 DNS 服务器。出站是联动下拉框：默认（活动节点/默认组）、活动节点、直连、拦截、当前某个节点的标签（按来源订阅分组，手动节点标「手动」），或某个节点组（按组策略在成员间选路，见「节点」页的节点组）；节点/组增删后重新打开对话框即刷新。节点被删除/改名时，引用它的规则会被同步处理，不会留失效出站。</p>
    <table id="grid-rules" class="table table-condensed table-hover table-striped" data-editDialog="DialogRule">
        <thead>
            <tr>
                <th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
                <th data-column-id="enabled" data-width="6em" data-type="string" data-formatter="rowtoggle">启用</th>
                <th data-column-id="type" data-type="string" data-width="6em" data-formatter="typeFmt">类型</th>
                <th data-column-id="order" data-type="numeric" data-width="5em">顺序</th>
                <th data-column-id="values" data-type="string" data-formatter="valuesFmt">匹配值</th>
                <th data-column-id="outbound_tag" data-type="string" data-formatter="outboundFmt">出站</th>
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

{{ partial("layout_partials/base_dialog",['fields':ruleForm,'id':'DialogRule','label':lang._('编辑规则')])}}
