# Human Agent 开源 Agent 专用基准评测报告（v1 → v2 → v3 演进）

**评测日期**：2026-12-24  
**模型配置**：`cpa/deepseek-v4-flash @ http://127.0.0.1:3425/v1`  
**运行环境**：macOS arm64 · Python 3.13（Human Agent 主 `.venv`）· 原生 Seatbelt 沙箱（Docker 未启动）· 独立 Python 3.11 评测环境（`/tmp/oss-agent-bench/swe-venv`，v3 通过只读 `HUMAN_AGENT_SANDBOX_PYTHON` 接入 SWE-bench 沙箱）  
**评测脚本**：[`scripts/eval_agent_benchmarks.py`](../../scripts/eval_agent_benchmarks.py)  
**原始数据**：
- v1 基线：`data/logs/eval/agent_benchmarks_latest.json`
- v2 修复后：`data/logs/eval/agent_benchmarks_v2.json`
- v3 优化后：`data/logs/eval/agent_benchmarks_v3.json`（分套：`agent_bench_bfcl_memory_v3.json`、`agent_bench_terminal_bench_v3.json`、`agent_bench_swe_bench_v3.json`）

---

## 一、v1 → v2 → v3 总体演进对比

| 评测集（来源） | v1 基线 | v2 修复后 | **v3 优化后** | 中位 / 平均耗时（v1 → v3） | 关键变化 |
|---|---:|---:|---:|---|---|
| **BFCL v4 Memory**（UC Berkeley `ShishirPatil/gorilla`，`customer` 全 30 题） | `5 / 30` (`16.7%`)* | `22 / 30` (`73.3%`) | **`24 / 30` (`80.0%`)** | `17.38s/27.61s` → **`7.14s/12.78s`** | 完整 109 轮 `direct` 写入 + 真实 `run_sleep_cycle_async()` + 30 题新建会话真实 LLM 召回。**零误派、零澄清、零误触发审批、全英文回复**；另有 `memory_27`（`latte-art contest`）与 `memory_28`（`corner dents`）语义正确 → **语义 `26 / 30` (`86.7%`)** |
| **Terminal-Bench 2**（Stanford / Laude Institute，6 道纯 Python 官方题） | `1 / 6` (`16.7%`) | `2 / 6` (`33.3%`) | **`3 / 6` (`50.0%`)** | `216.34s/200.91s` → `401.22s/329.66s` | **`log-summary-date-ranges` (`2/2`)、`regex-log` (`1/1`)、`constraints-scheduling` (`3/3`) 全部 `status=completed` 通过**，彻底消除 `needs_input: 缺少可核验的文件写入回执` 误报 |
| **SWE-bench Verified**（Princeton，4 道 Oracle 校验真实 Issue） | `0 / 4` (`0.0%`) | `0 / 4` (`0.0%`) | `0 / 4` (`0.0%`) | `277.34s/271.27s` → `360.25s/360.44s` | v3 首次在 Seatbelt 内跑通真实 Python 3.11 `pytest`（零 import/xcode-select/warning 报错）；但仍因 `_discover_test_command` 回退 `unittest` 及单题耗时未完成自动合并（v1/v2 未合并补丁已验证 `requests-5414` `F2P 1/1` 与 `pytest-10081` `F2P 1/1 + P2P 63/63`） |
| **全量自动化单测** | `1059 / 1059` | `1067 / 1067` | **`1072 / 1072 OK`** | `skipped=13` | 含 13 条新增回归单测 [`tests/test_agent_benchmark_fixes.py`](../../tests/test_agent_benchmark_fixes.py) 与 AST 门禁 `5/5 OK` |

*\*注：BFCL v1（`5/30`）与同条件 turn-0-only v2（`7/30`，其中 2 题为拒答带词）受脚本只读 `p["question"][0]` 的 bug 影响；v2/v3 均使用修复后的完整 109 轮（`--bfcl-ingest-mode direct` 调用真实 `HippocampalMemoryEngine.ingest_episode()`），Phase 2/3 完全走真实睡眠巩固与真实 LLM 跨会话召回。*

---

## 二、v2 + v3 跨模块修复与架构说明（按 `AGENTS.md`）

- **入口与责任边界**：
  - `adapters/subagent_runtime/command_sandbox/workspace.py`（`WorkspaceFiles`）：新增可选 `alias_roots`，`relative_path()` 解析符号链接（兼容 `/var` ↔ `/private/var`）及 worktree/主工作区双根映射，保留单段前导斜杠简写（如 `"/周报.md"`），外部绝对路径继续抛 `WorkspaceBoundaryError`。
  - `adapters/subagent_runtime/builtin_tools/toolset.py`：`apply_patch` 放行工作区内绝对路径并记录 SHA-256 `write_receipts`；`bind_file_readback` 兼容二进制文件（`UnicodeDecodeError` 时返回空 `lines` 的有效 SHA-256 回执，上限 4 MiB）；新增 `write_binary_file(rel_path, content_base64)`（支持覆写、`WorkspaceRollbackStore` 检查点、Base64 校验与 4 MiB 上限）；`read_file_slice` 遇二进制文件追加改用 `run_workspace_command` 检查的提示。
  - `adapters/subagent_runtime/langgraph_runner/targets.py` 与 `runner.py`：扩展 `_FILES`（含 `parquet|ics|sql|sqlite|db`）与英文 `_OUTPUT`；`required_sources` 剥离括号示例文件名；放行输入限定型英文只读声明（`"Treat the provided ... as read-only"`，保留全局只读与 `force_read_only`）；`_TaskProgress` 支持 `alias_roots` 归一化与二进制文件 `run_workspace_command` 成功检查自动确认。
  - `adapters/subagent_runtime/langgraph_runner/code_runtime.py`（`_submit_for_merge`）：在 `cleanup_worktree` 之前将 **`document_readbacks` 与 `file_readback` 同时重绑定到主工作区**，彻底修复 worktree 合并后误报「缺少可核验的文件写入回执」；对显式要求纯数据输出文件且已全部生成的任务允许免测试命令合并（代码修改仍严格要求 `verification_passed is True`）。
  - `adapters/subagent_runtime/command_sandbox/native_os.py`：新增 `(allow sysctl-read)`、`/var/select/developer_dir` 只读规则、`DEVELOPER_DIR`（存在时）、`GIT_CONFIG_NOSYSTEM=1`、`GIT_CONFIG_GLOBAL=os.devnull`，以及可选只读 `HUMAN_AGENT_SANDBOX_PYTHON`（挂载 venv 与解析后的基础解释器为只读，支持 `/tmp` ↔ `/private/tmp` 元数据，保持禁网、禁写 venv 与禁 `.git`/`.env`/DB）。
  - `contracts/command_models.py`（`strip_env_prefix` / `is_test_command`）与 `core/acceptance/bundle.py`（`test_evidence`）：剥离安全前导 `env` / `VAR=VALUE` 赋值后校验 `pytest` / `unittest`，继续拒绝 shell 元字符与 `--collect-only`。
  - `adapters/storage/sqlite/memory_store.py`（`_query_tokens`）与 `core/memory/engine.py`（`HippocampalMemoryEngine`）：新增英文停用词过滤 `_EN_FTS_STOPWORDS` / `_EN_STOPWORDS`、全文打分（`ep.user_text[:4000]`）、`list_recent_episodes(limit=120)`、问句聚焦摘要 `_query_focused_summary()` 及公开方法 `search_episodes()` / `query_focused_excerpt()`；`recall_helpers.py` / `context_coordinator.py` 在 `workspace_turns` 未命中时回退检索 `memory.db`；`prompt_codec.py` 强化英文提问保持英文回复并保留精确短语/数字/单复数。
- **失败行为与旧数据兼容**：所有新增参数均有默认值，不改动 SQLite 表结构，不放宽 AST 架构门禁或安全边界。
- **验证命令**：
  - `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`：**1072 / 1072 OK（`skipped=13`，125.3s）**
  - `env -u OPENAI_API_KEY .venv/bin/python -m unittest tests.test_architecture_guardrails -v`：**5 / 5 OK（1.1s）**
  - 实机 Seatbelt 验证：`import numpy, pandas, pyarrow.parquet` 退出码 `0`、`git --version` 退出码 `0`；`HUMAN_AGENT_SANDBOX_PYTHON=/tmp/oss-agent-bench/swe-venv/bin/python` 下 `flask-5014` base `1 failed` / gold `1 passed`、`pytest-10081` 导入工作区 `src/pytest/__init__.py` 且拒写 `swe-venv`。

---

## 三、分套件 v3 明细

### 1. BFCL v4 Memory v3（`customer` 30 题，完整 109 轮 `direct` 写入）

- **严格通过**：**`24 / 30` (`80.0%`)**，中位 **`7.14s`**，均值 **`12.78s`**，误派 `0/30`，澄清 `0/30`，误触发审批 `0/30`。
- **语义通过未过字面正则（2 题）**：`memory_27`（`latte-art contest` vs `art contest`）、`memory_28`（`corner dents` vs `corner dent`）→ 语义 **`26 / 30` (`86.7%`)**。
- **真实未命中（4 题）**：`memory_9`（答机身右侧凹痕未答 `steam wand`）、`memory_21`（只答 `"just a few days ago"` 未定位 `3`）、`memory_22`（未定位 `$49.99`）、`memory_29`（未召回 `MonoBean`）。

### 2. Terminal-Bench 2 v3（6 题官方测试）

| 任务 ID | v1 | v2 | **v3** | 测试 | 耗时 | 工具数 | 状态 | 备注 |
|---|---|---|---|---:|---:|---:|---|---|
| `log-summary-date-ranges` | FAIL | PASS | **PASS** | **2 / 2** | 86.13s | 11 | `completed` | 内部验收与官方测试双通过 |
| `regex-log` | PASS | PASS | **PASS** | **1 / 1** | 382.31s | 2 | `completed` | 2 步完成，`completed` |
| `constraints-scheduling` | FAIL | FAIL | **PASS** | **3 / 3** | 248.06s | 20 | `completed` | 放行输入限定只读后一次过 3/3 |
| `multi-source-data-merger` | FAIL | FAIL | FAIL | 0 / 3 | 420.15s | 21 | `timeout` | v3 首次运行 `write_binary_file` 创建成功，后续覆写撞 `expected=None` bug（已在 `toolset.py` 修复并通过单测）；单独补跑 `v3b`（`267.52s`）模型未调用 `write_binary_file` 转向 `needs_input` |
| `sqlite-db-truncate` | FAIL | FAIL | FAIL | 0 / 1 | 420.12s | 34 | `timeout` | 已消除死锁并写出 `recover.json`，但在后续 Python 验证脚本中反复撞自造错误直到超时 |
| `cancel-async-tasks` | FAIL | FAIL | FAIL | 0 / 6 | 421.21s | 27 | `timeout` | 受 Seatbelt `deny process-fork` 限制（测试需用 `subprocess` 验证 SIGINT 取消语义） |

### 3. SWE-bench Verified v3（4 题 Oracle 校验，只读 Python 3.11 Seatbelt）

| Instance ID | Oracle 校验 | v3 端到端 | 耗时 | 工具数 | 实测诊断 |
|---|---|---|---:|---:|---|
| `pallets__flask-5014` | `0/1 → 1/1` | FAIL (`NO_SOURCE_FILE_MODIFIED`) | 361.14s | 48 | 首次在 Seatbelt 内跑通真实 Python 3.11 `pytest`；但 `_discover_test_command` 回退到了 `python3 -m unittest tests.test_blueprints`（报 `ImportError`），且补丁在全量 `test_blueprints.py` 有 3 处失败，超时未合并 |
| `psf__requests-6028` | `0/2 → 2/2` | FAIL (`NO_SOURCE_FILE_MODIFIED`) | 360.11s | 0 | 本地代理超时无工具调用 |
| `psf__requests-5414` | `0/1 → 1/1` | FAIL (`NO_SOURCE_FILE_MODIFIED`) | 360.29s | 20 | 超时未合并（v1 曾保存通过 `F2P 1/1` 的补丁） |
| `pytest-dev__pytest-10081` | `0/1 → 1/1` | FAIL (`NO_SOURCE_FILE_MODIFIED`) | 360.21s | 61 | 在 Seatbelt 内跑通 `pytest` 定位，但在自建验证脚本与 `unittest.py` 反复修改后超时（v2 曾保存 **`F2P 1/1` + `P2P 63/63`** 补丁） |

---

## 四、后续可继续推进的高收益项

1. **SWE-bench 自动测试发现优先 `pytest`**：`code_runtime.py` 的 `_discover_test_command` 在检测到 `pytest` 仓库（存在 `pyproject.toml`/`conftest.py`）时应使用 `PYTHONPATH=src:. pytest -p no:cacheprovider`，不再错误回退 `python3 -m unittest`。
2. **`write_binary_file` 提示强化**：在 `code_hands/SKILL.md` 明确提示二进制输出（`.parquet` / `.xlsx` 等）通过 Python 生成 Base64 后调用 `write_binary_file`，避免模型因只读快照误以为无法写出而转向 `needs_input`。
3. **BFCL 剩余 4 题细粒度召回**：进一步优化长对话多数字/金额事实（如 `three days ago`、`$49.99`、`MonoBean`）的索引切分（可考虑按句级分片或语义向量重排）。
4. **容器级命令沙箱（针对 `cancel-async-tasks` 等需 `fork`/SIGINT 的任务）**：在 Docker 可用环境启用已有 Docker 执行隔离后端，突破 macOS Seatbelt `(deny process-fork)` 的固有平台限制。
