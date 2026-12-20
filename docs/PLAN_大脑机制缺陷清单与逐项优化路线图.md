# Human Agent 大脑机制缺陷清单与逐项优化路线图

> **创建日期**：2026-12-20  
> **工作区基线**：基于 `f5b22d7` 及工作区已有 2026-12-20 大脑六项优化未提交改动（增量演进，不回滚现有修改）。  
> **设计依据**：《Human Agent 类脑设计图解 2.0（神经元大脑与躯体版）》第 1–7 页、《第四阶段图解》及 `AGENTS.md`。  
> **表述约定**：全文严格区分 **PDF 设计目标**、**当前代码已具备行为** 与 **实测证据边界**。

---

## 一、总览与逐项进度

| 编号 | 缺陷摘要 | 对应源码 / 证据位置 | 目标方案 | 状态 | 验证证据 |
| --- | --- | --- | --- | --- | --- |
| D0 | `ProactiveCoordinator.on_cron_tick` 引用未定义变量 `b` 触发 `NameError` | `human_agent/core/supervisor/proactive_coordinator.py:57` | 补齐 `b = self._brain` 绑定并增加回归测试 | `[x]` | `test_d0_on_cron_tick_dispatches_observation` 通过 |
| D1 | 高阶验收/纠错/方法学习高度窄域模板化，缺少开放域可编程验证与非退化局部补丁 | `human_agent/core/acceptance/checks.py`、`documents.py`、`cognition/recipes.py`、`cognition/learning.py`、`cognition/global_growth.py` | 引入 `VerificationContract`（Verification-as-Code，纯标准库零 `eval`/`exec`）、`DomainVerifierPack` 插件注册表、`apply_targeted_patch` 唯一命中补丁与 `verify_non_regression_patch` 非退化门禁 | `[x]` | `test_d1_verification_contract_rules`、`test_d1_targeted_patch_and_non_regression_gate`、`test_d1_acceptance_verifier_and_domain_pack` 均通过 |
| D2 | 多脑并行与主控膨胀（`brain_loop.py` 2,758 行、两套双时间事实、五套平行知识管道） | `human_agent/core/supervisor/brain_loop.py`、`core/memory/engine.py`、`core/cognition/service.py`、`core/plasticity/`、`core/skill_evolution/` | 新增 `ProceduralKnowledgeItem` / `UnifiedFactSummary` 契约与 `UnifiedKnowledgeIndex` 只读统一视图（零表迁移）；抽离 `ReviewCoordinator` 瘦身 `brain_loop.py`（2,758 → 2,472 行，净减 286 行） | `[x]` | `test_d2_unified_knowledge_index_and_fact_conflicts` 与 AST 架构门禁 2/2 通过 |
| D3 | 学习停留于“事后兜底”，未转化成“事前首轮通过率”，且缺三组消融评测基准 | `docs/qa/第七阶段增强版与第八阶段实测.md`（四组首稿均 9/36）、`core/supervisor/brain_loop.py` | 新增 `PreDispatchIntuitionCompiler`（System 2 → System 1 事前直觉包）并接入派单前装配（受 `HUMAN_AGENT_PRE_DISPATCH_INTUITION` 控制，写入 `routing["intuition_prompt"]` 保持 `ticket.instruction` 不可变）；新增三组消融评测器与 `scripts/eval_ablation.py` | `[x]` | `test_d3_intuition_compiler_and_supervisor_toggle`、`test_d3_three_arm_ablation_metrics`、`test_spinal_hold_preserves_request_and_rewritten_ticket` 与 `scripts/eval_ablation.py` 均通过（合成基准） |
| D4 | 门禁与授权摩擦过高导致日常样本长期为 0、统计门槛空转 | `docs/qa/全局认知机制整合实测.md`（31 会话历史决策事件为 0）、`core/cognition/development.py` | 新增 `TrustTier` 四层渐进式信任与 `TrustPolicyEngine`（TIER_3 永不绕过硬审批）；新增零副作用、脱敏、可一键清理的 `ShadowDeliveryObserver` | `[x]` | `test_d4_trust_tiers_and_shadow_observer` 通过 |
| D5 | 显著性门控固定线性权重、事实槽位局限于预置中文正则词典 | `human_agent/core/proactive/salience_gate.py`、`calibrator.py`、`core/memory/fact_slots.py`、`engine.py` | 新增 `SalienceWeights` 与 `ThresholdCalibrator.calibrate_weights` 有界反馈校准；新增 `StructuredFactProposal` 与程序门禁保护的开放式结构化事实槽位写入 `HippocampalMemoryEngine`（无真实 episode 时传 `None` 走项目作用域双时间失效） | `[x]` | `test_d5_adaptive_salience_weights`、`test_d5_open_structured_fact_slots_and_safety_gates` 通过 |

状态标记：`[ ]` 待实施 · `[~]` 实施中 · `[x]` 已完成并验证

### 实测汇总（2026-12-20）

- **全量回归**：`env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`（允许本机 loopback 与 macOS 原生沙箱）—— **983 项运行，970 项通过，13 项按平台/Docker 开关跳过，0 失败，0 错误（115.162s）**。
- **AST 架构门禁**：`tests/test_architecture_guardrails.py` 2/2 通过（`core/` 零基础设施耦合、跨包调用均走 `__init__.py` 公开入口）。
- **合成三组消融基准**（`scripts/eval_ablation.py --output /tmp/human-agent-ablation.json`，仅验证机制链路与回归防护，**不代表真实 30 天生产收益**）：
  - `bare_baseline`：首轮通过 `0/4 (0.00%)`，最终通过 `0/4 (0.00%)`，平均额外 Token `0.0`
  - `post_hoc_only`：首轮通过 `0/4 (0.00%)`，最终通过 `4/4 (100.00%)`，触发修订 `4`，非退化拦截 `3`，平均额外 Token `0.0`
  - `intuition_full`：首轮通过 `4/4 (100.00%)`，最终通过 `4/4 (100.00%)`，触发修订 `0`，非退化拦截 `3`，平均额外 Token `34.75`
- **关键改动文件**：
  - D0：`human_agent/core/supervisor/proactive_coordinator.py`
  - D1：`human_agent/contracts/acceptance.py`、`human_agent/ports/acceptance.py`、`human_agent/core/acceptance/packs.py`、`human_agent/core/acceptance/checks.py`、`human_agent/adapters/acceptance/verifier.py`
  - D2：`human_agent/contracts/cognition.py`、`human_agent/core/cognition/knowledge_index.py`、`human_agent/core/supervisor/review_coordinator.py`、`human_agent/core/supervisor/brain_loop.py`
  - D3：`human_agent/contracts/cognition.py`、`human_agent/core/cognition/intuition.py`、`human_agent/core/evaluation/ablation.py`、`scripts/eval_ablation.py`、`human_agent/core/supervisor/brain_loop.py`
  - D4：`human_agent/contracts/cognition.py`、`human_agent/core/cognition/trust_tiers.py`、`human_agent/core/cognition/shadow.py`、`human_agent/core/supervisor/review_coordinator.py`
  - D5：`human_agent/contracts/proactive_models.py`、`human_agent/core/proactive/salience_gate.py`、`human_agent/core/proactive/calibrator.py`、`human_agent/core/memory/fact_slots.py`、`human_agent/core/memory/engine.py`
  - 测试：`tests/test_brain_defect_optimizations.py`

---

## 二、逐项缺陷分析与优化设计

### D0：定时巡检回调 `on_cron_tick` 运行时 `NameError`

- **PDF 设计目标**：《类脑设计图解 2.0》第 5 页要求定时巡检与感觉滤网持续稳定运行，低风险巡检静默记账、异常即时上报。
- **当前代码行为**：`human_agent/core/supervisor/proactive_coordinator.py` 中 `on_cron_tick` 第 57 行调用 `await b._on_observation(...)`，但函数体内缺少 `b = self._brain` 定义，一旦触发定时巡检会直接抛出 `NameError`。
- **实测证据边界**：此前 `ProactiveWorkflowTests` 未直接触发 `on_cron_tick` 路径，故全量测试未拦截该问题。
- **重构设计**：在 `on_cron_tick` 首行补齐 `b = self._brain`。
- **回退与兼容策略**：最小单行修复，零接口变更。
- **验收标准**：单测直接调用 `ProactiveCoordinator.on_cron_tick` 能正常构造并投递 `OBSERVATION_RECEIVED` 事件，无 `NameError`。

---

### D1：高阶验收、纠错与方法学习高度窄域模板化

- **PDF 设计目标**：《第四阶段图解》第 1–6 页要求每条关键要求具备独立可核对证据，明确错误可在临时副本最小范围修订并复验整份产物，且经验可跨领域迁移。
- **当前代码行为**：
  - `recipes.py` 仅支持 `amount`、`duration`、`weight` 三种单位；
  - `learning.py` 绑定 `monthly-citation-screen-v1`；
  - `global_growth.py`、`checks.py`、`documents.py` 大量依赖特定中文业务正则（月报、订单、Mermaid、技术/研究报告）。
- **实测证据边界**：《全局认知机制整合实测》中 A6 回归真实复现了“模型修订时改对标题 20，却删掉图内已有数字 20”，说明缺乏面向一般产物的非退化修订门禁。
- **重构设计**：
  1. 在 `contracts/acceptance.py` 新增 `AssertionRule`、`VerificationContract`、`TargetedReplacement` 冻结契约，支持 `file_nonempty`、`line_count`、`regex_match`、`regex_forbid`、`json_keys`、`csv_schema`、`python_ast_symbols`、`numeric_tolerance`、`source_contains`、`command_exit_zero` 等安全确定性规则。
  2. 在 `ports/acceptance.py` 新增 `DomainVerifierPack` 协议，使领域校验可插件化注册而不侵入 `checks.py`。
  3. 新建 `core/acceptance/packs.py`，提供纯标准库零 `eval`/`exec` 的 `evaluate_contract`、`VerifierPackRegistry`、`apply_targeted_patch`（唯一命中校验，保留未触及字节）及 `verify_non_regression_patch`（对比修订前后，拦截任何从 `passed` 退化为 `failed`/`unknown` 的修订）。
  4. 在 `checks.py::evaluate()` 与 `adapters/acceptance/verifier.py::AcceptanceVerifier` 中以可选参数方式接入，100% 保留原有验收链路行为。
- **回退与兼容策略**：未携带 `spec["contract"]` 且未注册新 Pack 的旧工单与旧回执完全走原有路径，零 Schema 变更。
- **验收标准**：涵盖 JSON/CSV/Python AST/正则/数值容差/命令退出码合约验收、插件化 Pack、唯一命中补丁及 A6 类退化修订拦截测试全部通过，且原有 4–8 阶段测试零回归。

---

### D2：多脑并行与主控膨胀

- **PDF 设计目标**：《类脑设计图解 2.0》第 1–3 页定义“Supervisor 保持轻巧清醒，一切经验统一在轻巧的神经元图谱上按需点亮”。
- **当前代码行为**：
  - `human_agent/core/supervisor/brain_loop.py` 膨胀至 2,758 行；
  - “双时间事实”分散在 `core/memory/engine.py`（`BiTemporalEdge`）与 `core/cognition/service.py`（`decision_events("fact")`）；
  - “程序性知识/经验”分散在习惯神经元（`plasticity`）、工作流技能（`skill_evolution`）、引文技能（`cognition/learning.py`）、核对方法（`cognition/recipes.py`）和交付提示（`cognition/global_growth.py`）。
- **实测证据边界**：`brain.db`（56 表）与 `memory.db`（11 表）已有历史用户数据，不宜通过破坏性迁表合并底层存储。
- **重构设计**：
  1. 在 `contracts/cognition.py` 新增 `ProceduralKnowledgeItem` 与 `UnifiedFactSummary`。
  2. 新建 `core/cognition/knowledge_index.py` 提供 `UnifiedKnowledgeIndex`：只读聚合四类程序性知识（按作用域过滤、去重、相关性排序、自动剔除与用户显式指令冲突项）与两套双时间事实（检测跨层值冲突并标记 `conflicts`）。
  3. 参照 `ProactiveCoordinator` 模式，新建 `core/supervisor/review_coordinator.py` 抽离 `SupervisorBrain` 的结果审查、经验结算与结果交付逻辑，主类保留同名薄委托以确保测试向后兼容。
- **回退与兼容策略**：底层 SQLite 表结构零修改；旧会话与外部调用 `SupervisorBrain` 方法签名不变。
- **验收标准**：`brain_loop.py` 净减少 ≥ 250 行；`UnifiedKnowledgeIndex` 能聚合四类知识、拦截冲突规则并识别跨层事实冲突；AST 门禁与全部旧测试通过。

---

### D3：学习停留在“事后纠错”，缺少事前直觉内化与三组消融评测

- **PDF 设计目标**：《第四阶段图解》第 1、4、7、10 页要求把核验结果用于下一次决策，让同类任务第二次交给系统时少解释、少纠错，并通过配对对照证明收益。
- **当前代码行为**：学习规则主要用于提交后验收/纠错提醒，尚未在派单前编译为统一的轻量提示与反例自查清单。
- **实测证据边界**：《第七阶段增强版与第八阶段实测》月报回放中，B/C/D/H 四组首稿通过率全部为 `9/36`，自动学习组（C）的收益全部来自事后修补。
- **重构设计**：
  1. 在 `contracts/cognition.py` 新增 `IntuitionPack`（`render_prompt_block()` 无内容时返回空串，确保零经验零额外 Token）。
  2. 新建 `core/cognition/intuition.py` 实现 `PreDispatchIntuitionCompiler`，将已验证知识与专员近期高频失败检查项有界编译（默认 `max_chars=600, max_items=5`），输出 `applied_item_ids` 供事后追踪。
  3. 在 `brain_loop.py` 派单准备阶段接入（受环境变量 `HUMAN_AGENT_PRE_DISPATCH_INTUITION` 控制，默认开启，设 `0` 可关闭），并在 `get_status_snapshot()` 暴露开关状态。
  4. 新建 `core/evaluation/ablation.py` 与 `scripts/eval_ablation.py`，实现 `bare_baseline`、`post_hoc_only`、`intuition_full` 三组配对消融评测。
- **回退与兼容策略**：设置 `HUMAN_AGENT_PRE_DISPATCH_INTUITION=0` 即可一键关闭事前直觉注入。
- **验收标准**：单测验证零经验零 Token、预算截断、开关控制及三组消融指标计算；实跑 `scripts/eval_ablation.py` 输出 JSON 报告（明确标注为合成基准，不冒充真实 30 天收益）。

---

### D4：门禁与授权摩擦过高导致日常样本长期为 0

- **PDF 设计目标**：《类脑设计图解 2.0》第 4–5 页强调低风险动作静默记录、高危动作硬拦截挂起审批，在安全前提下自然运转学习飞轮。
- **当前代码行为**：高阶能力依赖多层显式开关与逐文件逐行授权，普通日常使用难以产生学习与校准样本。
- **实测证据边界**：《全局认知机制整合实测》中正式工作区 31 个会话、71 轮对话的历史决策事件为 `0`，使需要 5–20 条样本的元认知校准长期处于空转状态。
- **重构设计**：
  1. 在 `contracts/cognition.py` 新增 `TrustTier`（`TIER_0_OBSERVE` / `TIER_1_ADVISORY` / `TIER_2_REVERSIBLE_WRITE` / `TIER_3_IRREVERSIBLE`）与 `TrustDecision`。
  2. 新建 `core/cognition/trust_tiers.py` 实现 `TrustPolicyEngine`，确保 TIER_0 静默只读积攒元数据样本，TIER_1 提供建议，TIER_2 需会话级可撤销写入授权，TIER_3 **永远**要求显式逐步审批。
  3. 新建 `core/cognition/shadow.py` 实现 `ShadowDeliveryObserver`，在不改写产物、不自动晋升规则、不保存未授权原文的前提下记录脱敏元数据，支持 `summarize_gaps(min_samples=3)` 与按会话/根任务 `purge()`。
- **回退与兼容策略**：默认零副作用，不改变任何审批红线；可通过 `HUMAN_AGENT_SHADOW_OBSERVER=0` 关闭影子观察。
- **验收标准**：验证四级信任策略（尤其 TIER_3 拒绝绕过）以及影子观察器的脱敏记录、薄弱项聚合与一键清理能力。

---

### D5：显著性门控固定线性权重与事实槽位硬编码正则

- **PDF 设计目标**：《类脑设计图解 2.0》第 2、4 页强调基于客观结果与用户反馈动态调整权重；主动感知设计要求逐步适应用户注意力偏好。
- **当前代码行为**：
  - `SalienceGate.evaluate` 硬编码 `0.45 * prior + 0.30 * intention + 0.25 * energy`；
  - `FactSlotRegistry` 仅靠预置中文槽位与正则匹配。
- **实测证据边界**：固定权重无法根据用户对某类提醒的持续采纳/忽略动态调整特征侧重；预置槽位遇到未登记的新技术或业务决策字段会直接漏抽。
- **重构设计**：
  1. 在 `contracts/proactive_models.py` 新增 `SalienceWeights`（每项限制在 `[0.15, 0.70]` 且归一化为 `1.0`）。
  2. `SalienceGate.evaluate` 增加可选 `weights` 参数（默认 `0.45/0.30/0.25` 保持 100% 兼容）；`ThresholdCalibrator` 新增 `calibrate_weights()` 根据反馈有界微调。
  3. 在 `core/memory/fact_slots.py` 新增 `StructuredFactProposal` 与 `FactSlotRegistry.validate_proposal()` / `normalize_open_slot()`，允许任意合法命名空间槽位（`pref:<slot_key>`），但由程序强制拦截非用户发言、疑问/假设/引用语境、否定语境及低置信度提议。
  4. 在 `core/memory/engine.py` 新增 `HippocampalMemoryEngine.apply_structured_fact()`，通过门禁后走双时间边失效/写入并联动 `invalidate_workspace_summaries()`。
- **回退与兼容策略**：未传自定义 `weights` 与未调用开放槽位写入时与原行为完全一致，零 Schema 迁移。
- **验收标准**：验证默认权重兼容、反馈有界归一化防漂移、开放槽位安全门禁拦截与双时间旧值失效联动。

---

## 三、待长期验证的证据边界

完成本路线图的代码与自动化测试后，仍需以下现实证据才能解除 `HOLD` 结论：
1. 在真实日常工作流下积累 ≥ 30 个自然日观察及末次交付后 ≥ 7 天随访。
2. 用真实任务集在等 Token / 等时间预算下跑独立盲评，对比极简基线、仅事后验收与完整事前直觉机制。
3. 跨平台（Linux Bubblewrap / Windows 原生沙箱）实机复验。

---

## 四、Phase B1 + B2 运行时全链路接线与真实模型隔离复验（2026-12-20）

| 批次 | 接线内容 | 关键改动文件 | 验证证据 |
| --- | --- | --- | --- |
| **Phase B1 · D3** | 将 `intuition_prompt` 挂载进 `TaskContextPack` 并由 `render()` 输出，使 LangGraph 与 CLI 专员执行器自动接收事前直觉包，同时保持 `ticket.instruction` 不可变 | `contracts/orchestration_models.py`、`core/supervisor/brain_loop.py` | `test_b1_d3_intuition_reaches_task_context_pack_render` 通过 |
| **Phase B1 · D4** | 新增 `ShadowObservationStore` 端口与独立轻量 `SQLiteShadowStore`（`shadow.db`，**不改动 `brain.db` / `memory.db` 表结构**）；新增工作台接口 `GET /api/shadow` 与 `POST /api/shadow/purge` | `ports/cognition.py`、`adapters/storage/sqlite/shadow.py`、`core/cognition/shadow.py`、`bootstrap/app.py`、`dashboard/api/server.py` | `test_b1_d4_shadow_store_persists_across_restart_and_http_api`、`test_existing_database_gains_only_three_tables_and_keeps_data` 与真实重启复验通过 |
| **Phase B2 · D1** | 在 `DeliveryReview` 修订复验与 `CerebellumOrchestrator._audit_bundle` 接入非退化门禁（拦截修订后原有通过项退化）；新增可选 `compile_contract_from_text` 确定性编译 JSON/CSV/Python AST 合约 | `core/goals/evidence.py`、`core/orchestration/cerebellum.py`、`core/acceptance/requirements.py` | `test_b2_d1_contract_compiler_and_cerebellum_non_regression` 与真实模型 JSON 合约首轮验收通过 |
| **Phase B2 · D5** | 在 `attention_thresholds` 复用 `source_kind='salience_weights'` 持久化自适应权重（零 Schema 变更，排除 `attention_overrides` 界面列表）并由 `ProactiveCoordinator` 读取；新增 `extract_open_fact_proposals`（惰性中文键名正则 + `validate_proposal` 门禁）接入 `ingest_episode` | `contracts/proactive_models.py`、`core/proactive/salience_gate.py`、`adapters/storage/sqlite/proactive.py`、`core/supervisor/proactive_coordinator.py`、`core/memory/fact_slots.py`、`core/memory/engine.py` | `test_b2_d5_proactive_salience_weights_persist_and_exclude_overrides`、`test_b2_d5_ingest_episode_extracts_open_fact_slots_and_invalidates` 通过 |

### 全量测试与隔离真实模型复验结果

- **全量单元测试**：`env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`（允许本机 loopback 与 macOS 原生沙箱）—— **988 项运行，975 项通过，13 项按平台/Docker 开关跳过，0 失败，0 错误（113.320s）**。
- **AST 架构门禁与旧库兼容性**：`tests/test_architecture_guardrails.py`（2/2）与 `tests/test_proactive_gate.py::test_existing_database_gains_only_three_tables_and_keeps_data` 全部通过。
- **隔离临时工作区真实模型复验**（通过进程级环境变量连接本地网关 `http://127.0.0.1:3425/v1`，模型 `auto/deepseek-v4-flash`，未改动 `.env`，未打印密钥）：
  - 第 1 轮模型调用连通：`2547.4ms`（`openai-sdk`）。
  - 开放事实槽位双时间失效：`trunk_based` → 改口 `gitflow`，活跃边仅保留 `choice:gitflow`。
  - 动态合约编译与真实模型 JSON 验收：`vc_d7618080b0b8` 首轮 `json_keys` 直接 `passed`（`1717.4ms`）。
  - 跨重启持久化：`shadow.db` 落盘且重启后 `count=1`、一键 `purge` 后归 `0`；`SalienceWeights.prior` 经 `HELPFUL` 反馈由 `0.45` 校准至 `0.466`，重启后精确读回 `0.466`。
- **证据边界**：本次验证为单次隔离临时工作区与自动化回归，未改动正式工作区数据；长期 30 天纵向随访与等预算独立盲评仍待后续采集。

---

## 五、Phase C 真实专员 A/B 实测与工作台前端可视化验收（2026-12-20）

### C1 · 真实专员 A/B 对照实测
- 报告：[真实专员事前直觉AB实测.md](qa/真实专员事前直觉AB实测.md) · 复现脚本：[eval_live_ablation.py](../scripts/eval_live_ablation.py)
- 网关与模型：`auto/deepseek-v4-flash @ http://127.0.0.1:3425/v1`（隔离临时工作区，未改 `.env`，未打印密钥）。
- 结果汇总（6 题真实 `organ_search_eyes` + `LangGraphSubAgentRuntime` 文件写入，受脊髓审批门禁保护）：
  - **`bare` 对照组**：首轮通过 `2/6 (33.3%)`，逐条断言 `11/15 (73.3%)`，平均耗时 `8,575.7 ms`，平均步骤 `8.33`，额外直觉 Token `0.0`，`shadow.db` 重启 `6 → 6`。
  - **`intuition` 实验组**：首轮通过 `6/6 (100.0%)`，逐条断言 `15/15 (100.0%)`，平均耗时 `6,699.0 ms`（`-1,876.7 ms`），平均步骤 `8.33`，平均额外直觉 Token `78.8`，`shadow.db` 重启 `9 → 9`。
  - **A6 非退化门禁**：`mermaid_flow_doc` 退化草稿真实拦截（`blocked: true, regressed_keys: ["msg_total"]`）。
- 发现的改进项：非 CSV 题中仍带入了 `failure:csv_schema` 等历史高频失败提醒，后续可按目标文件后缀 / `task_kind` 对 `failure_counts` 做相关性过滤以降低无效 Token 噪声。

### C2 · 工作台前端可观测与影子飞轮控制面板
- 改动文件：`web/src/types/neural.ts`、`web/src/components/chat/AcceptanceReceipt.tsx`、`web/src/components/chat/GrowthMetrics.tsx`、`web/src/components/chat/TaskLearning.tsx`。
- 生产构建：`npm --prefix web run build` 通过（`✓ built in 2.13s`，0 TS/Vite 错误，保留既有 >500 kB chunk 提醒）。
- 真实端口浏览器验收（临时实例 `http://127.0.0.1:8778/workspace/`，预置 3 条脱敏影子观测记录，验收后已停止并清理）：
  - 打开「目标与成长 → 评估」正确显示「影子观察飞轮 · 已开启 / 累计样本 3 条 / 高频薄弱项 · 引用：3/3 次（100%）」与「大脑运行态」卡片（`事前直觉：已开启 · 快通道：已关闭` 及模型分级）。
  - 点击「清空全部影子记录」返回 `{"ok": true, "removed": 3, "remaining": 0}`，卡片实时更新为 `累计样本 0 条`；刷新页面重新打开仍保持 `0 条`，0 控制台错误、0 HTTP ≥400 失败请求。
- 证据边界：真实专员 A/B 为 6 题单轮本地隔离实测，尚不构成 30 天真实多日生产收益证据，整体继续维持 `HOLD`。
