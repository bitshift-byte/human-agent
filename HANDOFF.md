# Human Agent 交接文档（2026-12-29 · V3.0 全联想神经网络大脑版）

> 新会话开场直接说：「读一下 `HANDOFF.md`，继续做」。  
> 2026-12-05 的历史交接与 MVP 验收记录已归档至 [`docs/archive/HANDOFF_2026-12-05.md`](docs/archive/HANDOFF_2026-12-05.md)。

## 1. 当前状态总览

- **V3.0 全联想神经网络大脑架构重构已完整落地（2026-12-29）**：详见架构笔记 [`.agents/notes/implemented/architecture/2026-12-29-v3-associative-neural-brain.md`](.agents/notes/implemented/architecture/2026-12-29-v3-associative-neural-brain.md) 与规范 [`docs/SPEC_全联想神经网络大脑架构（去上下文主轴与统一记忆图谱）.md`](docs/SPEC_全联想神经网络大脑架构（去上下文主轴与统一记忆图谱）.md)。
- **核心落地项（100% 替代单一主干，无新旧模式双轨开关）**：
  1. **统一联想记忆图谱（单库收敛 + 无损迁移）**：`brain.db` 与 `memory.db` 收敛为单一 `brain.db` 连接（`_write_tx` `SAVEPOINT` 嵌套事务保障跨表原子性），新增 `unified_nodes`（`episode`/`fact`/`habit`/`actor`）+ `unified_nodes_fts` + `unified_edges`（`RELATES_TO`/`SUPERSEDES`/`SOLVED_BY`/`CO_ACTIVATED`）；新增 [`human_agent/adapters/storage/sqlite/unified_migration.py`](human_agent/adapters/storage/sqlite/unified_migration.py) 在打开旧库时幂等无损迁移历史数据。
  2. **「1 + 1 + 1」极简意识帧（恒定 ~1.5K–2.5K Token）**：新增 [`human_agent/core/memory/consciousness_frame.py`](human_agent/core/memory/consciousness_frame.py)，彻底删除 `human_agent/core/supervisor/context_epoch.py`（`ContextEpochManager`）、`select_epoch_context`、`compact_topic_if_needed` 与 `HUMAN_AGENT_CONTEXT_EPOCH_MODE` 分支；`prompt_codec.py` 收敛为单一 `build_consciousness_messages`。
  3. **真实语义 Embedding + 零正则异步编码器 + 夜间深度睡眠**：升级 [`human_agent/adapters/embedding/hybrid_embedder/provider.py`](human_agent/adapters/embedding/hybrid_embedder/provider.py) 支持 OpenAI 兼容 `/v1/embeddings` 与本地 ONNX 并显式暴露降级态；新增 [`human_agent/core/memory/async_encoder.py`](human_agent/core/memory/async_encoder.py) 与 [`human_agent/adapters/llm/openai_compat/memory_encoder.py`](human_agent/adapters/llm/openai_compat/memory_encoder.py)（后台 0 阻塞、严格 Pydantic Structured JSON、零正则）；`SleepConsolidator` 接入统一图谱 `consolidate()` 执行蒸馏、跨天桥接与弱突触剪枝。
  4. **联邦 A2A 同伴入图与 Web 工作台同步**：`AgentCard` 暴露 `sharedFiles`，已配对同伴投影为统一图谱 `actor` 节点参与扩散激活与口碑选人；新增 `GET /api/memory/graph`，前端替换锯齿 Epoch UI 为「1+1+1」意识帧仪、联想激活子图列表与统一图谱总览。
- **热点文件行数（均满足 AST 行数预算）**：
  - `brain_loop.py`：1,087 / 1,100
  - `server.py`：526 / 750
  - `engine.py`：1,346 / 1,500（较 P0-1 的 1,468 再降 122 行）
  - `cerebellum.py`：833 / 900
  - `dispatch_coordinator.py`：934 / 950
  - `app.py`：616 / 680（较 P1-1 的 673 再降 57 行）

## 2. 架构红线（不可破坏）

- `tests/test_architecture_guardrails.py`（6/6 必须持续通过）：
  - **全仓库严格零正则**：`human_agent/` 下严禁 `import re`、`from re import ...` 或 Pydantic `pattern=`；
  - `human_agent/core/` 禁止直接依赖基础设施/UI；
  - 跨包导入必须走 `__init__.py`；
  - 禁止宽泛 `except: pass` 静默吞错；
  - `core/cognition/` 19 个模块集合保持冻结；
  - 核心热点文件不超过行数预算。
- **不主动回滚**工作区已有的未提交用户文件。

## 3. 验证与实测证据（2026-12-29）

- **核心与 V3.0 全套件单测（26 个模块，289 项测试）**：
  ```bash
  env -u OPENAI_API_KEY HUMAN_AGENT_ENABLE_CLI_ORGANS=0 PYTHONPATH=tests .venv/bin/python -m unittest \
    tests/test_architecture_guardrails.py tests/test_v3_associative_brain.py tests/test_context_epoch.py \
    tests/test_a2a_collaboration.py tests/test_agent_benchmark_fixes.py tests/test_brain_assistant_integration.py \
    tests/test_brain_decision_format.py tests/test_brain_memory_feedback.py tests/test_brain_optimizations.py \
    tests/test_context_recall.py tests/test_engineering_hardening.py tests/test_eval_harness.py \
    tests/test_frontend_observability_apis.py tests/test_hcme_memory_engine.py tests/test_hcme_namespaces.py \
    tests/test_memory_evidence.py tests/test_memory_markdown.py tests/test_organ_private_memory.py \
    tests/test_runtime_config.py tests/test_semantic_retrieval.py tests/test_skill_growth.py \
    tests/test_skill_transfer.py tests/test_supervisor_state.py tests/test_weekly_report_session_root_causes.py \
    tests/test_workspace_conversations.py tests/test_cognition.py -v
  ```
  - **实测结果**：**289/289 通过**（19.91s，0 失败 / 0 错误，含 32/32 离线评估套件 `eval_harness` 与 6/6 AST 架构门禁）。
- **前端构建**：`npm --prefix web run build` 2.07s 零错误通过。
- **真实模型（`cpa/deepseek-v4-flash`）与双独立实例（`127.0.0.1:18765` ↔ `127.0.0.1:18766`）端到端实测**：
  - 多轮指代不断片：第 2 轮“第 2 条展开说说”准确承接第 1 轮第 2 项并保持 `echoic_turns_count=4`；后台异步编码器通过严格 Pydantic 校验，生成 48 节点 / 51 边。
  - 跨会话无墙唤起与 ~2K 意识帧：全新会话 B 自动唤起会话 A 的 PostgreSQL 与 UTC+8 决策，意识帧总预算 **741 tok**（回声 200 / 联想 506 / 硬约束 35，拼装 **13.03ms**），显式报告 Embedding 降级状态。
  - 双实例 A2A：6 位码双边配对成功、`sharedFiles=["audit_policy.md"]` 投影为 `actor` 节点、SpinalGuard 拒审 0 投递、批审后远端处理并写入置顶「同伴协作」实时会话。

## 4. 下一步建议

1. **配置生产级双语语义 Embedding**：在 `.env` 配置 `OPENAI_EMBEDDING_MODEL`（如 `bge-m3` / `text-embedding-3-small`）或 `HUMAN_AGENT_LOCAL_ENCODER`（本地 ONNX 模型路径），关闭 `hash_fallback` 显式降级态以提升跨语言同义词联想精度。
2. **清理历史冻结测试债**：`core/goals/` 与 `core/cognition/` 冻结子系统在提交 `784e6ac` 遗留的历史测试不兼容项（`test_cognition_publish`、`test_phase4_delivery`、`test_learning_benchmark` 等）可按需归档或专项对齐。
3. **持续观测 30 天运行数据**：跟踪意识帧平均 Token、慢通道 `memory_fetch` 命中率、夜间睡眠习惯转正率及 A2A 同伴选人准确率。
