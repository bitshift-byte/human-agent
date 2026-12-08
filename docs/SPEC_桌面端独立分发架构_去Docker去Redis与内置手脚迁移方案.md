# Human Agent 桌面端独立分发架构方案（去 Docker · 去 Redis · 去外部 CLI 依赖）

> **目标愿景**：将 Human Agent 从“开发者源码运行态”演进为**普通用户双击即可安装运行的跨平台桌面应用（`.dmg` / `.msi` / `.AppImage`）**，做到**零外部中间件安装、开箱即用、离线/局域网优先、安全边界不降级**。
> **关联依据**：`Human Agent 类脑设计图解 2.0（神经元大脑与躯体版）.pdf`、`AGENTS.md`

---

## 1. 现状诊断与现有架构红利

### 1.1 当前阻碍“普通用户开箱即用”的四大外部依赖

| 当前外部依赖 | 代码所在层 | 为什么无法直接分发给普通用户 |
| :--- | :--- | :--- |
| **1. Docker Engine + 镜像** | `adapters/subagent_runtime/command_sandbox/docker.py` | 普通用户的 Mac / Windows 电脑未安装 Docker Desktop（安装包超 500MB、需虚拟化权限、后台常驻高内存，且首次还需拉取 `python:3.13-slim`）。 |
| **2. Redis 7+ Server** | `adapters/peer_space/transport.py` | 要求用户自行部署 Redis 并配置 `HUMAN_AGENT_SPACE_URL` 才能使用多智能体协作；且将 Redis 端口跨机器暴露存在严重安全风险。 |
| **3. 外部代码助手 CLI**<br>(`codex` / `claude` / `opencode`) | `adapters/subagent_runtime/cli_runner/`<br>`organs/{codex,claude_code,opencode}_hands/` | 强依赖用户本机全局安装第三方付费 CLI；且当前小脑编排（`CerebellumOrchestrator`）仅将外部 CLI 纳入写代码编排池，未安装时多专员写编排直接不可用。 |
| **4. 隐性开发者环境依赖**<br>(`python3.13` / `uv` / 系统 `git` / 手改 `.env`) | `run.py`、`WorktreeManager`、`env_loader.py` | 普通用户电脑往往没有 Python 3.13，Windows / 全新 Mac（无 Xcode CLT）甚至**没有 `git` 命令**，更不会手动编辑 `.env` 文件。 |

### 1.2 现有架构的最大红利：`core/` 零改动即可迁移

得益于项目已经严格执行的 **Ports & Adapters 微内核 + AST 门禁**（`tests/test_architecture_guardrails.py`）：
* `human_agent/core/`（总管大脑、扩散激活、话题回查、脊髓审批、突触可塑性、小脑编排状态机）**对 Docker、Redis、外部 CLI 完全零感知**；
* 所有需要剥离的外部服务全部位于 `human_agent/adapters/` 和 `human_agent/organs/` 插件层。**本次迁移是一次标准的“换底座与外设适配器”，大脑核心代码无需推倒重来。**

---

## 2. 学术研究、行业标准与优秀开源实现调研

### 2.1 去 Docker 沙箱：从重容器转向「OS 原生内核沙箱 + 语言级微沙箱」

* **代表论文与研究**：
  1. ***Sandlock: Unprivileged OS-Level Sandboxing for AI Agents*（2025/2026）**：提出“静态内核策略 + 动态监督器拦截”架构——将文件路径白名单与默认断网直接下沉到操作系统非特权安全原语（启动耗时 ~5ms，零镜像开销），而把运行时动态高危意图交给上层 Supervisor 审批（与 Human Agent 的 `SpinalGuard` 脊髓反射弧同构）。
  2. ***IsolateGPT*（NDSS / 2025）& *AgentDojo*（ETH Zurich）**：论证本地 Agent 防提示词注入的核心不是“跑在 Linux 虚拟机里”，而是**最小权限文件系统视图（禁止读取 `~/.ssh`、`~/.aws`、浏览器凭据与宿主 `.env`）+ 网络外发白名单 + 可逆文件快照**。
* **优秀工业实现**：
  * **Anthropic `sandbox-runtime` (`srt`)**：Claude Code 官方开源免容器沙箱，macOS 采用系统自带 **Seatbelt (`sandbox-exec`)**，Linux 采用无特权 **Bubblewrap (`bwrap`) + Landlock**，网络通过本地代理做精细域名白名单控制。
  * **OpenAI `codex-rs` 跨三端原生沙箱**：Rust 统一封装 macOS `Seatbelt`、Linux `Landlock + Seccomp`、以及 **Windows `Job Objects + Restricted Tokens / AppContainer`**，彻底摆脱 Docker。
  * **Pydantic `Monty` & `Pyodide / WASI`（`langchain-sandbox`）**：`Monty` 是 Pydantic 用 Rust 编写的专为 AI Agent 设计的安全 Python 虚拟机（冷启动 1~5ms，内存安全且可桥接宿主工具函数）；`Pyodide` 将完整 CPython 与科学计算栈编译进 WebAssembly 沙箱，三端行为 100% 一致。

### 2.2 去 Redis 协作：从中心化消息队列转向「零配置局域网发现 + 无状态盲中继 / P2P」

* **代表论文与标准协议**：
  1. ***Internet of Agents (IoA)*（ICLR / IETF Draft 2025–2026）**：模仿互联网分层路由，让不同设备上的异构智能体按需动态发现与组队，不依赖单一中心数据库。
  2. ***DeLM: Decentralized Multi-Agent Systems*（2026）**：证明去中心化异步协作相比中心 Broker 轮询可消除同步等待气泡，吞吐提速最高达 2.49×。
  3. **Linux Foundation / Google `A2A` (Agent-to-Agent Protocol)** 与 **`ANP` (Agent Network Protocol)**：基于标准 HTTP(S) JSON-RPC + SSE 与公钥身份交换 `AgentCard` 与任务工单。
* **优秀工业实现**：
  * **`LocalSend` / Apple Bonjour 模式（`mDNS / DNS-SD`）**：同一局域网（办公室 / 家庭 Wi-Fi）内启动应用即通过组播自动发现同伴，点对点加密直连，**真正零配置**。
  * **`Iroh`（Rust QUIC P2P）与 `Syncthing` / `Nostr` 轻量中继模式**：跨公网协作时，通过公钥 NodeID + NAT 打洞直连；打洞受限则自动退回**极简无状态 WebSocket 盲中继（Relay）**，客户端无需安装任何数据库，所有声誉与人脉突触依然保存在各自的本地 `brain.db` 中。

### 2.3 去外部代码助手：从“绑死第三方 CLI”转向「内置 ACI 编码核 + ACP/MCP 标准外设槽」

* **代表论文与标准协议**：
  1. ***SWE-agent: Agent-Computer Interfaces (ACI) Enable Automated Software Engineering*（Princeton, NeurIPS）**：证明决定编码智能体上限的核心是 **ACI（专为大模型优化的文件浏览窗、精准行号 Diff 编辑、即时语法校验、精简测试反馈）**，而非依赖外部黑盒 CLI。
  2. **`ACP` (Agent Client Protocol，Zed + JetBrains 联合发布)** 与 **`MCP` (Model Context Protocol)**：通过统一的 `JSON-RPC 2.0 over stdio` 协议接入外部编码 Agent 或工具服务，终结“为每个 CLI 写一套私有解析器”的碎片化局面。
* **优秀工业实现**：
  * **Block `Goose` Desktop / `Cline` / `Pi`**：自带完整的本地文件读写、AST/正则极速搜索（内置 `ripgrep`）、结构化 `apply_patch` 与沙箱命令执行，普通用户开箱即可完成写代码、做网页、处理数据与自动化脚本；高级用户若装了外部工具，通过 MCP / ACP 插件挂载。

### 2.4 桌面打包分发：Tauri v2 + 独立内嵌运行时（Sidecar）

* **代表产品架构**：**Jan.ai、AnythingLLM Desktop、Cherry Studio、Goose Desktop**。
* **主流共识**：前端 React 走 **Tauri v2**（安装包比 Electron 小 10 倍，内存占用低 70%），Python AI 引擎通过 Astral **`python-build-standalone`**（或签名后的 `PyInstaller --onedir`）打包为内置 Sidecar 子进程，用户全程无感。

---

## 3. Human Agent 整体迁移架构蓝图

```mermaid
flowchart TB
    subgraph Installer["单文件桌面安装包 (.dmg / .msi / .AppImage)"]
        subgraph TauriShell["Tauri v2 原生桌面壳 (Rust)"]
            WebUI["现有 web/ 前端 (React 19)\n+ 首次启动模型/目录配置向导"]
            Tray["系统托盘 & 原生通知\n(24h 常驻 / 红灯审批弹窗)"]
            SandboxLauncher["跨平台 OS 原生沙箱启动器\nmacOS Seatbelt | Linux Landlock | Win AppContainer"]
        end

        subgraph Sidecar["内嵌 Python 3.13 Sidecar (零系统 Python 依赖)"]
            Core["human_agent/core/\n总管大脑 · 记忆图谱 · 脊髓审批 · 小脑编排 (原封不动)"]
            SQLite["本地 SQLite (brain.db)\n神经元 + FTS5 会话记忆 + 战绩画像"]
            ACI["内置一等公民手脚 (Built-in ACI)\n• 检索专员 (内置 rg + 文档解析)\n• 编码与数据专员 (apply_patch + Monty/内嵌Python)\n• 内置快照工作树 (pygit2 / CoW 快照，免系统 git)"]
            NetPeer["免 Redis 群居协作层\n• 局域网 mDNS 零配置自动发现\n• 跨网可选 WebSocket 房间中继 / A2A"]
            PluginSlot["可选外设扩展槽 (ACP / MCP)\n高级用户按需挂载外部工具或本地 Ollama"]
        end
    end

    WebUI <-->|"127.0.0.1 随机端口 + 会话 Token\nHTTP / SSE"| Core
    Tray <--> Core
    Core --> SQLite
    Core --> ACI
    ACI --> SandboxLauncher
    Core --> NetPeer
    Core -.->|"可选插件"| PluginSlot
```

---

## 4. 四大模块具体替换方案

### 4.1 模块一：用「双层无容器沙箱」替换 Docker（改造 `adapters/subagent_runtime/command_sandbox/`）

将当前硬编码调用的 `docker run` 抽象为 `SandboxBackend` 协议，提供**两级开箱即用后端**（保留现有 `WorkspaceFiles` 敏感路径过滤逻辑）：

1. **Level 1：语言级微沙箱（默认用于脚本计算、CSV/Excel 处理、图表生成）**
   * 引入 **`pydantic-monty`**（纯 Python 脚本计算）与**受限内嵌 Python 子进程**（仅挂载当前任务快照目录与 `data/artifacts` 输出目录）。
   * **优势**：1~5ms 瞬时启动，跨 Mac / Windows / Linux 行为完全一致，不依赖宿主任何开发环境。
2. **Level 2：三端 OS 原生进程沙箱（用于通用 Shell 命令与项目测试 `verify_command`）**
   * 复用并扩展项目在 `cli_runner/sandbox.py` 已验证成功的 `NativeCliSandbox` 设计：
     * **macOS**：直接使用系统内置 `/usr/bin/sandbox-exec`（Seatbelt Profile：默认禁网、禁写宿主目录、仅允许写任务快照/工作树目录、正则封锁 `.env` / `.ssh` / 钥匙串）；
     * **Linux**：优先使用内核原生 **Landlock LSM + Seccomp**（或随包附带静态编译的轻量 `bwrap`），无需 root 权限；
     * **Windows**：使用 Win32 原生 **Job Objects（限制内存/CPU/防逃逸子进程树）+ Restricted Access Tokens / AppContainer SID**，限制仅能读写当前任务快照目录并阻断出站 Socket。
3. **平滑演进**：原 `docker.py` 移为可选插件 `DockerSandboxBackend`（仅当企业服务器部署显式开启 `HUMAN_AGENT_SANDBOX=docker` 时启用，桌面安装包彻底零 Docker 依赖）。

### 4.2 模块二：用「mDNS 局域网直连 + 轻量 WebSocket 中继」替换 Redis（改造 `adapters/peer_space/`）

保持 `ports/peer_collaboration.py`（`PeerCollaboration`）与镜像神经元夜间归档逻辑完全不变，仅替换底层传输层 `PeerTransport`：

1. **模式 A：局域网零配置“开放办公室”（默认开启或一键开关）**
   * 基于纯 Python **`zeroconf`（mDNS / DNS-SD）** 注册 `_human-agent._tcp.local.` 服务，广播实例 ID、公开显示名、头衔与专长标签（不含任何隐私对话）。
   * 同一 Wi-Fi / 办公网下的多台电脑**无需填写任何 IP 或部署任何中心服务**，自动在侧边栏发现彼此；
   * 公开战绩脉冲（仅受控类别 + 编号）与经 `SpinalGuard` 人工批准后的 `ask_peer` 定向工单，通过**实例间双向签名 HTTP / WebSocket（Ed25519 密钥对首次启动自动生成）**直接收发，离线恢复回执存入本地 SQLite 队列。
2. **模式 B：跨公网“云端共享房间”（可选，填房间码即连）**
   * 提供一个不足 300 行代码的**无状态 WebSocket Room Relay 服务端**（可部署在单台 1C1G 云主机或 Cloudflare Workers + Durable Objects）：
     * 客户端只填 `房间地址 + 房间口令`，所有定向工单使用双方公钥端到端加密（E2EE），中继服务器只转发密文信封、不落盘聊天隐私；
     * 同时兼容标准 **A2A `/.well-known/agent.json`** 端点，未来可直接与外部生态的 A2A 智能体互联。
   * 原 `RedisPeerTransport` 降级为可选服务端适配器，`pyproject.toml` 中将 `redis` 移入 `[project.optional-dependencies]`。

### 4.3 模块三：用「内置自包含 ACI 编码核 + 免 Git 快照引擎」替换外部代码助手（改造 `organs/` & `worktree.py`）

普通用户的安装包里**默认不再内置 `codex_hands`、`claude_code_hands`、`opencode_hands` 三个专用硬编码器官**，改为**“强内置核心 + 标准协议外挂”**：

1. **升级内置 `organ_code_hands` 与 `organ_search_eyes` 为全功能 ACI 专员**：
   * **内置极速工具链**：随安装包内置跨平台单文件 `rg`（ripgrep 二进制，仅 ~5MB）用于毫秒级全文/正则检索；内置结构化 `apply_patch`（精准上下文块替换 + 语法预检）、`view_file_outline`、`read_file_slice` 与上文免容器沙箱命令工具。
   * **接入小脑协同编排（`CerebellumOrchestrator`）**：允许小脑直接编排多个内置专员实例（例如：`检索专员` 查架构 → 两个隔离工作树的 `代码专员` 按 `scope_paths` 并行改前后端 → 沙箱自动跑验收 → 用户在界面预览 Diff 一键批准合并）！彻底解除“没装 Claude Code / Codex 就用不了小脑编排”的限制。
2. **解除系统 `git` 命令强依赖（`WorktreeManager` 双引擎化）**：
   * 目前 `WorktreeManager` 直接 `subprocess` 调宿主 `git`。在面向大众的安装包中，提供 **`pygit2`（内嵌 `libgit2` 动态库，无需系统装 Git！）** 或 **轻量级目录快照 Diff 引擎（macOS APFS `clonefile` 写时复制 / 跨平台增量文件树快照 + `difflib` 补丁生成与三方合并）**。
   * 效果：哪怕普通用户把工作区选在桌面一个普通的“财务报表与脚本”文件夹（非 Git 仓库、电脑也没装 Git），专员依然能在隔离副本中修改、生成可视化 Diff 供用户审批合并或一键拒绝回滚！
3. **外部代码助手转为可选 `ACP / MCP` 扩展槽**：
   * 删除或归档针对特定 CLI 版本高度脆弱的私有 JSONL 解析与 Hook 注入代码，统一实现一个标准的 **`ACPOrganAdapter`（Agent Client Protocol）** 与 **`MCPClientToolset`**。
   * 开发者用户若本机装有支持 ACP 的编码助手（Claude Code / Codex / Gemini CLI / 自定义 Agent）或本地 MCP 工具（如本地浏览器、Office 文档插件），在工作台「扩展设置」中一键启用即可自动注册为新器官神经元，纳入大脑突触信用分考核。

### 4.4 模块四：桌面端打包、目录规范与交互体验补齐

1. **Tauri v2 + 内嵌 Python Sidecar 打包流水线**：
   * 新增顶层 `desktop/`（`src-tauri`），直接复用现有 `web/dist` 前端构建产物，无需重写一行 React UI。
   * CI（GitHub Actions `macos-latest` / `windows-latest` / `ubuntu-latest`）拉取对应平台的 **`python-build-standalone`（Python 3.13 精简版）**，预装纯核心依赖（去掉 `redis` 等可选包后体积非常轻巧），由 Tauri `externalBin` 托管生命周期：
     * 启动时：Rust 主进程分配本机空闲回环端口并生成一次性随机 `X-HA-Desktop-Token`，拉起 Python Sidecar（防止本机其他网页或恶意进程未授权调用本地端口）；
     * 关闭时：窗口点关闭默认最小化到**系统托盘**（满足《设计构想》第 8–9 页“24h 闹钟巡检、夜间睡眠整理、红灯原生系统弹窗提醒”）；退出应用时调用优雅停机钩子安全刷盘 SQLite WAL。
2. **标准系统用户目录隔离**：
   * 告别往程序安装目录写 `data/brain.db` 和 `.env`（macOS `/Applications` 与 Windows `Program Files` 均不可写）：
     * **应用数据与大脑记忆库**：默认存于系统标准 AppData 目录（如 macOS `~/Library/Application Support/HumanAgent/brain.db`、Windows `%APPDATA%\HumanAgent\brain.db`）；
     * **配置与密钥管理**：在前端右上角增加**「设置面板（模型网关 / API Key / 本地 Ollama 一键连接 / 工作区文件夹选择器 / 局域网协作开关）」**，API Key 优先存入操作系统原生安全凭据库（macOS Keychain / Windows Credential Manager / Linux Secret Service），不再明文落盘 `.env`。

---

## 5. 分阶段平滑迁移路线图（建议按 4 个里程碑推进）

| 阶段 | 里程碑目标 | 关键交付物与验收标志 | 对现有功能影响 |
| :--- | :--- | :--- | :--- |
| **Phase 1**<br>去外部 CLI 强依赖 & 免系统 Git | 内置手脚顶上主力，普通文件夹可用隔离审批 | 1. 强化内置 `code_hands` ACI 工具集（`apply_patch` + 内置 `rg`）并接入 `CerebellumOrchestrator`；<br>2. `WorktreeManager` 接入 `pygit2` / CoW 快照，无需宿主安装 `git`；<br>3. 外部 CLI 收敛为可选 ACP 扩展。 | 卸载本机 `codex/claude/opencode/git` 后，单专员与多专员并行改代码、Diff 审批合并 100% 跑通。 |
| **Phase 2**<br>去 Docker 化 | 三端免容器安全沙箱落地 | 1. 抽出 `CommandSandboxPort`；<br>2. 落地 macOS `Seatbelt` + Linux `Landlock` + Windows `JobObject/RestrictedToken` 原生沙箱与 `Monty` 脚本沙箱；<br>3. `docker.py` 转为可选服务端后端。 | 关闭/卸载本机 Docker 后，`代码专员` 跑脚本、跑单测验收、防越权读写宿主 `.ssh/.env` 全部通过。 |
| **Phase 3**<br>去 Redis 化 | 零配置局域网协作 + 轻量中继 | 1. 实现 `LanMdnsPeerTransport`（`zeroconf` + 签名 HTTP/WS）；<br>2. 实现可选 `WebSocketRelayTransport`（跨网房间码）；<br>3. `redis` 移出必装依赖。 | 两台未装 Redis 的电脑连同一 Wi-Fi 打开应用，自动互相发现、完成 `ask_peer` 审批协作与夜间人脉归档。 |
| **Phase 4**<br>Tauri v2 桌面打包 | 生成三端独立安装包 | 1. 建立 `src-tauri` 壳（托盘常驻、红灯系统通知、端口鉴权 Token、优雅停机）；<br>2. 前端新增图形化模型/Ollama/工作区向导与系统钥匙串存储；<br>3. GitHub Actions 产出签名 `.dmg` / `.msi` / `.AppImage`。 | 在全新纯净版 macOS / Windows 虚拟机（无 Python、无 Git、无 Docker、无 Redis）双击安装包即用。 |

---

## 6. 核心参考文献与开源项目索引

1. **沙箱与安全隔离**：
   * Anthropic Sandbox Runtime (`srt`): `github.com/anthropic-experimental/sandbox-runtime`
   * OpenAI Codex CLI Native Sandbox (`codex-rs` Seatbelt / Landlock / Windows Restricted Token): `github.com/openai/codex`
   * Pydantic Monty (Rust-based secure Python VM for AI Agents): `github.com/pydantic/monty`
   * *Sandlock: Unprivileged OS-Level Sandboxing for AI Agents* (arXiv 2025/2026)
   * *IsolateGPT: An Execution Isolation Architecture for LLM-Based Agentic Systems* (NDSS 2025)
2. **去中心化多智能体协作**：
   * *Internet of Agents: Weaving a Web of Heterogeneous Agents for Collaborative Intelligence* (ICLR / arXiv)
   * *DeLM: Decentralized Multi-Agent Systems with Shared Context* (arXiv 2026)
   * Linux Foundation / Google A2A Protocol: `a2a-protocol.org`
   * Agent Network Protocol (ANP): `github.com/agent-network-protocol/AgentNetworkProtocol`
   * Iroh (QUIC P2P Hole-Punching): `iroh.computer`
3. **内置编码 ACI 与标准扩展协议**：
   * *SWE-agent: Agent-Computer Interfaces Enable Automated Software Engineering* (Princeton, NeurIPS)
   * Agent Client Protocol (ACP by Zed & JetBrains): `agentclientprotocol.com`
   * Block Goose (Rust + Desktop Agent Architecture): `github.com/block/goose`
4. **桌面独立打包**：
   * Tauri v2 Sidecar & Updater: `v2.tauri.app`
   * Astral `python-build-standalone`: `github.com/astral-sh/python-build-standalone`
