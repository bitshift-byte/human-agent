# Human Agent 自主思考与主动感知架构设计方案

> **状态**：设计草案（SPEC）  
> **配套图解**：[Human Agent 自主思考与主动感知设计图解（双系统快筛、前瞻记忆与分级行动版）.pdf](../Human%20Agent%20%E8%87%AA%E4%B8%BB%E6%80%9D%E8%80%83%E4%B8%8E%E4%B8%BB%E5%8A%A8%E6%84%9F%E7%9F%A5%E8%AE%BE%E8%AE%A1%E5%9B%BE%E8%A7%A3%EF%BC%88%E5%8F%8C%E7%B3%BB%E7%BB%9F%E5%BF%AB%E7%AD%9B%E3%80%81%E5%89%8D%E7%9E%BB%E8%AE%B0%E5%BF%86%E4%B8%8E%E5%88%86%E7%BA%A7%E8%A1%8C%E5%8A%A8%E7%89%88%EF%BC%89.pdf)  
> **设计依据**：《Human Agent 类脑设计图解 2.0（神经元大脑与躯体版）.pdf》（第 1–5 页）、[AGENTS.md](../AGENTS.md)、[SPEC_下一代类脑记忆与上下文引擎架构.md](SPEC_%E4%B8%8B%E4%B8%80%E4%BB%A3%E7%B1%BB%E8%84%91%E8%AE%B0%E5%BF%86%E4%B8%8E%E4%B8%8A%E4%B8%8B%E6%96%87%E5%BC%95%E6%93%8E%E6%9E%B6%E6%9E%84.md)

---

## 1. 目标总览与设计对照

### 1.1 核心愿景
当前 Human Agent 的大脑（`SupervisorBrain`）仅在**收到用户显式指令**或**用户预设的定时 Prompt** 时启动推理；已存在的巡检通道（`HeartbeatScheduler` 与 `EventKind.CRON_TICK`）仅硬编码转发告警文本，既不会真正「看环境变化」，也不会在脑内判断「哪些是真问题、哪些只是噪音」，更不具备白天主动查证并择机汇报的能力。

本方案将 **2024–2026 年 Proactive Agents / Ambient Agents / Dual-Process / Prospective Memory / Active Inference 前沿研究**与 Human Agent 既有的 **神经元图谱 + 三级感觉滤网 + 脊髓反射弧** 深度融合，让智能体长出非夜间、全天候的「自主思考能力」：

> **自主思考全景公式**：  
> `Human Agent 自主思考 = 环境感知流（Sensory Collectors）+ System 1 毫秒快筛（规则冷却 + 图谱激活）+ 前瞻性记忆池（Prospective Watchlist）+ System 2 自主研判（L0–L3 四档分级动作）+ 脊髓审批与反馈调阈值`

实现目标：
1. **会看也会滤（不烧 Token 不扰民）**：外部/内部信号先经 System 1 确定性快筛与图谱扩散激活，90%+ 无关波动在毫秒级拦截，只有值得思考的信号才唤醒大模型；
2. **分得清“是不是问题”**：大模型显式执行「研判（Appraisal）」而非「直接答复」，允许并鼓励在信息不足或判断为非问题时输出 `SILENT_LOG`（克制不行动）；
3. **会先暗中核查再开口**：遇到可疑迹象但证据不足时，可先派出只读专员暗中调查（`INVESTIGATE_READONLY`），拿到实证后再决定静默归档还是打扰用户；
4. **心里挂着未完之事**：引入前瞻性记忆池（Prospective Watchlist），记录待观察风险、用户悬而未决的约定或卡顿任务，当后续感知线索命中激活条件时主动联想提醒；
5. **严守安全边界与打扰经济学**：高风险动作必须经 `SpinalGuard` 人工批准；用户对主动提醒的「忽略 / 误报 / 有用」反馈实时校准该类信号的阈值 $\theta$ 与冷却时间。

### 1.2 前沿设计目标、代码已具备能力与本方案新增能力对照

> 严格区分「前沿设计目标」「代码已具备能力（已核查现状）」与「本方案新增能力（待实现）」，避免混淆设计态与运行态事实。

| 维度 | 前沿设计目标（2024–2026 研究共识） | 代码已具备能力（已核查现状） | 本方案新增能力（待实现） |
| :--- | :--- | :--- | :--- |
| **主动介入与克制（Abstention）** | 区分「何时出手」与「保持沉默」，输出 `null` / `abstain` 避免误报烦扰（*Proactive Agent / ProactiveBench* 2025；*Agentic Abstention* `arXiv:2606.28733`） | [decision_models.py](../human_agent/contracts/decision_models.py#L26) 已定义 `ActionType.SILENT_LOG`，但全库未接入大脑决策与持久化 | 正式启用 `SILENT_LOG`（L0 静默归档）；新增 `AppraisalDecision` 契约要求先判「是否问题 + 置信度 + 紧迫度」再择动作 |
| **双系统快筛（System 1 / 2）** | 不轮询大模型，用轻量图控制器/规则做 11–14ms 快筛与上下文路由（*Do Proactive Agents Need an LLM?* `arXiv:2605.30152`；*ProAgent* `arXiv:2512.06721`） | [spreader.py](../human_agent/core/activation/spreader.py) 已实现毫秒级图谱激活 `SpreadingActivator`；[brain_loop.py](../human_agent/core/supervisor/brain_loop.py#L1964-L1970) `_on_cron_tick` 仅硬编码 `if anomaly` | 新增 `SalienceGate`（System 1 纯逻辑：指纹去重、冷却节流、显著度评分 + `SpreadingActivator` 关联点亮），仅达阈值信号才进 System 2 |
| **前瞻性记忆（Prospective Memory）** | 把「维持未来关注意图」和「何时触发执行」分离（*PRO-MEMORY* 2026；*ProactMem* 2026） | 仅有回顾性记忆（HCME v2 与 `recall_conversation`）和按点硬触发的 `UserScheduleManager`（[user_schedules.py](../human_agent/channels/scheduler/user_schedules.py)） | 新增 `ProspectiveIntention` 与 `ProspectiveTracker`：维护「挂在心上的关注点 + 触发条件 + 过期窗口」，感知流命中线索即唤醒关联思考 |
| **分级自主与安全红线** | 3T 原则（Task / Temporal / Trust）与收益-打扰成本不等式 $\mathbb{E}[\text{收益}] - \mathbb{E}[\text{打扰成本}] > \theta$（*Foundations* `arXiv:2609.37267`；*Proactive Service* `arXiv:2609.03727`；*Active Inference*） | [event_models.py](../human_agent/contracts/event_models.py#L13-L18) 已有红/黄/绿灯；[brain_loop.py](../human_agent/core/supervisor/brain_loop.py#L170-L171) 已有勿扰缓冲 `_deferred_yellow_notices`；[guard.py](../human_agent/core/spinal_guard/guard.py) 已有硬审批 | 定义 L0（静默）→ L1（只读暗中查证）→ L2（黄灯择机提醒）→ L3（红灯紧急通知 / 提案进 `SpinalGuard` 审批）四档严格动作与每日预算上限 |
| **反馈校准与夜间演进** | 基于用户采纳/忽略动态调优介入阈值与偏好记忆（*ProactiveBench* Reward 思路；*LangGraph Ambient Agents* HITL） | 已有突触可塑性（[scorer.py](../human_agent/core/plasticity/scorer.py)）与夜间复盘（[worker.py](../human_agent/adapters/sleep/consolidator/worker.py)） | 新增 `AttentionFeedback`（有用/已处理/忽略/屏蔽）与 `ThresholdCalibrator` 实时更新信号源阈值 $\theta$；夜间自动清理过期意图与归并规则 |

### 1.3 前沿学术与工程依据汇总
1. **Proactive Agent & ProactiveBench**（清华 THUNLP，ICLR 2025，`arXiv:2410.12361`）：验证主动智能体必须显式学习「何时预测 `null`（不介入）」并用人类反馈校准打扰边界。
2. **Do Proactive Agents Need an LLM to Decide When to Act?**（2026，`arXiv:2605.30152`）：通过事件-实体图在 ~11–14ms 完成触发判断与上下文裁剪，验证「图结构快筛前置 + 按需唤醒 LLM」能同时降低算力开销与误报。
3. **Agentic Abstention: Do Agents Know When to Stop Instead of Act?**（2026，`arXiv:2606.28733`）：将「克制不行动 / 先核查或澄清」形式化为不确定性下的序贯决策能力。
4. **ProAct & ProAgentBench & ProAgent**（2026，`arXiv:2602.03430`、`arXiv:2602.04482`、`arXiv:2512.06721`）：将主动协助拆分为 **Timing（时机判定）** 与 **Content（行动建议）** 两步，采用分层按需感知（先看轻量摘要、可疑再拉详情）。
5. **PRO-MEMORY & ProactMem**（2026）：区分「回顾过去（Retrospective）」与「前瞻挂念（Prospective）」，在环境观察流中匹配未来意图激活条件。
6. **Foundations of Proactive Agents & Proactive Service Agents**（2026，`arXiv:2609.37267`、`arXiv:2609.03727`）：提出 **3T 原则（Task / Temporal / Trust）** 与 $\mathbb{E}[\text{benefit}] - \mathbb{E}[\text{cost}] > \theta$ 阈值框架，要求自主级别与风险/可逆性绑定。
7. **LangGraph Ambient Agents / Dual-Process / Active Inference / Global Workspace Theory**：工程上采用事件总线 + 状态持久化 + HITL 审批；认知上以 Active Inference 统一「信息收集（只读查证）」与「目标执行（提议改动）」。

---

## 2. 架构红线与 Ports & Adapters 边界

1. **AST 架构门禁零违例**（受 [test_architecture_guardrails.py](../tests/test_architecture_guardrails.py) 强制检查）：
   - `human_agent/contracts/`：新增 `proactive_models.py`（纯标准库 dataclass/Enum），并扩展 `event_models.py`。
   - `human_agent/ports/`：新增 `proactive_store.py` 定义 `ProactiveStore`、`ObservationSource` 抽象协议；在 [llm_client.py](../human_agent/ports/llm_client.py) 新增可选协议 `ObservationAppraiser`。
   - `human_agent/core/proactive/`：仅放纯计算逻辑（`SalienceGate`、`ProspectiveTracker`、`ThresholdCalibrator`、`ProactiveBudgetTracker`），**严禁导入 `sqlite3`、`httpx`、`openai`、`adapters`、`channels`、`dashboard`**。
   - `human_agent/adapters/`：由 `adapters/sensors/` 实现具体探针（Git/日志/卡死任务/Webhook/IM 旁听），由 `adapters/storage/sqlite/proactive.py` 实现 SQLite 持久化。
   - 所有跨子包导入必须经各自 `__init__.py` 公开出口。
2. **最高安全铁律（自主思考绝不绕过人）**：
   - 自主思考触发的后台动作，默认最高只允许 **L1 只读查证**（`read_only=True`，`expected_result="inspect"`）；
   - 一旦大脑在研判后认为需要**写代码、修改文件、跑有副作用命令或发外部消息**（L3 提案），**必须封装为带 `proactive=True` 标记的 `OrganTicket` 走 `SpinalGuard.check_or_hold` 强制挂起**，即使规则原本对被动指令放行，自主发起的写操作与外发操作也默认要求人类批准；
   - 严禁在 `core/` 或 `adapters/sensors/` 内私自执行 shell 修复脚本。
3. **算力与打扰硬护栏（默认可闭环停用）**：
   - 支持全局总开关 `proactive_mode: "off" | "observe_only" | "active"`（默认建议为可控的 `"observe_only"` 或由用户在工作台显式开启 `"active"`）；
   - 设置硬预算 `ProactiveBudgetPolicy`（如：每小时最多唤醒 System 2 研判 12 次、每天最多 60 次、单次 L1 只读查证上限 `max_steps=12` / `timeout_sec=45`、同一问题指纹冷却期内不重复唤醒）。

---

## 3. 核心契约与端口设计（`contracts/` & `ports/`）

### 3.1 数据契约（`human_agent/contracts/proactive_models.py`）

```python
class ObservationSourceKind(str, Enum):
    WORKSPACE_FS = "workspace_fs"       # 工作区文件/Git 变更/测试失败
    LOG_ANOMALY = "log_anomaly"         # 运行日志/报错增量
    TASK_WATCHDOG = "task_watchdog"     # 长时间挂起/反复失败任务
    WEBHOOK = "webhook"                 # 外部监控门铃/CI 事件
    IM_AMBIENT = "im_ambient"           # IM 频道旁听消息（非直接@指令）
    PROSPECTIVE_DUE = "prospective_due" # 前瞻意图到期或定时自检

class AppraisalLevel(str, Enum):
    SILENT_LOG = "silent_log"                     # L0: 非问题或噪音，静默记录
    INVESTIGATE_READONLY = "investigate_readonly" # L1: 疑似问题，派只读专员暗中查证
    NOTIFY_YELLOW = "notify_yellow"               # L2: 确认有价值，走黄灯间隙提醒
    PROPOSE_RED = "propose_red"                   # L3: 紧急/需写操作，红灯提醒+待审批提案

@dataclass(slots=True)
class ObservationEvent:
    observation_id: str
    source_kind: ObservationSourceKind
    source_id: str                  # 如 "git_dirty" / "webhook:ci" / "im:group_123"
    fingerprint: str                # 用于 System 1 去重与冷却的稳定指纹
    title: str
    summary: str                    # 受控长度摘要（<= 600 字），按需才读全文
    raw_ref: str | None = None      # 原始文件/日志指针，供 L1 只读专员按需核查
    severity_hint: float = 0.3      # 0.0~1.0 采集器给出的先验显著度
    observed_at: str = field(default_factory=utc_now_iso)
    metadata: dict[str, Any] = field(default_factory=dict)

@dataclass(slots=True)
class ProspectiveIntention:
    intention_id: str
    title: str
    trigger_cues: list[str]         # 关键词/文件路径/源类型线索
    condition_summary: str          # 满足什么现象时应联想起来
    source_topic_id: str = ""
    session_id: str | None = None
    priority: float = 0.5           # 0.0~1.0
    expires_at: str | None = None
    status: Literal["active", "triggered", "resolved", "expired"] = "active"
    created_at: str = field(default_factory=utc_now_iso)

@dataclass(slots=True)
class SalienceVerdict:
    passed: bool
    salience_score: float           # 综合得分 = 先验权重 + 图谱/意图加成 - 冷却抑制
    threshold: float                # 当前信号源阈值 θ
    drop_reason: str = ""           # duplicate / cooldown / budget_exhausted / below_threshold
    matched_intentions: list[str] = field(default_factory=list)
    lit_neuron_ids: list[str] = field(default_factory=list)

@dataclass(slots=True)
class AppraisalDecision:
    level: AppraisalLevel
    is_real_problem: bool
    confidence: float               # 0.0~1.0
    urgency: float                  # 0.0~1.0
    rationale: str                  # 内部推理依据（存运行详情/日志，不直接吐给用户）
    user_notice: str = ""           # L2/L3 呈现给用户的自然语言提醒
    investigate_instruction: str = "" # L1 只读查证指令
    investigate_organ: str = "organ_search_eyes"
    proposed_action_instruction: str = "" # L3 待审批行动指令
    resolved_intention_ids: list[str] = field(default_factory=list)
    new_intention: ProspectiveIntention | None = None

@dataclass(slots=True)
class AttentionFeedback:
    feedback_id: str
    observation_id: str
    source_kind: ObservationSourceKind
    source_id: str
    verdict: Literal["helpful", "handled", "dismissed", "mute_source"]
    created_at: str = field(default_factory=utc_now_iso)
```

### 3.2 事件总线与端口扩展
- **`human_agent/contracts/event_models.py`**：
  - 新增 `EventKind.OBSERVATION_RECEIVED = "observation_received"`（感知层向总线投递，默认 `SignalLamp.GREEN`，除非紧急硬件/Webhook 红灯）与 `EventKind.PROACTIVE_THOUGHT = "proactive_thought"`（记录自主研判结论，供工作台运行详情与遥测日志追踪）。
- **`human_agent/ports/llm_client.py`**：
  - 新增 `@runtime_checkable class ObservationAppraiser(Protocol)`：
    ```python
    async def appraise_observation(
        self,
        observation: ObservationEvent,
        *,
        lit_neurons: list[ActivatedNode],
        matched_intentions: list[ProspectiveIntention],
        recent_journal: list[dict[str, Any]],
        investigation_evidence: str = "",
    ) -> AppraisalDecision: ...
    ```
- **`human_agent/ports/proactive_store.py`**：
  - 定义 `ProactiveStore` 协议（读写 `ProspectiveIntention`、记录 `ObservationJournal` 研判审计、查询/更新 `AttentionThreshold` 阈值与冷却状态）。

---

## 4. 五大核心子系统详细设计（入口、责任边界、失败行为）

### 4.1 感知采集层（`adapters/sensors/`）
- **入口**：系统装配 [app.py](../human_agent/bootstrap/app.py) 启动后按需注册轻量级采集器，通过 `NerveBus` 投递 `EventKind.OBSERVATION_RECEIVED`。
- **职责边界（只看摘要、绝不直接写业务文件或调 LLM）**：
  1. **工作区增量探针**：周期性或按文件事件检查未提交改动规模、近期测试失败退出码、日志末尾新增 ERROR/Exception（仅提取去敏后的指纹与 <=600 字摘要）。
  2. **任务守望探针（Watchdog）**：监听长时间处于 `running` 无进度或连续多次 `followup` 仍失败的后台任务。
  3. **Webhook / 门铃升级**：改造 [heartbeat.py](../human_agent/channels/scheduler/heartbeat.py) 的 `trigger_webhook_alarm` 与巡检为标准 `ObservationEvent`，不再绕过大脑硬发文本。
  4. **IM 旁听分流**：在 [gateway.py](../human_agent/channels/im_gateway/gateway.py) 中区分「直接 @/私聊指令（走 `USER_MESSAGE`）」与「群聊旁听消息（走 `OBSERVATION_RECEIVED`）」。
- **失败行为**：任意采集器读取失败（权限受限、超时、Git 不存在）仅记录 warning 并跳过本轮周期，绝不影响主对话与调度器存活。

### 4.2 System 1 毫秒快筛门控（`core/proactive/salience_gate.py`）
- **入口**：`SupervisorBrain._on_observation(event)` 的第一道同步/线程门控。
- **责任边界（确定性计算，零 LLM 成本）**：
  1. **指纹去重与冷却窗口**：同一 `fingerprint` 在冷却窗口（如默认 30 分钟，被用户忽略后指数退避至 2h/6h）内直接拦截，返回 `drop_reason="cooldown"`。
  2. **预算硬限检查**：若本小时或本日 System 2 唤醒次数已达上限，拦截并返回 `drop_reason="budget_exhausted"`（仅 `severity_hint >= 0.9` 的紧急红灯门铃允许走应急通道）。
  3. **图谱扩散激活 + 前瞻意图匹配**：
     - 复用 [SpreadingActivator](../human_agent/core/activation/spreader.py) 对 `observation.summary` 做毫秒级检索，检查是否点亮已有经验/习惯/错误教训神经元；
     - 调用 `ProspectiveTracker.match(...)` 计算与当前活跃「挂心意图」的语义与关键词重叠度。
  4. **显著度综合公式**：
     $$\text{salience} = 0.45 \cdot \text{severity\_hint} + 0.30 \cdot \text{intention\_boost} + 0.25 \cdot \text{neuron\_energy} - \text{fatigue\_penalty}$$
     只有 `salience >= threshold[source_id]` 时放行进入 System 2；否则静默落入 `observation_journal`（`verdict="filtered_system1"`）。
- **失败行为**：图谱检索异常时降级为纯规则先验分 `severity_hint` 对比 `threshold`，不阻塞总线。

### 4.3 前瞻性记忆池（`core/proactive/prospective.py`）
- **入口**：
  - 对话结束或专员任务遗留风险时，大脑可通过结构化字段挂载一条 `ProspectiveIntention`（例如：「用户说晚点再看支付测试报错，若相关测试再次失败提醒他」）；
  - 每次自主研判发现值得持续盯防的苗头时，也可写入带 `expires_at`（默认 72 小时）的 `ProspectiveIntention`。
- **责任边界**：平时静默存在 SQLite `prospective_intentions` 表中，不占对话 Prompt 上下文；只有 System 1 命中 `trigger_cues` 或 `expires_at` 临近时才激活注入本次研判包。
- **失败行为**：单会话活跃意图上限（如 30 条）防止无限堆积；超期自动标记 `expired`。

### 4.4 System 2 自主研判与四档分级行动（`SupervisorBrain._on_observation`）
- **入口**：通过 System 1 门控的 `ObservationEvent`。
- **责任边界**：
  1. **上下文精简装配**：仅组装「当前观察摘要 + 点亮神经元 + 命中的前瞻意图 + 近 3 条同源观察记录」，不塞入完整聊天长历史，保持低延迟低 Token。
  2. **调用 `llm.appraise_observation`**：模型必须先判断 `is_real_problem`、`confidence`、`urgency`，再在 L0–L3 中择一：
     - **L0 `SILENT_LOG`**：判定为正常波动、误报或尚无须告知 → 仅记录 `observation_journal`，零前端打扰；可同时更新某条前瞻意图为 `resolved` 或新增一条观察备忘。
     - **L1 `INVESTIGATE_READONLY`**（*Active Inference 信息增益分支*）：觉得可疑但缺证据 → 在后台派出受限的只读专员（`read_only=True`，`max_steps=12`，`timeout_sec=45`）沿着 `raw_ref` 去查证；**只读专员本身不发用户消息**，拿到客观证据后再二次调用 `appraise_observation(..., investigation_evidence=...)` 做终判（允许二判后直接转为 L0 静默，避免冤枉打扰！）。
     - **L2 `NOTIFY_YELLOW`**：确认是真实且有价值的发现但不危急 → 复用现有 `_deferred_yellow_notices` 与 `focus_dnd_mode` 机制，在用户空闲或本轮对话间隙推送黄灯主动卡片，附带「有用 / 忽略 / 不再提醒此类」反馈按钮。
     - **L3 `PROPOSE_RED`**：确认紧急故障，或建议执行写代码/发通知等有副作用动作 → 红灯立刻推送提醒；若包含 `proposed_action_instruction`，构造 `OrganTicket` 并**强制经过 `SpinalGuard.check_or_hold(..., rule="proactive_action")` 挂起等待人工审批**，用户点击批准后才真正派单执行。
- **失败行为**：
  - LLM 超时或解析失败：降级落盘 `SILENT_LOG` 并记一条遥测错误，不向用户发送损坏提示；
  - L1 查证专员超时或报错：直接结束该次自主思考链并记日志，不自动重试打扰用户。

### 4.5 打扰经济学与反馈自适应学习（`core/proactive/calibrator.py`）
- **入口**：用户在工作台点击主动卡片上的反馈按钮（`helpful` / `handled` / `dismissed` / `mute_source`）。
- **责任边界（确定性程序更新，参照 `SynapticPlasticity` 客观门控原则）**：
  - **`helpful` / `handled`**：适度降低该 `source_id` 阈值 $\theta \leftarrow \max(0.25, \theta - 0.04)$，缩短冷却，巩固相关观察习惯；
  - **`dismissed`（不是问题 / 别烦我）**：抬高阈值 $\theta \leftarrow \min(0.95, \theta + 0.08)$，并将该指纹/同类源冷却时间倍增；
  - **`mute_source`**：将该 `source_id` 置为 `muted=True`，System 1 直接拦截直至用户手动恢复。
- **夜间巩固联动**：[worker.py](../human_agent/adapters/sleep/consolidator/worker.py) 在夜间睡眠周期清理过期 `prospective_intentions` 与超过 14 天的 `observation_journal` 噪音，并把多次 `helpful` 验证的高价值关注点蒸馏为长期神经元规则。

---

## 5. SQLite 持久化与零痛旧库迁移

在 [schema.sql](../human_agent/adapters/storage/sqlite/schema.sql) 与 `adapters/storage/sqlite/proactive.py` 中新增 **3 张独立表**，**不修改现有 `neurons`、`synapses`、`conversations` 表结构**，旧版 `brain.db` 启动时幂等建表，实现零破坏平滑升级：

```sql
CREATE TABLE IF NOT EXISTS prospective_intentions (
    intention_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    trigger_cues_json TEXT NOT NULL,
    condition_summary TEXT NOT NULL,
    source_topic_id TEXT NOT NULL DEFAULT '',
    session_id TEXT,
    priority REAL NOT NULL DEFAULT 0.5,
    status TEXT NOT NULL DEFAULT 'active',
    expires_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS observation_journal (
    observation_id TEXT PRIMARY KEY,
    source_kind TEXT NOT NULL,
    source_id TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    salience_score REAL NOT NULL,
    stage TEXT NOT NULL,            -- filtered_system1 / appraised_l0 / investigated_l1 / notified_l2 / proposed_l3
    is_problem INTEGER,
    decision_json TEXT NOT NULL DEFAULT '{}',
    feedback TEXT,                  -- helpful / handled / dismissed / mute_source
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_obs_fingerprint_time ON observation_journal(fingerprint, created_at DESC);

CREATE TABLE IF NOT EXISTS attention_thresholds (
    source_id TEXT PRIMARY KEY,
    source_kind TEXT NOT NULL,
    threshold REAL NOT NULL DEFAULT 0.55,
    cooldown_sec INTEGER NOT NULL DEFAULT 1800,
    muted INTEGER NOT NULL DEFAULT 0,
    helpful_count INTEGER NOT NULL DEFAULT 0,
    dismissed_count INTEGER NOT NULL DEFAULT 0,
    last_triggered_at TEXT,
    updated_at TEXT NOT NULL
);
```

---

## 6. 前端交互与可控面板设计

沿用 [AGENTS.md](../AGENTS.md) 交互原则：**正常聊天区只放真正需要人知晓的结果与待审批卡片，内部思考轨迹、被过滤的 L0 噪音和图谱计算留在运行详情与自主感知面板**。

1. **顶部/设置总开关**：提供「关闭 / 仅静默观察（只记日志不提醒）/ 主动思考（开启分级提醒与只读核查）」三档模式，外加每日研判预算展示。
2. **主动思考时间线（可折叠观察抽屉）**：展示今天观察到多少条环境信号、System 1 过滤掉多少条、L0 静默了哪些、L1 暗中查证了什么，让用户心里有数且可随时审阅。
3. **主动提醒卡片轻反馈**：每条 L2/L3 主动消息自带 4 个轻量按钮：`有用`、`已知晓`、`不是问题（减少提醒）`、`屏蔽此类信号`，一点即调阈值。
4. **挂心清单（Watchlist）管理**：用户可在前端查看或直接删除/新增一条前瞻性关注点（如「盯着 PR #42 的 CI 状态」）。

---

## 7. 三阶段平滑落地路线与验收清单

### 7.1 三阶段演进路线
- **Phase 1（感知总线 + System 1 快筛 + L0/L2 骨架）**：
  - 交付 `proactive_models.py`、`proactive_store.py`、`SalienceGate`、SQLite 三表迁移、`BrainLoop._on_observation`（接通 L0 `SILENT_LOG` 与 L2 黄灯提醒）、改造 [heartbeat.py](../human_agent/channels/scheduler/heartbeat.py) 接入自主研判，默认开启 `observe_only` 零打扰验证。
- **Phase 2（前瞻性记忆池 + L1 只读暗中查证 + L3 审批提案）**：
  - 交付 `ProspectiveTracker`、工作区 Git/日志/任务守望探针、L1 只读专员暗中查证闭环（一次查证→二次终判）、L3 `SpinalGuard` 强制审批卡与 IM 旁听分流。
- **Phase 3（打扰经济学调阈值 + 夜间修剪 + 工作台面板）**：
  - 交付 `ThresholdCalibrator` 与前端反馈按钮、观察抽屉与挂心清单 UI、`SleepConsolidator` 夜间自动清理与偏好蒸馏。

### 7.2 验收标准
1. **架构门禁与单元测试**：`env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v` 全量通过，重点确保 [test_architecture_guardrails.py](../tests/test_architecture_guardrails.py) 对 `core/proactive/` 的零耦合检查通过。
2. **System 1 降噪与成本护栏测试**：连续注入 50 条重复或低显著度环境事件，验证 System 1 在冷却/预算门控下调用 LLM 次数严格受控（重复指纹零次唤醒）。
3. **L1 暗中查证与 L0 反转测试**：模拟可疑报错日志触发 L1 只读专员核查，验证核查确认无碍后可反转收口为 `SILENT_LOG`，用户聊天区零多余通知。
4. **L3 安全审批边界测试**：自主思考提出修改文件或外发建议时，必须触发 `SpinalGuard` 红灯挂起，未批准前工作区文件与外部通道零变更。
5. **反馈校准与旧库兼容性测试**：旧版 `brain.db` 启动无报错；连续点击「不是问题」后，同类 `source_id` 的 `threshold` 稳定上调并拦截后续低分提醒；实际启动本地端口在网页端完成全流程交互验收。
