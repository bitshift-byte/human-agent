# Human Agent 大脑上下文记忆实现说明书（MTM 话题目录 + 主动回查 + 翻后留痕）

> **用途**：供执行 Agent / 开发人员直接实现与验收。
> **前置必读**：`AGENTS.md`、`tests/test_architecture_guardrails.py`、`human_agent/core/supervisor/desktop_builder.py`、`human_agent/core/supervisor/brain_loop.py`、`human_agent/adapters/llm/openai_compat/prompt_codec.py`

---

## 1. 问题与核心目标

### 真实复现问题
1. 专员刚输出完《Human Agent 项目概览》。
2. 用户紧接着问「解释详细一点，能画 html 图来讲解吗？」，分桶器误判为 `new` 新话题并开了空桶（`近期对话=0`），大脑直接失明回复“没有看到你之前想了解的内容”。
3. 用户再问「嗯？刚刚的话题你忘记了吗？」，依旧 `近期对话=0`，彻底失忆。

### 设计目标（借鉴 MemGPT / MemoryOS / SeCom / Threader）
1. **分桶不失明（MTM 话题目录常驻）**：即使分进了新桶，大脑桌面仍保留本会话最近其他话题的**极简一行目录**（不塞脏日志，只给目录）。
2. **不知道就主动去翻（`recall_conversation` 原生工具）**：当当前桶缺少背景、用户使用指代词或追问历史时，大脑**主动调用本地回查工具**去翻其他话题桶或 SQLite 持久化历史，严禁在未查档前回复“没看到之前的对话”。
3. **翻了下次再问还能带上（翻后持久化写回）**：翻出来的上下文**不能只用一轮就丢**，必须写回 `DesktopBuilder` 并持久化到会话状态——
   * 若本轮实际是在续聊某个旧桶 → **自动切回原话题桶**，后续追问自然延续；
   * 若是在新话题里跨桶引用了历史内容 → **把翻出的精简上下文挂载（Pin）到当前桶**，下次用户再继续问这个话题时，桌面自动带着这份已翻出的背景，且换到其他话题时自动熄灭不串台。

---

## 2. 端到端运行闭环

```mermaid
flowchart TD
    User["用户新消息"] --> Route["1. 分桶路由 (延续优先)\n隐式追问默认延续当前实质桶"]
    Route --> Build["2. 组装极简桌面 DesktopSnapshot\n当前桶近期对话 + 当前桶已挂载回查笔记 + 本会话其他话题一行目录"]
    Build --> Decide["3. 大脑 Supervisor 决策 (LLM)"]

    Decide -->|"上下文足够"| Final["直接回复 / 派专员 / 编排"]
    Decide -->|"上下文缺失或需跨话题细节\n主动调用 recall_conversation"| Recall["4. 本地毫秒级回查 (不派专员)\n查内存话题桶 + SQLite ConversationStore"]

    Recall -->|"命中的是原话题 (switch_topic)"| Switch["切回原 topic_id\n本轮及后续对话直接写入原桶"]
    Recall -->|"跨话题引用细节 (pin_note)"| Pin["提炼精简摘要写入当前桶 recalled_notes\n并持久化到会话状态 (下次再问自动带上)"]

    Switch & Pin --> Rebuild["5. 重建桌面 (已带回翻出内容)"]
    Rebuild --> Decide2["6. 大脑再次决策 (最多回查 2 次防死循环)"]
    Decide2 --> Final
```

---

## 3. 架构红线（不可违反）

1. **AST 门禁（`tests/test_architecture_guardrails.py`）**：
   * `human_agent/core/` 严禁导入 `sqlite3`、`openai`、`human_agent.adapters` 等基础设施包；跨包必须通过子包 `__init__.py` 导入。
   * 查 SQLite 历史必须通过 `human_agent/ports/conversation_store.py` 抽象协议进行，绝不在 `core/` 直接写 SQL。
2. **旧数据零迁移兼容**：
   * `DesktopBuilder.export_state()` 新增字段在 `restore_state()` 中必须用 `.get(..., {})` 提供默认值，确保现有 `data/brain.db` 旧会话无缝恢复。
3. **上下文防膨胀**：
   * 桌面上的 `other_topics` 最多 5 条，每条仅含 `topic_id` + 简短标题 + ≤ 40 字摘要；
   * 每个话题桶的 `recalled_notes` 最多保留 **3 条**（FIFO 淘汰），每条正文严格截断在 **600 字**以内，换话题即随旧桶熄灭。

---

## 4. 详细实现清单

### 4.1 契约扩展（`human_agent/contracts/decision_models.py`）

新增数据契约（并在 `human_agent/contracts/__init__.py` 导出）：

```python
@dataclass(slots=True)
class RecalledContextItem:
    source_topic_id: str | None     # 来源桶 ID（若是跨会话/按时间兜底可为 None）
    label: str                      # 简短标题，如 "Human Agent 项目概览"
    summary: str                    # 翻出的关键内容摘要（<= 600 字）
    recalled_at: str = field(default_factory=utc_now_iso)

@dataclass(slots=True)
class RecallRequest:
    topic_id: str | None = None     # 指定要翻的历史话题桶 ID
    query: str | None = None        # 关键词检索（内存桶 + SQLite 历史）
    recent_n: int = 3               # 按时间顺序兜底取最近 N 轮（1..6）
    mode: Literal["auto", "switch_topic", "pin_note"] = "auto"
```

向后兼容扩展现有契约（全带默认值）：
* `ActionType` 新增：`RECALL_CONVERSATION = "recall_conversation"`。
* `DesktopSnapshot` 新增：
  * `other_topics: list[TopicSummary] = field(default_factory=list)`
  * `recalled_notes: list[RecalledContextItem] = field(default_factory=list)`
* `BrainDecision` 新增：
  * `recall_request: RecallRequest | None = None`

### 4.2 端口扩展（`human_agent/ports/conversation_store.py`）

在 `ConversationStore` 协议及 SQLite 实现（`human_agent/adapters/storage/sqlite/conversations.py`）中补齐轻量查询方法（若已有类似分页方法可直接复用封装）：
* `search_session_turns(session_id: str, query: str | None = None, limit: int = 4) -> list[dict[str, str]]`：
  * `query` 为空时，按 `sequence DESC` 返回该会话最近 `limit` 轮的 `(user_text, assistant_reply_summary)`；
  * `query` 非空时，在当前会话的 `user_text` 与 `replies` 中做关键词匹配返回最相关的 `limit` 轮。

### 4.3 桌面与分桶增强（`human_agent/core/supervisor/desktop_builder.py`）

1. **存储与恢复 `recalled_notes`**：
   * 新增 `self._recalled_notes: dict[str, deque[RecalledContextItem]] = {}`（每桶 `maxlen=3`）。
   * `export_state()` 增加 `"recalled_notes"` 序列化；`restore_state()` 使用 `state.get("recalled_notes", {})` 兼容旧快照。
   * 淘汰旧桶时同步清理 `self._recalled_notes.pop(evicted, None)`。
2. **写回方法（保证“翻了下次再问能带上”）**：
   * `switch_to_topic(topic_id: str) -> bool`：若 `topic_id` 存在，将 `self._topic = topic_id` 并移到 LRU 末尾（`move_to_end`），返回 `True`。
   * `pin_recalled_note(item: RecalledContextItem, *, topic_id: str | None = None) -> None`：向指定桶（默认当前桶）写入 `RecalledContextItem`（按 `source_topic_id + label` 去重更新），确保下一轮构建桌面时自动带上。
   * `recall_local(request: RecallRequest) -> tuple[str | None, list[dict[str, str]], str]`：
     * 优先按 `topic_id` 从 `self._topics` 取该桶历史与摘要；
     * 其次按 `query` 在所有内存桶中检索匹配内容；
     * 否则按时间倒序跨桶取最近 `recent_n` 轮实质对话。
3. **桌面暴露 MTM 目录与已挂载笔记**：
   * `build()` 组装 `DesktopSnapshot` 时：
     * `other_topics`：取 `list_topic_summaries()` 中 `not item.is_current` 且有内容的最近 5 条（按 LRU 倒序）；
     * `recalled_notes`：取 `list(self._recalled_notes.get(self._topic, ()))`。
4. **源头减少误切空桶**：
   * 扩充 `_FOLLOW_UP` 正则，覆盖隐式追问与格式改写：如 `详细一点|展开说说|再解释|解释详细|画.*图|用\s*html|举个例子|具体说说|怎么理解|刚才|刚刚|前面|上面|忘了|忘记了吗`。
   * `append_turn("assistant", content, topic_id=...)` 写入较长的专员结果时，若该桶 `topic_meta["topic"]` 为空，自动从首行标题/前 24 字补全默认标题，方便 MTM 目录一眼看懂。

### 4.4 大脑原生工具与提示词（`human_agent/adapters/llm/openai_compat/prompt_codec.py` & `client.py`）

1. **新增 `RecallArgs(BaseModel)` 与工具定义 `recall_conversation`**：
   * 参数：`topic_id: NonBlank | None = None`、`query: NonBlank | None = None`、`recent_n: int = Field(default=3, ge=1, le=6)`、`mode: Literal["auto", "switch_topic", "pin_note"] = "auto"`。
   * 工具描述明确说明：
     > 当用户追问“刚才/上面/这个/详细一点/画图讲解”或引用历史内容，而当前对话窗为空或缺少对应背景时，立即调用此工具回查本会话的历史话题或最近记录。不要在未调用此工具前直接回复“没有看到之前的对话”。
2. **桌面提示词渲染（`build_supervisor_messages`）**：
   * 若 `desktop.recalled_notes` 非空，渲染为 `【已回查挂载的背景上下文】`（置于当前近期对话前，确保模型在后续轮次直接引用，无需重复翻）。
   * 若 `desktop.other_topics` 非空，渲染为 `【本会话其他近期话题目录（如需细节请调用 recall_conversation）】`，每条仅占一行：`topic_id | 主题 | 最近摘要`。
3. **路由器提示词纠偏（`ROUTER_SYSTEM_PROMPT`）**：
   * 明确强调：`continue` 包含隐式追问、要求展开/解释更详细、要求换呈现方式（如“画图/做 HTML/举个例子”）、以及质疑遗忘（如“刚才的话题忘了吗”）；只有明确引入全新独立主题时才输出 `new`。
4. **参数校验与决策解码**：
   * 模型调用 `recall_conversation` 时，解码为 `BrainDecision(action=ActionType.RECALL_CONVERSATION, reply_text="", recall_request=RecallRequest(...))`。

### 4.5 大脑回查循环与持久化写回（`human_agent/core/supervisor/brain_loop.py`）

在 `_on_user_message` 的决策阶段增加**有限自查闭环**（`MAX_RECALL_STEPS = 2`）：

1. 首次调用 `decision = await self._llm.decide(desktop)`。
2. 若 `decision.action == ActionType.RECALL_CONVERSATION` 且 `recall_steps < MAX_RECALL_STEPS`：
   * 递增 `recall_steps`，执行本地回查：
     * 先查 `context.desktop.recall_local(req)`；若内存桶未命中且存在 `self._conversations` 与 `session_id`，继续查 `self._conversations.search_session_turns(session_id, query=req.query, limit=req.recent_n)`。
   * **写回策略（核心：翻完下次再问能带上）**：
     * **切桶模式**（`mode == "switch_topic"`，或 `mode == "auto"` 且当前桶 `recent_turns` 为空且命中了一个已有 `source_topic_id`）：
       * 调用 `context.desktop.switch_to_topic(source_topic_id)`；
       * 用新切回的桶重新构建 `desktop`（此时 `desktop.recent_turns` 已直接包含原话题历史！）。
     * **挂载笔记模式**（`mode == "pin_note"`，或 `mode == "auto"` 且当前桶已有独立内容、只是跨桶引用了其他话题或 SQLite 历史）：
       * 将翻出的内容压缩整理为 `RecalledContextItem(source_topic_id, label, summary)`，调用 `context.desktop.pin_recalled_note(item, topic_id=desktop.topic_id)`；
       * 重新构建 `desktop`（此时 `desktop.recalled_notes` 已挂载该背景！）。
     * **查无结果**：在临时提示中注入“已检索本会话全部话题与持久化历史，未找到相关记录”，不再继续 recall，直接让模型如实向用户确认。
   * 发布轻量事件（可选 `EventKind.DESKTOP_ASSEMBLED` 或诊断日志 `[RECALL]`），重新调用 `await self._llm.decide(desktop)` 得到最终动作（`REPLY_NOW` / `DISPATCH_ORGAN` / `DISPATCH_PLAN`）。
3. 最终回复或派单后，正常执行 `append_turn` 并持久化 `context.desktop.export_state()` 到 SQLite（`ConversationStore`），确保**下一轮追问甚至服务重启后**，`switch_to_topic` 的结果与 `recalled_notes` 都依然完整保留！

---

## 5. 失败行为与边界保护

* **防死循环**：单轮最多执行 2 次 `recall_conversation`，超限后强制屏蔽该工具并要求模型直接给出答复或向用户确认。
* **防重复翻同一条**：记录本轮已查过的 `(topic_id, query)` 键，避免模型反复查同一项。
* **防串台**：`recalled_notes` 严格绑定在具体 `topic_id` 下；用户显式“换个话题”进入全新桶时，旧桶的 `recalled_notes` 不会泄露到新桶。
* **离线/无 Key 模式**：启发式本地决策器（`heuristic_brain`）不受影响，保持兼容。

---

## 6. 验收测试清单

新增测试文件 `tests/test_context_recall.py`，并执行全量回归 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`：

1. **复现场景回归（不失忆）**：
   * 模拟第 1 轮检索专员输出《Human Agent 项目概览》；
   * 第 2 轮输入「解释详细一点，能画 html 图来讲解吗？」——验证默认延续原桶，不再出现 `近期对话=0`。
2. **强制误切空桶 → 主动回查 + 切桶写回**：
   * 强制路由器返回 `new`（模拟分桶器失手）；
   * 验证桌面 `other_topics` 包含原话题一行目录；
   * 验证模型调用 `recall_conversation(topic_id=...)` 找回项目概览并成功作答/派单；
   * **第 3 轮继续追问**「把刚才提到的核心模块再细化一下」——验证**无需再次回查**，桌面 `recent_turns` 已经直接带着原话题上下文。
3. **跨话题翻查 → `pin_note` 持久化写回**：
   * 在话题 B 中调用 `recall_conversation(query=..., mode="pin_note")` 翻出话题 A 的某项细节；
   * 验证下一轮在话题 B 继续追问时，`desktop.recalled_notes` 自动带着该细节；
   * 验证模拟重启（`export_state` → `restore_state`）后该 `recalled_notes` 依然存在；
   * 验证切换到全新话题 C 时，话题 B 的 `recalled_notes` 不泄露。
4. **防死循环与旧快照兼容**：
   * 查无结果时不会无限循环；
   * 加载不含 `recalled_notes` 字段的旧快照 JSON 不报错；
   * `tests/test_architecture_guardrails.py` AST 门禁全部通过。
5. **真实模型端到端验收**：
   * 用项目配置的真实 GLM 模型在临时工作区跑一遍：问项目概览 → 追问“解释详细一点，画 HTML 图” → 再追问“刚才那个图里把小脑模块再展开讲讲”，核对 `supervisor.log` 中不再出现误失忆。
