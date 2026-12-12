# 家庭服务器隔离测试工作区交接

仅在测试工作区验证 `update-20261130`。生产 `main`、现役模型节点和私有设备库保持原样。服务边界以主仓 `docs/重构工作清单.md` 为准。

1. 先核对主仓、后台仓及 Relay 仓的同批代码、工作区改动和服务目录；构建后台 `relayNode` 的 `dist` 后核对源与产物一致。
2. 停止测试工作区的旧业务出站节点。先运行 `tools/MigrateRelayNodeConfig.py --config <测试 node.json>` 预览，再加 `--apply`；原配置备份保存到仓库忽略的 `备份/`。终端服务将统一服务目录注入 Node。不得对生产私有配置执行这一步。
3. 测试业务节点只注册 `webCollection` 和 `video`，两者均通过 Plugins MCP。新闻、提醒的计划归 Proactive 与 Plugins；RSSHub 归 crawler 插件。检查 Hub 能力表中没有测试节点发布的 `crawlerCenter` 和 `scheduler`。
4. 新闻与提醒历史数据若需迁移，在测试工作区使用既有 `BusinessDataImport.py` 冻结快照与收据；核对实际记录和幂等性。不要把计划放进第二个后台监督进程。
5. 在测试 ModelHub 配置中显式登记模型节点与统一服务目录，由 Models 启停 chat/TTS/ASR 节点；验证 Hub→Node→Plugins 的网页、视频与附件往返，以及模型节点的真实请求和关闭；分别检查 Facts 通知与 Channels 投递。服务在线只能证明启动，不能代替业务闭环。
6. 记录命令、进程身份、请求 ID、实际回执、失败与回滚结果；令牌、私人配置和聊天内容只留测试主机，不进入日志或 Git。

本文件是测试交接说明，不授权修改生产目录或发送真实用户通知。完整 7+2 启动及回滚在清单 V02 验收。
