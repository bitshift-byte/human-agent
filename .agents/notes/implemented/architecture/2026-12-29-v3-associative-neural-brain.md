# Agent Note: V3.0 全联想神经网络大脑架构重构（去上下文主轴与统一联想记忆图谱）

Status: implemented

## Problem

在 V2 阶段，Human Agent 同时背负了三项结构性历史债（详见 `docs/REVIEW_工程现状与类脑理念落差评估.md` 与 `docs/SPEC_全联想神经网络大脑架构（去上下文主轴与统一记忆图谱）.md`）：

1. **双库割裂与多轨召回**：神经元图谱（`brain.db`）与情景/双时态记忆库（`memory.db`）各自独立维护连接与检索路径，外部 A2A 同伴的口碑与共享资料清单未纳入本机联想图谱，造成跨会话、跨天、跨人脉的联想割裂。
2. **线性上下文主轴与锯齿重装开销**：总管大脑依赖 `ContextEpochManager`（`context_epoch.py`）、`select_epoch_context`、`compact_topic_if_needed` 以及 `HUMAN_AGENT_CONTEXT_EPOCH_MODE` 多模式开关维持 20%↔70% 锯齿形历史窗口。每轮既要维护双轨组装代码，又存在重装瞬间的语义断层与旧模式分支维护负担。
3. **语义底座与记忆写入阻塞风险**：向量层缺少“远端 OpenAI 兼容 `/v1/embeddings` + 本地 ONNX”双语义实现及显式降级观测；记忆写入仍偏重同步规则管线，夜间睡眠未直接在统一图谱上执行高频经历蒸馏、赫布加固与弱突触剪枝。

相关既有架构决策（部分重叠，已互链保留）：
- 整体六边形分层与包边界：[2026-12-05-neural-supervisor-package-architecture.md](./2026-12-05-neural-supervisor-package-architecture.md)
- 双向 A2A 协作与配对/共享资料夹：[2026-12-29-a2a-bidirectional-collaboration.md](./2026-12-29-a2a-bidirectional-collaboration.md)
- 全仓库零正则约束与 Pydantic 结构化输出：[2026-12-29-zero-regex-agent-redesign.md](./2026-12-29-zero-regex-agent-redesign.md)

## Decision

用单一主干 **V3.0 全联想神经网络大脑架构（`brain_mode="associative_v3"`）** 100% 替代原有的锯齿上下文状态机与双库双轨记忆路径，不保留新旧模式切换开关；仅保留旧版 SQLite 数据库打开时的无损自动迁移。

### 1. 统一联想记忆图谱（Unified Memory Graph）与单库收敛

- **单库收敛**：`SQLiteGraphStore.open_memory()` 复用同一 `brain.db` SQLite 连接与可重入锁（`RLock`），并在 `SQLiteMemoryStore` 写路径引入 `_write_tx(immediate=...)`（当外层 `brain.db` 已开启事务如 `delete_session` 或 `dynamic_organs.transaction()` 时自动使用 `SAVEPOINT` / `RELEASE` / `ROLLBACK TO SAVEPOINT`，保持单库跨表 ACID 原子性）。
- **4 类标准节点（`unified_nodes` + `unified_nodes_fts`）**：
  - `episode`：一句话摘要（≤80 字）+ 不可变原文指针 `mem://ep/<id>`，取消物理会话墙；
  - `fact`：双时态有效事实（`valid_from` / `valid_until`），冲突自动软失效而非物理删除；
  - `habit`：用户显式偏好或夜间睡眠蒸馏产出的习惯/技能（`trial` → 客观结果立功转正为 `active`）；
  - `actor`：本机专员与外部 A2A 同伴节点（挂载能力标签 `capabilities`、只读共享资料清单 `shared_files` 与本地口碑 `credit_weight`）。
- **4 类有向突触边（`unified_edges`）**：`RELATES_TO`、`SUPERSEDES`、`SOLVED_BY`、`CO_ACTIVATED`。
- **旧数据无损迁移（`human_agent/adapters/storage/sqlite/unified_migration.py`）**：
  - 打开既有工作区 `brain.db` 时，自动检测同目录旧版 `memory.db`（只读挂载）以及旧表 `neurons` / `synapses` / `peer_outcomes` / `memory_episodes` / `memory_edges`，按幂等事务全量迁入统一图谱并写入 `unified_migration_log`。
  - 每次 `save_episode`、`save_fact`、`upsert_neuron`、`forget_session` 同步投影或清理 `unified_nodes` / `unified_nodes_fts` / `unified_edges`（包括孤儿实体清理与 `SUPERSEDES` 边写入）。

### 2. 「1 + 1 + 1」极简意识帧（`ConsciousnessFrame`，恒定 ~1.5K–2.5K Token）

`human_agent/core/memory/consciousness_frame.py` 每轮从统一图谱实时拼装三层意识帧，并通过 `human_agent/adapters/llm/openai_compat/prompt_codec.py` 的单一入口 `build_consciousness_messages` 渲染：

1. **层 1 · 极短当下回声（Echoic Buffer，上限 420 tok）**：仅保留最近 1–2 轮对话原文（最多 4 条消息）与当前活跃目标，超长单条载荷按 `payload_fold_tokens=380` 折叠并附带 `mem://ep/<id>` 还原提示，专门支撑省略主语追问（如“第 2 条展开说说”）。
2. **层 2 · 双通道联想激活子图（Associative Frame，上限 1,220 tok，Top 10 节点）**：
   - **快通道（System 1）**：使用当前输入 + 最近 1 轮回声锚点，通过真实语义 Embedding + SQLite FTS5 召回跨会话/跨天/跨人脉种子节点，经批量权限复核（`store.get_recall_episodes` 核对项目、命名空间、排除集、目标修订与隐藏会话）后，运行带 Hub 阻尼的 2 跳 PPR 扩散，按 `relevance × Ebbinghaus(t, S) × credit_weight` 排序浮现 Top 8–10 节点；PPR 分值按 `min(1.0, total_seed)` 缩放，防止弱种子归一化误放大。
   - **慢通道（System 2）**：每条节点携带 `mem://ep/<id>` 指针，总管需要精确代码、条款或数值原文时主动调用 `memory_fetch(uri)` 无损展开。
3. **层 3 · 活跃硬约束钉死区（Active Invariants，上限 360 tok）**：与当前上下文相关的现行有效双时态事实（`valid_until IS NULL`）与在途任务红线独立占位，不参与普通遗忘淘汰；冲突替代项由 `SUPERSEDES` 软失效且仅在用户显式询问历史时展示。
4. **大脑与手脚严格隔离**：极简意识帧仅作用于 `SupervisorBrain`；后台专员与外部 CLI 仍在各自独立工作树/沙箱中保有完整作业上下文。

### 3. 真实语义 Embedding、零正则异步编码器与夜间深度睡眠

- **双语义向量后端（`human_agent/adapters/embedding/hybrid_embedder/provider.py`）**：支持可配置 OpenAI 兼容 `/v1/embeddings`（`backend="remote"`, `provider_kind="openai_compat"`）与本地 ONNX（`backend="local_onnx"`）；两者均未配置或调用失败时，显式降级为 `backend="hash_fallback"`、`provider_kind="degraded_hash"`、`is_semantic=False`、`degraded=True`、`degraded_reason` 与 `fallback_count` 可观测状态，禁止静默无提示回退。
- **零阻塞异步记忆编码器（`core/memory/async_encoder.py` + `adapters/llm/openai_compat/memory_encoder.py`）**：前台对话与派单 0 阻塞；每轮回复或交付结束后，后台调用快模型 + 严格 Pydantic Structured JSON（`ConfigDict(extra="forbid")`，零正则）抽取 `episode_summary`、`entities`、`fact_changes`（自动建立 `SUPERSEDES` 边）、`solved_by_label` 与 `CO_ACTIVATED` 赫布共激活边并落图。
- **记忆免疫铁律**：`record_objective_outcome()` 仅接受客观验收/执行结果调整 `actor` 与 `habit` 的 `credit_weight` 并维护 `SOLVED_BY` 边，绝不采信模型自述。
- **夜间深度睡眠（`core/memory/engine.py::consolidate` + `adapters/sleep/consolidator/worker.py`）**：在统一图谱上执行高频同类经历蒸馏为试用习惯（`trial`）、跨天桥接 `RELATES_TO` 边构建、赫布共激活强化、弱突触与闲置边衰减剪枝以及同伴口碑归档。

### 4. 联邦 A2A 同伴作为统一 `Actor` 节点与前端可视化同步

- `UnifiedPeerCollaboration.build_agent_card()` 暴露只读共享资料夹 `data/peer_share` 的文件清单 `sharedFiles`；`sync_peers_to_unified_graph()` 将已配对同伴及其能力标签、共享资料文件名与本地口碑同步投影为统一图谱 `actor` 节点，使其直接参与联想扩散与口碑选人。
- 新增只读端点 `GET /api/memory/graph`；Web 前端（`NeuralInspector.tsx`、`GrowthMetrics.tsx`、`NeuronsPage.tsx`）移除过时的锯齿 Epoch 指标，替换为「1+1+1」意识帧 Token 仪、联想激活子图列表（含 `mem://ep/...` 原文查看器）、语义向量状态徽章与统一图谱统计栏。

### 5. 模块边界与删除清单

- **新增核心文件**：
  - `human_agent/core/memory/consciousness_frame.py`（核心层「1+1+1」意识帧拼装与 Hub 阻尼 PPR）
  - `human_agent/core/memory/async_encoder.py`（核心层异步编码协调器，零基础设施耦合）
  - `human_agent/adapters/llm/openai_compat/memory_encoder.py`（快模型 Pydantic Structured JSON 适配器）
  - `human_agent/adapters/storage/sqlite/unified_migration.py`（旧 `brain.db` + `memory.db` 无损自动迁移器）
  - `tests/test_v3_associative_brain.py`（V3.0 六大专项回归测试）
- **删除文件与废弃分支**：
  - 删除 `human_agent/core/supervisor/context_epoch.py`（`ContextEpochManager` 锯齿状态机）
  - 删除 `HippocampalMemoryEngine.select_epoch_context` 与 `compact_topic_if_needed`
  - 删除 `ContextWindowPolicy`、`ContextEpochState`、`OmittedIndexItem` 契约及 `HUMAN_AGENT_CONTEXT_EPOCH_MODE` 多模式分支
  - 合并 `prompt_codec.py` 中 `build_epoch_messages_with_budget` 与旧版线性预算路径为单一 `build_consciousness_messages`

### 6. 设计目标、代码行为与实测证据分离说明

| 维度 | PDF 3.0 / SPEC 设计目标 | 当前代码已具备行为 | 实测证据（2026-12-29） |
| --- | --- | --- | --- |
| 统一联想图谱与迁移 | 4 类节点 + 4 类边单库收敛，兼容旧数据无损迁移 | `unified_nodes`/`unified_edges` 合并入 `brain.db`，打开旧库自动迁移并幂等记录 | `test_auto_migrates_legacy_brain_and_memory_db_losslessly` 通过；真实模型运行后 `/api/memory/graph` 实时生成 48 节点 / 51 边（`actor:2, episode:2, fact:41, habit:3`；`CO_ACTIVATED:6, RELATES_TO:41, SOLVED_BY:4`） |
| 恒定 ~1.5K–2.5K 意识帧与跨会话无墙联想 | 每轮实时拼装「1+1+1」帧，跨会话/跨天自动浮现 | `assemble_consciousness_frame` 固定层 1/2/3 上限（420/1220/360 tok），无物理会话墙 | 真实模型 `cpa/deepseek-v4-flash` 在全新 `sess_e2e_b` 自动唤起 `sess_e2e_a` 的 PostgreSQL 与 UTC+8 决策；意识帧实测 **741 tok**（回声 200 / 联想 506 / 硬约束 35，拼装 **13.03ms**），Top 10 联想节点与 `mem://ep/...` 指针就绪 |
| 1–2 轮回声指代不断片 | 仅保留最近 1–2 轮原文解决省略主语追问 | Layer 1 严格截断 `≤ 2` 轮对话（`≤ 4` 条消息） | 真实模型 `sess_e2e_a` 第 2 轮“第 2 条展开说说”准确承接第 1 轮第 2 项“慢查询”并保持 `echoic_turns_count=4`；单测 `test_echoic_buffer_preserves_1_to_2_turns_for_omitted_subject_followup` 通过 |
| 双时态 `SUPERSEDES` + `memory_fetch` | 冲突自动软失效建 `SUPERSEDES` 边，按 URI 无损取原文 | `save_fact` 自动写 `SUPERSEDES` 边，活跃区不泄露旧值，历史区仅显式询问时展示 | `test_supersedes_edge_and_lossless_memory_fetch` 与 `test_memory_evidence.py` 全通过 |
| 语义向量 + 零正则异步编码 + 睡眠 | 双语义实现与显式降级、后台 Pydantic 编码、夜间蒸馏剪枝 | 支持 `remote`/`local_onnx` 及显式 `hash_fallback` 观测；异步编码器零正则；`SleepConsolidator` 接入图谱 `consolidate()` | 实测 `cpa/deepseek-v4-flash` 异步编码一次通过严格 Pydantic JSON 校验，零 `ValidationError`；未配 Embedding 模型时显式报告 `degraded=true, degraded_reason="no_semantic_backend_configured"`；`test_async_encoder_and_sleep_consolidation_lifecycle` 通过 |
| 联邦 A2A `Actor` 图谱与审批闭环 | 同伴能力/共享资料/口碑入图，发送前经审批，回流「同伴协作」 | `AgentCard` 暴露 `sharedFiles`，配对后投影 `actor:peer:*`，拒绝零投递，批准后回传并更新置顶会话 | 双独立临时工作区（`127.0.0.1:18765` ↔ `127.0.0.1:18766`，避开宿主机已占用的 8765/8766 进程）实测：6 位码双边配对成功、`sharedFiles=["audit_policy.md"]` 投影为 `actor` 节点、拒审后 B 侧 0 投递、批审后 B 侧置顶「同伴协作」会话写入 1 轮实时协作记录 |
| 架构门禁、单测与前端构建 | 零正则、Ports & Adapters 依赖方向、热点行数预算、前端零错构建 | `engine.py` 降至 1,346 行（预算 1,500）、`app.py` 降至 616 行（预算 680） | `tests/test_architecture_guardrails.py` **6/6 PASS**；26 个核心/V3.0/A2A/记忆/32项评估套件模块 **289/289 PASS（19.91s）**；`npm --prefix web run build` 2.07s 零错误通过 |

## Alternatives considered

1. **在旧锯齿模式外挂 `HUMAN_AGENT_BRAIN_MODE=associative` 灰度开关并长期双轨并存**
   - *强理由*：灰度切换风险低，旧测试无需修改即可通过。
   - *否决原因*：会长期保留 `ContextEpochManager`、`select_epoch_context`、`compact_topic_if_needed` 与双套 `prompt_codec` 构建函数，违背 V3.0 结构性减法目标，且会令双轨数据写入分叉持续扩大维护成本。本次仅在旧 SQLite 数据库打开时保留幂等迁移，运行时彻底收敛为单一主干。
2. **维持 `brain.db` 与 `memory.db` 物理分库，在查询层做跨库内存拼接**
   - *强理由*：无需改造旧连接事务边界，可避免嵌套事务冲突。
   - *否决原因*：无法在单次 SQLite 事务内原子删除会话（`delete_session` + `forget_session`）或原子写入神经元与图谱投影，且多跳 PPR 与 FTS5 仍需在两套连接间反复拼装。通过在共享连接上引入 `SAVEPOINT` 嵌套事务辅助 `_write_tx`，单库收敛同时解决了数据割裂与跨表原子性问题。
3. **仅依赖本地离线词袋/正则抽取事实，不引入快模型 Pydantic 异步编码器**
   - *强理由*：零额外模型调用延迟与成本，完全确定性。
   - *否决原因*：全仓库严格执行零正则红线，且纯关键词槽位无法覆盖自然语言中的开放业务口径（如“审计日志保留 180 天”“周报时区 UTC+8”）。采用“确定性核心槽位 + 后台零阻塞快模型 Pydantic JSON 编码器”互补方案，既保证前台 0 阻塞，又能无正则提炼开放事实与实体边。

## Consequences

### 收益
- **主干代码净收敛**：彻底移除 `context_epoch.py`、`select_epoch_context`、`compact_topic_if_needed` 及多模式分支，`engine.py` 从 1,468 行降至 1,346 行，`app.py` 从 673 行降至 616 行，架构门禁全部通过且零正则。
- **跨会话联想与恒定预算**：总管意识帧稳定在 ~700–2,000 tok 级别（实测 741 tok / 13.03ms），不再因长对话膨胀或锯齿重装丢上下文。
- **单库事务一致性与旧数据无损平滑升级**：`brain.db` 单库承载神经元、会话、情景与统一图谱，通过 `SAVEPOINT` 保证删除会话与专员私有记忆写入的跨表原子性，旧工作区升级零数据丢失。

### 代价与已知边界
- **未配置独立 Embedding 模型时处于显式降级态**：当 `.env` 仅配置聊天模型而未配置 `OPENAI_EMBEDDING_MODEL` 或 `HUMAN_AGENT_LOCAL_ENCODER` 时，向量检索显式运行在 `degraded_hash` 模式（已在 API 与前端显著标注），跨同义词召回精度弱于真实双语 Embedding，生产部署建议配置专用 `/v1/embeddings` 或本地 ONNX 模型。
- **80 字摘要压缩与慢通道展开配合**：当单轮对话同时包含 3 条以上高密度约束且未全部落入 Layer 3 硬约束时，未落入 80 字摘要的次要数字（如实测中第 1 轮同时包含 3 项规则时的 `180 天`）需依赖模型主动调用 `memory_fetch("mem://ep/<id>")` 无损还原。
- **仓库历史冻结模块测试基线**：全量 `unittest discover -s tests` 中，`core/cognition/` 与 `core/goals/` 冻结子系统沿用既有提交 `784e6ac` 的预存不兼容项（本次未触及 `core/goals/` 与 `core/cognition/`），所有主线、V3.0、A2A、记忆、审批、睡眠与 32 项离线评估套件共 289 项测试 100% 通过。
