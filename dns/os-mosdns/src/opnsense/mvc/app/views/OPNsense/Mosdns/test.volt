{#
 # Copyright (C) 2026 nxovaeng
 # All rights reserved.
 #}

<script>
    $(document).ready(function() {
        $("#testDomainAct").click(function() {
            var domain = $("#testDomain").val().trim();
            if (!domain) return;
            ajaxCall(url="/api/mosdns/service/testDomain", sendData={domain: domain}, callback=function(data, status) {
                if (data['result'] != 'ok') {
                    $("#testResult").html('<div class="alert alert-danger">' + (data['error'] || '测试失败') + '</div>');
                    return;
                }
                var badge = data['action'] == 'proxy' ? 'label-warning' : (data['action'] == 'block' ? 'label-danger' : 'label-success');
                var html = '<h4><span class="label ' + badge + '">' + data['action'] + '</span> <small>' + data['domain'] + '</small></h4>';
                html += '<p>' + data['explain'] + '</p>';
                if (data['matched_rule']) html += '<p class="text-muted">命中规则：<code>' + data['matched_rule'] + '</code> (' + data['matched_file'] + ')</p>';
                if (data['sync_pf']) html += '<p class="text-muted">将同步到 pf 表</p>';
                $("#testResult").html(html);
            });
        });
        $("#testDomain").keypress(function(e) {
            if (e.which == 13) { $("#testDomainAct").click(); return false; }
        });
    });
</script>

<div class="content-box">
    <div class="col-md-12">
    <p class="text-muted">按规则分析模拟域名分流走向（不发真实 DNS 查询）。</p>
    <div class="form-inline">
        <input type="text" id="testDomain" class="form-control" placeholder="example.com" style="min-width: 300px;"/>
        <button class="btn btn-primary btn-sm" id="testDomainAct" type="button">测试</button>
    </div>
    <div id="testResult" style="margin-top: 15px;"></div>
    </div>
</div>
