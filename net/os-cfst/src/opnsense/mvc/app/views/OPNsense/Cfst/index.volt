{#
# Copyright (C) 2026 nxovaeng
# All rights reserved.
#}

<script>
function escHtml(s) {
return $('<div>').text(s == null? '': String(s)).html();
}

$(document).ready(function() {
// ---- settings (one base_form per tab, each with its own save) ----
mapDataToFormUI({'frm_GeneralSettings': "/api/cfst/settings/get"}).done(function() {
$('.selectpicker').selectpicker('refresh');
});
mapDataToFormUI({'frm_ProbeSettings': "/api/cfst/settings/get"}).done(function() {
$('.selectpicker').selectpicker('refresh');
});
mapDataToFormUI({'frm_ScheduleSettings': "/api/cfst/settings/get"}).done(function() {
$('.selectpicker').selectpicker('refresh');
});
function bindSave(btnId, formId) {
$(btnId).click(function() {
saveFormToEndpoint(url="/api/cfst/settings/set", formid=formId,
callback_ok=function() {
$("#responseMsg").removeClass("hidden alert-danger alert-info").addClass("alert-success")
.html("设置已保存，点底部「应用」生效。");
});
});
}
bindSave("#saveGeneralAct", 'frm_GeneralSettings');
bindSave("#saveProbeAct", 'frm_ProbeSettings');
bindSave("#saveScheduleAct", 'frm_ScheduleSettings');
$("#applyAct").click(function() {
$("#applyAct_progress").addClass("fa fa-spinner fa-pulse");
ajaxCall(url="/api/cfst/settings/apply", sendData={}, callback=function(data, status) {
$("#applyAct_progress").removeClass("fa fa-spinner fa-pulse");
var ok = data['status'] === 'ok';
var cls = ok? "alert-success": "alert-danger";
var msg = ok? "已应用：配置与定时任务已重新生成。": "应用失败。";
$("#responseMsg").removeClass("hidden alert-success alert-danger alert-info").addClass(cls).html(escHtml(msg));
});
});

// ---- groups grid (UIBootgrid + base_dialog, same as os-xray nodes) ----
$("#grid-groups").UIBootgrid({
search: '/api/cfst/settings/searchGroups',
get: '/api/cfst/settings/getGroup/',
set: '/api/cfst/settings/setGroup/',
add: '/api/cfst/settings/addGroup/',
del: '/api/cfst/settings/delGroup/',
options: {
formatters: {
ispFmt: function(column, row) {
var m = {'all': '全部', 'ct': '电信', 'cu': '联通', 'cm': '移动'};
return escHtml(m[row.isp] || row.isp || '');
}
}
}
});

// ---- run now ("顺手测") ----
// The API only STARTS the round and returns {"result": "started"}
// at once (a round takes minutes, longer than configd's ~120s
// action timeout). Poll the history API until new rows for this
// round appear AND the status API says the round is no longer
// running, then show one line per group. If the user leaves the
// page, the round still finishes on the box and lands in history.
function showRunRow(row, mode) {
var grp = row['group']? "": "";
var txt;
if (mode === 'latency') {
txt = grp + "延迟轮完成：最低延迟 " + escHtml(row['best_ip'] || '—')
+ "（" + escHtml(String(row['best_latency'] == null? '—': row['best_latency'])) + " ms）。";
} else {
txt = grp + "本轮完成：最优 " + escHtml(row['best_ip'] || '—')
+ "（单流 " + escHtml(String(row['speed_single'] == null? '—': row['speed_single'])) + " MB/s"
+ "，多流 " + escHtml(String(row['speed_multi'] == null? '—': row['speed_multi'])) + " MB/s）"
+ "，DNS " + (row['changed']? "已更新": "未变") + "。";
}
if (row['error']) {
txt += " 备注：" + escHtml(row['error']);
}
return txt;
}
function showRunRows(rows, mode) {
// API returns newest first; show oldest first (group order)
var lines = [];
var sorted = rows.slice().reverse();
for (var i = 0; i < sorted.length; i++) {
lines.push(showRunRow(sorted[i], mode));
}
return lines.join("<br>");
}
function pollRunResult(startTs, mode, $btn, $prog) {
var tries = 0, maxTries = 32; // 32 x 15s = 8 min
// Live log: same 15s tick, last 80 lines of /var/db/cfst/run.log.
// Only for manual rounds started from this page; scheduled rounds
// just append to the file and never touch this endpoint.
function fetchLog() {
ajaxCall(url="/api/cfst/run/log", sendData={}, callback=function(ldata, lstatus) {
var lines = (ldata && ldata.lines) || [];
if (lines.length === 0) { return; }
var $log = $("#runLog");
$log.text(lines.join("\n"));
$log.scrollTop($log[0].scrollHeight);
});
}
function finishPoll(html, ok) {
$("#runResult").removeClass("hidden alert-info alert-success alert-danger")
.addClass(ok? "alert-success": "alert-danger").html(html);
$btn.prop('disabled', false);
$prog.removeClass("fa fa-spinner fa-pulse");
$("#grid-history").bootgrid("reload");
}
function tick() {
tries++;
fetchLog();
ajaxCall(url="/api/cfst/run/history?current=1&rowCount=20", sendData={}, callback=function(data, status) {
var rows = (data && data.rows) || [];
var newRows = [];
for (var i = 0; i < rows.length; i++) {
if (rows[i].mode === mode && (rows[i].ts || 0) >= startTs - 5) { newRows.push(rows[i]);}
}
if (newRows.length === 0) {
if (tries >= maxTries) {
finishPoll("本轮已超过 8 分钟仍未见新记录，请稍后刷新下方历史查看。", false);
return;
}
setTimeout(tick, 15000);
return;
}
// New rows exist: done only when the round is no longer running.
ajaxCall(url="/api/cfst/run/status", sendData={}, callback=function(sdata, sstatus) {
if (sdata && sdata.running === true) {
if (tries >= maxTries) {
finishPoll(showRunRows(newRows, mode)
+ "<br>本轮已超过 8 分钟仍在跑，剩余分组结果请稍后刷新下方历史查看。", false);
return;
}
setTimeout(tick, 15000);
return;
}
var ok = true;
for (var j = 0; j < newRows.length; j++) { if (newRows[j].error) { ok = false;}}
finishPoll(showRunRows(newRows, mode), ok);
});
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
.html("本轮已启动，后台运行中（分组越多越久），页面正在等结果……");
$("#runLog").removeClass("hidden").text("等日志……");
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
$("#runLog").removeClass("hidden").text("等日志……");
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
return isNaN(d.getTime())? '—': d.toLocaleString();
},
groupFmt: function(column, row) {
return escHtml(row.group || '—');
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
<ul class="nav nav-tabs" role="tablist">
<li class="active"><a href="#tab-general" data-toggle="tab">通用</a></li>
<li><a href="#tab-groups" data-toggle="tab">分组</a></li>
<li><a href="#tab-probe" data-toggle="tab">探测</a></li>
<li><a href="#tab-schedule" data-toggle="tab">定时</a></li>
</ul>
<div class="tab-content" style="margin-top: 15px;">
<div class="tab-pane fade in active" id="tab-general">
{{ partial("layout_partials/base_form",['fields':generalForm,'id':'frm_GeneralSettings'])}}
<button class="btn btn-primary" id="saveGeneralAct" type="button"><b>保存</b></button>
</div>
<div class="tab-pane fade" id="tab-groups">
<p class="text-muted">每行一个分组（地区）：各组共享前期扫出来的候选 IP 池，分别测速、分别更新自己的灰云 A 记录。未配置任何分组时，本轮用「通用」页里的默认测速 URL / 记录名 / 运营商跑单组（老行为）。分组改动后点下方「应用」再生配置。</p>
<table id="grid-groups" class="table table-condensed table-hover table-striped" data-editDialog="DialogGroup">
<thead>
<tr>
<th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
<th data-column-id="name" data-type="string">分组名</th>
<th data-column-id="test_url" data-type="string">测速文件 URL</th>
<th data-column-id="record_names" data-type="string">记录名</th>
<th data-column-id="isp" data-type="string" data-formatter="ispFmt">运营商</th>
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
<div class="tab-pane fade" id="tab-probe">
{{ partial("layout_partials/base_form",['fields':probeForm,'id':'frm_ProbeSettings'])}}
<button class="btn btn-primary" id="saveProbeAct" type="button"><b>保存</b></button>
</div>
<div class="tab-pane fade" id="tab-schedule">
{{ partial("layout_partials/base_form",['fields':scheduleForm,'id':'frm_ScheduleSettings'])}}
<button class="btn btn-primary" id="saveScheduleAct" type="button"><b>保存</b></button>
</div>
</div>
<table class="table table-condensed" style="margin-top: 15px;">
<tr>
<td>
<button class="btn btn-default" id="runNowAct" type="button"><b>顺手测一轮</b> <i id="runNowAct_progress"></i></button>
<button class="btn btn-default" id="runLatencyAct" type="button"><b>只测延迟</b></button>
<span class="text-muted" style="margin-left: 8px;">点完在后台跑几分钟（分组越多越久），页面会等结果出来；不等也没关系，结果会写进下方历史记录。</span>
</td>
</tr>
<tr><td><div id="runResult" class="alert hidden" role="alert"></div></td></tr>
<tr><td><pre id="runLog" class="hidden" style="max-height: 300px; overflow-y: auto; margin-bottom: 0;"></pre></td></tr>
</table>
</div>
</div>
</div>
</div>

<div class="content-box" style="margin-top: 20px;">
<div class="col-md-12">
<div class="panel panel-default">
<div class="panel-heading"><b>历史记录</b> <span class="text-muted">— 每轮每组一行，存在 /var/db/cfst/history.jsonl</span></div>
<div class="panel-body">
<table id="grid-history" class="table table-condensed table-hover table-striped">
<thead>
<tr>
<th data-column-id="ts" data-type="numeric" data-formatter="tsFmt">时间</th>
<th data-column-id="group" data-type="string" data-formatter="groupFmt">分组</th>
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

{{ partial("layout_partials/base_dialog",['fields':groupsForm,'id':'DialogGroup','label':lang._('编辑分组')])}}
