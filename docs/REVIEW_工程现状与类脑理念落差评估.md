# Human Agent 工程现状与类脑设计理念落差评审

> **日期**：2026-12-28  
> **评审基线**：当前工作区源码（`human_agent/`、`tests/`、`web/`、`desktop/`）及 `docs/README.md`、`docs/PLAN_大脑机制缺陷清单与逐项优化路线图.md`  
> **核心视角**：剥离“软件工程底座”与“类脑智能体设计理念”，诚实评估当前项目真正做扎实了什么、哪些地方偏离了初衷，以及下一步该如何收敛。

---

## 核心结论

当前仓库最稳固的资产，并不是“神经元突触图谱大脑 + 自主成长”的类脑设计理念，而是**高度自律的传统软件工程护栏**（AST 架构门禁、三层安全隔离、确定性程序裁决、Git worktree 闭环和近千项自动化测试）。

反过来，最应该体现 Human Agent 差异化价值的类脑部分——**轻巧统一的大脑、自然运转的学习飞轮、事前直觉内化、跨语境记忆泛化**——恰恰是目前概念最臃肿、状态最分散、日常样本最稀疏、工程债最集中的区域。

简言之：**工程底座在扛事，类脑理念在空转。**

---

## 一、哪些“做得好”只是工程底座，而非类脑理念的胜利

以下 5 项是当前项目最明显的优点，但需要清醒地认识到：它们证明的是团队的软件工程能力，**并没有证明类脑架构本身优于常规 Multi-Agent 编排**。

| 工程亮点 | 代码与证据位置 | 实际价值 | 为什么不属于类脑理念的胜利 |
| --- | --- | --- | --- |
| **AST 架构防耦合门禁** | `tests/test_architecture_guardrails.py` | 强制 `core/` 零基础设施/UI 耦合、跨包必须走 `__init__.py`、禁宽泛 `except` 静默吞错、核心文件行数预算、冻结 `core/cognition/` 19 个文件 | 这是经典的 Clean Architecture / Ports & Adapters 工程纪律，与是否采用类脑隐喻无关。 |
| **模型提议 + 程序裁决与三层防御** | `core/spinal_guard/`、`core/orchestration/cerebellum.py`、`docs/README.md` | 权限、审批、验收证据、记忆权重和双时间失效全由确定性程序控制；规则预筛 → 人工审批 → Seatbelt/Bubblewrap/Docker 隔离 + Worktree 非退化门禁 | 这是高可靠 Agent 系统的安全控制面与交付工程，靠的是硬规则和沙箱，而不是类脑自主判断。 |
| **上下文与存储分层** | `core/memory/engine.py`、`core/supervisor/context_epoch.py` | 双时间边（Invalidate-Not-Delete）、FTS5 + 向量 + HippoRAG 2 PPR（带 Hub 阻尼）、指针保留折叠（`mem://ep/<id>`）与 3-slot 锯齿窗口 | 解决的是长上下文成本与检索精度问题，本质是信息检索（IR）与数据库工程。 |
| **实证纪律与止损意识** | 126 个测试文件（~988 项用例）、`docs/PLAN_大脑机制缺陷清单与逐项优化路线图.md`、`docs/README.md` | 严格区分设计目标、代码行为与实测边界；直面“首稿 9/36”“31 会话决策事件为 0”；主动冻结 `cognition/`、`peer_space/`、`im_gateway/` | 这是严谨的研发与度量习惯，恰恰是它暴露了类脑机制尚未产生生产级收益。 |
| **插件化与产品化闭环** | `human_agent/organs/`、`web/`、`desktop/src-tauri/` | 专员自包含自动发现、统一编排外部 CLI（Claude Code / Codex / OpenCode）、React 19 工作台 + Tauri 桌面端（sidecar + keyring + 托盘驻留） | 这是应用分发与扩展架构能力，任何形态的本地 Agent 都可以复用这套壳。 |

---

## 二、类脑设计理念与代码现实的五大核心落差

### 1. 理念：轻巧统一的神经元大脑 ↔ 现实：多脑并行与概念蔓延

- **原设计目标**：Supervisor 保持轻巧清醒，所有经验统一沉淀在神经元突触图谱上按需点亮。
- **代码现实**：
  - 存储层横跨 `brain.db`（56 张表）+ `memory.db`（11 张表）+ `shadow.db`。
  - “程序性经验”平行分散在五套管道中：习惯神经元（`plasticity`）、工作流技能（`skill_evolution`）、引文技能（`cognition/learning.py`）、核对方法（`cognition/recipes.py`）和交付提示（`cognition/global_growth.py`）。
  - “双时间事实”同时存在于 `core/memory/engine.py` 与 `core/cognition/service.py` 两套体系里。
- **问题本质**：虽然已冻结 `core/cognition/` 并新增了只读聚合视图 `UnifiedKnowledgeIndex`，但这只是在上面盖了一层“读视图”，底层平行的概念、状态和表结构依然存在，维护与认知成本极高。

### 2. 理念：高内聚、零耦合微内核 ↔ 现实：主控“拆文件不拆状态”与装配层开关爆炸

- **主控层（`core/supervisor/`）**：
  - `SupervisorBrain` 为满足 `brain_loop.py` 1100 行门禁，拆分出了 `TurnCoordinator`、`DispatchCoordinator`、`ContextCoordinator`、`ReviewCoordinator`、`ProactiveCoordinator` 5 个协调器。
  - 但 `SupervisorBrain.__init__` 仍接收近 20 个参数、挂载 50+ 个实例属性；各 Coordinator 直接持有 `self._brain` 并读写其私有字段（历史上的 D0 缺陷就是 `proactive_coordinator.py` 漏写 `b = self._brain` 触发 `NameError`）。这属于物理切分文件，尚未完成真正的状态所有权解耦。
- **装配层（`bootstrap/app.py`）**：
  - 单文件超过 33 KB，`assemble_system()` 一个函数串联了几十个组件、回调函数和 30+ 个 `HUMAN_AGENT_*` 环境变量开关。
  - 开关组合爆炸后，不同开关之间的交互边界很难靠测试穷举，只能靠开发者的隐性记忆维护。

### 3. 理念：越用越顺手、自然成长 ↔ 现实：高摩擦门禁导致学习飞轮长期空转

- **实测暴露的真相**：
  - 在历史月报回放中，四组对比的首稿通过率全为 `9/36`，自动学习组的收益几乎全部来自**事后修补**，而非“第二次交给系统时一次做对”。
  - 在正式工作区 31 个会话、71 轮对话中，历史决策事件为 `0`，导致依赖 5–20 条样本的元认知校准机制长期空转。
- **问题本质**：为了安全与可控，系统在学习、决策、方法晋升链路中叠加了多层显式开关和逐项授权，结果把“学习飞轮”压死了——设计了复杂的成长与评估基础设施，但在高频日常对话和写代码场景中几乎没有样本流经它们。

### 4. 理念：类人理解与泛化记忆 ↔ 现实：中文关键词正则卡死能力上限

- **代码现实**：
  - `core/memory/engine.py` 中的约束、决策、否决和历史查询提取仍强依赖硬编码中文正则（`_CONSTRAINT_RE`、`_DECISION_RE`、`_REJECT_RE`、`_HISTORY_QUERY`）。
  - 虽然 D1 引入了 `VerificationContract`、D5 引入了开放式结构化事实槽位，但日常自动抽取路径一旦遇到隐含决策、换种表述或英文/中英混排语境，召回与提取上限立刻被正则卡死。

### 5. 理念：清晰可演进的模块拓扑 ↔ 现实：热点文件转移与核心逻辑重复

- **热点转移**：门禁只盯住了 `brain_loop.py`（1100 行）和 `server.py`（750 行），但复杂度已转移到其他核心文件：
  - `human_agent/core/memory/engine.py`：约 91 KB
  - `human_agent/core/orchestration/cerebellum.py`：约 49 KB
  - `human_agent/core/supervisor/dispatch_coordinator.py`：约 47 KB
  - `human_agent/dashboard/api/routes_admin.py`：约 43 KB
- **核心逻辑重复**：在 `core/memory/engine.py` 中，`assemble_context` 和 `select_epoch_context` 两套路径存在大量近乎重复的 FTS/向量/PPR 召回、四因子打分与事实过滤逻辑，后续修改极易出现只改一边、行为漂移的问题。
- **局部格式松动**：在 `cerebellum.py`、`app.py` 等高频迭代文件中存在不少风格不一致（如运算符缺空格、超长单行条件、函数内局部 `import`），缺少统一的自动格式化门禁。

---

## 三、根因复盘：为什么会“工程越做越重，理念越跑越虚”

1. **隐喻先行于瓶颈（Metaphor-Driven Architecture）**
   用“大脑、小脑、脊髓、海马体、突触、睡眠、直觉、影子观察”来组织模块，很容易在没有遇到真实生产瓶颈前，就沿着隐喻的完整性不断长出新概念和新子系统，最终让项目背上庞大的概念债。
2. **安全兜底逻辑反噬了核心体验**
   由于大模型输出不稳定，项目投入了大量精力建设确定性校验、审批挂起、回执、补丁和非退化门禁。这些护栏保证了下限，但也制造了极高的交互摩擦，把原本应该“轻量、自然发生”的记忆与学习机制推到了边缘。
3. **只做加法兼容，缺少结构性减法**
   面对旧表、旧回执、旧召回路径和历史阶段实验，每次演进都倾向于“保留旧路径 + 叠加新适配层/新开关”，而不是合并或淘汰冗余机制，导致代码体积和状态空间单调递增。

---

## 四、下一步收敛与重构建议

核心原则：**停止新增类脑隐喻模块，先把主干代码减负，再用最小闭环去验证“类脑机制在真实日常工作流里到底有没有正收益”。**

### P0：消除最痛的重复与代码卫生债（短期、低风险）

1. **合并 `memory/engine.py` 重复召回管线**
   将 `assemble_context` 与 `select_epoch_context` 共享的候选集构建、FTS/向量/PPR 融合、四因子打分和双时间事实过滤抽成独立内部模块（如 `recall_pipeline.py`），把 `engine.py` 从 91 KB 拆瘦，避免双路径漂移。
2. **把代码风格和热点预算纳入硬门禁**
   在测试或 CI 中加入 `ruff check` / `ruff format --check`；在 `test_architecture_guardrails.py` 中为 `engine.py`、`cerebellum.py`、`dispatch_coordinator.py`、`app.py` 增加渐进式行数上限，防止热点继续膨胀。

### P1：真正解耦主控状态与装配配置（中期、降维护成本）

1. **拆解 `SupervisorBrain` 的共享私有状态**
   将 50+ 个实例属性按职责收拢为 3–4 个显式状态容器（如会话上下文状态、运行中任务状态、审批与策略状态），让各 Coordinator 只依赖自己需要的状态接口，不再直接读写 `self._brain._xxx`。
2. **收敛 `bootstrap/app.py` 的环境变量与装配逻辑**
   引入单一强类型的 `RuntimeConfig` 数据类统一解析所有 `HUMAN_AGENT_*` 环境变量，并在配置层明确区分“主线配置”与“已冻结子系统开关”，将 `assemble_system()` 按子系统拆分为清晰的装配函数。
3. **清理历史文档时间差**
   将停留在 2026-12-05 的 `HANDOFF.md` 归档或更新，避免后续协作基于过时上下文做决策。

### P2：用唯一主干验证类脑核心假设（决定长期方向）

1. **只押注一条可感知的价值闭环**
   放弃同时推进多条高阶认知支线，把全部精力聚焦在唯一主干上：
   > **日常高频任务（对话 / 检索 / 写代码） → 低摩擦自动沉淀真实经验 → 派单前直觉注入 → 显著提升同类任务的首轮交付通过率（而非仅靠事后修补）。**
2. **用 30 天真实日常数据做“留或删”的裁决**
   在开启影子观察与事前直觉的前提下，以真实工作区连续运行 30 天，追踪两个核心指标：**非零日常有效样本增长率**、**同类任务首轮通过率变化**。
   - 若能跑出稳定正收益，再反过来逐步淘汰冗余的旧管道，将多套经验存储真正合并为单一主存储；
   - 若仍长期空转或收益无法覆盖 Token/复杂度成本，则果断剥离无效的类脑包装，彻底回归轻量、高可靠的工程化 Multi-Agent 内核。

---

## 五、重构推进记录（2026-12-28）

| 优先级 | 任务项 | 状态 | 实际产出与指标 |
| :--- | :--- | :---: | :--- |
| **P0-1** | 合并 `memory/engine.py` 重复召回管线 | 已完成 | 抽出 `human_agent/core/memory/recall_pipeline.py`（570 行），`engine.py` 从 1,927 行降至 **1,468 行**（-459 行）。 |
| **P0-2** | 扩展 AST 热点文件行数预算门禁 | 已完成 | 在 `tests/test_architecture_guardrails.py` 为 `engine.py`（1500）、`cerebellum.py`（900）、`dispatch_coordinator.py`（950）、`app.py`（680）新增预算上限。（`ruff` 当前环境未安装，待 CI 接入。） |
| **P1-1** | 收敛 `bootstrap/app.py` 环境变量配置 | 已完成 | 新增 `human_agent/bootstrap/config.py`（`RuntimeConfig` + `FrozenSubsystemSwitches`），`app.py` 统一通过强类型配置装配并附带 4 项单测（`tests/test_runtime_config.py`）。 |
| **P1-2** | 解耦 `SupervisorBrain` 共享私有状态 | 已完成 | 新增 `human_agent/core/supervisor/state.py`（`TaskRuntimeState`、`ApprovalPolicyState`、`OrganRegistryState`、`MemorySessionState` + 向后兼容 `SupervisorStateMixin`）；`brain_loop.py`（1,088 → **1,075 行**，替换 100 处）及全部 5 个 Coordinator（替换 207 处）内部旧私有状态别名均已清零，新增 `tests/test_supervisor_state.py`。 |
| **P1-3** | 归档或更新历史 `HANDOFF.md` | 已完成 | 旧版归档至 `docs/archive/HANDOFF_2026-12-05.md`，根目录 `HANDOFF.md` 已更新至 2026-12-28 最新重构状态与测试入口。 |
| **P2** | 唯一主干 30 天日常样本与首轮通过率验证 | 待推进 | 依赖真实工作区持续运行采集数据。 |
