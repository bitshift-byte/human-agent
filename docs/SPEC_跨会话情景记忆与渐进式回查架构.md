# Human Agent 跨会话情景记忆与渐进式回查架构设计说明书

> **用途**：阐述跨会话记忆断层的根因、学术与工业界架构选型依据，并给出可直接实施与验收的工程规格。
> **关联文档**：`Human Agent 类脑设计图解 2.0（神经元大脑与躯体版）.pdf`、`Human Agent 设计构想与核心原理整理（定稿版）.pdf`、`docs/SPEC_大脑上下文记忆_话题目录与主动回查机制.md`
> **前置必读**：`AGENTS.md`、`tests/test_architecture_guardrails.py`、`tests/test_context_recall.py`

---

## 1. 背景与真实故障复盘

### 1.1 线上复现链路（`data/brain.db` 第 30–33 轮 & `neural_events.jsonl`）

1. **旧会话 `c9bb4174`（第 30–31 轮）**：
   * 用户问：「你先别改，你看下这个项目还有哪些地方可以优化的？」
   * `检索专员 (organ_search_eyes)` 完成全库只读体检，生成详细报告 `data/logs/task_1f51ed3ebbb44bd5_report.md` 并在对话中返回高/中优先级优化结论。
   * 用户说：「好的，开始优化吧」（因编排未指定已有提交的 Git 根目录而中止）。
2. **用户新建会话 `4dcab6fb`（第 32–33 轮）**：
   * **第 32 轮**：「我刚才要你优化的东西你还记得吗？」
     * 扩散激活点亮了 `habit_conversation_context_continuity`（「追问类请求须延续上一话题」），大脑遵照规矩立即调用 `recall_conversation`，但返回 `miss`，最终只能回复：“抱歉，我这边没有查到刚才的优化任务记录——当前会话里没有留下相关上下文，历史资料里也没有匹配到。”
   * **第 33 轮**：「你找一下？」
     * 大脑第 1 次调用 `recall_conversation`，误把第 32 轮自己的道歉当成“命中历史”挂进 `recalled_notes`；第 2 次再调 `recall_conversation` 返回 `miss`；随后大脑正确发出 `dispatch_organ(target_organ="organ_search_eyes")` 准备去工作区查找报告，却被 `SupervisorBrain` 硬编码拦截并改写为：“你指的是哪项内容？给我一个标题或关键词，我可以接着查。”

### 1.2 四大底层根因拆解

| 编号 | 根因名称 | 代码位置 | 具体表现与后果 |
| :--- | :--- | :--- | :--- |
| **R1** | **跨会话孤岛（Session Silo）** | `brain_loop.py` `_recall_context`<br>`conversations.py` `search_session_turns` | SQL 写死 `WHERE session_id = :session_id`，桌面 `other_topics` 也只读本会话内存桶。而夜间睡眠（`SleepConsolidator`）只在深夜运行且只提炼抽象**行为偏好（Habit）**、不保存具体任务进展。导致白天跨会话出现**“海马体情景记忆断层”**。 |
| **R2** | **本话题自回声污染（Self-Echo Pollution）** | `desktop_builder.py` `recall_local` | `recall_local` 搜索 `self._topics` 时**未排除已在 `desktop.recent_turns` 展示的当前桶轮次**。第 33 轮回查时把第 32 轮刚发生的“我不记得”原样搜出并 `pin_note`，既污染上下文又白白消耗 1 次 `MAX_RECALL_STEPS` 配额。 |
| **R3** | **僵硬子串全词匹配 + 丢失产物路径** | `conversations.py` `search_session_turns`<br>`conversation_models.py` | 依赖 `instr()` 且要求所有词元同时完整出现（`NOT EXISTS ... instr == 0`），中文复合词（如搜“优化任务”对原文“哪些地方可以优化”）不经双字切分直接漏召回；且返回字典只含纯文本，丢弃了 `turn.tasks` 中的 `artifact_paths`（报告文件地址）。 |
| **R4** | **`missing_context` 一刀切误杀专员深查** | `brain_loop.py` `_decide_with_recall` (L683–688) | 只要会话回查为 `miss`，所有 `action != REPLY_NOW` 一律被强制覆盖为固定反问文本。即使用户明确下令「你找一下？」、模型合理派发只读 `organ_search_eyes` 去磁盘翻报告，工单也被直接吞没。 |

---

## 2. 学术研究与头部工程架构参考

要同时满足**“换新会话聊新事绝不串台”**与**“换新会话追问刚才的事秒接得上”**这一对看似矛盾的目标，不能靠把旧会话无脑塞进新会话提示词。以下 6 项前沿研究与成熟工程给出了清晰的设计坐标：

### 2.1 认知神经科学与学术前沿

1. **互补学习系统理论（CLS）与 HippoRAG 2（ICML / 2025, *From RAG to Memory*）**
   * **核心洞见**：人类大脑严禁把刚发生的单次事件直接烧录进新皮层（否则会灾难性干扰已有技能），而是实行**双速分工**：
     * **新皮层（慢速语义/程序性记忆）**：对应 Human Agent 现有的 `Concept / Habit / Organ` 神经元图谱与夜间 `SleepConsolidator`，只存跨天复用的抽象偏好、直觉与工具画像。
     * **海马体（快速情景索引 Episodic Index）**：实时记录“刚刚在哪个场景干了什么、结论是什么、原始材料在哪”，供新皮层随时按线索回溯。
   * **对本项目的启示**：**严禁把每一次普通对话或一次性报告实时写成永久神经元节点**（会导致脑图爆炸与记忆污染）；跨会话近期事件应作为独立的**海马体情景索引层**存在，按需回查、自然滑出。

2. **MemGPT / Letta（OS 虚拟内存与 Agent 主动分页）**
   * **核心洞见**：将上下文视为极小的 CPU 缓存（*Core Memory*），将全量历史对话存入外部 SQLite（*Recall Memory*）。**不由系统盲目预加载历史，而是把检索权交给大脑工具（`conversation_search`）**，缺背景时主动调页（Page-in）进入工作区。
   * **对本项目的启示**：沿用并升级现有的 `recall_conversation` 原生工具，使其从“单会话翻页器”升级为“本会话优先、全工作区兜底的分级调页器”。

3. **MemoryOS（EMNLP 2025, *Memory OS of AI Agent*）**
   * **核心洞见**：在短期滑动窗口（STM）与长期个体特征（LPM）之间必须有一层**中期记忆（MTM，Segmented Page Directory）**。如果没有轻量目录，模型在新会话里处于“完全失明”状态——即使给了检索工具，遇到省略主语的追问（如「那第一条我们先怎么改？」）也无法猜出检索词。
   * **对本项目的启示**：本会话内已有 `other_topics` 目录；在跨会话维度，应补充极简的**工作区近期会话一行目录（`recent_sessions`，最多 3 条）**，让大脑一眼感知“几分钟前刚在隔壁会话做过项目优化体检”。

4. **SeCom（Microsoft Research, ICLR 2025, *On Memory Construction and Retrieval*）**
   * **核心洞见**：在多会话基准（LoCoMo / MSC）上的消融实验证明：**整会话粒度**噪音极大易引发上下文腐烂（Context Rot，与《设计构想》第 6 页结论完全一致）；**裸单句粒度**容易命中像「好的，开始优化吧」这种无实质信息的过渡句；**“用户意图 + 最终核验结论 + 去噪摘要”的事件块粒度**召回精度最高。
   * **对本项目的启示**：跨会话索引与回查摘要必须过滤寒暄与“没查到记录”的空转轮次，优先索引并展示包含**实质结论与专员交付产物**的轮次。

### 2.2 头部生产级 Agent 工程架构对标

| 维度 | Anthropic Claude Code | Nous Research Hermes Agent | Zep / Graphiti | **Human Agent 本方案选型** |
| :--- | :--- | :--- | :--- | :--- |
| **核心机制** | **三层渐进式披露（Progressive Disclosure）** | **本地 SQLite FTS5 `session_search`** | **双时态图谱（Bi-Temporal Lineage）** | **三层渐进式披露 + SQLite FTS5 双字索引 + 时态溯源挂载** |
| **Layer 1 常驻感知** | 仅注入轻量目录/Frontmatter 索引（几十 Token） | 仅注入精简 `MEMORY.md`，历史不硬塞 | 近期高相关事实摘要 | 极简 `recent_sessions` 一行目录（≤ 3 条，总计 < 150 字，寒暄隐藏） |
| **Layer 2 主动回查** | 按需读取会话 Markdown 摘要 | `session_search` 查本地 `state.db` FTS5（零额外 LLM 开销） | 按有效时间窗与关键词混合检索 | `recall_conversation` 级联检索（内存桶 → 本会话 → 跨会话 FTS5），结果 `pin_note` 挂载并持久化 |
| **Layer 3 原文深读** | 用 Read/Grep 按路径按需读源码或长报告 | 按路径读工作区文件 | 追溯原始 Episode | 回查自动提取 `artifact_paths`，透传进 `TaskContextPack` 交由专员按地址精读 |
| **防串台能力** | 极强（未点开目录绝不污染当前推理） | 强（按需工具触发） | 强（带时间戳与来源会话） | **极强**（新需求忽略目录；回查笔记绑定 `topic_id`，换话题即熄灭） |

> [!IMPORTANT]
> **与《Human Agent 类脑设计图解 2.0》的完全一致性**：
> 第 2 页要求“平时全脑休眠、换话题即熄灭”；第 3 页要求“细胞核只存一句话干货，长资料只留文件地址，让手脚按地址去读”。**三层渐进式披露**正是这一类脑原则在跨会话场景下的精确工程映射——大脑桌面只摆**目录索引（树突线索）**与按需翻出的**一句话摘要 + 报告路径（细胞核）**，几百行的体检报告留给专员手脚按路径读取。

---

## 3. 总体架构设计

### 3.1 三层渐进式跨会话记忆闭环

```mermaid
flowchart TD
    NewTurn["用户在会话 S2 发送消息"] --> Assemble["Layer 1: 组装极简桌面 DesktopSnapshot\n• 本话题近期对话 recent_turns\n• 已挂载回查笔记 recalled_notes\n• 本会话其他话题 other_topics (≤5)\n• 工作区近期其他会话目录 recent_sessions (≤3, 极简一行)"]

    Assemble --> Brain["Supervisor 大脑决策"]

    Brain -->|"独立新需求\n(直接忽略历史目录)"| CleanExec["干净执行：直接回复 / 派专员\n零跨会话上下文污染"]

    Brain -->|"跨会话追问 / 引用刚才的任务\n调用 recall_conversation"| Cascade["Layer 2: 毫秒级本地级联回查 (零 LLM 调用)"]

    Cascade --> StepA["2a. 本会话内存桶 recall_local\n(剔除已在 recent_turns 展示的当前窗口，防自回声)"]
    StepA -->|"命中本会话旧话题"| HitLocal["切回原话题 switch_topic 或挂载 pin_note"]
    StepA -->|"未命中"| StepB["2b. 本会话 SQLite FTS5 检索"]
    StepB -->|"命中本会话深层历史"| PinSession["挂载 pin_note (含 artifact_paths)"]
    StepB -->|"未命中 (且 scope 为 auto 或 workspace)"| StepC["2c. 跨会话 SQLite FTS5 检索\n(按 BM25 + 双字分词 + 时间新鲜度排序，过滤空道歉轮次)"]

    StepC -->|"命中旧会话 S1"| PinCross["提取 [来源会话标题 + 时间 + 结论摘要 + 产物路径]\n写入 S2 当前桶 recalled_notes 并持久化"]
    StepC -->|"全库未命中"| Guard["精确门禁判定"]

    PinCross & PinSession & HitLocal --> Rebuild["重建桌面并再次决策"]
    Rebuild -->|"需读长报告或继续改代码"| DispatchWithPack["Layer 3: 派发专员\nTaskContextPack 自动携带回查出的 artifact_paths\n专员直接按路径读取 task_*_report.md"]
    Rebuild -->|"摘要已足够回答"| DirectReply["直接准确回答用户"]

    Guard -->|"用户显式要求查找文件/日志\n(如“你找一下？”) + 只读检索专员"| AllowSearch["放行 organ_search_eyes 扫描工作区"]
    Guard -->|"盲目沿用不存在的上下文"| Clarify["礼貌向用户确认具体话题或关键词"]
```

### 3.2 核心设计取舍与被否决的备选方案（Alternatives Considered）

1. **为什么不“新建会话时默认自动复制上一个会话的最后几轮对话”？**
   * **否决原因**：用户点击「新建对话」最常见的意图恰恰是**开启一件干净的新事**。若默认塞入上一会话正文，每次开新会话都会引发跨会话串台（Context Bleed）并浪费 Token。采用 `recent_sessions` 一行目录 + 按需 `recall_conversation` 挂载，平时零干扰，追问时 100% 召回。
2. **为什么不“每完成一轮任务就实时写一颗神经元进 `neurons` 表”？**
   * **否决原因**：违反《类脑设计图解 2.0》第 3–4 页的记忆免疫铁律。日常大量对话是一次性状态（如某次报错、某个临时统计数字），若全部塞进神经元图谱，几周内就会污染扩散激活的 Top-3 信噪比。一次性情景归 SQLite `workspace_turns_fts`（海马体），跨天普适规律归夜间 `SleepConsolidator` 提炼进 `neurons`（新皮层），职责正交。
3. **为什么跨会话检索采用 SQLite `FTS5` + 中文双字分词（Bigram），而非对每轮对话调用远程 Embedding？**
   * **否决原因**：① `AGENTS.md` 明确要求优先复用 SQLite `FTS5` 和索引；② 仓库 `store.py` 已内置成熟的 `_cjk_fts_tokens`（中文双字切分 + 英文数字词元），零网络延迟、零网关故障风险（此前刚发现远程 Embedding 在网关异常时会降级）；③ FTS5 `bm25()` 原生支持字段加权（产物路径与用户问题高权重）和部分词命中（搜“优化任务”可通过“优化”高分命中“哪些地方可以优化”），亚毫秒完成。

---

## 4. 必须遵守的架构红线

1. **AST 架构门禁（`tests/test_architecture_guardrails.py`）**：
   * `human_agent/core/` 严禁导入 `sqlite3`、`openai` 或 `human_agent.adapters`；所有跨会话目录读取与历史检索必须通过 `human_agent/ports/conversation_store.py` 协议完成。
   * 跨包公共函数（如 `cjk_fts_tokens`）统一放在 `human_agent/contracts/` 并通过 `human_agent/contracts/__init__.py` 公开导出，严禁跨包导入私有叶模块。
2. **安全与共享空间隐私边界**：
   * 跨会话检索严格限制在**当前本地工作区 SQLite 库**内。
   * 跨实例外援 `ASK_PEER` 的 `context_pack` 恒为 `None`，严禁将跨会话回查出的本地历史或路径自动拼入发往 Redis 共享空间的同伴请求。
   * 仅检索 `status == "replied"` 的已完成轮次，未完成（`pending`）轮次绝不暴露；不把低可信闲聊当作长期偏好写入神经元。
3. **旧数据零迁移兼容**：
   * SQLite 新增 FTS5 虚拟表使用 `CREATE VIRTUAL TABLE IF NOT EXISTS`，并在 `SQLiteConversationStore` 启动时自动检测回填存量已回复轮次，确保现有 `data/brain.db` 与 `data/workspace.db` 开箱即用且 `PRAGMA integrity_check` 为 `ok`。
   * `DesktopBuilder.restore_state()` 对新增字段（如 `source_session_id`、`artifact_paths`）全部提供向后兼容默认值。
4. **严格容量控顶（防膨胀）**：
   * `DesktopSnapshot.recent_sessions` 最多 **3 条**，每条标题 ≤ 24 字、最近结论摘要 ≤ 48 字；
   * `DesktopSnapshot.recalled_notes` 维持每话题桶最多 **3 条**（FIFO），每条摘要 ≤ **600 字**，关联产物路径最多 **5 条**。

---

## 5. 分模块详细实现规格

### 5.1 契约与公共分词扩展（`human_agent/contracts/`）

1. **抽离公共 FTS5 分词函数（`human_agent/contracts/conversation_models.py`）**：
   * 将原 `adapters/storage/sqlite/store.py` 中的 `_cjk_fts_tokens(text: str) -> list[str]` 提升为 `contracts` 层的纯函数 `cjk_fts_tokens(text: str) -> list[str]` 并在 `contracts/__init__.py` 导出，`store.py` 与 `conversations.py` 统一复用，消除重复实现。
   * 保留 `conversation_keywords(query)` 以兼容现有精确编号/符号校验（如 `"第2页"` 不误匹配 `"第20页"`、`"Atlas_%"` 字面量校验）。

2. **扩展决策与桌面契约（`human_agent/contracts/decision_models.py`）**：
   ```python
   @dataclass(slots=True)
   class SessionSummary:
       session_id: str
       title: str
       updated_at: str
       last_summary: str = ""
       artifact_paths: list[str] = field(default_factory=list)

   @dataclass(slots=True)
   class RecalledContextItem:
       source_topic_id: str | None
       label: str
       summary: str
       recalled_at: str = field(default_factory=utc_now_iso)
       source_session_id: str | None = None
       artifact_paths: list[str] = field(default_factory=list)

   @dataclass(slots=True)
   class RecallRequest:
       topic_id: str | None = None
       session_id: str | None = None
       query: str | None = None
       recent_n: int = 3
       mode: Literal["auto", "switch_topic", "pin_note"] = "auto"
       scope: Literal["auto", "session", "workspace"] = "auto"
   ```
   * `DesktopSnapshot` 新增字段（带默认值）：
     * `recent_sessions: list[SessionSummary] = field(default_factory=list)`
     * 在 `to_dict()` 中序列化 `recent_sessions`，便于前端「本轮记忆」调试面板与 `neural_events.jsonl` 审计。

### 5.2 存储端口与 SQLite FTS5 索引（`ports/` & `adapters/storage/sqlite/`）

1. **端口协议扩展（`human_agent/ports/conversation_store.py`）**：
   * 保留原 `search_session_turns(session_id: str, query: str | None = None, limit: int = 4) -> list[dict[str, Any]]` 完全向后兼容（现有单测零破坏）。
   * 新增两个默认可选/标准协议方法：
     * `list_recent_session_summaries(exclude_session_id: str | None = None, limit: int = 3) -> list[SessionSummary]`：返回最近更新的非当前会话极简目录（排除无已回复轮次、纯寒暄或纯“未查到历史”空追问的会话）。
     * `search_workspace_turns(*, exclude_session_id: str | None = None, target_session_id: str | None = None, query: str | None = None, limit: int = 4) -> list[dict[str, Any]]`：跨会话检索已回复的实质轮次，每条返回：
       ```python
       {
           "session_id": str,
           "session_title": str,
           "created_at": str,
           "user_text": str,
           "assistant_reply_summary": str,
           "artifact_paths": list[str],  # 从 turn.tasks 及正文 data/logs|artifacts 提取去重
       }
       ```

2. **SQLite FTS5 表与自动回填（`conversations.sql` & `conversations.py`）**：
   * 在 `conversations.sql` 新增：
     ```sql
     CREATE VIRTUAL TABLE IF NOT EXISTS workspace_turns_fts USING fts5(
         user_tokens,
         reply_tokens,
         artifact_tokens
     );
     ```
     其中 `workspace_turns_fts.rowid` 直接对应 `workspace_turns.sequence`。
   * **写入同步**：在 `SQLiteConversationStore._save(turn)` 中，当 `turn.status == "replied"` 且非空转追问时，执行 `DELETE FROM workspace_turns_fts WHERE rowid = ?` 后插入分词后的 `(user_tokens, reply_tokens, artifact_tokens)`。
   * **存量库幂等回填**：在 `__init__` 锁内查询未进入 `workspace_turns_fts` 的 `status = 'replied'` 历史行并批量补建索引，耗时毫秒级，对现有 `data/brain.db` 零手工迁移。
   * **检索排序与噪音过滤**：
     * **防脏回声索引过滤**：若某轮回复匹配“未查到/没有看到之前的对话/你指的是哪项内容”且无任务产出，标记为低信息空转轮次，跨会话检索与跨会话目录自动跳过，防止“把 Session B 的失忆复读进 Session C”。
     * **混合打分**：有 `query` 时，先对数字指代词（如 `第\d+[页条项步]`）保留精确字面校验防串号；再通过 `workspace_turns_fts MATCH`（双字词元 `OR` 召回）候选出最近匹配行，综合 `完整短语命中 + 命中词元覆盖率 + bm25 相关性 + sequence 时间新鲜度` 排序；`query` 为空时（如“我刚才要你优化的东西你还记得吗？”未传特定词或传宽泛词），按 `sequence DESC` 返回最近有实质产出的轮次。

### 5.3 桌面组装器升级与自回声修复（`human_agent/core/supervisor/desktop_builder.py`）

1. **修复 `recall_local` 自回声污染（根因 R2）**：
   * 当 `request.topic_id is None`（即未指定切回某个旧桶，而是泛查背景）时，`recall_local` 自动剔除当前活跃桶 `self._topic` 中**已经包含在当前滑动窗口内**的轮次（因为它们已经在 `desktop.recent_turns` 里呈现给模型了）。
   * 只有当前桶已经滑出窗口的更早历史（若未来扩展桶内深历史）或**其他话题桶**才参与命中，彻底杜绝把上一句“抱歉没查到”当成新证据挂入 `recalled_notes`。
2. **`pin_recalled_note` 与 `restore_state` 扩展**：
   * 去重键升级为 `(item.source_session_id, item.source_topic_id, item.label)`；
   * `restore_state` 读取旧快照时用 `item.get("source_session_id")` 与 `item.get("artifact_paths", [])` 无缝恢复。

### 5.4 大脑级联回查、产物透传与门禁修正（`human_agent/core/supervisor/brain_loop.py`）

1. **桌面注入 `recent_sessions`（Layer 1）**：
   * 在 `_process_user_message` 组装桌面后，若存在 `self._conversations` 且 `session_id` 非空，拉取 `list_recent_session_summaries(exclude_session_id=session_id, limit=3)` 赋给 `desktop.recent_sessions`。
2. **三级级联回查 `_recall_context`（Layer 2）**：
   * **路径 A（指定跨会话）**：若 `request.session_id` 非空且不等于当前 `session_id`，或 `request.scope == "workspace"`，直接调用 `search_workspace_turns(exclude_session_id=session_id, target_session_id=request.session_id, query=query, limit=limit)`。
   * **路径 B（本会话优先）**：先查 `builder.recall_local(request)` → 未命中再查 `search_session_turns(session_id, query=query, limit=limit)`。
   * **路径 C（跨会话自动兜底）**：当 `request.scope == "auto"`、未指定本会话 `topic_id`、且路径 B 返回空结果时，自动执行 `search_workspace_turns(exclude_session_id=session_id, query=query, limit=limit)`；若带关键词未命中且当前会话无实质历史（冷启动追问如“刚才要你优化的东西”），可对最近 1–2 个会话的最新实质轮次做一次无词时间兜底，让模型对照用户问题自行核验是否为所指事项！
   * **挂载格式**：跨会话命中一律走 `pin_note`（绝不跨会话 `switch_topic`，确保两个会话状态物理隔离），标题带来源会话标识（如 `跨会话[让 Claude Code 实现改动…]`），摘要附带时间与产物路径（如 `关联产物: data/logs/task_1f51ed3ebbb44bd5_report.md`），并将 `artifact_paths` 存入 `RecalledContextItem.artifact_paths`。
3. **联动专员上下文包 `_build_context_pack`（Layer 3）**：
   * 在 `_build_context_pack` 收集 `artifacts` 时，除当前会话同话题任务产物外，**将 `desktop.recalled_notes` 中的 `note.artifact_paths` 一并加入 `recent_artifacts`（总上限仍为 5 条）**。
   * 效果：当用户在 Session B 问完“刚才优化项记得吗”后接着说“把第一条改掉”或“详细看看那份报告”，派出的专员直接从 `TaskContextPack` 拿到 `data/logs/task_1f51ed3ebbb44bd5_report.md` 路径，一步到位读取原文！
4. **修正 `_decide_with_recall` 的 `missing_context` 门禁（根因 R4）**：
   * 保留原有安全防护：当 `missing_context` 为真时，若用户是在**假定历史已存在的前提下要求执行下游生成/修改**（如“沿用刚才的概览生成图解”）、或试图 `remember_habit` / `forget_habit` / 写代码 `code_change`，依然拦截并反问用户（确保 `test_miss_cannot_dispatch_a_specialist_to_act_on_missing_context` 继续通过）。
   * **新增精准豁免**：当用户的 `current_input` 属于**显式查找指令**（匹配如 `找一下|查一下|搜一下|翻一下|去.*找|看看.*文件|看看.*日志`）且模型产出只读检索工单（`decision.action == ActionType.DISPATCH_ORGAN` 且 `decision.expected_result == "inspect"`）时，**允许放行派单**，让检索专员去工作区磁盘寻找线索。

### 5.5 工具与提示词升级（`human_agent/adapters/llm/openai_compat/prompt_codec.py`）

1. **`RecallArgs` 扩展参数**：
   * `session_id: NonBlank | None = Field(default=None, description="跨会话回查时填写近期其他会话目录中的 session_id")`
   * `scope: Literal["auto", "session", "workspace"] = Field(default="auto", description="默认 auto 先查本会话再兜底查近期其他会话；明确查过往其他会话填 workspace；仅限本会话填 session")`
2. **提示词渲染（`build_messages`）**：
   * 当 `desktop.recent_sessions` 非空且非寒暄时，在 `history_sections` 渲染极简块：
     ```text
     【工作区近期其他会话目录（仅当用户跨会话追问“刚才/上次/之前”时调用 recall_conversation，独立新问题请忽略）】
     c9bb4174 | 让 Claude Code 实现改动… | 2026-12-06T12:42 | 检查完成，报告已写入 data/logs/task_1f51ed3ebbb44bd5_report.md…
     ```
   * `recalled_notes` 渲染时，若 `item.artifact_paths` 非空，一并展示 `"关联文件": item.artifact_paths`，提示大脑若需阅读全文或基于报告修改代码，将该路径写入专员工单。

---

## 6. 失败行为与边界保护

| 异常 / 边界场景 | 系统确定性行为 |
| :--- | :--- |
| **新会话正常开启全新独立任务** | `recent_sessions` 仅作为 1–3 行静默目录存在，提示词明确标注“独立新问题请忽略”；模型直接处理新需求，不触发 `recall_conversation`，新会话 `recalled_notes` 为空，零串台。 |
| **新会话模糊追问“我刚才要你优化的东西还记得吗？”** | 模型从 `recent_sessions` 看到上一会话摘要或直接调 `recall_conversation(query="优化")` → 跨会话 FTS5 命中第 30 轮优化体检结论与 `task_1f51ed3ebbb44bd5_report.md` → 挂载至新会话当前桶并准确列出高/中优先级优化项。 |
| **连环新会话（Session B 没查到，又开 Session C）** | 因空转道歉轮次被索引过滤器排除，Session C 回查时直接穿透 Session B 命中真正有产出的 Session A，不会发生“失忆传染”。 |
| **本会话内已有命中记录（如 `test_sqlite_fallback_pins...`）** | `scope="auto"` 在路径 B（本会话）命中后立即返回，绝不混入其他会话的同名关键词记录，保证本会话上下文最高优先级与隔离性。 |
| **对话库彻底无记录，用户说“你去工作区找一下？”** | `recall_conversation` 返回 `miss` 后，因匹配显式查找意图 + `expected_result == "inspect"`，放行 `organ_search_eyes` 扫描 `data/logs/` 与仓库文档。 |
| **对话库无记录，用户说“按刚才的方案直接改代码”** | `missing_context` 门禁生效，严禁盲目派发 `code_change` 工单，直接向用户确认具体方案或文件。 |
| **SQLite 只读锁冲突或查询异常** | 捕获异常记录日志，返回 `"unavailable"` 提示，不崩溃、不阻塞主对话，下一轮可正常重试。 |

---

## 7. 验收计划与测试矩阵

### 7.1 自动化单元测试（`tests/test_context_recall.py` 扩展 & 全量回归）

执行门禁：`env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`

1. **真实故障原样复现回归**：
   * 在 `session_a` 写入检索专员完成的优化体检报告轮次（含 `task_1f51ed3ebbb44bd5_report.md` 产物）；
   * 切换到全新 `session_b` 发送「我刚才要你优化的东西你还记得吗？」；
   * 验证：① `desktop.recent_sessions` 含 `session_a` 一行摘要；② `recall_conversation` 跨会话命中优化报告并 `pin_note` 到 `session_b`；③ 紧接着在 `session_b` 发送「把第一条高优先级问题交给专员检查」，验证无需二次回查，且派出的 `OrganTicket.context_pack.recent_artifacts` 自动携带 `data/logs/task_1f51ed3ebbb44bd5_report.md`。
2. **自回声消除测试**：
   * 在单轮追问未命中后继续追问第二轮，验证 `recall_local` 不会将当前窗口内上一轮的助手回复重复塞进 `recalled_notes`。
3. **中文复合词 FTS5 召回与字面编号防串号测试**：
   * 原文为「你看下这个项目还有哪些地方可以优化的？」，查询词为 `"项目优化建议"` 或 `"优化任务"`，验证双字分词 FTS5 成功命中并按相关性排序；
   * 同时验证 `"第2页"` 仍不误命中 `"第20页"`，保持原有编号精确性测试全部通过。
4. **跨会话防串台与本会话优先测试**：
   * `session_a` 与 `session_b` 均含关键词 `"V19"`，在 `session_b` 默认 `scope="auto"` 回查时仅返回 `session_b` 记录；只有 `session_b` 无此记录或显式指定 `session_id="session_a"` / `scope="workspace"` 时才返回 `session_a` 记录。
5. **显式查找豁免 vs 盲目执行拦截测试**：
   * 对照验证：「沿用刚才的概览生成图解」在全库 `miss` 时依然拦截不派单；「你去工作区找一下之前的优化报告？」在全库 `miss` 时允许放行只读 `organ_search_eyes`。
6. **存量 SQLite 旧库无缝回填验证**：
   * 复制现有 `data/brain.db` 到临时目录，初始化 `SQLiteGraphStore` 与 `SQLiteConversationStore`，验证历史 33 轮自动建好 FTS5 索引、跨会话检索可直接命中第 30 轮优化报告，且 `PRAGMA integrity_check` 返回 `ok`。

### 7.2 真实模型端到端复验

* 在独立临时工作区启动服务并接入项目配置的真实 GLM 模型：
  1. 在会话 1 让检索专员检查代码可优化点并落盘报告；
  2. 新建会话 2，直接问「我刚才要你优化的东西你还记得吗？」——验证秒回刚才的优化清单；
  3. 在会话 2 继续说「那你找一下刚才那份报告，把里面提到的第一个文件再详细分析一下」——验证专员直接读取原报告路径完成深查；
  4. 新建会话 3，问一个完全无关的新问题（如「写个 Python 斐波那契函数」）——验证回复干净利落，绝不混入会话 1/2 的优化话题。
* 验收通过后，同步更新 `.agents/notes/implemented/architecture/2026-12-05-neural-supervisor-package-architecture.md` 中的「会话上下文主动回查」章节，记录新增契约、边界与实测证据。
