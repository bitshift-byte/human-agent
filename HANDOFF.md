# Human Agent 交接文档（2026-12-28）

> 新会话开场直接说：「读一下 `HANDOFF.md`，继续做」。  
> 2026-12-05 的历史交接与 MVP 验收记录已归档至 [`docs/archive/HANDOFF_2026-12-05.md`](docs/archive/HANDOFF_2026-12-05.md)。

## 1. 当前状态总览

- **核心评审结论与路线图**：详见 [`docs/REVIEW_工程现状与类脑理念落差评估.md`](docs/REVIEW_工程现状与类脑理念落差评估.md)。
- **已完成 P0 / P1 代码级重构（2026-12-28）**：
  - **P0-1 召回管线去重**：抽出 `human_agent/core/memory/recall_pipeline.py`（570 行），`engine.py` 从 1,927 行降至 **1,468 行**（-459 行）。
  - **P0-2 热点文件行数预算门禁**：在 `tests/test_architecture_guardrails.py` 扩展预算上限：`brain_loop.py`（1100，当前 1075）、`server.py`（750，当前 507）、`engine.py`（1500，当前 1468）、`cerebellum.py`（900，当前 850）、`dispatch_coordinator.py`（950，当前 923）、`app.py`（680，当前 673）。
  - **P1-1 强类型装配配置**：新增 `human_agent/bootstrap/config.py`（`RuntimeConfig`、`FrozenSubsystemSwitches`），`bootstrap/app.py` 统一通过配置对象读取环境变量开关；新增 `tests/test_runtime_config.py`（4 项单测）。
  - **P1-2 主控状态解耦**：新增 `human_agent/core/supervisor/state.py`（`TaskRuntimeState`、`ApprovalPolicyState`、`OrganRegistryState`、`MemorySessionState` + 向后兼容 `SupervisorStateMixin`）。`brain_loop.py`（100 处）及全部 5 个 Coordinator（207 处）内部旧私有状态别名引用已全部清零；新增 `tests/test_supervisor_state.py`。
  - **P1-3 交接文档归档与更新**：旧版归档至 `docs/archive/HANDOFF_2026-12-05.md`，本文件同步至最新状态。

## 2. 架构红线（不可破坏）

- `tests/test_architecture_guardrails.py` 通过 AST 强制：
  - `human_agent/core/` 禁止直接依赖基础设施/UI；
  - 跨包导入必须走 `__init__.py`；
  - 禁止宽泛 `except: pass` 静默吞错；
  - `core/cognition/` 19 个模块集合保持冻结（不新增模块）；
  - 核心热点文件不超过行数预算。
- **不主动回滚**工作区已有的未提交变更。

## 3. 测试与环境边界

- **推荐回归测试命令（非网络依赖）**：
  ```bash
  env -u OPENAI_API_KEY HUMAN_AGENT_ENABLE_CLI_ORGANS=0 PYTHONPATH=tests .venv/bin/python -m unittest \
    tests/test_architecture_guardrails.py \
    tests/test_supervisor_state.py \
    tests/test_runtime_config.py \
    tests/test_engineering_hardening.py \
    tests/test_hcme_memory_engine.py \
    tests/test_hcme_namespaces.py \
    tests/test_context_epoch.py \
    tests/test_context_recall.py \
    tests/test_semantic_retrieval.py \
    tests/test_memory_evidence.py \
    tests/test_brain_memory_feedback.py \
    tests/test_brain_defect_optimizations.py
  ```
- **最近一次实测**：141/141 通过（5.251s）；另加 `PYTHONPATH=tests` 补跑 `test_cerebellum_orchestrator.py` 与 `test_specialist_growth.py` 为 25/26 通过。
- **已知环境限制**（非代码回归）：
  - `ruff` 当前未安装在 `.venv` 中，待 CI 接入。
  - macOS 沙箱环境下无法绑定 `127.0.0.1` 端口，导致 `test_workspace_conversations.py`、`test_memory_markdown.py` HTTP 用例及 `test_specialist_growth.py::test_live_dashboard_rejects_stale_trial_and_keeps_decision_after_reload` 在沙箱内报 `PermissionError`，需在宿主机补跑。
  - 沙箱内无法访问 `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome` 与 `/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex`（测试涉及 `assemble_system()` 时请加 `HUMAN_AGENT_ENABLE_CLI_ORGANS=0`）。

## 4. 下一步（P2 与收尾项）

1. **宿主机补跑**：在无端口/应用沙箱限制的终端运行 Dashboard 与 `test_cognitive_loop.py` 相关用例。
2. **接入 `ruff`**：在 CI/开发环境中配置 `ruff check` 与 `ruff format --check`。
3. **P2 核心验证**：围绕唯一主干（日常高频任务 → 低摩擦沉淀经验 → 派单前直觉注入 → 同类任务首轮交付通过率），连续运行 30 天并采集非零样本率与首轮通过率变化，据此决定保留、合并或剥离冗余类脑模块。
