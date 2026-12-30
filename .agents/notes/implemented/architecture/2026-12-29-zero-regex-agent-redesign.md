# 全仓库零正则（Zero-Regex）Agent 架构重构

## 1. 背景与设计目标

此前 `human_agent/` 仓库内累计存在 105 个文件、392 处正则（包含 113 处中文自然语言意图/回执/发现词正则和 11 处 Pydantic `pattern=` 约束）。这种做法存在两类根本缺陷：

1. **意图路由与同伴发现脆化**：用自然语言正则猜测用户是否在问“别的 agent”“历史对话”“纠错”或“挂心事项”，导致只要用户换一种自然说法（例如“别的 agent 你能看到吗？”），程序就在进入 LLM 前把在线同伴或工具过滤掉。
2. **解析逻辑与架构边界混杂**：结构化校验（ID、SHA-256、URL、Cron、命令参数、Markdown 围栏、Frontmatter）与文本清洗大量堆砌复杂正则，可读性差且存在回溯风险。

**设计目标**：
- 在整个 `human_agent/` Python 包中实现 **严格零 `import re`、零 `from re import ...`、零 `pattern=`**。
- 将语义理解、意图判断与同伴/工具选择交还给原生 LLM 上下文与 Tool Calling；程序侧只负责确定性边界（权限、审批、结构化状态、标识符字符集、AST/JSON/CSV/shlex 解析与安全闸门）。
- 通过 `tests/test_architecture_guardrails.py` 中的全仓库 AST 门禁永久锁定，防止正则回流。

## 2. 已落地架构变更与责任边界

### 2.1 同伴发现与 A2A 协作（Phase 1）
- `human_agent/core/peers/directory.py`、`human_agent/adapters/collaboration/unified.py`：移除 `_PEER_DISCOVERY_QUERY` 等发现词正则，新增 `PeerDirectory.directory_roster(...)`。只要存在在线同伴（含已配对的 A2A 远端），统一在 `online_peers` 元信息中呈现给总管模型，由模型按自然语义决定是直接介绍同伴还是调用 `ask_peer`。
- `human_agent/contracts/peer_models.py`、`human_agent/adapters/a2a/{protocol.py,store.py}`、`human_agent/adapters/peer_space/{settings.py,identity_crypto.py,ws_relay.py}`：全部标识符、URL、主机/端口、Ed25519 密钥与房间码校验改为 `urllib.parse`、`ipaddress` 与 `frozenset` 字符集校验。

### 2.2 总管决策、上下文与模型编解码（Phase 2）
- `human_agent/core/supervisor/{brain_loop.py,turn_coordinator.py,context_coordinator.py,desktop_builder.py,recall_helpers.py,organ_review.py}`：移除纠错/关注/月报硬编码规则正则；`prospective_available` 直接由观测子系统开关控制；数字/路径/Markdown 围栏解析全部改为确定性字符串扫描器。
- `human_agent/adapters/llm/openai_compat/{prompt_codec.py,observation_codec.py}`、`human_agent/adapters/llm/heuristic_brain/client.py`：移除全部 4 处 Pydantic `pattern=`（改用 `@field_validator` + 字符集函数），移除 `_CLAIMS_DONE`、`_ACTION_REQUEST` 等 NL 正则，保留结构化任务号伪造拦截（验证 `task_<8hex>` 是否真实存在于 `task_board` 或用户输入中）。

### 2.3 核心记忆、认知、验收、安全闸门与编排（Phase 3）
- `human_agent/core/memory/`、`core/cognition/`、`core/plasticity/`、`core/skill_evolution/`、`core/proactive/`、`core/goals/`：双时态事实槽、Markdown 同步块、回查切片、产物路径扫描、技能演化与习惯校验全部迁移为标准库确定性解析器（严格遵守 `core/cognition/` 模块集合冻结与 `core/` 零基础设施耦合门禁）。
- `human_agent/core/acceptance/`：移除 `packs.py` 中的正则引擎依赖，`AssertionRule` 支持 `text_contains` / `text_forbid`（字面量与 `fnmatch` 行通配）以及结构化标签 `numeric_tolerance`、`json_keys`、`csv_schema`、`python_ast_symbols`。
- `human_agent/core/spinal_guard/rules.py`：保留确定性高危指令拦截（`rm -rf`、SQL 删表、对外群发/转账等），改由 `shlex` 命令分词、短/长参数组合检查与嵌套 shell 子命令扫描实现。
- `human_agent/core/dynamic_organs/`、`core/evaluation/`、`core/orchestration/cerebellum.py`：全部 `Field(pattern=...)` 迁移为 Pydantic `AfterValidator`，所有 ID/预算/秘钥检测改为确定性字符扫描。

### 2.4 运行时适配器、存储、契约、API 与通道（Phase 4）
- `human_agent/adapters/subagent_runtime/`（17 文件）：`rg_search` 转为零拷贝字面量子串检索，CLI hook / Docker / Seatbelt / Worktree / 证据提取全部无正则化。
- `human_agent/adapters/{storage/sqlite,sleep,acceptance,credentials,embedding,experiments,mcp,sensors,skills}/`（19 文件）：SQLite FTS、Frontmatter 分隔、Git index 字节解析、传感器数字脱敏与休眠蒸馏解析全部改用标准库扫描器。
- `human_agent/contracts/`、`human_agent/dashboard/api/`、`human_agent/channels/`、`human_agent/bootstrap/app.py`（20 文件）：保留全部公开函数签名与旧数据库兼容，移除所有 `import re` 与 `pattern=`。

### 2.5 AST 架构门禁
- `tests/test_architecture_guardrails.py`：`test_zero_regex_across_entire_package` 遍历扫描 `human_agent/**/*.py`（342 个模块），静态禁止任何 `import re`、`from re import ...` 及调用级 `pattern=` 关键字参数。

## 3. 旧数据兼容与失败行为
- 所有 SQLite 表结构、`memory.db` / `brain.db` / `conversations.db` 与 `.human-agent/a2a.json` 保持向后兼容，无需迁移脚本。
- 安全闸门（`spinal_guard`）、路径越界防护、沙箱校验与结构化参数校验失败时仍直接抛出显式错误或进入审批挂起，不降级放行。

## 4. 实测验证证据
- **全仓库 AST 零正则扫描**：`human_agent/` 共 342 个 `.py` 文件，剩余 `import re` = **0**，剩余 `pattern=` = **0**。
- **架构门禁**：`tests/test_architecture_guardrails.py` 6/6 全绿（含冻结模块集、core 零耦合、包公开入口、大文件行数预算、零静默吞异常、全仓库零正则）。
- **核心与离线评测回归**：`test_architecture_guardrails` + `test_context_epoch` + `test_context_recall` + `test_brain_memory_feedback` + `test_eval_harness`（32/32 eval cases）+ `test_hcme_memory_engine` + `test_brain_defect_optimizations` + `test_brain_decision_format` 共 **120/120 通过**；`test_supervisor_v2` + `test_supervisor_state` + `test_organ_review` + `test_a2a_collaboration` + `test_peer_dispatch` + `test_peer_graph` 全绿。
- **网络/直连/沙箱专项复验**：在非网络隔离环境复验 loopback HTTP、A2A/mDNS/WebSocket 中继与原生隔离单测，并重启 `8765` 实机服务核验运行状态。

## 5. 2026-12-30 内容验收与证据边界

### 设计位置

2.0 图解第 1–3 页要求总管负责分派、专员负责执行。第 4–5 页要求学习依赖实际证据，审批独立于模型建议。本次改动把“是否满足用户要求”交给独立语义复核或用户本人，保留程序对审批、授权、执行、版本、出处和学习资格的约束。图解描述目标，下面列出现有实现和复验边界。

### 入口及责任

- 普通交付由 `bootstrap/acceptance_wiring.py` 装配，`core/supervisor/review_coordinator.py` 送交 `core/acceptance/pipeline.py`。桌面、Web 和 CLI 都使用该入口。执行失败、拒批、版本变化不能靠模型文字翻转。成功的文件、内容或明确要求进入只读复核。必选项始终包含原始请求，即便专员只提出了软偏好。
- `adapters/acceptance/judge_adapter.py` 复用现有 LangGraph 运行时。每次调用以单独任务号记录成功的读取事件，复核前后比对来源与产物。缺项、重复项目、无可定位证据、工具失败或同版本回读失败均不能据此确认内容通过。命令退出码和测试执行记录只能证明相应执行事实。仅读取状态或同伴调用可以结束，但无证据的内容验收仍是待核对，不计成功。
- 长期目标经 `GoalManager.scrutinize → inspect_claims → DeliveryReview.assess`。沿用目标的单独授权、材料清单与预算。只传当前步骤和已确认版本的原文、草稿，不传其他会话或专员的自评。新建计划默认人工验收。启用语义复核后，使用独立模型上下文和 Pydantic 结构化提议，检查草稿和每份材料的行号。最多 8 份来源、原文合计 24,000 字符、草稿 12,000 字符，超限或不支持的二进制转人工复核。第二次调用重新计入模型预算。
- 暂存修订需要额外勾选。有来源依据时，模型可提出一行替换，程序仅在获准的临时稿中应用提议。新上下文独立检查完整修订稿，通过后按原目标版本及会话代次确认发布，保留首次错误和修订回执。执行中止或版本漂移时不覆盖用户编辑。未暂存的工单仍可能先写文件，后续验收失败不会自动删除它。
- 普通交付的语义结果经 `GlobalDelivery.finish` 进入原有交付日志，软偏好不能代替必选要求。未获复核的内容不能形成成功信用。合并审批、拒绝投递、沙箱与系统级访问策略仍独立生效。

### 复核与学习的交界

总管把当次验收中有证据的偏好结论投影到临时字段 `OrganResult.reviewed_habits`。动态专员不提供这个字段，审批、工具调用和模型回包都不能自行写入学习资格。技能复盘和偏好权重使用同一批证据。软偏好被临时覆盖、缺项或未核实时，不会因为标题碰巧相同而记功，也不会阻断已满足用户硬要求的交付。旧的模板行工具仍可用于历史数据与派单前的模板选择，当前交付验收不调用它们决定内容通过。

约束范围为业务内容验收。程序仍负责来源路径、文件版本、授权、沙箱、结构化输出和收据校验。浏览器保留展示用的高亮与分词，操作系统保留 Seatbelt 文件访问策略。离线公开数据按预设标签统计，独立于被测模型。

### 迁移与复验

未新增数据库列。新计划的要求版本为 2，旧计划仍可显示。仅含路径或首两行短语的旧记录不再自动推进。旧模板授权记录仍保存在 SQLite，旧字段映射入口保持关闭。历史断言工具移至 `core/evaluation/`，仅供旧基准和离线对照。旧模拟回放使用显式的合成复核记录，不用于计算真实模型正确率。

[2026-12-30 评测记录](../../../../docs/qa/semantic-review-20261230/README.md)区分离线回归、真实模型、工作台和外部智能体。运行 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`。专项用例见 `test_semantic_acceptance.py`、`test_phase4_delivery.py`、`test_cognition_publish.py` 和 `test_weekly_report_session_root_causes.py`。
