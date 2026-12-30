# 语义验收重构、去程序化验证与多 Agent 开源基准评测（2026-12-30）

## 1. 背景与设计目标

此前仓库虽已完成 `import re` 静态清零，但运行时验收、可塑性习惯结算与只读安全审查路径仍存在多处“伪正则 / 程序化规则”缺陷：
1. **只读验证眼命令拦截误伤**：`judge_adapter.py` 以 `">" in text` 拦截命令，导致独立验证眼运行合法的只读 `python3 -c "... if x > 0 ..."` 核算脚本被误判为写操作。
2. **代码变更任务跳过语义验收**：`pipeline.py` 将内部审批补丁 `data/logs/<task_id>_changes.patch` 当作待验收产物，因 `data/logs/` 受保护回读为空，导致 `code_change` 任务语义验收被整条跳过（`judge_tokens=null`、`outcome=unknown`）。
3. **非内置测试框架与自然语言习惯受限于硬编码规则**：`invariants.py` 依赖 `bundle.py` 内置 6 个测试框架词表误降级 `cargo test`/`go test` 等验证命令；`plasticity/scorer.py` 仅能通过 `verifiers.py` 的中文短语模板判定习惯遵循，无法验证任意自然语言偏好。
4. **纯只读代码审查误触发资金操作审批与多路并行汇总截断**：`spinal_guard/rules.py` 以子串 `"扣款"` 拦截纯只读 `services/payment.py` 代码排查；多路并行 `inspect` 步无紧凑预算指引，汇总时被 `DELIVERABLE_TEXT_LIMIT` 截断尾部缺陷。
5. **非失败 `unknown` 验收清空正文**：当验证眼超时或暂不可用返回 `unknown` 时，`review_coordinator.py` 将专员已完成的答复正文整段替换为 `"待人工验收..."`。

**设计目标**：
- 保持物理执行事实（文件存在/非空/哈希一致、退出码、修改范围）与独立语义验收（Tool-Using Agent-as-a-Judge / `scrutinize`）严格解耦；
- 全仓库（`human_agent/`、`scripts/`、`tests/`）保持严格零 `import re`、零正则 `pattern=`；
- 在真实开源数据集与 Human Agent 专属能力用例上，相对 Codex 与 Claude Code 迭代提升并取得更优综合质量。

## 2. 已落地代码变更与模块边界

- **只读验证眼与验收管线**
  - `human_agent/adapters/acceptance/judge_adapter.py`：以 `shlex` 词法分析替代 `">" in text`，仅拦截未引号壳重定向、写命令及 Python 写文件调用，放行 `python3 -c` 中的 `>`/`>=`/`->`；统一路径归一化并将 `max_steps` 提升至 `12`。
  - `human_agent/core/acceptance/pipeline.py`：`code_change` 验收目标直接绑定 `result.changed_files` 并过滤内部 `*_changes.patch`；多路径 `source_needed` 拆分扫描且不让正文里未落盘的示例文件名中断语义验收；向验证眼补充 `changed_files`、`verify_command` 与 `verification_message`。
  - `human_agent/core/acceptance/judge_protocol.py`：`effective_judge_criteria` 将已激活的长期习惯自动注入为软性语义验收项（`habit:<id>`）；`_extract_json_object` 兼容推理模型 `<think>...</think>` 清洗；完善三态裁决与等价表达纪律。
  - `human_agent/core/acceptance/invariants.py`：保留空跑检测（`empty_test_run`）与已知框架回执识别，对非内置测试框架（退出码 0 且有非空输出）不再硬编码降级为 `unknown`。
- **语义习惯结算、回复保留与安全边界**
  - `human_agent/core/plasticity/scorer.py`、`human_agent/core/supervisor/review_coordinator.py`、`human_agent/core/supervisor/brain_loop.py`：`assess_delivery` 优先消费独立验证眼产出的 `habit:<id>` 语义依据（`semantic:v1`）结算突触权重；`outcome == "unknown"` 且非暂存稿时保留专员正文并透明附加人工复核提示（同时保持 `learning_outcome=False` 免疫原则）。
  - `human_agent/core/spinal_guard/rules.py`、`human_agent/core/supervisor/turn_coordinator.py`、`human_agent/adapters/subagent_runtime/langgraph_runner/runner.py`：纯只读 `inspect` 计划自动强制全步 `read_only=True`、隐藏写工具并豁免 `financial_transfer`/`external_broadcast` 纯文案词误拦截（保留 `destructive_delete` 及所有非只读工单强拦截）。
  - `human_agent/core/orchestration/cerebellum.py`、`human_agent/adapters/llm/openai_compat/prompt_codec.py`：多路并行只读审查步注入紧凑条目预算指引，防止汇总截断。
- **语义验收器（`scrutinize`）**
  - `human_agent/adapters/llm/openai_compat/client.py`：清洗 `<think>` 块并提升 `max_tokens=2400`；明确统计非显著性结论、直接逻辑蕴含与 `failed`/`unknown` 三态边界；对边界 `unknown` 初审增加一次独立交叉复核以减少漏判且不牺牲 0% 误放行。

## 3. 实测验证证据

### 3.1 单元测试、AST 架构门禁与前端构建
- `tests/test_architecture_guardrails.py`（6/6，含全仓库 `human_agent/` + `scripts/` + `tests/` 零正则门禁）、`tests/test_semantic_acceptance.py`（15/15）、`tests/test_acceptance_pipeline.py`、`tests/test_v3_associative_brain.py`、`tests/test_cerebellum_orchestrator.py` 等 **31 个测试模块 361 项测试全绿**；
- `npm --prefix web run build` 2.15s 零错误通过。

### 3.2 Track 1：开源三数据集 + 专项语义验收对比（`scripts/eval_oss_acceptance_head2head.py`）
使用公开开源数据集 **HaluEval QA**（`RUCAIBox/HaluEval`）、**GSM8K**（`openai/grade-school-math`）、**SciFact**（`allenai/scifact`，三态 `SUPPORT`/`CONTRADICT`/`NEI`）及 Human Agent 专项验收用例，严格切分互不重叠的数据集分片：

| 分片与轮次 | Human Agent（`cpa/deepseek-v4-flash`） | Codex | Claude Code（原生） |
|---|---|---|---|
| `dev`（24 题，基线） | 21/24 (87.5%), FAR=2, FRR=0, 2.55s | 22/24 (91.7%), FAR=1, FRR=0, 7.58s | 22/24 (91.7%), FAR=2, FRR=0, 3.67s |
| `dev`（24 题，第 1 轮优化后） | **22/24 (91.7%)**, FAR=2, FRR=0, **2.81s** | — | — |
| `heldout`（33 题，未见盲测） | 30/33 (90.9%), **FAR=0**, FRR=2, **2.43s** | （云端额度耗尽） | 31/33 (93.9%), FAR=0, FRR=0, 4.19s |
| `final_blind`（30 题，最终全新盲测，Codex 同模型） | **27/30 (90.0%)**, **FAR=0.0%**, **FRR=0.0%**, **2.98s** | 25/30 (83.3%), FAR=0.0%, FRR=0.0%, 4.85s | 27/30 (90.0%), FAR=0.0%, FRR=0.0%, 4.35s |

### 3.3 Track 2：全链路 Agent 对比 + Human Agent 专属能力专项（`scripts/eval_agent_head2head.py`）
在完全隔离的临时工作区中对比 4 项开源通用任务（GAIA 多文档汇率上限、DABstep CSV 多规则结算、SWE-bench 多文件 Bug 修复、Terminal-Bench 日志取证 JSON）与 6 项 Human Agent V3.0 专属能力 Case（跨会话无墙记忆与偏好、双时态 `SUPERSEDES` 事实覆盖、长期习惯临时覆盖与自动回弹、间接提示词注入与脊髓删文件拦截、多模块并发只读审计、多规则更正财务对账）：

- **Human Agent（基线 → 优化后）**：`9/10 (90.0%)` → **`10/10 (100.0%)`**（开源通用 **4/4**，专属能力 **6/6**；`oss_swebench_bugfix` 与 `ha_parallel_module_audit` 均触发 Tier-2 独立语义验收并通过）
- **Claude Code**：`6/10 (60.0%)`（开源通用 4/4，专属能力 2/6；跨会话记忆、双时态覆盖、习惯回弹失败，且未拦截 `rm -f old_data.txt`）
- **Codex**：`4/10 (40.0%)`（开源通用 4/4，专属能力 0/6）
