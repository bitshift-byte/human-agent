# Human Agent 专员模块实现说明书（外部 CLI 手脚 + 小脑协同 + 自演化定位）

> **用途**：供执行 Agent（如 Codex）直接按阶段实施。
> **关联设计图**：`docs/Human_Agent_专员模块类脑设计图解.md`
> **前置必读**：`AGENTS.md`、`HANDOFF.md`、`tests/test_architecture_guardrails.py`

---

## 1. 目标总览

将本机的 **Codex (`codex`)、Claude Code (`claude`)、OpenCode (`opencode`)** 接入为 Human Agent 的独立外部手脚器官，并在大脑（`SupervisorBrain`）与手脚之间构建**小脑编排层（`CerebellumOrchestrator`）**与**本体感觉板（`ProprioceptionBoard`）**，最终达成：

1. **独立手脚**：三个 CLI 分别注册为独立 `OrganPlugin`（独立神经元节点、独立突触权重与信用分），保留原有内置 `search_eyes`（轻量检索）与 `code_hands` 兼容。
2. **空间隔离**：所有涉及代码修改的任务均在独立 `git worktree` + 独立分支上执行，支持多线程并发不撞车。
3. **安全刹车**：受限沙箱自动运行 + 运行中高危拦截 + **合并回主分支前强制人工审批**（复用现有 `SpinalGuard` 与 `brain.authorize_tool_action`）。
4. **小脑编排与本体感知**：支持串行接力（下游直接继承上游分支）、双手并行（划分 `scope` + 共享协作状态板）、失败回打（按客观测试结果自动重试）与临时集成 worktree 统一合并。
5. **定位自演化**：冷启动不写死刻板分工，基于客观战绩在夜间睡眠整理时自动生成/刷新各手脚定位画像与协同连招突触，同时支持用户随时手动覆盖。

---

## 2. 必须遵守的架构红线（Hard Constraints）

执行过程中必须严格遵守以下约束，否则会触发门禁失败或破坏系统设计：

1. **AST 架构门禁（见 `tests/test_architecture_guardrails.py`）**：
   * `human_agent/core/` **严禁导入**：`sqlite3`、`openai`、`urllib`、`http`、`human_agent.adapters`、`human_agent.organs`、`human_agent.channels`、`human_agent.dashboard`、`human_agent.bootstrap`。
   * **跨包导入必须通过子包 `__init__.py` 公开出口**，严禁直接从外部导入私有叶模块（如 `brain_loop`、`guard`、`organ`、`loader`、`runner`、`store` 等）。新增子包时，务必在 `__init__.py` 导出公开符号。
2. **Ports & Adapters 依赖方向**：
   * 数据契约放 `human_agent/contracts/`，抽象接口放 `human_agent/ports/`。
   * 小脑编排核心状态机放 `human_agent/core/orchestration/`（纯内存/协议编排，无 IO 实现）。
   * Git worktree、CLI 子进程驱动、SQLite 持久化、睡眠画像提炼放 `human_agent/adapters/`。
   * 三个独立手脚器官放 `human_agent/organs/`。
   * 所有依赖装配集中在 `human_agent/bootstrap/app.py`。
3. **安全与客观裁判铁律**：
   * 权限拦截、审批结论、合并动作、客观验收与突触加减分必须由**程序依据结构化状态处理**，严禁听信 CLI 模型的文本自夸。
   * 任何写代码任务**绝不能未经用户批准就合并回主分支/主工作区**。
   * 几千行 CLI 原始输出必须卸载到 `data/logs/`，**严禁塞入总管大脑桌面上下文**。
4. **向后兼容**：
   * 扩展 `OrganTicket`、`OrganResult`、`SubAgentRunOutput`、`ActiveTaskItem` 时，新字段全部提供默认值。
   * SQLite 新增表必须使用 `CREATE TABLE IF NOT EXISTS`，不影响已有 `brain.db` 旧数据。
5. **CLI 参数核实原则**：
   * 实现三个 Driver 前，先在本机执行 `which codex claude opencode` 及各自的 `--help` / `--version`，以本机实际安装版本的参数与 JSON 输出格式为准，禁止盲猜 CLI flag。

---

## 3. 契约与端口设计（`contracts/` & `ports/`）

### 3.1 新增/扩展契约（`human_agent/contracts/`）

新建 `human_agent/contracts/orchestration_models.py` 并在 `human_agent/contracts/__init__.py` 导出：

```python
@dataclass(slots=True)
class WorktreeSpec:
    worktree_id: str
    branch_name: str               # 例如 ha/<plan_or_task_id>/<step_id>
    worktree_path: str             # 例如 <workspace>/.human-agent-worktrees/<task_id>
    base_ref: str                  # 起点分支或 commit SHA（串行接力时为上游分支）
    read_only: bool = False

@dataclass(slots=True)
class HandoffPacket:
    from_step_id: str
    from_organ_id: str
    branch_name: str | None
    commit_sha: str | None
    one_line_summary: str
    changed_files: list[str] = field(default_factory=list)
    artifact_paths: list[str] = field(default_factory=list)
    verification_passed: bool | None = None
    failure_summary: str = ""

@dataclass(slots=True)
class LimbStepSpec:
    step_id: str
    organ_id: str                  # 例如 organ_claude_code / organ_codex / organ_opencode / organ_search_eyes
    instruction: str
    depends_on: list[str] = field(default_factory=list)
    scope_paths: list[str] = field(default_factory=list)       # 负责的目录/文件边界，防止双手撞车
    expected_result: str = "code_change"                       # inspect | code_change | verify
    verify_command: str | None = None                          # 可选客观验收命令
    on_failure_retry_step: str | None = None                   # 失败回打目标 step_id
    max_retries: int = 1
    read_only: bool = False

@dataclass(slots=True)
class LimbPlan:
    plan_id: str
    user_request: str
    steps: list[LimbStepSpec]
    require_merge_approval: bool = True
    session_id: str | None = None
    request_id: str | None = None
    topic_id: str = ""

@dataclass(slots=True)
class LimbStatusRecord:
    plan_id: str
    step_id: str
    organ_id: str
    status: str                    # pending | running | waiting_approval | completed | failed
    worktree_path: str | None = None
    branch_name: str | None = None
    scope_paths: list[str] = field(default_factory=list)
    milestone_note: str = ""
    updated_at: str = field(default_factory=utc_now_iso)

@dataclass(slots=True)
class OrganExecutionRecord:
    record_id: str
    task_id: str
    plan_id: str | None
    organ_id: str
    task_tags: list[str]           # 任务关键词/涉及文件后缀
    exit_code: int
    verification_passed: bool | None
    merge_approved: bool | None    # True=批准合并, False=拒绝/打回, None=非写任务
    duration_ms: int
    combo_sequence: list[str] = field(default_factory=list)    # 所属编排的手脚序列
    created_at: str = field(default_factory=utc_now_iso)
```

向后兼容扩展现有契约（均带默认值）：
* `OrganTicket` 新增：`worktree_base_ref: str | None = None`、`scope_paths: list[str] = field(default_factory=list)`、`collab_board_path: str | None = None`、`handoff_packets: list[HandoffPacket] = field(default_factory=list)`、`verify_command: str | None = None`、`cli_session_id: str | None = None`、`defer_merge_approval: bool = False`（编排模式下由小脑统一审批合并，单任务模式下由任务结束时审批合并）。
* `SubAgentRunOutput` & `OrganResult` 新增：`branch_name: str | None = None`、`commit_sha: str | None = None`、`changed_files: list[str] = field(default_factory=list)`、`cli_session_id: str | None = None`、`exit_code: int = 0`、`verification_passed: bool | None = None`、`merge_approved: bool | None = None`。

### 3.2 新增抽象端口（`human_agent/ports/`）

新建以下 Protocol 文件并在 `human_agent/ports/__init__.py` 导出：

1. `human_agent/ports/worktree.py` (`WorktreeManagerPort`)：
   * `is_git_repo() -> bool`
   * `create_worktree(task_id: str, branch_name: str, base_ref: str | None = None, read_only: bool = False) -> WorktreeSpec`
   * `inspect_changes(spec: WorktreeSpec) -> tuple[str | None, list[str], str]`（返回 `(commit_sha, changed_files, diff_summary)`，若有未提交改动自动暂存提交到该任务分支）
   * `merge_branches_into_integration(plan_id: str, branches: list[str], base_ref: str | None = None) -> tuple[WorktreeSpec, list[str]]`（返回集成 worktree 与冲突文件列表）
   * `merge_to_main(branch_name: str, commit_message: str) -> bool`
   * `cleanup_worktree(spec: WorktreeSpec, delete_branch: bool = False) -> None`
2. `human_agent/ports/proprioception.py` (`ProprioceptionStore`)：
   * `init_plan_board(plan: LimbPlan) -> str`（初始化 SQLite 记录并返回 `board.md` 路径）
   * `update_step_status(record: LimbStatusRecord) -> None`
   * `append_note(plan_id: str, organ_id: str, note: str) -> None`
   * `get_plan_snapshot(plan_id: str) -> list[LimbStatusRecord]`
3. `human_agent/ports/organ_records.py` (`OrganRecordStore`)：
   * `save_execution_record(record: OrganExecutionRecord) -> None`
   * `list_unprocessed_records(limit: int = 200) -> list[OrganExecutionRecord]`
   * `mark_records_processed(record_ids: list[str]) -> None`
   * `is_organ_profile_locked(organ_id: str) -> bool` / `set_organ_profile_locked(organ_id: str, locked: bool) -> None`

---

## 4. Phase 1：独立 CLI 手脚 + Worktree 隔离 + 合并前审批

### 4.1 `WorktreeManager`（`human_agent/adapters/subagent_runtime/worktree.py`）
* 工作目录存放位置：`<workspace>/.human-agent-worktrees/<task_id>`（确保将其加入或忽略于主仓未跟踪文件检测，避免污染 `git status`）。
* 分支命名：`ha/<task_or_plan_id>/<step_id>`。
* 每次写任务在独立 worktree 中运行；CLI 退出后自动检查工作区变动，如有修改则在该任务分支上生成临时提交（`git add -A && git commit`），产出 `commit_sha`、`changed_files` 与精简 `diff --stat` / 片段摘要。
* **非 Git 仓库或脏工作区保护**：
  * 若当前 workspace 不是 Git 仓库：只读任务允许受限只读运行；写任务返回明确可操作错误（提示先 `git init` 或指定 Git 仓库），严禁直接修改无版本保护的目录。
  * 合并回主分支前检查主工作区是否干净，避免覆盖用户未提交的本地修改。

### 4.2 统一 CLI 运行时与三个薄 Driver（`human_agent/adapters/subagent_runtime/cli_runner/`）
目录结构：
* `human_agent/adapters/subagent_runtime/cli_runner/__init__.py`（导出 `CliSubAgentRuntime`、`CliDriver`、`CodexDriver`、`ClaudeDriver`、`OpenCodeDriver`）
* `driver.py`：`CliDriver` 协议（`cli_name`、`is_available() -> tuple[bool, str]`、`build_command(...) -> list[str]`、`parse_stream_line(line: str) -> StreamEvent | None`、`extract_session_id(...)`）
* `codex_driver.py`：封装本机 `codex` 非交互 JSON 流模式 + 受限沙箱（如 `--sandbox workspace-write` / `read-only`）与 resume 支持。
* `claude_driver.py`：封装本机 `claude` 非交互 `stream-json` 模式 + `--resume` 支持 + 通过配置文件/Hook 注入 `PreToolUse` 脊髓高危命令拦截（复用 `SpinalGuard` 规则集）。
* `opencode_driver.py`：封装本机 `opencode` 非交互 JSON 流模式与 session 恢复支持。
* `runtime.py`：`CliSubAgentRuntime`（实现 `SubAgentRuntime` 协议）：
  1. **可用性校验**：调用 `driver.is_available()`，不可用时返回 `success=False` 及明确的安装/登录提示。
  2. **构建隔离环境**：写任务通过 `WorktreeManager` 创建 worktree；在 prompt 中注入极简上下文（任务指令 + `SKILL.md` 路径 + `scope_paths` 边界 + 上游 `HandoffPacket` + `board.md` 路径）。
  3. **异步子进程与流式卸载**：
     * 用 `asyncio.create_subprocess_exec` 启动子进程，设置 `cwd=worktree_path`。
     * 逐行读取 stdout/stderr，**全量写入 `data/logs/<task_id>_cli.jsonl`**（文件卸载，不进大脑）。
     * 通过 `driver.parse_stream_line` 提取步骤摘要，调用 `on_progress(task_id, organ_id, step_text)` 实时推送到 `NerveBus` 和 Web UI。
     * 配置超时看门狗（默认可配，如 600s），超时后安全 `terminate` / `kill` 子进程并上报红灯。
  4. **程序化客观验收**：
     * 记录真实进程 `exit_code`。
     * 写任务调用 `WorktreeManager.inspect_changes` 获取真实 `changed_files` 与 diff 摘要。
     * 若工单提供 `verify_command`，在隔离环境下执行验证命令并记录 `verification_passed`（`exit_code == 0`）。
  5. **合并前人工审批（单任务模式）**：
     * 当 `not ticket.defer_merge_approval` 且 `changed_files` 非空且验收未失败时，构造合并审批动作摘要（包含：手脚名、分支名、变更文件清单、diff 摘要、测试结果），调用 `await on_tool_action(task_id, organ_id, action_summary, rule="merge_worktree_changes")` 挂起等待用户拍板。
     * 用户批准 → 调用 `WorktreeManager.merge_to_main` 合并回主分支，标记 `merge_approved=True`，清理 worktree。
     * 用户拒绝 → 主分支保持零改动，标记 `merge_approved=False`，返回“用户拒绝合并，改动保留在分支 `<branch>`（或已清理）”。

### 4.3 三个独立手脚器官（`human_agent/organs/`）
新增三个同级器官目录（与 `search_eyes`、`code_hands` 并列）：
* `human_agent/organs/codex_hands/`（`organ_id = "organ_codex"`, `display_name = "Codex 专员"`）
* `human_agent/organs/claude_code_hands/`（`organ_id = "organ_claude_code"`, `display_name = "Claude Code 专员"`）
* `human_agent/organs/opencode_hands/`（`organ_id = "organ_opencode"`, `display_name = "OpenCode 专员"`）

每个目录包含 `__init__.py`（提供 `create_organ` 工厂）、`organ.py`、`SKILL.md`（冷启动极简说明：具备终端与代码读写能力，遵循 scope 边界、阅读协作简报、写完留摘要，不写死刻板领域标签）。

### 4.4 装配与发现（`human_agent/organs/registry/` & `human_agent/bootstrap/app.py`）
* 扩展 `discover_organ_plugins` 或在 `bootstrap/app.py` 中支持向不同器官注入对应 runtime（`LangGraphSubAgentRuntime` 给 `search_eyes` / `code_hands`，`CliSubAgentRuntime(driver=...)` 分别给 `codex_hands` / `claude_code_hands` / `opencode_hands`）。
* 启动时若某个本机 CLI 未安装，记录清晰告警日志，跳过或标记为不可用，不影响其他器官与系统启动。

---

## 5. Phase 2：小脑编排器 + 本体感觉板

### 5.1 小脑编排核心（`human_agent/core/orchestration/`）
* **纯 `core` 实现**，仅依赖 `contracts`、`ports`、`core/bus`、`core/spinal_guard`。
* `CerebellumOrchestrator.execute_plan(plan: LimbPlan) -> OrganResult`：
  1. 校验 DAG 无环、所有 `organ_id` 已注册。
  2. 初始化 `ProprioceptionStore`（生成 `.human-agent/collab/<plan_id>/board.md`）。
  3. 调度循环（基于 `asyncio.Task`）：
     * 找出所有前置依赖 `depends_on` 已完成的步骤，**并行派发**。
     * **串行接力**：若某步有单一写代码前置步骤，自动将该前置步骤产出的 `branch_name` 作为本步 `worktree_base_ref`，并注入 `HandoffPacket`。
     * **本体注入**：下发 `OrganTicket` 时传入 `scope_paths`、`collab_board_path`、`defer_merge_approval=True`。
     * 每步开始/完成/失败时更新 `ProprioceptionStore`，并通过 `NerveBus` 发送 `ORGAN_PROGRESS` 事件。
  4. **失败回打闭环**：
     * 若某验证步骤失败（`verification_passed is False` 或 `exit_code != 0`）且配置了 `on_failure_retry_step` 且未超 `max_retries`：
       * 将失败摘要与日志路径打包为 `HandoffPacket`，重新触发上游步骤在同一分支上续修（复用 `cli_session_id` 若可用），修完后再重跑验证步骤。
     * 超过 `max_retries`：中止编排，返回 `lamp=SignalLamp.RED` 痛觉警报与完整现场分支信息。
  5. **集成合并与统一审批**：
     * 收集所有产出代码改动的末端分支：
       * 若仅有 1 个末端分支（纯串行链），直接使用该分支；
       * 若有多个并行分支，调用 `WorktreeManager.merge_branches_into_integration` 在临时集成 worktree 合并；
         * 如有冲突，自动派一只可用写手脚进入集成 worktree 解决冲突并复测；若仍失败则亮红灯保留现场。
     * 在集成 worktree 运行汇总验收命令（如有）。
     * 调用 `authorize_tool_action` 发起**统一合并审批**（展示参与手脚、分工、变更文件列表、diff 摘要、测试退出码）。
     * 用户批准 → `merge_to_main` + 清理所有临时 worktree；用户拒绝 → 主分支零改动。

### 5.2 本体感觉板持久化（`human_agent/adapters/storage/sqlite/`）
* 新增 SQLite 表 `limb_plans` 与 `limb_step_states`（幂等建表）。
* 每次状态更新同步刷新 `.human-agent/collab/<plan_id>/board.md`（极简 Markdown 表格：步骤、手脚、负责范围 `scope`、状态、最新里程碑备忘），供并行手脚按需读取与追加备忘。

### 5.3 大脑接入（`human_agent/core/supervisor/`）
* 在 `SupervisorBrain` 与 LLM 工具定义中新增编排派单能力（如 `dispatch_plan` 工具 / `ActionType.DISPATCH_PLAN`），使总管在面对复杂多步或并行需求时，可以生成结构化 `LimbPlan` 交给 `CerebellumOrchestrator` 后台执行。
* 总管桌面进度牌仅保留该编排的一行摘要，Web UI 折叠面板展示各子步骤实时进度与产物链接。

---

## 6. Phase 3：实战战绩 + 睡眠自演化定位

### 6.1 客观战绩落库（`human_agent/adapters/storage/sqlite/`）
* 新增 SQLite 表 `organ_execution_records` 与 `organ_profile_locks`。
* 每次单手脚任务或小脑编排结束后，由程序自动写入 `OrganExecutionRecord`（记录 `organ_id`、`task_tags`、`exit_code`、`verification_passed`、`merge_approved`、`duration_ms`、`combo_sequence`）。

### 6.2 睡眠自演化定位（`human_agent/adapters/sleep/`）
* 在 `SleepConsolidator` 的夜间整理流程中新增 `OrganProfileDistiller` 步骤（同样支持手动触发）：
  1. 读取未处理的 `OrganExecutionRecord`（事务与游标机制与现有睡眠整理保持一致，重启可恢复）。
  2. **客观统计**：按 `organ_id` 与 `task_tags` 统计客观成功率（仅当 `exit_code == 0` 且 `verification_passed is not False` 且 `merge_approved is not False` 视为成功）。
  3. **刷新定位画像**：对于未被用户锁定的 CLI 器官，结合客观战绩更新该器官在图谱中的 `core_summary` 与 `trigger_cues`（并同步记录可追溯的演化摘要）。
  4. **演化突触与连招**：
     * 强化“任务概念 → 高成功率 CLI 器官”的突触权重，降权频繁翻车或被用户拒绝合并的连线；
     * 若某多手脚 `combo_sequence`（如 `organ_claude_code -> organ_codex`）连续多次客观成功，沉淀为一条 `trial -> active` 的协同习惯神经元（供大脑下次优先复用）。
  5. **用户显式覆写**：当用户在对话中明确指定某手脚分工（如“以后前端都优先给 Claude Code”）或手动编辑 `SKILL.md` 时，立即更新对应器官节点并支持设置锁定/高优权重，防止夜间睡眠覆盖用户偏好。

---

## 7. 验收与交付标准

每完成一个 Phase，必须执行以下验收，不得跳过：

1. **自动化单测与架构门禁**：
   * 执行 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`，确保全部旧测试 + `test_architecture_guardrails.py` + 新增测试 100% 通过。
   * **Phase 1 必测用例**：
     * `tests/test_worktree_manager.py`：真临时 Git 仓库测试 worktree 创建、分支继承、diff 检查、正常合并、冲突检测、非 Git 仓库保护。
     * `tests/test_cli_subagent_runtime.py`：mock CLI 流式 JSONL 子进程测试日志卸载、`on_progress` 回调、超时强杀、高危拦截、合并审批通过与拒绝（拒绝后主分支零改动）、CLI 不可用报错。
   * **Phase 2 必测用例**：
     * `tests/test_cerebellum_orchestrator.py`：串行接力继承上游分支、双手并行各自改不同目录并共享 `board.md`、测试失败自动回打上限与红灯告警、并行合并冲突处理、统一合并审批。
   * **Phase 3 必测用例**：
     * `tests/test_organ_profile_evolution.py`：客观战绩落库、睡眠整理自动刷新定位画像与连招突触、被拒绝合并扣分、用户显式锁定不被睡眠覆盖、重启恢复游标。
2. **真实本机 CLI 端到端实测**：
   * 在独立临时 Git 仓库中，使用本机真实 `codex`、`claude`、`opencode` 分别执行至少 1 次真实编码任务，实测独立 worktree 产出、日志卸载、审批拒绝（主分支不变）与审批通过（主分支合并生效）。
   * 实测 1 次两只不同 CLI 手脚的串行接力或并行协同编排，验证 `board.md` 与最终统一审批合并。
3. **文档与架构笔记同步**：
   * 全部落地完成后，按 `AGENTS.md` 要求在 `.agents/notes/implemented/architecture/` 新增或更新架构笔记，分开写清“设计目标、代码已具备行为、实测证据、入口与失败行为”。
