# SynLove Backend Service

## 当前7+2边界（2026-12-13）

本仓承载Models。provider地址与凭据只由ModelConfigStore解析；Core只获取本机模型代理元数据。旧cloud.providers非空时必须显式迁移，工具`tools/MigrateModelProviders.py`默认预览，含备份/冲突拒绝/原字节回滚。设备管理与指令实现已归主仓TerminalRelay，以下旧更新记录中的fleetService不是现役入口。双环境64项回归通过；生产配置未迁移，测试和完整业务部署分开记录。

欣爱的后台能力层：模型调度、语音合成、语音识别、本地大模型、业务运行时、中转节点与设备管理。

只关心「把模型和任务跑起来」，不关心人格与对话怎么组织。

## 本版更新（2026-11-29）

| 变更 | 说明 |
|---|---|
| 设备管理稳定化 | `fleetService` 心跳/租约与终端能力表对齐，四终端在线 |
| 媒体直传 | 播放统一走 `file.stream`，终端本地队列自动续播 |
| GPU 协调 | ModelHub 串行调度，空闲卸载，死同伴不阻塞管线 |
| 中转节点 | `relayNode` 与 VPS Hub 协议一致，能力与并发可配 |

## ModelHub（8810）

- 统一登记会占用 GPU 的模型：名称、端口、健康地址、卸载接口
- 显存预算与串行调度：先拿执行锁，再检查显存，必要时请求空闲同伴卸载
- 加载 / 卸载 / 预热接口，健康状态与显存快照
- 死同伴视为未运行，等待有上限，避免整条 GPU 管线被一个失联服务卡死

## Breeze TTS（7862）

- 固定声线合成，支持参考音克隆与情绪指令
- int8 混合加载：6GB 显存可跑，权重按预算分配 GPU / CPU
- 长文本按句分段，逐段合成再拼接
- 闲置卸载显存、按需重新加载
- OpenAI 风格 `/v1/audio/speech`，Bearer 鉴权

## Whisper ASR（8081）

- 文件与流式转写
- 与 TTS / LLM 共享显存协调
- OpenAI 风格 `/v1/audio/transcriptions`

## 本地 LLM（8080）

- llama.cpp 代理，OpenAI 兼容
- 空闲软卸载、显存阈值控制、失败分类
- 与云端 provider 组成故障转移链

## 设备管理（17864，由 personal-agent/terminalService 持有）

- 安卓配对接口 `/v1/pair` 生成二维码；运行环境需安装主仓 `requirements.txt` 中的 `qrcode==8.2`。
- 设备登记、心跳、能力表、在线状态
- 指令队列：幂等 ID、状态机、真实回执
- 语音信箱：离线暂存、上线投递
- 播放路由：选目标设备、播放前复核
- 媒体直传：`file.stream` 推送音频 / 视频 / 图片
- 独立终端进程由 `personal-agent/terminalService` 托管，设备管理源码已迁出本库

## 业务运行时（8791 起）

- 采集、调度、视频、新闻等常驻业务
- 独立进程与端口，失败不影响主对话
- 统一 supervisor 与日志

## 中转节点 relayNode

- 出站 WSS 节点，兼容 VPS 任务协议
- 两种配置：模型节点（chat/tts/asr）与业务节点（采集/调度/视频）
- 与 `SynLove-Relay` 共用同一套协议

## 目录

| 目录 | 内容 |
|---|---|
| `modelHub/` | 模型登记、显存调度、租约 |
| `gpuRuntime/` | GPU 协调、驻留、内存探测、调度状态 |
| `synlove-tts/` | TTS 服务与权重加载 |
| `synlove-asr/` | ASR 服务 |
| `synlove-gemma/` | 本地 LLM 代理 |
| `businessRuntime/` | 部署、数据与监督入口；四业务由规范PluginRuntime装配，共享宿主/HTTP |
| `relayNode/` | 出站中继节点（TypeScript） |
| `deploy/` | 启动脚本与部署说明 |
| `config/` | 示例配置（真实配置在 `models/config`） |

## 运行

```bash
python -m modelHub.runModelHub --root . --host 127.0.0.1 --port 8810 \
  --config config/modelHub.server.json

python synlove-tts/services/breezeTtsService.py --port 7862 --device int8
```

ModelHub 的离线加载入口使用 `config/modelHub.json` 中的受管启动声明。需在服务进程环境中为所需模型配置 `SYNLOVE_TTS_PYTHON`、`SYNLOVE_ASR_PYTHON` 或 `SYNLOVE_LLM_PYTHON`，指向已安装依赖的解释器；LLM 还需通过 `SYNLOVE_AGENT_ROOT` 提供共享内核路径。流式 ASR 另需 `SYNLOVE_STREAMING_ASR_PYTHON` 与 `SYNLOVE_STREAMING_ASR_MODEL_DIR`，解释器依赖见 `modelHub/StreamingAsrRequirements.txt`。模型服务已在线时只复用健康接口，不重复启动。

首次安装从后台仓运行 `python -m modelHub.RunModelService asr|tts|llm --plan` 查看固定清单；安装前将 `SYNLOVE_AGENT_ROOT` 指向同版本主仓。`--download-model` 才会下载 TTS 或 Gemma 权重。音乐 API 的安装入口位于主仓音乐插件。

## 配置

- 模型与服务登记：`models/config/modelHub.server.json`
- 服务地址与鉴权：`models/config/serviceConfig.json`
- 密钥：`models/config/secrets.json`（不入库）
- GPU 策略：`config/gpuResidency.json`

## 测试

```bash
python -m unittest discover -s tests -p "*Tests.py"
```

## 边界

- 不含人格、渠道、在场判断（在 `personal-agent`）
- 设备管理代码在本库，进程由 `personal-agent` 托管（17864）
- 不做静默降级：显存不足、模型缺失时返回明确错误
