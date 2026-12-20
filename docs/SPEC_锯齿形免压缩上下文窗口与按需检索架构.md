# SPEC：锯齿形免压缩上下文窗口与按需检索架构（Sawtooth Epoch Context）

> **文档定位**：面向开发 / 执行 Agent 评审与直接实现的上下文装配与生命周期改造方案。  
> **前置必读**：`AGENTS.md`、`tests/test_architecture_guardrails.py`、`docs/SPEC_下一代类脑记忆与上下文引擎架构.md`、`docs/SPEC_大脑上下文记忆_话题目录与主动回查机制.md`、`human_agent/core/supervisor/desktop_builder.py`、`human_agent/core/memory/engine.py`、`human_agent/core/supervisor/context_budget.py`、`human_agent/core/supervisor/brain_loop.py`、`human_agent/adapters/llm/openai_compat/prompt_codec.py`、`human_agent/adapters/llm/openai_compat/client.py`。  
> **设计依据**：《Human Agent 类脑设计图解 2.0（神经元大脑与躯体版）.pdf》第 1–5 页及 `AGENTS.md`。  
> **表述约定**：全文严格区分 **PDF 设计目标**、**当前代码已具备行为**、**本次目标方案设计** 与 **待实测证据边界**。本文为设计方案，尚未实施代码改动。

---

## 1. 背景、问题与核心目标

### 1.1 PDF 设计目标

依据《Human Agent 类脑设计图解 2.0（神经元大脑与躯体版）.pdf》：
- **第 1–3 页（分工与图谱使用）**：大脑（Supervisor）只维护轻巧的神经元图谱与当前工作台，不把冗长日志和试错过程塞进大脑；成百上千条历史默认休眠，只按当前输入局部点亮最相关的少量节点；单颗神经元只留一句话干货与文件地址，重资料外置硬盘按需读取；切换话题时旧脑区立即熄灭，杜绝串台。
- **第 4–5 页（学习依据与硬安全边界）**：经验权重调整以客观现实结果与用户显式反馈为依据，支持随时停用/纠偏；高危动作与安全约束由底层脊髓硬代码（`SpinalGuard`）兜底拦截，不依赖上下文记忆是否刚好留住规则文本。

### 1.2 当前代码已具备行为（现状基线）

经过对现有源码的核对，当前大脑上下文链路已具备以下机制：
1. **基础桌面与话题分桶（`DesktopBuilder`）**：在 [desktop_builder.py](../human_agent/core/supervisor/desktop_builder.py) 中维护最多 12 个话题桶，每个桶在内存中保留最近 `max_recent_turns=4` 轮滑窗（单条截断 2400 字），并管理最多 3 条 `recalled_notes`（每条 600 字）与最多 5 条 `other_topics` 一行目录。
2. **HCME v2 分区记忆装配（`HippocampalMemoryEngine.assemble_context`）**：在 [engine.py](../human_agent/core/memory/engine.py) 中基于 SQLite 持久化记录，提供：
   - **Zone B（`WorkingStateCard`）**：目标、约束、决策（带 `mem://ep/<id>`）、否决项、关键产物及 `compacted_milestones`。
   - **Zone E（`hot_turns`）**：从最近 30 条 episode 倒序按 token 预算装填（上限 `min(zone_e_budget=6000, int(token_limit * 0.4))`）。
   - **Zone C（`recent_episodes`）**：FTS5 + 近 96h 记录 + 向量/本地语义检索（System 1）与 HippoRAG 2 PPR 多跳图扩散（System 2），经四维打分与 Jaccard 去重选出最多 4 条（预算 10%）。
   - **Zone D（`active_facts` / `historical_facts`）**：最多 8 条现行有效双时态边（`valid_until IS NULL`），询问历史变更时附带最多 4 条已失效事实（预算 7%）。
3. **规则型指针保留压缩（`compact_topic_if_needed`）**：在后台 `ingest_episode` 写入后触发。当同话题未压缩 episodes 总估算 token 超过 `zone_e_budget=6000` 且不少于 2 条时，保留最新 `70%`（4200 tokens），把溢出早期对话用正则抽取约束/决策/路径，并将用户输入前 40 字拼上 `[mem://ep/<episode_id>]` 写入 `compacted_milestones`（最多保留 12 条，拼入 prompt 取最近 4 条）；原始 episode 仍保留在 SQLite。
4. **Prompt 编排与统一预算仲裁（`ContextBudgetArbiter` + `prompt_codec.py`）**：在 [context_budget.py](../human_agent/core/supervisor/context_budget.py) 与 [prompt_codec.py](../human_agent/adapters/llm/openai_compat/prompt_codec.py) 中把背景区块按优先级在 `history_budget_tokens=4800` 内按行裁剪或整段丢弃；最终输出 2~3 条消息：`system` + 背景 `user` + JSON 载荷 `user`（包含 `recent_turns`、`current_input`、`current_topic`、`current_goal` 等）。
5. **按需回查闭环（`_decide_with_recall`）**：在 [brain_loop.py](../human_agent/core/supervisor/brain_loop.py) 中已支持最多 `MAX_RECALL_STEPS = 2` 步的 `recall_conversation` 与 `memory_fetch`（按 `mem://ep/<id>` 无损还原最多 2400 字）。

### 1.3 当前痛点与具体差距

1. **正则 + 用户前 40 字压缩丢弃高价值助手结论**：溢出压缩只截取 `user_text` 前 40 字和有限中文正则（`必须|不要|决定|采用...`），一旦助手或专员排查出的关键根因、接口结论或表格数字滚出 6000 tokens，记忆卡中几乎不留实质线索，导致模型无法判断何时该调用 `memory_fetch`。
2. **原生多轮结构退化与 KV-Cache 抖动**：`recent_turns` 被序列化进单条 `user` 消息的 JSON 字符串中，削弱了原生 `user / assistant` 角色边界；同时 `system` 消息末尾会随轮次有无在线同伴、有无记忆指针、是否问候而动态拼接段落，导致字节前缀在轮次间变化，破坏 KV-Cache 命中率。
3. **固定预算与粗糙裁剪**：`history_budget_tokens=4800` 和 `zone_e_budget=6000` 为硬编码常数，不随模型窗口自适应；`recalled_notes` 被 `json.dumps` 成单行后送入按行裁剪的 `ContextBudgetArbiter`，一旦超预算就会整段丢弃；缺少发请求前的整包总 token 兜底检查。
4. **双轨热历史源状态割裂**：`DesktopBuilder` 内存 4 轮窗口与 HCME Zone E（SQLite 异步写入）并存，`brain_loop.py` 靠 `len(turns) < len(desktop.recent_turns)` 做兜底，快速连发消息时易短暂不一致；压缩线（4200 tokens）与装配线（6000 tokens）未严格统一为同一 Epoch 视图。

### 1.4 核心方案目标（免 LLM 压缩 + 锯齿周期 + 四个防翻车补丁）

本次方案**不引入在线 LLM 摘要压缩**，保留“零额外摘要延迟、零摘要幻觉、原始记录永久留底”的优势，将上下文管理升级为 **锯齿形免压缩上下文窗口（Sawtooth Epoch Context）**：

> **冷启动按窗口 20% 精选装入 → 周期内严格 Append-only 追加原生消息 → 涨至高水位阈值（70%）时执行一次确定性 GC 重装回 20% → 未载入历史保留极简目录索引并由工具按需无损检索。**

为消除“裸 20% 重装 + 笼统搜索提示”的工程风险，方案强制内置四个纯确定性补丁：
1. **三事件触发重装，其余严格 Append-only**：仅在冷启动、话题切换 / `revise_goal`、或总估算 token 达到高水位阈值时重装回 20%；周期内前缀字节不变，最大化复用 KV-Cache。
2. **20% 基线拆三格固定配额**：物理隔离「不可驱逐硬约束区（20%）」、「近期连续成对尾区（40%）」、「权重 × 时间 × 相关性精选区（40%）」，防止重要约束被挤出或拼出断片上下文。
3. **大载荷机械折叠（Observation Masking）**：除最近 2 轮保留全量原文外，单条超阈值的长报告/日志/代码折叠中间正文，仅留首尾摘要、产物路径与 `mem://ep/<id>` 指针，杜绝 2~3 条长消息吃光整个 20%。
4. **未载入历史极简目录索引（Omitted Index Stub）**：用 ≤ 240 tokens 的单行目录替代“你可以调用工具搜索”的空泛提示，让模型直接看见外存里有什么线索并精准触发 `memory_fetch` / `recall_conversation`。

---

## 2. 前沿研究与工程依据

本方案不盲目堆叠摘要模型，直接吸收 2025–2026 年上下文工程与长程记忆研究中已被实证的关键机制：

| 前沿研究 / 工程实践 | 核心结论 | 在本方案中的具体映射 |
| :--- | :--- | :--- |
| ***The Complexity Trap: Simple Observation Masking Is as Efficient as LLM Summarization***（Lindenbauer et al., JetBrains Research & TUM, 2025） | 冗长工具/环境输出占上下文绝大部分；保留推理与动作结论、仅对早期大输出做占位折叠（零 LLM 成本），任务解决率不输甚至略优于 LLM 摘要 | **4.3 节 `mask_large_payload`**：优先做纯规则大载荷折叠，把宝贵的 20% 配额留给高密度轮次结论，不引入在线摘要 LLM |
| ***Governance Decay: How Context Compaction Silently Erases Safety Constraints***（Shiyang Chen, `arXiv:2606.22528`, 2026） | 上下文压缩/淘汰以任务连贯性为导向，会静默丢弃早期约束与政策规则，导致违规率显著上升 | **4.2 节硬约束钉死区 + `SpinalGuard`**：安全边界留在程序侧；软约束/已定决策/否决项物理隔离在不可驱逐配额中，不参与普通消息按分淘汰 |
| ***ARC: Addressable Recall Compaction***（2026）与 ***LCM: Lossless Context Management***（Voltropy PBC, `arXiv:2605.04050`, 2026） | “压缩改变的是模型默认看到什么，而非系统保存什么”；不可变外存 + 确定性地址指针 + 按需展开是避免破坏性失真的根本解法 | **4.4 节 `omitted_index` + 现有 `memory_fetch`**：原始 episode 永留 SQLite，Epoch 重装只改活跃视图；用短目录+指针引导无损按需回查 |
| **Anthropic Context Engineering & Manus KV-Cache 实践**（2025–2026） | Agent 输入输出比常高达 100:1；字节级稳定前缀、严格 Append-only 与尾部目标复述（Goal Recitation）决定延迟与成本 | **4.5 节消息结构重排**：冻结 `system` 前缀、历史改回原生 `user/assistant` 消息、动态状态卡与任务板后置到尾部 |

> **与后续 LCM 摘要的兼容关系**：本方案作为免压缩第一阶段独立落地；若未来在真实 30+ 轮跨天任务实测中发现“仅靠极简目录仍导致高频 `memory_fetch` 往返”，可在 `omitted_index` 之上无缝叠加离线/异步摘要层，无需推翻现有契约与锯齿状态机。

---

## 3. 端到端运行闭环与锯齿状态机

### 3.1 单轮上下文装配判定流

```mermaid
flowchart TD
    User["用户新消息"] --> Route["1. 扩散激活与话题路由<br/>(continue / revise_goal / return / new)"]
    Route --> Check{"2. 判定 Epoch 触发事件"}

    Check -->|"冷启动"| Reset["重装回 20% 基线 (New Epoch)<br/>三格配额 + 大载荷折叠 + 生成未载入目录"]
    Check -->|"切换话题 / revise_goal"| Reset
    Check -->|"当前估算 token >= high_water"| Reset
    Check -->|"普通延续且未超阈值"| Append["Append-only 快路径<br/>沿用原 Epoch 起点，仅追加新增成对轮次"]

    Reset --> TotalGate["3. 整包总预算闸门<br/>(条目级裁剪低优先背景 / 保护超长当前输入)"]
    Append --> TotalGate

    TotalGate --> BuildMsg["4. 编排 KV-Cache 友好消息<br/>冻结 system + 原生多轮历史 + 尾部状态锚点"]
    BuildMsg --> LLM["5. 大脑 LLM 决策"]

    LLM -->|"需要细节 (最多 2 步)"| Recall["调用 memory_fetch / recall_conversation<br/>按指针无损拉取原文挂载到尾部"]
    Recall --> LLM

    LLM -->|"回复 / 派单"| Commit["6. 写入本轮到内存 Epoch 追加队列<br/>并异步 persist 至 SQLite HCME"]
```

### 3.2 跨多轮锯齿生命周期时序（KV-Cache 复用视角）

```mermaid
sequenceDiagram
    participant U as 用户
    participant E as ContextEpochManager
    participant M as HCME (SQLite)
    participant L as LLM (带 KV-Cache)

    Note over E,L: Epoch 1 开始（冷启动，装填至 20% 基线）
    U->>E: 第 1 轮提问
    E->>M: select_epoch_context(base_budget=20%)
    M-->>E: 钉死约束 + 尾区 + 精选历史 + omitted_index
    E->>L: system(固定) + 历史(Epoch 1 起点) + 尾部状态 + q1
    L-->>U: 回复 a1

    Note over E,L: 第 2..N 轮（Append-only，前缀字节级一致）
    loop 未达到 high_water (70%) 且未切话题
        U->>E: 第 k 轮提问 qk
        E->>L: 复用相同 system 与前 k-1 轮前缀，仅追加 qk 与尾部状态
        L-->>U: 回复 ak（高 KV-Cache 命中）
    end

    Note over E,M: 第 N+1 轮达到 high_water，触发一次 GC 重装
    U->>E: 第 N+1 轮提问
    E->>M: select_epoch_context(base_budget=20%)
    M-->>E: 保留硬约束 + 最近成对轮次 + 高分旧轮次 + 更新后的 omitted_index
    E->>L: Epoch 2 起点（缓存重建一次，体积骤降至 20%）
    L-->>L: 在目录中看到 ep_004 与当前问题相关
    L->>M: memory_fetch("mem://ep/ep_004")
    M-->>L: 无损返回第 4 轮完整原文（挂载至尾部）
    L-->>U: 基于精确原文作答
```

---

## 4. 核心算法与预算模型设计

### 4.1 窗口分档与夹逼参数（`ContextWindowPolicy`）

弃用全局硬编码 `4800 / 6000` 常数，改为根据当前配置模型的上下文窗口 `model_window`（默认 `32000` 以保守兼容本地/代理网关，支持通过配置或环境变量 `HUMAN_AGENT_MODEL_CONTEXT_WINDOW` 指定）计算：

```text
base_budget = clamp(int(model_window * 0.20), min=4000, max=20000)
high_water  = clamp(int(model_window * 0.70), min=12000, max=64000)
# 不变量保证：high_water >= base_budget * 2，避免小窗口模型频繁 GC 抖动
if high_water < base_budget * 2:
    high_water = min(int(model_window * 0.80), base_budget * 2)
```

典型窗口分档对照（单位：估算 tokens，沿用现有 `estimate_text_tokens` 中文 0.7 / ASCII 0.28）：

| `model_window` | `base_budget`（20% 基线，夹逼后） | `high_water`（70% 触发线，夹逼后） | 钉死区 (20%) | 连续尾区 (40%) | 精选历史区 (40%) |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 16,000 | 4,000 | 11,200 | 800 | 1,600 | 1,600 |
| 32,000（默认） | 6,400 | 22,400 | 1,280 | 2,560 | 2,560 |
| 128,000 | 20,000（封顶） | 64,000（封顶） | 4,000 | 8,000 | 8,000 |
| 200,000+ | 20,000（封顶） | 64,000（封顶） | 4,000 | 8,000 | 8,000 |

> **说明**：`system` 前缀与工具 JSON Schema 不计入 `base_budget` 三格配额，但计入发请求前的**整包总 token 校验**（预留至少 `max(2048, int(model_window * 0.15))` 给模型输出）。

### 4.2 20% 基线的三格配额切分

每次触发 Epoch 重装时，按以下严格顺序与隔离配额装配：

1. **格 1 · 不可驱逐硬约束与现行状态区（`pinned_quota = 0.20 × base_budget`）**
   - 内容：`WorkingStateCard` 中的 `goal`、`constraints`、`decisions`（带 `mem://ep/<id>`）、`rejected_options`、`key_artifacts`；Zone D 经双时态过滤（`valid_until IS NULL`）且与本轮相关的 `active_facts`；以及本轮激活的 `lit_neurons`。
   - 规则：**不与普通历史轮次竞争分数**。只要是当前目标下未失效、未被用户停用/排除的硬约束，无论距今多少轮，重装后依然保留；与最新双时态事实槽冲突的旧约束沿用现有逻辑在装配期自动剔除。
2. **格 2 · 近期连续成对尾区（`tail_quota = 0.40 × base_budget`）**
   - 内容：当前话题在 `goal_after_seq` 之后、未排除的最近连续 $N$ 轮**成对** `user + assistant`（确保不拆散提问与回答）。
   - 保底：**至少保留最近 2 轮**（且最近 2 轮不执行大载荷折叠，保证当前工作指代完整）。若不足以占满 `tail_quota`，剩余配额可借给格 3。
3. **格 3 · 权重 × 时间 × 相关性精选区（`ranked_quota = 0.40 × base_budget`）**
   - 候选池：排除格 2 已选中的 episode 后，汇聚同话题更早轮次 + FTS5 命中 + 本地语义命中 + 近 96h 同项目跨会话记录 + HippoRAG 2 PPR 多跳候选（严格复用现有 `get_recall_episodes` 权限与排除校验）。
   - 评分公式：直接复用 HCME 现有四维综合分：
     $$\text{Score}(m) = \big(0.55 \cdot \text{Rel}_{\text{hybrid}}(q, m) + 0.45 \cdot \text{PPR}(q, m)\big) \cdot \text{Recency}(\Delta t_m, S_m) \cdot \text{TopicAffinity}(m) \cdot \text{Imp}(m)$$
   - 装填与排序：按分数降序做 Jaccard（阈值 0.78）去重后，**以整轮 Turn（user + assistant 成对）** 装入（先经 4.3 节折叠判定），直到触及 `ranked_quota`。装填完毕后，**将格 3 与格 2 的所有轮次严格按原始 `(created_at, sequence)` 升序排列**，避免因果倒置。

### 4.3 大载荷机械折叠（Observation Masking）

纯确定性函数 `mask_large_payload(text, episode_id, artifact_paths, threshold_tokens=500)`：
- **豁免条件**：当前轮 `current_input` 以及格 2 中**最近 2 轮**默认不折叠。
- **触发条件**：进入 Epoch 历史区的任意较早单条 `user_text` 或 `assistant_text`，其 `estimate_text_tokens(text) > 500`。
- **折叠输出格式**：
  ```text
  <正文前 160 字>
  ... [已折叠约 {omitted_tokens} tokens；关联产物：{paths}；如需精确原文请调用 memory_fetch("mem://ep/{episode_id}")] ...
  <正文后 120 字>
  ```
- **效果**：保留首部意图/标题、尾部结论/建议与精确文件指针，零 LLM 成本避免长报告或大日志吞噬 20% 基线。

### 4.4 未载入历史极简目录索引（Omitted Index Stub）

针对**未进入格 2 与格 3** 的当前话题历史 episodes（以及近 96h 同项目未选入的高重要度 episodes）：
- **排序**：按 `importance × recency`（同话题优先）取前 **8 条**，总预算硬上限 **240 tokens**（超限逐条停止）。
- **渲染格式**（紧贴 `current_input` 之前的尾部动态区）：
  ```text
  【未载入的历史记录索引（如需精确原文或细节，请调用 memory_fetch 或 recall_conversation）】
  - mem://ep/ep_01a2 | 2小时前 | 审批流挂起报错定位 | 产物: brain_loop.py
  - mem://ep/ep_00b9 | 1天前 | 数据库选型确认SQLite
  ```
- **防盲搜设计**：相比空泛的“历史已省略，可自行搜索”，目录直接暴露 `mem://ep/<id>`、相对时间、短主题（来自 `ep.summary` 中用户侧/助手侧短语拼接，≤ 24 字）和产物名，使模型能识别“哪条旧记录与当前请求相关”并精准展开。

### 4.5 锯齿期内的 Append-only 与 KV-Cache 友好消息编排

将 [prompt_codec.py](../human_agent/adapters/llm/openai_compat/prompt_codec.py) 的消息结构调整为三段严格分层：

1. **段 1 · `system` 消息（字节级稳定前缀）**
   - 仅保留跨轮不变的文本：`SYSTEM_PROMPT` + `【底线规矩】` + `【用户长期画像（USER.md）】` + 按 `organ_id` 排序的 `【可派单的专员】` + **固定不变的工具规则摘要**。
   - **禁止**在 `system` 内按本轮有无在线同伴、有无记忆指针、是否问候动态增删段落；动态条件提示统一移入段 3 尾部。
2. **段 2 · 原生多轮历史消息序列（Epoch 内严格 Append-only）**
   - 格式：`[{"role": "user", "content": ...}, {"role": "assistant", "content": ...}, ...]`，不再将 `recent_turns` 包裹进单条 `user` 的 JSON。
   - 在两次 GC 重装之间，段 2 只在末尾追加最新完成的一轮（`user` + `assistant`），已发过的早期消息文本（含折叠占位符）**不得在同一 Epoch 内改写或重排**。
   - 纯问候（如“你好 / hi”）跳过历史与尾部背景，仅发极简上下文（不破坏现有 Epoch 状态，下一句非问候仍可无缝延续）。
3. **段 3 · 尾部动态锚点 + 本轮输入（单条最终 `user` 消息）**
   - 按优先级（由条目级 `ContextBudgetArbiter` 控制）放置：`task_board`（required）、`recall_notice`（required）、格 1 的 `working_state` / `active_facts` / `lit_neurons`、`recalled_notes`（回查/展开后挂载）、`omitted_index`、条件性 `other_topics / recent_sessions`、`online_peers` 与本轮 `current_input / current_topic / current_goal / document_output_dir`。
   - **KV-Cache 收益**：段 1 + 段 2 在整个锯齿周期（如连续 15~30 轮）内字节级完全稳定；动态变化全部收敛到最后一条 `user` 消息，既保前缀缓存又把硬约束钉在注意力最强的尾部（Goal Recitation）。

> **说明**：同一轮内触发 `memory_fetch` / `recall_conversation` 时，仅把新取回内容写入段 3 的 `recalled_notes` 与 `recall_notice`，**不改动段 1 和段 2**，保证第 2 次决策依然命中前段 KV-Cache。

---

## 5. 架构红线、模块职责边界与旧数据迁移

### 5.1 AST 架构门禁红线

本方案严格遵循 [tests/test_architecture_guardrails.py](../tests/test_architecture_guardrails.py) 的两条 AST 硬规则：
1. `human_agent/core/` 严禁导入 `sqlite3`、`openai`、`urllib`、`http`、`httpx`、`docker`、`redis`、`human_agent.adapters`、`human_agent.organs`、`human_agent.channels`、`human_agent.dashboard`、`human_agent.bootstrap`。
2. 跨子包导入必须经由对应包 `__init__.py` 公开入口，禁止绕过 `__init__.py` 直接 import 私有 `.py` 模块。

### 5.2 跨模块入口与责任边界

| 层级 / 包 | 责任边界 | 允许依赖 | 本次变更点 |
| :--- | :--- | :--- | :--- |
| `human_agent/contracts/` | 冻结/槽位数据契约与纯函数估算 | 仅标准库 | 新增 `ContextWindowPolicy`、`OmittedIndexItem`、`ContextEpochState`；向后兼容扩展 `MemoryContextBundle` 与 `DesktopSnapshot` |
| `human_agent/ports/` | 抽象存储/模型协议 | `contracts/` | 无需破坏性变更；复用 `MemoryEngineStore` 现有方法 |
| `human_agent/core/memory/` | 三格配额选集、四维打分、大载荷折叠、未载入目录生成、双时态校验 | `contracts/`、`ports/` | 新增 `mask_large_payload` 与 `select_epoch_context` |
| `human_agent/core/supervisor/` | 锯齿 Epoch 状态机、三事件重置判定、条目级预算仲裁、统一热历史数据源、异步落盘对账 | `contracts/`、`ports/`、`core/memory/` | 新建 `context_epoch.py`（经 `__init__.py` 导出）；增强 `context_budget.py`；接入 `brain_loop.py` |
| `human_agent/adapters/llm/openai_compat/` | 冻结 `system` 前缀、原生多轮消息渲染、整包窗口校验、trace 采集 | `contracts/`、`core/supervisor/`（公开入口） | 改造 `prompt_codec.py` 与 `client.py` |
| `human_agent/bootstrap/` | 读取配置/环境变量并装配策略与灰度开关 | 全部层级 | 在 `app.py` 注入 `ContextWindowPolicy` 与 `HUMAN_AGENT_CONTEXT_EPOCH_MODE` |

### 5.3 旧数据零破坏迁移与灰度回退

1. **SQLite 零 Schema 迁移**：`data/memory.db` 与 `data/brain.db` **不增删任何表或列**。所有 Epoch 视图均基于现有 `memory_episodes`、`memory_topics`、`memory_edges` 与会话状态 JSON 运行。
2. **会话快照向后兼容**：`DesktopBuilder.export_state()` 与 `WorkingStateCard.to_dict()` 中新增的可选字段（`epoch_state`、`omitted_index`）在反序列化时全部采用 `.get(..., 默认值)`，确保直接加载旧版 `brain.db` 会话无报错。
3. **保留现有逻辑与一键回退开关**：引入环境变量 `HUMAN_AGENT_CONTEXT_EPOCH_MODE`：
   - `off`：100% 沿用现行装配与 `compact_topic_if_needed` 逻辑（默认测试与兜底）；
   - `shadow`：前台仍走现行逻辑，后台并行计算 Epoch 选集与估算指标并写入诊断日志/trace（用于无风险对照）；
   - `on`：正式启用锯齿免压缩上下文窗口与原生多轮消息编排。
4. **对 `compact_topic_if_needed` 的处理**：在 `on` 模式下**关闭**把旧用户消息前 40 字拼进 `compacted_milestones` 的破坏性切片；但仍保留 `ingest_episode` 中的**约束/决策/否决项/关键产物抽取与双时态事实槽冲突软失效**，以持续维护格 1 的不可驱逐状态卡。

---

## 6. 详细实现清单（按文件拆分）

> 以下清单描述目标代码改动；本文档本身不改动任何源码文件。

1. **`human_agent/contracts/memory_models.py` & `human_agent/contracts/__init__.py`**
   - 新增 `ContextWindowPolicy`（`model_window: int = 32000`、`base_ratio: float = 0.20`、`high_water_ratio: float = 0.70`、`payload_fold_tokens: int = 500`、只读属性 `base_budget` / `high_water` / `output_reserve` / `pinned_quota` / `tail_quota` / `ranked_quota`）。
   - 新增 `OmittedIndexItem`（`episode_id`、`age_hours`、`label`、`artifact_paths`、`reason`）。
   - 新增 `ContextEpochState`（`epoch_id`、`topic_id`、`epoch_event`、`anchor_episode_ids`、`appended_turns`、`folded_episode_ids`、`estimated_tokens`、`created_at`）。
   - `MemoryContextBundle` 以默认值新增 `omitted_index: list[OmittedIndexItem] = field(default_factory=list)` 与 `epoch_event: str = ""`。
2. **`human_agent/contracts/decision_models.py`**
   - `DesktopSnapshot` 以默认值新增 `context_epoch: dict[str, Any] | None = None`、`omitted_index: list[dict[str, str]] = field(default_factory=list)`。
3. **`human_agent/core/memory/engine.py`**
   - 新增纯函数 `mask_large_payload(text: str, episode_id: str, artifact_paths: list[str], *, threshold_tokens: int = 500) -> tuple[str, bool]`。
   - 新增 `select_epoch_context(...) -> MemoryContextBundle`：实现三格配额切分、最近 2 轮免折叠保护、整轮成对选取、按原始 `(created_at, sequence)` 升序重排，以及 ≤ 240 tokens / ≤ 8 条的 `omitted_index` 生成。
   - 为 `ingest_episode(...)` 增加可选参数 `skip_milestone_compaction: bool = False`，供 Epoch `on` 模式保留事实抽取的同时跳过正则 40 字里程碑拼接。
4. **`human_agent/core/supervisor/context_epoch.py`（新建）与 `human_agent/core/supervisor/__init__.py`**
   - 实现 `ContextEpochManager`：按 `(session_id, topic_id)` 管理当前 `ContextEpochState`、判定三事件重置（`cold_start` / `topic_switch` / `revise_goal` / `high_water_reset` / `append`）、提供 `record_turn_append(...)` 内存兜底队列、以及 `export_state()` / `restore_state()`。
5. **`human_agent/core/supervisor/context_budget.py`**
   - 为 `ContextSection` 增加可选字段 `items: list[str] | None = None` 与 `header: str = ""`。
   - 当 `items` 非空时执行**条目级逐条装填**（优先保留高相关条目，塞不下则停止并在结尾加截断计数），彻底解决单行 JSON（如 `recalled_notes`）要么全留要么全丢的问题。
   - 新增 `enforce_total_window_budget(...)`：在发送前对 `system + tools + history_messages + tail + output_reserve` 做端到端总窗口校验；超限时按「丢低优先级尾部背景 → 扩大 `mask_large_payload` 折叠范围 → 紧急触发 Epoch 重装」顺序降级。
6. **`human_agent/core/supervisor/brain_loop.py`**
   - 在 `SupervisorBrain` 接入 `ContextEpochManager`（统一热对话视图，消除 `DesktopBuilder` 与 Zone E 的双轨竞争）。
   - 在 `DESKTOP_ASSEMBLED` 事件与 trace 中暴露 `epoch_id`、`epoch_event`、`epoch_tokens`、`base_budget`、`high_water`、`omitted_count`、`folded_count`，供运行详情面板排查。
7. **`human_agent/adapters/llm/openai_compat/prompt_codec.py` & `client.py`**
   - 在 `HUMAN_AGENT_CONTEXT_EPOCH_MODE=on` 时启用 `build_epoch_messages_with_budget(...)`：输出冻结 `system` 前缀、原生 `user/assistant` 多轮历史、`tail` 动态锚点。
   - 在 `client.py` 中对 `context_budget` trace 增加 `epoch_event`、`prefix_hash`、`cache_hit_ratio`、`window_limit`，便于验证 KV-Cache 收益。
8. **`human_agent/bootstrap/app.py`**
   - 解析 `HUMAN_AGENT_CONTEXT_EPOCH_MODE` 与 `HUMAN_AGENT_MODEL_CONTEXT_WINDOW` 并透传给 `SupervisorBrain` / `OpenAICompatClient`。

---

## 7. 失败行为、边界保护与降级策略

| 边界场景 | 预期行为与降级策略 |
| :--- | :--- |
| **1. 用户单轮粘贴超长文本（单条 > `high_water`）** | 总预算闸门不得直接抛出上下文超窗错误：保留前/后关键片段，超限主体落盘或标注已截断 token 数并提示缩小范围；本轮历史区自动降级为仅保留硬约束区 + 本轮请求。 |
| **2. 连续快速发消息（SQLite 异步 `ingest_episode` 尚未落盘）** | `ContextEpochManager.appended_turns` 内存队列立即持有刚完成轮次（含 `request_id`）；下次重装 Epoch 前如存在未落盘写入，沿用现有 `wait_for_memory_writes` 顺序等待对账，防止丢轮或重复出现。 |
| **3. 模型高频或重复调用 `memory_fetch` / `recall_conversation`** | 复用现有 `MAX_RECALL_STEPS = 2` 与 `(topic_id, session_id, scope, query/uri)` 去重集 `seen`；未命中或超步数时立即终止回查并如实向用户确认缺失细节。 |
| **4. 话题切换与跨话题防串台** | 路由判定 `new` / `return` / `revise_goal` 时立即切换或重建对应 `topic_id` 的 Epoch 视图；`omitted_index` 与 `recalled_notes` 严格按 `topic_id` 隔离；`revise_goal` 继续推进 `goal_after_seq` 防止旧方案回流。 |
| **5. 本地向量模型 / 嵌入服务不可用** | 格 3 召回自动降级为 `FTS5 BM25 + HippoRAG 2 PPR + 近因衰减 + 重要度`，无异常阻断。 |
| **6. 离线无 API Key 或 `mode=off`** | `HeuristicBrainClient` 与 `mode=off` 均 100% 退回现行装配逻辑，确保原有全量单测零回归。 |

---

## 8. 分阶段实施路线图与验收验证体系

### 8.1 分阶段实施顺序

1. **Phase 1 · 低风险基础设施（不改变消息结构与触发策略）**
   - 落地 `ContextWindowPolicy`、`mask_large_payload`、`OmittedIndexItem` 与条目级 `ContextBudgetArbiter` + 整包总闸门。
   - **目标**：先解决单行 JSON 整段丢弃、长报告占满窗口和小窗口超限风险，可独立回归验证。
2. **Phase 2 · 锯齿 Epoch 状态机与影子对照（`mode=shadow` → `on`）**
   - 落地 `ContextEpochManager` 与 `select_epoch_context` 三格配额。
   - 先在 `shadow` 模式对比选集结果与现有 Zone E 差异，再切 `on` 验证三事件重置与 Append-only 稳定性。
3. **Phase 3 · 原生多轮消息与冻结 `system` 前缀**
   - 切换 `prompt_codec.py` 为冻结 `system` + 原生 `user/assistant` 多轮 + 尾部状态复述。
   - 通过服务端返回的 `cached_tokens / prompt_tokens` 实测 KV-Cache 命中率变化。

### 8.2 自动化验收命令与新增测试

- **AST 架构门禁**：
  ```bash
  env -u OPENAI_API_KEY .venv/bin/python -m unittest tests/test_architecture_guardrails.py -v
  ```
- **专项单元测试（待实现阶段新增 `tests/test_context_epoch.py`）**：
  1. 三事件触发正确性：冷启动、切换话题、`revise_goal`、达到 `high_water` 均精准重装回 `base_budget`；普通续聊期间保持 `epoch_event == "append"` 且 `system` 与已发送历史前缀**字节级完全一致**。
  2. 三格配额与防约束驱逐：构造 40 轮对话（第 1 轮设置 3 条硬约束，中间穿插 38 轮其他细节），触发 GC 重装后断言第 1 轮硬约束仍完整留在格 1。
  3. 整轮成对与时序保序：断言格 2 / 格 3 中每条入选消息均为完整成对 Turn，且按 `(created_at, sequence)` 升序输出。
  4. 大载荷折叠与指针保真：验证最近 2 轮不折叠，较早 > 500 tokens 的报告被折叠并保留 `mem://ep/<id>` 与产物路径。
  5. 未载入目录约束：验证 `omitted_index` ≤ 8 条、≤ 240 tokens，且仅含未进入当前 Epoch 的记录。
  6. 旧 SQLite 与旧会话快照兼容：加载不含 `epoch_state` / `omitted_index` 的旧 JSON 快照无异常，且 `memory.db` 表结构无变化。
  7. 总预算闸门：模拟 16k 小窗口 + 超长单轮输入，验证不会突破总窗口上限。
- **全量回归**：
  ```bash
  env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v
  ```

### 8.3 待实测证据边界（当前尚未执行）

本文目前仅为架构设计文档，**尚无任何代码改动与实测数据**。实现后除自动化单测外，必须在隔离临时工作区使用项目配置的真实模型运行 30 轮长程任务 A/B 对比（现行逻辑 vs `HUMAN_AGENT_CONTEXT_EPOCH_MODE=on`），采集以下客观证据：
- **约束保持率**（仿 ConstraintRot：早期设定的金额单位/禁用方案等软约束在经过 2 次 GC 重装后的遵守率）；
- **助手/专员中间结论召回准确率**（第 3 轮专员给出的排查根因或参数，在第 25 轮追问时是否被正确回答或经 `memory_fetch` 找回）；
- **`memory_fetch` 触发精准度**（命中率 vs 无效多轮空查率）；
- **KV-Cache 命中率**（服务端 `usage.cached_tokens / prompt_tokens` 在一个锯齿周期内的均值对比）；
- **P95 响应延迟与单任务总 Token 消耗**；
- 触及运行详情网页展示时，从实际端口验证 Epoch 水位、未载入目录、刷新恢复与控制台零报错。
