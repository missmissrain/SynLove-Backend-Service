# 后台业务部署

## update-20261130 当前启动归属（待统一验证）

业务出站节点现在由主仓 `terminalService/TerminalRuntime.py` 持有。终端服务私有 `ServerConfig.json` 同时登记 `outboundNodeEntry`（本仓 `relayNode/dist/tools/startNode.js` 绝对路径）和 `outboundNodeConfig`（私有 `node.json` 绝对路径），由终端服务启动、监控与关闭受管进程。后台旧 `BackendSupervisor.py` 与 `deploy/StartBusiness.ps1` 已删除。模型节点由 Models 的 `ModelHubService` 持有；统一进程类负责两者的启动与退出，服务分别限定可注册能力。本批尚未统一构建、测试或部署。

首次配置仍可用 `businessRuntime/BackendSetup.py` 创建缺失的出站节点身份文件。统一服务目录由主项目持有；已有业务节点配置先用 `tools/MigrateRelayNodeConfig.py` 预览，停服后带 `--apply` 迁移，再由统一终端服务启动。业务能力只保留 Plugins 的 `webCollection` 与 `video`；新闻、提醒计划及 RSSHub 分别归 Proactive、Plugins crawler。以下旧部署过程只作历史追溯，不得用于当前版本启动。

模型节点配置先用 `tools/MigrateModelNodeConfig.py --hub-config <测试 modelHub.json> --entry <startNode.js> --node-config <模型节点配置> --service-config <统一服务目录>` 预览，停服后加 `--apply` 写入 Models 私有配置并保留备份。模型节点只注册 chat/TTS/ASR；模型地址、名称和超时从统一服务目录读取。测试工作区验证模型请求和节点关闭后，再安排现役实例切换。

## 历史部署记录（已退役入口）

## update-20261130 当前入口（2026-12-07）

旧版曾通过独立后台启动脚本显式传入规范源码，并由后台监督器调用
该源码中的 pluginService/service/PluginRuntime.py，同时提供数据根与服务配置；
后台 microServices 目录的宿主、HTTP 和依赖探针副本已删除，不再直接运行旧 ServiceHost.py。
规范宿主保留旧工具、浏览器默认值、迁移收据与依赖健康；scheduler=external 时不开内部调度线程。
日志仍使用公共 LogBus，默认写数据根下 runtime/logs，可通过 SYNLOVE_LOG_DIR 显式覆盖。
以下历史迁移记录保留用于追溯，不能据此认定生产已部署更新。

## 运行边界

个人实例负责对话、微信/QQ连接、个人记忆、消息队列、编码连接器及本机观测。

家庭台式机运行四项后台功能：

| 功能 | 内部兼容ID | 端口 | 出站能力 |
| --- | --- | --- | --- |
| 爬虫中心（新闻采集、RSSHub、摘要、每日新闻） | digest | 8792 | crawlerCenter |
| 网页收集（浏览器 + Gemma） | crawler | 8796 | webCollection |
| 视频理解 | video | 8793 | video |
| 定时任务 | reminders | 8791 | scheduler |

保留旧 ID 和 MCP 工具名是为了兼容上下文和调用方。RSSHub 由 Plugins 服务的 crawler 插件管理，不在后台监督器里启动第二份。

## 先准备家庭服务器

1. 使用现有 Python 环境、Node 24、ffmpeg/ffprobe、RSSHub 构建，不重复安装依赖。浏览器功能需要 Python Playwright 1.48+ 与 Chromium；视频功能需要 Pillow、yt-dlp。缺失项会让对应功能灰灯，不会拖垮提醒服务。
2. 模型仍在独立 API：默认 Gemma 8080、ASR 8081、TTS 7862。业务进程不拉起模型，不与模型服务抢生命周期。
3. 首次运行 `python businessRuntime/BackendSetup.py --existing-node-config <服务器现有节点配置路径>`。它只创建缺失配置；已有配置不会覆盖。既有节点资料只复制 Hub 地址及令牌，生成不同的业务节点 ID。
4. 检查迁移期 `businessRuntime/config/serviceConfig.json` 与 Plugins 服务目录。旧 `newsDigest/config/newsDigest.json` 只在导入历史数据时读取，不再生成新副本。RSSHub 通过 Plugins 管理接口 `/v1/rsshub/ensure` 启动和探活。
5. `relayNode` 依赖 `ws`；构建需要 TypeScript 和 Node 类型。若已安装依赖，直接 `npm run build`；也可把已有依赖目录作为受控的部署依赖复用。首次无依赖的全新服务器才按 `package.json` 安装。
6. 使用现有受信任 CA 设置 `NODE_EXTRA_CA_CERTS`。令牌可设置 `RELAY_TOKEN`；不要把 IP、令牌或证书私钥提交到仓库。

## 迁移旧日程

正式冻结前先把新后台代码和依赖准备好。冻结后停止旧四项业务，暂时显示不可用是正常迁移窗口；不要同时启动新旧两个调度器。

本机个人实例根目录执行：

```powershell
.\.venv\Scripts\python.exe tools/BusinessDataExport.py --output runtime/privateMigration/<新目录> --freeze-local
```

该命令先保存私人回滚配置并禁用旧四项业务的自动补拉，再停止旧服务，用SQLite备份接口导出提醒、新闻去重库、每日计划与新闻偏好。它不迁移聊天、账号、密钥、图谱或个人消息状态。输出目录包含私人数据，单独安全传给家庭服务器，不能提交 GitHub。

若旧新闻仍由Windows计划任务或独立 `reminderService.py --loop`运行，必须先停用同一项目的旧计划/进程。导出命令会执行既有旧调度预检，发现活跃旧调度时拒绝冻结。

家庭服务器在四项业务首次启动前执行：

```powershell
python businessRuntime/BusinessDataImport.py --input <收到的迁移目录>
```

手动运行Python维护入口前，必须先将PYTHONPATH显式设为同版本personal-agent源码根，使用共同内核的锁与传输实现。只接受冻结快照，校验文件白名单、SHA-256及SQLite完整性，不覆盖已有数据库。导入进行中会留下标记，异常中断后禁止启动调度，必须先核对恢复；不能删除标记后盲目继续。标准迁移路径使用示例配置默认的数据目录，自定义数据库路径应先单独核对。

启动：

```powershell
powershell -File deploy/StartBusiness.ps1 -Python <现有Python> -AgentRoot <同版本personal-agent源码根>
```

本脚本只处理迁移期出站节点；RSSHub 由 Plugins 服务管理。完全不使用 VPS 时，通过七加二统一启动入口运行所需服务。默认只监听回环地址，由出站节点访问；不要直接暴露到公网。

本机验证及切换：

```powershell
.\.venv\Scripts\python.exe tools/BusinessServiceSetup.py verify
.\.venv\Scripts\python.exe tools/BusinessServiceSetup.py configure --migration-confirmed --migration-id <导出或导入返回的migrationId>
```

四项健康必须真实通过，收据必须一致。全部通过后才写远端地址并禁用本机RSSHub。已有TTS/ASR/Gemma、QQ/微信及其状态保持原职责。随后通过项目原重启入口加载新配置；不要从备份或旧工作区启动第二个个人实例。

## 结果如何回来

远端提醒/新闻先保存 `runtime/notifications.sqlite`，不持有个人消息平台密钥。本机控制台每30秒拉取结果，原子落盘到当前 `DSH_HOME/backendNotifications`，再确认远端。现有QQ连接器读取该收件箱，用稳定ID加入原有QQ队列，成功入队才删除收件文件。已确认收据在远端和本机均保留。

本机没有运行时，结果留在服务器；控制台恢复后继续接收。本机没有配置QQ接收人时不确认远端通知。最终发送受平台额度和网络影响，不能保证平台级恰好一次发送；网络结果未知可能重复。不要让另一个程序直接发送同一份通知。

本版一个业务部署对应一个个人实例，不共享个人日程或通知库。不应把多个个人实例连到同一业务能力并当成已实现多租户。

## 心跳和灯色

本机可用为浅绿，远程可用为青绿，协议或依赖不可用为灰色。判断依据是功能接口与依赖可用性，不是有没有正在执行任务。

浏览器心跳建立无网络页面并执行协议请求；模型和ASR探活不运行实际推理。新闻中心还检查RSSHub。视频检查ffmpeg、ffprobe、yt-dlp、Pillow、ASR和模型。完整任务成功仍需真实内容验收。

## 隔离验证

测试复用现有依赖，随机端口和临时状态，不发送真实QQ/微信消息：

```powershell
<现有Python> businessRuntime/tests/BusinessServicesTests.py -v
# 在Personal-Agent仓库执行，配套relayNode先构建；Hub测试复用既有消息中转项目。
node tests/BusinessRelayTests.mjs
```

## 重构验证：Facts通知角色（2026-12-07）

`facts` 是既定事实服务的中继角色，不是新增业务微服务。新版业务节点允许该角色访问 `/health` 与 `/v1/facts/notifications` 的查询、入队、确认；拒绝旧业务执行、文件、关机与任意上游代理。

配置该角色时，在现有节点 capabilities 增加 `facts`，workers.facts 使用 `mode: synlove-business`、固定回环 Facts 上游地址和专用 apiKeyEnv。Facts 服务来自主项目 `scripts/runFactsService.py`，通知数据库路径由其服务配置 `notificationDatabasePath` 决定。迁移已有待收通知时先备份并核对旧库，再明确配置该既有库路径，不能让客户端传路径或直接换成空库。

本机已通过 TypeScript 完整构建、`node tests/BusinessHttpAdapterTests.mjs`，以及配套主项目的 BusinessRelayTests（真实Hub/Node、Facts接收确认、QQ持久去重，模型和平台发送为替身）。本轮仅推update分支，未部署生产。businessRuntime旧通知生产者与其他业务副本仍待迁，不能把本项视为后端副本已退役。

### 旧通知读取入口退役（2026-12-07）

主项目接收器已切Facts后，删除旧业务HTTP的`/v1/notifications`查询/确认路由，以及NotificationStore无人调用的pending/acknowledge方法。中继旧业务角色也不再放行这些路径，只有facts角色可访问通知状态。遗留生产者enqueue仍待迁，未宣称全部业务副本已删除。

验证：完整TypeScript构建；路由测试接受3项、拒绝11项；遗留后台6项单测通过；配套主仓完整BusinessRelayTests及旧通知路径404断言通过。旧写入者单测用只读SQL核对磁盘计数、构造已确认快照；真实确认与重启语义由主仓Facts HTTP测试覆盖。

### 服务器隔离验证（2026-12-07）

后台生产源码33a6cee、主仓退役验收b3223c4、Hub基线231052b在服务器独立验证目录通过：后台6项单测，中继3项合法/11项拒绝，以及完整BusinessRelayTests（含旧通知入口404、Facts确认、QQ队列重启去重、真实Hub/Node协议与附件双工）。主仓对应Python组合213项在本机与服务器全部通过。模型与消息平台发送均为替身，生产main和实际VPS配置未改。

后台测试运行包SHA256：FD9B05DD6B87808A2EA0DAB34BCA2CC44F7450F3B3365F3A94AC859DC5252C8C。主仓清单与脱敏证据已同步；旧SQL入队生产者与后台部署源仍待迁。

共享HTTP内核只从显式 `-AgentRoot` 的源码加载，并通过 `PYTHONPATH` 继承到宿主和Worker。路径缺失直接报错；不再猜测相邻personal-agent安装。直接运行Python入口时也必须显式配置该PYTHONPATH。

## 结果通知写入口切换（2026-12-07）

后台新闻、提醒和视频结果统一调用规范源码channels.NotificationPublisher，经Channels POST /v1/notifications再由Facts持久化。旧qqPush与NotificationStore已删除；后台不再传SYNLOVE_NOTIFICATION_DB。其他业务副本仍待迁。

部署前必须配置serviceConfig.services.channels的地址与独立凭据，并启动对应Channels/Facts。Facts的notificationDatabasePath应显式指向已备份的旧通知库，维持旧通知ID与未确认记录；停掉旧SQL生产者后才能切换，不能将默认新空库误当迁移完成。本轮未改生产库、未清除旧通知。

验证：BusinessServicesTests 6项真实HTTP回归通过（30次并发入队、确认后重试、提醒入队后崩溃重试）；主仓BusinessRelayTests完整14项闭环通过，真实新闻Worker经Channels/Facts/Hub接回，QQ为替身且重启不重发。生产源码净减70行。

## 公共服务目录收束（2026-12-07）

出站业务节点的新配置仅注册 `webCollection` 与 `video`，均由 Plugins MCP 承接。现有私有 `relayNode/config/node.json` 若仍包含 `crawlerCenter` 或 `scheduler`，终端服务会在启动前明确拒绝。停服后先用 `python tools/MigrateRelayNodeConfig.py --config relayNode/config/node.json` 预览，再追加 `--apply` 执行；工具只显示能力变更，备份保存在仓库已忽略的 `备份/`，不输出 Hub 令牌。插件地址和超时由终端服务注入的统一服务目录提供。先在独立测试目录验证 Hub 回执，本批代码尚待统一构建与测试，生产节点配置未变更。

后台监督、宿主、管理器、网页收集、新闻配置/筛选和视频转写/视觉/报告的9个调用文件已切规范kernel.registry.ServiceCatalog，旧154行ServiceRegistry删除。配置仍使用显式SYNLOVE_SERVICE_CONFIG；由StartBusiness的AgentRoot指定规范源码，不复制新类、不猜相邻安装。

BusinessServicesTests 6项与真实BusinessRelayTests完整14项闭环通过，覆盖后台实际新闻Worker、模型配置读取、服务健康及失败变灰。ServiceCatalog的其他登记入口、watchdog和跨语言登记仍需继续收束，不能据此宣称U02全部完成。

## 模型HTTP客户端副本退役（2026-12-07）

删除后台104行ServiceClient副本。新闻、网页收集、视频转写/视觉/报告原有导入通过显式AgentRoot加载规范services.ServiceClient，实际HTTP统一经BinaryHttpClient；没有复制新实现或保留转发壳。后台工作目录实测模块路径指向规范personal-agent源码。

真实BusinessRelayTests 14项闭环通过；公共ServiceBoundaryTest 22项、HttpProbeTests 5项、VoiceProbeTests 3项通过，覆盖字节上传、模型协议、流式首包与安全边界。凭据、CA解析和模型生命周期其他副本尚未迁移，未改变实际模型服务配置。

## Worker进程与锁副本退役（2026-12-07）

后台宿主的McpAdapter现从规范源码加载，Worker脚本和业务数据路径保持原值，生命周期通过公共ProcessManager管理。独占锁调用改为kernel.process.ServiceLease，管理器启动工具改为共同ProcessLaunch，删除后台对应三个文件的219行副本。

BusinessServicesTests 6项、真实Hub/Node闭环14项、共享McpAdapterLifecycleTests 2项和KernelTests 19项通过。超时与并发取消都验证真实父子进程已回收。后台Supervisor和ServiceManager自身的进程编排仍需后续继续收口，本批只完成Worker与锁调用迁移。

## 新闻业务源码唯一化（2026-12-07）

digest宿主的工具发现、任务执行和快照均使用规范personal-agent Worker和news插件。数据库、业务配置和日志显式绑定原后台数据根，默认与自定义路径均有隔离验证。删除后台8个新闻Python文件及旧快照SQL，不保留业务转发壳；配置模板和实际数据库保留。

本机后台7项与真实Hub/Node完整14项闭环通过，含RSS/模型替身→规范新闻子进程→Channels/Facts持久通知→Hub接收→QQ收据去重。生产代码净减735行；服务器复验随后记录。旧提醒的新闻配置开关耦合尚未迁移，不能直接套用新闻切换逻辑。

服务器首轮7项通过但新闻闭环失败，隔离复现为jsonschema未在Worker的PYTHONPATH中。启动脚本现将规范源码排首位并保留已有依赖路径，requirements声明jsonschema；新闻宿主在缺依赖时于接任务前明确失败。缺依赖的测试断言同时验证未创建数据目录，PowerShell入口语法检查、本机7项和14项闭环再次通过。该修复独立记账，不掩盖首轮服务器失败。

规范新闻日程规则已归入pluginService.plugins.news.NewsSchedule。后台宿主和测试切同一类，删除90行旧ScheduleStore；无兼容导入壳，仍使用原SQLite表、计划键和数据路径。本机后台7项及真实Hub/Node完整14项闭环通过；部署时需使用包含NewsSchedule的新规范源码。

浏览器启动类也已移至规范crawler插件，WebCollection与FeatureReadiness共用同一BrowserRuntime，删除后台原实现。4项兼容单测、5项抓取边界、后台7项、真实Hub/Node 14项及实际Edge内存页面冒烟通过；浏览器资料和生产服务未被操作。浏览器采集逻辑与跨插件MCP仍需继续迁移。

网页渲染WebCollection及提示词已移至规范crawler插件，后台原实现删除，CrawlerAdapter实际调用改用所属类。资源读取只走公共HttpText，浏览器上下文统一拦截覆盖弹窗。13项相关单测、后台错误4项/业务7项、真实Hub/Node 14项及实际Edge测试HTML渲染通过；新闻公开MCP调用仍待切换。

新闻浏览器来源现经插件服务crawler_render MCP；按ServiceCatalog配置plugins地址并启动既有runPluginService入口。浏览器健康由实际所属插件服务/health/crawler报告，后台不再用本机依赖推断远端状态；RSS来源不要求浏览器。移除旧node/extractorScript/profileDir及插件应用层host/port配置，监听地址统一放服务目录；非法旧配置明确失败，不回退旧脚本。

新增FeatureReadinessTests 4项及后台7项通过；规范新闻Worker→真实MCP HTTP→真实Edge→Channels/Facts持久入队已在本机使用测试页面/假模型通过。浏览器路径没有源码目录中间文件或个人profile。服务器复验随后记录，未改生产环境。
