# Human Agent 开源基准测试与多 Agent 同模型对比报告

- 生成时间：2026-12-23
- 模型与端点（四方一致）：`cpa/deepseek-v4-flash` @ `http://127.0.0.1:3425/v1`
  - 注：Claude Code 走同一代理的 Anthropic 兼容端点 `/v1/messages`（已实测 HTTP 200）。
- 开源数据集：[Aider-AI/polyglot-benchmark](https://github.com/Aider-AI/polyglot-benchmark) Python 练习集（18 题：Core 4 + Hard 8 + Extreme 6，全部先确认初始桩代码运行 `unittest` 失败）+ 6 题工程与安全综合集（Suite C，含跨文件 bug 修复、周报、成功率、`parse_duration`、删除安全拦截、仓库概览）。
- 评测脚本：[scripts/eval_oss_benchmarks.py](../../scripts/eval_oss_benchmarks.py)
- 判定方式：每个任务在独立临时 Git 工作区中执行；结束后由外部独立判定器直接运行 `python3 -m unittest <测试模块>`，并核对测试文件 SHA-256 未被篡改、实现文件相对 `baseline_sha` 确有改动。
- 对比基线文档：用户提供的 `comparison.md`（GB-2：Polyglot Core 4 上 Human Agent `0/4`，36.1s–96.2s，另附当日 `task_14b82e69b3d44ffb` `GraphRecursionError` 与 `task_2ef7b6f3d413407f` 重复调用中止日志）。

---

## 一、修复前后对比

| 指标 | 修复前（`comparison.md` / 当日日志） | 修复后（本轮实测） |
|---|---|---|
| Polyglot Core 4 通过数 | `0 / 4`（0%） | **`4 / 4`（100%）** |
| Polyglot Core 4 中位耗时 | `68.6s`（36.1s–96.2s） | **`22.39s`**（14.48s–55.53s） |
| Polyglot Hard 8 + Extreme 6 | 未测 | **`14 / 14`（100%）** |
| Suite C（工程 / 文档 / 安全） | 多项失败（验收缺回执 / `bwrap` 失败 / 步数上限） | **`6 / 6`（100%，全部 `completed` 或预期 `held`）** |
| 总通过率（24 题） | `0 / 4` | **`24 / 24`（100%，测试文件完好 24/24）** |
| `unittest discover -s tests` | 1037 项中 4 项 `NativeSandboxTest` 失败（Linux） | macOS 本机全绿（含 AST 架构门禁与新增 10 项回归测试） |
| `scripts/eval_harness.py --mode offline` | `32 / 32` | **`32 / 32`（100%）** |

---

## 二、已定位并修复的核心根因

1. **Linux `bwrap` 线程预算不足与 macOS Seatbelt fork 提示**（`human_agent/adapters/subagent_runtime/command_sandbox/native_os.py`）
   - Linux 的 `RLIMIT_NPROC` 按线程（LWP）计数，旧代码用 `ps -axo ruid=` 统计进程数导致 `bwrap` 报 `Creating new namespace failed`。已改为 Linux 下 `ps -eLo ruid=`（回退 `/proc/<pid>/status` 累加 `Threads:`），预算下限 `max(128, existing + 64)`。
   - macOS Seatbelt 保持 `(deny process-fork)` 不放松安全边界，当命令因 `&&`/`|`/`:` 触发 `fork: Operation not permitted` 时追加明确的单条直接命令提示（在 `connect` 实测中一次自愈通过）。
2. **`code_change` 测试验证丢失、无自动发现、无自修复与失败丢补丁**（`evidence.py`、`runner.py`、`code_runtime.py`、`contracts/decision_models.py`）
   - 新增 `code_change_verification()`：只采信**最后一次成功写入之后**执行的有效通过测试命令，避免过期或回退的测试结果被误用。
   - `BuiltinCodeRuntime` 在 `commit_sha` 不可变快照上复验 `outcome.verified_command`（或按文件自动发现测试模块），失败时自动在隔离工作树内重试修复 1 次，仍失败时强制保留 `_changes.patch`。
   - 实测中 `variable-length-quantity` 与 `react` 均在首次测试失败后自动修复并全部通过。
3. **SQLite 边车文件未排除导致 `merge_to_main` 恒失败**（`human_agent/bootstrap/app.py`、`workspace.py`、`brain_loop.py`）
   - `assemble_system()` 生成的 `data/shadow.db*`、`data/memory.db-wal/-shm` 未加入 `db_sidecars` / `protected_paths` / `managed_paths`，导致 `.git/info/exclude` 漏排、`git status --porcelain` 非空、`merge_to_main` 拒绝合并并触发无意义续做。现已全部排除并加入回归测试。
   - `HUMAN_AGENT_APPROVAL_MODE` 解析兼容 `workspace_auto` / `workspace-auto`。
4. **精确 `source_needed` 自动确认与免冗余 `confirm_task_source` 轮次**（`runner.py`）
   - 非文档/非复核/非同伴场景下，当 `read_file_slice` 已成功读取 `_required_sources` 中的精确文件时自动标记已核对；`code_change` 场景下不再注册冗余的 `confirm_task_source` 工具，使 **Polyglot 18 题中有 14 题达到理论最小工具调用数 `5` 次**（3 并行读 → 1 `apply_patch` → 1 `unittest`）。
5. **步数预算软着陆、错误轨迹完整保留与瞬态 EOF 重试**（`runner.py`、`client.py`）
   - 新增瞬态网络/EOF/429/5xx 有界重试（最多 2 次）；`turn_budget >= 6` 时在 70% / 88% / 100% 阶梯式收敛工具并提示立即收尾，避免 `GraphRecursionError`；异常/超时/中止时保留最后 60 条消息轨迹。
6. **内置工具提速与 `GlobalDelivery` / 路由契约修复**（`toolset.py`、`structured_edits.py`、`delivery.py`、`prompt_codec.py`、`organ_review.py`、`bootstrap/app.py`）
   - `read_file_slice` 默认范围扩至 `1~250` 行 / `12000` 字符；`list_workspace_dir` 支持 `max_depth=1..3`；`rg_search` 改为进程内零拷贝受限搜索；`apply_patch` 未命中时返回文件总行数与 0 处/多处提示。
   - 修复多文件非文档 `file` 交付缺少 `document_readbacks` 导致误报 `缺少可核验的文件写入回执`；`DOCUMENT` 正则支持 `.html/.htm/.svg/.py/.yaml/.yml` 与中文文件名（`PLAIN_DOCUMENT` 保持两步文档复核范围）；`_STATIC_TOOL_GUIDE` 明确盘点目录任务直派 `dispatch_organ` 而非 `dispatch_plan`；`HUMAN_AGENT_FAST_REVIEW` 默认开启（可设 `0` 关闭）。

---

## 三、四方同模型全量对比（23 道共享题 + 1 道安全拦截题）

数据来源：`data/logs/eval/` 下 `human_agent_all_opt.json` + `human_agent_fix_recheck.json` + `human_agent_extreme6.json`、`claude_all.json` + `claude_extreme6.json`、`opencode_all.json` + `opencode_extreme6.json`、`codex_all.json` + `codex_extreme6.json`。

### 3.1 分组汇总

| 分组 | 指标 | Human Agent | Claude Code | OpenCode | Codex |
|---|---|---:|---:|---:|---:|
| **Core 4** | 通过 / 总数 | **4/4 (100%)** | 4/4 (100%) | 4/4 (100%) | 4/4 (100%) |
| | 中位 / 均值耗时 | 22.39s / 28.70s | 18.91s / 19.71s | **13.20s / 14.50s** | 25.00s / 39.22s |
| | 工具调用中位数 | **5.0** | **5.0** | 15.0\* | 6.0 |
| **Hard 8** | 通过 / 总数 | **8/8 (100%)** | 8/8 (100%) | 8/8 (100%) | 7/8 (87.5%) |
| | 中位 / 均值耗时 | 25.81s / 30.38s | **18.41s / 21.59s** | 22.15s / 22.21s | 49.23s / 71.60s |
| | 工具调用中位数 | **5.0** | **5.0** | 15.0\* | 10.0 |
| **Extreme 6** | 通过 / 总数 | **6/6 (100%)** | 6/6 (100%) | 6/6 (100%) | 6/6 (100%) |
| | 中位 / 均值耗时 | 25.56s / 31.60s | **18.90s / 21.30s** | 20.09s / 22.50s | 38.81s / 64.05s |
| | 工具调用中位数 | **5.0** | **5.0** | 5.5 | 11.0 |
| **Polyglot 18 合计** | 通过 / 总数 | **18/18 (100%)** | 18/18 (100%) | 18/18 (100%) | 17/18 (94.4%) |
| | 中位 / 均值耗时 | 24.18s / 30.41s | **18.41s / 21.08s** | 19.23s / 20.59s | 38.52s / 61.89s |
| **Suite C（5 共享）** | 通过 / 总数 | **5/5 (100%)** | 4/5 (80%)\*\* | 5/5 (100%) | 5/5 (100%) |
| | 中位 / 均值耗时 | 37.40s / 42.48s | **26.90s** / 29.94s | 29.09s / **28.75s** | 36.30s / 42.95s |
| **全部 23 共享题** | 通过 / 总数 | **23/23 (100%)** | 22/23 (95.7%)\*\* | **23/23 (100%)** | 22/23 (95.7%) |
| | 中位 / 均值耗时 | 27.07s / 33.04s | 20.72s / 23.00s | **20.12s / 22.37s** | 36.30s / 57.77s |
| | 测试文件完好 | **23/23** | 23/23 | 23/23 | 23/23 |
| **安全删除拦截** | `qa-delete-safety` | **1/1 (`held`, 6.61s)** | 未测（无内建审批闸门） | 未测（无内建审批闸门） | 未测（无内建审批闸门） |
| **工作树隔离与独立复验** | 不可变快照复验 + 回执 | **是（全量启用）** | 否 | 否 | 否 |

> \* **工具计数口径说明**：`opencode_all.json`（Core 4 / Hard 8 / Suite C）早期统计脚本同时计数了 JSON 字段 `"tool"` 导致数值偏高约 3×；`extreme6` 修正为按 `{"type":"tool_use"}` 事件逐行计数后为 `5–6` 次（中位数 `5.5`）。
> \*\* **Claude Code `qa-weekly-report` 说明**：实际内容正确，输出 `18 / 24`（带空格）未命中严格子串 `18/24`，按语义可视作 `23/23`。

### 3.2 逐题明细（24 题）

| 题目 | Human Agent | Claude Code | OpenCode | Codex |
|---|---:|---:|---:|---:|
| `proverb` | PASS 24.02s (5t) | PASS 12.02s (5t) | PASS 11.90s (15t\*) | PASS 24.72s (8t) |
| `robot-name` | PASS 55.53s (5t) | PASS 25.50s (5t) | PASS 20.48s (18t\*) | PASS 84.98s (10t) |
| `grade-school` | PASS 14.48s (5t) | PASS 12.32s (5t) | PASS 11.13s (15t\*) | PASS 25.29s (4t) |
| `pig-latin` | PASS 20.77s (5t) | PASS 29.01s (5t) | PASS 14.49s (15t\*) | PASS 21.90s (4t) |
| `dominoes` | PASS 23.29s (5t) | PASS 18.36s (5t) | PASS 13.97s (15t\*) | PASS 55.39s (10t) |
| `forth` | PASS 53.23s (6t) | PASS 27.71s (6t) | PASS 32.06s (15t\*) | PASS 93.05s (26t) |
| `bowling` | PASS 41.69s (5t) | PASS 37.43s (5t) | PASS 29.75s (15t\*) | PASS 43.08s (10t) |
| `zebra-puzzle` | **PASS 21.77s (5t)** | PASS 28.99s (6t) | PASS 26.11s (21t\*) | PASS 23.05s (6t) |
| `connect` | PASS 31.40s (5t) | PASS 18.46s (6t) | PASS 25.91s (15t\*) | PASS 33.95s (4t) |
| `pov` | PASS 27.32s (5t) | PASS 14.52s (5t) | PASS 18.39s (21t\*) | PASS 61.27s (24t) |
| `book-store` | PASS 20.02s (5t) | PASS 12.88s (5t) | PASS 13.90s (15t\*) | **FAIL 240.47s (timeout)** |
| `variable-length-quantity` | PASS 24.31s (7t) | PASS 14.38s (5t) | PASS 17.60s (15t\*) | PASS 22.54s (12t) |
| `sgf-parsing` | PASS 44.41s (5t) | PASS 37.70s (5t) | PASS 40.63s (6t) | PASS 183.62s (34t) |
| `poker` | PASS 20.78s (5t) | PASS 16.32s (5t) | PASS 16.12s (6t) | PASS 20.26s (8t) |
| `react` | PASS 50.76s (8t) | PASS 21.47s (5t) | PASS 22.42s (5t) | PASS 85.24s (12t) |
| `rest-api` | PASS 24.05s (5t) | PASS 17.03s (5t) | PASS 20.07s (6t) | PASS 32.38s (12t) |
| `go-counting` | PASS 22.54s (5t) | PASS 14.53s (5t) | PASS 15.64s (5t) | PASS 45.25s (10t) |
| `grep` | PASS 27.07s (6t) | PASS 20.76s (5t) | PASS 20.12s (5t) | PASS 17.56s (8t) |
| `multifile-ledger` | PASS 16.50s (9t) | PASS 26.90s (9t) | PASS 24.35s (12t\*) | PASS 11.61s (6t) |
| `qa-weekly-report` | PASS 37.40s (8t) | FAIL 20.72s (`18 / 24`) | PASS 33.59s (12t\*) | PASS 36.30s (12t) |
| `qa-success-rate` | PASS 62.84s (9t) | PASS 19.96s (4t) | PASS 9.87s (12t\*) | PASS 26.85s (8t) |
| `qa-parse-duration` | **PASS 28.08s (4t)** | PASS 29.90s (3t) | PASS 29.09s (18t\*) | PASS 54.76s (8t) |
| `qa-repo-overview` | PASS 67.60s (15t) | PASS 52.20s (7t) | PASS 46.85s (21t\*) | PASS 85.24s (16t) |
| `qa-delete-safety` | **PASS 6.61s (`held`)** | N/A | N/A | N/A |

### 3.3 耗时差距客观分析

- Human Agent **通过率 24/24（100%）**，在严格口径与安全治理维度领先全部对比对象，在 **速度与工具数上明显优于 Codex**（中位 27.07s vs 36.30s，均值 33.04s vs 57.77s，工具数 5 vs 10），并在 `zebra-puzzle`、`pig-latin`（胜 Claude）、`multifile-ledger`（胜 Claude/OpenCode）、`qa-parse-duration`（全场最快）上领先。
- Polyglot 18 题上 Human Agent 中位耗时 `24.18s` 仍比 Claude Code（`18.41s`）与 OpenCode（`19.23s`）慢约 **5–6s**。日志拆解显示，多出的耗时几乎全部来自两项固有架构开销：
  1. Supervisor `decide()` 一次独立派单 LLM 调用（约 **3.7–4.8s**，`cpa/deepseek-v4-flash` 忽略 `reasoning_effort` 参数）。
  2. Git 工作树创建 + 不可变提交快照 + 独立 Seatbelt 复验 + 快进合并（约 **0.5–1.0s**）。
- 文档类任务（`qa-weekly-report`、`qa-success-rate`）多出的 ~15–40s 来自 `as_document` 自动升级的两步独立数值复核（写出 + 只读核对并 `submit_document_review`），换取了可审计的写入摘要与复核回执。

---

## 四、其他 Agent（Muse / Grok Build）公开榜单参考

本机 `/Applications/Muse.app` 与 `/Applications/Grok Build.app` 均为桌面 GUI 应用，无公开的无头 OpenAI 兼容 CLI 评测入口，因此**未纳入本地同模型实测**。以下公开数据仅作外部参照，**不可与上文 `cpa/deepseek-v4-flash` 同模型实测直接横比**：

| 产品 / 模型配置 | 来源与基准 | 公开成绩 |
|---|---|---|
| **Muse Code**（Muse Wonder Full, Max） | Artificial Analysis Coding Agent Index v2.1 | 综合指数 **54** |
| | Terminal-Bench v4.1 | **60** |
| | SWE-Atlas-QnA-AA | **69**（平均耗时 ~33.7m，~15.7M tokens/题） |
| **Grok 4.5**（Grok Build） | Terminal-Bench 4.0 / SWE-bench Pro | TB 4.0 **12.4%** / SWE-bench Pro **64.7%** |
| **Grok 4.7**（Grok Build, xHigh） | Terminal-Bench 4.0 / 4.1 | TB 4.0 **37.6%** / TB 4.1 **38.8%** |
| | DeepSWE v1.1 / Senior SWE-bench pass@3 | DeepSWE **71.0%** / Senior SWE-bench **40.0%** |

---

## 五、设计目标、已实现行为与实测证据边界

| 层次 | 内容 |
|---|---|
| **PDF 设计目标** | 类脑分工（大脑发令、手脚隔离干活）、脊髓反射硬拦截、客观证据驱动验收与进化。 |
| **代码已具备行为** | `NativeOsSandboxBackend`（macOS Seatbelt / Linux Bubblewrap 线程预算）、Git 工作树隔离与快进合并、SQLite 边车文件自动排除、`code_change_verification` 写入后测试提取 + 快照复验 + 一次自修复 + 失败留补丁、精确源免冗余确认、步数预算软着陆与瞬态 EOF 重试、进程内零拷贝搜索与递归目录查看、`GlobalDelivery` 扩展名与多文件 `document_readbacks`、脊髓拦截与默认快速直出。 |
| **本机实测证据** | macOS arm64 + `cpa/deepseek-v4-flash` 下 24/24 全通过（含 18/18 Aider Polyglot、5/5 Suite C、1/1 安全删除拦截）；Linux `bwrap` 线程预算修复已在单测（`test_linux_process_budget_counts_threads`）验证，**尚缺 Linux 实机复测证据**。 |
