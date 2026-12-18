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
return $('<div>').text(s == null? '': String(s)).html();
}

$(document).ready(function() {
// ---- settings (one base_form per tab, each with its own save) ----
function refreshLogKeepRounds() {
ajaxCall(url="/api/cfst/settings/get", sendData={}, callback=function(data, status) {
var v = data && data.cfst && data.cfst.general && data.cfst.general.log_keep_rounds;
if (v !== undefined && v !== null && String(v) !== '') {
$('#logKeepRounds').text(String(v));
}
});
}
refreshLogKeepRounds();
mapDataToFormUI({'frm_GeneralSettings': "/api/cfst/settings/get"}).done(function() {
$('.selectpicker').selectpicker('refresh');
});
mapDataToFormUI({'frm_ProbeSettings': "/api/cfst/settings/get"}).done(function() {
$('.selectpicker').selectpicker('refresh');
});
mapDataToFormUI({'frm_PoolSettings': "/api/cfst/settings/get"}).done(function() {
$('.selectpicker').selectpicker('refresh');
});
mapDataToFormUI({'frm_ScheduleSettings': "/api/cfst/settings/get"}).done(function() {
$('.selectpicker').selectpicker('refresh');
});
function bindSave(btnId, formId) {
$(btnId).click(function() {
saveFormToEndpoint(url="/api/cfst/settings/set", formid=formId,
callback_ok=function() {
showAlertMsg("#responseMsg", "alert-success", "设置已保存，点底部「应用」生效。", true);
refreshLogKeepRounds();
});
});
}
bindSave("#saveGeneralAct", 'frm_GeneralSettings');
bindSave("#saveProbeAct", 'frm_ProbeSettings');
bindSave("#savePoolAct", 'frm_PoolSettings');
bindSave("#saveScheduleAct", 'frm_ScheduleSettings');
$("#applyAct").click(function() {
$("#applyAct_progress").addClass("fa fa-spinner fa-pulse");
ajaxCall(url="/api/cfst/settings/apply", sendData={}, callback=function(data, status) {
$("#applyAct_progress").removeClass("fa fa-spinner fa-pulse");
var ok = data['status'] === 'ok';
var cls = ok? "alert-success": "alert-danger";
var msg = ok? "已应用：配置与定时任务已重新生成。": "应用失败。";
showAlertMsg("#responseMsg", cls, escHtml(msg), true);
});
});

// ---- groups grid (UIBootgrid + base_dialog, same as os-xray nodes) ----
$("#grid-groups").UIBootgrid({
search: '/api/cfst/settings/searchGroups',
get: '/api/cfst/settings/getGroup/',
set: '/api/cfst/settings/setGroup/',
add: '/api/cfst/settings/addGroup/',
del: '/api/cfst/settings/delGroup/',
toggle: '/api/cfst/settings/toggleGroup/',
options: {
formatters: {
runGroupFmt: function(column, row) {
return '<button class="btn btn-default btn-xs cfst-run-group-btn" type="button"'
+ ' data-group="' + encodeURIComponent(row.name || '') + '"'
+ ' title="只跑本组（停用组也照常跑），按已应用配置">运行本组</button>';
},
ispFmt: function(column, row) {
var m = {'all': '全部', 'ct': '电信', 'cu': '联通', 'cm': '移动'};
return escHtml(m[row.isp] || row.isp || '');
},
testUrlFmt: function(column, row) {
return row.test_url? escHtml(row.test_url):
'<span class="text-muted">继承默认</span>';
},
zoneFmt: function(column, row) {
return row.zone_name? escHtml(row.zone_name):
'<span class="text-muted">继承默认</span>';
}
}
}
});

// ---- schedule entries grid (addable daily run times) ----
$("#grid-schedule").UIBootgrid({
search: '/api/cfst/settings/searchScheduleEntries',
get: '/api/cfst/settings/getScheduleEntry/',
set: '/api/cfst/settings/setScheduleEntry/',
add: '/api/cfst/settings/addScheduleEntry/',
del: '/api/cfst/settings/delScheduleEntry/',
toggle: '/api/cfst/settings/toggleScheduleEntry/',
options: {
formatters: {
entryModeFmt: function(column, row) {
return row.mode === 'precheck'
? '<span class="label label-info">COLO 预检</span>'
: '<span class="text-muted">正式轮次</span>';
},
entryGroupsFmt: function(column, row) {
if (row.mode === 'precheck') {
var srcLabels = {cfpool: 'cfpool', domainlist: '域名列表', vps789: 'VPS789',
thirdparty: '第三方', cname: '优选CNAME', seed: '种子IP'};
var srcs = (row.sources || '').split(',').map(function(s) { return s.trim(); })
.filter(function(s) { return s !== ''; });
return srcs.length
? escHtml('来源: ' + srcs.map(function(s) { return srcLabels[s] || s; }).join('、'))
: '<span class="text-muted">来源: 全部启用</span>';
}
var names = (row.groups || '').split(',').map(function(s) { return s.trim(); })
.filter(function(s) { return s !== ''; });
return names.length? escHtml(names.join('、')):
'<span class="text-muted">所有启用组</span>';
}
}
}
});

// ---- schedule entry dialog: group selection checkboxes ----
// entry.groups stays a comma-separated TextField (empty = all
// enabled groups); the original input stays hidden and is what
// gets submitted, the checkbox list next to it is the editor
// (same pattern as os-xray node-group members). Stale selected
// names stay visible/checkable so editing never silently drops
// them; backend validation rejects saving with one still checked.
function entryField(name) {
return $('#DialogScheduleEntry').find('input,select,textarea').filter(function() {
return this.id && (this.id === name || this.id.endsWith('.' + name));
});
}
var ENTRY_SOURCES = [
['cfpool', 'cfpool IP 池'], ['domainlist', '域名列表（本地解析）'],
['vps789', 'VPS789 API'], ['thirdparty', '第三方列表'],
['cname', '优选 CNAME'], ['seed', '手填种子 IP']];
function buildEntrySources() {
var $sources = entryField('sources');
if (!$sources.length) { return; }
var cur = ($sources.val() || '').split(',').map(function(s) { return s.trim(); })
.filter(function(s) { return s !== ''; });
var $list = $('#entrySourcesSelect');
if (!$list.length) {
$list = $('<div id="entrySourcesSelect" style="border:1px solid #ccc;border-radius:4px;padding:6px 10px;max-height:220px;overflow-y:auto;"></div>');
$sources.hide().after($list);
}
$list.empty();
var $count = $('<div class="text-muted" style="margin-bottom:4px;"></div>');
$list.append($count);
$.each(ENTRY_SOURCES, function(i, pair) {
var $label = $('<label style="display:block;font-weight:normal;margin:2px 0;cursor:pointer;"></label>');
var $cb = $('<input type="checkbox" class="entry-source-cb">').val(pair[0]);
if ($.inArray(pair[0], cur) !== -1) { $cb.prop('checked', true); }
$label.append($cb).append(document.createTextNode(' ' + pair[1]));
$list.append($label);
});
function selectedSources() {
return $list.find('.entry-source-cb:checked').map(function() {
return $(this).val();
}).get();
}
function refreshSrcCount() {
var n = selectedSources().length;
$count.text(n === 0? '一个都不勾 = 全部启用来源'
: '只拉所选 ' + n + ' 个来源（未在 IP源配置启用的跳过）');
}
refreshSrcCount();
$list.off('change.entrydlg').on('change.entrydlg', '.entry-source-cb', function() {
$sources.val(selectedSources().join(','));
refreshSrcCount();
});
$sources.val(cur.join(','));
}
// Precheck entries do not select groups (precheck is pool-wide);
// they select sources instead. Formal entries keep group
// selection. Toggle the two rows by the mode dropdown.
function refreshEntryModeRows() {
var $mode = entryField('mode');
var isPrecheck = $mode.length && $mode.val() === 'precheck';
var $groups = entryField('groups');
var $sources = entryField('sources');
if ($groups.length) { $groups.closest('tr').toggle(!isPrecheck); }
if ($sources.length) { $sources.closest('tr').toggle(!!isPrecheck); }
}
function buildEntryDialog() {
buildEntrySources();
var $mode = entryField('mode');
$mode.off('change.entrymode').on('change.entrymode', refreshEntryModeRows);
refreshEntryModeRows();
var $groups = entryField('groups');
if (!$groups.length) { return; }
var cur = ($groups.val() || '').split(',').map(function(s) { return s.trim(); })
.filter(function(s) { return s !== ''; });
ajaxCall(url="/api/cfst/settings/searchGroups?current=1&rowCount=-1", sendData={},
callback=function(data, status) {
var rows = (data && data.rows) || [];
var known = {};
$.each(rows, function(i, r) { known[r.name] = true; });
var $list = $('#entryGroupsSelect');
if (!$list.length) {
$list = $('<div id="entryGroupsSelect" style="border:1px solid #ccc;border-radius:4px;padding:6px 10px;max-height:220px;overflow-y:auto;"></div>');
$groups.hide().after($list);
}
$list.empty();
var $count = $('<div class="text-muted" style="margin-bottom:4px;"></div>');
$list.append($count);
function groupCheckbox(name, text) {
var $label = $('<label style="display:block;font-weight:normal;margin:2px 0;cursor:pointer;"></label>');
var $cb = $('<input type="checkbox" class="entry-group-cb">').val(name);
if ($.inArray(name, cur) !== -1) { $cb.prop('checked', true); }
$label.append($cb).append(document.createTextNode(' ' + text));
return $label;
}
$.each(rows, function(i, r) {
$list.append(groupCheckbox(r.name,
r.name + (r.enabled !== '1'? '（已停用，定时跳过）': '')));
});
$.each(cur, function(i, n) {
if (!known[n]) { $list.append(groupCheckbox(n, n + '（分组已不存在，请取消勾选）')); }
});
if (rows.length === 0 && cur.length === 0) {
$list.append($('<div class="text-muted"></div>').text('未配置分组：本条定时跑默认单组。'));
}
function selectedGroups() {
return $list.find('.entry-group-cb:checked').map(function() {
return $(this).val();
}).get();
}
function refreshCount() {
var n = selectedGroups().length;
$count.text(n === 0? '一个都不勾 = 所有启用组'
: '只跑所选 ' + n + ' 组（其中停用组跳过）');
}
refreshCount();
$list.off('change.entrydlg').on('change.entrydlg', '.entry-group-cb', function() {
$groups.val(selectedGroups().join(','));
refreshCount();
});
$groups.val(cur.join(','));
});
}
$(document).on('shown.bs.modal', '#DialogScheduleEntry', function() {
setTimeout(buildEntryDialog, 60);
});
$(document).on('hidden.bs.modal', '#DialogScheduleEntry', function() {
$("#grid-schedule").bootgrid("reload");
});

// ---- run now ("顺手测") ----
// The API only STARTS the round and returns {"result": "started"}
// at once (a round takes minutes, longer than configd's ~120s
// action timeout). Poll the history API until new rows for this
// round appear AND the status API says the round is no longer
// running, then show one line per group. If the user leaves the
// page, the round still finishes on the box and lands in history.
function showRunRow(row) {
var prefix = row['group']? "[" + escHtml(row['group']) + "] ": "";
if (row['event'] === 'group_disabled') {
return prefix + "分组已停用，整轮跳过未更新 DNS。";
}
if (row['event'] === 'colo_precheck') {
var dist = row['colo_dist'] || {};
var parts = Object.keys(dist).sort(function(a, b) { return dist[b] - dist[a]; })
.map(function(c) { return c + ' ' + dist[c]; });
return "COLO 预检完成：分布 " + escHtml(parts.join(' / ') || '无')
+ "，缓存已刷新（不测速、未更新 DNS）。"
+ (row['error']? " 备注：" + escHtml(row['error']): "");
}
var txt = prefix + "本轮完成：最优 " + escHtml(row['best_ip'] || '—')
+ "（速度 " + escHtml(String(row['speed_single'] == null? '—': row['speed_single'])) + " MB/s）"
+ "，DNS " + (row['changed']? "已更新": "未变") + "。";
if (row['error']) {
txt += " 备注：" + escHtml(row['error']);
}
return txt;
}
function showRunRows(rows) {
// API returns newest first; show oldest first (group order)
var lines = [];
var sorted = rows.slice().reverse();
for (var i = 0; i < sorted.length; i++) {
lines.push(showRunRow(sorted[i]));
}
return lines.join("<br>");
}
var runInFlight = false;
function setRunButtonsDisabled(dis) {
$("#runNowAct").prop('disabled', dis);
$("#precheckAct").prop('disabled', dis);
$(".cfst-run-group-btn").prop('disabled', dis);
}
function pollRunResult(startTs) {
var tries = 0, maxTries = 32; // 32 x 15s = 8 min
// Live log: same 15s tick, last 80 lines of the newest per-round
// log (/var/db/cfst/logs/<run_id>.log).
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
showAlertMsg("#runResult", ok? "alert-success": "alert-danger", html, true, ok? 10000: 0);
runInFlight = false;
setRunButtonsDisabled(false);
$("#runNowAct_progress").removeClass("fa fa-spinner fa-pulse");
$("#grid-history").bootgrid("reload");
}
function tick() {
tries++;
fetchLog();
ajaxCall(url="/api/cfst/run/history?current=1&rowCount=20", sendData={}, callback=function(data, status) {
var rows = (data && data.rows) || [];
var newRows = [];
for (var i = 0; i < rows.length; i++) {
if ((rows[i].ts || 0) >= startTs - 5) { newRows.push(rows[i]);}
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
finishPoll(showRunRows(newRows)
+ "<br>本轮已超过 8 分钟仍在跑，剩余分组结果请稍后刷新下方历史查看。", false);
return;
}
setTimeout(tick, 15000);
return;
}
var ok = true;
for (var j = 0; j < newRows.length; j++) { if (newRows[j].error) { ok = false;}}
finishPoll(showRunRows(newRows), ok);
});
});
}
tick();
}
function startRun(groupName, mode) {
if (runInFlight) { return; }
runInFlight = true;
var startTs = Math.floor(Date.now() / 1000);
setRunButtonsDisabled(true);
$("#runNowAct_progress").addClass("fa fa-spinner fa-pulse");
showAlertMsg("#runResult", "alert-info",
(mode === 'precheck'? "COLO 预检已启动：官方 trace 刷新预检缓存分组，后台运行中……"
: groupName? "单组运行已启动：[" + escHtml(groupName) + "] 后台运行中，页面正在等结果……"
: "本轮已启动（全部启用组），后台运行中，页面正在等结果……"), true, 0);
$("#runLog").removeClass("hidden").text("等日志……");
ajaxCall(url=(mode === 'precheck'? "/api/cfst/run/precheck": "/api/cfst/run/run"),
sendData={group: groupName || ''}, callback=function(data, status) {
if (data['result'] === 'started') {
pollRunResult(startTs);
} else {
runInFlight = false;
setRunButtonsDisabled(false);
$("#runNowAct_progress").removeClass("fa fa-spinner fa-pulse");
showAlertMsg("#runResult", "alert-danger", "启动失败：" + escHtml(data['error'] || '无输出'), true);
$("#grid-history").bootgrid("reload");
}
});
}
$("#runNowAct").click(function() { startRun(''); });
$("#precheckAct").click(function() { startRun('', 'precheck'); });
$(document).on('click', '.cfst-run-group-btn', function() {
startRun(decodeURIComponent($(this).attr('data-group') || ''));
});
// ---- history grid ----
// The grid is built while its tab is hidden; reload it when the
// tab is opened so the first paint happens there.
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
// 事件列只分手动/定时; 详细 event 进备注列小字 (见 errorFmt)
var t = row.trigger;
if (t !== 'manual' && t !== 'cron') {
t = (row.run_id && /-cron$/.test(row.run_id))? 'cron': 'manual';
}
return '<span class="label ' + (t === 'cron'? 'label-info': 'label-default')
+ '">' + (t === 'cron'? '定时': '手动') + '</span>';
},
errorFmt: function(column, row) {
var parts = [];
if (row.event) { parts.push('<span class="text-muted">' + escHtml(row.event) + '</span>'); }
if (row.error) { parts.push(escHtml(row.error)); }
return parts.length? parts.join(' '): '<span class="text-muted">—</span>';
},
coloFmt: function(column, row) {
var parts = [];
if (row.best_colo) { parts.push(escHtml(row.best_colo)); }
if (row.colo_kept !== null && row.colo_kept !== undefined) {
parts.push('<span class="text-muted">筛后 ' + escHtml(String(row.colo_kept)) + '</span>');
}
return parts.length? parts.join(' '): '<span class="text-muted">—</span>';
},
logFmt: function(column, row) {
if (!row.run_id) { return '<span class="text-muted">—</span>'; }
return '<button class="btn btn-default btn-xs cfst-log-btn" type="button" data-run-id="'
+ escHtml(row.run_id) + '">日志</button>';
}
}
}
});
$('a[href="#tab-history"]').on('shown.bs.tab', function() {
$("#grid-history").bootgrid("reload");
});
$(document).on('click', '.cfst-log-btn', function() {
var runId = $(this).attr('data-run-id');
$("#cfstLogTitle").text('本轮日志 ' + runId);
$("#cfstLogBody").text('加载中……');
$("#cfstLogModal").modal('show');
ajaxCall(url="/api/cfst/run/log?run=" + encodeURIComponent(runId), sendData={},
callback=function(data, status) {
var lines = (data && data.lines) || [];
$("#cfstLogBody").text(lines.length? lines.join("\n"):
((data && data.error) || '该轮日志不存在（可能已被保留策略清理）。'));
});
});

// ---- IP pool (ip源 tab): plain table, not bootgrid, so the ISP
// filter can just re-fetch /api/cfst/run/pool?isp=... and re-render.
function ispLabel(tags) {
if (!tags || tags.length === 0 || tags.indexOf('all') >= 0) { return '全部'; }
var m = {'ct': '电信', 'cu': '联通', 'cm': '移动'};
var out = [];
for (var i = 0; i < tags.length; i++) { out.push(m[tags[i]] || tags[i]); }
return out.join('、');
}
function srcLabel(s) {
var m = {'cname': 'CNAME', 'vps789': 'VPS789', 'cfpool': 'cfpool', 'thirdparty': '第三方', 'seed': '种子', 'official': '官方抽样(旧)'};
return m[s] || s || '—';
}
// 25 rows per page: the tab stays glanceable (no 200-row scroll),
// the config above it stays visible.
var poolRows = [], poolPage = 0, POOL_PAGE_SIZE = 25;
function poolVisibleRows() {
var q = ($("#poolColo").val() || '').trim().toUpperCase();
if (!q) { return poolRows; }
return poolRows.filter(function(r) {
return (r.precheck_colo || '').toUpperCase().indexOf(q) >= 0
|| (r.colo || '').toUpperCase().indexOf(q) >= 0;
});
}
function renderPoolPage() {
var rows = poolVisibleRows();
var total = rows.length;
var pages = Math.max(1, Math.ceil(total / POOL_PAGE_SIZE));
if (poolPage >= pages) { poolPage = pages - 1; }
if (poolPage < 0) { poolPage = 0; }
var start = poolPage * POOL_PAGE_SIZE;
var html = '';
for (var i = start; i < Math.min(start + POOL_PAGE_SIZE, total); i++) {
var r = rows[i];
html += '<tr><td>' + escHtml(r.ip) + '</td><td>'
+ (r.latency == null? '<span class="text-muted">—</span>': escHtml(String(r.latency)))
+ '</td><td>' + (r.loss == null? '<span class="text-muted">—</span>': escHtml(String(Math.round(r.loss * 100))) + '%')
+ '</td><td>' + escHtml(srcLabel(r.source)) + '</td><td>' + escHtml(r.precheck_colo || '—') + '</td><td>' + escHtml(r.colo || '—') + '</td><td>' + escHtml(ispLabel(r.isp)) + '</td></tr>';
}
$("#poolBody").html(html);
$("#poolPager").text('第 ' + (poolPage + 1) + ' / ' + pages + ' 页，共 ' + total + ' 个');
$("#poolPrevAct").prop('disabled', poolPage <= 0);
$("#poolNextAct").prop('disabled', poolPage >= pages - 1);
}
function loadPool() {
var isp = $("#poolIsp").val();
ajaxCall(url="/api/cfst/run/pool?isp=" + isp + "&rowCount=-1", sendData={}, callback=function(data, status) {
poolRows = (data && data.rows) || [];
poolPage = 0;
renderPoolPage();
$("#poolCount").text(data && data.ts? new Date(data.ts * 1000).toLocaleString() + ' 的池': '尚未跑过一轮');
});
}
$("#poolIsp").change(loadPool);
$("#poolColo").on('input', function() { poolPage = 0; renderPoolPage(); });
$("#poolRefreshAct").click(loadPool);
$("#poolPrevAct").click(function() { if (poolPage > 0) { poolPage--; renderPoolPage(); } });
$("#poolNextAct").click(function() { poolPage++; renderPoolPage(); });
$('a[href="#tab-pool"]').on('shown.bs.tab', loadPool);

// ---- manual cleanup (paths fixed server-side; refused mid-round) ----
$("#clearCacheAct").click(function() {
stdDialogConfirm('清延迟缓存',
'删除延迟缓存（latency_cache.json，含死 IP 冷却标记）与 COLO 预检缓存？下轮将全量 TCPing 重新探测、COLO 重新预检，之前判死的 IP 也会重测，耗时更长。',
'清理', '取消', function() {
ajaxCall(url="/api/cfst/run/clearCache", sendData={}, callback=function(data, status) {
if (data && data['result'] === 'ok') {
showAlertMsg("#poolResult", "alert-success",
data['removed']? "延迟缓存已清除，下轮全量 TCPing（死 IP 也重测）。": "延迟缓存本来就是空的，无需清理。", true);
} else {
showAlertMsg("#poolResult", "alert-danger",
"清延迟缓存失败：" + escHtml((data && data['error']) || '无输出'), true);
}
});
}, 'danger');
});
$("#clearLogsAct").click(function() {
stdDialogConfirm('清日志',
'删除 /var/db/cfst/logs/ 下全部轮次日志，并清空历史记录（history.jsonl）？历史 tab 会一并变空，此操作不可恢复。',
'清理', '取消', function() {
ajaxCall(url="/api/cfst/run/clearLogs", sendData={}, callback=function(data, status) {
if (data && data['result'] === 'ok') {
showAlertMsg("#historyResult", "alert-success",
"日志与历史已清除（删 " + escHtml(String(data['removed'] || 0)) + " 个日志文件"
+ (data['history_removed']? "，历史记录已清空": "") + "）。", true);
$("#grid-history").bootgrid("reload");
} else {
showAlertMsg("#historyResult", "alert-danger",
"清日志失败：" + escHtml((data && data['error']) || '无输出'), true);
}
});
}, 'danger');
});
});
    // Long URLs ellipsis-truncate in single-line inputs; full value on hover.
    $(document).on('mouseover focus',
        'input[id$=".test_url"], input[id$=".cfpool_url_primary"], ' +
        'input[id$=".cfpool_url_fallback"], input[id$=".colo_trace_url"], ' +
        'input[id$=".vps789_api_url"]',
        function() { this.title = this.value; });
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
    .tab-pane > .form-inline { padding-left: 15px; padding-right: 15px; }
</style>

<p class="text-muted" style="margin-bottom: 10px;">Cloudflare 优选 IP：纯 Python 探测，定时跑 + 手动跑，无守护进程；先影子模式跑几天，稳定再开「实际更新 DNS」。各页保存后点底部「应用」再生配置与定时任务。</p>
<ul class="nav nav-tabs" data-tabs="tabs" id="maintabs">
<li class="active"><a href="#tab-general" data-toggle="tab">通用</a></li>
<li><a href="#tab-groups" data-toggle="tab">分组</a></li>
<li><a href="#tab-probe" data-toggle="tab">探测</a></li>
<li><a href="#tab-poolsrc" data-toggle="tab">IP 源配置</a></li>
<li><a href="#tab-pool" data-toggle="tab">IP 池</a></li>
<li><a href="#tab-schedule" data-toggle="tab">定时</a></li>
<li><a href="#tab-history" data-toggle="tab">历史</a></li>
</ul>
<div class="tab-content content-box">
<div class="tab-pane fade in active" id="tab-general">
{{ partial("layout_partials/base_form",['fields':generalForm,'id':'frm_GeneralSettings'])}}
<table style="table-layout: fixed; width: 100%;">
<colgroup><col style="width: 25%;"/><col style="width: 40%;"/><col style="width: 35%;"/></colgroup>
<tbody><tr><td></td>
<td style="padding-top: 10px;"><button class="btn btn-primary" id="saveGeneralAct" type="button"><b>保存</b></button></td>
<td></td></tr></tbody>
</table>
</div>
<div class="tab-pane fade" id="tab-groups">
<p class="text-muted">每行一个分组（地区）：各组共享前期扫出来的候选 IP 池，分别测速、分别更新自己的灰云 A 记录。停用的组定时与整轮运行跳过（不更新 DNS），点行尾「运行本组」可单独跑它（停用也照常跑）。未配置任何分组时，本轮用「通用」页里的默认测速 URL / 记录名 / 运营商跑单组（老行为）。分组与启停改动后点底部「应用」再生配置，运行按已应用配置跑。</p>
<table id="grid-groups" class="table table-condensed table-hover table-striped" data-editDialog="DialogGroup">
<thead>
<tr>
<th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
<th data-column-id="name" data-width="10em" data-type="string">分组名</th>
<th data-column-id="enabled" data-width="6em" data-type="string" data-formatter="rowtoggle">启用</th>
<th data-column-id="test_url" data-type="string" data-formatter="testUrlFmt">测速文件 URL</th>
<th data-column-id="record_names" data-type="string">记录名</th>
<th data-column-id="zone_name" data-width="10em" data-type="string" data-formatter="zoneFmt">Zone</th>
<th data-column-id="isp" data-width="7em" data-type="string" data-formatter="ispFmt">运营商</th>
<th data-column-id="colo_filter" data-width="10em" data-type="string">COLO 白名单</th>
<th data-column-id="run_group" data-width="8em" data-type="string" data-formatter="runGroupFmt" data-sortable="false">单组运行</th>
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
<table class="table table-condensed" style="margin-top: 15px;">
<tr>
<td>
<button class="btn btn-default" id="runNowAct" type="button"><b>顺手测一轮</b> <i id="runNowAct_progress"></i></button>
<button class="btn btn-default" id="precheckAct" type="button" title="官方 trace 只读 colo 刷新预检缓存分组，不测速不写 DNS">COLO 预检</button>
<span class="text-muted" style="margin-left: 8px;">跑全部启用组，点完在后台跑几分钟，页面会等结果出来；不等也没关系，结果会写进「历史记录」页。只跑一组点该行「运行本组」。</span>
</td>
</tr>
<tr><td><div id="runResult" class="alert hidden" role="alert"></div></td></tr>
<tr><td><pre id="runLog" class="hidden" style="max-height: 300px; overflow-y: auto; margin-bottom: 0; white-space: pre-wrap; word-break: break-all;"></pre></td></tr>
</table>
</div>
<div class="tab-pane fade" id="tab-probe">
{{ partial("layout_partials/base_form",['fields':probeForm,'id':'frm_ProbeSettings'])}}
<table style="table-layout: fixed; width: 100%;">
<colgroup><col style="width: 25%;"/><col style="width: 40%;"/><col style="width: 35%;"/></colgroup>
<tbody><tr><td></td>
<td style="padding-top: 10px;"><button class="btn btn-primary" id="saveProbeAct" type="button"><b>保存</b></button></td>
<td></td></tr></tbody>
</table>
</div>
<div class="tab-pane fade" id="tab-poolsrc">
{{ partial("layout_partials/base_form",['fields':poolForm,'id':'frm_PoolSettings'])}}
<table style="table-layout: fixed; width: 100%;">
<colgroup><col style="width: 25%;"/><col style="width: 40%;"/><col style="width: 35%;"/></colgroup>
<tbody><tr><td></td>
<td style="padding-top: 10px;"><button class="btn btn-primary" id="savePoolAct" type="button"><b>保存</b></button></td>
<td></td></tr></tbody>
</table>
</div>
<div class="tab-pane fade" id="tab-pool">
<div class="form-inline" style="margin-bottom: 10px;">
<label for="poolIsp">按运营商筛选：</label>
<select id="poolIsp" class="form-control">
<option value="all">全部（全网综合）</option>
<option value="ct">电信</option>
<option value="cu">联通</option>
<option value="cm">移动</option>
</select>
<label for="poolColo" style="margin-left: 8px;">按 COLO 筛选：</label>
<input type="text" id="poolColo" class="form-control" style="width: 7em;" placeholder="如 NRT">
<button class="btn btn-default" id="poolRefreshAct" type="button">刷新</button>
<button class="btn btn-default" id="clearCacheAct" type="button" title="删 latency_cache.json（含死 IP 冷却标记）+ COLO 预检缓存，下轮全量 TCPing">清延迟缓存</button>
<span class="text-muted" id="poolCount" style="margin-left: 8px;"></span>
<span style="margin-left: 16px;">
<button class="btn btn-default btn-xs" id="poolPrevAct" type="button">上一页</button>
<button class="btn btn-default btn-xs" id="poolNextAct" type="button">下一页</button>
<span class="text-muted" id="poolPager" style="margin-left: 6px;"></span>
</span>
</div>
<p class="text-muted">上轮扫出来的候选 IP 池（存在 /var/db/cfst/pool.json，每轮刷新；未跑过一轮时为空）。延迟为空表示该 IP 本轮未进组子集 TCPing 或未合格；预检 COLO 是官方 trace 预检分组（每轮/预检轮更新），COLO 是自有 zone trace 标注。同一接口也可直接调：GET /api/cfst/run/pool?isp=ct。</p>
<div class="col-md-12"><div id="poolResult" class="alert hidden" role="alert"></div></div>
<table class="table table-condensed table-hover table-striped">
<thead>
<tr><th>IP</th><th>延迟（ms）</th><th>丢包</th><th>来源</th><th>预检 COLO</th><th>COLO</th><th>运营商</th></tr>
</thead>
<tbody id="poolBody"></tbody>
</table>
</div>
<div class="tab-pane fade" id="tab-schedule">
{{ partial("layout_partials/base_form",['fields':scheduleForm,'id':'frm_ScheduleSettings'])}}
<table style="table-layout: fixed; width: 100%;">
<colgroup><col style="width: 25%;"/><col style="width: 40%;"/><col style="width: 35%;"/></colgroup>
<tbody><tr><td></td>
<td style="padding-top: 10px;"><button class="btn btn-primary" id="saveScheduleAct" type="button"><b>保存</b></button></td>
<td></td></tr></tbody>
</table>
<p class="text-muted" style="margin-top: 15px;">每天运行时间列表，可添加多条、逐条启停；总开关关闭时全部不生效。每条可选跑哪些组（空 = 所有启用组），双组错开就建两条各选一组；COLO 预检建议每天闲时一条（类型选预检），改来源后手动点分组页「COLO 预检」。增删改后点底部「应用」再生 cron。</p>
<table id="grid-schedule" class="table table-condensed table-hover table-striped" data-editDialog="DialogScheduleEntry">
<thead>
<tr>
<th data-column-id="uuid" data-type="string" data-identifier="true" data-visible="false">ID</th>
<th data-column-id="enabled" data-width="6em" data-type="string" data-formatter="rowtoggle">启用</th>
<th data-column-id="run_time" data-width="12em" data-type="string">每天运行时间</th>
<th data-column-id="mode" data-width="9em" data-type="string" data-formatter="entryModeFmt">类型</th>
<th data-column-id="groups" data-type="string" data-formatter="entryGroupsFmt">运行分组/预检来源</th>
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
<div class="tab-pane fade" id="tab-history">
<p class="text-muted">每轮每组一行，存在 /var/db/cfst/history.jsonl；只保留最近 <span id="logKeepRounds">50</span> 轮（通用页「日志保留轮数」可改），每轮日志单独存 /var/db/cfst/logs/，点「日志」看当轮全文。</p>
<div class="form-inline" style="margin-bottom: 10px;">
<button class="btn btn-default" id="clearLogsAct" type="button" title="删 logs/ 全部轮次日志 + history.jsonl">清日志</button>
<span class="text-muted" style="margin-left: 8px;">清掉全部轮次日志，历史记录一并清空；运行中拒绝清理。</span>
</div>
<div class="col-md-12"><div id="historyResult" class="alert hidden" role="alert"></div></div>
<table id="grid-history" class="table table-condensed table-hover table-striped">
<thead>
<tr>
<th data-column-id="ts" data-width="11em" data-type="numeric" data-formatter="tsFmt">时间</th>
<th data-column-id="group" data-width="8em" data-type="string" data-formatter="groupFmt">分组</th>
<th data-column-id="trigger" data-width="6em" data-type="string" data-formatter="eventFmt">事件</th>
<th data-column-id="best_ip" data-width="10em" data-type="string">最优 IP</th>
<th data-column-id="speed_single" data-width="8em" data-type="numeric" data-formatter="speedFmt">速度</th>
<th data-column-id="changed" data-width="7em" data-type="string" data-formatter="changedFmt">DNS</th>
<th data-column-id="best_colo" data-width="9em" data-type="string" data-formatter="coloFmt">COLO</th>
<th data-column-id="error" data-type="string" data-formatter="errorFmt">备注</th>
<th data-column-id="run_id" data-width="6em" data-type="string" data-formatter="logFmt" data-sortable="false">日志</th>
</tr>
</thead>
<tbody></tbody>
</table>
</div>
</div>

<div class="content-box" style="margin-top: 20px; padding: 15px 0;">
    <table style="table-layout: fixed; width: 100%;">
        <colgroup><col style="width: 25%;"/><col style="width: 40%;"/><col style="width: 35%;"/></colgroup>
        <tbody><tr><td></td>
        <td>
        <button class="btn btn-primary" id="applyAct" type="button">
                <b>应用</b> <i id="applyAct_progress"></i>
            </button>
        </td>
        <td></td></tr></tbody>
    </table>
    <div class="col-md-12" style="margin-top: 10px;">
        <div id="responseMsg" class="alert hidden" role="alert"></div>
    </div>
</div>

<div class="modal fade" id="cfstLogModal" tabindex="-1" role="dialog">
<div class="modal-dialog modal-lg" role="document">
<div class="modal-content">
<div class="modal-header">
<button type="button" class="close" data-dismiss="modal" aria-label="关闭"><span aria-hidden="true">&times;</span></button>
<h4 class="modal-title" id="cfstLogTitle">本轮日志</h4>
</div>
<div class="modal-body">
<pre id="cfstLogBody" style="max-height: 60vh; overflow-y: auto; white-space: pre-wrap; word-break: break-all; margin-bottom: 0;"></pre>
</div>
<div class="modal-footer">
<button type="button" class="btn btn-default" data-dismiss="modal">关闭</button>
</div>
</div>
</div>
</div>

{{ partial("layout_partials/base_dialog",['fields':groupsForm,'id':'DialogGroup','label':lang._('编辑分组')])}}
{{ partial("layout_partials/base_dialog",['fields':scheduleEntryForm,'id':'DialogScheduleEntry','label':lang._('编辑定时')])}}
