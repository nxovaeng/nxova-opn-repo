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
    $(document).ready(function() {
        var data_get_map = {
            'frm_PfaliasdSettings': "/api/mosdns/settings/get"
        };
        mapDataToFormUI(data_get_map).done(function(data) {
            $('.selectpicker').selectpicker('refresh');
            injectFlushButton();
        });

        $("#savePfaliasdAct").click(function() {
            saveFormToEndpoint(url="/api/mosdns/settings/set", formid='frm_PfaliasdSettings',
                callback_ok=function() {
                    showAlertMsg("#responseMsg", "alert-success", "设置已保存，点底部「应用」生效。", true);
                },
                callback_fail=function() {
                    showAlertMsg("#responseMsg", "alert-danger", "保存失败。", true);
                }
            );
        });

        $("#reconfigureAct").click(function() {
            $("#reconfigureAct_progress").addClass("fa fa-spinner fa-pulse");
            ajaxCall(url="/api/mosdns/service/reconfigurePfaliasd", sendData={}, callback=function(data, status) {
                $("#reconfigureAct_progress").removeClass("fa fa-spinner fa-pulse");
                var msg, cls;
                if (data['status'] == 'ok') {
                    msg = "已应用。";
                    cls = "alert-success";
                } else {
                    msg = (data['status_msg'] || "应用失败。");
                    cls = "alert-danger";
                }
                showAlertMsg("#responseMsg", cls, msg, true);
                setTimeout(refreshSvc, 1000);
            });
        });

        // pf-aliasd is a companion daemon inside the mosdns module (it has no
        // own /api/<module>/service/* endpoints), so render core-style controls
        // into the standard #service_status_container from its custom endpoints.
        function refreshSvc() {
            ajaxCall(url="/api/mosdns/service/pfaliasdStatus", sendData={}, callback=function(data, status) {
                var running = data['status'] == 'running';
                var html = '<span class="label label-opnsense label-opnsense-sm ' + (running ? 'label-success' : 'label-danger') + '">'
                         + '<i class="fa fa-' + (running ? 'play' : 'stop') + ' fa-fw"></i></span> ';
                if (running) {
                    html += '<span id="pfSvcRestart" class="btn btn-sm btn-default" title="重启"><i class="fa fa-repeat fa-fw"></i></span>';
                    html += '<span id="pfSvcStop" class="btn btn-sm btn-default" title="停止"><i class="fa fa-stop fa-fw"></i></span>';
                } else {
                    html += '<span id="pfSvcStart" class="btn btn-sm btn-default" title="启动"><i class="fa fa-play fa-fw"></i></span>';
                }
                $('#service_status_container').html(html);
                $('#pfSvcStart').click(function() { svcAct('pfaliasdStart'); });
                $('#pfSvcRestart').click(function() { svcAct('pfaliasdRestart'); });
                $('#pfSvcStop').click(function() { svcAct('pfaliasdStop'); });
            });
        }
        function svcAct(act) {
            ajaxCall(url="/api/mosdns/service/" + act, sendData={}, callback=function(data, status) {
                setTimeout(refreshSvc, 1200);
            });
        }
        refreshSvc();

        // Flush button on its own line under the 启动时清空表 (flush_tables)
        // input, hint/result kept apart from the field's help column.
        // Enabled only while flush_tables names at least one table --
        // with none named there is no managed table to flush.
        function injectFlushButton() {
            var $ft = $('input[id$=".flush_tables"]').first();
            if (!$ft.length || $('#flushAliasAct').length) return;
            var $btn = $('<button type="button" class="btn btn-warning btn-sm" id="flushAliasAct"><b>清空别名表</b></button>');
            var $box = $('<div style="margin-top: 6px;"></div>').append($btn, '<span id="flushMsg" style="margin-left: 10px;"></span>');
            var $hint = $('<div class="text-muted" style="margin-top: 4px;">上面填了表名才可用。立即清空这些别名表及 pf-aliasd 的 TTL 记录，改了分流规则想马上生效时用；新的解析会重新填充。</div>');
            $ft.closest('td').append($box, $hint);
            var syncState = function() { $btn.prop('disabled', $.trim($ft.val() || '') === ''); };
            $ft.on('input change', syncState);
            syncState();
        }

        $(document).on('click', '#flushAliasAct', function() {
            stdDialogConfirm('清空别名表',
                '确定要立即清空别名表及 pf-aliasd 里的 TTL 记录吗？新的解析会重新填充。',
                '清空', '取消', function() {
                var $m = $("#flushMsg");
                $m.removeClass("text-danger text-success").addClass("text-muted").text('清空中…');
                ajaxCall(url="/api/mosdns/service/pfaliasdFlush", sendData={}, callback=function(data, status) {
                    if (data['result'] === 'ok') {
                        var parts = $.map(data['tables'] || [], function(t) {
                            var n = (t['before'] === null || t['before'] === undefined) ? '?' : t['before'];
                            var note = t['daemon'] === 'ok' ? '' : '（守护未响应，仅用 pfctl 清了表）';
                            return t['table'] + '：清掉 ' + n + ' 条' + note;
                        });
                        $m.removeClass("text-muted text-danger").addClass("text-success").text(parts.join('; '));
                    } else {
                        $m.removeClass("text-muted").addClass("text-danger")
                          .text('清空失败：' + (data['error'] || data['output'] || '?'));
                    }
                });
            });
        });
    });
</script>

<div class="content-box">
    {{ partial("layout_partials/base_form",['fields':pfaliasdForm,'id':'frm_PfaliasdSettings']) }}
    <table style="table-layout: fixed; width: 100%;">
        <colgroup>
            <col style="width: 25%;"/>
            <col style="width: 40%;"/>
            <col style="width: 35%;"/>
        </colgroup>
        <tbody>
            <tr>
                <td></td>
                <td style="padding-top: 10px;"><button class="btn btn-primary" id="savePfaliasdAct" type="button"><b>保存</b></button></td>
                <td></td>
            </tr>
        </tbody>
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
