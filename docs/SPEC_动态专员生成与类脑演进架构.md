# Human Agent 动态专员生成与类脑演进架构设计方案

> **状态**：设计草案（SPEC）
> **关联设计图**：《Human Agent 类脑设计图解 2.0（神经元大脑与躯体版）.pdf》（第 1–5 页）、[Human_Agent_专员模块类脑设计图解.md](file:///Users/machaojin/AIProject/human%20agent/docs/Human_Agent_%E4%B8%93%E5%91%98%E6%A8%A1%E5%9D%97%E7%B1%BB%E8%84%91%E8%AE%BE%E8%AE%A1%E5%9B%BE%E8%A7%A3.md)
> **前置必读**：[AGENTS.md](file:///Users/machaojin/AIProject/human%20agent/AGENTS.md)、[SPEC_专员模块_外部CLI手脚与小脑协同实现方案.md](file:///Users/machaojin/AIProject/human%20agent/docs/SPEC_%E4%B8%93%E5%91%98%E6%A8%A1%E5%9D%97_%E5%A4%96%E9%83%A8CLI%E6%89%8B%E8%84%9A%E4%B8%8E%E5%B0%8F%E8%84%91%E5%8D%8F%E5%90%8C%E5%AE%9E%E7%8E%B0%E6%96%B9%E6%A1%88.md)

---

## 1. 目标总览与设计边界

### 1.1 目标
让 Human Agent 的专员体系从「启动时静态扫描 Python 目录的固定手脚」，演进为「**支持手动添加 + 大脑按任务场景动态生成 + 复用记忆可塑性公式实现优胜劣汰**」的活体专员网络：

1. **双入口创建**：
   - **手动添加（`manual`）**：用户通过对话或看板显式定义专员名称、职责、触发词、`SKILL.md` 与能力边界，即刻热注册生效，支持锁定免淘汰。
   - **大脑自生（`brain_generated`）**：当现有专员无法覆盖某类任务场景（检索缺口）或夜间复盘发现高频垂直流程时，大脑提出结构化专员配置，以**试用期（`TRIAL`）+ 最小权限**自动实例化并投入实战检验。
2. **统一类脑演进公式**：
   - 将现有记忆系统的 **Kairos 验证门控赫布可塑性**（`TRIAL → ACTIVE` 晋升、`LTD` 扣分、`Sleep` 夜间衰减与同类合并）推广到动态专员。
   - **只认客观现实结果**（程序退出码、测试/验证通过、用户批准合并或未打回），绝不听模型自夸；人类随时拥有最高覆写权（一键转正、锁定、修改 `SKILL.md`、淘汰或复活）。
3. **大脑统一验收与多轮追派（绝不跳过大脑直接交付）**：
   - 所有专员（内置、动态、外部 CLI）执行结束后，**不再直接把专员原始摘要发给用户**，而是先向大脑提交极简结构化回执。
   - 大脑对照用户原始诉求与客观证据做验收：已解决则由大脑**统一总结交付用户**；未解决则可**继续发送补充对话指令给该专员续做**（复用已有会话/工作树上下文），或转派其他专员，并受程序最大轮次硬上限保护。
4. **零安全退化**：
   - 大脑只生成**声明式专员配置**（画像 + `SKILL.md` + 受控工具白名单 + 绑定已有执行器），**绝不动态生成并执行任意 Python 代码**。
   - 所有动态专员天然受 `SpinalGuard`、`WorktreeManager`、沙箱隔离与合并前人工审批约束。

### 1.2 设计依据、现有能力与新增边界对照

| 维度 | 《类脑设计图解 2.0》设计目标 | 代码已具备能力 | 本方案新增能力 |
| :--- | :--- | :--- | :--- |
| **专员形态** | 大脑只看 2–3 颗极简神经元（树突 + 一句话 + 文档路径），重内容留给手脚按需读取 | `OrganPlugin` 协议、静态目录扫描 `discover_organ_plugins`、`CodeHandsOrgan` / `SearchEyesOrgan` / CLI 手脚 | **声明式动态专员**（`DynamicOrganSpec` + `DynamicOrganAdapter`），无需写 Python 文件即可运行时热注册 |
| **学习与演进** | 刚学会细虚线试用 → 常立功加粗转正 → 翻车或闲置夜间剪枝 | `SynapticPlasticity`（`+0.08 / -0.25 / streak>=2 / <=0.16`）、`SleepConsolidator`（夜间 `×0.85 / <0.48`、同 `topic_key` 合并）、`OrganProfileDistiller` | **专员级四态生命周期**（`trial → active → dormant → retired`）、冷启动探索补偿（UCB）、分级衰减防误杀、同类动态专员合并 |
| **任务交付闭环** | 大脑发令、手脚干活、往上只回传一句话结论，大脑统一面对用户 | `_on_organ_result` 当前直接把 `result.one_line_summary` 作为回复发给用户；仅在 `needs_input` 时缓存 `cli_session_id` | **大脑统一验收总结交付** + 未解决时**大脑向专员多轮追派续做**（带最大轮次熔断与审批拒绝短路） |
| **安全与审批** | 脊髓硬规则不过大脑秒刹车；人类随时可覆写与遗忘 | `SpinalGuard`、`BuiltinCodeRuntime`、`WorktreeManager` 合并审批闸门、`is_organ_profile_locked` | 动态专员**最小权限模板校验**、试用专员数量/速率硬上限、`pinned` 人工锁定豁免淘汰 |

### 1.3 学术研究与工程实践依据
- **Retrieve-First, Spawn-on-Gap**：借鉴 *CaptainAgent*（AutoGen/AG2, arXiv:2405.19425）与 *AutoAgents*（IJCAI 2024），优先从现有专员图谱检索复用，仅在能力缺口时生成新专员。
- **结构化配置空间而非代码生成**：借鉴 *EvoMAS*（Amazon Science, 2026）与 *EvoAgent*（NAACL 2025），在受控配置空间（Prompt/`SKILL.md` + 工具子集 + 绑定运行时）内生成与演化，杜绝动态代码执行崩溃与越权。
- **验证门控晋升与技能入库**：借鉴 *AgentFactory*（2025）、*Alita-G*（2025）与 *Kairos*（Validation-Gated Hebbian Learning），临时试跑专员经客观验证后晋升为持久化 `SKILL.md` 专员。
- **贡献度剪枝与去重**：借鉴 *DyLAN*（COLM 2024）与 *MASS*（Google/Cambridge, 2025），在夜间整理阶段剪除低效/闲置/同质化专员，控制专员库规模与扩散激活信噪比。

---

## 2. 架构红线（Hard Constraints）

1. **Ports & Adapters 与 AST 门禁**（见 `tests/test_architecture_guardrails.py`）：
   - 契约放 `human_agent/contracts/`，端口放 `human_agent/ports/`。
   - 专员可塑性计算、缺口判定、去重评分放 `human_agent/core/`，**严禁导入** `sqlite3`、`openai`、`http`、`human_agent.adapters`、`human_agent.organs`、`human_agent.dashboard`、`human_agent.bootstrap`。
   - SQLite 持久化、`SKILL.md` 文件读写、睡眠整理器放 `human_agent/adapters/`。
   - `DynamicOrganAdapter` 放 `human_agent/organs/dynamic/`，装配与热注册集中在 `human_agent/bootstrap/app.py`。
   - 跨包导入一律通过子包 `__init__.py` 公开出口。
2. **模型提议，程序裁决**：
   - 模型（大脑）仅产出 `SpecialistProposal` 提议；权限模板校验、是否超上限、是否允许写盘、晋升/降权/休眠/淘汰的状态转移全部由**确定性程序代码**依据结构化证据执行。
3. **交互原则**：
   - 正常聊天直接给结果或追问缺失材料，不在正文刷屏解释突触权重或内部术语；专员状态、来源、权重曲线与 `SKILL.md` 编辑放在看板的「专员管理」与「运行详情」中。
4. **旧数据兼容**：
   - 所有新增 SQLite 表采用 `CREATE TABLE IF NOT EXISTS`，`BrainDecision` / `DesktopSnapshot` / `SleepReport` 新增字段全部带默认值，不破坏旧 `brain.db` 与现有单测。

---

## 3. 全景架构与数据流

```mermaid
flowchart TD
    User["用户对话 / 看板表单"] -->|"手动创建/编辑/锁定"| Registry["DynamicOrganManager (热注册与生命周期协同)"]
    User -->|"自然语言任务"| Brain["SupervisorBrain (扩散激活 SpreadingActivator)"]

    Brain -->|"1. 命中高权重专员"| Dispatch["派单执行 (单专员 / 小脑 DAG)"]
    Brain -->|"2. 激活缺口 + 场景明确"| Propose["大脑产出 SpecialistProposal"]
    Propose --> Policy["能力模板与配额硬校验 (纯程序)"]
    Policy -->|"合法"| Registry
    Policy -->|"越权或超限"| Fallback["回退通用内置专员 (code_hands / search_eyes)"]

    Registry -->|"持久化规格 + SKILL.md"| Store["SQLiteDynamicOrganStore + .human-agent/organs/"]
    Registry -->|"同步 ORGAN 神经元 + 试用突触"| Graph["SQLiteGraphStore (brain.db)"]
    Registry -->|"实例化 OrganPlugin"| Adapter["DynamicOrganAdapter"]
    Adapter -->|"复用已有执行壳"| Runtime["LangGraphSubAgentRuntime / BuiltinCodeRuntime / CliSubAgentRuntime"]

    Dispatch --> Adapter
    Runtime -->|"运行中高危 / 合并主分支前"| Spinal["SpinalGuard (硬拦截 + 人工审批)"]
    Runtime -->|"极简结构化回执 OrganReportPacket"| Review["大脑统一验收 Review (总结交付 / 追派续做 / 转派)"]
    Review -->|"未解决且未达轮次上限"| Dispatch
    Review -->|"已解决 / 需补材料 / 达上限"| Deliver["大脑总结回复用户 (唯一交付出口)"]
    Review -->|"最终客观胜负回执"| Plasticity["OrganPlasticityEngine (加减分 / 晋升 / 淘汰)"]
    Plasticity --> Graph
    Plasticity --> Store

    Sleep["SleepConsolidator (夜间 APScheduler / 手动触发)"] -->|"衰减 / 休眠 / 同类合并 / 复盘提案"| Plasticity
```

---

## 4. 契约与端口设计（`contracts/` & `ports/`）

### 4.1 新增数据契约：`human_agent/contracts/dynamic_organ_models.py`

在 `human_agent/contracts/__init__.py` 中公开导出：

```python
class OrganOrigin(str, Enum):
    BUILTIN = "builtin"                 # 代码内置手脚（豁免自动淘汰）
    MANUAL = "manual"                   # 用户手动添加
    BRAIN_GENERATED = "brain_generated" # 大脑按场景自动生成


class OrganLifecycleStatus(str, Enum):
    TRIAL = "trial"       # 试用期（细虚线）
    ACTIVE = "active"     # 正式常驻专员
    DORMANT = "dormant"   # 休眠期（不自动唤醒，可手动复活）
    RETIRED = "retired"   # 已淘汰归档（对应 Neuron.retired_at != None）


class OrganCapabilityProfile(str, Enum):
    """受控能力模板白名单：大脑只能从中选择，禁止自造权限。"""
    RESEARCH_READONLY = "research_readonly"         # 只读检索、网页/文档阅读、分析总结
    WORKSPACE_INSPECT = "workspace_inspect"         # 只读代码库扫描、架构审查、日志排查
    ENGINEERING_SANDBOX = "engineering_sandbox"     # 独立 worktree + 沙箱读写代码 + 合并审批
    CLI_DELEGATE = "cli_delegate"                   # 可选：绑定已有外部 CLI 手脚（仅手动或显式开启）


@dataclass(slots=True)
class DynamicOrganSpec:
    organ_id: str                       # 如 dyn_sql_tuner_a1b2c3d4
    topic_key: str                      # 领域归一标识，如 sql_tuning（用于去重合并）
    display_name: str                   # 展示名，如 "SQL 调优专员"
    origin: OrganOrigin
    capability_profile: OrganCapabilityProfile
    trigger_cues: list[str]             # 5~10 个树突触发词
    core_summary: str                   # 一句话核心定位（≤80字，进神经元细胞核）
    skill_doc_path: str                 # 指向工作区 .human-agent/organs/<organ_id>/SKILL.md
    allowed_tools: list[str] = field(default_factory=list)  # 在 capability_profile 允许集内的子集
    runtime_backend: str = "langgraph"  # "langgraph" | "builtin_code" | "codex" | "claude_code" | "opencode"
    status: OrganLifecycleStatus = OrganLifecycleStatus.TRIAL
    pinned: bool = False                # 人工锁定，豁免衰减与自动淘汰
    weight: float = 0.62                # 专员综合信用权重 [0.0, 1.0]
    success_streak: int = 0
    consecutive_failures: int = 0
    total_passed: int = 0
    total_failed: int = 0
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    last_used_at: str | None = None
    last_decay_night: str | None = None
    retired_at: str | None = None
    retired_reason: str | None = None


@dataclass(slots=True)
class SpecialistProposal:
    """大脑在决策或睡眠复盘时产出的结构化新建专员提议。"""
    topic_key: str
    display_name: str
    capability_profile: OrganCapabilityProfile
    trigger_cues: list[str]
    core_summary: str
    skill_markdown: str                 # 专员操作手册正文（将落盘为 SKILL.md）
    anchor_concept_id: str | None = None
    rationale: str = ""                 # 创建理由（仅入运行详情与日志）
```

### 4.2 扩展现有契约（全部带默认值，向后兼容）
- `BrainDecision`（[decision_models.py](file:///Users/machaojin/AIProject/human%20agent/human_agent/contracts/decision_models.py)）：
  - 新增 `spawn_specialist: SpecialistProposal | None = None`（仅当大脑判定现有专员存在能力缺口时填写，配合 `ActionType.DISPATCH_ORGAN` 使用，程序创建该专员后立即派单试跑）。
- `OrganTicket`（[decision_models.py](file:///Users/machaojin/AIProject/human%20agent/human_agent/contracts/decision_models.py)）：
  - 新增 `followup_round: int = 0`、`max_followup_rounds: int = 2`、`previous_attempt_summary: str = ""`、`root_task_id: str | None = None`，用于串联大脑对同一专员的多轮追派上下文。
- `OrganResult`（[decision_models.py](file:///Users/machaojin/AIProject/human%20agent/human_agent/contracts/decision_models.py)）：
  - 保留 `one_line_summary`，可选扩展 `structured_findings: str = ""`（受控上限 ≤ 800 字的关键结论，专供大脑验收总结，仍严禁塞入原始工具日志）。
- 新增 `BrainReviewAction` & `BrainReviewDecision`（`contracts/decision_models.py`）：
  ```python
  class BrainReviewAction(str, Enum):
      DELIVER = "deliver"                         # 验收通过，由大脑总结后回复用户
      FOLLOWUP_SAME_ORGAN = "followup_same_organ" # 未解决，大脑继续向同一专员发指令续做
      HANDOFF_OTHER_ORGAN = "handoff_other_organ" # 转派给其他专员（或新生成的试用专员）接力
      ASK_USER = "ask_user"                       # 需用户补充材料或确认，由大脑发问

  @dataclass(slots=True)
  class BrainReviewDecision:
      action: BrainReviewAction
      user_reply: str = ""                        # DELIVER / ASK_USER 时由大脑面向用户生成的最终总结或追问
      followup_instruction: str | None = None     # FOLLOWUP / HANDOFF 时发给专员的新一轮具体指令
      target_organ: str | None = None             # HANDOFF 时的目标专员 ID
      gap_reason: str = ""                        # 未解决原因（仅入运行详情与任务步骤）
      spawn_specialist: SpecialistProposal | None = None
  ```
- `DesktopSnapshot`（[decision_models.py](file:///Users/machaojin/AIProject/human%20agent/human_agent/contracts/decision_models.py)）：
  - `available_organs` 仅暴露 `status in {TRIAL, ACTIVE}` 的专员，并附带 `status` 与 `origin` 轻量字段；`DORMANT` 与 `RETIRED` 专员不占用大脑桌面上下文。
- `SleepReport`（[graph_models.py](file:///Users/machaojin/AIProject/human%20agent/human_agent/contracts/graph_models.py)）：
  - 新增 `organ_lifecycle_changes: list[str] = field(default_factory=list)`，记录本晚晋升、休眠、淘汰、合并的动态专员清单。

### 4.3 新增存储端口：`human_agent/ports/dynamic_organ_store.py`

```python
@runtime_checkable
class DynamicOrganStore(Protocol):
    def get_spec(self, organ_id: str) -> DynamicOrganSpec | None: ...
    def list_specs(self, *, statuses: set[OrganLifecycleStatus] | None = None) -> list[DynamicOrganSpec]: ...
    def upsert_spec(self, spec: DynamicOrganSpec) -> None: ...
    def find_by_topic_key(self, topic_key: str, *, include_retired: bool = False) -> list[DynamicOrganSpec]: ...
    def read_skill_md(self, spec: DynamicOrganSpec) -> str: ...
    def write_skill_md(self, organ_id: str, content: str) -> str: ...
```

---

## 5. 专员可塑性公式与生命周期状态机

### 5.1 四态生命周期流转

```mermaid
stateDiagram-v2
    [*] --> TRIAL: 大脑自生 (weight=0.62)
    [*] --> ACTIVE: 用户手动添加 (weight=0.78, 可选 pinned)

    TRIAL --> ACTIVE: 客观验收连胜 >= 2\n且 passed/(passed+failed) > 0.6
    TRIAL --> RETIRED: 连续失败 >= 2\n或 weight <= 0.16\n或触发脊髓严重违规\n或夜间衰减 weight < 0.48

    ACTIVE --> DORMANT: 非内置且非 pinned\n连续 14 天未激活后夜间衰减\nweight < 0.45
    ACTIVE --> RETIRED: 连续失败且 weight <= 0.16\n或被同 topic_key 胜者合并\n或用户手动淘汰

    DORMANT --> ACTIVE: 用户手动复活 / 显式点名复用\n(重置 weight=0.65)
    DORMANT --> RETIRED: 休眠满 30 天未唤醒\n(夜间自动归档)

    RETIRED --> ACTIVE: 仅允许用户手动恢复
```

### 5.2 数学公式（复用 `SynapticPlasticity` & `SleepConsolidator` 并做专员级微调）

#### 1. 在线客观结果更新（`OrganPlasticityEngine.apply_organ_outcome`）
- **客观裁判来源**（复用 [organ_evidence.py](file:///Users/machaojin/AIProject/human%20agent/human_agent/core/plasticity/organ_evidence.py) 思路）：
  - 写任务（`ENGINEERING_SANDBOX` / `CLI_DELEGATE`）：`exit_code == 0` 且 `verification_passed is not False` 且 `merge_approved is not False` → `success = True`；用户拒绝合并或测试失败 → `success = False`。
  - 只读任务（`RESEARCH_READONLY` / `WORKSPACE_INSPECT`）：`result.success == True` 且 `needs_input == False` 且无用户后续显式纠正 → `success = True`；若执行报错或用户明确打回 → `success = False`。
- **LTP 增强（`success == True`）**：
  - 一次性跑通（`followup_round == 0`）：$$w' = \min(1.0,\ w + 0.08)$$
  - 经大脑追派后最终解决（`followup_round > 0`）：$$w' = \min(1.0,\ w + 0.04)$$（折减加分，区分“一次跑通”与“经大脑纠偏后才跑通”的专员质量）
  `success_streak += 1`，`consecutive_failures = 0`，`total_passed += 1`。
  - **晋升条件**：若当前为 `TRIAL`，且 `success_streak >= 2` 且 $\frac{\text{total\_passed}}{\text{total\_passed} + \text{total\_failed}} > 0.6$，状态晋升为 `ACTIVE`，关联的概念→专员突触同步转正为 `SynapseStatus.ACTIVE`。
- **LTD 惩罚（`success == False`）**：
  $$w' = \max(0.0,\ w - 0.25)$$
  `success_streak = 0`，`consecutive_failures += 1`，`total_failed += 1`。
  - **防首错误杀（与普通习惯的差异）**：`TRIAL` 专员创建成本高于单条习惯，第 1 次普通失败降权至 `0.37` 允许再试一次；若 `consecutive_failures >= 2` 或 `w' <= 0.16` 或 `spinal_violation == True` → 立即淘汰为 `RETIRED`，并把 `Neuron.retired_at` 与对应突触 `valid_until` 置为当前时间。
  - **内置与锁定保护**：`origin == BUILTIN` 或 `pinned == True` 的专员权重下限钳位在 `0.25`，**绝不自动进入 `DORMANT` 或 `RETIRED`**。

#### 2. 冷启动探索补偿（防马太效应）
新创建的 `TRIAL` 专员权重为 `0.62`，在 [spreader.py](file:///Users/machaojin/AIProject/human%20agent/human_agent/core/activation/spreader.py) 扩散激活中可能竞争不过权重 `0.95` 的老牌通用专员。在计算候选专员激活能量时，对 `TRIAL` 专员附加有衰减上限的探索项（类 UCB）：
$$E_{\text{eff}}(o) = \min\left(1.25,\ E_{\text{graph}}(o) + \mathbb{I}[o.\text{status} = \text{TRIAL}] \cdot \frac{0.15}{1 + o.\text{total\_runs}}\right)$$
- 仅在该专员已被树突命中（$E_{\text{graph}}(o) \ge 0.35$）时生效，绝不会在无关话题乱冒头；
- 跑过 2–3 次后补偿项自然衰减至 `< 0.04`，完全交由真实战绩权重决定胜负。

#### 3. 夜间睡眠整理（扩展 `SleepConsolidator`）
在 [worker.py](file:///Users/machaojin/AIProject/human%20agent/human_agent/adapters/sleep/consolidator/worker.py) 的 `_run_structural_hygiene` 中追加三步确定性整理（按 `last_decay_night` 保证同夜重启幂等）：

1. **分级时间衰减**：
   - **`TRIAL` 且 `success_streak == 0`**（跳过当晚新建）：
     $$w' = w \times 0.85$$
     若 $w' < 0.48$ → 淘汰为 `RETIRED`（约 2 晚闲置自动清理）。
   - **`ACTIVE` 且 `origin != BUILTIN` 且 `not pinned`**：
     若距 `last_used_at` 超过 **14 天**，每晚温和衰减：
     $$w' = w \times 0.95$$
     若 $w' < 0.45$ → 降级为 **`DORMANT`（休眠）**，暂停自动路由但保留完整 `SKILL.md` 与战绩，避免误杀低频周期性专员（如月度报表、季度审计）。
   - **`DORMANT`**：休眠满 **30 天**未被手动唤醒 → 归档为 `RETIRED`。
2. **同类动态专员去重合并**：
   - 按 `topic_key` 分组（且支持 `trigger_cues` Jaccard 相似度 `>= 0.6` 的跨 `topic_key` 候选检测）。
   - 排序优先级：`(pinned, status == ACTIVE, weight, total_passed, last_used_at)`；胜者吸收败者的去重 `trigger_cues`，败者置为 `RETIRED`（`retired_reason="merged_into:<winner_id>"`），防止专员库膨胀。
3. **夜间复盘萌芽（可选，Phase 3）**：
   - `SleepConsolidator` 的 LLM 复盘除产出 `habits` 外，若发现白天日志中某类重复任务反复使用通用专员且多次踩坑/被纠正，可产出至多 1 条 `SpecialistProposal`，经配额与权限校验后以 `TRIAL` 写入，供次日试跑。

---

## 6. 双入口创建流程与防滥用闸门

### 6.1 手动添加（`manual`）
1. **看板入口**：用户填写名称、一句话定位、触发词、能力模板（只读检索 / 工作区排查 / 沙箱工程）、`SKILL.md` 正文、是否锁定（默认勾选 `pinned=True`）。
2. **对话入口**：用户说“帮我建一个专门做前端无障碍检查的专员，重点查 ARIA 和键盘焦点”，大脑识别意图后调用 `DynamicOrganManager.create_manual_organ(...)`，直接以 `ACTIVE`（初始权重 `0.78`）写入并回复确认。
3. **随时可改**：修改 `SKILL.md` 或触发词立即生效；支持一键切换 `pinned`、手动降级/淘汰、从「已淘汰/休眠」列表一键复活。

### 6.2 大脑按场景自动生成（`brain_generated`）
为了防止大脑“动不动就造新专员”，设置严格的 **Retrieve-First + 三道程序闸门**：

1. **触发前提（缺口检测）**：
   - `SpreadingActivator` 扩散激活后，没有已激活的 `ACTIVE/TRIAL` 垂直专员满足能量 `>= 0.45`（排除通用兜底的 `organ_code_hands` / `organ_search_eyes`）；
   - 当前请求不是简单寒暄或单步问答，确实需要多步专业执行流程。
2. **配额与冷却硬限制（纯程序校验）**：
   - 全局同时活跃的 `TRIAL` 动态专员上限：`MAX_TRIAL_ORGANS = 5`；
   - 全局动态专员总上限（`TRIAL + ACTIVE`）：`MAX_LIVE_DYNAMIC_ORGANS = 20`；
   - 同 `topic_key` 冷却期：若相同 `topic_key` 的专员在过去 24 小时内刚被淘汰，禁止立刻重复生成（防止死循环再生）。
3. **权限收敛校验（纯程序校验）**：
   - 大脑自生专员**禁止**使用 `CLI_DELEGATE`（除非配置显式开启）；
   - 仅允许 `RESEARCH_READONLY`、`WORKSPACE_INSPECT`、`ENGINEERING_SANDBOX` 三种安全模板；
   - `skill_markdown` 做长度上限校验（如 `<= 8000` 字符）并注入不可覆写的底层安全声明（写操作必须经 worktree 与合并审批，高危命令由 `SpinalGuard` 硬拦截）。
4. **冷启动执行模式（可配置开关）**：
   - 默认 `HUMAN_AGENT_AUTO_SPAWN_ORGAN=auto`：通过上述三道程序闸门后，静默创建为 `TRIAL` 专员并直接派单试跑（涉及写操作仍走合并前人工审批）；
   - 若用户设置 `HUMAN_AGENT_AUTO_SPAWN_ORGAN=confirm`：创建前弹出一次审批卡确认后再实例化。

---

## 7. 大脑统一验收、总结交付与多轮追派闭环

> 解决现有 [brain_loop.py](file:///Users/machaojin/AIProject/human%20agent/human_agent/core/supervisor/brain_loop.py) 中 `_on_organ_result` 直接把 `result.one_line_summary` 作为助手回复发出、跳过大脑总结与二次纠偏的问题。

### 7.1 完整交互时序

```mermaid
sequenceDiagram
    participant U as 用户
    participant B as 大脑 SupervisorBrain
    participant O as 专员 (内置 / 动态 / CLI)
    participant G as SpinalGuard 审批闸门

    U->>B: 提出任务需求
    B->>O: 下发 OrganTicket (round=0)
    O-->>U: (仅经 NerveBus 实时展示步骤进度，不发最终回复)
    opt 涉及高危动作或代码合并
        O->>G: 挂起审批
        G-->>O: 用户批准 / 拒绝
    end
    O-->>B: 回传极简结构化回执 OrganReportPacket (结论 + 客观状态 + 产物路径，绝不传原始日志)

    B->>B: review_organ_result (对照用户目标 + 客观证据)
    alt 裁决 = FOLLOWUP_SAME_ORGAN (未解决且 round < max_followup_rounds)
        B->>O: 发送补充指令 (round+1，复用 cli_session_id / worktree / 上轮摘要)
        O-->>B: 回传新一轮结构化回执
        B->>B: 再次审阅
    else 裁决 = HANDOFF_OTHER_ORGAN
        B->>O: 打包 HandoffPacket 转派更合适的专员
    else 裁决 = DELIVER 或 ASK_USER (或达到轮次上限 / 审批被拒)
        B->>U: 大脑统一总结结论、产物或缺失材料并正式交付
    end
```

### 7.2 为什么依然符合“手脚不进脑”
- 大脑审阅输入（`OrganReportPacket`）严格限制为轻量结构化摘要：
  - `user_request` + `current_goal`（用户原始诉求）
  - `organ_id` / `organ_name` / `followup_round`
  - `one_line_summary` + `structured_findings`（硬截断 `<= 800` 字符）
  - 客观状态字段：`success`、`exit_code`、`verification_passed`、`merge_approved`、`changed_files`、`artifact_paths`、`needs_input`
- 几千行终端输出、工具调用轨迹与完整 diff 仍保留在 `detail_file_path` 磁盘文件中，**绝不注入大脑上下文**。

### 7.3 续做上下文传递（同一专员继续对话）
当大脑裁决 `FOLLOWUP_SAME_ORGAN` 时，程序构造新一轮 `OrganTicket`：
- `root_task_id` 沿用首轮任务 ID（看板将多轮执行归拢在同一张任务卡片的时间线里，展示“大脑复核 → 追加指令（第 2 轮）”，不刷出多张碎片卡片）；
- `followup_round = prev_ticket.followup_round + 1`；
- **CLI 专员**：自动透传上一轮的 `cli_session_id` 与 `worktree`，直接调用 CLI 的 `resume` 能力继续对话与修改；
- **内置/动态 LangGraph 专员**：将 `previous_attempt_summary`（上轮结论 + 产物路径 + 大脑指出的具体缺口）与已有 `worktree` 注入新一轮 `context_pack`，让专员在原工作树基础上接着修，无需从零重来。

### 7.4 防死循环与程序硬规则（不过大脑直接短路）
1. **最大追派轮次上限**：默认 `max_followup_rounds = 2`（最多初派 1 轮 + 追派 2 轮 = 共 3 轮）。一旦 `followup_round >= max_followup_rounds`，程序直接屏蔽 `FOLLOWUP` / `HANDOFF` 选项，只允许大脑做 `DELIVER` 或 `ASK_USER` 总结汇报。
2. **用户拒绝审批直接短路**：若 `result.merge_approved is False` 或 `result.baseline_approved is False`，表明用户已明确叫停，程序禁止自动追派，交由大脑简明确认已中止即可。
3. **缺材料直接透传给大脑发问**：若 `result.needs_input == True`，直接进入大脑审阅生成清晰的追问话术给用户（同时缓存 `pending_cli_topics` 供用户补充材料后无缝续做）。
4. **同错熔断**：若连续两轮返回相同非零 `exit_code` 且报错摘要指纹一致，程序强制熔断终止追派，交由大脑总结卡点并上报用户（红灯）。
5. **免打扰与三级滤网兼容**：大脑最终总结的回复继续走现有 `SignalLamp`（红/黄/绿）与 `_focus_dnd_mode` 延迟汇报规则，不破坏现有消息时序。

---

## 8. 执行适配、热注册与存储落地

### 7.1 `DynamicOrganAdapter`（`human_agent/organs/dynamic/`）
实现现有 `OrganPlugin` 协议（[organ_plugin.py](file:///Users/machaojin/AIProject/human%20agent/human_agent/ports/organ_plugin.py)），核心特点：
- **每次 `execute(ticket)` 实时读取 `SKILL.md`**，因此用户编辑手册后无需重启立即生效。
- **按 `capability_profile` 路由到已有躯体**：
  - `RESEARCH_READONLY` / `WORKSPACE_INSPECT` → 复用 `LangGraphSubAgentRuntime`（`toolset_kind="research"` 或只读工具白名单，`read_only=True`）；
  - `ENGINEERING_SANDBOX` → 复用 `BuiltinCodeRuntime`（自动享受到 `WorktreeManager` + 沙箱 + 客观验证命令 + `SpinalGuard` 合并前人工审批）；
  - `CLI_DELEGATE` → 复用对应的 `CliSubAgentRuntime`（Codex / Claude Code / OpenCode），将 `SKILL.md` 作为角色指导注入工单。
- **热注册协同**：在 `SupervisorBrain` 新增 `unregister_organ(organ_id)` 与 `refresh_dynamic_organs()`，配合 `CerebellumOrchestrator` 的可用器官集合同步更新，保证 `ACTIVE` 动态专员也能无缝参与小脑串行/并行 DAG 编排。

### 7.2 SQLite 表结构与文件布局
在 `brain.db` 中新增幂等表 `dynamic_organs`（`CREATE TABLE IF NOT EXISTS`）：

```sql
CREATE TABLE IF NOT EXISTS dynamic_organs (
    organ_id TEXT PRIMARY KEY,
    topic_key TEXT NOT NULL,
    display_name TEXT NOT NULL,
    origin TEXT NOT NULL,
    capability_profile TEXT NOT NULL,
    trigger_cues_json TEXT NOT NULL,
    core_summary TEXT NOT NULL,
    skill_doc_path TEXT NOT NULL,
    allowed_tools_json TEXT NOT NULL,
    runtime_backend TEXT NOT NULL,
    status TEXT NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0,
    weight REAL NOT NULL,
    success_streak INTEGER NOT NULL DEFAULT 0,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    total_passed INTEGER NOT NULL DEFAULT 0,
    total_failed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_used_at TEXT,
    last_decay_night TEXT,
    retired_at TEXT,
    retired_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_dynamic_organs_status ON dynamic_organs(status);
CREATE INDEX IF NOT EXISTS idx_dynamic_organs_topic ON dynamic_organs(topic_key);
```

- **图谱联动**：创建动态专员时，同步在 `neurons` 表写入对应 `NeuronType.ORGAN` 节点（`neuron_id = organ_id`），在 `synapses` 表写入 `anchor_concept → organ_id` 突触；淘汰时同步更新 `neurons.retired_at` 并使关联突触 `status = EXPIRED`。
- **`SKILL.md` 存储路径**：
  - 工作区模式：`<workspace>/.human-agent/organs/<organ_id>/SKILL.md`（纳入 `worktrees` 的 `managed_paths` 保护，防止专员在沙箱内篡改自身或其他专员的 `SKILL.md`）。
  - 桌面端模式：`<desktop_paths.root>/organs/<organ_id>/SKILL.md`（遵循桌面版私有目录与防符号链接约束）。

---

## 9. Dashboard API 与前端交互

在 [server.py](file:///Users/machaojin/AIProject/human%20agent/human_agent/dashboard/api/server.py) 扩展如下 REST 接口（沿用现有鉴权与错误格式）：

| 接口 | 方法 | 用途 |
| :--- | :--- | :--- |
| `/api/organs` | `GET` | 列出所有内置与动态专员（含 `origin`、`status`、`weight`、`passed/failed`、`pinned`） |
| `/api/organs` | `POST` | 手动创建动态专员（校验字段、落盘 `SKILL.md`、热注册并入图） |
| `/api/organs/<organ_id>` | `PATCH` | 更新名称、触发词、定位、`SKILL.md`、`pinned` 状态 |
| `/api/organs/<organ_id>/lifecycle` | `POST` | 人工干预状态：`promote`（转正）/ `retire`（淘汰）/ `revive`（从休眠或淘汰复活） |
| `/api/organs/<organ_id>/skill` | `GET` | 读取对应 `SKILL.md` 完整内容供前端编辑器展示 |

**UI 呈现原则**：
- 主聊天流保持简洁：大脑自动生成专员并执行时，只在任务卡片顶部展示轻量标签（如 `试用专员 · SQL 调优专员`），不输出公式和权重噪音。
- 「专员管理」面板分栏展示：**内置手脚** / **正式专员 (`ACTIVE`)** / **试用中 (`TRIAL`)** / **休眠与已淘汰 (`DORMANT/RETIRED`)**，提供「+ 新建专员」弹窗与 `SKILL.md` 在线编辑。

---

## 10. 失败行为与兜底策略（Fail-Safe）

| 异常场景 | 确定性处理行为 |
| :--- | :--- |
| 大脑输出的 `SpecialistProposal` 字段缺失、越权或配额已满 | 程序静默拒绝本次生成，记录事件到运行详情，自动回退到最匹配的内置专员执行原任务，不阻塞用户。 |
| 大脑验收总结 LLM 调用超时或解析失败 | 自动回退为直接发送 `result.one_line_summary` 并记录告警，绝不丢消息或让任务永久挂起。 |
| 专员多轮追派仍无法解决或连续报同一错误 | 触发 `max_followup_rounds` 或同错熔断，停止追派，由大脑如实总结已完成部分、失败原因与日志路径交付用户。 |
| 动态专员的 `SKILL.md` 被外部误删或损坏 | 执行前检测文件缺失，降级使用 `core_summary` 作为兜底指令并在运行详情亮黄灯提示修复。 |
| 试用专员在写任务中测试失败或被用户拒绝合并 | 绝不合并主分支；触发 LTD 扣分（`-0.25`），连错 2 次或触发脊髓违规立即淘汰，不影响主工作区。 |
| 同夜睡眠调度重复触发 / 进程重启 | 依据 `dynamic_organs.last_decay_night` 与 `synapses.last_decay_night` 幂等跳过，不发生二次衰减。 |
| 旧版 `brain.db` 启动升级 | 幂等建表，零历史数据损失；现有内置专员和习惯图谱行为保持 100% 兼容。 |

---

## 11. 分期落地与验收计划

| 阶段 | 核心交付 | 验收标准（单测 + 真实环境复验） |
| :--- | :--- | :--- |
| **Phase 1：声明式动态专员、手动管理与大脑统一验收** | `contracts/dynamic_organ_models.py`、`ports/dynamic_organ_store.py`、`SQLiteDynamicOrganStore`、`DynamicOrganAdapter`、热注册与 `/api/organs` 接口；**改造 `_on_organ_result` 接入 `review_organ_result`（大脑总结交付 + 追派续做 + 轮次熔断）** | ① 跑通全量单测 + AST 架构门禁；② 用旧 `brain.db` 启动无报错；③ 手动创建只读/沙箱专员并验证热生效与合并审批；④ 验证专员结束后由大脑总结交付，且未解决时大脑可复用会话/工作树追派同一专员续做并在达上限后熔断汇报。 |
| **Phase 2：大脑按场景自生 + 可塑性晋升/淘汰** | `OrganPlasticityEngine`、`BrainDecision.spawn_specialist`、缺口检测与三道程序闸门、`SpreadingActivator` 冷启动探索加权 | ① 单测覆盖：一次通过 `+0.08`、追派后通过 `+0.04`、连胜晋升 `ACTIVE`、首错容错、二错淘汰、脊髓违规秒淘汰、配额上限回退、内置/`pinned` 豁免；② 临时工作区接真实模型复验：给出垂直场景任务，验证大脑自动生成 `TRIAL` 专员试跑、连续客观通过后自动晋升。 |
| **Phase 3：夜间睡眠演进与看板 UI** | `SleepConsolidator` 扩展（分级衰减、休眠归档、同 `topic_key` 合并、可选夜间复盘萌芽）+ Web 看板专员管理页与多轮追派时间线 | ① 单测覆盖同夜重启幂等、14 天活跃休眠、30 天休眠归档、同类合并；② 启动真实端口验证看板创建、编辑 `SKILL.md`、一键转正/锁定/淘汰/复活、多轮追派进度展示及页面刷新持久化。 |

---

**统一基础验证命令**：
```bash
env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v
```
