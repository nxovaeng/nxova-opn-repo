# os-cfst — Cloudflare 优选 IP 插件

把 `~/workspace/cfst-preferred-ip/` 那套纯 Python 优选工具做成
OPNsense 插件，跑在盒子上。无守护进程、无 rc.d 服务：定时跑 +
界面一键跑，每轮结果写历史记录。

## 它做什么

一轮 = 候选池构建 → 低并发 TCPing → 固定文件测速（单流）
→ 防抖决策 → 需要时更新 Cloudflare DNS：

1. **候选池**（`resolve_candidates.py`）：优选 CNAME 解析 +
   VPS789 云端 24h 优选 API（按运营商定向）+ cfpool 自部署 IP 池
   （主备 URL）+ 手填种子 IP；离线种子做 API 不可达时的 fallback。
   来源的输入都在「IP源配置」页可配（官方网段白名单、优选 CNAME、
   手填种子 IP，见下），结构本身不动。
2. **TCPing**（`tcping.py`）：纯 Python asyncio，默认 6 协程，
   443 端口握手 RTT + 丢包率，延迟/丢包阈值过滤。
3. **测速**（`speed_probe.py`）：curl `--resolve` 直连候选 IP，
   下源站 50MB 文件计时，`--max-time` 截断折算。**不再只取延迟最低的前 N 个**：延迟最低的 IP
   大家都挑，晚上高峰带宽被挤低。筛后有效候选 &lt;=20 个全部测速，
   &gt;20 个按延迟分档抽样 20 个（&lt;100ms 抽 10 个、100~160ms 抽 6 个、
   160~300ms 抽 4 个，某档不够缺额向下一档顺延，三档仍不足从剩余按
   延迟补足），再加当前 IP。达标但未入选 DNS 前 2 的候选缓存到组
   状态目录（上限 20 个、7 天过期），下轮抽样优先测（占额上限
   10 个，仍须过本轮 COLO/ISP 筛）。测速站可多站轮换：probe
   `speed_test_urls`（一行一个，默认空）与分组测速 URL 组成站表，
   候选轮流分配分散请求防单站 429 限流（文件保持 50MB）；
   某站 429 本轮冷却、该 IP 换站重试，全站不可达才整组报错。
4. **决策**（`cf_update.py`）：速度达标（默认 &gt;= 2.0 MB/s）的里面
   按延时与速度加权分（0.6 速度 + 0.4 延时，饱和归一）取前 2 个
   写两条 A 记录（只 1 个达标写 1 个，无达标回落最快 1 个；记录名
   专管，更新时对账集合增/改/删多余），延迟优势不足 20% 不换、1 小时冷却、当前 IP 跌破速
   度底线时绕过冷却强行切走；无人达标时仍取最快。

## 商用网段排除（重点）

候选 IP 先过 Cloudflare 官方网段白名单（官方公布的网段已拆分
为 `162.158.0.0/16`，不含 162.159 段），再过排除表。**内置默
认排除始终生效**（`DEFAULT_COMMERCIAL_V4_RANGES`，与独立工具
同源，模型里改不掉）：

- `162.159.0.0/16` — Enterprise / 百度云加速 / Pages 专用段。
  普通域名走这个段会报 **HTTP 403 / Error 1034**（边缘拒绝），
  它落在官方公布的 `162.158.0.0/15` 内，光靠白名单拦不住。
- `198.41.128.0/24`、`198.41.129.0/24`、`198.41.130.0/24` —
  1.1.1.1 / 1.0.0.1 / DoH 等 DNS 基础设施。

模型里的 `exclude_cidrs` 字段是**额外**排除（逗号分隔 CIDR），
叠加在内置表之上。离线种子
里原有的 4 个 162.159.* 地址在新版工具里已被清掉。

## 多分组（模型 1.1.0）

单目标不够用时配多个分组：每组一个地区（东京/新加坡/美西
等），各组有自己的测速文件 URL（可留空继承通用默认）、多个灰云 A 记录名、运营商
线路。**候选池与延迟轮全组共享**（池子只建一次，永远取全网
并集；延迟轮只跑一次，沿用按 IP 缓存）；每组测速前按组 isp
过滤合格 IP（组 isp 为 all 则全过；否则只留无 tag、tag 含
all、或 tag 含该组 isp 的 IP——tag 来自 VPS789 分类的
AllAvg/CT/CU/CM，CNAME 与 cfpool、离线种子的 IP 无 tag，全组
可用）。过滤后为空时该组记一条 `no_candidates` 历史行，不中断
整轮。

- 每组独立测速与决策：check_test_url（该组 URL）→ 取延迟最低
  前 N 个（过滤后）+ 该组当前 IP 强制加入 → 单流测速 →
  `decide`。决策只跑一次，更新步骤对该组的每个记录名各做一次
  get_records → patch 或 create（均为 proxied=false 的灰云 A
  记录）。防抖/冷却/劣化逃生逻辑不动。
- 各组状态分开：`/var/db/cfst/groups/<组名>/current.json` 与
  `previous.json`（组名只留字母数字 `_` `-`，最长 32 字符；空
  则用组序号；重名加 `-序号` 后缀）。**升级后旧的顶层
  `/var/db/cfst/current.json` 不再用**，首轮按组重建状态（非影
  子模式下会从 Cloudflare 同步一次当前 IP）。
- 未配任何分组时走 legacy 回退：用「通用」页里的默认测速 URL /
  记录名 / 运营商合成一个 `default` 组，行为与单目标版完全一
  致，老用户升级后不用改配置。
- **分组 Zone 覆盖（模型 1.6.0）**：每组可填自己的 `zone_name`
  （根域名，如 nxova.eu.cc），留空继承通用 Zone；填了按名查
  zone（通用 zone id 不复用），token 须有该 zone 权限，记录名
  须属于该 zone（保存时字段级校验、运行时再查）。查不到 zone
  只跳该组记 `zone_not_found`，不回落通用 zone 误写；影子模式
  同样按组 zone 走决策并在 log 打实际 zone（有 token 时只读
  查 zone 验证）。只加 zone_name 不加 zone_id：按名查足够，少
  一个易错字段。
- 历史每轮每组一行（新增 `group` 字段）；手动跑的轮询改为每
  15 秒同时取历史与 `cfst status`（run.lock 探锁），有本轮新行
  **且** status 报 not running 才算完成（最多 8 分钟），结果横
  幅按组逐行展示。
- **分组启停 + 单组运行 + 定时选组（模型 1.10.0）**：每组有
  `enabled` 开关（grid 行内开关 + 对话框复选，默认开，存量组
  迁移默认开）。停用组定时与「顺手测一轮」整轮跳过（log +
  历史行 `group_disabled`，不探测其 trace、不写 DNS）；每行
  「运行本组」只跑该组（候选池/TCPing/COLO 只为该组，停用组
  手动点也照常跑，显式点击优先于开关）。定时条目可勾选跑
  哪些组（`entry.groups` 逗号组名，空 = 所有启用组，存量条目
  默认空行为不变），cron 行带 `--groups 'a,b'`，只跑所选启用
  组——双组错开就建两条定时各选一组。所选组已停用记
  `group_disabled` 跳过；所选组不存在记 `group_not_found`
  （保存时先校验组名存在，改名/删组后旧条目运行时点名）。
  启停与选组改动后点「应用」再生 config/cron 才生效，运行按
  已应用配置跑。
- **COLO 预检长效缓存（同 1.10.0）**：官方域名
  speed.cloudflare.com trace 只读 colo（不判 1034）按 IP 缓存
  分组，独立文件 `colo_precheck_cache.json`（按来源 host 分
  键，与自有 zone 的 `colo_cache.json` 判定分开存不混），默认
  开、TTL 24h（`colo_precheck_enabled/hours`）。正式轮次先用
  预检 colo 筛候选，只对筛后子集（+预检未知 IP，fail-open）
  用自有 zone trace 做 1034 判定；预检全失败回落全量自有
  trace。colo 是路径属性，预检在本网关 vantage 跑才有效。
  闲时刷新：分组页「COLO 预检」按钮（改来源后手动跑）或定时
  条目类型选 `precheck` 每天跑一次（建池+TCPing+官方 trace
  强制刷新，不测速不写 DNS，忽略选组）。预检延迟门限放宽
  （`colo_precheck_latency_max` 默认 600ms = 正式 2 倍，取
  max(正式, 本值)）且绕过死 IP 冷却复测，宁多留候选；预检
  只初筛分组，每组正式轮再按正式门限跑 TCP、自有 zone
  trace 判 1034、测速二验，二验 colo 覆盖更新预检缓存
  （条目标注 `verified_by` 自有 trace host）。清延迟缓存一并
  清预检缓存。

两处与原设计不同的地方（均已核对 core master 源码）：

- 分组 tab 不是 base_form + 保存按钮，而是 UIBootgrid 表格 +
  base_dialog 对话框（与 os-xray 节点表同一写法）——`base_form.volt`
  对每个字段调 `form_input_tr`，而 `form_input_tr.volt` 没有
  array 分支，ArrayField 在 base_form 里渲染不出来；标准做法
  就是 grid + dialog。其它三个 tab 仍是 base_form + 各自保存按钮。
- 16 组上限没写进模型：core 的 ArrayField 没有 MaximumItems
  机制（`ArrayField.php` 与 `BaseField.php` 里都没有），模型里
  加未知子元素有破坏模型加载的风险；上限改在
  `SettingsController::addGroupAction()` 里数现有行数 enforcing，
  满 16 组时返回 `最多 16 个分组`。

## 界面与配置

- **服务 → Cfst → 优选 IP**：7 个 tab——**通用**（启用、实际更
  新 DNS、Token、域名、默认测速 URL/记录名/运营商）、**分组**
  （grid 增删行，点行进对话框编辑；最多 16 组；顺手测按钮
  只在这里）、**探测**（探测与防抖参数）、**IP源配置**（候选池
  来源配置）、**ip源**（按运营商筛选查看池）、**定时**、**历史记录**（每轮
  每组一行）。每个 base_form tab 有自己的保存按钮；分组 grid 的
  增删改直接走 item 接口（OPNsense 标准 UIBootgrid + base_dialog，
  与 os-xray 节点表同一写法——ArrayField 在 base_form 里渲染不
  出来，见下）。
- **保存**写模型（config.xml），**应用**重新生成
  `/usr/local/etc/cfst/config.json` 与 cron 文件——跑轮与定时读
  的是 config.json，不点应用，保存的设置不生效。**应用只有一个**，
  放在页面右上角（全局生效，不用每个 tab 各放一个）。
  **顺手测一轮**在后台跑一轮（分组越多越久），页面轮询历史 +
  状态等结果出来。点完可以离开页面，结果
  会写进历史。每轮日志单独存
  `/var/db/cfst/logs/<YYYYMMDD-HHMMSS>-full-<manual|cron>.log`（旧延迟轮 log 仍可打开）
  （手动与定时同等落盘），手动跑轮时页面每 15 秒取最新 log 尾
  80 行实时显示；历史行点「日志」看当轮全文。只保留最近 10 轮
  log 与 history（旧 `run.log` / `cfst-cron.log` 不再写入）。
- **ip源**：每轮跑完把候选池写进 `/var/db/cfst/pool.json`
  （IP、最新延迟/丢包、运营商 tag、来源），页面按运营商筛选查看，
  每页 25 个（200 行整表会把 tab 撑得要滚动，翻页保持一眼看全貌）；
  同一接口也可直接调：`GET /api/cfst/run/pool?isp=ct`（all/ct/cu/cm，
  延迟升序、未合格的排最后）。池子原来只在跑轮进程内部建，看不
  到也查不到，现在落盘 + API 可查。未跑过一轮时池为空。池的来源
  配置在 **IP源配置** tab（官方网段白名单、优选 CNAME、手填种子 IP、cfpool
  开关 + 主备地址、COLO 白名单 + 追踪 URL、第三方优选 API/列表开关 + 地址、
  额外排除），经常改的都放一起，不用跨 tab 翻。
- **历史记录**：每轮每组一行，存在 `/var/db/cfst/history.jsonl`
 （ts、run_id、group、isp、candidates_tested、colo_filter/colo_kept/colo_dist、
  best_ip、best_latency、best_colo、previous_ip、速度、changed、error、
  pick_rule），按 run_id 只保留最近 10 轮（无 run_id 的旧行算一个 legacy 轮次）。状态在 `/var/db/cfst/groups/<组名>/current.json` /
  `previous.json`（未分组的 legacy 组是 `groups/default/`），延迟缓存在 `latency_cache.json`（按 IP 存，
  60 分钟内只测新增/过期 IP，见下）。

## 候选池来源可配与 .1/.0 过滤（模型 1.2.0，IP源配置 tab）

来源结构为 CNAME / VPS789 / cfpool 自部署池 / 第三方列表 /
手填种子（官网抽样已移除），输入都在界面上可配：

- **官方网段（official_ranges）**：Cloudflare 官方 IPv4 网段，
  逗号分隔。候选 IP 的白名单（所有来源的 IP 都必须落在这张表
  里）。默认值即 `DEFAULT_CF_V4_RANGES`（15 个段）；清空则用内置默认。
- **cfpool 自部署池（use_cfpool / cfpool_url_primary / cfpool_url_fallback）**：
  默认开，主 `https://cfpool.nxova.de5.net/pool/ipv4.txt`、备
  `https://cfst-ip-pool.vercel.app/pool/ipv4.txt`（可改，备可留空）。
  一行一个 IPv4，主失败才切备，都失败当轮跳过该来源不崩。只接
  IPv4（全管线 v4-only）。
- **COLO 筛选（colo_filter / colo_trace_url）**：延时合格后、测速
  前的漏斗阶段。对每个候选 IP 本身钉连（curl `--resolve` 把追踪
  域名钉到候选 IP，SNI/Host 为追踪域名）请求 `/cdn-cgi/trace`，
  读 `colo=` 判断该 IP 当前边缘地区——不走追踪域名正常 DNS 解析。
  白名单留空不筛选；设置后只留白名单内 colo 进测速，1034/非 200/
  超时/无 colo 剔除并计数，筛后为空只跳过该组不更新 DNS
  （fail-closed）。追踪 URL 留空从测速 URL 域名派生；完整轮 log
  展示分布。成功结果按追踪域名缓存（TTL 同延迟缓存）。
- **优选 CNAME（preferred_cnames）**：逗号分隔，默认值即自带
  的 `cnames.txt` 内容（6 个域名）。改了这里就不再读那个文件；
  老的 config.json 里没这个键时仍读文件回退一次，应用后即走配
  置。
- **手填种子 IP（extra_ips）**：逗号分隔，默认空。想指定测的 IP
  直接填进来进池。仍过官方段白名单与商用排除，但**不过 .1 过滤**
  ——手填的算明确要的（.0 仍滤）。
- **第三方优选列表（use_third_party / third_party_urls）**：第 5
  个来源，默认关。打开后每轮从下面地址拉取 DustinWin /
  free-nodes 等 24 小时监测的 IP 列表进池，默认地址是 DustinWin
  的 4 个 jsDelivr 文件（ctcc/cucc/cmcc/bestcf）。格式模板（指定，
  不按 URL 区分）：每行取前 2 列——第 1 列 IP（可带 :端口）、第 2
  列标签（# 后，含运营商关键词 CTCC/电信 等时用于按组过滤）；支持
  `IP#TAG`、`IP:端口#备注`、纯 IP 三种写法。标签的运营商只认两种形
  式：DustinWin 式前缀（`CTCC-IPv4_...`）与中文词（电信/联通/移动），
  来源名（如 CMLiu）不算运营商。拉取失败的地址当轮跳过，不影响整
  轮；jsDelivr 地址失败时自动试 raw.githubusercontent 镜像。带 tag
  的 IP 按组过滤（与 VPS789 的 tag 同规则），无 tag 的全组可用。

不要用 x.x.x.1 的地址（国内部分网络不可用/被 ban），.0 是网络
地址同样不可用：候选池入口 `check_and_add` 直接跳过末段为
`.1` / `.0` 的 IP（所有来源都走这条），stats 里记
`skipped_dot1` / `skipped_dot0`，跑轮日志里提一句。只有
`extra_ips` 手填种子绕过 .1 过滤（.0 仍滤）。

## 定时机制（已在 cloudopn 验证）

定时由 configd 模板渲染 `/usr/local/etc/cron.d/cfst` 实现。
2026-11-28 在 cloudopn（OPNsense 26.7.7 / FreeBSD 15.1）上只读
核实：

- `man cron` 明确写着 cron 会读 `/etc/crontab` **和
  `/etc/cron.d` 及 `/usr/local/etc/cron.d` 的文件**（系统 crontab
  格式，含 user 字段）；`strings /usr/sbin/cron` 同时包含这两
  个路径；cron 每分钟检查 mtime 变化自动重载，改文件不用重启。
- OPNsense 自己就是这么用的：`Cron/at.cron` 模板目标就是
  `/etc/cron.d/at`，`user.cron` 模板头注释也写着自定义 crontab
  可经 `/etc/cron.d` 或 `/usr/local/etc/cron.d` 加载。
- 因此插件模板目标选 `/usr/local/etc/cron.d/cfst`（man 手册里
  注明这是“第三方包提供的 crontab 文件”目录；与 OPNsense 自
  己的 `/etc/cron.d/at` 不冲突）。

定时时间是可增删的列表（模型 1.5.0 起，每条一个 HH:MM + 独立
启用开关，定时 tab grid 管理；1.4.0 的两个固定时间 04:00/20:15
由迁移 M1_5_0 转成两条启用条目），每条启用的时间生成一行 cron；
主开关或定时总开关关掉时文件只剩注释头，不产生任务。
卸载时 `+POST_DEINSTALL.post` 会删掉该 cron 文件与 config.json，
不留残余定时任务。

## 锁：单层加锁，不复现独立工具的嵌套锁 bug

独立工具新版有个实测 bug（2026-11-28）：`run_all.sh` 全程持有
`state/.cfst.lock`，调 `run_instance.sh` 时子进程复开同一文件
再 flock，必与父进程持有的锁冲突，等 120 秒后整轮跳过（延迟
轮正常 43 个合格 IP，新加坡实例被跳过）。本地工具已用
`CFST_LOCK_HELD=1` 透传修掉。**插件 runner 不用 shell 脚本链，
只在 `run_cfst.py` 入口处对 `/var/db/cfst/run.lock` 做一次
fcntl 非阻塞加锁**，子步骤不加锁；定时与手动撞上时，后到的那
轮直接返回 `already_running`，不等待、不跳过静默。`run_async.py`
（configd 动作入口）先拿同一把锁探一下，探到已锁就直接报
already_running，不起新进程。

## 为什么手动跑是异步的（2026-11-28 cloudopn 实测）

一轮要几分钟（tcping 约 200 候选 × 4 次、6 并发、3s 超时，
再加每组 5 个 50MB 下载），而 configd 在约 120 秒就断开动作
（`error in configd communication`），脚本虽然会脱离 configd
继续跑完、历史照常落盘，UI 上却先看到报错。所以 configd 的
[run] 不再同步跑 `run_cfst.py`，而是调
`run_async.py`：探锁 → 脱离会话起子进程（runner 自写
`/var/db/cfst/logs/<run_id>.log`）→ 立刻回 `{"result": "started"}`；
页面每 15 秒轮询一次历史 API **与 `cfst status`（run.lock 探
锁）**，有本轮新行且 status 报 not running 才展示（最多 8 分
钟）。cron 不走 configd，直接调 `run_cfst.py`，不受影响。

## 延迟缓存：按 IP 复用（2026-11-28 cloudopn 实测）

第一版要求候选集合完全相等才复用，可集合每轮都变（CNAME
解析与 VPS789 API 每次差几个 IP：204 → 198），等于每轮都重测
全部候选。现在缓存按 IP 存（`{"ts": ..., "results": {ip: {...}}}`），
60 分钟内只测新增/过期 IP，其余直接复用（复用时仍按当前
latency_max/loss_max 再过滤一次）。旧格式（results 是 list）
读到时自动迁移。

超时或超门限的 IP 标死：缓存文件里另有一节
`{"dead": {ip: fail_epoch}}`，本轮实测失败的 IP 记进去，
冷却期内（`dead_cooldown_hours`，默认 24 小时，探测页可配）
不再探测，到期自动重测。死标记按自己的冷却期算，不受上面
60 分钟结果窗口影响（定时轮 16 小时一隔，结果缓存早过期
了，死标记还得留着）；只有实际探测过的 IP 才会被标死，缓
存命中的合格 IP 永远不会误标。跳过死 IP 时本轮 log 里记一
行（如 `跳过冷却期内死 IP 12 个`）。池子 `pool.json` 不变，
死 IP 照样 latency 为 null。

## 前置条件（用户侧）

- 源站测速文件：每台 VPS 上放 50MB 文件并配 nginx 反代
  （`cfst-preferred-ip/server-side/setup.sh`），`/speedtest/*`
  在 Cloudflare 配 Bypass Cache。runner 会先校验 URL 可达，
  不可达时本轮记 `url_unreachable`，不崩。
- 先影子模式（`update_enabled` 关闭）跑几天，确认稳定再开
  真实 DNS 更新。Token 权限：区域 DNS 编辑 + 区域读取。

## 回滚 / 卸载

- 卸载插件：`pkg remove os-cfst`。cron 文件与 config.json 由
  `+POST_DEINSTALL.post` 删除；`/var/db/cfst/` 下的历史与状态
  保留备查，手动删。
- 某次 DNS 更新想回滚：把记录名在 Cloudflare 控制台改回该组
  `previous.json` 里的 IP（`/var/db/cfst/groups/<组名>/previous.json`，
  未分组的 legacy 组是 `groups/default/`），或等下一轮防抖决策自动切回。

## 移植说明

- 来源：`~/workspace/cfst-preferred-ip/`（2026-11-22 版，已同步
  `DEFAULT_COMMERCIAL_V4_RANGES` 与 `--skip-commercial` 语义）。
- `cf-opt.py`（交互式向导/统一 CLI）**没有**移植：插件 UI
  替代了向导，`run_cfst.py` 替代了一键流水线。
- `check.py`、`web_ui.py` 没有移植：前者是部署自检，后者是独
  立 Web 控制台，插件 UI 覆盖了对应功能。
- 改动点：`resolve_candidates.py` 抽出 `build_candidates()` 库
  函数；`cf_update.py` 抽出 `decide()` 库函数（配置改由
  `set_config()` 注入，不读 config.env；加 `audit=False` 让
  调用方写唯一一条历史记录）；`tcping.py` 只加移植注释。
  （多流测速与只测延迟模式已于模型 1.5.0 删除。）
- 未在真机上跑过完整轮次：沙箱里跑通过延迟轮（199 候选、
  199 合格）与锁冲突、历史读写；完整轮次（下载测速 + DNS 更
  新）须上盒实测。
