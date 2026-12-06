# Human Agent 专员模块类脑设计图解（外部手脚与小脑协同版）

> **核心愿景**：把本机的 **Codex、Claude Code、OpenCode** 接入为独立出力的外部手脚，在大脑（Supervisor）与手脚之间引入**小脑协调层（Cerebellum）**与**本体感觉板（Proprioception）**，让多只手脚既能在独立 `git worktree` 中安全并行，又能像人的双手双脚一样互相感知、接力编排，并在实战中自动长出各自定位。

> [!IMPORTANT]
> **专员模块全景公式**：
> `专员系统 = 小脑编排器 (DAG) + 本体感觉板 (状态与边界) + 独立 CLI 手脚 (Codex / Claude Code / OpenCode) + Worktree 沙箱与合并审批刹车 + 睡眠自演化定位`

---

## 一、全身分工：大脑发令，小脑编排，手脚干活

大脑只负责理解意图、局部点亮神经元、决定“自己答 / 派单只手脚 / 发起多手脚编排”，绝不亲自下场写代码或吞吐几千行终端日志；小脑作为纯程序状态机负责调度手脚协作；手脚各自在独立 `git worktree` 中出力。

```mermaid
flowchart TD
    User["用户对话 / 随时插话"] --> Brain["大脑皮层 Supervisor (神经元突触图谱)"]
    Brain -->|"小事秒答"| User
    Brain -->|"下行动作指令 / 编排计划 (LimbPlan)"| Cerebellum["小脑协调层 Cerebellum (DAG 状态机 + 本体感觉板)"]

    Cerebellum -->|"只读检索"| Eyes["眼睛: search_eyes (内置 LangGraph)"]
    Cerebellum -->|"独立 worktree + 沙箱"| Codex["手脚 1: organ_codex (Codex CLI)"]
    Cerebellum -->|"独立 worktree + 沙箱"| Claude["手脚 2: organ_claude_code (Claude Code CLI)"]
    Cerebellum -->|"独立 worktree + 沙箱"| OpenCode["手脚 3: organ_opencode (OpenCode CLI)"]

    Codex & Claude & OpenCode -->|"实时步骤事件"| NerveBus["NerveBus 神经总线 (实时展示步骤 / 原始日志卸载存盘)"]
    Codex & Claude & OpenCode -->|"运行中高危动作 / 合并主分支前"| Spinal["脊髓条件反射 SpinalGuard (硬规则秒刹车 + 人工审批)"]

    Spinal -->|"痛觉红灯: 需审批 / 报错卡死"| User
    Cerebellum -->|"一句话结论 + diff 与产物路径"| Brain
```

* **大脑（Supervisor）**：保持 4 样极简桌面，不塞原始日志；按突触权重选单只手脚，或下发结构化编排计划。
* **小脑（Cerebellum）**：纯程序驱动的 DAG 协调器，负责依赖推进、分支继承、失败回打、冲突检测与集成验收。
* **独立手脚（OrganPlugins）**：`organ_codex`、`organ_claude_code`、`organ_opencode` 是图谱里的独立节点，各自拥有独立突触、独立信用分与可演化的能力画像；同时保留轻量的 `organ_search_eyes`（眼睛）做秒级检索。

---

## 二、小脑怎么编排？串行接力、双手并行、失败回打

不再局限于“派一个任务等结果”，小脑支持三种基础动作模式，并可自由组合成任意有向无环图（DAG）：

```mermaid
flowchart LR
    subgraph Serial["1. 串行接力 (手做完 -> 脚接着做)"]
        direction LR
        S1["眼睛: 定位相关代码与文档"] -->|"交接包 + 分支基线"| S2["Claude Code: 实现核心改动 (wt-1)"]
        S2 -->|"继承 wt-1 分支 + 极简交接包"| S3["Codex: 补写单测并验证 (wt-2)"]
        S3 -->|"验收通过"| S4["合并审批闸门"]
    end

    subgraph Parallel["2. 双手并行 (左手 + 右手同时打字)"]
        direction TB
        P0["小脑拆分 Scope"] --> P1["左手 Claude Code: frontend/ (wt-a)"]
        P0 --> P2["右手 Codex: backend/ (wt-b)"]
        P1 & P2 -->|"共享本体感觉板"| P3["临时集成 worktree 自动 merge + 复测"]
        P3 --> P4["统一合并审批闸门"]
    end

    subgraph Retry["3. 失败回打闭环 (客观裁判)"]
        direction LR
        R1["手脚 A 修改代码"] --> R2["手脚 B 运行测试验证"]
        R2 -->|"退出码 != 0 (未超上限)"| R1
        R2 -->|"退出码 == 0"| R3["进入合并审批"]
        R2 -->|"超过最大重试次数"| R4["亮红灯: 痛觉上报大脑与用户"]
    end
```

| 编排模式 | 类脑动作类比 | 关键工程机制 |
| :--- | :--- | :--- |
| **串行接力** | 手做完、脚接着做 | 下游 `git worktree` 直接从上游分支 commit 检出；只注入极简**交接包**（一句话结论 + 变更文件清单 + 产物路径），绝不透传上游脏日志 |
| **并行协同** | 双手打字 | 小脑预分配 `scope`（负责目录/文件边界），各手脚在独立 worktree 并行施工，完成后在临时集成 worktree 统一 merge 并复测 |
| **失败回打** | 手滑重来 / 自我纠错 | 以程序退出码和测试结果为客观裁判，失败时自动带报错摘要回打上游修复；超重试上限触发红灯人工介入 |

---

## 三、手脚怎么互相感知？本体感觉板（Proprioception）

为了让两只手协同不撞车，又不陷入“互相聊天死循环烧 token”，采用**程序维护结构化状态板 + 手脚按需读写极简简报**的轻协作机制：

```mermaid
sequenceDiagram
    participant C as 小脑 Cerebellum
    participant B as 本体感觉板 (SQLite + board.md)
    participant L as 左手 (Claude Code / wt-a)
    participant R as 右手 (Codex / wt-b)
    participant G as 脊髓审批闸门

    C->>B: 初始化编排板 (注册成员、各自 scope 边界、目标)
    par 双手并行启动
        C->>L: 下发工单 + 同伴快照 + board.md 路径 (负责 frontend/)
    and
        C->>R: 下发工单 + 同伴快照 + board.md 路径 (负责 backend/)
    end

    R->>B: 写入里程碑: "/api/login 响应字段定为 access_token"
    L->>B: 按需读取同伴进度，前端对齐 access_token 字段
    R-->>C: 完成 (退出码 0 + diff 摘要)
    L-->>C: 完成 (退出码 0 + diff 摘要)

    C->>C: 在临时集成 worktree 合并 wt-a 与 wt-b 并跑验证测试
    alt 存在合并冲突
        C->>L: 派进集成 worktree 解决冲突并复测
    end
    C->>G: 生成统一合并审批单 (分工 + 变更文件 + diff + 测试结果)
    G-->>C: 用户点击批准合并
    C->>C: 合并回主分支并清理临时 worktree
```

* **防撞车边界（Scope）**：启动时由小脑明确划定每只手脚负责的文件/目录范围，避免同时改写同一文件。
* **极简互通（不进大脑）**：协作信息只沉淀在当前编排任务专属的 `.human-agent/collab/<plan_id>/board.md` 与 SQLite 状态表里，任务结束即归档，不污染总管上下文。
* **状态实时可视**：所有步骤进度与本体状态变化通过 `NerveBus` 广播到界面，用户随时能看到每只手脚在做什么。

---

## 四、隔离沙箱、神经干线与脊髓刹车

外部 CLI（Codex / Claude Code / OpenCode）是独立子进程，通过**统一 `CliSubAgentRuntime` + 薄 Driver** 收口管理，确保安全可控、过程卸载、支持续做：

```mermaid
flowchart TD
    Ticket["OrganTicket (目标 + 模板路径 + 验收标准)"] --> Runtime["CliSubAgentRuntime (统一调度壳)"]
    Runtime --> WT["WorktreeManager: 创建独立分支 ha/plan/step"]
    Runtime --> Driver{"CLI Driver 薄适配层"}

    Driver --> D1["CodexDriver: codex exec --json --sandbox workspace-write"]
    Driver --> D2["ClaudeDriver: claude -p --output-format stream-json + PreToolUse Hook"]
    Driver --> D3["OpenCodeDriver: opencode run --format json"]

    D1 & D2 & D3 --> Stream["流式事件解析与看门狗"]
    Stream -->|"全量原始 JSONL"| LogFile["文件卸载: data/logs/task_cli.jsonl (绝不进大脑)"]
    Stream -->|"轻量步骤事件"| Bus["NerveBus -> Web UI 实时展示步骤"]
    Stream -->|"命中高危操作 / 超时"| Guard["SpinalGuard 挂起进程 -> 痛觉红灯弹窗审批"]
    Stream -->|"需补充材料 / 暂停"| Session["持久化 cli_session_id -> 恢复后 resume 续做"]

    Stream -->|"进程退出"| Verify["客观验收器: 退出码 + git diff + 验证命令"]
    Verify --> MergeGate["合并前人工审批卡 (SpinalGuard)"]
```

### 三道安全刹车（不过大脑硬拦截）
1. **派单前拦截（已有）**：`SpinalGuard` 检查用户原文与工单，高危请求直接拦截。
2. **执行中受限沙箱**：
   * 默认在独立 `git worktree` 内以受限沙箱自动运行（`workspace-write` / 只读工具白名单），严禁直接改写主工作区或越权外发；
   * Claude Code 接入 `PreToolUse` Hook，复用 `SpinalGuard` 规则在运行时硬拦截高危命令；
   * 看门狗监控超时与异常循环，触发即终止并亮红灯。
3. **合并前人工审批（核心闸门）**：所有涉及代码修改的 worktree，**绝不静默合并回主分支**；必须生成合并审批单（展示涉及手脚、文件列表、diff 摘要、客观测试退出码），用户批准后才落盘合并。

---

## 五、定位怎么进化？实战记账 + 睡眠自生成画像

不给 Codex、Claude Code、OpenCode 写死刻板定位，让它们像人的左右手一样在实战中长出各自擅长领域，且随时允许用户一句话改写：

```mermaid
flowchart LR
    Init["冷启动: 极简出厂能力声明 (不写死定位)"] --> Run["实战执行: 独立完成或协同编排"]
    Run --> Judge["客观裁判记账 (SQLite): 任务标签 + 退出码 + 测试结果 + 合并是否被打回 + 耗时"]
    Judge --> Sleep["夜间睡眠整理 (APScheduler / 手动触发)"]

    Sleep --> P1["刷新器官画像: 自动生成/更新 core_summary 与 trigger_cues"]
    Sleep --> P2["演化任务->手脚突触: 屡次跑通加粗, 翻车扣分剪枝"]
    Sleep --> P3["沉淀协同连招: 高分多步链路固化为肌肉记忆模板"]

    UserOverride["用户显式指令 / 手动编辑 SKILL.md"] -.->|"最高优先级随时覆写"| P1
```

* **客观裁判铁律**：不听 CLI 模型自称“已完美修复”，只认退出码、真实 diff、测试通过率与用户是否批准合并。
* **透明可读可改**：自动生成的手脚画像、战绩统计和连招突触全部透明展示；用户随时可以说“以后前端都优先给 Claude Code”或直接修改对应 `SKILL.md`。

---

## 六、一张表看懂：类脑设计 vs. 专员模块与代码落点

| 类脑概念 | 模块名称 | 架构落点（Ports & Adapters） | 一句话职责 |
| :--- | :--- | :--- | :--- |
| **小脑编排器** | `CerebellumOrchestrator` | `human_agent/core/orchestration/` | 执行串行/并行/回打 DAG，管理交接包与集成合并 |
| **本体感觉板** | `ProprioceptionBoard` | `human_agent/contracts/` + `adapters/storage/` | 维护并发手脚的在线状态、文件 `scope` 与协作简报 |
| **外部手脚器官** | `Codex / Claude / OpenCode` | `human_agent/organs/{codex,claude_code,opencode}_hands/` | 独立 `OrganPlugin` 节点，可单独点名也可由突触唤醒 |
| **躯体运行壳** | `CliSubAgentRuntime` | `human_agent/adapters/subagent_runtime/cli_runner/` | 统一进程管理、流式解析、日志卸载、Session 续做与客观验收 |
| **空间隔离器** | `WorktreeManager` | `human_agent/adapters/subagent_runtime/worktree.py` | 独立 `git worktree` 生命周期、分支继承、临时集成与合并清理 |
| **脊髓合并闸** | `SpinalGuard` 扩展 | `human_agent/core/spinal_guard/` | 运行中高危拦截 + 合并主分支前强制人工审批 |
| **睡眠画像演化** | `OrganProfileDistiller` | `human_agent/adapters/sleep/` | 夜间基于客观战绩自动刷新手脚定位与协同连招突触 |

---

## 七、现状边界、失败行为与分期落地计划

### 1. 现有基础 vs. 新增边界
* **代码已具备**：`OrganPlugin` 与 `SubAgentRuntime` 抽象接口、`NerveBus` 优先级事件总线、`SpinalGuard` 审批挂起与恢复、SQLite 神经元图谱与夜间睡眠整理框架、看板实时步骤展示。
* **旧数据兼容**：新增 SQLite 表（编排计划表、手脚战绩表、本体状态表）采用幂等 `CREATE TABLE IF NOT EXISTS` 迁移，不破坏现有神经元图谱与历史会话数据；原有 `search_eyes` 与 `code_hands` 保持兼容。

### 2. 关键失败行为（Fail-Safe）
* **CLI 未安装或未登录**：启动或派单前做自检，不可用时给出可操作的安装/登录提示并标记该器官暂不可用，不拖垮其他器官。
* **非 Git 仓库或工作区有未提交脏改动**：若无法建 `git worktree`，只读任务降级为受限只读模式，写任务拒绝直接改主目录并提示用户先初始化/提交或使用快照隔离。
* **合并冲突 / 测试失败 / 超时**：绝不强制覆盖主分支；冲突先尝试自动解冲突并复测，仍失败或超时则保留现场分支并亮红灯等待人工处理。

### 3. 三阶段落地与验收路线

| 阶段 | 核心交付 | 验收标准（单测 + 真实 CLI 实测） |
| :--- | :--- | :--- |
| **Phase 1：独立手脚跑通** | `WorktreeManager` + `CliSubAgentRuntime` + `Codex / Claude Code / OpenCode` 3 个独立器官 + 合并前人工审批 | 在临时 Git 仓库分别派发真实任务给三个 CLI，验证独立 worktree 修改、实时步骤上屏、日志卸载、拒绝合并时主分支零改动、批准合并后主分支生效 |
| **Phase 2：小脑编排与本体感知** | `CerebellumOrchestrator`（串行接力 / 双手并行 / 失败回打）+ `ProprioceptionBoard` + 集成合并闸门 | 实测“手做完脚接着做”分支无缝继承、两只手并行改不同模块互不冲突并共享简报、测试失败自动回打修复、最终统一审批合并 |
| **Phase 3：睡眠自演化定位** | 客观战绩落库 + 夜间睡眠自动生成/刷新手脚画像与协同连招突触 + 用户显式覆写 | 跑多轮客观成功/失败任务后触发睡眠整理，验证手脚画像与突触权重按客观结果演化，且用户一句话修改可立即覆盖 |
