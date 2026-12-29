# SPEC：前端工作台体验与 Agent 可观测性升级方案

> **文档状态**：草案（待评审）  
> **适用范围**：`web/`（React + TypeScript 工作台）、`human_agent/dashboard/`（HTTP + SSE 投影层）、`human_agent/contracts/`、`human_agent/ports/`、`human_agent/core/`、`human_agent/adapters/storage/`  
> **设计依据**：《Human Agent 类脑设计图解 2.0（神经元大脑与躯体版）.pdf》第 1–5 页（总管/专员分工、学习依据、审批与汇报时序）、《Human Agent 类脑设计图解 3.0（独立躯体与桌面分发版）.pdf》，以及 `AGENTS.md` 中“交互沿用常规 Agent，图谱和内部术语放在运行详情”的原则。

---

## 1. 背景与现状差距

### 1.1 代码已具备的能力（现状基线）

经过核对 `web/src/` 与 `human_agent/dashboard/api/server.py`，当前前端工作台已经具备以下差异化基础：

- **三栏工作台骨架**：左侧导航与历史会话列表（`Sidebar.tsx`）、中间对话流与输入框（`ChatWorkspace.tsx`、`TurnItem.tsx`、`Composer.tsx`）、右侧可拖拽运行详情面板（`RightInspector.tsx`，含「专员实况 / 协作看板 / 本轮记忆」三个 Tab）。
- **类脑与多专员特色视图**：神经元与突触图谱（`NeuronsPage.tsx`）、专员管理与动态专员编辑（`OrgansPage.tsx`）、本体感觉板 DAG 与 Scope 防撞分区（`ProprioceptionPanel.tsx`、`CerebellumDagCanvas.tsx`）、免打扰暂存与记忆整理（`Sidebar.tsx`）。
- **产物与基础审批**：`ArtifactGallery.tsx` 支持图片、沙箱 HTML、Markdown、纯文本与 `.patch` 预览；`TurnItem.tsx` 支持待确认卡片与工作树合并确认。

### 1.2 对比主流 Agent 前端的核心差距

以 **Claude Code、Codex、Cursor、OpenHands、Cline、LobeChat / Open WebUI** 为参照，当前工作台作为一个日常高频使用的 Agent 界面，存在以下可复现的差距：

| 维度 | 当前代码行为 | 行业标杆常规能力 | 用户体感问题 |
| :--- | :--- | :--- | :--- |
| **控制与止损** | `Composer.tsx` 无停止/取消按钮；`server.py` 无任务取消接口；`TurnItem.tsx` 无重试或回滚 | 随时中断生成/后台任务、失败重试、检查点回滚 | 专员跑偏或耗时过长时无法刹车，只能干等或重启服务 |
| **审批与 Diff 审查** | `ApprovalGateCard` 通过前端正则硬解析中文纯文本（`parseMergeInstruction`）；拒绝只能点“取消”；`.patch` 预览是无行号/无文件折叠的 `<pre>` | 结构化审批载荷、拒绝时附带修改意见打回重做、本次/本会话授权粒度、按文件折叠与行号高亮的 Diff 审查器 | 改动超百行难以审阅；拒绝后还要手动再发消息解释原因；文案微调即破坏解析 |
| **上下文与多模态输入** | `Composer.tsx` 仅支持纯文本输入，无附件/截图、无 `@` 引用、无 `/` 命令补全、模型名静态不可切 | `@file` / `@folder` / `@organ` 引用、粘贴/拖拽图片与文件、`/` 快捷命令、就地切换模型与权限模式 | 排障截图无法直接贴入；指向特定文件或专员只能手敲完整路径 |
| **运行环境与资源可见性** | 非桌面端看不到工作区路径；主界面无 Git 分支、沙箱模式、Token/费用、上下文水位、单步耗时 | 顶栏/底栏常驻工作区、Git 分支、隔离模式、上下文占用率、Token 与耗时统计 | 不知道 Agent 正在哪个目录/分支干活，也不知道上下文和开销水位 |
| **过程透明度** | 总管回复前仅显示 `正在思考…`；`SpecialistLivePane` 时间线仅展示 `title + detail` 两行文本；`CodeBlock` 无语法高亮 | 可折叠 Thinking 块、对话流内联最近 2–3 条工具步骤、可展开的命令原文/退出码/stdout/stderr、代码语法高亮 | 报错时看不到具体命令与输出；必须反复开关右侧栏才能跟踪进展 |
| **会话与记忆闭环** | `Sidebar.tsx` 仅支持新建和切换会话；`CommandPalette.tsx` 不能搜历史消息；Web 端无设置入口；记忆反馈需手打“记住：...” | 会话重命名/删除/置顶、历史消息全文搜索、消息级正负反馈快捷按钮 | 历史会话多了难以检索整理；类脑学习能力入口隐蔽 |

---

## 2. 设计目标与非目标

### 2.1 设计目标

1. **常规 Agent 体验达标**：补齐“随时刹车、结构化审批与 Diff 审查、多模态与 `@` 上下文输入、代码高亮、环境与资源状态可见、会话全生命周期管理”六大基础能力。
2. **类脑优势无缝融入**：不向主聊天区泄露内部图谱术语；把“点赞记住偏好 / 点踩纠正降权”做成轻量级消息操作，直接驱动既有突触可塑性闭环。
3. **架构与数据严格兼容**：
   - 保持 Ports & Adapters 依赖方向：新增契约只落在 `contracts/` 与 `ports/`，执行与存储变化落在 `core/` 与 `adapters/`，`dashboard/api/` 仅做只读投影与标准命令投递。
   - 复用现有 SQLite FTS5（`cjk_fts_tokens`）、`NerveBus` 事件流、`asyncio.Task` 取消原语和已有前端依赖（Radix UI、Zustand、Streamdown、cmdk），严格控制新增第三方包。
   - 保持对旧 `data/workspace.db` 和 `data/brain.db` 的向后兼容，旧记录无损加载。

### 2.2 非目标（本次不做）

- 不引入外部浏览器 PTY / 完整 VS Code IDE 编辑器（代码编辑仍交给专员与用户本地 IDE，前端提供“在 IDE / Finder 中打开”即可）。
- 不重做 `NeuronsPage` 图谱渲染引擎或 `CerebellumDagCanvas` 编排画布，仅做必要的入口联动。
- 不改变总管与专员的底层安全策略：权限判定、审批门禁、验收证据和记忆权重仍由后端程序根据结构化状态决定，前端仅负责呈现与传递用户意图。

---

## 3. 总体信息架构与交互分层

保持现有三栏壳层不变，仅重构**信息密度分布**与**核心交互入口**：

```
┌─────────────────────────────────────────────────────────────────────────────┐
│ TopBar: [Sidebar] [会话标题(可编辑)] [待确认/运行中胶囊]  [工作区·分支·沙箱] [⌘K] [设置] [主题] [运行详情] │
├──────────────┬──────────────────────────────────────────┬───────────────────┤
│ Sidebar      │ ChatWorkspace                            │ RightInspector    │
│ - 新建对话    │  ┌─ TurnItem ─────────────────────────┐ │ [专员实况|看板|记忆]│
│ - 对话/图谱/  │  │ 用户消息 (+附件芯片)                │ │                   │
│   专员管理    │  │ [折叠] 总管思考 / 命中偏好胶囊       │ │ - 任务/步骤切换    │
│ - 历史会话    │  │ 总管回复 (语法高亮 + 复制/重试/反馈) │ │ - 取消当前任务按钮 │
│   (搜索/置顶/ │  │ 专员内联卡片 (最近2-3条工具+耗时+取消)│ │ - 可展开工具调用   │
│    重命名/删) │  │ 结构化审批卡 (文件级Diff+理由打回)   │ │   (命令/退出码/日志)│
│ - 在线同伴    │  └────────────────────────────────────┘ │ - 产物列表(+打开)  │
│ - 专员状态    │                                          │                   │
│ - 服务状态    │  [多任务并行状态条 (运行中 N · 待确认 M)] │                   │
│   免打扰/整理 │  ┌─ Composer ─────────────────────────┐ │                   │
│              │  │ 附件预览条 / @引用与 /命令浮层       │ │                   │
│              │  │ 输入框 (支持粘贴图片/拖拽文件)       │ │                   │
│              │  │ [模型·模式] [上下文/Token水位] [停止/发送]│                 │
│              │  └────────────────────────────────────┘ │                   │
└──────────────┴──────────────────────────────────────────┴───────────────────┘
```

**分层原则**：
- **主对话区**：只放用户看得懂的常规 Agent 信息（回复、附件、内联最近 2–3 条工具步骤、审批卡、产物入口、轻量反馈按钮）。
- **右侧运行详情**：放深度可观测信息（完整工具调用参数与终端输出、协作看板、本轮记忆与权重变更、Token/延迟明细）。
- **全局状态条**：工作区目录、Git 分支、隔离模式、并行任务汇总常驻可见但不抢占阅读区。

---

## 4. 模块详细设计

### 4.1 阶段 P0：可用性底线（止损、审批与 Diff、输入增强、代码高亮）

#### 4.1.1 停止生成与取消后台任务

- **入口与责任边界**：
  - **契约（`human_agent/contracts/event_models.py`）**：复用现有 `ActiveTaskItem.status = "cancelled"` 与 `ChatTurn.status = "interrupted"`，新增 `EventKind.TASK_CANCEL_REQUESTED`（或直接由 `SupervisorBrain` 暴露 `cancel_turn(session_id, request_id)` 与 `cancel_task(task_id)` 方法，`DashboardServer` 调用后由大脑发 `ORGAN_PROGRESS` / `BRAIN_REPLY` 事件广播）。优先采用命令方法 + 既有事件投影，不增加多余事件类型。
  - **后端执行（`human_agent/core/supervisor/brain_loop.py`、`human_agent/adapters/subagent_runtime/`）**：
    - 维护 `active_turn_futures: dict[str, asyncio.Task]` 与 `active_organ_handles: dict[str, CancelHandle]`。
    - 收到取消请求时：对流式 LLM 请求调用 `asyncio.Task.cancel()`；对正在执行的子进程/CLI 专员发送 `SIGTERM`（超时 3 秒 `SIGKILL`），对隔离沙箱停止容器/进程并清理临时锁，但**保留已完成的部分产物与 worktree 分支供排查**。
    - 状态收敛：任务置为 `cancelled`，若关联了 pending 审批则同步置为 `interrupted`，并在 `NerveBus` 发出最终状态事件。
  - **HTTP API（`human_agent/dashboard/api/server.py`）**：
    - `POST /api/turns/{request_id}/cancel`：中断正在生成的总管回复。
    - `POST /api/tasks/{task_id}/cancel`：取消指定运行中或等待中的专员任务。
  - **前端（`Composer.tsx`、`TurnItem.tsx`、`SpecialistLivePane.tsx`）**：
    - 当当前会话有 `pending` 回合时，`Composer` 右下角发送按钮切换为「停止」按钮（同时支持 `Esc` 快捷键，聚焦在输入框且无弹窗时触发一次确认或直接中断）。
    - 专员任务卡片与右侧 `SpecialistLivePane` 顶部在 `status === "running"` 时显示「停止任务」按钮，点击后按钮进入禁用态“正在停止…”，收到 SSE 终态事件后更新为“已取消”。
- **失败行为**：
  - 若任务在请求到达前已自然完成，接口幂等返回 `200` 及当前终态，前端直接同步状态，不弹错误横幅。
  - 若子进程终止失败，返回可操作错误信息（含 PID/日志路径），状态标为 `failed` 而非无限卡在 `running`。

#### 4.1.2 结构化审批载荷、拒绝附带反馈与授权粒度

- **契约升级（`human_agent/contracts/conversation_models.py`）**：
  为 `ChatApproval` 扩展可选字段（全部带默认值，保证旧 SQLite JSON 反序列化零破坏）：
  ```python
  approval_kind: Literal["generic", "merge", "git_baseline", "peer", "command"] = "generic"
  details: dict[str, Any] = field(default_factory=dict)
  # merge: {"branch": str, "commit": str, "files": [{"path": str, "added": int, "deleted": int, "status": str}], "verification": str, "patch_artifact_index": int | None}
  # command: {"command": str, "cwd": str, "sandbox": str, "risk_rule": str}
  decision_feedback: str | None = None
  grant_scope: Literal["once", "session_rule"] | None = None
  ```
- **后端行为（`human_agent/core/spinal_guard/`、`human_agent/dashboard/api/server.py`）**：
  - 脊髓守卫与小脑合并门禁在生成 `SPINAL_HOLD` 时直接填充 `approval_kind` 与 `details`；前端保留 `parseMergeInstruction` 仅作为读取旧历史记录时的降级回退。
  - `POST /api/approve` 扩展可选请求体字段：
    ```json
    {
      "task_id": "...",
      "approved": false,
      "feedback": "不要改 config.py，只修改 api 层并补充单测",
      "grant_scope": "once"
    }
    ```
  - 当 `approved=false` 且 `feedback` 非空时：除记录拒绝外，总管将该反馈作为结构化拒因回传给原任务上下文（可由用户选择“仅拒绝”或“打回并按意见重做”），避免用户手动复述上下文。
  - 当 `grant_scope="session_rule"` 且 `matched_rule` 属于允许会话级放行的白名单规则（高危破坏性规则如 `rm -rf`、跨分支强推、同伴外发**禁止**会话级放行，仅由后端程序白名单控制）时，记录在当前 `session_id` 的内存放行表内，会话重启自动失效。
- **前端交互（`TurnItem.tsx`）**：
  - 审批卡提供：「允许本次」/（后端标明允许时）「本会话同类免确认」/「拒绝」/「提意见打回」（展开单行输入框填写 `feedback` 后提交）。
  - 合并类审批卡直接展示每个变更文件的 `+added / -deleted` 统计，点击任意文件直接打开结构化 Diff 审查器并定位到该文件。

#### 4.1.3 代码语法高亮与结构化 Diff 审查器

- **技术选型对比**：
  - **方案 A（推荐）**：引入轻量且支持按需语言加载的 `shiki`（或 `@streamdown/code`，与现有 `streamdown@2.8.1` 同源，检查兼容性后择一）做代码高亮；Diff 解析器自己用 ~150 行纯 TypeScript 解析标准 Unified Diff（支持按文件切分、新旧行号计算、`+N/-M` 统计、Unified/Split 视图切换与文件折叠），无需引入重型 Monaco Editor（可节省 >2MB 打包体积）。
  - **方案 B（不推荐）**：引入 Monaco DiffEditor——包体过大、在 Tauri 离线打包与深浅主题切换中维护成本高。
- **前端组件（`web/src/components/chat/DiffViewer.tsx`、`CodeBlock`）**：
  - 替换 `ArtifactGallery.tsx` 中 `.patch/.diff` 的纯 `<pre>` 渲染：左侧/顶部提供变更文件列表（显示文件状态 `M/A/D` 与 `+X -Y`），右侧展示带双栏行号、增删底色、可折叠未改动上下文（expand context）的 Diff 视图，支持 Unified / Split 切换。
  - 替换 `TurnItem.tsx` 中 `CodeBlock` 的纯文本渲染：支持语言识别、深浅双主题语法高亮、行号可选、一键复制。
  - 桌面端（`isDesktopRuntime()`）在文件路径旁提供「在本地打开」按钮（调用 Tauri `desktop_open_path`，后端校验路径在工作区白名单内）。

#### 4.1.4 Composer 升级：附件/截图、`@` 引用与 `/` 命令

- **后端支持**：
  - `POST /api/sessions/{session_id}/attachments`（multipart 或 base64 JSON，限制单文件大小如 10MB，类型白名单：图片 `png/jpg/webp/gif`、文本/代码/PDF/CSV/JSON），落地到工作区隔离的临时附件目录（`data/attachments/{session_id}/{attachment_id}_{safe_name}`），返回 `attachment_id`、`rel_path`、`mime`、`size`。
  - `GET /api/workspace/files?q=<prefix>&limit=30`：基于工作区目录做受控文件索引检索（自动忽略 `.git`、`node_modules`、`.venv`、`data/`），服务于 `@` 文件自动补全。
  - `POST /api/chat` 扩展可选字段：`attachments: list[AttachmentRef]`、`mentions: list[MentionRef]`（含 `file`、`folder`、`organ`）。
  - 模型适配层（`human_agent/adapters/llm/`）：图片附件在当前模型支持多模态时作为 `image_url`（data URI）透传，不支持时给出明确提示并将文件路径交给专员；文本/文件附件作为路径引用注入工单，避免把大文件直接塞爆总管上下文。
- **前端交互（`web/src/components/chat/Composer.tsx`）**：
  - 支持 `Cmd/Ctrl+V` 粘贴截图、拖拽文件到输入框、点击回形针图标选择文件；输入区上方展示可移除的附件预览芯片（图片显示缩略图）。
  - 输入 `@` 弹出浮动菜单：分组展示「工作区文件」「已就绪专员」「已记住的偏好」，键盘上下选择插入结构化胶囊。
  - 输入 `/`（行首）弹出快捷命令菜单：`/new`、`/clear`、`/remember`、`/sleep`（整理记忆）、`/dnd`、`/cancel`、`/model`、`/organs`。

---

### 4.2 阶段 P1：可观测性与会话管理

#### 4.2.1 常驻环境状态条与运行设置打通

- **后端接口（`human_agent/dashboard/api/server.py`）**：
  - 在 `GET /api/state` 的 `status` 中补充只读环境摘要 `environment`：
    ```json
    {
      "workspace_name": "human agent",
      "workspace_path": "/Users/.../human agent",
      "git_branch": "main",
      "git_dirty_count": 3,
      "sandbox_mode": "native",
      "sandbox_healthy": true,
      "sandbox_detail": "macOS Seatbelt 就绪",
      "available_models": ["..."]
    }
    ```
  - Git 状态通过轻量异步读取 + 5 秒缓存获取，工作区非 Git 仓库时优雅降级为 `git_branch: null`，绝不阻塞 `/api/state`。
  - 允许 Web 端在配置了 `runtime_settings` 时也能只读查看环境配置（或按本地权限允许切换模型/隔离模式），消除桌面端与 Web 端体验割裂。
- **前端展示**：
  - `TopBar.tsx` 或 `Composer.tsx` 底部增加紧凑环境胶囊：`目录名 (branch*) · 隔离模式 · 模型名`。隔离不可用时以警告色高亮并点击可看可操作的修复建议（符合 `AGENTS.md` 要求）。

#### 4.2.2 Token、费用、耗时与上下文水位可观测性

- **契约与采集**：
  - `LLM_TRACE` 事件载荷规范化，补充 `usage: {input_tokens, output_tokens, cached_tokens}`、`latency_ms`、`ttft_ms`、`model`、`context_window_limit`。
  - `ChatTurn` 与 `ActiveTaskItem` 新增可选聚合统计 `metrics: {input_tokens, output_tokens, cached_tokens, elapsed_ms, tool_calls}`（缺失时前端隐藏不报错）。
  - 费用估算采用静态可配置价目表（未知模型只展示 Token 数不伪造金额）。
- **前端展示**：
  - **Composer 底部右侧**：紧凑的上下文水位环形/进度指示（如 `上下文 24% · 12.4k tok`），悬停显示本会话累计输入/输出/缓存命中 Token。
  - **TurnItem 底部元数据行**：在时间戳旁轻量展示 `耗时 4.2s · 1.8k tok`（非侵入，浅灰等宽字体）。
  - **SpecialistLivePane 顶部**：展示该专员任务总耗时、工具调用次数与 Token 消耗。

#### 4.2.3 工具调用明细与对话流内联步骤

- **契约扩展（`TaskFeedItem`）**：
  在现有 `{id, kind, tool, title, detail, status, ts, step_id, organ_name}` 基础上增加可选字段：
  ```ts
  input_preview?: string;   // 命令原文或结构化参数 JSON（后端截断至 4KB）
  output_preview?: string;  // stdout/stderr 或工具返回摘要（后端截断至 16KB）
  exit_code?: number | null;
  duration_ms?: number;
  ```
- **前端展示**：
  - **对话流内联（`TurnItem.tsx`）**：`TaskExecutionCard` 从单行卡片升级为可展开的紧凑摘要卡——默认在运行中时直接露出最近 2–3 条工具步骤（如 `✓ 读取 server.py (120ms)` / `⟳ 运行 pytest`），完成后自动收起为单行“已完成 · 共 6 步 · 14.2s”，点击仍可打开右侧 `SpecialistLivePane`。
  - **右侧专员实况（`SpecialistLivePane.tsx`）**：每条工具步骤改为 `Radix Collapsible`，点击展开即可看完整命令参数、退出码徽章（绿色 `0` / 红色非 `0`）与等宽滚动终端输出块。
  - **总管思考过程（Thinking）**：若模型返回 `reasoning_content` / `thinking` 增量，通过 `BRAIN_REPLY_DELTA` 带 `channel: "thinking"` 下发，在 `TurnItem.tsx` 中渲染为默认折叠（流式进行时可自动展开或单行摘要）的“思考过程”区块。

#### 4.2.4 多任务并行状态条与会话全生命周期管理

- **多任务并行状态条**：
  - 当 `runningTasks.length + pendingApprovals.length > 0` 时，在 `Composer` 上方展示一条紧凑任务胶囊条，列出所有运行中与待确认任务（而不仅是 `runningTasks[0]`），点击直接定位到对应审批卡或打开对应专员实况。
- **会话管理与全文搜索**：
  - 后端新增接口（复用 `ConversationStore` 与既有 `cjk_fts_tokens` FTS5 索引）：
    - `PATCH /api/sessions/{session_id}`：重命名、置顶（`pinned: bool`）。
    - `DELETE /api/sessions/{session_id}`：删除会话（若存在运行中任务先拒绝或联动取消，同时清理关联附件）。
    - `GET /api/sessions/search?q=<keyword>&limit=20`：通过 SQLite FTS5 搜索历史会话标题与消息正文，返回高亮片段及 `session_id`、`turn_sequence`。
  - 前端升级：
    - `Sidebar.tsx`：会话项 hover 露出「置顶 / 重命名 / 删除」操作菜单，支持按「置顶 / 今天 / 近期」分组。
    - `CommandPalette.tsx`（`⌘K`）：除神经元与快捷命令外，增加「历史对话搜索」分组，输入关键词防抖调用 `/api/sessions/search`，选中直接跳转至对应会话。

---

### 4.3 阶段 P2：放大类脑特色与高级纠偏

1. **消息与任务级正负反馈（直连类脑可塑性）**
   - 在每条总管回复与已完成任务卡底部增加轻量的「👍 记住这次做法」与「👎 以后别这样」按钮。
   - 新增 `POST /api/feedback`（`{session_id, request_id, task_id?, polarity: "positive" | "negative", note?}`）：正向反馈强化本轮命中的习惯/专员突触权重（或弹出预填的“沉淀为偏好”确认框）；负向反馈触发 `user_correction` 降权并可选附带纠正说明。
2. **失败重试、编辑重发与检查点回滚（Checkpoint Rewind）**
   - `TurnItem.tsx`：失败回合（`turn.status === "failed" || turn.status === "interrupted"`）提供一键「重试」按钮；用户消息 hover 提供「编辑并重新发送」（创建分支或从该轮起截断重跑）。
   - 对于产生过代码改动的任务，记录合并前的 Git commit SHA 作为检查点，提供「回滚本次合并」（仍走安全确认），让用户敢于尝试复杂改动。
3. **交互式产物增强**
   - Markdown 中识别 `mermaid` 代码块并按需懒加载渲染流程图/时序图。
   - 桌面端产物卡支持「在默认应用打开」「在 Finder 中显示」。

---

## 5. 数据兼容、迁移与安全边界

### 5.1 旧 SQLite 数据迁移策略

- **`data/workspace.db`（`ConversationStore`）**：
  - `ChatSession` 表新增 `pinned INTEGER NOT NULL DEFAULT 0` 列，通过启动时 `PRAGMA table_info` 检查并执行幂等 `ALTER TABLE`。
  - `ChatTurn` 的 JSON 序列化字段（`tasks`、`approvals`、`metrics`、`attachments`）全部采用新增可选字段 + 默认值方式，在 `from_dict()` 中容错缺省字段，**不需要重写历史记录**。
  - 若旧库尚未建立会话消息 FTS5 索引表，启动时在后台增量回填现有 `turns` 文本，不阻塞服务启动。
- **`data/brain.db`**：本次不修改核心图谱表结构，仅通过既有可塑性接口接收前端反馈事件。

### 5.2 安全与隔离约束

- **附件上传**：严格校验 MIME 与扩展名，禁止路径穿越（仅存 UUID 前缀文件名），拒绝超限文件；HTML 预览继续沿用 `ArtifactGallery.tsx` 的严苛 `sandbox` 与 CSP 策略。
- **工作区文件检索与本地打开**：所有路径统一 `resolve()` 后校验 `is_relative_to(workspace_dir)`，严禁越界读取工作区外文件。
- **会话级审批放行**：仅由后端 `spinal_guard` 判定哪些规则允许 `session_rule` 放行，前端不可绕过或伪造放行状态。
- **认证与 CSP**：继续遵守 `server.py` 现有 `_auth_token` 鉴权与 `_DESKTOP_CSP`，所有新增前端功能不引入外部 CDN 脚本（字体、高亮 grammar 与 Mermaid 均打包进本地静态资源，保证离线可用）。

---

## 6. 验证与验收方案

每完成一个阶段（P0 / P1 / P2），必须按以下三层完成验收：

1. **后端与契约单元测试**：
   - 执行 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`。
   - 重点覆盖：
     - 旧 `workspace.db`（无新字段/无 `pinned` 列）启动迁移与历史回合读取；
     - 运行中任务取消的幂等性、子进程清理、并发多任务取消单任务不影响其他任务；
     - 审批拒绝附带 `feedback` 的状态流转、高危规则禁止 `session_rule` 放行；
     - 附件路径穿越防护与大小限制；
     - FTS5 中文分词搜索历史会话的召回准确性。
2. **前端构建与类型门禁**：
   - 在 `web/` 下执行 `npm run typecheck` 与 `npm run build`，确保 TypeScript 严格模式零报错、产物可被 `DashboardServer` 正确托管。
3. **真实端口端到端复验（Web + 桌面端 + 真实模型/沙箱）**：
   - 启动真实服务端口，验证：
     - 长耗时任务运行中点击「停止」，确认后端进程实际退出、界面立即收敛为“已取消”、刷新页面状态一致；
     - 触发代码改动审批，在结构化 Diff 审查器中逐文件查看改动，测试「附带意见打回」与「批准合并」两条路径；
     - 粘贴截图 + `@` 引用工作区文件发送给真实模型，验证多模态与上下文命中；
     - 切换深浅主题、窄屏抽屉模式与桌面端打包，确认无布局溢出或焦点丢失。

---

## 7. 实施排期与交付里程碑

| 阶段 | 包含模块 | 关键交付物 | 独立验收标准 |
| :--- | :--- | :--- | :--- |
| **Milestone 1（P0）** | 任务取消 + 结构化审批/Diff + 代码高亮 + Composer 附件与 `@` 引用 | 后端取消/审批/附件/文件检索 API；前端 `DiffViewer`、`Composer` 升级、高亮 `CodeBlock` | 能随时中断真实任务；能按文件看 Diff 并带理由打回；能贴图和 `@` 文件提问 |
| **Milestone 2（P1）** | 环境状态条 + Token/耗时指标 + 工具调用明细 + 会话管理与搜索 | `environment` 状态接口、`LLM_TRACE` 统计聚合、FTS5 会话搜索 API、可展开工具时间线 | 主界面清晰显示目录/分支/沙箱/上下文水位；能展开看命令输出；能重命名/删除/全文搜历史对话 |
| **Milestone 3（P2）** | 消息级类脑反馈 + 重试/编辑重发/回滚 + Mermaid 产物 | `/api/feedback` 接口、Checkpoint 回滚入口、Mermaid 懒加载渲染 | 点赞/点踩真实触发突触权重变化并在运行详情可见；失败回合可一键重试 |

---

## 8. Trace / Span 全链路追踪、评测复盘统计与调用树

### 8.1 设计依据与状态区分

- **PDF 设计目标**（《类脑设计图解 2.0》第 1–5 页）：总管保持轻巧、专员独立出力，审批、汇报与学习均需透明可溯源；主聊天界面沿用常规 Agent，内部图谱与追踪细节放入运行详情。
- **代码已具备行为**：
  - 纯标准库 `human_agent/contracts/trace_context.py` 提供 W3C 兼容的 `trace_id`（32-hex）、`span_id` / `parent_span_id`（16-hex）、`bind_trace` / `trace_span` 上下文管理器和短日志标签 `format_trace_tag`。
  - `NeuralEvent` 自动继承当前 `ContextVar`（`USER_MESSAGE` 无上下文时自动签发 Root Trace；`BRAIN_REPLY_DELTA` 与 `ORGAN_STREAM` 复用父 Span 避免分片爆炸）。
  - `NerveBus._consume` 自动绑定事件上下文，隔离多会话并发队列；`OrganTicket`、`LimbPlan`、`ActiveTaskItem`、`ChatTurn`、`ChatReply`、`ChatApproval` 均携带带默认值的可选追踪字段。
  - `TurnCoordinator`（激活/桌面、决策）、`DispatchCoordinator` + `approval_helpers`（派单/挂起审批/审批恢复/隔离执行）、`ReviewCoordinator`（复核结算）、`Cerebellum`（编排步骤）和 `LangGraphSubAgentRuntime`（`{task_id}_react_trace.json`）已串联同一 `trace_id`。
  - `TelemetryLogger` 在 `neural_events.jsonl` 持久化完整 `trace_id/span_id/parent_span_id`，并在 `supervisor.log` 行前缀输出 `[t:<8> s:<8><-<parent8>]`。
  - `human_agent/core/evaluation/trace_stats.py`（纯逻辑、零 I/O）提供 `build_trace_tree`、`group_events_into_traces` 与 `summarize_traces`；`human_agent/dashboard/api/traces.py` 暴露只读 `/api/traces`、`/api/traces/by-turn`、`/api/traces/<trace_id>`；`scripts/trace_report.py` 提供 CLI 复盘报告。
  - 前端 `RightInspector` 新增「追踪」Tab（`TraceTreePane.tsx`），展示会话聚合统计、可折叠调用树、相对时间瀑布条与节点属性明细；主对话气泡仅在悬停操作栏提供极简跳转图标。
- **实测证据边界**：单测与前端构建结果以当次执行输出为准；真实工作区长期样本统计与浏览器端到端渲染需在实际端口与配置模型下复验。

### 8.2 失败行为与旧数据兼容

- **失败与恢复**：审批挂起（`SPINAL_HOLD`）与恢复（`APPROVAL_RESOLVED` → `SPINAL_RELEASED`）通过持久化在 `ChatApproval` 与 `OrganTicket` 上的 `trace_id/span_id` 续接；孤儿 `parent_span_id` 在构树时防环并挂载至根节点；`neural_events.jsonl` 仅做有界尾部读取（最多 16 MiB / 20,000 行），跳过截断或损坏行。
- **旧数据迁移（零破坏）**：所有新增追踪字段默认值均为 `""`，旧 `conversations.db` / `brain.db` JSON 与历史 `neural_events.jsonl` 无需迁移脚本即可读取；无 `trace_id` 的历史回合自动按 `(session_id, request_id)`（或持久化 `ChatTurn`）降级构树。

### 8.3 验证方式

- 单测与门禁：`env -u OPENAI_API_KEY .venv/bin/python -m unittest tests/test_architecture_guardrails.py tests/test_trace_context.py -v`
- 离线复盘：`.venv/bin/python scripts/trace_report.py data/logs/neural_events.jsonl`
- 前端检查：`cd web && npm run typecheck && npm run build`

