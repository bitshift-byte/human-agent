# Agent Note: 类脑 Supervisor 微内核与自包含文件夹分包架构

Status: implemented

## Problem

Human Agent 将总管（Supervisor）建模为神经元突触图谱，将专员（Sub-Agents）建模为独立出力的感官与手脚，同时需要挂载单文件存储、大模型接口与实时网页脑图看板。若采用常规单文件平铺或直接跨层调用（例如在调度核内直接读写 SQLite、调用 OpenAI SDK 或推送前端状态），更换存储引擎、切换模型协议、增删手脚专员或重写看板都会牵一发而动全身；且随着业务演进，同级单文件堆积会迅速腐化为难以维护的杂物目录。

## Decision

全仓库采用「Ports & Adapters 微内核 + 神经事件总线（NerveBus）+ 自包含文件夹分包制（Package-per-Component）」架构：

1. **核心微内核零基础设施依赖**：`human_agent/core/` 仅依赖 Python 标准库、`human_agent/contracts/` 与 `human_agent/ports/`。禁止在 `core/` 内导入 `sqlite3`、`openai`、`urllib`、`http` 或任何外层包（`adapters`、`organs`、`channels`、`dashboard`、`bootstrap`），由 `tests/test_architecture_guardrails.py` 通过 AST 静态扫描强制拦截。
2. **包级正门访问契约**：每一个脑区、每一种存储/模型驱动、每一只手脚专员均独占一个独立子文件夹，对外仅通过子包 `__init__.py` 暴露公共符号；跨包调用严禁直接导入他人文件夹内部的私有叶子模块。
3. **自包含专员目录与自动发现**：每只手脚专员位于 `human_agent/organs/<name>/` 独立目录下，就近封装其代码与 `SKILL.md` 操作手册，由 `organs/registry/` 动态发现，再由总管注册为 `organ` 神经元。工厂 `create_organ(workspace_dir, runtime)` 接收运行时协议，注册器同时兼容原单参数工厂。
4. **旁路脑电图仪看板**：`human_agent/dashboard/` 通过 `NerveBus.tap()` 只读订阅神经脉冲，观察者抛出的任何异常在总线侧吞没隔离，命令行模式通过 `enable_dashboard=False` 跳过看板实例的创建。

### 2.0 运行边界

- 对照设计图解第 1 和第 5 页。主管保留派单前检查，LangGraph 的异步工具中间件在工具入口等待批准。审批引用具体工具参数和原工单。Docker 使用非 root、无网络、资源受限的只读工作区快照，文件工具统一使用工作区边界。应用自身所在的树只允许向指定产物目录写入。Docker 不可用时任务保留失败原因。
- 对照第 2–4 页。SQLite 根据 FTS5 和触发词索引缩小候选，向量重排有固定上限，再按索引查询局部双向邻接，两跳后只把 Top 3 放进提示。会话窗口按主题保留短近期记录，后台结果回到原主题。词项、同义簇或触发词均未命中时，语义改写可能漏召回。
- **实时话题与目标路由（对照 PDF 第 2 页“换话题即熄灭”）**：
  - **入口与责任边界**：`contracts/` 新增 `TopicSummary`、`TopicRouteDecision` 并在 `DesktopSnapshot` 增加可选 `topic_title`/`current_goal`；`ports/` 定义可选协议 `TopicRouter`。`SupervisorBrain` 在扩散激活后、桌面组装前，仅当存在历史桶且非纯问候、非显式换话题、非挂起补充材料时调用 `TopicRouter.route_topic()`；`OpenAICompatClient` 使用 `OPENAI_ROUTER_MODEL`（默认复用 `OPENAI_MODEL`）返回严格 JSON，由 `DesktopBuilder` 据此切换/新建话题桶，并在 `revise_goal` 时裁剪旧轮次仅保留最近 1 轮背景并更新 `current_goal`。
  - **失败行为与离线回退**：未配置 `OPENAI_API_KEY`、模型网关异常或返回无效 JSON / 非法 `topic_id` 时，`route_topic()` 记录告警并返回 `None`，`DesktopBuilder` 自动退回原本地启发式规则，不中断主对话。
  - **旧数据迁移**：`DesktopBuilder.export_state()` 新增 `topic_meta` 字段；`restore_state()` 使用 `.get("topic_meta", {})`，旧 SQLite 会话快照无需迁移即可直接恢复。
  - **验证方式与实测证据**：单测覆盖四类路由动作、`revise_goal` 裁剪、旧状态恢复与失败回退，以及 AST 门禁；另在临时工作区用真实配置模型验证无关短句隔离、目标修订与跨多轮回跳。
- 显式记忆写入由应用验证本轮意图，规则正文以用户明确表达的完整内容为准。替换与停用在单个事务中退役旧节点和相关边并保留历史。重复确认等价偏好复用现有有效节点。夜间模型生成的经验与批次回执在同一 SQLite 事务中追加，事务内检查历史主题。模型响应无效时保留游标与现有权重，游标写入中断后的重试复用已存批次。
- 专员工具提供结构化证据。可执行任务核对目标和真实退出码，资料任务核对来源及手工可查的摘录，输出任务核对指定文件。普通阅读结果没有学习权重。显式纠正只关联有依据的同主题操作。对话和控制各有一个有序队列，后台正常结果等到对话间隙，审批和告警独立到达。

### 会话上下文主动回查

#### 设计目标

- 《Human Agent 类脑设计图解 2.0》第 1–3 页要求总管按需使用简短上下文，换话题时熄灭旧话题的详细内容。上下文记忆规格补充了误分桶后主动回查、恢复原话题与跨话题引用。 [上下文记忆规格](../../../../docs/SPEC_大脑上下文记忆_话题目录与主动回查机制.md)

#### 当前实现

- `DesktopBuilder` 在本地路由时优先保留隐式追问的当前话题。首次组装和回查后重建都使用当前桶短窗、最近 5 个其他话题的一行目录，以及当前桶已有的回查笔记。每条目录摘要最多 40 字。每桶最多保留 3 条摘录，每条正文最多 600 字，同来源同标题更新后放入队尾。
- 模型适配器校验 `recall_conversation` 的查找参数，主管先读本会话内存桶，再经 `ConversationStore` 查询持久化记录。多个关键词可以分布在同轮的用户正文和答复中，完整短语优先。SQLite 按会话索引缩小范围，只查已回复轮次。沿用原表和索引，关键词查询的成本随单会话历史增长。 [SQLite JSON 函数](https://www.sqlite.org/json1.html)
- 回查命中后，续聊原话题时切回来源桶，跨话题引用时把摘录挂在当前桶。指定切回已知话题时，持久化记录中的命中摘录挂在恢复后的话题中。关键词未命中时仍恢复指定话题，并提示模型缺少指定细节。主管重新组装桌面后再决策，回复和工单都使用最终话题 ID。迟到的专员结果仍回到原工单的会话、话题和请求，回查按请求归并这些结果。
- 每轮最多查两次，相同的话题 ID 和归一化关键词只查一次。未命中或存储读取失败会关闭本轮后续回查并要求确认缺失材料，主管只接受回复动作。`supervisor.log` 记录桌面的近期对话数、目录条数、挂载笔记数和回查结果。

#### 旧数据与验证

- 新笔记使用原有会话快照保存，旧快照缺少 `recalled_notes` 时恢复为空。旧消息按已有顺序归并，新消息附带记录时间与请求 ID。用实际 `data/brain.db` 的隔离副本验证，11 个节点、9 条突触、20 轮对话和 3 个会话的计数一致，`PRAGMA integrity_check` 返回 `ok`。
- 回查单测覆盖误分后切回并重启、跨话题挂载和熄灭、短窗外的 SQLite 细节、会话隔离、迟到专员结果、失败重试、回查次数上限及旧快照。架构测试继续校验核心与基础设施的导入边界。 [回查测试](../../../../tests/test_context_recall.py) · [AST 门禁](../../../../tests/test_architecture_guardrails.py)
- 2026-12-06 使用项目配置的 GLM，在独立临时工作区通过 `/api/chat` 验证。正常流程先由检索专员读取项目概览，再由内置代码专员生成 HTML 文件。实际产物接口返回完整文件。HTML 和小脑追问的近期对话分别为 3 条和 6 条，并沿用同一话题。让模型把 HTML 直接贴在聊天中的复验同样完成，后续小脑追问使用原话题的 5 条近期消息。
- 强制路由器把 HTML 追问分进空桶后，模型实际调用 `recall_conversation`。`supervisor.log` 中近期对话从 0 恢复到 3 条。关闭服务并重新打开同一个 SQLite 库后，小脑追问沿用同一话题的 5 条近期消息，模型直接回答。
- 另在 SQLite 中准备一条早期审批记录。真实 GLM 使用组合关键词查到记录，并挂载在培训提纲话题。重启后模型从挂载笔记答出标签。显式进入新话题后，桌面挂载笔记数归零。
- 复核命令为 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`。按默认环境运行通过 165 项，跳过 13 项可选实测。启用一次性 Redis 7 和 Docker 后，全量 178 项通过，其中包含 24 个回查用例和两项 AST 门禁。

### 共享协作与排程

- 对照 PDF 第 6–7 页。一个 Redis 命名空间对应一个共享空间。租约确定在线身份，公开名片和受控的验证回执供同伴观察。公开事件只包含实例、类别和编号。可证明的工程、测试和报告由工具回执分类，数据分析可从经结构校验的 SVG、CSV 或 TSV 产物分类。
- 定向协作使用原生 `ask_peer`。审批绑定选定实例、发送正文、所需材料和专长。程序用查询相关度与本地口碑排名，明确点名时只用点名范围。入站任务复用 LangGraph，只读本实例公开的资料目录。已开始任务的可核对超时或中断降低口碑，正常咨询文本保持中性，只有可核对的结果增加口碑。
- 本地 SQLite 按房间与实际 Redis 端点对回执和节点分区，重复回执去重。每日归档才把发现投影为概念到同伴的突触。无名片专长经过两次独立验证形成。默认初始分 0.55，奖励 0.08，惩罚 0.25。低于 0.48 且闲置 30 天的连接到期，新验证保留旧边历史并可建立后续边。
- APScheduler 根据 IANA 时区触发本地复盘和同伴归档。两项回执分别持久化，一项失败不阻塞另一项。启动后的补跑窗口为六小时，同夜已成功的作业不重跑。工作区与 SQLite 路径持有进程锁。当进程异常关闭时，文件锁随资源释放。

## Package topology

- `human_agent/contracts/` — 纯数据信封（`Neuron`、`Synapse`、`NeuralEvent`、`DesktopSnapshot`、`BrainDecision`、`TaskContextPack`）
- `human_agent/ports/` — 定义存储、决策、专员和脊髓策略协议。
  - `ports/subagent_runtime.py` 的 `SubAgentRuntime` 接收专员工单、技能说明、工具集类型和可选 `TaskContextPack`，返回 `SubAgentRunOutput`。
  - `ports/embedder.py` 的 `EmbeddingProvider` 提供文本向量和相似度评分，SQLite 驱动通过该协议调用嵌入实现。
- `human_agent/core/{bus,activation,spinal_guard,plasticity,supervisor}/` — 纯标准库微内核脑区子包
- `human_agent/adapters/{storage/sqlite,llm/openai_compat,llm/heuristic_brain,sleep/consolidator,telemetry/file_logger}/` — 可插拔基础设施驱动包（含旁路只读挂载的黑匣子文件与终端日志器）
- `human_agent/adapters/subagent_runtime/` — `langgraph_runner/` 用 `create_agent` 运行工单、验证证据并记录轨迹。`builtin_tools/` 提供受限的文件、网页和命令工具，`command_sandbox/` 负责工作区规则与 Docker 执行。
- `human_agent/adapters/embedding/hybrid_embedder/` — 按配置使用 OpenAI 兼容 embeddings 接口或本地 NumPy 表示。SQLite 驱动结合向量评分与 FTS5 提供激活候选，调度内核通过 `GraphStore` 查询。
- `human_agent/organs/{registry,search_eyes,code_hands}/` — 自包含手脚插件中心
- `human_agent/dashboard/{api,static}/` — 订阅事件的实时脑图看板，同时提供对话、审批和夜间整理入口
- `human_agent/bootstrap/` — 唯一允许同时引用内核与外层驱动的总装入口

## Alternatives considered

- **按层平铺单文件（如 `adapters/sqlite_graph.py`、`organs/search_eyes.py`） + 顶层集中存放 `skills/`**：初期文件数略少，但一旦单个驱动拆出 `schema.sql`、分词器或重试器，或专员附带专属工具与长篇 `SKILL.md`，文件会跨多个顶层目录散落，卸载或新增专员必须同时改动多处目录。
- **引入图数据库和 Web 框架作为硬依赖**。图数据库提供丰富的图查询。现阶段只需要少量索引候选和局部邻接，单文件 SQLite 足以表达这些操作。`GraphStore` 保留独立替换存储的入口。
- **沿用宿主 Shell 加命令词拦截**。这种做法容易访问宿主依赖。工作区同样运行应用，要把命令限制在快照和资源边界内，因此复用本机 Docker 引擎。内置镜像覆盖 Python 标准库，其他项目运行环境需要单独提供。
- **A2A Agent Card 配合目录服务**。适合与异构代理互操作。当前设计需要同一空间观察实绩和定向协作，Redis Streams 让两类事件共用已有的存储、租约和恢复机制。房间使用 Human Agent 的消息契约。 [A2A Agent Discovery](https://a2a-protocol.org/latest/topics/agent-discovery/) · [Redis Streams](https://redis.io/docs/latest/develop/use-cases/streaming/redis-py/)
- **由宿主机 cron 调用复盘接口**。部署简单，难以读取应用是否空闲和跟踪两项作业的状态。应用内用 APScheduler 触发，SQLite 保留应用回执。 [APScheduler](https://apscheduler.readthedocs.io/en/3.x/userguide.html)
- **在非 Git 目录自建临时目录拷贝与覆盖回写机制**。对未建仓目录无需创建 `.git` 即可落盘单次改动，但无法复用 Git 提交链表达小脑串行接力、并行三方合并与冲突定位，也难以与原子引用锁快进合并统一。写与验收流程改为经脊髓审批引导建立本地 Git 基线提交，在 `.git/info/exclude` 隔离敏感与运行态路径后统一走 `WorktreeManager`。

## Consequences

- **收益**：核心微内核可在纯内存字典桩与假模型下毫秒级完成全链路单测；新增手脚只需往 `organs/` 放入一个新文件夹，更换数据库或模型驱动只需在 `adapters/` 下平级新建子文件夹并修改 `bootstrap/` 一处装配代码；自带零第三方依赖的实时网页脑图看板开箱即跑。
- **代价**：子包数量比平铺脚本略多，新增跨层能力时需先在 `contracts/` 与 `ports/` 明确数据信封与协议签名，不能图省事跨层硬塞私有字段。

## 2026-12-06 专员 CLI、工作树与协作编排

### 设计目标

- 《Human Agent 类脑设计图解 2.0》第 1–3 页把意图理解和执行分给总管与专员。专员独立执行，同一会话仍可继续对话，工作产物和步骤留在任务详情。
- 第 4–5 页把学习和批准交给可核对的结果。外部 CLI 提供编辑和终端操作，应用验收提交、审批合并，并按测试退出码与审批决定记账。
- 专员模块实现说明书补充了独立工作树、依赖编排、协作备忘和夜间画像。编排属于单工作区内部执行，跨实例通信继续使用既有 Redis Streams。

### 当前实现

- **入口**。工作台和终端对话照常输入需求。模型通过 `dispatch_organ` 派给单个专员，通过 `dispatch_plan` 提交有依赖或并行的多专员工单。三只外部专员由 `bootstrap/app.py` 装配独立驱动，并登记各自的器官节点。原有代码和检索专员仍通过 LangGraph 执行。编排中的检索步骤使用前序提交的只读工作树，并关闭文件写入和执行命令工具。
- **本机 CLI**。驱动先检查可运行的绝对路径。可用 `HUMAN_AGENT_<CODEX|CLAUDE|OPENCODE>_BIN` 指定路径，并用同一前缀的 `MODEL`、`BASE_URL`、`API_KEY` 指定模型和本机网关。默认复用项目的 `OPENAI_*` 配置。Claude 守卫依赖 2.1.295 起支持的 `onFailure: block`，OpenCode 驱动使用 2.x 命令和协议。
- **进程边界**。macOS 外层沙箱为 CLI 进程树限制文件读取、工作树写入和回环端口。Codex 由这个边界承担权限约束，避免本机版本再次应用内层 Seatbelt 策略时失败。Claude 的私有配置加载 `PreToolUse`，在实际工具调用前使用应用生成的脊髓规则，并在 Hook 故障时拦截。OpenCode 在专属回环端口运行带认证的本地服务。原始流写入 `data/logs/<task_id>_cli.jsonl`，任务卡接收简短步骤。
- **Git 与验收**。`WorktreeManagerPort` 提供 `has_baseline`、`inspect_baseline_bootstrap` 与 `bootstrap_baseline`。单 CLI 写工单（`CliSubAgentRuntime`）和含修改或验收命令的编排（`CerebellumOrchestrator`）在缺少基线提交时，先用临时 `GIT_DIR` 无损预检工作区候选文件，再经 `SpinalGuard` 的 `init_git_baseline` 规则挂起等待批准；批准后在锁内初始化 `main` 分支（或沿用已有空分支）、向 `.git/info/exclude` 写入运行态与敏感目录排除规则、创建初始基线提交（支持空目录 `--allow-empty` 及无索引快进），随后当场创建工作树继续执行。写操作在 `.human-agent-worktrees/` 下的任务分支落盘。Git 操作禁用仓库 Hook，并拒绝配置了外部过滤器、合并驱动或配置包含的仓库。程序在提交时检查工单范围，使用确定提交的干净快照运行既有 Docker 验收。审批看到分工、修改文件、提交号和退出码，也可以在审批前预览补丁。主分支只在明确批准后快进。程序锁定当前 Git 引用和索引，再检查目标提交、操作者的修改和同名忽略文件。
- **协作编排**。`CerebellumOrchestrator` 按依赖校验和分批派单。下游工作树继承上游提交，分支汇合时在临时工作树集成。冲突可交给参与的写专员解决，再以工作树和验收结果判断。验收失败可回打上游的工作树和 CLI 会话，并按上限重跑受影响的步骤。SQLite 保存步骤状态，`.human-agent/collab/<plan_id>/board.md` 是原子刷新的简报。各步骤通过专属备忘文件更新简报，工作台显示状态、范围、备忘和补丁。
- **战绩与画像**。SQLite 保存执行退出码、测试结果、合并决定、耗时和步骤领域。手动复盘与 APScheduler 共用同一入口。统计、画像、突触与已处理回执在同一 SQLite 事务内写入。经过验收的串行组合连续成功三次才进入模型的复用上下文。规则以“以后前端都优先给 OpenCode”这样的明确指令写入，可按领域覆盖派单并锁定画像。修改器官 `SKILL.md` 后，启动、下一轮对话或夜间同步会更新并锁定其画像。聊天中的明确派单偏好单独保存。

### 失败行为与旧库

- 缺少 CLI、模型配置或本机沙箱时，任务返回对应的检查提示。非 Git 工作区及尚无提交的空 Git 仓库均支持只读快照检查；写与验收任务在拒绝 `init_git_baseline` 时不落盘 `.git`、不扣减专员客观战绩并将任务标为 `cancelled`，后续重试可再次发起审批。位于上层 Git 仓库子目录、游离 `HEAD`、含非忽略嵌套 `.git` 仓库或超出候选文件上限的目录直接返回可操作错误。超时会终止任务进程组，隔离失败、未通过验收、拒绝合并审批或分支变化会留下可检查的任务分支。
- 单专员请求材料时保存会话和工作树。同一话题补充材料后可继续。编排步骤缺少材料时保留现场，并提示补齐后重新提交编排。服务重启把未完成的运行和审批标为中断，保留回执和已完成的步骤。
- SQLite 使用幂等建表。`OrganResult` 与 `SubAgentRunOutput` 的 `baseline_approved` 带默认值 `None`，`ChatApproval` 沿用既有表结构持久化双阶段审批记录。复制实际旧库验收时，节点、突触、对话与会话计数一致，`PRAGMA integrity_check` 返回 `ok`。

### 实测证据

- Phase 1 在独立临时 Git 仓库，用 Codex 0.174.0-alpha.17、Claude Code 2.1.337 和 OpenCode 2.4.5 实测编辑、流式进度、日志卸载、Docker 验收、拒绝与批准。拒绝时目标提交保持原值，批准后目标分支指向已验收提交。另用真实 Claude 验证了 `PreToolUse` 拦截。
- Phase 2 用真实 Claude Code 与 OpenCode 分别跑通并行和串行。并行步骤写入协作备忘，统一验收退出码为 0，从网页批准合并并刷新核对。串行测试第一次失败后，原 Claude 会话续修、OpenCode 重新验收，统一审批后合并。
- Phase 3 用真实模型和两只 CLI 连续取得三次成功回执，手动复盘后协作链路转为启用。拒绝一次合并后，Claude Code 的前端突触权重从 0.8875 降为 0.71。OpenCode 的手工画像跨定时复盘和同夜重启保留，未点名的后续前端任务实际派给了 OpenCode。临时工作区的定时复盘在北京时间 14:54:19 触发，SQLite 只写一次成功回执。
- 复核命令为 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`，全量 200 项通过（跳过 13 项可选外部服务实测），覆盖原有案例、非 Git / 空目录 / 空分支基线引导、拒绝重试、嵌套仓库拦截、丢失材料、跨话题、架构门禁、Git 合并保护和旧 SQLite 续跑。另在全新非 Git 临时工作区（含 `.env`、`left.py`、`right.py`）通过实际本机端口与配置的 GLM 模型复验：首轮拒绝 `init_git_baseline` 后 `.git` 未落盘且任务标为 `cancelled`；次轮批准初始化后自动排除 `.env` 与 `data/` 建立基线，真实 Codex 与 OpenCode 并行修改、通过刷新核对双阶段审批状态，批准合并后主分支快进且 `git status` 干净。`web/` 使用 `npm --prefix web run build` 通过类型与产物构建。

## 2026-12-06 专员精选上下文包（TaskContextPack）

### 设计目标

- 《Human Agent 类脑设计图解 2.0》第 1–3 页要求总管维护局部激活和短对话窗，专员在独立环境执行；第 3 页定义神经元只存简短规矩与模板文件地址，由手脚按地址读取。
- 在保持专员上下文隔离、不向专员倾倒全量聊天记录的前提下，避免仅靠总管在 `organ_instruction` 中手工转述而遗漏用户原话细节、已选中的偏好规矩与模板路径、当前事项一句话目标及同话题近期产物路径。

### 当前实现

- **入口与责任边界**。`contracts/` 定义 `HabitContextItem` 与 `TaskContextPack`，挂载于 `OrganTicket.context_pack` 和 `LimbPlan.context_pack`，`ports/subagent_runtime.py` 的 `SubAgentRuntime.run_task` 接收可选 `context_pack`。`SupervisorBrain` 在 `DISPATCH_ORGAN` 与 `DISPATCH_PLAN` 入口由程序从 `DesktopSnapshot`、选中的 `applied_habit_ids`（含本轮刚录入的偏好）及同会话同话题任务记录中确定性组装背景包，零额外模型调用，渲染正文上限 1200 字。`CerebellumOrchestrator` 向子步骤透传 `plan.context_pack`。
- **隔离与权限边界**。跨实例 `ASK_PEER` 工单的 `context_pack` 恒为 `None`，发往共享空间的始终只有经人工审批的 `instruction`。`LangGraphSubAgentRuntime` 在非外援任务的首条用户消息追加只读参考背景段，并写入 `*_react_trace.json`；只读判定、原样命令提取与目标输出路径校验仍仅针对本轮 `user_request` 与工单结构化字段，不扫描历史摘录。`CliSubAgentRuntime` 仅在无 `cli_session_id` 的首次执行中拼入参考背景；携带 `cli_session_id` 续跑（补充材料或小脑验收回打）时跳过重复注入。

### 失败行为与旧数据迁移

- 首轮简单工单若背景与 `instruction` 完全重合，渲染结果为空，`context_pack` 保持 `None`，不增加额外提示体积。同会话内不同 `topic_id` 的任务产物互不混入。
- 新增契约字段均带默认值。`SupervisorBrain` 恢复 `pending_cli_topics` 快照时兼容缺少 `context_pack` 的旧 SQLite 会话记录，存在字典快照时还原为 `TaskContextPack` 与 `HabitContextItem` 实例。

### 验证方式与实测证据

- 单测 `tests/test_task_context_pack.py` 覆盖偏好与 `doc_path` 下发、同话题产物过滤、跨话题隔离、`ask_peer` 零注入、LangGraph 历史“只读”字样不误拦本轮写文件、CLI 会话续跑与小脑回打跳过重复注入、`dispatch_plan` 偏好解析，以及旧 SQLite 快照恢复；`tests/test_architecture_guardrails.py` 校验包边界。执行 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v` 全量 183 项通过（跳过 13 项可选外部服务实测）。
- 2026-12-06 在独立临时工作区用配置的真实 GLM 模型完成两轮连续任务复验：首轮录入“末行写版本代号 Aurora”偏好并依据 `notes/sprint.md` 生成 `reports/weekly.md`；次轮仅用指代词要求“把刚才生成的那份周报补一条依赖升级风险提示并更新原文件”，`task_*_react_trace.json` 核实专员自动收到包含用户原话、`current_goal`、已召回偏好、`本话题近期关联文件：reports/weekly.md` 及上一轮结论摘要的 `context_pack`，并原地更新文件保留三段式与末行代号。
