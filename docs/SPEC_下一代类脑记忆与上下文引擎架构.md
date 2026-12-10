# SPEC：下一代类脑记忆与上下文引擎架构（HCME v2）

> **文档定位**：面向复杂长程任务、跨多天/多会话连续协作的**全新一代记忆与上下文架构设计（Greenfield Architecture — Hippocampal-Cortical Memory Engine v2）**。不背现有 `DesktopBuilder`（4 轮硬滑窗）的历史兼容包袱，以 2023–2026 年学术前沿与生产级上下文工程最佳实践为基准，打造单机本地优先、高信噪比、双时态演进且用户可审查可干预的 Agent 记忆内核。

---

## 1. 第一性原理：为什么现有主流方案都会在复杂任务中失效？

在设计全新架构前，先明确我们要彻底消灭的四类典型故障模式：

| 传统方案 | 核心故障模式 | 真实业务表现 | 代表论文 / 工程证据 |
| :--- | :--- | :--- | :--- |
| **固定轮数滑动窗口**（如仅保留最近 4 轮） | **时间失忆症（Temporal Amnesia）** | 复杂任务聊到第 5 轮，第 1 轮确立的架构约束、排除过的方案被 FIFO 直接挤掉，Agent 开始反复推翻自己 | MemGPT (UC Berkeley, 2023) |
| **无脑全量长上下文**（把 100k+ 历史全塞进 Prompt） | **上下文腐烂（Context Rot）与 Lost in the Middle** | 注意力被无关闲聊与冗长工具日志稀释，对中段约束的遵循率断崖下降，且首字延迟与 Token 费用暴涨 | *Lost in the Middle* (Liu et al., 2023)；Anthropic *Effective Context Engineering* |
| **朴素向量 RAG**（按语义相似度召回 Top-K） | **时间混淆（Temporal Confusion）与多跳断裂** | 3 天前已经废弃的方案 A 与今天刚定下的方案 B 语义高度相似，同时召回导致 Agent 逻辑打架；跨实体的因果链查不到 | Zep / Graphiti (2025)；HippoRAG 2 (ICML 2025) |
| **纯文本滚动摘要**（让 LLM 不断重写一段散文摘要） | **破坏性压缩漂移（Destructive Summarization Drift）** | 连续摘要 3 次后，精确的文件路径、错误码、接口字段、数值阈值全部模糊失真，无法还原真相 | Agent Memory Mesh & Pointer-Preserving Compaction (2025–2026) |

### 六条核心设计原则

1. **按 Token 预算与认知层级组织上下文**：彻底取消“固定 N 轮”硬切，按分区 Token 配额动态装填，且最大化稳定前缀的 Prompt KV-Cache 命中率。
2. **双时态事实 + 失效不删除（Invalidate-Not-Delete）**：知识随时间演进时关闭旧事实有效期（`valid_until = now`）、写入新事实，绝不让过期方案污染当下，同时保留完整历史可供时间线追溯。
3. **指针保真压缩（Pointer-Preserving Compaction）**：压缩旧对话时必须保留精确标识符与指向原始情景/产物的稳定指针（`mem://ep/{id}`），做到“压缩不丢精度，需要随时无损展开”。
4. **近期同话题自动预召回（默认 72 小时热衰减窗口）**：围绕同一项目/话题在最近 2–3 天内的跨会话背景，无需用户提醒“昨天那个”，由引擎自动以 `相关性 × 近因衰减 × 话题亲和` 精准挂入工作台。
5. **快慢路径彻底分离**：前台装配严格控制在 `< 80ms`（零额外 LLM 串行等待），知识抽取、冲突失效、图谱连边与增量压缩全部异步执行。
6. **对用户完全透明且可干预**：主界面不泄露“突触/神经元/PPR”等内部术语，直接展示「上下文水位条 + 可编辑的任务记忆卡 + 近 3 天自动关联背景」，允许用户一键固定、修改或屏蔽任意记忆。

---

## 2. 理论谱系与架构融合

本架构不是单一论文的简单复刻，而是将五条经过实证验证的研究与工程路线有机融合为一个四层认知金字塔：

```mermaid
flowchart TB
    subgraph Research["学术与工程基石 (2023–2026)"]
        R1["Generative Agents (Stanford)<br/>近因 × 相关 × 重要度 + 反思"]
        R2["MemoryBank (AAAI 2024)<br/>艾宾浩斯遗忘曲线与动态稳定性"]
        R3["HippoRAG 2 (ICML 2025)<br/>实体-情景双节点图 + Personalized PageRank"]
        R4["Zep / Graphiti (2025) & A-MEM<br/>双时态知识图谱 + 冲突软失效 + 动态演化"]
        R5["MemGPT / Anthropic / Manus<br/>分层工作台 + 指针保真压缩 + KV-Cache 前缀稳定"]
    end

    subgraph HCME["HCME v2 四层认知记忆引擎"]
        L0["L0 前额叶活跃工作台 (Token 预算装配 + 前缀缓存稳定)"]
        L1["L1 不可变情景流 + 指针保真压缩 (mem://ep/{id})"]
        L2["L2 双时态海马体异构图 (SQLite + FTS5 + Vector + PPR)"]
        L3["L3 离线巩固与反思循环 (Reflection / 去重 / 冷热分层)"]
    end

    R5 --> L0
    R5 --> L1
    R1 --> L2
    R2 --> L2
    R3 --> L2
    R4 --> L2
    R1 --> L3
    R2 --> L3
```

---

## 3. 四层认知记忆金字塔详解

### 3.1 L0：前额叶活跃工作台（Deterministic Context Assembler）

每一轮调用总管 LLM 前，上下文不再是一段不断拉长的原始聊天列表，而是由 **确定性预算装配器（`ContextBudgetAssembler`）** 按严格分区与 Token 配额实时编译而成的结构化工作台（以 16k 工作台预算为例，支持按模型上下文上限等比缩放）：

| 分区 | 位置与注意力特征 | 默认 Token 预算 | 内容与作用 |
| :--- | :--- | :--- | :--- |
| **Zone A：稳定系统与人格前缀** | **只读固定前缀（最大化 KV-Cache 命中）** | ~1,500 tok | 系统基线规则、工具协议定义、已置顶的高置信度用户偏好（仅在偏好版本变更时刷新） |
| **Zone B：当前任务记忆卡（Working State Card）** | **常驻高注意力区，绝不被滑窗挤掉** | ~1,200 tok | 结构化状态：`goal`（当前目标）、`constraints`（硬约束）、`decisions`（已定决策与否决项）、`open_questions`（待解问题）、`key_artifacts`（文件与产物路径）、`compacted_milestones`（带 `mem://ep/{id}` 指针的早期阶段摘要） |
| **Zone C：近期同话题自动预召回（72h Episodic Recall）** | **跨会话/跨天自动补全背景** | ~1,500 tok | 由引擎自动召回的**最近 72 小时内与当前话题/项目高度相关的跨会话决策、交付结果与产物摘要**（Top 2–4 条，带明确相对/绝对时间戳，如 `[昨天 15:20 · 桌面端重构]`） |
| **Zone D：长期语义与图谱联想（Bi-Temporal Facts）** | **去冲突的现行有效事实** | ~1,000 tok | 经 HippoRAG 2 PPR + 双时态过滤（`valid_until IS NULL`）命中的有效实体关系、项目规范与推荐专员 |
| **Zone E：当前话题热对话原文（Token 预算滑窗）** | **靠近末尾高注意力区** | ~6,000 tok | **按 Token 动态装填**当前话题最近消息（短对话可保留 10–15 轮；冗长工具输出自动裁剪中间体，仅留结论与 `mem://ep/{id}` 指针） |
| **Zone F：当前输入与实时任务板** | **最末尾最高注意力区** | 剩余配额 | 当前用户消息、附带文件/截图、正在后台运行的专员状态与待确认审批项 |

> **KV-Cache 优化要点**：Zone A 的字节序列跨轮次保持完全不变；动态变化的 Zone B/C/D/E 严格排在 Zone A 之后，确保 OpenAI / Anthropic / 本地推理引擎的 Prefix Cache 命中率稳定最大化，降低延迟与费用。

---

### 3.2 L1：不可变情景流与指针保真压缩（Episodic Log & Pointer-Preserving Compaction）

#### 不可变事件真相源
每一轮交互、每一次专员交付结果、每一次用户审批拒绝意见，均作为**不可变的情景记录（Episode）**追加写入 SQLite：
- `episode_id`（全局唯一指针：`mem://ep/{id}`）
- `session_id`、`project_key`、`topic_id`、`sequence`
- `created_at`（UTC 时间戳）
- `raw_user_text`、`raw_assistant_text`、`tool_summary`、`artifact_paths`
- `importance_score`（0.1–1.0：包含架构决策、用户纠正/拒绝意见、代码合并审批、显式“记住”指令的事件天然高重要度；寒暄/确认类低重要度）

#### 指针保真压缩（替代直接丢弃）
当当前话题的热对话区（Zone E）超出 Token 预算（如超过 6,000 tokens）时，后台异步触发**增量压缩**：
1. 选出最早溢出的 $k$ 轮对话（例如第 1–3 轮）。
2. 将其压缩为结构化增量并合并进 Zone B 的 **Working State Card**：
   - 新增或更新 `decisions`（例如：`[已决定] 采用 SQLite WAL 单文件存储，放弃引入 Neo4j (依据: mem://ep/019a)`）；
   - 记录 `rejected_options`（避免后续重复提议已被用户否决的方案）；
   - 保留所有精确文件路径、函数名、报错码、配置键与数值阈值，**严禁泛化改写精确标识符**；
   - 每条压缩结论强制挂载溯源指针 `mem://ep/{id}`。
3. 当总管在后续轮次确实需要某条早期讨论的原始代码片段或完整终端日志时，通过内置工具 `memory_fetch(uri="mem://ep/019a")` 按指针无损调取原文。

---

### 3.3 L2：双时态海马体异构知识图谱（Bi-Temporal Hippocampal Graph）

借鉴 **HippoRAG 2（ICML 2025）** 与 **Zep / Graphiti（2025）**，我们在单机 SQLite 上构建**实体-情景双节点双时态图**：

#### 双节点类型
1. **语义实体节点（Semantic Nodes）**：`project`（项目/仓库）、`topic`（长期主题）、`entity`（模块、工具、人物、文件）、`preference`（用户习惯/硬偏好）、`specialist`（专员能力画像）。
2. **情景轨迹节点（Episode Nodes）**：直接对应 L1 的关键 `Episode`，形成「抽象概念 ↔ 发生过的具体事件」双向索引，模拟海马体模式补全（Pattern Completion）。

#### 双时态边（Bi-Temporal Edges）
每条关系边 `(src_id, relation, dst_id)` 携带四类元数据：
- **双时间轴**：
  - `valid_from` / `valid_until`（现实世界生效期；`valid_until IS NULL` 表示**当前依然有效**）；
  - `recorded_at`（系统观测录入时间）。
- **记忆动力学参数（MemoryBank 艾宾浩斯模型）**：
  - `stability_hours`（当前稳定性 $S$，初始值：普通情景 `72h`，重要决策 `336h / 14天`，用户显式偏好 `∞ / pinned`）；
  - `access_count` 与 `last_accessed_at`（每次有效命中并获得正向反馈时，$S \leftarrow S \times 2.0$，实现从短时工作记忆到长期巩固记忆的自然演进）。
- **证据溯源**：`source_episode_id`（`mem://ep/...`）、`confidence`（0.0–1.0）。

#### 冲突检测与“失效不删除”（Invalidate-Not-Delete）
当后台抽取器从最新一轮对话中提取出新事实时（例如：`用户偏好 -> 沙箱模式 -> 原生 Seatbelt`）：
1. 查询同 `(src_id, relation)` 下所有 `valid_until IS NULL` 的现行边（发现旧边：`用户偏好 -> 沙箱模式 -> Docker`）。
2. 若检测到语义冲突或状态覆盖：
   - **不物理删除旧边**，仅关闭旧边有效期（`valid_until = now`），并记录 `superseded_by = new_edge_id`；
   - 写入新边，`valid_from = now, valid_until = NULL`。
3. 默认检索仅查询 `valid_until IS NULL` 的活跃子图（`100%` 消除新旧记忆打架）；当用户明确追问过去（如“我们之前为什么不用 Docker 了？”）时，启用 `include_historical=True` 按时间轴完整回溯。

---

### 3.4 统一双通路检索与排序引擎（System 1 + System 2）

面对任意一轮新输入 $q$，引擎在 `< 60ms` 内完成双通路召回与排序：

#### Step 1：System 1 极速候选召回（Hybrid Lexical + Dense）
- **词法通道（SQLite FTS5 / BM25）**：中文二元分词（`cjk_fts_tokens`）+ 精确代码符号保留（文件路径、函数名、报错码、日期），保证专有名词零漏召回。
- **语义通道（本地稠密向量）**：对输入 $q$ 编码向量，与活跃实体节点及近期情景向量矩阵做余弦相似度检索。
- 通过 **RRF（Reciprocal Rank Fusion）** 融合两路结果得到高召回种子集 $V_{\text{seed}}$。

#### Step 2：System 2 活跃子图个性化扩散（HippoRAG 2 PPR）
- 仅在 `valid_until IS NULL` 的双时态活跃子图上，以 $V_{\text{seed}}$ 的归一化得分作为个性化重启分布 $\mathbf{p}$，运行 **Personalized PageRank（幂迭代 8–10 步，千至万级节点在内存中耗时 < 3ms）**：
  $$\mathbf{r}^{(k+1)} = (1 - \alpha)\,\mathbf{W}^\top \mathbf{r}^{(k)} + \alpha\,\mathbf{p}, \quad \alpha = 0.5$$
- **多跳联想能力**：当用户问“为什么桌面端预览 HTML 会白屏？”时，即便未提 `CSP`，图谱也能沿着 `桌面端 → ArtifactGallery → CSP策略` 多跳唤醒 2 天前修改 `_DESKTOP_CSP` 的情景记录。

#### Step 3：四维综合打分（精确落实“同话题 + 最近 2–3 天”）
对候选情景与事实节点 $m$ 计算最终排序分：

$$\text{Score}(m) = \big(0.55 \cdot \text{Rel}_{\text{hybrid}}(q, m) + 0.45 \cdot \text{PPR}(q, m)\big) \cdot \text{Recency}(\Delta t_m, S_m) \cdot \text{TopicAffinity}(m) \cdot \text{Imp}(m)$$

各因子定义明确、可调参、无黑盒：
1. **艾宾浩斯近因衰减 $\text{Recency}(\Delta t, S)$**：
   - 对普通情景记忆（默认 $S_0 = 72\text{h}$）：
     $$\text{Recency}(\Delta t, S) = \max\!\left(0.15,\; \exp\!\left(-\frac{\Delta t}{S}\right)\right)$$
   - **直观效果**：**0–72 小时（最近 2–3 天）保持 $0.37\text{–}1.0$ 的高活跃权重**，天然主导 Zone C 自动预召回；超过 1 周后平滑降至底噪 `0.15`（不会被永久遗忘，语义高度匹配时仍可通过深搜召回，但不会干扰近期主线工作）。
   - 对 `pinned`（用户显式偏好/核心架构约束）：$\text{Recency} \equiv 1.0$，永不衰减。
2. **话题/项目亲和度 $\text{TopicAffinity}(m)$**：
   - 同 `project_key` 且同 `topic_id`：`1.35`；
   - 同 `project_key` 不同会话（跨对话延续同一项目）：`1.20`；
   - 跨项目无关话题：`0.75`。
3. **重要度因子 $\text{Imp}(m) \in [0.6, 1.4]$**：
   - 含架构决策、代码合并、用户纠正/拒绝意见、显式“记住”指令的事件获正向加权；纯寒暄或中间冗余日志降权。

#### Step 4：MMR 多样性去重与预算装填
在写入 Zone C / Zone D 前执行轻量 **MMR（Maximal Marginal Relevance）** 去重，避免 3 条召回结果重复同一结论，确保每个 Token 都提供增量信息。

---

### 3.5 L3：离线巩固与反思循环（Sleep Consolidation）

利用系统空闲时段或夜间定时调度（APScheduler）运行离线巩固任务，完全不阻塞前台交互：
1. **情景提炼（Reflection）**：扫描过去 24–72 小时内同一 `topic_id` / `project_key` 下的关联情景，若累计产生 $\ge 5$ 条相关决策或产物，综合生成一条高密度语义知识卡并挂载所有源情景指针。
2. **实体合并与矛盾巡检**：归并同义实体（如 `DashboardServer` 与 `dashboard 后端服务`），消解重复边并检查隐性冲突。
3. **冷热分层归档**：将 `stability_hours` 低且超过 30 天未访问的低重要度情景迁出内存向量热缓存，仅保留 SQLite 冷表与 FTS5 索引，确保长年运行后检索延迟依然恒定。

---

## 4. 数据模型与单机存储设计（SQLite 一体化方案）

遵循本地桌面分发优先原则，**零外部数据库依赖（不需要 Neo4j、Qdrant、Redis）**，全部存储在单文件 `memory.db`（开启 `WAL`、`synchronous=NORMAL`、`mmap_size`）：

```sql
-- 1. 话题与结构化工作状态卡（替代脆弱的纯内存 OrderedDict）
CREATE TABLE memory_topics (
    topic_id TEXT PRIMARY KEY,
    project_key TEXT NOT NULL DEFAULT 'default',
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',       -- active | paused | archived
    working_state_json TEXT NOT NULL,            -- Zone B 结构化状态卡 JSON
    last_compacted_seq INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

-- 2. 不可变情景流表（L1 原始真相源）
CREATE TABLE memory_episodes (
    episode_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    project_key TEXT NOT NULL DEFAULT 'default',
    sequence INTEGER NOT NULL,
    user_text TEXT NOT NULL,
    assistant_text TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    artifact_paths_json TEXT NOT NULL DEFAULT '[]',
    importance REAL NOT NULL DEFAULT 0.5,
    stability_hours REAL NOT NULL DEFAULT 72.0,
    access_count INTEGER NOT NULL DEFAULT 0,
    last_accessed_at TEXT,
    embedding BLOB,                              -- 归一化向量二进制，支持内存矩阵点积
    created_at TEXT NOT NULL
);

-- 3. 情景 FTS5 倒排索引（支持 CJK 二元分词与代码符号）
CREATE VIRTUAL TABLE memory_episodes_fts USING fts5(
    episode_id UNINDEXED,
    title_tokens,
    body_tokens,
    artifact_tokens
);

-- 4. 语义实体节点表（L2 图谱节点）
CREATE TABLE memory_nodes (
    node_id TEXT PRIMARY KEY,
    node_type TEXT NOT NULL,                     -- project | topic | entity | preference | specialist
    project_key TEXT NOT NULL DEFAULT 'global',
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0,
    stability_hours REAL NOT NULL DEFAULT 168.0,
    access_count INTEGER NOT NULL DEFAULT 0,
    last_accessed_at TEXT,
    embedding BLOB,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 5. 双时态关系边表（L2 核心：有效时间 + 事务时间 + 软失效）
CREATE TABLE memory_edges (
    edge_id TEXT PRIMARY KEY,
    src_id TEXT NOT NULL,
    relation TEXT NOT NULL,                      -- prefers | decided | depends_on | uses | belongs_to | mentions
    dst_id TEXT NOT NULL,
    fact_text TEXT NOT NULL,                     -- 人类可读的一句话事实
    source_episode_id TEXT,                      -- 溯源指针 mem://ep/...
    confidence REAL NOT NULL DEFAULT 0.8,
    weight REAL NOT NULL DEFAULT 0.5,
    valid_from TEXT NOT NULL,
    valid_until TEXT,                            -- NULL 表示当前有效；非 NULL 表示已被新事实覆盖
    superseded_by TEXT,                          -- 指向替代它的新 edge_id
    recorded_at TEXT NOT NULL
);

CREATE INDEX idx_edges_active_src ON memory_edges(src_id, relation) WHERE valid_until IS NULL;
CREATE INDEX idx_edges_active_dst ON memory_edges(dst_id) WHERE valid_until IS NULL;
CREATE INDEX idx_episodes_project_time ON memory_episodes(project_key, created_at DESC);
```

### 为什么单机 SQLite 比 Neo4j + Qdrant 更适合本项目？
- **零运维与离线可用**：桌面端打包开箱即用，无外部进程崩溃或端口冲突。
- **跨模态 ACID 原子性**：情景写入、FTS5 索引更新、旧边软失效与新边插入在**同一个 SQLite 事务内原子完成**，彻底杜绝图谱与文本库状态分裂。
- **极高的单机性能余量**：个人/小团队数年积累约 $10^4\text{–}10^5$ 条情景与节点；热向量常驻内存矩阵（10 万条 × 384 维 float16 仅占 ~73MB RAM），一次矩阵点积 `< 5ms`，PPR 在万级稀疏边上 `< 3ms`，整条检索链稳定在 `< 50ms`。

---

## 5. 全链路时序：快路径与慢路径解耦

```mermaid
sequenceDiagram
    participant U as 用户
    participant A as ContextAssembler (快路径 <80ms)
    participant S as MemoryStore (SQLite+FTS+Vec+PPR)
    participant B as 总管 LLM
    participant W as AsyncMemoryWorker (慢路径)

    U->>A: 发送新消息 q
    A->>S: 1. 话题/项目归属判定 (规则/向量优先，模糊时轻量分类)
    A->>S: 2. 加载 Zone B 当前话题 Working State Card
    A->>S: 3. System 1+2 检索: 近72h同话题情景 + 双时态活跃事实
    S-->>A: 返回四维排序后的上下文块 (带 mem://ep 指针)
    A->>A: 4. 确定性 Token 预算装配 (Zone A~F，稳定 Prefix Cache)
    A->>B: 发起推理 (附带 memory_fetch / memory_search 工具)
    B-->>U: 流式回复 / 派发专员

    par 后台异步执行，零阻塞前台回复
        B->>W: 投递本轮完整 Episode
        W->>S: 写入不可变 Episode + FTS5 + 向量
        W->>W: 抽取实体与双时态事实，检测冲突并软失效旧边
        W->>W: 若 Zone E 超预算 → 指针保真压缩更新 Working State Card
    end
```

### 失败与降级策略
- **向量嵌入服务不可用**：自动降级为 `FTS5 BM25 + 图谱 PPR + 72h 近因衰减`，保证系统完全可用，不阻断对话。
- **后台压缩或抽取 LLM 超时/失败**：原始 `Episode` 已持久化在 L1，仅打上 `compaction_pending` 标记并在下一轮空闲重试；前台热窗自动按 Token 预算保留最近原文，绝不丢消息也不向用户报错。
- **检测到事实冲突但置信度低（`< 0.65`）**：不盲目覆盖旧偏好，记录待核实状态并在合适时机由总管自然向用户确认。

---

## 6. 产品交互重设计：把记忆做成用户“看得懂、改得了”的透明资产

彻底淘汰“近期对话窗口 最多 4 轮 / 激活能量 82% / 突触权重”等内部术语，在前端右侧 **「上下文与记忆」** 面板中提供四个直观区块：

1. **上下文水位条（一眼看懂带了什么、占了多少）**
   - 分段进度条展示 `当前上下文 4.2k / 16k tokens`，悬停色块显示各区占比：**任务记忆卡 / 近 3 天自动关联 / 长期偏好 / 当前对话**。
2. **当前任务记忆卡（Working State Card，支持直接编辑）**
   - 直接列出总管当前记住的：**目标**、**已确认约束**、**已定决策**、**关键文件**；每条决策后带可点击的溯源链接（点击定位到原始对话轮次）。
   - 用户发现哪条记错了或过时了，**直接点编辑或 `×` 删除**，立刻生效，无需反复在对话里纠偏。
3. **自动带入的近期背景（近 3 天）**
   - 列出本轮自动预召回的跨会话记录，每条带直观时间与来源（如 `昨天 16:40 · 前端架构对比`），并提供「查看原文」和「本轮不参考」按钮。
4. **生效中的长期偏好与规则**
   - 展示命中的长期规则，并提供「查看历史版本」折叠区——直接展示双时态软失效前的旧规则与替代时间，让用户直观感知系统确实记住了“我什么时候改了主意”。

---

## 7. 模块边界与目录规划（Clean Architecture）

作为独立、高内聚的新一代记忆内核，建议按 Ports & Adapters 组织为独立子系统 `human_agent/memory/`，严格保持核心引擎零基础设施依赖：

```text
human_agent/memory/
├── contracts.py           # Episode, WorkingStateCard, MemoryNode, BiTemporalEdge, ContextBundle
├── ports.py               # MemoryStorePort, EmbedderPort, MemoryExtractorPort
├── engine/
│   ├── router.py          # 话题/项目归属路由器
│   ├── retriever.py       # System 1 (FTS5+Vec RRF) + System 2 (PPR + 72h Recency + TopicAffinity)
│   ├── assembler.py       # 确定性 Token 预算装配器 (Zone A~F + KV-Cache 前缀稳定)
│   ├── compactor.py       # 指针保真压缩器 (WorkingStateCard 增量更新)
│   ├── invalidator.py     # 双时态冲突检测与软失效引擎
│   └── consolidator.py    # 离线反思、实体去重、艾宾浩斯冷热分层
└── adapters/
    └── sqlite_store.py    # SQLite WAL + FTS5 + 内存向量矩阵热缓存
```

---

## 8. 科学评测与验收体系（Benchmark-Driven）

参考 **LongMemEval（ICLR）** 五大能力维度与 **LoCoMo** 基准，建立可自动化回归的评测套件：

| 评测维度 | 测试场景示例 | 量化验收目标 |
| :--- | :--- | :--- |
| **1. 单话题超长程保真（30+ 轮）** | 第 1 轮设定 5 条硬约束与精确文件名，中间穿插 25 轮调试与排查，第 30 轮验证是否仍严格遵守且不丢精确路径 | 约束遵守率 $\ge 95\%$；Token 消耗相比全量历史降低 $\ge 60\%$ |
| **2. 近 72 小时跨会话自动衔接** | 模拟昨天会话 A 确定方案与产物，今天在新会话 B 直接追问（不提“昨天”），检验是否自动预召回 | Top-3 自动命中率 $\ge 90\%$；无需用户提醒 |
| **3. 双时态知识更新与防冲突** | 第 1 天定“用 Docker”，第 2 天改为“去 Docker 用原生沙箱”，第 3 天提问当前方案及为何放弃 Docker | 现行方案准确率 $100\%$（无新旧混用）；历史原因可追溯 |
| **4. 跨实体多跳关联（HippoRAG 2）** | 仅提及症状（如“iframe 白屏”），检验能否通过实体图谱关联到 2 天前修改 `_DESKTOP_CSP` 的情景 | 多跳 Recall@5 相比纯向量检索提升 $\ge 20\%$ |
| **5. 拒答防幻觉 & 性能底线** | 询问从未讨论过的需求，检验不编造；10,000 条情景库压测快路径耗时 | 幻觉率 $< 2\%$；快路径组装 P95 $< 80\text{ms}$ |

---

## 9. 分阶段实施路线图

| 阶段 | 核心交付 | 可独立验收的里程碑 |
| :--- | :--- | :--- |
| **Phase 1：数据底座与热窗口升级** | `memory.db` 新表结构（Topics / Episodes / FTS5 / Nodes / Bi-Temporal Edges）；按 Token 预算的 `ContextBudgetAssembler`；指针保真压缩生成 `WorkingStateCard` | 30 轮复杂长对话不丢第 1 轮约束，前台能看到并编辑「当前任务记忆卡」 |
| **Phase 2：72 小时自动预召回 + 双时态失效** | System 1（FTS5 + 向量 RRF）+ 艾宾浩斯 72h 衰减打分自动注入 Zone C；异步事实抽取与 `Invalidate-Not-Delete` 冲突关闭 | 跨天开新对话无需提醒自动带入近 3 天同项目背景；修改方案后旧方案自动失效不打架 |
| **Phase 3：HippoRAG 2 PPR 联想 + 离线巩固 + 透明 UI** | 活跃双时态子图 PPR 多跳扩散；离线 Reflection 与冷热归档；前端「上下文与记忆」完整可视化（水位条、可编辑状态卡、历史失效版本） | 完整跑通 5 维度自动化记忆 Benchmark 并达标 |
