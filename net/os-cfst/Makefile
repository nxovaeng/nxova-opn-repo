PLUGIN_NAME=        cfst
PLUGIN_VERSION=     2026.11.28
PLUGIN_COMMENT=     Cloudflare preferred-IP prober (pure Python, cron-driven)
PLUGIN_MAINTAINER=  nxovaeng@users.noreply.github.com
# 纯 Python 优选 IP 工具的插件化 (见 ~/workspace/cfst-preferred-ip):
# 候选池构建 + 低并发 TCPing + 固定文件测速 + 防抖决策 + CF DNS 更新,
# 由 cron 定时跑, 也可界面上一键跑一轮; 无守护进程, 无 rc.d 服务。
# 二进制: 无, 只有 Python 脚本 (随包发到
# /usr/local/opnsense/scripts/OPNsense/Cfst/)。

.include "../../Mk/plugins.mk"
