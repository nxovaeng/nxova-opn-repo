{#
 # Copyright (C) 2026 nxovaeng
 # All rights reserved.
 #}

<script>
    $(document).ready(function() {
        function refreshLog() {
            $("#refreshLogAct_progress").addClass("fa fa-spinner fa-pulse");
            ajaxCall(url="/api/tun2socks/service/log", sendData={}, callback=function(data, status) {
                $("#refreshLogAct_progress").removeClass("fa fa-spinner fa-pulse");
                // Log lines arrive with HTML entities already escaped
                // (e.g. &lt;-&gt;); decode once, then insert as text so
                // the content itself can never become markup.
                var raw = data['response'] || status;
                $("#serviceLog").text($('<textarea>').html(raw).val());
            });
        }
        $("#refreshLogAct").click(function() { refreshLog(); });
        $("#clearLogAct").click(function() {
            ajaxCall(url="/api/tun2socks/service/clearLog", sendData={}, callback=function(data, status) {
                refreshLog();
            });
        });
        refreshLog();
    });
</script>

<div class="content-box">
    <div class="col-md-12">
        <button class="btn btn-default btn-sm" id="refreshLogAct" type="button">
            刷新 <i id="refreshLogAct_progress"></i>
        </button>
        <button class="btn btn-default btn-sm" id="clearLogAct" type="button">清空日志</button>
        <span class="text-muted" style="margin-left: 10px;">守护进程日志最后 100 行</span>
    </div>
    <div class="col-md-12" style="margin-top: 10px;">
        <pre id="serviceLog" style="min-height: 200px; max-height: 500px; overflow-y: auto; white-space: pre-wrap; word-break: break-all; background:#000; color:#0f0;"></pre>
    </div>
</div>
