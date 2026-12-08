# Human Agent 独立桌面分发架构——分阶段实现计划（Agent 执行交接版）

> **给接手 Agent 的开场指令**：
> 「请先完整阅读 `AGENTS.md`、`docs/SPEC_桌面端独立分发架构_去Docker去Redis与内置手脚迁移方案.md` 与 `docs/Human_Agent_独立桌面版类脑设计图解.md`（或根目录 `Human Agent 类脑设计图解 3.0（独立躯体与桌面分发版）.pdf`），严格遵循 `Ports & Adapters` 依赖方向与 AST 架构门禁，按 Phase 1 → Phase 4 顺序分阶段实现，每完成一个 Phase 必须通过对应门禁与端到端实测后再推进下一阶段。」

---

## 0. 全局约束与不可踩红线

1. **核心层零改动原则（AST 门禁 `tests/test_architecture_guardrails.py`）**：
   * `human_agent/core/` 严禁导入 `sqlite3`、`openai`、`urllib`、`http`、`redis`、`docker` 或 `human_agent.{adapters,organs,channels,dashboard,bootstrap}`。
   * 跨子包导入必须通过对应子包的 `__init__.py` 公开出口，严禁绕过 `__init__.py` 直接导入私有叶模块（新增叶模块时同步检查 `private_leaf_modules` 列表）。
2. **契约与端口先行**：
   * 新增抽象接口统一落在 `human_agent/ports/`，数据结构统一落在 `human_agent/contracts/`，实现放在 `human_agent/adapters/` 或 `human_agent/organs/`，装配逻辑放在 `human_agent/bootstrap/app.py`。
3. **安全与审批不可降级（`AGENTS.md`）**：
   * 权限、审批结论（绿/黄/红灯）、客观验收证据与记忆权重必须由程序根据结构化状态决定，不能信任模型自述。
   * 禁止读取或外泄 `.env`、`~/.ssh`、`~/.aws`、系统钥匙串及 `brain.db` 本身；`ASK_PEER` 发往共享协作空间的载荷仍须遵循受控类别与回执规范，且发送前走 `SpinalGuard` 审批。
4. **旧数据与双端兼容**：
   * 禁止删除或污染仓库现有的 `data/brain.db`；涉及数据库或工作区验证时，一律复制到 `/tmp/` 或独立临时目录测试。
   * 每个 Phase 保留可回退开关（环境变量显式切回旧适配器），确保主干始终可运行、可测。
5. **基础验证命令**：
   * 单测与架构门禁：`env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`
   * 前端构建（触及 `web/` 时）：`npm --prefix web run build`

---

## 1. Phase 1：内置 ACI 手脚升级 + 免系统 Git 快照引擎（去外部 CLI 强依赖）

### 1.1 目标
在完全不安装 `codex`、`claude`、`opencode` 与系统 `git` 命令的电脑上，内置 `organ_search_eyes` 与 `organ_code_hands` 能够独立承担单专员改代码、多专员并行修改（`CerebellumOrchestrator`）、普通非 Git 文件夹隔离快照、Diff 预览与人工审批合并。

### 1.2 涉及文件与改造清单

| 步骤 | 文件路径 | 改造要点 |
| :--- | :--- | :--- |
| **1.1** | `human_agent/adapters/subagent_runtime/builtin_tools/toolset.py` | 1. **内置 `ripgrep` 优先**：查找随包二进制或 PATH 中的 `rg`，保留纯 Python 正则回退，升级 `rg_search` 支持文件类型过滤与行上下文。<br>2. **新增结构化 `apply_patch` 工具**：支持精准上下文块替换（精确匹配 old_block → new_block，支持多 hunk 与新建/删除文件），拒绝整文件盲覆盖；写入后对 `.py` / `.json` / `.ts` 等做轻量语法预检并即时返回校验结果。<br>3. **新增 `view_file_outline` 工具**：快速提取函数/类/标题行号索引，减少专员反复读全文件。 |
| **1.2** | `human_agent/organs/code_hands/SKILL.md`<br>`human_agent/organs/code_hands/organ.py`<br>`human_agent/organs/search_eyes/SKILL.md` | 更新 `code_hands` 技能提示词，引导优先使用 `view_file_outline` + `read_file_slice` + `apply_patch` + `run_workspace_command` 完成局部修改与自测验证，输出客观变更文件与命令退出码。 |
| **1.3** | `human_agent/ports/worktree.py`<br>`human_agent/adapters/subagent_runtime/worktree.py`<br>新增 `human_agent/adapters/subagent_runtime/snapshot_worktree.py` | 1. 保持 `WorktreeManagerPort` 现有方法签名不变（`is_git_repo`, `create_worktree`, `inspect_changes`, `summarize`, `diff`, `snapshot_commit`, `merge_branches_into_integration`, `integrate_branch`, `merge_to_main`, `cleanup_worktree`）。<br>2. 抽离/升级实现为**双引擎**（可通过 `HUMAN_AGENT_WORKTREE_BACKEND=auto\|git\|snapshot` 切换，默认 `auto`）：<br>   - 若当前是 Git 仓库且宿主机有 `git`（或未来引入 `pygit2`/`dulwich`）：走 Git worktree 引擎；<br>   - 若当前是普通文件夹或宿主机无 `git`：走 `SnapshotWorktreeManager`——创建工作区隔离副本（macOS 优先 APFS CoW / 硬链接，跨平台回退过滤忽略目录的增量复制），用本地文件哈希清单替代 commit SHA，用 `difflib.unified_diff` 生成标准 unified diff，用三方/冲突检测实现 `merge_branches_into_integration` 与 `merge_to_main` 写回。 |
| **1.4** | `human_agent/bootstrap/app.py` | 1. 解除小脑编排仅认外部 CLI 的限制：`plan_organs` 默认包含 `{"organ_search_eyes", "organ_code_hands"}`，外部 CLI（`organ_codex` / `organ_claude_code` / `organ_opencode`）仅在检测到可用时追加。<br>2. 将外部 CLI 适配收口为可选扩展开关（`HUMAN_AGENT_ENABLE_CLI_ORGANS`，在桌面模式默认关闭，开发者模式默认保持兼容）。 |
| **1.5** | `human_agent/adapters/subagent_runtime/acp_client/`（可选扩展预留）<br>`human_agent/organs/cli_hands/` | 设计统一的 `ACPOrganAdapter`（基于 JSON-RPC 2.0 over stdio）骨架与注册入口，便于后续外部编码 Agent 通过标准协议接入而非私有 JSONL 解析。 |

### 1.3 验收标准（Phase 1 DoD）
1. **单测通过**：新增 `tests/test_builtin_aci_tools.py`（覆盖 `apply_patch` 精确替换/冲突拒绝/语法预检、`view_file_outline`）与 `tests/test_snapshot_worktree.py`（覆盖非 Git 普通目录创建快照、双任务并发隔离修改、冲突检测、审批合并与拒绝清理），全量单测绿灯。
2. **无外部 CLI & 无系统 Git 实测**：在临时非 Git 文件夹中，以 `PATH` 屏蔽 `git`/`codex`/`claude`/`opencode` 的环境运行真实模型，完成「总管派发小脑多步任务（检索 → 编码修改 → 命令验收 → 用户审批合并）」，验证主目录在审批前零污染、审批后准确落盘。

---

## 2. Phase 2：双层 OS 原生沙箱与语言级微沙箱（去 Docker 化）

### 2.1 目标
在关闭或未安装 Docker 的 Mac / Linux / Windows 上，`run_workspace_command` 与 `verify_worktree` 依然具备等价的「默认断网、只读或受限工作树写入、敏感路径阻断、超时与资源上限」安全边界，并加速纯 Python 数据/脚本执行。

### 2.2 涉及文件与改造清单

| 步骤 | 文件路径 | 改造要点 |
| :--- | :--- | :--- |
| **2.1** | 新增 `human_agent/ports/command_sandbox.py`<br>`human_agent/ports/__init__.py` | 定义 `CommandSandboxPort` 协议（`is_available() -> tuple[bool, str]`、`execute(workspace: WorkspaceFiles, command: str, *, allow_write: bool = False, timeout_s: int = 15) -> tuple[str, CommandArtifact]`）并导出。 |
| **2.2** | `human_agent/adapters/subagent_runtime/command_sandbox/docker.py`<br>新增 `native_os.py`<br>新增 `micro_vm.py`<br>新增 `backend.py`（统一路由） | 1. **重构 `docker.py`**：封装为 `DockerSandboxBackend`，仅作为服务端可选后端。<br>2. **实现 `NativeOsSandboxBackend`（`native_os.py`）**：<br>   - **macOS**：复用并扩展 `cli_runner/sandbox.py` 的 `/usr/bin/sandbox-exec` Seatbelt 经验，生成最小权限 `.sb` profile（默认 `(deny network*)`，仅放行快照目录读/按需写、系统只读运行库，显式拒绝 `.env` / `.ssh` / `.aws` / `Keychains`）。<br>   - **Linux**：优先检测 `bwrap`（Bubblewrap）或 Python 调用 `landlock` + `prctl(NO_NEW_PRIVS)` + `rlimit` + 网络隔离（unshare `--net` 若无特权可用则结合策略提示）。<br>   - **Windows**：使用 `ctypes` / `pywin32` 调用 Win32 `Job Objects`（`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` + 内存/进程数上限）+ `Restricted Tokens` 限制工作目录访问与子进程逃逸。<br>3. **实现 `MicroVmSandboxBackend`（`micro_vm.py`）**：接入 `pydantic-monty`（若可选依赖已装）或受限内嵌 Python 隔离执行器，作为纯计算/数据处理脚本（如 `python -c ...`、CSV/JSON 处理）的毫秒级首选沙箱。<br>4. **统一路由 `SandboxRouter`（`backend.py`）**：按 `HUMAN_AGENT_SANDBOX=auto\|native\|microvm\|docker` 选择后端；在原生/容器均不可用时返回可操作的明确错误（符合 `AGENTS.md`：“隔离不可用时给出可操作的错误”），绝不静默裸跑 `shell=True`。 |
| **2.3** | `human_agent/adapters/subagent_runtime/builtin_tools/toolset.py`<br>`human_agent/bootstrap/app.py` | 将 `execute_workspace_command` 统一经由 `SandboxRouter` 注入，`verify_worktree` 与专员工具共用同一沙箱策略。 |
| **2.4** | `pyproject.toml` | 将 `pydantic-monty`（如可用）或相关轻量包加入依赖/可选依赖评估，保留纯标准库 + OS 原生原语兜底路径。 |

### 2.3 验收标准（Phase 2 DoD）
1. **安全边界单测（`tests/test_native_sandbox.py`）**：
   * 尝试在沙箱内执行 `cat ~/.ssh/id_rsa`、`cat .env`、`curl https://example.com`、往快照外 `/tmp` 写越权文件、无限 fork / 超时死循环——全部被阻断并返回结构化拒绝或超时产物。
   * 尝试执行正常的 `python -m unittest` / 数据处理脚本——在快照内正常通过并捕获退出码与输出。
2. **去 Docker 实测**：在未启动 Docker Desktop 的环境下，运行 `organ_code_hands` 修改代码并触发 `verify_worktree` 验收，全程无 `docker` 调用且测试通过。

---

## 3. Phase 3：零配置局域网 mDNS + 轻量 E2EE WebSocket 房间中继（去 Redis 化）

### 3.1 目标
普通用户无需部署或配置 Redis，打开软件在同一 Wi-Fi 下即可自动发现同事的 Human Agent 并进行受控脉搏广播与 `ask_peer` 审批协作；跨公网时可选填写 6 位房间码接入轻量无状态 WebSocket 中继；所有同伴战绩与人脉档案仍归档到本地 `brain.db`。

### 3.2 涉及文件与改造清单

| 步骤 | 文件路径 | 改造要点 |
| :--- | :--- | :--- |
| **3.1** | `human_agent/adapters/peer_space/settings.py`<br>`human_agent/adapters/peer_space/__init__.py` | 扩展 `PeerSpaceSettings`：新增 `mode: Literal["disabled", "lan", "relay", "redis"]`、`room_code`、`relay_url`、`identity_key_path`（默认自动生成并持久化本地 Ed25519/X25519 密钥对用于签名与端到端加密）。 |
| **3.2** | `human_agent/adapters/peer_space/transport.py`<br>新增 `lan_mdns.py`<br>新增 `ws_relay.py`<br>新增 `redis_transport.py` | 1. 从现有 `transport.py` 抽离 `PeerTransport` 协议（`start`, `wait_until_connected`, `close`, `peers`, `known_peers`, `observations`, `status`, `publish_observation`, `delegate`），将原有 Redis 实现移至 `redis_transport.py`。<br>2. **实现 `LanMdnsPeerTransport`（`lan_mdns.py`）**：<br>   - 使用 `zeroconf` 注册 `_human-agent._tcp.local.` 服务，TXT 记录仅携带受控元信息（`instance_id`, `display_name`, `capabilities`, `pub_key_fpr`）。<br>   - 内置轻量 aiohttp/Starlette/asyncio HTTP+WebSocket 监听端口接收同局域网签名脉冲与 `ask_peer` 工单；发送前验证目标公钥签名，本地 SQLite 持久化未送达回执以便断线重连恢复。<br>3. **实现 `WsRelayPeerTransport`（`ws_relay.py`）**：<br>   - 连接轻量无状态 WebSocket 房间中继，信封载荷使用双方协商公钥端到端加密（E2EE），中继只按 `room_hash` 路由转发密文、不落盘任何用户对话。 |
| **3.3** | 新增 `scripts/peer_relay_server.py`（独立极简中继参考服务端） | 提供一份 <300 行的无状态 Python WebSocket Room Relay 参考实现与启动说明，供团队自托管跨网房间协作。 |
| **3.4** | `human_agent/adapters/collaboration/service.py`<br>`pyproject.toml` | `WorkspacePeerService` 根据 `PeerSpaceSettings.mode` 自动装配对应 `PeerTransport`；`pyproject.toml` 将 `redis` 从 `dependencies` 移入 `[project.optional-dependencies].redis`，新增 `zeroconf` 与 `cryptography`（或 `pynacl`）到核心依赖。 |

### 3.3 验收标准（Phase 3 DoD）
1. **双工作区无 Redis 实测（遵循 `AGENTS.md` 规范）**：
   * 在不启动 Redis 的前提下，在同一台机器启动两个独立临时工作区实例（`lan` 模式、不同端口与独立 `brain.db`）：
     1. 验证 mDNS 自动互相发现（侧边栏可见彼此受控档案）；
     2. 验证 `ask_peer` 触发 `SpinalGuard` 红/黄灯审批：拒绝后对端无任何投递、批准后结果准确回传原任务；
     3. 验证脉冲事件仅含受控类别与回执，不泄露隐私内容；
     4. 验证夜间归档将同伴互动存入各自 `brain.db`。
2. **兼容性检查**：若显式配置 `redis` 模式且安装可选依赖，原有 Redis Streams 协作逻辑仍可正常工作。

---

## 4. Phase 4：Tauri v2 单文件桌面壳 + 系统目录/钥匙串标准化

### 4.1 目标
将现有 `web/` 前端与精简后的 Python Sidecar 打包为 macOS `.dmg`、Windows `.msi`、Linux `.AppImage`，做到双击安装、首次启动 30 秒图形化配置模型/工作区、系统托盘 24h 守护与红灯原生系统弹窗提醒。

### 4.2 涉及文件与改造清单

| 步骤 | 文件路径 | 改造要点 |
| :--- | :--- | :--- |
| **4.1** | `human_agent/bootstrap/env_loader.py`<br>`human_agent/bootstrap/paths.py`（新增） | 1. **标准系统用户目录**：在桌面模式（`HUMAN_AGENT_DESKTOP=1`）下，默认将 `brain.db`、日志、产物与密钥存储定位到 OS 标准用户数据目录（macOS `~/Library/Application Support/HumanAgent`、Windows `%APPDATA%\HumanAgent`、Linux `~/.local/share/HumanAgent`），绝不写入安装目录。<br>2. **本地回环鉴权**：支持读取 `HUMAN_AGENT_SERVER_PORT`（随机可用端口）与 `HUMAN_AGENT_AUTH_TOKEN`，所有 `/api/*` 与 SSE/WS 请求校验 `X-HA-Desktop-Token`（开发模式无此环境变量时保持现有免 Token 本地行为）。<br>3. **优雅停机钩子**：收到 `SIGTERM` / `/api/system/shutdown` 时安全停止 APScheduler、关闭 PeerTransport 并执行 SQLite `PRAGMA wal_checkpoint(TRUNCATE)`。 |
| **4.2** | `human_agent/dashboard/api/server.py`<br>`web/src/` | 1. 新增后端配置接口：`GET/POST /api/settings/runtime`（读取/保存模型网关 Base URL、Model 名称、默认工作区路径、沙箱模式、局域网协作开关；API Key 通过 `keyring` 写入系统钥匙串，接口返回脱敏掩码）。<br>2. **前端首次启动向导 & 设置弹窗**：支持一键填入云端 API 或本地 **Ollama**（`http://127.0.0.1:11434/v1`）、图形化目录选择器与系统通知授权。 |
| **4.3** | 新增 `desktop/`（Tauri v2 工程：`package.json`, `src-tauri/Cargo.toml`, `src-tauri/src/main.rs`, `src-tauri/tauri.conf.json`） | 1. 复用 `../web/dist` 作为前端资源。<br>2. Rust 主进程职责：分配空闲回环端口、生成一次性随机 `X-HA-Desktop-Token`、拉起打包后的 Python Sidecar（`externalBin`）、健康检查轮询就绪后再显示主窗口。<br>3. **系统托盘与原生通知**：关闭窗口默认隐藏到系统托盘（保留 24h 巡检与夜间睡眠）；监听后端红灯审批事件弹出 OS 原生通知，点击通知唤起主窗口并直达审批卡片。 |
| **4.4** | 新增 `.github/workflows/build-desktop.yml` | 配置三端构建矩阵（`macos-latest` / `windows-latest` / `ubuntu-latest`）：拉取 `python-build-standalone` + 核心 wheel + 对应平台 `rg` 单文件二进制 → 构建 `web/dist` → `cargo tauri build` 输出 `.dmg` / `.msi` / `.AppImage`。 |

### 4.3 验收标准（Phase 4 DoD）
1. **桌面打包构建成功**：在本地目标平台完成 `npm --prefix web run build` 与 `cargo tauri build`（或 dev 模式完整联调），产出可独立启动的应用包。
2. **纯净环境冒烟测试**：在**无 Python、无 Git、无 Docker、无 Redis、无外部 CLI** 的全新用户账户或虚拟机下，双击运行安装包：
   * 完成首次引导向导（配置模型 API Key + 选择桌面普通文件夹作为工作区）；
   * 验证 `brain.db` 落盘在标准 AppData 目录、API Key 存入系统钥匙串（不生成明文 `.env`）；
   * 完整跑通：聊天 → 专员检索/写文件 → 沙箱命令验收 → 红灯触发系统通知 → 审批写入 → 关闭窗口最小化到托盘 → 退出应用后 SQLite WAL 完整刷盘。

---

## 5. 架构决策笔记同步要求

每完成一个 Phase 并通过全部实测后，接手 Agent 需按 `AGENTS.md` 与 `write-notes-like-deepseek` 规范，同步更新 `.agents/notes/implemented/architecture/` 下对应架构笔记（写清入口、责任边界、降级回退开关、旧库迁移兼容性与实测证据，区分设计目标与已验证行为），并运行笔记校验脚本。
