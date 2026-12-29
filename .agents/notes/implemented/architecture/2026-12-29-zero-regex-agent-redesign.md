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
