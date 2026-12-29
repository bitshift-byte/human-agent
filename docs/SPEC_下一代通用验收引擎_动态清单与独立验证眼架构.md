# SPEC：下一代通用验收引擎（动态清单与独立只读验证眼架构）

- **状态**：设计方案（待评审确认后实施）
- **日期**：2026-12-29
- **关联参考**：
  - 《[Human Agent 类脑设计图解 2.0（神经元大脑与躯体版）.pdf](design/Human%20Agent%20类脑设计图解%202.0（神经元大脑与躯体版）.pdf)》第 1–5 页
  - 既有架构笔记：[2026-12-05-neural-supervisor-package-architecture.md](../.agents/notes/implemented/architecture/2026-12-05-neural-supervisor-package-architecture.md)
  - 通用评测报告：[general_agent_suite_latest.json](../data/logs/eval/general_agent_suite_latest.json)

> **表述说明**：本文严格区分「**设计目标**」「**现有代码行为**」「**拟议改造**」与「**实测验证计划**」。在方案评审通过前，不改动任何生产代码。

---

## 一、背景与问题诊断（基于当前代码审计）

### 1.1 现状量化

截至 2026-12-29，`human_agent/core/acceptance/` 已膨胀至 **13 个模块、2,657 行**，同时并存**三套彼此重叠的验收机制**，并与 `core/cognition/delivery.py`（787 行）、`core/goals/evidence.py`（516 行）及 `core/orchestration/cerebellum.py`（878 行）紧耦合：

| 模块 | 行数 | 当前职责 | 问题诊断 |
| --- | ---: | --- | --- |
| `bundle.py` | 277 | `check`、`test_evidence`、`empty_test_run`、`diagram_checks`、`order_checks` | 通用测试证据与特定领域（Mermaid/订单表）混放 |
| `checks.py` | 298 | 评估 `spec` 规则、原文数字子集校验、代码校验 | 把“原样摘录”的窄假设套到所有含数字任务 |
| `requirements.py` | 239 | 用中文关键词正则猜题型并编译 `spec` + `compile_contract_from_text` | 关键词规则越堆越满，误触发不可控 |
| `delivery_rules.py` | 237 | 时序图、阶段区间、订单表等交付规则 | 典型为特定评测题定制的硬编码逻辑 |
| `documents.py` | 244 | 研究报告/技术文档（样本量、因果词、接口路径） | 领域耦合，日常任务极少匹配且维护成本高 |
| `metrics.py` | 219 | 环比/同比指标计算与校验 | 硬编码特定报表领域 |
| `records.py` | 276 | `销售额/结存量` 记录核对与行引用 | 硬编码特定财务/销售样本 |
| `sheets.py` | 156 | 电子表格工作表/主键/公式硬规则 | 偏离通用验证原语 |
| `citations.py` | 190 | 行号引用提取与重定位 | 与具体引用格式强绑定 |
| `rehearsal.py` | 105 | 旧式失败重演与单元筛选 | 绑定旧 `spec` 结构 |
| `regression.py` | 95 | 缺陷复验检查 | 属于通用代码验证，应保留进 L1 |
| `packs.py` | 284 | `VerificationContract` + `DomainVerifierPack` 注册引擎 | **方向正确**，但尚未成为唯一主入口 |
| `__init__.py` | 37 | 对外导出门面 | 导出符号过于繁杂 |

### 1.2 典型失效案例复盘（`dabstep_csv_settlement`）

在 2026-12-28 实跑的 8 维度通用基准评测中（[general_agent_suite_latest.json](../data/logs/eval/general_agent_suite_latest.json)）：
- 专员生成的 `data/artifacts/settlement_report.md` 四项业务核算数值**全部精确**：
  - `East = 2846.00`、`West = 2765.50`、`North = 1579.00`、`total = 7190.50`、`top = East`。
- 但最终聊天回复被验收层拦截为：
  > `未完成验收。逐行核对所引原文中的数字、数量级及单位。`
- **根因**：`requirements.py:180-181` 只要在请求中命中 `r"数字|数值|金额|预算|人数"`，就自动追加 `required.append("number")`；随后 `checks.py:100-108` 强制要求 `set(actual_numbers) <= set(source_numbers)`。规则本意是防止“原样摘录合同”时编造数字，却误杀了**按业务公式二次计算和聚合**的正常结果。

### 1.3 四项结构性根因

1. **规则膨胀不可收敛**：只要靠正则关键词猜测任务类型与内容标准，每遇到新业务域就必须再加规则，永无止境，且误杀率随任务多样性指数级上升。
2. **职责边界混淆**：与业务无关的“物理/执行客观底线”（文件落盘、SHA-256、Git 范围、测试退出码）与“随任务变化的业务语义”（公式口径、报告完整性、逻辑一致性）混在同一层。
3. **缺少独立只读验证眼**：当前单文件 `file` 交付没有独立的、带只读工具与沙箱重算能力的核验角色；纯文本复核无法真正读取磁盘、复算 CSV 或验证代码事实。
4. **缺少反过拒分级**：校验结果缺乏 `hard` / `soft` 严重度区分，无法区分“确凿客观错误”与“验证器自身不确定（`unknown`）”，导致合格交付被误拦。

---

## 二、前沿研究与工程共识（2025–2026）

本方案综合以下前沿研究主线，并严格对齐《Human Agent 类脑设计图解 2.0》：

1. **Anthropic — *Demystifying Evals for AI Agents*（2026.01）与 *Building Effective Agents***
   - **重结果不卡路径（Outcome over Path）**：验证最终产物与环境状态，不僵化绑定中间工具调用套路。
   - **瑞士奶酪分层（Swiss Cheese Model）**：组合确定性代码不变量（Code-Based Graders）+ 二值化清单（Rubric Checklist）+ 人类兜底，而非依赖单一层硬规则。
2. **Zhuge et al.（ICML 2025）*Agent-as-a-Judge*、You et al.（2026, arXiv:2601.05111）与 *Verify by Doing*（arXiv:2611.19067）**
   - 单次纯文本 LLM-as-a-Judge 存在冗长偏好（verbosity bias）与看不见真实磁盘/执行状态的盲区。
   - **最优通用裁判是带只读工具的独立验证眼（Tool-Using Agent-as-a-Judge）**：隔离上下文（避免运动员兼裁判），亲自读盘、对照原始材料、甚至在只读沙箱运行核验脚本重算结果，再按清单输出结构化裁决与证据。
3. **VERIMAP（Verification-Aware Planning）**
   - 验收标准应在规划/派单阶段作为**一等公民**随工单动态生成（2–5 条原子 `CriterionSpec`），而非事后用正则从自然语言里逆向猜。
4. **VerifierBench（2026.10）的两大工程警示**
   - **过拒（Over-Rejection）**：验证器携带隐含格式假设时会大量误杀合法答案，因此必须显式区分 `hard`（确凿反证）与 `soft / unknown`（软提示不阻断）。
   - **验证税（Verifier Tax）**：高成本验证不能无差别施加在所有请求上，必须依据任务风险与交付类型做**自适应分级路由**。

### 与《类脑设计图解 2.0》第 1–5 页的对齐

- **第 1–3 页（大脑轻决策，手脚独立干活）**：总管在派单时只顺手给出 2–5 条简洁 `acceptance_criteria`，不把繁琐日志和验算塞进总管上下文；验证眼作为独立的只读感官在沙箱内完成核验，只回传结构化回执。
- **第 4 页（记忆免疫铁律）**：突触权重、专员口碑与技能沉淀**绝不听执行者自夸**，只认客观现实结果（L1 物理/Git 事实 + L2 可执行退出码 / L3 独立验证眼附证据裁决）以及用户后续是否打回纠正。
- **第 5 页（神经反射弧）**：安全拦截（`spinal_violation`）、审批拒绝与运行故障走独立痛觉/黄灯分流，不混入业务验收失败。

---

## 三、目标架构总览（设计目标）

将 `core/acceptance/` 从「13 文件 / 2,657 行题型正则堆砌」收敛为 **4 个正交核心模块（目标总计 ≤ 700 行）**，构建**动态清单 + 三层分层验收 + 独立只读验证眼**管道：

```mermaid
flowchart TD
    U["用户请求"] --> B["总管 Supervisor (VERIMAP 派单)"]
    B -->|"工单 + 可选 AcceptanceCriteria (2-5条)"| A["执行专员 Actor (隔离执行)"]
    A --> P["统一验收管道 AcceptancePipeline"]

    subgraph Pipeline["三层正交验收管道"]
        L1["L1 · 通用客观底线 (invariants.py)"]
        L2["L2 · 显式契约与可执行验证 (contracts_engine.py)"]
        L3["L3 · 独立只读验证眼 (judge_protocol.py + VerifierAgentPort)"]
        L1 --> L2 --> L3
    end

    P --> L1
    L3 --> D{"反过拒裁决器"}
    D -->|"L1/L2硬失败"| FAIL["Hard Fail (如实返回具体缺口)"]
    D -->|"L3确凿反证 + hard + 首轮"| FIX["靶向自修 (携带 fix_hint, 最多1次)"]
    FIX --> A
    D -->|"全通过"| PASS["Pass (交付 + 允许记忆结算)"]
    D -->|"unknown / 超时 / soft"| SOFT["Soft Warning (保留交付 + 标注待核对)"]
```

### 3.1 独立验证眼执行时序（Tier 2 示例：`dabstep` 结算报告）

```mermaid
sequenceDiagram
    participant S as "总管 Supervisor"
    participant A as "代码专员 Actor"
    participant P as "AcceptancePipeline"
    participant J as "只读验证眼 VerifierAgent"
    participant M as "记忆/口碑结算"

    S->>A: "派单 + 动态清单(数值符合 settlement_rules.md)"
    A->>A: "读取 orders.csv 并生成 settlement_report.md"
    A-->>P: "返回 artifact_paths + 写入回执 SHA-256"
    P->>P: "L1: 检查落盘、非空、SHA-256、源文件未改"
    P->>P: "L2: 检查显式契约 (若有 verify_command / json_keys)"
    P->>J: "L3: 独立只读上下文 + CriterionSpec 清单"
    J->>J: "只读沙箱运行 Python 独立重算 orders.csv"
    J-->>P: "返回 ChecklistVerdict(status=passed, evidence=各地区重算核对一致)"
    P-->>S: "AcceptanceReceipt(tier=2, outcome=passed)"
    S->>M: "允许记入客观成功回执（用户打回仍可撤销）"
```

### 3.2 自适应三级验证路由（控制 Verifier Tax）

| 分级 | 触发条件 | 启用验收层 | 额外 LLM 成本 | 典型场景 |
| --- | --- | --- | --- | --- |
| **Tier 0 · 轻量** | 纯问答、只读检查（`expected_result == "inspect"`）且无显式契约 | 仅 L1 执行事实 + 总管原有回复 | **0 次** | 查行数、解释代码、日常问答 |
| **Tier 1 · 可执行确定性** | `code_change`、`tests`、`command`、或显式指定 `verify_command` | L1 物理/Git 底线 + L2 退出码/契约原语 | **0 次** | 修 Bug 跑单测、执行脚本 |
| **Tier 2 · 独立验证眼** | 实质文件交付（`file`）、数据分析/核算报告、多步编排、或总管给出 `judge` 条目 | L1 + L2（若有）+ **L3 独立只读验证眼** | **1 次轻量只读校验**（确凿错误时最多 1 次靶向自修） | CSV 结算报告、周报、跨文档方案 |

### 3.3 三层职责边界

- **Layer 1 · 通用客观底线（`invariants.py`，目标 ≤ 260 行）**
  - **绝对禁止**出现任何自然语言关键词猜测业务规则的代码。
  - 只检查跨所有任务成立的物理与执行事实：
    1. 异常终态分流：`spinal_violation`（安全拦截）、`approval_denied` / `merge_approved=False`（未获批）、`needs_input`（缺材料）、`runtime_failure`（执行故障）直接走各自语义终态，不套用“未完成验收”。
    2. 文件产物事实（`file`）：目标路径存在、非空、写入回读 SHA-256 与磁盘一致、输入材料未被篡改。
    3. 零业务假设语法检查：按扩展名做纯解析验证（`.json` 可 `json.loads`、`.csv` 可 `csv.reader`、`.py` 可 `ast.parse`）。
    4. 代码变更事实（`code_change`）：有效 `commit_sha`、非空 `changed_files`、未超出 `scope_paths`、隔离沙箱实跑测试退出码 `0` 且非空跑（复用 `test_evidence`、`empty_test_run`、`regression_checks`）。
- **Layer 2 · 可执行验证与显式契约（`contracts_engine.py`，目标 ≤ 220 行）**
  - 收敛现有 `packs.py` 的 `VerificationContract`、`AssertionRule` 与 `VerifierPackRegistry`。
  - 仅执行**显式声明**（来自用户、LongTermGoal、`SKILL.md` frontmatter、评测脚本或总管结构化 `schema` 字段）的验证原语：
    - `command_exit_zero`、`file_nonempty`、`line_count`、`regex_match`、`regex_forbid`、`json_keys`、`csv_schema`、`python_ast_symbols`、`numeric_tolerance`。
  - 领域包（`DomainVerifierPack`）改为**默认 0 自动挂载**，仅当 `SKILL.md` 或目标契约显式指定 `pack_id` 时加载。
- **Layer 3 · 独立只读验证眼（`judge_protocol.py` + `adapters/acceptance/judge_adapter.py`）**
  - `judge_protocol.py`（`core/acceptance/`，纯标准库，目标 ≤ 180 行）：定义 Tier 路由、Checklist Prompt 组装、`ChecklistVerdict` 解析与反过拒裁决逻辑。
  - `judge_adapter.py`（`adapters/acceptance/`，目标 ≤ 180 行）：实现 `VerifierAgentPort`，复用现有 `LangGraphSubAgentRuntime` + 只读沙箱，仅授予最小只读工具集：
    - `read_file_slice`
    - `list_workspace_dir`
    - `rg_search`
    - 只读 `run_workspace_command`（可用于独立重算 CSV / 验证数据一致性，禁止写工作区）
  - **独立上下文与成本预算**：验证眼不继承执行专员的推理过程（防止自我辩护），单次步数预算默认 `max_steps=8`、超时 `60s`（可通过 `HUMAN_AGENT_VERIFIER_*` 配置）。

---

## 四、核心数据契约与端口设计（拟议改造）

严格遵循 Ports & Adapters 单向依赖：`contracts/` 与 `ports/` 只放纯数据与协议，`core/acceptance/` 只依赖标准库 + `contracts/` + `ports/`，基础设施适配放 `adapters/acceptance/`，装配放 `bootstrap/`。

### 4.1 `human_agent/contracts/acceptance.py` 新增契约

保留现有 `SheetEvidence`、`AssertionRule`、`VerificationContract`（用于 L2 显式契约），新增三类标准契约：

```python
VerificationMode = Literal["invariant", "executable", "schema", "judge"]
CriterionSeverity = Literal["hard", "soft"]
VerdictStatus = Literal["passed", "failed", "unknown"]
AcceptanceLayer = Literal["facts", "contract", "semantic"]
AcceptanceTier = Literal[0, 1, 2]

@dataclass(frozen=True, slots=True)
class CriterionSpec:
    """One atomic, verifiable success criterion attached at dispatch time."""
    id: str
    description: str
    mode: VerificationMode = "judge"
    severity: CriterionSeverity = "hard"
    check_expr: str | None = None  # 可选：可执行命令 / JSON keys / 断言表达式

@dataclass(frozen=True, slots=True)
class CriterionVerdict:
    """Structured result for one criterion with mandatory evidence when failing."""
    criterion_id: str
    layer: AcceptanceLayer
    status: VerdictStatus
    severity: CriterionSeverity
    detail: str
    evidence: str = ""             # 行号、退出码、重算数值输出等可复核依据
    fix_hint: str = ""             # 仅 failed 时给出最小靶向修复提示

@dataclass(frozen=True, slots=True)
class AcceptanceReceipt:
    """Unified acceptance outcome compatible with legacy audit dicts."""
    root: str
    tier: AcceptanceTier
    outcome: VerdictStatus
    items: tuple[CriterionVerdict, ...]
    repair_count: int = 0
    corrected: bool = False
    manifest: tuple[dict[str, str], ...] = ()
    judge_tokens: int | None = None
    judge_duration_ms: int | None = None

    def to_audit_dict(self) -> dict[str, Any]:
        """Serialize with backward-compatible `checks` list for UI and SQLite."""
        checks = [
            {
                "key": item.criterion_id,
                "layer": item.layer,
                "status": item.status,
                "severity": item.severity,
                "detail": item.detail,
                **({"evidence": item.evidence} if item.evidence else {}),
                **({"fix_hint": item.fix_hint} if item.fix_hint else {}),
            }
            for item in self.items
        ]
        return {
            "root": self.root,
            "tier": self.tier,
            "outcome": self.outcome,
            "checks": checks,
            "repair_count": self.repair_count,
            "corrected": self.corrected,
            "manifest": list(self.manifest),
            "judge_tokens": self.judge_tokens,
            "judge_duration_ms": self.judge_duration_ms,
            "pipeline_version": 2,
        }
```

### 4.2 `human_agent/ports/acceptance.py` 端口演进

新增 `VerifierAgentPort`，将独立只读验证眼的模型/沙箱调用与核心调度逻辑彻底解耦：

```python
class VerifierAgentPort(Protocol):
    """Read-only tool-using judge that verifies AcceptanceCriteria with evidence."""

    async def evaluate_criteria(
        self,
        *,
        user_request: str,
        criteria: tuple[CriterionSpec, ...],
        artifact_paths: tuple[str, ...],
        source_paths: tuple[str, ...],
        result_summary: str,
        timeout_s: int = 60,
    ) -> tuple[tuple[CriterionVerdict, ...], int | None, int]:
        """Return (verdicts, total_tokens, duration_ms). Never raises on judge timeout."""
```

### 4.3 `prompt_codec.py` 派单契约扩展（VERIMAP）

在 `DispatchArgs` 与 `DispatchPlanArgs` 新增可选字段（不增加额外规划轮次）：

```python
class CriterionSpecArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=240)]
    mode: Literal["executable", "schema", "judge"] = "judge"
    severity: Literal["hard", "soft"] = "hard"
    check_expr: Annotated[str, StringConstraints(max_length=400)] | None = None
```

- 最多 5 条（`max_length=5`），默认为空 `[]`；
- 若总管未显式提供，Tier 2 路由器自动补入一条默认兜底清单：`("meets_request", "产物完整满足用户原始需求且事实/计算与输入材料一致", "judge", "hard")`；
- 总管只负责**提议清单**，严禁自己直接填写 `passed` 结论。

---

## 五、反过拒机制（Anti-Over-Rejection）与失败行为矩阵

吸取 VerifierBench 的核心教训，制定严格的裁决真值表，保证**既能抓住真错误，又绝不误杀合格结果**：

| 条件组合 | 管道最终 `outcome` | 是否触发靶向自修 | 聊天与任务卡行为 | 是否允许记入学习正分 |
| --- | --- | --- | --- | --- |
| `spinal_violation` / 拒批 / `needs_input` / `runtime_failure` | 走独立终态（不进验收失败） | 否 | 显示「安全规则已拦截」/「未获批准」/ 缺材料追问 | **否** |
| **L1** 任一底线失败（缺文件、哈希不符、越界、语法错、测试非 0） | `failed` | 若为测试/语法错可按原有策略修 1 次 | 如实提示具体客观缺口 | **否** |
| **L2** 显式契约 `required=True` 失败 | `failed` | 最多 1 次（带具体断言详情） | 展示哪条契约未满足及期望值 | **否** |
| **L3** `failed` + `severity=="hard"` + **`evidence` 非空** | `failed` | **最多 1 次**（带 `fix_hint` 与 `evidence`） | 若复验通过标「纠错后通过」；仍失败则保留产物并展示具体反证 | 仅复验通过后允许 |
| **L3** `failed` 但 **`evidence` 为空**（无依据口头判错） | 自动降级为 `unknown` | 否 | 正常交付产物，附软提示「待人工复核」 | **否**（保持中性） |
| **L3** `unknown` / `severity=="soft"` / 验证眼超时或网关异常 | `unknown`（**不阻断已过 L1 的交付**） | 否 | 正常交付产物，并标注「验证未完全确认，请复核」 | **否**（保持中性） |
| L1 全绿 + L2（若有）全绿 + L3 全 `passed`（Tier 2） | `passed` | 否 | 正常交付，回执展示三层证据 | **是**（仍受用户打回否决） |

> **关键防死锁约束**：若 L3 验证眼连续两次超时、不可用或输出无法解析为合法 JSON，统一降级为 `unknown` 并交付已通过 L1 客观底线的产物，**绝不卡死主流程**，也绝不把无证据猜测伪装成 `failed`。

---

## 六、记忆免疫铁律与学习权重接口（对接 PDF 第 4 页）

为了防止“改掉硬编码正则后，系统靠模型互相吹捧把幻觉写进长期记忆”，学习结算严格遵循：

1. **允许加突触权重 / 专员口碑 / 经验沉淀的唯一条件**：
   - `code_change`：L1 全通过 + L2 隔离测试 `exit_code == 0` + 审批合并；
   - 通用 `file` / 数据核算：L1 全通过 +（L2 显式契约通过 **或** L3 独立只读验证眼**附非空证据** `passed`）+ 用户后续未打回纠正；
   - `Tier 0` 普通问答 / `inspect`：不产生客观学习正分（维持现有保守边界）。
2. **用户纠正拥有最高否决权**：用户后续提出纠正或打回时，无论 L1/L2/L3 曾给出什么结果，立即撤销该次信用分并记录教训。
3. **验证眼自身校准**：记录 `judge_tokens`、`judge_duration_ms` 与“验证眼判 `passed` 但被用户打回”的比例，后续可在离线评测脚本中统计误放率（False Positive）与误拦率（False Negative）。

---

## 七、代码清退清单、模块映射与门禁合规

### 7.1 `human_agent/core/acceptance/` 前后对照（2,657 行 → ~700 行）

| 现有文件 | 重构动作 | 新位置 | 行数预算 |
| --- | --- | --- | ---: |
| `bundle.py`（通用部分）、`checks.py`（`_code_checks`）、`regression.py` | 提炼纯客观底线 | `invariants.py` | ≤ 260 |
| `packs.py`、`requirements.py`（仅保留 `compile_contract_from_text`） | 统一显式契约与插件注册表 | `contracts_engine.py` | ≤ 220 |
| （新增） | Tier 路由、Checklist 协议、反过拒解析 | `judge_protocol.py` | ≤ 180 |
| （新增） | 统一管道 `AcceptancePipeline` | `pipeline.py` | ≤ 160 |
| `documents.py`、`metrics.py`、`records.py`、`sheets.py`、`citations.py`、`delivery_rules.py`、`rehearsal.py` | **彻底移除**（不再维护题型正则） | — | 0 |
| `requirements.py`（关键词启发式）、`bundle.py`（`order_checks`/`diagram_checks`） | **彻底移除** | — | 0 |

### 7.2 受影响的生产模块与边界约束

| 模块 | 改动内容 | 门禁约束 |
| --- | --- | --- |
| `contracts/acceptance.py` | 新增 `CriterionSpec` / `CriterionVerdict` / `AcceptanceReceipt` | 纯数据，零外部依赖 |
| `ports/acceptance.py` | 新增 `VerifierAgentPort`，收敛 `AcceptancePort` | 仅依赖 `contracts/` |
| `adapters/acceptance/judge_adapter.py`（新增） | 实现 `VerifierAgentPort`，复用 `LangGraphSubAgentRuntime` + 只读工具 | 禁止写工具、限时限步 |
| `adapters/acceptance/verifier.py` | 精简为 L1 文件/哈希/语法核验适配器（去除 `spreadsheets.py` / `diagrams.py` 硬依赖） | 保持工作区边界校验 |
| `adapters/llm/openai_compat/prompt_codec.py` | `DispatchArgs` / `DispatchPlanArgs` 增加可选 `acceptance_criteria` | 兼容模型不填该字段 |
| `core/cognition/delivery.py` | `_review()` 切换到 `AcceptancePipeline`；不新增 `core/cognition/` 文件 | **严守 19 文件冻结门禁** |
| `core/goals/{evidence,methods,advisory}.py` | 移除对旧 `repair_field` / `citation_*` / `order_checks` 的直接调用，改为消费 `AcceptanceReceipt` | 仅走 `core.acceptance` 正门 |
| `core/orchestration/cerebellum.py` | `document_plan` 末尾复核统一委托给 L3 `judge_protocol`，消除两套复核并存 | **严守 ≤ 900 行预算** |
| `core/cognition/{global_growth,learning}.py` | 按第 6 节免疫铁律消费 `AcceptanceReceipt` 证据层级 | **严守 19 文件冻结门禁** |
| `bootstrap/{config,app}.py` | 新增 `HUMAN_AGENT_VERIFIER_ENABLED`（默认 `1`）、`HUMAN_AGENT_VERIFIER_TIMEOUT_SEC`（默认 `60`），装配 `AcceptancePipeline` + `JudgeAdapter` | 唯一总装入口 |
| `web/src/components/chat/AcceptanceReceipt.tsx` | 按 `layer`（客观底线 / 显式契约 / 独立复核）分组展示，兼容历史无 `layer` 字段的旧 `audit.checks` | 旧数据零迁移直接渲染 |

### 7.3 旧数据兼容承诺

- **零 SQLite 表结构迁移**：历史 `workspace_turns.state_json` 与 `delivery` 回执表结构保持不变。
- `AcceptanceReceipt.to_audit_dict()` 继续输出 `root`、`outcome`、`checks`、`repair_count`、`corrected`、`manifest` 字段，历史前端与统计查询可直接读取。
- 删除旧 `documents.py` 等文件后，不再为历史题型正则保留双轨分支，避免长期维护债。

---

## 八、分阶段实施路线与验证标准（实施阶段待批准后启动）

### Milestone 1：契约、端口与 L1/L2 内核
- 扩展 `contracts/acceptance.py` 与 `ports/acceptance.py`。
- 新增 `core/acceptance/{invariants,contracts_engine,judge_protocol,pipeline}.py` 及对应纯单元测试。
- 此时不删除旧文件，先确保新管道单测与 AST 门禁全绿。

### Milestone 2：L3 独立只读验证眼 + VERIMAP 派单清单
- 新增 `adapters/acceptance/judge_adapter.py`，在 `bootstrap/{config,app}.py` 装配。
- 在 `prompt_codec.py` 增加可选 `acceptance_criteria` 字段并验证严格 JSON Schema 解析及缺省兜底。
- 单测覆盖：L3 `passed`（附证据）、`failed`（硬失败+非空证据触发 1 次自修）、`failed`（无证据降级 `unknown`）、超时/异常降级 `unknown`、禁止写工具。

### Milestone 3：主流程切换 + 清退旧题型硬编码 + 单测迁移
- 将 `delivery.py`、`goals/*`、`cerebellum.py`、`global_growth.py`、`learning.py`、`verifier.py` 全部切换至 `AcceptancePipeline`。
- 删除 7 个旧题型硬编码模块及 `requirements.py` 关键词猜测逻辑。
- 重构受影响的 7 个历史测试文件（`test_delivery_rules.py`、`test_advanced_acceptance.py`、`test_advanced_acceptance_regression.py`、`test_acceptance_checks.py`、`test_learning_challenge.py`、`test_global_delivery.py`、`test_phase5_evidence.py`），将依赖旧关键词猜测的用例迁移到 L1/L2/L3 通用管道或显式 `VerificationContract`。

### Milestone 4：前端三层回执 + 全量实测与文档收口
- 更新 `web/src/components/chat/AcceptanceReceipt.tsx` 展示「客观底线 / 显式契约 / 独立复核证据」及 `fix_hint` / `evidence`。
- **实测验收门禁**：
  1. `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`（除环境限制外全绿，**AST 门禁 `5/5 OK`**，`core/acceptance/` 总行数显著降至 ≤ 800 行，`cerebellum.py` ≤ 900 行）。
  2. 重跑 `.venv/bin/python scripts/eval_general_agent_suite.py --timeout 180`：
     - **`dabstep_csv_settlement` 不再出现「未完成验收」误拦**，由独立只读验证眼重算 `orders.csv` 后返回 `passed`；
     - **新增反例注入实测**：故意篡改结算报告中的一个地区金额，确认 L3 验证眼能**真实抓出错数、给出正确差值证据，并触发自修或如实标记 `failed`**。
  3. `npm --prefix web run typecheck && npm --prefix web run build` 通过，并在临时端口实测网页回执展示与刷新持久性。
  4. 更新 `.agents/notes/implemented/architecture/2026-12-05-neural-supervisor-package-architecture.md` 记录实测数据与证据边界。
