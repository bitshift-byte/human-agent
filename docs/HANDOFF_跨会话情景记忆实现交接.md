# Human Agent 跨会话情景记忆与渐进式回查——执行交接文档

> **给接手 Agent 的开场指令**：
> 「请先完整阅读 `AGENTS.md`、`docs/SPEC_跨会话情景记忆与渐进式回查架构.md` 与本交接文档 `docs/HANDOFF_跨会话情景记忆实现交接.md`，按阶段完成代码实现、全量单测、旧库迁移校验、真实模型端到端复验及架构笔记同步。」

---

## 1. 任务背景与一句话目标

* **现象复现**（证据位于 `data/brain.db` 第 30–33 轮及 `data/logs/neural_events.jsonl`）：
  1. 用户在旧会话 `c9bb4174` 让 `organ_search_eyes` 检查项目可优化项，专员生成了报告 `data/logs/task_1f51ed3ebbb44bd5_report.md` 并在聊天给出高/中优先级优化清单。
  2. 用户新建会话 `4dcab6fb` 问「我刚才要你优化的东西你还记得吗？」，因 `recall_conversation` 只查当前 `session_id` 而彻底失忆。
  3. 用户追问「你找一下？」，第 1 次 `recall_conversation` 误把上一轮自己的道歉挂进 `recalled_notes`（自回声污染），第 2 次 `miss` 后模型发出 `dispatch_organ(target_organ="organ_search_eyes")` 却被 `brain_loop.py` 硬编码拦截改写成反问句。
* **核心目标**：在不破坏**“新建会话聊独立新事零串台”**的前提下，落地**三层渐进式跨会话情景记忆**（极简跨会话目录 `recent_sessions` + 本会话/全工作区级联 FTS5 回查 + 产物路径透传 `TaskContextPack` + 显式查找工单精确放行）。

---

## 2. 运行环境与强制门禁命令

1. **Python 与前端环境**：
   * Python 虚拟环境：`.venv/bin/python`（已含 `langchain` / `langgraph` / `openai` / `numpy` / `pydantic`）。
   * 模型配置：根目录 `.env`（本地网关 `http://127.0.0.1:3425/v1`，模型 `https-cpa-apikey-chat/GLM`，注意网关**不支持远程 embeddings**）。
2. **必过门禁命令（缺一不可）**：
   * **全量单测与 AST 架构门禁**：
     ```bash
     env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v
     ```
   * **前端类型检查与构建**（触及 `DesktopSnapshot` 序列化字段时同步检查）：
     ```bash
     npm --prefix web run build
     ```
   * **架构决策笔记校验**（完工同步 `.agents/notes/` 后执行）：
     ```bash
     npx tsx ~/.agents/skills/write-notes-like-deepseek/scripts/verify-agent-note-tree.ts
     npx tsx ~/.agents/skills/write-notes-like-deepseek/scripts/verify-agent-note-format.ts
     npx tsx ~/.agents/skills/write-notes-like-deepseek/scripts/verify-archived-agent-notes.ts
     ```

---

## 3. 绝对不可踩的红线与既有单测约束

1. **AST 门禁（`tests/test_architecture_guardrails.py`）**：
   * `human_agent/core/` **严禁导入** `sqlite3`、`openai`、`urllib`、`http` 或 `human_agent.{adapters,organs,channels,dashboard,bootstrap}`。
   * 跨包导入必须走子包 `__init__.py` 公开出口，严禁导入私有叶模块（如 `from human_agent.adapters.storage.sqlite.store import ...` 会直接挂门禁！）。
2. **既有单测兼容性（`tests/test_context_recall.py` 必读陷阱）**：
   * `test_sqlite_keyword_search_ranks_matches_and_excludes_pending_and_other_sessions`（L381）：直接测 `search_session_turns("main", ...)`，**必须保留 `search_session_turns` 原签名与单会话隔离语义不变**；跨会话检索请新增 `search_workspace_turns` 与 `list_recent_session_summaries`。
   * `test_sqlite_fallback_pins_deep_reply_match_without_a_live_topic`（L398）：当本会话 `"main"` 已经命中 `"V19"` 时，**绝不能混入 `"private"` 会话的 `"X00"`**。因此 `scope="auto"` 必须严格遵守**“本会话命中即停止，仅在本会话未命中时才 fallback 跨会话”**。
   * `test_sqlite_search_keeps_numbered_references_and_unicode_words_literal`（L412）：搜 `"第2页"` 不能误命中 `"第20页"`，搜 `"Straße"` / `"STRASSE"` 仍需大小写折叠命中。FTS5 召回候选后请保留编号词与精确词元过滤/重排。
   * `test_miss_cannot_dispatch_a_specialist_to_act_on_missing_context`（L449）：输入 `"沿用刚才的概览生成图解"` 在全库 `miss` 时**仍须拦截派单并反问**！只有当用户输入属于**显式查找请求**（如 `"你找一下？"` / `"去日志里查一下"`）且派发的是只读检查工单（`expected_result == "inspect"`）时才放行 `dispatch_organ`。
3. **跨实例隐私边界**：
   * `ASK_PEER` 发往共享空间的工单 `context_pack` 恒为 `None`，严禁把跨会话回查笔记泄露给远端同伴。

---

## 4. 涉及文件与分步修改清单

详细数据结构与算法见 `docs/SPEC_跨会话情景记忆与渐进式回查架构.md` §5，以下为精确到文件的落盘导航：

| 顺序 | 文件路径 | 修改要点 |
| :--- | :--- | :--- |
| **Step 1** | `human_agent/contracts/conversation_models.py`<br>`human_agent/contracts/decision_models.py`<br>`human_agent/contracts/__init__.py` | 1. 将 `adapters/storage/sqlite/store.py` (L30–38) 的 `_cjk_fts_tokens` 提取为 `contracts` 公开函数 `cjk_fts_tokens` 并在 `__init__.py` 导出。<br>2. 新增 `SessionSummary`；`RecalledContextItem` 增加带默认值的 `source_session_id: str \| None = None`、`artifact_paths: list[str] = field(default_factory=list)`；`RecallRequest` 增加 `session_id: str \| None = None`、`scope: Literal["auto", "session", "workspace"] = "auto"`；`DesktopSnapshot` 增加 `recent_sessions: list[SessionSummary] = field(default_factory=list)` 并在 `to_dict()` 导出。 |
| **Step 2** | `human_agent/ports/conversation_store.py`<br>`human_agent/adapters/storage/sqlite/conversations.sql`<br>`human_agent/adapters/storage/sqlite/conversations.py`<br>`human_agent/adapters/storage/sqlite/store.py` | 1. `store.py` 改为从 `human_agent.contracts` 导入 `cjk_fts_tokens`。<br>2. `conversations.sql` 新增 `CREATE VIRTUAL TABLE IF NOT EXISTS workspace_turns_fts USING fts5(user_tokens, reply_tokens, artifact_tokens)`（`rowid = workspace_turns.sequence`）。<br>3. `conversations.py` 初始化时幂等回填未索引的存量 `status == 'replied'` 轮次；`_save` 在 `replied` 时同步更新 FTS5；过滤纯寒暄与“未查到历史/你指的是哪项内容”的空转道歉轮次。<br>4. 实现 `list_recent_session_summaries`（≤3 条）与 `search_workspace_turns`（返回文本、会话标题、时间，并从 `turn.tasks` 及正文提取 `artifact_paths`）。 |
| **Step 3** | `human_agent/core/supervisor/desktop_builder.py` | 1. **修自回声**：`recall_local` 在未指定 `request.topic_id` 时，排除当前活跃桶 `self._topic` 中已在 `desktop.recent_turns` 窗口展示的轮次。<br>2. `pin_recalled_note` 去重键包含 `source_session_id`；`restore_state` 兼容缺少新字段的旧会话快照。 |
| **Step 4** | `human_agent/core/supervisor/brain_loop.py` | 1. `_process_user_message` 为桌面填充 `recent_sessions`。<br>2. `_recall_context` 实现三级级联（本会话内存桶 → 本会话 SQLite → `scope in {"auto", "workspace"}` 时跨会话 SQLite，冷启动模糊追问支持按最近实质轮次兜底），跨会话命中统一走 `pin_note` 并写入 `source_session_id` 与 `artifact_paths`。<br>3. `_build_context_pack` 将 `desktop.recalled_notes` 的 `artifact_paths` 并入 `TaskContextPack.recent_artifacts`（总上限 5）。<br>4. `_decide_with_recall` 在 `missing_context` 时对“显式查找请求 + 只读 `inspect` 派单”精准放行，其余盲目执行/记忆修改继续拦截。 |
| **Step 5** | `human_agent/adapters/llm/openai_compat/prompt_codec.py`<br>`web/src/types/neural.ts` | 1. `RecallArgs` 增加 `session_id` 与 `scope`；`build_messages` 渲染 `【工作区近期其他会话目录】`（注明独立新问题忽略）并在 `recalled_notes` 展示 `关联文件`。<br>2. `web/src/types/neural.ts` 同步 `DesktopSnapshot` 的可选类型字段。 |
| **Step 6** | `tests/test_context_recall.py`<br>`.agents/notes/implemented/architecture/2026-12-05-neural-supervisor-package-architecture.md` | 1. 补齐跨会话回查、产物透传 `TaskContextPack`、自回声消除、中文双字 FTS5 召回、本会话优先隔离、显式查找放行与存量 `brain.db` 副本迁移单测。<br>2. 实测通过后原地更新架构笔记中「会话上下文主动回查」章节（遵循现在时态，不新建碎片笔记）。 |

---

## 5. 端到端实测验收标准（Definition of Done）

接手 Agent 在汇报完成前，必须逐项核实以下 4 条客观证据：

1. **离线单测全绿**：`env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v` 0 失败，`test_architecture_guardrails.py` 通过。
2. **存量真实数据库兼容性**：复制当前仓库 `data/brain.db` 到 `/tmp/` 临时目录，用代码打开后验证自动回填 30+ 轮 FTS5 索引、跨会话搜 `"优化"` 直接命中第 30 轮 `task_1f51ed3ebbb44bd5_report.md`，且 `PRAGMA integrity_check` 为 `ok`（**严禁直接污染或删除仓库原有 `data/brain.db`**）。
3. **真实 GLM 模型跨会话复验**（在独立临时工作区启动服务）：
   * **场景 A（跨会话追问不失忆）**：会话 1 让检索专员生成优化报告 → 新建会话 2 问「我刚才要你优化的东西你还记得吗？」→ 验证 `recall_conversation` 跨会话命中并准确答出优化项。
   * **场景 B（跨会话产物接着干）**：在会话 2 继续说「把刚才报告里提到的第一项再详细分析一下」→ 验证派发专员的 `TaskContextPack` 自动带上报告路径并读取成功。
   * **场景 C（独立新会话零串台）**：新建会话 3 问「用一句话解释什么是二分查找」→ 验证不调回查、不混入任何优化报告内容。
4. **前端构建与笔记门禁全绿**：`npm --prefix web run build` 与 `verify-agent-note-*` 三个脚本全部通过。
