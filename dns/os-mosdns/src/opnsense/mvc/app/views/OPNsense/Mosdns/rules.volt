{#
 # Copyright (C) 2026 nxovaeng
 # All rights reserved.
 #}

<script>
    function escHtml(s) {
        return $('<div>').text(s == null ? '' : String(s)).html();
    }

    // Result banners: success/info auto-hide after 3s (delayMs
    // overrides; 0 = stay), danger/warning stay until the next
    // message. Same convention as the other plugin pages.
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

    function cap(s) { return s.charAt(0).toUpperCase() + s.slice(1); }

    /* Preset online lists (Loyalsoldier/v2ray-rules-dat, release branch),
       per category; each entry: [display name, suggested group name, file] */
    var PRESET_DEFS = {
        direct: [
            ['直连域名 direct-list', 'direct-list', 'direct-list.txt'],
            ['中国域名 china-list', 'china-list', 'china-list.txt'],
            ['Apple 中国 apple-cn', 'apple-cn', 'apple-cn.txt'],
            ['Google 中国 google-cn', 'google-cn', 'google-cn.txt']
        ],
        proxy: [
            ['代理域名 proxy-list', 'proxy-list', 'proxy-list.txt'],
            ['代理列表（gfw）', 'gfw', 'gfw.txt']
        ],
        block: [
            ['广告拒绝 reject-list', 'reject-list', 'reject-list.txt'],
            ['Win 隐私跟踪 win-spy', 'win-spy', 'win-spy.txt'],
            ['Win 系统更新 win-update', 'win-update', 'win-update.txt'],
            ['Win 附加跟踪 win-extra', 'win-extra', 'win-extra.txt']
        ]
    };
    function presetOptions(type) {
        var out = [];
        $.each(PRESET_DEFS[type] || [], function(i, d) {
            out.push({label: d[0] + '（GitHub 直连）', name: d[1],
                      url: 'https://raw.githubusercontent.com/Loyalsoldier/v2ray-rules-dat/release/' + d[2]});
            out.push({label: d[0] + '（jsdelivr CDN 加速）', name: d[1],
                      url: 'https://cdn.jsdelivr.net/gh/Loyalsoldier/v2ray-rules-dat@release/' + d[2]});
        });
        return out;
    }

    $(document).ready(function() {
        function urlFmt(column, row) {
            if (!row.url) return '<span class="text-muted">—</span>';
            return escHtml(row.url);
        }
        function countText(row) {
            return (row.content_count === null || row.content_count === undefined)
                ? '<span class="text-muted">—</span>'
                : '<b>' + row.content_count + '</b> 条';
        }
        function contentFmt(column, row) {
            return countText(row)
                 + ' <button type="button" class="btn btn-xs btn-primary grp-content" data-mode="edit" data-uuid="' + row.uuid + '">'
                 + '<span class="fa fa-pencil"></span> 编辑内容</button>';
        }
        function opsFmt(column, row) {
            return countText(row)
                 + ' <button type="button" class="btn btn-xs btn-default grp-fetch" data-uuid="' + row.uuid + '">'
                 + '<span class="fa fa-refresh"></span> 拉取</button> '
                 + '<button type="button" class="btn btn-xs btn-default grp-content" data-mode="view" data-uuid="' + row.uuid + '">'
                 + '<span class="fa fa-eye"></span> 查看缓存</button>';
        }

        // ---- six grids: per type, remote (online) on top, local (custom) below ----
        $.each(['direct', 'proxy', 'block'], function(i, t) {
            $("#grid-remote-" + t).UIBootgrid({
                search: '/api/mosdns/settings/searchRemote' + cap(t) + 'Groups',
                get: '/api/mosdns/settings/getGroup/',
                set: '/api/mosdns/settings/setGroup/',
                add: '/api/mosdns/settings/addRemote' + cap(t) + 'Group/',
                del: '/api/mosdns/settings/delGroup/',
                toggle: '/api/mosdns/settings/toggleGroup/',
                options: { formatters: { urlFmt: urlFmt, opsFmt: opsFmt } }
            });
            $("#grid-local-" + t).UIBootgrid({
                search: '/api/mosdns/settings/searchLocal' + cap(t) + 'Groups',
                get: '/api/mosdns/settings/getGroup/',
                set: '/api/mosdns/settings/setGroup/',
                add: '/api/mosdns/settings/addLocal' + cap(t) + 'Group/',
                del: '/api/mosdns/settings/delGroup/',
                toggle: '/api/mosdns/settings/toggleGroup/',
                options: { formatters: { contentFmt: contentFmt } }
            });
        });

        $('a[data-toggle="tab"]').on('shown.bs.tab', function() {
            $(window).trigger('resize');
        });

        // ---- preset dropdown inside each remote dialog (fills the URL field) ----
        // NOTE: match the <input> precisely -- core's form_input_tr renders five
        // elements whose id ends with the field id (row_*, control_label_*,
        // help_for_*, the input itself, help_block_*); a bare [id$=".url"]
        // selector matches all five and before() would insert a select at each.
        $.each({Direct: 'direct', Proxy: 'proxy', Block: 'block'}, function(capT, t) {
            var $dlg = $('#DialogRemote' + capT);
            var $url = $dlg.find('input[id$=".url"]').first();
            if (!$dlg.length || !$url.length || $dlg.find('select.grp-preset').length) return;
            var $sel = $('<select class="form-control grp-preset" style="margin-bottom: 6px;">'
                       + '<option value="">— 选择预设清单（自动填入地址）—</option></select>');
            $.each(presetOptions(t), function(i, p) {
                $sel.append($('<option>').val(p.url).text(p.label).attr('data-gname', p.name));
            });
            $sel.on('change', function() {
                var v = $(this).val();
                if (!v) return;
                $url.val(v).trigger('change');
                var $nm = $dlg.find('input[id$=".name"]').first();
                if ($nm.length && !$nm.val()) {
                    $nm.val($(this).find(':selected').data('gname'));
                }
                $(this).val('');
            });
            $url.before($sel);
        });

        function reloadAllGrids() {
            $.each(['direct', 'proxy', 'block'], function(i, t) {
                $('#grid-remote-' + t).bootgrid('reload');
                $('#grid-local-' + t).bootgrid('reload');
            });
        }

        $("#applyRulesAct").click(function() {
            $("#applyRulesAct_progress").addClass("fa fa-spinner fa-pulse");
            showAlertMsg("#applyMsg", "alert-info", "应用中…", false, 0);
            ajaxCall("/api/mosdns/service/applyRules", {}, function(data, status) {
                $("#applyRulesAct_progress").removeClass("fa fa-spinner fa-pulse");
                if (data && data['result'] === 'ok') {
                    var txt = '已应用，mosdns 已重启。';
                    if (data['warnings'] && data['warnings'].length) {
                        showAlertMsg("#applyMsg", "alert-warning",
                            txt + ' 警告：' + data['warnings'].join('；'), false, 0);
                    } else {
                        showAlertMsg("#applyMsg", "alert-success", txt, false);
                    }
                } else {
                    showAlertMsg("#applyMsg", "alert-danger",
                        "应用失败：" + ((data && (data['output'] || data['error'])) || '未知错误'), false);
                }
            });
        });

        // ---- group content modal (local: edit; remote: view cache) ----
        var gcUuid = null;

        function fmtTime(ts) {
            if (!ts) return '从未';
            return new Date(ts * 1000).toLocaleString();
        }

        function openGroupContent(uuid, mode) {
            gcUuid = uuid;
            var edit = (mode === 'edit');
            $("#gcTitle").text(edit ? '编辑内容' : '查看缓存');
            $("#gcSave").toggle(edit);
            $("#gcText").prop('readonly', !edit);
            $("#gcMsg").removeClass("text-danger text-success").text('');
            $("#gcMeta").text('加载中…');
            $("#gcText").val('');
            $("#groupContentModal").modal('show');
            ajaxCall("/api/mosdns/settings/getGroup/" + uuid, {}, function(gdata, status) {
                var g = (gdata && gdata['group']) || {};
                var nm = g['name'];
                if (nm && typeof nm === 'object') nm = '';
                $("#gcTitle").text((edit ? '编辑内容' : '查看缓存') + (nm ? ' - ' + nm : ''));
            });
            ajaxCall("/api/mosdns/service/getGroupContent/" + uuid, {}, function(data, status) {
                if (data['result'] !== 'ok') {
                    $("#gcMeta").text('读取失败：' + (data['error'] || ''));
                    return;
                }
                $("#gcText").val(data['content'] || '');
                $("#gcMeta").text(
                    '共 ' + (data['count'] || 0) + ' 条，上次更新 ' + fmtTime(data['mtime']) + '。'
                    + (data['exists'] ? '' : ' 尚无内容。')
                    + (edit ? '' : ' 在线组内容来自拉取缓存，只读；要更新点行内「拉取」。'));
            });
        }

        $(document).on('click', '.grp-content', function() {
            openGroupContent($(this).data('uuid'), $(this).data('mode'));
        });

        $("#gcSave").click(function() {
            if (!gcUuid) return;
            var $m = $("#gcMsg");
            $m.removeClass("text-danger text-success").addClass("text-muted").text("保存中…");
            ajaxCall("/api/mosdns/service/setGroupContent/" + gcUuid, {content: $("#gcText").val()}, function(data, status) {
                if (data['result'] === 'saved') {
                    $m.removeClass("text-muted text-danger").addClass("text-success")
                      .text('已保存到文件。点页面下方「应用」后生效（会重启 mosdns）。');
                } else if (data['errors'] && data['errors'].length) {
                    $m.removeClass("text-muted").addClass("text-danger").text('校验失败：' + data['errors'].join('；'));
                } else {
                    $m.removeClass("text-muted").addClass("text-danger").text('保存失败：' + (data['output'] || data['error'] || '未知错误'));
                }
                reloadAllGrids();
            });
        });

        // ---- remote fetch (row button): spinner on the button, all fetch
        // buttons disabled meanwhile, elapsed seconds in the message (the
        // fetch is one server-side call, so no byte progress exists) ----
        $(document).on('click', '.grp-fetch', function() {
            var uuid = $(this).data('uuid');
            var $btn = $(this);
            var $m = $("#remoteMsg");
            var started = Date.now();
            $('.grp-fetch').prop('disabled', true);
            var btnHtml = $btn.html();
            $btn.html('<i class="fa fa-spinner fa-pulse"></i> 拉取中');
            showAlertMsg("#remoteMsg", "alert-info", "拉取中…", false, 0);
            var timer = setInterval(function() {
                var sec = Math.round((Date.now() - started) / 1000);
                showAlertMsg("#remoteMsg", "alert-info", '拉取中… 已 ' + sec + ' 秒（大列表较慢；预设里选 jsdelivr 源通常更快）', false, 0);
            }, 1000);
            ajaxCall("/api/mosdns/service/fetchGroup/" + uuid, {}, function(data, status) {
                clearInterval(timer);
                $('.grp-fetch').prop('disabled', false);
                $btn.html(btnHtml);
                var cost = Math.round((Date.now() - started) / 1000);
                if (data['result'] === 'ok') {
                    var cleanNotes = [];
                    if ((data['dropped'] || 0) > 0) cleanNotes.push('已移除 ' + data['dropped'] + ' 条不支持的行');
                    if ((data['converted'] || 0) > 0) cleanNotes.push('转换 ' + data['converted'] + ' 条通配符为 domain:');
                    var droppedTxt = cleanNotes.length ? '（' + cleanNotes.join('，') + '）' : '';
                    showAlertMsg("#remoteMsg", "alert-success",
                        '已拉取 ' + (data['count'] || 0) + ' 条，缓存已更新' + droppedTxt + '，耗时 ' + cost + ' 秒。点页面下方「应用」后生效。', false, 0);
                } else if (data['errors'] && data['errors'].length) {
                    showAlertMsg("#remoteMsg", "alert-danger", '拉取内容校验失败（保留旧缓存）：' + data['errors'].join('；'), false);
                } else {
                    showAlertMsg("#remoteMsg", "alert-danger", '拉取失败（保留旧缓存）：' + (data['error'] || '未知错误'), false);
                }
                reloadAllGrids();
            });
        });

    });
</script>

<style>
    /* UIBootgrid/Tabulator defaults cells to nowrap+ellipsis; wrap so
       long values stay fully visible. Fixed columns use em widths only
       (percentages collapse in hidden tabs); long-text columns flex. */
    .tabulator-row .tabulator-cell { white-space: normal; overflow: visible; text-overflow: clip; overflow-wrap: anywhere; }

    /* Description paragraphs sit directly in the pane, outside the 15px
       column padding forms/grids get; pad them to the same left line. */
    .tab-pane > p.text-muted, .content-box > p.text-muted, .content-box > p {
        padding-left: 15px; padding-right: 15px;
    }
</style>

<p class="text-muted" style="margin-bottom: 10px;">
    规则组只做 mosdns 的粗粒度分流：哪些域名<b>直连</b>、哪些走<b>代理</b>、哪些<b>阻止</b>，按类别分开管理。
    每类里<b>在线组</b>在上（填一个纯 txt 地址，或从预设清单里选；拉取后缓存到本地）、<b>自定义组</b>在下（内容在本页弹窗里维护）。
    规则一行一条：裸域名（后缀匹配）/ domain: / full: / regexp:，# 开头是注释；单个顶级域名（如 cn）不支持。在线列表同步时会清洗：通配符 *.x 转 domain:x，其余不支持的行（含顶级域名行）直接移除并计数。
    编辑内容、拉取、改组信息（名称/标签/开关）都只存文件，点页面下方「应用」才重写配置并重启 mosdns 生效；关掉的组不参与。
</p>

<ul class="nav nav-tabs" data-tabs="tabs" id="maintabs">
    <li class="active"><a data-toggle="tab" href="#tab-direct">直连</a></li>
    <li><a data-toggle="tab" href="#tab-proxy">代理</a></li>
    <li><a data-toggle="tab" href="#tab-block">阻止</a></li>
</ul>
<div class="tab-content content-box">
    <div id="tab-direct" class="tab-pane fade in active">
        <h4 style="margin-top: 0;">在线组（直连）</h4>
        <table id="grid-remote-direct" class="table table-condensed table-hover table-striped" data-editDialog="DialogRemoteDirect">
            <thead>
                <tr>
                    <th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
                    <th data-column-id="enabled" data-width="6em" data-type="string" data-formatter="rowtoggle">启用</th>
                    <th data-column-id="name" data-type="string">名称</th>
                    <th data-column-id="tags" data-width="10em" data-type="string">标签</th>
                    <th data-column-id="url" data-type="string" data-formatter="urlFmt">在线地址</th>
                    <th data-column-id="ops" data-width="17em" data-type="string" data-formatter="opsFmt" data-sortable="false">内容</th>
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
        <p class="text-muted">新建组时可从预设清单下拉选地址；建好后点行内「拉取」获取内容到缓存，「查看缓存」看上次拉到的内容。拉取失败保留旧缓存；拉取只更新缓存，点页底「应用」才生效。</p>

        <h4 style="margin-top: 18px;">自定义组（直连）</h4>
        <table id="grid-local-direct" class="table table-condensed table-hover table-striped" data-editDialog="DialogLocalDirect">
            <thead>
                <tr>
                    <th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
                    <th data-column-id="enabled" data-width="6em" data-type="string" data-formatter="rowtoggle">启用</th>
                    <th data-column-id="name" data-type="string">名称</th>
                    <th data-column-id="tags" data-width="10em" data-type="string">标签</th>
                    <th data-column-id="content" data-width="12em" data-type="string" data-formatter="contentFmt" data-sortable="false">内容</th>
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
        <p class="text-muted">新建组后点行内「编辑内容」填写域名规则（弹窗编辑；保存只写文件，点页底「应用」才生效）。</p>
    </div>
    <div id="tab-proxy" class="tab-pane fade">
        <h4 style="margin-top: 0;">在线组（代理）</h4>
        <table id="grid-remote-proxy" class="table table-condensed table-hover table-striped" data-editDialog="DialogRemoteProxy">
            <thead>
                <tr>
                    <th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
                    <th data-column-id="enabled" data-width="6em" data-type="string" data-formatter="rowtoggle">启用</th>
                    <th data-column-id="name" data-type="string">名称</th>
                    <th data-column-id="tags" data-width="10em" data-type="string">标签</th>
                    <th data-column-id="url" data-type="string" data-formatter="urlFmt">在线地址</th>
                    <th data-column-id="ops" data-width="17em" data-type="string" data-formatter="opsFmt" data-sortable="false">内容</th>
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
        <p class="text-muted">新建组时可从预设清单下拉选地址；建好后点行内「拉取」获取内容到缓存，「查看缓存」看上次拉到的内容。拉取失败保留旧缓存；拉取只更新缓存，点页底「应用」才生效。</p>

        <h4 style="margin-top: 18px;">自定义组（代理）</h4>
        <table id="grid-local-proxy" class="table table-condensed table-hover table-striped" data-editDialog="DialogLocalProxy">
            <thead>
                <tr>
                    <th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
                    <th data-column-id="enabled" data-width="6em" data-type="string" data-formatter="rowtoggle">启用</th>
                    <th data-column-id="name" data-type="string">名称</th>
                    <th data-column-id="tags" data-width="10em" data-type="string">标签</th>
                    <th data-column-id="content" data-width="12em" data-type="string" data-formatter="contentFmt" data-sortable="false">内容</th>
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
        <p class="text-muted">新建组后点行内「编辑内容」填写域名规则（弹窗编辑；保存只写文件，点页底「应用」才生效）。</p>
    </div>
    <div id="tab-block" class="tab-pane fade">
        <h4 style="margin-top: 0;">在线组（阻止）</h4>
        <table id="grid-remote-block" class="table table-condensed table-hover table-striped" data-editDialog="DialogRemoteBlock">
            <thead>
                <tr>
                    <th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
                    <th data-column-id="enabled" data-width="6em" data-type="string" data-formatter="rowtoggle">启用</th>
                    <th data-column-id="name" data-type="string">名称</th>
                    <th data-column-id="tags" data-width="10em" data-type="string">标签</th>
                    <th data-column-id="url" data-type="string" data-formatter="urlFmt">在线地址</th>
                    <th data-column-id="ops" data-width="17em" data-type="string" data-formatter="opsFmt" data-sortable="false">内容</th>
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
        <p class="text-muted">新建组时可从预设清单下拉选地址；建好后点行内「拉取」获取内容到缓存，「查看缓存」看上次拉到的内容。拉取失败保留旧缓存；拉取只更新缓存，点页底「应用」才生效。</p>

        <h4 style="margin-top: 18px;">自定义组（阻止）</h4>
        <table id="grid-local-block" class="table table-condensed table-hover table-striped" data-editDialog="DialogLocalBlock">
            <thead>
                <tr>
                    <th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
                    <th data-column-id="enabled" data-width="6em" data-type="string" data-formatter="rowtoggle">启用</th>
                    <th data-column-id="name" data-type="string">名称</th>
                    <th data-column-id="tags" data-width="10em" data-type="string">标签</th>
                    <th data-column-id="content" data-width="12em" data-type="string" data-formatter="contentFmt" data-sortable="false">内容</th>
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
        <p class="text-muted">新建组后点行内「编辑内容」填写域名规则（弹窗编辑；保存只写文件，点页底「应用」才生效）。</p>
    </div>
</div>
<div id="remoteMsg" class="alert hidden" role="alert" style="margin-top: 10px;"></div>

<div class="content-box" style="margin-top: 20px; padding: 15px 0;">
    <table style="table-layout: fixed; width: 100%;">
        <colgroup><col style="width: 25%;"/><col style="width: 40%;"/><col style="width: 35%;"/></colgroup>
        <tbody><tr><td></td>
        <td>
        <button class="btn btn-primary" id="applyRulesAct" type="button">
                <b>应用</b> <i id="applyRulesAct_progress"></i>
            </button>
        </td>
        <td style="padding-left: 15px;"><span class="text-muted">按当前启用的组重写 mosdns 配置并重启生效：没有合并步骤，各组文件直接列进配置由 mosdns 加载，改哪组都只需点这一次。</span></td></tr></tbody>
    </table>
    <div class="col-md-12" style="margin-top: 10px;">
        <div id="applyMsg" class="alert hidden" role="alert"></div>
    </div>
</div>

<div class="modal fade" id="groupContentModal" tabindex="-1" role="dialog" aria-hidden="true">
    <div class="modal-dialog modal-lg">
        <div class="modal-content">
            <div class="modal-header">
                <button type="button" class="close" data-dismiss="modal" aria-label="Close"><span aria-hidden="true">&times;</span></button>
                <h4 class="modal-title" id="gcTitle">编辑内容</h4>
            </div>
            <div class="modal-body">
                <p id="gcMeta" class="text-muted"></p>
                <textarea id="gcText" rows="18" class="form-control" style="font-family: monospace;" placeholder="一行一条，如：&#10;example.com&#10;domain:google.com&#10;full:exact.example.com&#10;# 注释"></textarea>
                <div id="gcMsg" style="margin-top: 8px;"></div>
            </div>
            <div class="modal-footer">
                <button type="button" class="btn btn-default" data-dismiss="modal">关闭</button>
                <button type="button" class="btn btn-primary" id="gcSave">保存</button>
            </div>
        </div>
    </div>
</div>

{{ partial("layout_partials/base_dialog",['fields':rulegroupLocalForm,'id':'DialogLocalDirect','label':lang._('编辑直连自定义组')])}}
{{ partial("layout_partials/base_dialog",['fields':rulegroupRemoteForm,'id':'DialogRemoteDirect','label':lang._('编辑直连在线组')])}}
{{ partial("layout_partials/base_dialog",['fields':rulegroupLocalForm,'id':'DialogLocalProxy','label':lang._('编辑代理自定义组')])}}
{{ partial("layout_partials/base_dialog",['fields':rulegroupRemoteForm,'id':'DialogRemoteProxy','label':lang._('编辑代理在线组')])}}
{{ partial("layout_partials/base_dialog",['fields':rulegroupLocalForm,'id':'DialogLocalBlock','label':lang._('编辑阻止自定义组')])}}
{{ partial("layout_partials/base_dialog",['fields':rulegroupRemoteForm,'id':'DialogRemoteBlock','label':lang._('编辑阻止在线组')])}}
