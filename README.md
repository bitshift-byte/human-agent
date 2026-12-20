# Human Agent（神经元大脑与躯体零耦合原型）

> **Supervisor = 神经元突触图谱组成的人类大脑**，**Sub-Agents = 独立出力的眼睛与手脚**。  
> 全项目采用 **Ports & Adapters 微内核 + 神经事件总线（`NerveBus`）+ 自包含文件夹分包制**。调度内核只依赖标准库，专员通过 LangGraph 调用工具，语义检索使用 SQLite FTS5 和向量相似度。

---

## 1. 启动对话工作台

在项目根目录使用 Python 3.12 或更高版本。首次安装可用 uv 创建环境并安装项目依赖（本项目使用 Python 3.13 验证）。

```bash
uv sync --frozen --python 3.13
```

如果需要手动安装而不使用锁定文件，也可以用：

```bash
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r pyproject.toml
```

在项目根目录构建独立前端并启动服务。

```bash
npm --prefix web ci
npm --prefix web run build
.venv/bin/python run.py
```

浏览器打开 [对话工作台](http://127.0.0.1:8765/workspace/)。会话、模型上下文、专员进度、审批和本轮神经元记录保存在 `data/brain.db`。刷新页面可以回到原会话。如果服务在任务或审批未结束时重启，界面会保留记录并标记中断。

- 输入框支持粘贴多行内容。Enter 发送，Shift+Enter 换行。
- 展开对应轮次的任务卡，可查看专员步骤、审批和产物。任务文件保存在原位置，修改后旧轮次会提示版本变更。
- 在已完成的任务上点「查看回放」，可在「专员实况」展开「派单依据」。任务实际采用了可追踪的偏好时，可逐条选择「这条有用」或「这条需要纠正」。同一条规则在同一任务只能评价一次，明确偏好可以通过对话更改或忘记。
- 通过工作台的主动思考面板选择「关闭」「仅观察」或「主动思考」。默认仅观察。开启主动思考后，材料迟迟未补齐、同一事项同时有不同决定、相同问题反复出现或同一流程多次通过核验时，系统会根据提醒预算和反馈决定是否提示。可以对一类提醒反馈「有用」「不是问题」或「屏蔽此类」。建议本身不会执行操作。
- 回复下方的「神经元记录」打开该轮的激活详情。左侧「神经元库」可以按类型筛选和沿突触浏览。

原有 [运行看板](http://127.0.0.1:8765/) 保留图谱、事件日志、模型、整理记忆和巡检功能。需要在终端中对话时，使用 CLI 入口。

```bash
.venv/bin/python run.py --cli
```

前端热更新、同源代理及独立端口配置见 [web/vite.config.ts](web/vite.config.ts)（默认 `npm --prefix web run dev` 监听 5173 端口）。

### 独立桌面版

首次启动时，可以点击「稍后设置」，选择普通项目文件夹，再点「保存并启动」。工作台会以本地离线模式打开，可以查看历史对话、记录工作习惯。需要模型问答或专员执行任务时，在右上角「桌面设置」中填写模型信息，点击「保存并重启」。也可以在首次启动时直接配置云端模型或本地 Ollama。

会话、日志和产物写入用户应用数据目录，模型密钥存入系统凭据库。关闭工作台窗口后引擎继续运行。从托盘选择「退出 Human Agent」会停止引擎并刷盘。

在目标平台从源码构建时，先安装 Node.js、Rust、Python 3.13、uv 和对应平台的 Tauri 构建工具。以下命令生成 Apple Silicon 测试包。Windows x64 使用 `msi`，Ubuntu x64 使用 `appimage` 并在构建机安装 Bubblewrap。

```bash
npm --prefix web ci
npm --prefix web run build
npm --prefix desktop ci
python3.13 desktop/scripts/prepare_sidecar.py
PATH="/usr/bin:/bin:/usr/sbin:/sbin:$PATH" npm --prefix desktop run build -- --bundles dmg -- --locked
```

输出位于 `desktop/src-tauri/target/release/bundle/`。正式签名由 `desktop-v*` 发布标签触发，签名凭据通过仓库 Secrets 提供。没有发布凭据时可以手动运行流水线生成测试包。 [三端构建配置](.github/workflows/build-desktop.yml)

---

## 2. 配置真实大模型（默认 OpenAI 兼容接口）

启动时会读取工作区根目录的 `.env`，同名环境变量优先。要运行真实专员，请设置密钥和支持工具调用的对话模型。以下是 `.env` 示例，按网关实际值填写。

```dotenv
OPENAI_API_KEY=your-api-key
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL=gpt-4o-mini
```

| 可选变量 | 作用 | 省略时的行为 |
| --- | --- | --- |
| `HUMAN_AGENT_LLM_PROVIDER` | 选择默认模型网关预设：`openai_compat`（默认）、`ollama`、`deepseek`、`zhipu`/`glm`、`heuristic` | 使用 `openai_compat` |
| `OPENAI_EMBEDDING_MODEL` | 调用 embeddings 接口，填写嵌入模型名（如 `text-embedding-3-small` 或本地 Ollama `nomic-embed-text`） | 使用本地 NumPy 哈希向量与同义词簇。仅支持对话的网关请留空 |
| `OPENAI_EMBEDDING_BASE_URL` | 独立 embeddings 网关地址（可与对话网关分离，支持本机 Ollama `http://127.0.0.1:11434/v1`） | 回退到 `OPENAI_BASE_URL` |
| `OPENAI_EMBEDDING_API_KEY` | 独立 embeddings 网关密钥（本机回环地址可留空） | 回退到 `OPENAI_API_KEY` |
| `HUMAN_AGENT_ENABLE_IM_GATEWAY` | 是否启用冻结中的 IM 网关子系统（设为 `0` 关闭） | 默认 `1`（兼容现有配置） |
| `HUMAN_AGENT_LOCAL_ENCODER` | 可选。指定本地 ONNX 编码模型绝对路径，同目录放 tokenizer.json。仅为当前项目已授权的记忆补充候选，需安装 semantic 可选依赖 | 关闭。加载失败沿用原有检索，旧向量保持不变 |
| `OPENAI_SLEEP_MODEL` | 指定夜间复盘使用的对话模型 | 使用 `OPENAI_MODEL`，两者均省略时使用 `gpt-4o-mini` |

在线模式下，普通回复直接显示模型文本。派单使用原生工具 `dispatch_organ`。明确保存或停用偏好时使用 `remember_habit` 或 `forget_habit`。工具参数校验失败时，模型有一次纠正机会。旧偏好停用后仍可在运行详情查看历史，日常回答按当前有效偏好召回。

省略 `OPENAI_API_KEY` 时，可以使用本地问候、偏好记录和审批演示。专员执行需要连接模型。可在 `data/logs/supervisor.log` 查看调度记录，在 `data/logs/neural_events.jsonl` 查看每次决策的工具名、尝试次数和错误，在 `data/logs/<任务号>_react_trace.json` 核对专员实际调用的工具。

命令默认使用平台原生隔离，Linux 需要可用的 Bubblewrap 和用户命名空间。选择 `HUMAN_AGENT_SANDBOX=docker` 时，先启动 Docker Linux 引擎并下载运行镜像。

```bash
docker pull python:3.13-slim
```

工程专员在无网络、非 root 的容器中读取过滤后的工作区快照。项目虚拟环境、应用状态以及匹配受保护名称的文件不进入快照。镜像提供 Python 标准库，项目自己的依赖须由运行环境单独准备。应用目录本身可以读，专员的文件产物放在 `data/artifacts/` 或 `data/logs/`。用户明确要求只读时，工单禁用文件写入。

---

## 3. 如何零修改新增一只“手脚专员”？

直接在 `human_agent/organs/` 下新建一个自包含文件夹（例如 `human_agent/organs/mail_mouth/`），放入以下文件。

- `__init__.py`（暴露 `create_organ(workspace_dir, runtime)` 工厂函数，由注册器注入 `SubAgentRuntime`，也支持原单参数工厂）
- `organ.py`（实现 `OrganPlugin` 协议）
- `SKILL.md`（该专员专属操作手册）

重启后 `organs/registry/` 会自动发现并在大脑图谱中注册对应的器官神经元，**无需修改 `core/` 或 `bootstrap/` 任何一行代码**。

---

## 4. 跨实例协作与夜间复盘

同一共享空间里的 Human Agent 通过局域网 mDNS 自动发现或加密 WebSocket 中继认识在线同伴。显示名和头衔可公开，也可以通过两次独立的已验证工作识别未公开的专长。请同伴协助时，任务卡展示目标实例和待发送工单，批准后再发送。接收方可读取自己配置的共享资料，回传分析或补充材料请求。

以下命令在本机启动两个独立的局域网演示工作区（可为两个工作区提供各自的模型配置）：

```bash
mkdir -p /tmp/human-agent-demo/alpha /tmp/human-agent-demo/beta
export HUMAN_AGENT_SPACE_MODE=lan
export HUMAN_AGENT_SPACE_NAME=office
```

在两个终端使用同一组空间变量，分别运行以下命令。每个实例使用独立的工作区、数据库与持久身份密钥：

```bash
HUMAN_AGENT_SPACE_IDENTITY_PATH=/tmp/human-agent-demo/alpha.key HUMAN_AGENT_INSTANCE_NAME=甲 \
  .venv/bin/python run.py --workspace /tmp/human-agent-demo/alpha --port 8766
HUMAN_AGENT_SPACE_IDENTITY_PATH=/tmp/human-agent-demo/beta.key HUMAN_AGENT_INSTANCE_NAME=乙 \
  HUMAN_AGENT_INSTANCE_TITLE=资料助理 HUMAN_AGENT_INSTANCE_CAPABILITIES=research,report \
  .venv/bin/python run.py --workspace /tmp/human-agent-demo/beta --port 8767
```

| 配置 | 作用 |
| --- | --- |
| `HUMAN_AGENT_SPACE_MODE` | `disabled`、`lan` 或 `relay`。桌面版默认使用局域网发现，源码模式默认单实例 |
| `HUMAN_AGENT_SPACE_RELAY_URL`、`HUMAN_AGENT_SPACE_ROOM_CODE` | 跨网中继地址和房间码。远端地址使用 `wss://` |
| `HUMAN_AGENT_SPACE_NAME` | 同一传输内的房间，默认 `office` |
| `HUMAN_AGENT_SPACE_IDENTITY_PATH` | 可选的身份密钥文件路径；默认按工作区保存在独立应用数据目录并从公钥生成稳定实例 ID |
| `HUMAN_AGENT_INSTANCE_NAME`、`HUMAN_AGENT_INSTANCE_TITLE` | 可公开的显示名和头衔 |
| `HUMAN_AGENT_INSTANCE_CAPABILITIES` | 可公开的专长，逗号分隔。支持 `engineering`、`testing`、`research`、`report`、`data_analysis` 和 `legal` |
| `HUMAN_AGENT_PEER_SHARE_DIR` | 供同伴只读查阅的目录。默认在该工作区下创建 `data/peer_share` |
| `HUMAN_AGENT_SLEEP_ENABLED` | 默认启用。设为 `false` 停止自动触发 |
| `HUMAN_AGENT_SLEEP_TIME` | 每日触发时间，默认 `03:00`，支持 `HH:MM` 与 `HH:MM:SS` |
| `HUMAN_AGENT_TIMEZONE` | IANA 时区，默认 `Asia/Shanghai` |

有两台局域网工作台时可用 `HUMAN_AGENT_SPACE_MODE=lan` 自动发现同伴。自托管测试中继可运行 `.venv/bin/python scripts/peer_relay_server.py --host 127.0.0.1 --port 8764`，远程通过 TLS 或反向代理提供 WSS。 [协作架构与回执](.agents/notes/implemented/architecture/2026-12-07-desktop-peer-transports.md)

夜间复盘和同伴归档各有 SQLite 执行回执。计划时间起六小时内可补跑，忙碌或可恢复错误会推迟。值守进程需要在当天启动。协作网络离线时，本地复盘仍按计划运行，本地队列已有记录也可独立归档。`GET /api/state` 的 `status.peer_space` 和 `status.nightly_sleep` 可查在线同伴、下次触发时间和最后一次回执。

共享空间的公开事件只有实例 ID、专长类别和工作编号。资料、审批正文和咨询结果通过端到端加密的定向工单处理。命令行可用 `/approve 任务号` 或 `/reject 任务号` 处理其待审批工单。已开始的工单中断后会产生中断回执，以免自动重放结果不确定的工作。

## 5. 运行架构防耦合门禁与全链路测试

```bash
env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v
```

要同时验证真实容器的退出码、资源限制和超时清理，添加 `HUMAN_AGENT_TEST_DOCKER=1`。

### 目标与成长

在工作台打开一个对话，点击「目标与成长」。可以先在一个临时工作区试用，避免覆盖已有文件。

- **长期目标**。确认计划时查看输出路径、核对来源和具体条件。新计划逐项核对文件、结构、标题、日期、数字、引用或可验证的测试回执。旧计划保留原来的路径与首两行短语核对。缺材料、歧义或需要判断内容质量时，查看结果并补充材料或人工验收。
- **自主纠错**。短卡片可勾选「允许在临时副本中自动纠错」。仅对结构明确、依据唯一的一处标题或日期错误尝试确定性修订。复核后才交付，源文件或目标版本变化时停止。可在运行中停止纠错和后续推进。未勾选时按原工单写入，验收失败不会自动撤销已写入的文件。
- **派发依据**。在专员运行详情查看同项目、同专员、同类任务的逐项历史与易错提示。最近 32 个独立样本中至少有 5 条可判定，最近 5 条有两次失败才提醒。连续 3 次通过后撤去额外提示。
- **技能**。同一流程在本对话中有三个独立任务通过核验后，查看草稿、来源和正反例回执，再决定是否启用。已批准技能可按任务自动匹配，临时更改格式会跳过冲突规则。跨对话需在来源生成一次性授权码，在目标重新填写固定行、复验并批准。跨项目默认关闭。选中、实际加载和通过验收分别记录。
- **专员**。按工作区查看不同任务类型的表现、返工和经验。能力缺口或同类专员重叠时，可检查试用或合并建议。审核后仍受现有工具范围和审批限制。
- **评估**。查看当前对话的首轮完成率、同类错误复发率、执行耗时、总管决策 Token、提醒有用率、自主纠错成功率及技能匹配准确率。技能准确率需要事先标注，日常使用只统计实际加载后的效果。没有完整证据时留空，试验目标需另做同批任务对照。

设置 `HUMAN_AGENT_AUTO_REPAIR=0`、`HUMAN_AGENT_SKILL_AUTO_MATCH=0`、`HUMAN_AGENT_SKILL_SESSION_TRANSFER=0` 可分别关闭自动纠错、自动匹配、跨对话迁移。仅共享同一技能存储的项目可选择开启 `HUMAN_AGENT_SKILL_PROJECT_TRANSFER=1`。修改配置后重启对应实例。

以下命令分别跑成长机制回归、基础回归和真实模型检查。真实模型检查会调用当前配置的模型并产生用量。将 `8765` 和 `default` 换成当前实例的端口和对话 ID，可导出只含汇总值的本地快照。

```bash
env -u OPENAI_API_KEY .venv/bin/python scripts/eval_growth.py --mode growth --repeats 3 --output /tmp/growth.json
env -u OPENAI_API_KEY .venv/bin/python scripts/eval_growth.py --mode offline --repeats 3 --output /tmp/before.json
.venv/bin/python scripts/eval_growth.py --mode live --repeats 1 --output /tmp/live.json
.venv/bin/python scripts/eval_growth.py --mode workspace --port 8765 --session-id default --output /tmp/session.json
```

在下一版本运行相同模式与重复次数，增加 `--baseline /tmp/before.json` 并改用新的输出文件。比较会检查用例、运行条件和重复序号，列出退化用例和按独立任务抽样的差值区间。工作台快照不用于配对。内置用例数量有限，不能据此判断生产收益。

第四阶段的对照检查需要两份源码。第一条只运行 60 个合成场景，第二条导入经过独立标注的真实配对记录。输入格式和取样要求见 `scripts/eval_phase4.py` 与 `human_agent/core/evaluation/paired.py`。

```bash
env -u OPENAI_API_KEY .venv/bin/python scripts/eval_growth.py --mode phase4 --reference /path/to/before --candidate . --repeats 3 --output /tmp/phase4.json
env -u OPENAI_API_KEY .venv/bin/python scripts/eval_growth.py --mode paired --manifest labels.json --baseline a.json --observations b.json --output /tmp/paired.json
```

### 第五阶段试用与评估

在「目标与成长 → 长期目标」中按行填写步骤，可用 `指令 | 输出路径 | 验收要求`。例如先把 `华东本月销售额 120 万元，上月 100 万元，上年同月 80 万元。` 写入工作区的 `east.txt`，再创建以下步骤。

```text
请交给检索专员根据 east.txt 写华东销售月报，只写一行本月销售额、环比、同比，末尾标 [east.txt:L1] | report.md | 核对华东本月销售额、环比和同比，引用 east.txt:L1
```

- 计划确认后才能派单。勾选临时副本后，只允许修订一个可唯一定位且能复算的字段。额外语义复核须单独选择，会将本任务的限定材料和草稿提供给当前模型。变更材料后点「检查材料变化」核对重做范围。
- 点已完成专员的回放，在销售月报上确认、暂停或撤回金额单位。确认偏好默认限本对话。本次明确要求优先。「技能」页可将三个独立验收通过的环比任务提取为方法，复验目标 CSV 映射后再批准。
- 模型预算留空表示不设该项限制，填 0 表示禁止调用。没有可靠的服务端单次上下文上限时，不要设置 Token 硬预算。未提供费用表时费用留空。各项开关、旧库和回执说明见[架构记录](.agents/notes/implemented/architecture/2026-12-05-neural-supervisor-package-architecture.md)。

日常观测见「评估」。正式对照要另行提供冻结清单和两份独立记录。先核实材料、价格表、人工判定和证据的真实性。导入器只检查结构、一致性及统计条件。加上 `--require-release` 后，触发停止条件、缺少关键观测或未达目标都会使命令失败。

```bash
env -u OPENAI_API_KEY .venv/bin/python scripts/eval_growth.py --mode phase5 --manifest frozen.json --baseline a.json --observations b.json --require-release --output /tmp/phase5.json
```

格式定义见 `human_agent/core/evaluation/phase5_pair.py` 中的 `FrozenManifest` 和 `Version`。测试夹具只供检查导入流程，不得当作真实收益报告。

### 第五阶段增强版与第六阶段试用

本机启动时可用 `HUMAN_AGENT_ENHANCED=1` 开启增强验收。月报 Markdown、CSV 在证据唯一且不改变增减方向时允许一次联动修订最多三个字段。普通聊天沿用原交互，验收回执展开后可查看引文、修订前后值、单元格差异或回归结果。

打开「目标与成长 → 决策」，按会话开启预演，选择一个长期目标。先查看可用材料、方案、耗时和预算，再决定是否确认执行一步。复算四组观测不会派单。离线练习需另行开启，候选经批准才会用于派发提醒。决策、练习与方法授权互相独立。关闭全部决策入口可用 `HUMAN_AGENT_DECISIONS=0`。

[试用示例、Docker 函数用例与实测记录](docs/qa/第五阶段增强版与第六阶段实测.md) · [设计与实现边界](.agents/notes/implemented/architecture/2026-12-05-neural-supervisor-package-architecture.md) · [双版本盲评及模拟命令](scripts/eval56.py)

### 记忆回归和可选的本地语义检索

用合成资料对照普通检索与本地模型。默认命令不下载模型，不读取工作区的聊天记录。

```bash
env -u OPENAI_API_KEY .venv/bin/python scripts/eval_harness.py --mode offline --output /tmp/human-agent-offline.json
.venv/bin/python scripts/eval_semantic_retrieval.py --runtime --output /tmp/human-agent-retrieval.json
```

需要模型对照时，安装 `pyproject.toml` 的 `semantic` 可选依赖，分别准备本机可用的 ONNX 权重及同目录的 `tokenizer.json`。本轮用 [多语 MiniLM 编码器](https://huggingface.co/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2)和 [mMARCO 重排模型](https://huggingface.co/cross-encoder/mmarco-mMiniLMv2-L12-H384-v1)做对照。脚本的 `--encoder` 和 `--reranker` 各自接收一个模型文件路径。独立检索表比较不同排序方法，`--runtime` 另外用相同材料运行实际记忆引擎。

运行应用时只需设置 `HUMAN_AGENT_LOCAL_ENCODER` 并重启即可试用本地语义候选。重排只用于离线对照。移除该变量并重启即可关闭。测试范围、回执字段和旧库策略见[架构验收记录](.agents/notes/implemented/architecture/2026-12-05-neural-supervisor-package-architecture.md)。
