# Agent Note: 独立桌面版的命令隔离

Status: implemented

## Problem

命令工具和编排验收都需要独立执行边界。原有实现只会启动 Docker。缺少 Docker 客户端时，普通 Python 计算和项目测试会一起失败。桌面版还需在关闭网络和隔离文件的条件下提供可核对的退出码。

## Decision

### 设计依据

- 2.0 图解第 1、4、5 页把执行放在独立专员的隔离环境，验收和审批以实际结果为依据。3.0 图解及 Phase 2 计划要求原生进程隔离和轻量计算隔离两条路径。 [独立桌面版图解](../../../../docs/Human_Agent_独立桌面版类脑设计图解.md) · [实施计划](../../../../docs/PLAN_桌面端独立分发架构实现计划.md)

### 入口与边界

- `ports.CommandSandboxPort` 接收工作区快照来源并返回 `contracts.CommandArtifact`。启动层把同一个路由注入 `run_workspace_command`、单专员验收和编排验收。命令先经原脊髓规则，沙箱启动、退出码和超时由程序记录。工作树验收复制固定版本。命令获准在副本写入时，副本中的文件随运行销毁。
- `HUMAN_AGENT_SANDBOX=auto|native|microvm|docker` 控制路由。默认 `auto` 为已经安装 Monty 的简写 `python3 -c` 计算选择微沙箱，为其他命令选择当前 OS 原生后端。显式版本、命令串和 Monty 不支持的模块走系统命令分支。Monty 安装为 `microvm` 可选依赖，仅挂载过滤后的工作区副本，限制时间和内存。服务端可切回 `docker` 读库和测试。隔离启动失败时返回可操作的环境提示和结构化回执。 [Monty 资源限额](https://pydantic.dev/docs/monty/concepts/resource-limits/)
- macOS 使用 Seatbelt 限制文件路径、系统调用信息范围和全部网络。系统允许命令单进程执行并阻止启动子进程，使命令受同一个墙钟时限和进程组清理管理。原生模式可执行普通 Python 单测。需要管道或创建子进程的测试可在启用旧隔离环境时切换到 `docker`。CPU 时间和单文件大小由 rlimit 限制，内存由进程组 RSS 监视。 [Chromium Seatbelt 设计](https://chromium.googlesource.com/chromium/src/+/master/sandbox/mac/)
- Linux 使用可信 Bubblewrap 和用户命名空间。应用以普通用户运行，隔离进程使用独立的网络、PID、IPC 和 UTS 命名空间，撤销 capabilities，禁用嵌套用户命名空间。工作区默认只读，临时文件系统限额为 32 MiB。启动探测会拒绝不支持所需命名空间的系统。 [Bubblewrap 上游](https://github.com/containers/bubblewrap)
- Windows 通过无网络能力的低权限 AppContainer 和 Job Object，校验令牌和任务归属后才恢复子进程。命令取得一次性工作区和临时目录权限，Job 限制内存、进程数、CPU 时间和关闭回收。工作区锁使用 Windows 区域锁，Unix 保持 flock。Windows 原生测试依赖实际 Windows 内核。

### 旧数据与失败恢复

- 旧工作树、审批和 SQLite 数据使用原有结构。Docker 路径保留旧回执字段和资源边界。原生模式启动失败、超时或验收退出码非零时，中止合并并保留任务回执。Mac 与 Windows 的临时目录位于宿主磁盘，当前没有与 Linux tmpfs 等价的目录总量配额。

## Alternatives considered

- Docker 已有 CPU、网络、内存和临时盘边界，适合作为服务器兼容模式。桌面默认使用系统能力，普通用户无需拉镜像。
- 在内置 CPython 中用源码词法筛查限制脚本入口，可以保留完整 Python 环境。独立模式采用 Monty 提供受限语言运行时和可核验的资源限制，复杂命令继续由 OS 执行。
- 让 Seatbelt 默认允许子进程可支持更多 Shell 管道。进程组清理无法管理脱离会话的进程，因此桌面默认命令使用单进程约束。

## Consequences

- 常见项目测试可在关闭 Docker 依赖的情况下运行并生成原审批所需的验收结果。Linux 安装包需提供可信 Bubblewrap，系统内核也需允许建立用户命名空间。
- Windows 现有证据包括非 Windows 主机的失败封闭测试、编译和 ABI 布局核对。Windows 核心隔离行为仍需在实际 Windows 上验证。

## Verification

- 常规全量单测运行 254 项，18 项按环境跳过。接入临时 Redis 7 与真实 Docker 后运行 254 项，249 项通过，跳过 4 项 Windows 和 1 项 Linux 专属测试。旧 SQLite 备份验证及 AST 门禁通过。前端构建通过，仍有现有 Vite 分包提示。
- 18846 端口使用空 PATH、真实 GLM 和 `HUMAN_AGENT_SANDBOX=native` 启动 macOS 工作台。检索和两个独立代码步骤产生联合 Diff，阶段验收实际运行 `python3 -m unittest -v test_values`，退出码为 0。刷新后批准写回，单专员拒绝后源文件保持原样。Seatbelt 定向测试覆盖秘密文件、文件写入、回环网络、CPU 循环超时和子进程拒绝。另以无副作用的子进程调用验证直接 `posix_spawn` 也被拒绝。
- Linux ARM64 临时环境使用 Bubblewrap 0.12.0 和 UID/GID 65534。Bubblewrap 和原生路由共 6 项实测通过，覆盖正常单测、宿主文件和环境变量不可见、临时写入、网络、超时及无有效 capabilities。外部开发验证容器提供了建立内层命名空间所需的环境，应用命令由 Bubblewrap 隔离。

## Addendum: 审批门控的临时只读外部路径挂载（2026-12-29）

### Problem

用户请求排查工作区外的本地项目（例如 `看一下这个项目：/Users/.../cea-code-graph,看看有没有bug`）时，文件工具与隔离命令快照固定绑定在服务启动时的单一 `workspace_dir`，专员执行 `ls` 直接被 Seatbelt 拒绝（`Operation not permitted`），并误把当前工作区快照当作目标项目空转多轮后仍报 `NEEDS_INPUT`。

### Decision（代码行为）

- **入口与边界**：在 `command_sandbox` 新增并公开导出 `ExternalReadTarget` 与 `resolve_external_read_target`（`external_root.py`）。从 `user_request` 与 `source_needed` 提取显式宿主机绝对/`~/` 路径（忽略 URL、API 路由与当前工作区内路径）；若存在多个互不包含的外部路径则返回 `ambiguous`。
- **确定性安全拦截**：在探测 `exists()` 之前，同时对逻辑路径与 `resolve()` 真实路径校验：硬拒绝根目录、用户主目录、顶层容器目录、系统目录（含 `~/Library`；不误杀 macOS `/var/folders` 与 `/tmp`）、敏感名（`.ssh/.aws/.env/brain.db/memory.db/shadow.db` 等）、当前工作区祖先及与 `protected_paths` 重叠的路径。`WorkspaceFiles` 新增可选 `allowed_files` 白名单用于外部单文件最小权限访问；Seatbelt `deny` 正则同步补齐 `memory.db` 与 `shadow.db`。
- **人工单次审批**：`SpinalGuard.check_or_hold` 新增 `rule="external_directory_read"`，不纳入 `WORKSPACE_AUTO_RULES` 或 `SESSION_GRANTABLE_RULES`，在 `ON_REQUEST` 与 `WORKSPACE_AUTO` 下均挂起等待人工逐次确认；独立验证眼（`judge_adapter.py`）对该规则保持失败封闭。
- **失败行为与运行时挂载**：
  - `LangGraphSubAgentRuntime` / `CliSubAgentRuntime` 对 `forbidden`、`missing`、`ambiguous` 及拒绝审批均在调用模型前立即返回；
  - 获批后仅本次任务以只读方式将 `workspace` 映射到外部目标（`writable=False`、`write_roots=()`、`read_only=True`、`expected_result="inspect"`、隐藏写工具、不设 `force_read_only=True` 以保留只读断网命令快照排查），并在提示词明确 `.` 已指向该外部路径；
  - `BuiltinCodeRuntime` 明确拒绝跨工作区 `code_change` / `require_isolated_write` 写请求，不创建工作区 worktree；
  - `_TaskProgress` 支持外部目录 `source_needed` 校验，允许自动确认并引用外部仓库的 `README.md` 等实际读取的非空文件。
- **旧数据迁移**：零 SQLite Schema 变更，无旧数据迁移。

### Verification（实测证据与设计目标区分）

- **设计目标**：支持跨工作区排查项目时既保持安全最小权限，又避免专员误读当前工作区空转。
- **单测验证**：见 `tests/test_external_read_sandbox.py`（覆盖路径提取、硬拒绝、单文件白名单、审批规则、LangGraph/BuiltinCode/CLI/Judge 行为）及既有 AST 门禁。
- **环境边界**：当前执行环境内 macOS `sandbox-exec` 不可嵌套（`sandbox_apply: Operation not permitted`），Seatbelt 实机命令快照测试需在宿主机终端复验；外部真实目录排查仍需在启用服务的真实工作台完成端到端人工审批验证。

## Addendum: Phase A + B + C 多挂载契约、受控 fork 沙箱与会话级工作区解耦（2026-12-29）

### 入口与责任边界

- **契约与端口**：`contracts/sandbox_models.py` 定义 `MountSpec` 与 `ExecutionScope`；`OrganTicket.execution_scope` 与 `ChatSession.workspace_root` 为可选字段（默认 `None`/`""`）；`ports/workspace_scope.py` 定义 `WorkspaceScopeResolverPort` 与 `ScopeResolution`；`ports/worktree.py` 新增 `WorktreeRegistryPort`；`CommandSandboxPort.execute` 与 `SubAgentRuntime.run_task` 均接受可选 `mounts` / `execution_scope`。
- **范围解析与会话授权**：`command_sandbox/scope_resolver.py`（`WorkspaceScopeResolver`）统一负责校验会话绑定目录、解析外部只读/隔离修改目标、支持双仓只读对比多挂载以及“读外部 + 写 `artifacts`”。`core/supervisor/workspace_scope.py` 管理会话级路径授权（`rw:<path>` 蕴含 `ro:<path>`）与同会话追问继承。`SpinalGuard` 对 `external_directory_read` 与 `external_directory_write` 均强制挂起且不加入 `WORKSPACE_AUTO_RULES` / `SESSION_GRANTABLE_RULES`；`judge_adapter.py` 对两条规则均失败封闭。
- **跨项目隔离修改**：`adapters/subagent_runtime/worktree_registry.py`（`WorktreeRegistry`）按目标项目缓存 `WorktreeManagerPort`。`BuiltinCodeRuntime` 与 `CliSubAgentRuntime` 消费 `execution_scope` 后，可在获批的外部项目创建隔离 worktree、验收并走 Diff 合并审批；运行中的 Human Agent 自身源码仍受 `app_root` 保护。
- **沙箱内核升级**：
  - `toolset.py` 支持 `@mount/<alias>/...` 与挂载绝对路径访问，并在 `list_workspace_dir(".")` 显示挂载点；只读挂载强制 `write_roots=()`。
  - `native_os.py` 将 macOS Seatbelt `(deny process-fork)` 升级为 `(allow process-fork)`，并增加 `_kill_process_tree` 递归清理（`ppid` + `pgid`）防止 `setsid` 残留；只读且无单文件白名单时零拷贝直挂 `workspace.root`（同时将 `_private_paths` 加入 `deny`）；自动只读探测目标项目 `.venv` / `venv`。
  - `linux_native.py` 与 `docker.py` 同步支持 `mounts`；`backend.py` 的 `SandboxRouter("auto")` 在原生沙箱不可用或嵌套 `sandbox_apply` 拒绝时可自动回退至已就绪的 Docker 只读容器（带 30s 探测缓存）。
- **Agent Home 与会话切换**：`bootstrap/paths.py` 新增 `resolve_agent_home`（`HUMAN_AGENT_HOME` / `run.py --agent-home`），可将数据库、记忆、日志与产物与项目目录彻底解耦；`bootstrap/sandbox_wiring.py` 收口沙箱与编排装配（降低 `bootstrap/app.py` 行数）。`SQLiteConversationStore` 幂等迁移 `workspace_sessions.workspace_root`；`PATCH /api/sessions/{id}` 校验并持久化，`GET /api/workspace/files` 支持 `session_id`；前端 `Composer.tsx` 提供会话工作目录切换浮层。

### 旧数据迁移与失败行为

- 旧 `brain.db` 通过幂等 `ALTER TABLE workspace_sessions ADD COLUMN workspace_root TEXT NOT NULL DEFAULT ''` 无损迁移。
- 禁用/不存在/越界路径在调用模型前立即返回；外部路径写入默认只读或需经 `external_directory_write` 审批 + worktree + Diff 合并三重门禁。

### Verification（实测证据与设计目标区分）

- **单测与门禁**：`tests/test_external_read_sandbox.py` 覆盖路径提取、双仓多挂载、`rw/ro` 会话授权、WorktreeRegistry 外部项目隔离合并、toolset `@mount/`、Seatbelt profile/venv 探测、嵌套失败回退 Docker、Agent Home 与 SQLite 旧库迁移；AST 架构门禁全部通过（`app.py` 等热点文件均在行数预算内）。
- **前端构建**：`cd web && npm run build`（`tsc -b && vite build`）通过。
- **待宿主机复验**：非嵌套 macOS 终端实跑 `tests/test_native_sandbox.py`（验证受控 `fork`、管道、进程树清理、零拷贝直挂）；启用服务后在工作台验证会话切目录、跨项目只读追问继承及隔离修改 Diff 合并。
