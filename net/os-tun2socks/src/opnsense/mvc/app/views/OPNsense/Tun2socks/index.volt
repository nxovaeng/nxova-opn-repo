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
            'frm_TunnelSettings': "/api/tun2socks/settings/get",
            'frm_Socks5Settings': "/api/tun2socks/settings/get",
            'frm_MiscSettings': "/api/tun2socks/settings/get"
        };
        mapDataToFormUI(data_get_map).done(function(data) {
            $('.selectpicker').selectpicker('refresh');
        });

        function saveSection(formid) {
            saveFormToEndpoint(url="/api/tun2socks/settings/set", formid=formid,
                callback_ok=function() {
                    showAlertMsg("#responseMsg", "alert-success", "{{ lang._('Settings saved. Press Apply to activate.') }}", true);
                },
                callback_fail=function() {
                    showAlertMsg("#responseMsg", "alert-danger", "{{ lang._('Failed to save settings.') }}", true);
                }
            );
        }

        $("#saveTunnelAct").click(function() { saveSection('frm_TunnelSettings'); });
        $("#saveSocks5Act").click(function() { saveSection('frm_Socks5Settings'); });
        $("#saveMiscAct").click(function() { saveSection('frm_MiscSettings'); });

        $("#reconfigureAct").click(function() {
            $("#reconfigureAct_progress").addClass("fa fa-spinner fa-pulse");
            ajaxCall(url="/api/tun2socks/service/reconfigure", sendData={}, callback=function(data, status) {
                $("#reconfigureAct_progress").removeClass("fa fa-spinner fa-pulse");
                var msg, cls;
                if (data['status'] == 'ok') {
                    msg = "{{ lang._('Configuration applied.') }}";
                    cls = "alert-success";
                } else {
                    msg = (data['status_msg'] || "{{ lang._('Apply failed.') }}");
                    cls = "alert-danger";
                }
                showAlertMsg("#responseMsg", cls, msg, true);
                updateServiceControlUI('tun2socks');
            });
        });

        updateServiceControlUI('tun2socks');
    });
</script>

<ul class="nav nav-tabs" data-tabs="tabs" id="maintabs">
    <li class="active"><a data-toggle="tab" href="#tunnel">隧道</a></li>
    <li><a data-toggle="tab" href="#socks5">{{ lang._('SOCKS5') }}</a></li>
    <li><a data-toggle="tab" href="#misc">其他</a></li>
</ul>
<div class="tab-content content-box tab-content">
    <div id="tunnel" class="tab-pane fade in active">
        {{ partial("layout_partials/base_form",['fields':tunnelForm,'id':'frm_TunnelSettings']) }}
        <table style="table-layout: fixed; width: 100%;">
            <colgroup>
                <col style="width: 25%;"/>
                <col style="width: 40%;"/>
                <col style="width: 35%;"/>
            </colgroup>
            <tbody>
                <tr>
                    <td></td>
                    <td style="padding-top: 10px;"><button class="btn btn-primary" id="saveTunnelAct" type="button"><b>{{ lang._('Save') }}</b></button></td>
                    <td></td>
                </tr>
            </tbody>
        </table>
    </div>
    <div id="socks5" class="tab-pane fade">
        {{ partial("layout_partials/base_form",['fields':socks5Form,'id':'frm_Socks5Settings']) }}
        <table style="table-layout: fixed; width: 100%;">
            <colgroup>
                <col style="width: 25%;"/>
                <col style="width: 40%;"/>
                <col style="width: 35%;"/>
            </colgroup>
            <tbody>
                <tr>
                    <td></td>
                    <td style="padding-top: 10px;"><button class="btn btn-primary" id="saveSocks5Act" type="button"><b>{{ lang._('Save') }}</b></button></td>
                    <td></td>
                </tr>
            </tbody>
        </table>
    </div>
    <div id="misc" class="tab-pane fade">
        {{ partial("layout_partials/base_form",['fields':miscForm,'id':'frm_MiscSettings']) }}
        <table style="table-layout: fixed; width: 100%;">
            <colgroup>
                <col style="width: 25%;"/>
                <col style="width: 40%;"/>
                <col style="width: 35%;"/>
            </colgroup>
            <tbody>
                <tr>
                    <td></td>
                    <td style="padding-top: 10px;"><button class="btn btn-primary" id="saveMiscAct" type="button"><b>{{ lang._('Save') }}</b></button></td>
                    <td></td>
                </tr>
            </tbody>
        </table>
    </div>
</div>

<div class="content-box" style="margin-top: 20px; padding: 15px 0;">
    <div class="col-md-12">
        <button class="btn btn-primary" id="reconfigureAct" type="button">
            <b>{{ lang._('Apply') }}</b> <i id="reconfigureAct_progress"></i>
        </button>
    </div>
    <div class="col-md-12" style="margin-top: 10px;">
        <div id="responseMsg" class="alert hidden" role="alert"></div>
    </div>
</div>
