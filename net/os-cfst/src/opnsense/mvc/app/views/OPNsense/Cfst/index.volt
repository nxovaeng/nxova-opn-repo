{#
 # Copyright (C) 2026 nxovaeng
 # All rights reserved.
 #}

<script>
    function escHtml(s) {
        return $('<div>').text(s == null ? '' : String(s)).html();
    }

    $(document).ready(function() {
        // ---- settings ----
        mapDataToFormUI({'frm_GeneralSettings': "/api/cfst/settings/get"}).done(function() {
            $('.selectpicker').selectpicker('refresh');
        });
        $("#saveGeneralAct").click(function() {
            saveFormToEndpoint(url="/api/cfst/settings/set", formid='frm_GeneralSettings',
                callback_ok=function() {
                    $("#responseMsg").removeClass("hidden alert-danger alert-info").addClass("alert-success")
                        .html("设置已保存，点底部「应用」生效。");
                });
        });
        $("#applyAct").click(function() {
            $("#applyAct_progress").addClass("fa fa-spinner fa-pulse");
            ajaxCall(url="/api/cfst/settings/apply", sendData={}, callback=function(data, status) {
                $("#applyAct_progress").removeClass("fa fa-spinner fa-pulse");
                var ok = data['status'] === 'ok';
                var cls = ok ? "alert-success" : "alert-danger";
                var msg = ok ? "已应用：配置与定时任务已重新生成。" : "应用失败。";
                $("#responseMsg").removeClass("hidden alert-success alert-danger alert-info").addClass(cls).html(escHtml(msg));
            });
        });

        // ---- run now ("顺手测") ----
        // The API only STARTS the round and returns {"result": "started"}
        // at once (a round takes 3-5 minutes, longer than configd's
        // ~120s action timeout). Poll the history API until a new row
        // for this round appears, then show it. If the user leaves the
        // page, the round still finishes on the box and lands in history.
        function showRunRow(row, mode) {
            var txt;
            if (mode === 'latency') {
                txt = "延迟轮完成：最低延迟 " + escHtml(row['best_ip'] || '—')
                    + "（" + escHtml(String(row['best_latency'] == null ? '—' : row['best_latency'])) + " ms）。";
            } else {
                txt = "本轮完成：最优 " + escHtml(row['best_ip'] || '—')
                    + "（单流 " + escHtml(String(row['speed_single'] == null ? '—' : row['speed_single'])) + " MB/s"
                    + "，多流 " + escHtml(String(row['speed_multi'] == null ? '—' : row['speed_multi'])) + " MB/s）"
                    + "，DNS " + (row['changed'] ? "已更新" : "未变") + "。";
            }
            if (row['error']) {
                txt += " 备注：" + escHtml(row['error']);
            }
            return txt;
        }
        function pollRunResult(startTs, mode, $btn, $prog) {
            var tries = 0, maxTries = 32; // 32 x 15s = 8 min
            function tick() {
                tries++;
                ajaxCall(url="/api/cfst/run/history?current=1&rowCount=5", sendData={}, callback=function(data, status) {
                    var rows = (data && data.rows) || [];
                    var row = null;
                    for (var i = 0; i < rows.length; i++) {
                        if (rows[i].mode === mode && (rows[i].ts || 0) >= startTs - 5) { row = rows[i]; break; }
                    }
                    if (row) {
                        var ok = !row['error'];
                        $("#runResult").removeClass("hidden alert-info alert-success alert-danger")
                            .addClass(ok ? "alert-success" : "alert-danger").html(showRunRow(row, mode));
                        $btn.prop('disabled', false);
                        $prog.removeClass("fa fa-spinner fa-pulse");
                        $("#grid-history").bootgrid("reload");
                        return;
                    }
                    if (tries >= maxTries) {
                        $("#runResult").removeClass("hidden alert-info alert-success").addClass("alert-danger")
                            .html("本轮已超过 8 分钟仍未见新记录，请稍后刷新下方历史查看。");
                        $btn.prop('disabled', false);
                        $prog.removeClass("fa fa-spinner fa-pulse");
                        $("#grid-history").bootgrid("reload");
                        return;
                    }
                    setTimeout(tick, 15000);
                });
            }
            tick();
        }
        $("#runNowAct").click(function() {
            var $btn = $(this);
            var startTs = Math.floor(Date.now() / 1000);
            $btn.prop('disabled', true);
            $("#runNowAct_progress").addClass("fa fa-spinner fa-pulse");
            $("#runResult").removeClass("hidden alert-success alert-danger").addClass("alert-info")
                .html("本轮已启动，后台运行中（约 3–5 分钟），页面正在等结果……");
            ajaxCall(url="/api/cfst/run/run", sendData={}, callback=function(data, status) {
                if (data['result'] === 'started') {
                    pollRunResult(startTs, 'full', $btn, $("#runNowAct_progress"));
                } else {
                    $btn.prop('disabled', false);
                    $("#runNowAct_progress").removeClass("fa fa-spinner fa-pulse");
                    $("#runResult").removeClass("alert-info alert-success").addClass("alert-danger")
                        .html("启动失败：" + escHtml(data['error'] || '无输出'));
                    $("#grid-history").bootgrid("reload");
                }
            });
        });
        $("#runLatencyAct").click(function() {
            var $btn = $(this);
            var startTs = Math.floor(Date.now() / 1000);
            $btn.prop('disabled', true);
            $("#runResult").removeClass("hidden alert-success alert-danger").addClass("alert-info")
                .html("延迟轮已启动，后台运行中，页面正在等结果……");
            ajaxCall(url="/api/cfst/run/runLatency", sendData={}, callback=function(data, status) {
                if (data['result'] === 'started') {
                    pollRunResult(startTs, 'latency', $btn, $([]));
                } else {
                    $btn.prop('disabled', false);
                    $("#runResult").removeClass("alert-info alert-success").addClass("alert-danger")
                        .html("启动失败：" + escHtml(data['error'] || '无输出'));
                    $("#grid-history").bootgrid("reload");
                }
            });
        });

        // ---- history grid ----
        $("#grid-history").UIBootgrid({
            search: '/api/cfst/run/history',
            options: {
                rowCount: [10, 25, 50],
                formatters: {
                    tsFmt: function(column, row) {
                        var d = new Date((row.ts || 0) * 1000);
                        return isNaN(d.getTime()) ? '—' : d.toLocaleString();
                    },
                    changedFmt: function(column, row) {
                        if (row.changed === true || row.changed === 1 || row.changed === '1') {
                            return '<span class="label label-success">已更新</span>';
                        }
                        return '<span class="text-muted">未变</span>';
                    },
                    speedFmt: function(column, row) {
                        var v = row[column.id];
                        if (v === null || v === undefined || v === '') return '<span class="text-muted">—</span>';
                        return escHtml(String(v)) + ' MB/s';
                    },
                    eventFmt: function(column, row) {
                        return '<span class="label label-default">' + escHtml(row.event || '') + '</span>';
                    }
                }
            }
        });
    });
</script>

<div class="content-box">
    <div class="col-md-12">
        <div class="panel panel-default">
            <div class="panel-heading"><b>Cloudflare 优选 IP</b> <span class="text-muted">— 纯 Python 探测，定时跑 + 手动跑，无守护进程；先影子模式跑几天，稳定再开「实际更新 DNS」</span></div>
            <div class="panel-body">
                {{ partial("layout_partials/base_form",['fields':generalForm,'id':'frm_GeneralSettings']) }}
                <table class="table table-condensed">
                    <tr>
                        <td>
                            <button class="btn btn-primary" id="saveGeneralAct" type="button"><b>保存</b></button>
                            <button class="btn btn-default" id="runNowAct" type="button"><b>顺手测一轮</b> <i id="runNowAct_progress"></i></button>
                            <button class="btn btn-default" id="runLatencyAct" type="button"><b>只测延迟</b></button>
                            <span class="text-muted" style="margin-left: 8px;">点完在后台跑约 3–5 分钟，页面会等结果出来；不等也没关系，结果会写进下方历史记录。</span>
                        </td>
                    </tr>
                    <tr><td><div id="runResult" class="alert hidden" role="alert"></div></td></tr>
                </table>
            </div>
        </div>
    </div>
</div>

<div class="content-box" style="margin-top: 20px;">
    <div class="col-md-12">
        <div class="panel panel-default">
            <div class="panel-heading"><b>历史记录</b> <span class="text-muted">— 每轮一行，存在 /var/db/cfst/history.jsonl</span></div>
            <div class="panel-body">
                <table id="grid-history" class="table table-condensed table-hover table-striped">
                    <thead>
                        <tr>
                            <th data-column-id="ts" data-type="numeric" data-formatter="tsFmt">时间</th>
                            <th data-column-id="event" data-type="string" data-formatter="eventFmt">事件</th>
                            <th data-column-id="best_ip" data-type="string">最优 IP</th>
                            <th data-column-id="speed_single" data-type="numeric" data-formatter="speedFmt">单流速度</th>
                            <th data-column-id="speed_multi" data-type="numeric" data-formatter="speedFmt">多流速度</th>
                            <th data-column-id="changed" data-type="string" data-formatter="changedFmt">DNS</th>
                            <th data-column-id="error" data-type="string">备注</th>
                        </tr>
                    </thead>
                    <tbody></tbody>
                </table>
            </div>
        </div>
    </div>
</div>

<div class="content-box" style="margin-top: 20px; padding: 15px 0;">
    <div class="col-md-12">
        <button class="btn btn-primary" id="applyAct" type="button">
            <b>应用</b> <i id="applyAct_progress"></i>
        </button>
    </div>
    <div class="col-md-12" style="margin-top: 10px;">
        <div id="responseMsg" class="alert hidden" role="alert"></div>
    </div>
</div>
