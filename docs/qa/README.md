# Human Agent 全功能验收交接

**交付基线　2026-12-12 · 223 条功能用例 · 9 条设计目标 · 457 条自动化回归索引**

这是一套待执行的测试材料。所有首测和最终状态均为 `NOT_RUN`。拿到项目工作区和这个目录，即可开始。压缩包不含项目源码、模型密钥、历史数据库和本次测试结果。

## 直接转给测试 Agent

> 你是 Human Agent 的独立验收人员。请阅读项目根目录的 AGENTS.md 和本测试包 README.md，在包含本轮未提交修复的源码副本上执行验收。先核对源码基线，按照《准备与数据》搭建一次性环境，运行可用的自动化和构建检查，再跑 24 条首轮用例，随后完成其余所有可执行用例和独立设计目标评估。不要停在首轮，也不要只看代码推断通过。
>
> 只测试和记录，不修产品、不更改用例预期、不操作真实工作区或向外部收件人发送消息。需要真实模型、桌面、时钟或多实例的条目必须提供相应实测证据。缺条件时按项记 BLOCKED 并继续。有条件却未实现的设计目标记 GAP。失败必须给出可复现步骤、预期、实测和脱敏证据，首次失败保留，重试单列。
>
> 在独立结果目录交付《测试报告.md》、填好的《执行记录.csv》《自动化测试索引.csv》及 evidence/，同时交付一个包含这些文件的压缩包。报告按当前功能、设计目标、自动化三套口径分别统计，逐条说明阻塞和未执行范围。报告中的每个总数都要能从两份 CSV 复算。最后用中文告诉我哪些核心流程可用，哪些问题影响部署，以及报告和证据的位置。未实际完成的功能不要写通过。

## 开始前的版本检查

本包以 `main` 上 `42a160e` 加本地修复为基线。只取该提交会漏掉修复。请使用当前工作区实际文件制作独立副本。仅导出 Git 提交或只克隆远端无法保留这些修改。请在实际待测项目根目录运行 `git rev-parse HEAD`、`git status --short`，再按[准备与数据](准备与数据.md)校验 [351 个源码与测试文件](源码基线.sha256)。本包只列 SHA-256 和相对路径，不带源码。

文件一致即可按本基线验收。若确有差异，保留差异清单及实际版本，仍可执行适用用例，但结论须注明“其他版本”，不可当成本轮修复的签收。只有本包而无对应代码或可访问的待测部署时，先记录版本和入口阻塞，切勿生成虚构报告。

| 阅读顺序 | 文件 | 用法 |
|---|---|---|
| 1 | [准备与数据.md](准备与数据.md) | 启动、环境隔离、命令、测试输入、已知答案和采证方法 |
| 2 | [功能验收用例.md](功能验收用例.md) | 按模块查找操作、预期、证据和可复用测试定位 |
| 3 | [执行记录.csv](执行记录.csv) | 每条用例一行。复制后填写第 13 列起的结果，保留 ID 和原始预期 |
| 4 | [自动化测试索引.csv](自动化测试索引.csv) | 62 个文件共 457 个方法。按 unittest 标识对照首测、跳过与补跑 |
| 5 | [测试报告模板.md](测试报告模板.md) | 复制为测试报告，核对汇总、缺陷、覆盖缺口和复测结果 |
| 材料 | [fixtures/](fixtures/) | 只含合成数据。仅将 workspace 子目录复制为项目输入，其他材料按场景提供 |

## 建议执行顺序

1. **建立基线**　记录工作版本和可用环境，构建网页，启动隔离服务，保存自动化原始日志。缺少某一平台或模型时继续其余工作。
2. **首轮筛查**　从执行记录筛选“首轮筛查 = 是”，按 [24 条清单](功能验收用例.md#首轮筛查) 实施。先确认身份、隔离和审批，出现意外写入或外发时只停止相关有副作用的分支并保留证据。
3. **完整验收**　按照模块依次补齐 P0、P1、P2。每条检查全部分支，独立记录每个失败。完成一个模块就更新结果副本和证据索引。中途换 Agent 时按相同源码、环境和执行记录接续。
4. **设计差距与报告**　最后单列 GOAL 专项。汇总时检查每个 ID 唯一、证据可打开、数目平衡、首测失败可追踪。不要把历史验收记录复制为本轮实测。

### 本次修复优先回归

| 原风险 | 重点用例 | 关键判断 |
|---|---|---|
| 定时回复带出后续私聊 | IM-03 至 IM-05 | 用接收端完整序列证明普通消息零投递 |
| 删除后还能召回 | ERASE-01 至 ERASE-09、TASK-07 | 删除前有命中，删除、重启、复盘后均无命中，保留其他来源 |
| 桌面独立环境缺 MCP | DESK-01 至 DESK-04 | 在独立解释器或目标平台安装包启动，开发环境导入不能替代 |
| 停机卡在模型等待 | SES-10、SES-11、DESK-10 | 只发一次退出信号，记录实际退出耗时和残留进程 |
| 记忆库连接未释放 | SES-12 | 检查连接、资源警告与两个数据库完整性 |
| 会话排队和错误取消 | SES-03 至 SES-08 | 不同对话可并行、同对话保序、同号停止不串线 |

## 如何裁定

**优先级用于安排顺序。** P0 涉及核心可用性、审批、数据或隔离，P1 涉及重要业务分支和恢复，P2 涉及扩展、兼容或设计评估。用例优先级与实际发现的缺陷严重度分别登记。

| 方式 | 最低执行要求 |
|---|---|
| 网页实操、HTTP 接口 | 启动真实服务，用实际端口。网页项须操作浏览器并保留画面，不能仅请求接口 |
| 真实模型 | 经授权的真实模型，记录模型标识和请求结果。涉及界面的用真实工作台，涉及工具的要有执行证据。CHECK-04 可用仓库评测入口 |
| 受控回归 | 运行对应单测、临时夹具或可控时钟。现有单测只覆盖部分断言时补测差额，写清模拟对象 |
| 实机命令、原生桌面 | 实际运行相应命令、驱动或目标系统安装包，独立记录不同平台，不能互相替代 |
| 真实时钟、双实例 | 真实触发时间或两个独立工作区，保存同一事项的双端或跨重启凭据。CLI、周期与同伴任务使用指定测试模型 |
| 模拟收件 | 用本地受控接收端或 MockTransport，仅判业务投递与隔离。不能声称验证了真实第三方送达 |
| 基准测量 | 保留生成规则、样本数、原始序列、公式和环境，不能用单条跑分代表总体 |

### 状态、缺陷和证据

| 执行状态 | 何时使用 |
|---|---|
| PASS | 所有分支的预期均有对应实测证据，且无矛盾。仅看到接单、HTTP 200、消息已回复或任务已触发都不充分 |
| FAIL | 已测到任一不符合预期的行为。当前功能的已承诺入口缺失也算失败。关联缺陷 ID 并保留首个反例 |
| BLOCKED | 无可用平台、许可证、授权、依赖或稳定进入指定分支的条件。写清尝试、缺什么、影响及恢复后应执行哪一步 |
| GAP | 仅用于 GOAL 中设计提出但目标版本没有的入口或能力。记录核对过的版本、界面或源码位置 |
| NA | 有明确的交付范围依据排除了该项。缺设备、测试不便或没时间不能记 NA |
| NOT_RUN | 尚未尝试。收尾时仍存在必须列出原因，不得视为通过 |

一个条目有多个分支时，分支另记明细。已有失败优先记 FAIL，无失败但关键步骤无法完成记 BLOCKED。设计专项含未实现分支时单独说明，不能用其他分支通过冲抵。复测必须保留首次结果，新版本修复并完整复验后方可更新最终状态。相同版本偶发失败、重试才通过，仍列为不稳定失败，给出成功次数与总次数。

- 每条记录至少保存实际输入或夹具编号、可观察的结果、运行时间和一处证据。路径以结果目录为起点，例如 `evidence/SES-05/events.json`。同一份日志覆盖多项时写明方法全名、行号或唯一请求编号。不要把“符合预期”当实际结果。
- 对真实模型按事实、约束、引用、工具副作用判定，允许等价措辞。需要精确 JSON、编号、路径或数字的按字面核对。未触发目标分支先记录实际反应，再用新副本复现。明确功能请求被错误处理记 FAIL，单纯无法构造所需前提记 BLOCKED。不能以模拟通过代替真实模型结果。
- 每个失败关联 `BUG-001` 这类稳定编号。同一根因可关联多个用例，单独统计失败用例数和去重缺陷数。S0 为越权、数据丢失、错误外发等严重风险，S1 为主流程不可用或结果严重错误，S2 为存在可用绕行的功能问题，S3 为轻微体验或文案问题。
- 结果副本的“最终状态”必须填写。无复测时复制首测结果。有复测时同时填写复测版本和证据，不得删除首测列。自动化索引的原始状态独立使用 PASS、FAIL、ERROR、SKIP、NOT_RUN。对照日志时将 `方法名 (模块.类.方法名)` 归一为完整标识，保留带子测试参数的失败条目。

## 统计及结论

当前功能和设计目标都按各自唯一 ID 汇总。两组分别满足 `总数 = PASS + FAIL + BLOCKED + GAP + NA + NOT_RUN`。当前功能组 GAP 应为 0。执行率按 `(PASS + FAIL) ÷ (总数 − NA)`，已执行通过率按 `PASS ÷ (PASS + FAIL)`。分母为 0 时填“无可计算样本”。同时展示阻塞、未实现、未执行的绝对数量。457 条自动化方法和模型评测场景分别列出，不与上述分母相加，不把重复跑算作新增通过。

建议按测试证据给出结论。存在未关闭 S0、S1 或核心审批/数据隔离失败时建议暂缓。关键 P0 或目标平台证据缺失时写“证据不足”，分别说明哪些环境已验证。其余可按实际覆盖写“限定范围通过”或“通过”，注明依据和未关闭事项。这是测试包的建议口径，未替项目设立发布政策。

## 2026-12-23 开源基准修复与跨模块架构说明

详见 [oss-benchmark-report.md](oss-benchmark-report.md)（24 题全通过，同模型对比 Claude Code / OpenCode / Codex）。本轮跨模块变更边界如下：

- **入口与责任边界**：
  - `bootstrap/app.py` 统一将 `brain.db`、`memory.db`、`shadow.db` 及其 `-wal/-shm/-journal` 纳入 `protected_paths` 与 `WorktreeManager.managed_paths`；默认开启 `HUMAN_AGENT_FAST_REVIEW=1`（设 `0` 可关闭）。
  - `adapters/subagent_runtime/command_sandbox/native_os.py` 与 `workspace.py` 负责 OS 级命令隔离与受保护文件边界；Linux 按线程（`ps -eLo ruid=`）计算 `RLIMIT_NPROC`，macOS Seatbelt 保持 `(deny process-fork)` 仅追加提示。
  - `adapters/subagent_runtime/langgraph_runner/`（`runner.py`、`evidence.py`、`code_runtime.py`）负责精确 `source_needed` 自动确认（`code_change` 免冗余 `confirm_task_source`）、瞬态 EOF 重试、步数预算软着陆与错误轨迹保留、`code_change_verification`（写入后有效通过测试提取）、不可变快照复验与 1 次工作树内自修复。
  - `adapters/subagent_runtime/builtin_tools/`（`toolset.py`、`structured_edits.py`）提供 `max_depth=1..3` 目录树、进程内零拷贝 `rg_search`、`1~250` 行 / `12000` 字符切片与带行号/匹配次数的补丁失败提示。
  - `core/cognition/delivery.py` 与 `core/supervisor/organ_review.py` 保持既有验收与快速直出契约，支持 `.html/.svg/.py/.yaml` 与多文件 `document_readbacks`；`adapters/llm/openai_compat/prompt_codec.py` 区分已知文件接力（`dispatch_plan`）与开放式目录盘点（`dispatch_organ`）。
- **失败行为与旧数据兼容**：所有修复均为向后兼容的增量调整，不改动 SQLite 表结构，不放宽 AST 架构门禁及安全测试；Linux `bwrap` 线程预算已在单测覆盖，Linux 实机复验仍待补跑。
- **验证命令**：
  - `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`
  - `env -u OPENAI_API_KEY .venv/bin/python scripts/eval_harness.py --mode offline`
  - `.venv/bin/python scripts/eval_oss_benchmarks.py --agent human_agent --suite all24`

## 2026-12-24 专员过程说明持久化与回答可见性

- **入口与责任边界**：
  - `adapters/subagent_runtime/langgraph_runner/runner.py` 与 `adapters/subagent_runtime/cli_runner/runtime.py` 在发起工具调用前将已流式生成的可见中间说明（剔除 `<think>` 并经 `sanitize_deliverable_text` 脱敏，上限 1200 字）发出为 `kind: "note"`；LangGraph 侧随后调用 `reset_draft()` 避免与实时草稿框重复，CLI 侧仅维护内部缓冲不额外发送 `text_delta` reset。
  - `core/supervisor/dispatch_coordinator.py` 将 `note` 写入 `ActiveTaskItem.feed`（`contracts/decision_models.py` 保留上限从 40 提升至 60，并在合并更新时保留 `text`）。
  - `dashboard/api/workspace.py`（`display_tool_step`）对 `note` 单独做 `sanitize_tool_preview` 投影；`dashboard/api/server.py`（`_project_task_stream`）将其持久化到 SQLite `workspace_turns`，刷新/重放可完整恢复。
  - `web/src/components/chat/StepTimeline.tsx` 与 `SpecialistInlineCard.tsx` 在执行时间线中交错渲染 `kind: "note"` 的专员说明（不计入工具步数），压缩步骤列表高度（`max-h-64`），默认展开「专员回答」并在流式输出时自动滚到底部；无独立下方回复时完成态保持卡片展开。
- **失败行为与旧数据兼容**：不含 `kind: "note"` 的旧 SQLite 记录继续走原 `tool` 分支渲染；`note` 文本为空时直接丢弃。
- **验证命令**：
  - `cd web && npm run typecheck && npm run build`
  - `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`

## 2026-12-24 无上限 CoW 快照与任务级改动回滚

- **入口与责任边界**：
  - `adapters/subagent_runtime/command_sandbox/workspace.py` 移除 `_MAX_SNAPSHOT_BYTES`（64 MiB）与 `_MAX_SNAPSHOT_ENTRIES`（5000）硬上限，新增 `output` 排除目录（与 `.gitignore` 对齐），并通过 `clone_fd_cow` 在 macOS APFS 使用 `fclonefileat`、在 Linux Btrfs/XFS 使用 `FICLONE` 创建独立写时复制快照（`st_nlink == 1`），不支持时流式回退。`snapshot_worktree.py` 同步移除 `_read_file` 的 64 MiB 读取上限。
  - `adapters/subagent_runtime/command_sandbox/rollback.py`（通过包入口导出 `WorkspaceRollbackStore` 与 `RollbackConflictError`）将任务前/后文件快照存入受保护的 `.git/human-agent-rollbacks/`（非 Git 目录为 `.human-agent/rollbacks/`，含内容寻址 `blobs/` + `tasks/<task_id>.json`）。`builtin_tools/toolset.py`（`write_workspace_file` / `apply_patch`）、`worktree.py` 与 `snapshot_worktree.py`（`merge_to_main`）自动记录回滚检查点。
  - `dashboard/api/server.py` 在 `_display_turn` 附带 `rollback` 摘要；`routes_sessions.py` 提供 `POST /api/tasks/<task_id>/rollback`（`404` 无记录 / `409` 人工修改冲突 / `200` 成功）。前端 `SpecialistInlineCard.tsx` 与 `SpecialistLivePane.tsx` 展示「回滚改动」按钮与「已回滚」徽章。
- **失败行为与旧数据兼容**：任务结束后文件被手动修改时默认返回 `409` 冲突清单，仅在用户确认 `force=true` 后强制覆盖；Git 合并回滚仅当当前 `HEAD == git_after_sha` 时执行 `git reset --mixed`，避免误伤后续提交。旧任务无回滚 manifest 时 `rollback` 字段省略，不影响历史记录读取。

## 2026-12-24 开源 Agent 专用基准评测（v1 → v2 → v3 演进）

详见 [agent-benchmark-report.md](agent-benchmark-report.md)（评测入口 [`scripts/eval_agent_benchmarks.py`](../../scripts/eval_agent_benchmarks.py)，数据 `data/logs/eval/agent_benchmarks_latest.json`、`agent_benchmarks_v2.json`、`agent_benchmarks_v3.json`）。本轮累计完成工作区 `alias_roots` 归一化、worktree `document_readbacks` 重绑定、输入限定型英文只读豁免、`write_binary_file`（Base64 校验/覆写/回滚/SHA-256 回执）、二进制 `confirm_task_source` 解锁、macOS Seatbelt `sysctl-read`/`DEVELOPER_DIR`/`GIT_CONFIG_NOSYSTEM`/只读 `HUMAN_AGENT_SANDBOX_PYTHON`、`strip_env_prefix` 测试命令识别、以及 HCME v2 FTS5 英文停用词过滤与聚焦摘录回退（全量单测 **`1072 / 1072 OK, skipped=13`**，含 [`tests/test_agent_benchmark_fixes.py`](../../tests/test_agent_benchmark_fixes.py) 13 条回归与 `test_architecture_guardrails` `5/5 OK`）：

- **BFCL v4 Memory（`customer` 30 题）**：`5/30` (`16.7%`) → `22/30` (`73.3%`) → **`24/30` (`80.0%` 严格 / `26/30 = 86.7%` 语义，中位 `17.38s → 7.14s`)**；零误派、零澄清、零误触发审批、全英文回复。
- **Terminal-Bench 2（6 题官方测试）**：`1/6` (`16.7%`) → `2/6` (`33.3%`) → **`3/6` (`50.0%`)**（`log-summary-date-ranges` `2/2`、`regex-log` `1/1`、`constraints-scheduling` `3/3` 全部 **`status=completed`** 通过）。
- **SWE-bench Verified（4 题 Oracle 校验）**：端到端 `0/4`（v3 已在 Seatbelt 内跑通真实 Python 3.11 `pytest`；待优化 `_discover_test_command` 优先 `pytest` 而非 `unittest`）；v2 未合并补丁 `pytest-dev__pytest-10081` 经独立 Python 3.11 验证达 **`F2P 1/1` + 归一化 `P2P 63/63`**。
- **验证命令**：
  - `cd web && npm run typecheck && npm run build`
  - `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`

## 2026-12-24 失败命令诊断保留与沙箱断网早停提示

- **入口与责任边界**：
  - `adapters/subagent_runtime/langgraph_runner/runner.py` 在 `expected_result in {"command", "tests"}` 且退出码非 0 时仍回传 `structured_findings` 与 `deliverable_text`（保留 `success=False` 与事实性 `command_summary`）。
  - `core/supervisor/dispatch_coordinator.py` 与 `review_coordinator.py` 在非审批拒绝、非安全拦截、非合并失败的情况下，将事实失败头（如「任务未完成。命令退出码 1。」）与专员诊断正文一并呈现（同时拦截含内部协作路径的正文）。
  - `adapters/subagent_runtime/command_sandbox/native_os.py` 识别 DNS / `curl` 退出码 6 断网失败后追加可操作的离线/临时 `HOME` 提示；`organs/code_hands/SKILL.md` 同步补充早停指引，避免在断网沙箱内反复重试。
- **验证命令**：
  - `env -u OPENAI_API_KEY .venv/bin/python -m unittest tests.test_organ_review tests.test_native_sandbox tests.test_specialist_runtime_stream tests.test_architecture_guardrails tests.test_cow_snapshot_and_rollback -v`
  - `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`
