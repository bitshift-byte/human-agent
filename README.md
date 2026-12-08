# Human Agent（神经元大脑与躯体零耦合原型）

> **Supervisor = 神经元突触图谱组成的人类大脑**，**Sub-Agents = 独立出力的眼睛与手脚**。  
> 全项目采用 **Ports & Adapters 微内核 + 神经事件总线（`NerveBus`）+ 自包含文件夹分包制**。调度内核只依赖标准库，专员通过 LangGraph 调用工具，语义检索使用 SQLite FTS5 和向量相似度。

---

## 1. 启动对话工作台

在项目根目录使用 Python 3.12 或更高版本。首次安装可用 uv 创建环境并安装项目依赖（本项目使用 Python 3.13 验证）。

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
- 回复下方的「神经元记录」打开该轮的激活详情。左侧「神经元库」可以按类型筛选和沿突触浏览。

原有 [运行看板](http://127.0.0.1:8765/) 保留图谱、事件日志、模型、整理记忆和巡检功能。需要在终端中对话时，使用 CLI 入口。

```bash
.venv/bin/python run.py --cli
```

前端热更新、同源代理及独立端口配置见 [web/vite.config.ts](web/vite.config.ts)（默认 `npm --prefix web run dev` 监听 5173 端口）。

### 独立桌面版

打开对应平台的安装包。首次启动按向导填写模型地址和模型名，也可以使用本地 Ollama 预设，随后选择普通项目文件夹。会话、日志和产物写入用户应用数据目录，模型密钥存入系统凭据库。关闭工作台窗口后引擎继续运行。从托盘选择「退出 Human Agent」会停止引擎并刷盘。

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
| `OPENAI_EMBEDDING_MODEL` | 使用同一网关和密钥调用 embeddings 接口，填写网关支持的嵌入模型名 | 使用本地 NumPy 哈希向量与同义词簇。仅支持对话的网关请留空 |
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

同一共享空间里的 Human Agent 通过 Redis 7+ 发现在线同伴。显示名和头衔可公开，也可以通过两次独立的已验证工作识别未公开的专长。请同伴协助时，任务卡展示目标实例和待发送工单，批准后再发送。接收方可读取自己配置的共享资料，回传分析或补充材料请求。

以下命令在本机启动一个演示空间。可以复用已有 Redis，并为两个工作区提供各自的 GLM 配置。

```bash
docker run --rm -d --name human-agent-space -p 127.0.0.1:6379:6379 redis:7-alpine
mkdir -p /tmp/human-agent-demo/alpha /tmp/human-agent-demo/beta
export HUMAN_AGENT_SPACE_URL=redis://127.0.0.1:6379/0
export HUMAN_AGENT_SPACE_NAME=office
```

在两个终端使用同一组空间变量，分别运行以下命令。每个实例使用独立的工作区和数据库。

```bash
HUMAN_AGENT_INSTANCE_ID=alpha HUMAN_AGENT_INSTANCE_NAME=甲 \
  .venv/bin/python run.py --workspace /tmp/human-agent-demo/alpha --port 8766
HUMAN_AGENT_INSTANCE_ID=beta HUMAN_AGENT_INSTANCE_NAME=乙 HUMAN_AGENT_INSTANCE_TITLE=资料助理 \
  HUMAN_AGENT_INSTANCE_CAPABILITIES=research,report \
  .venv/bin/python run.py --workspace /tmp/human-agent-demo/beta --port 8767
```

| 配置 | 作用 |
| --- | --- |
| `HUMAN_AGENT_SPACE_MODE` | `disabled`、`lan`、`relay` 或 `redis`。桌面版默认使用局域网发现，源码模式默认单实例 |
| `HUMAN_AGENT_SPACE_URL` | Redis 可选部署的共享连接。设定后兼容原 Redis 模式，先安装项目的 `redis` 可选依赖 |
| `HUMAN_AGENT_SPACE_RELAY_URL`、`HUMAN_AGENT_SPACE_ROOM_CODE` | 跨网中继地址和房间码。远端地址使用 `wss://` |
| `HUMAN_AGENT_SPACE_NAME` | 同一传输内的房间，默认 `office` |
| `HUMAN_AGENT_INSTANCE_ID` | Redis 实例 ID。局域网和中继从持久公钥生成稳定 ID |
| `HUMAN_AGENT_INSTANCE_NAME`、`HUMAN_AGENT_INSTANCE_TITLE` | 可公开的显示名和头衔 |
| `HUMAN_AGENT_INSTANCE_CAPABILITIES` | 可公开的专长，逗号分隔。支持 `engineering`、`testing`、`research`、`report`、`data_analysis` 和 `legal` |
| `HUMAN_AGENT_PEER_SHARE_DIR` | 供同伴只读查阅的目录。默认在该工作区下创建 `data/peer_share` |
| `HUMAN_AGENT_SLEEP_ENABLED` | 默认启用。设为 `false` 停止自动触发 |
| `HUMAN_AGENT_SLEEP_TIME` | 每日触发时间，默认 `03:00`，支持 `HH:MM` 与 `HH:MM:SS` |
| `HUMAN_AGENT_TIMEZONE` | IANA 时区，默认 `Asia/Shanghai` |

有两台局域网工作台时可用 `HUMAN_AGENT_SPACE_MODE=lan` 自动发现同伴。自托管测试中继可运行 `.venv/bin/python scripts/peer_relay_server.py --host 127.0.0.1 --port 8764`，远程通过 TLS 或反向代理提供 WSS。 [协作架构与回执](.agents/notes/implemented/architecture/2026-12-07-desktop-peer-transports.md)

夜间复盘和同伴归档各有 SQLite 执行回执。计划时间起六小时内可补跑，忙碌或可恢复错误会推迟。值守进程需要在当天启动。Redis 离线时，本地复盘仍按计划运行，同伴归档独立重试。`GET /api/state` 的 `status.peer_space` 和 `status.nightly_sleep` 可查在线同伴、下次触发时间和最后一次回执。

共享空间的公开事件只有实例 ID、专长类别和工作编号。资料、审批正文和咨询结果通过定向工单处理。命令行可用 `/approve 任务号` 或 `/reject 任务号` 处理其待审批工单。已开始的工单中断后会产生中断回执，以免自动重放结果不确定的工作。

## 5. 运行架构防耦合门禁与全链路测试

```bash
env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v
```

要同时验证真实容器的退出码、资源限制和超时清理，添加 `HUMAN_AGENT_TEST_DOCKER=1`。
要同时验证真实 Redis，设置 `HUMAN_AGENT_TEST_REDIS_URL` 指向可丢弃的 Redis 7 实例。
