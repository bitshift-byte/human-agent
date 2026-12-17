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

- 《Human Agent 类脑设计图解 2.0》第 1–3 页要求总管按需使用简短上下文，切换话题时收起旧话题的细节，长资料由专员按路径读取。会话记忆规格定义误分桶后的回查与跨会话续聊。第 4–5 页的学习与审批要求仍由可核对的结果和程序门禁承担。 [本会话回查规格](../../../../docs/SPEC_大脑上下文记忆_话题目录与主动回查机制.md) · [跨会话回查规格](../../../../docs/SPEC_跨会话情景记忆与渐进式回查架构.md)

#### 当前实现

- `SupervisorBrain` 在组装 `DesktopSnapshot` 时经 `ConversationStore` 补入 `recent_sessions`。目录最多展示三个其他会话，每条标题和结论分别最多 24 字与 48 字，优先选取该会话最近的有效结论或产物轮次，跳过末尾未完成的尝试与纯报错回执。模型在独立新问题中忽略目录，纯问候时隐藏目录。本会话保留当前话题短窗和最多五个其他话题的摘要。
- `recall_conversation` 默认先查本会话内存桶，再查本会话 SQLite，最后回查本工作区的其他会话。未指定话题时跳过已显示的短窗内容，持久化查询仍可检索长答复被截去的部分。`scope=session` 限制在本会话，`scope=workspace` 或明确指定其他会话时直接查指定范围。同会话可切回已知话题，其他会话的命中摘录挂在当前话题桶。迟到的专员结果仍归入原任务的会话、话题与请求。
- SQLite 以 `workspace_turns.sequence` 关联 `workspace_turns_fts.rowid`。索引复用图谱检索的中文双字分词，覆盖用户词项、结论和产物路径。排序考虑完整短语、英文词项命中数（含会话标题）、去除通用词后的双字词元覆盖、有效交付或任务产物、字段加权 BM25 和轮次时序。页码、日期以及含数字或特殊符号的标识符按正文与路径字面校验，当前输入明确给出的数字编号在工具参数省略时仍生效。索引接收已回复且处理完毕的实质轮次，持久化的专员结论可在聊天汇报前参与回查，纯寒暄、回查道歉、纯运行崩溃提示和空工单回执被过滤。 [SQLite FTS5](https://www.sqlite.org/fts5.html)
- 每轮最多回查两次，按范围、来源会话、话题和归一化关键词去重。冷启动的模糊追问可在关键词未命中时展示近期记录供核对。候选仅供当轮参考，命中的条目才持久化并支持接续派单。每个话题保留最多三条笔记，每条摘录最多 600 字，携带来源会话、时间和至多五个产物路径。同一来源会话的不同命中轮次可以同时挂载。
- 当前话题的回查产物与近期任务产物共用 `TaskContextPack.recent_artifacts` 的五条路径上限。专员按工单权限读取文件，跨实例 `ASK_PEER` 的 `context_pack` 保持 `None`。回查未命中或存储异常时，请用户补充具体材料。用户明确要求查找时，可以放行检索专员的 `inspect` 工单。运行时对该工单移除写文件和命令工具。读取异常记日志并允许下一轮重试，`DESKTOP_ASSEMBLED` 事件记录回查结果。

#### 旧数据与验证

- SQLite 打开会话库时建表并在事务中回填未索引的合格轮次。后续轮次和索引在同一事务中更新或回滚。回查笔记沿用原会话快照，缺少 `source_session_id` 或 `artifact_paths` 的旧笔记分别恢复为 `None` 和空列表。
- 2026-12-06 使用 SQLite 只读连接备份实际 `data/brain.db`，在临时副本完成回填。33 轮对话原样保留，29 轮进入索引。第 1、15 轮是寒暄，第 32、33 轮是回查道歉和反问。三组查询 `优化`、`项目优化建议`、`优化任务` 均把第 30 轮报告 `data/logs/task_1f51ed3ebbb44bd5_report.md` 排在首位。重复打开副本后索引一致，`PRAGMA integrity_check` 返回 `ok`。
- 同日使用项目配置的真实 GLM 通过独立工作区的 `/api/chat` 复验。检索专员生成 `data/logs/optimization_review.md`，新会话调用一次 `recall_conversation` 并答出全量扫描与列表去重两项优化。重启服务后，后续工单通过 `TaskContextPack` 带入原报告路径，专员轨迹记录 `read_file_slice` 实际读取报告和 `catalog.py`。第三个会话直接解释二分查找，事件中回查次数和挂载数均为 0。
- 在实际端口打开工作台，观察报告生成的在途步骤并预览产物。续聊任务执行期间刷新，页面恢复了任务状态与报告读取步骤。拒绝测试审批后，刷新可见已拒绝和任务取消状态，目标文件未生成。浏览器控制台记录的错误数为 0。
- 同会话历史复验覆盖 HTML 追问被误分到空桶后切回原话题，以及早期审批记录挂载到培训提纲话题后跨重启恢复。另有自动化用例覆盖范围隔离、事务重试、迟到结果、短窗外细节和只读查找。`env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v` 执行 222 项，默认环境跳过 13 项可选实测，启用一次性 Redis 7 和 Docker 后 222 项全部通过。 [回查测试](../../../../tests/test_context_recall.py) · [AST 门禁](../../../../tests/test_architecture_guardrails.py)

### 共享协作与排程

- 对照 PDF 第 6–7 页。共享空间由局域网 mDNS 发现或加密 WebSocket 房间中继承载，Ed25519 签名名片确定身份，公开名片和受控的验证回执供同伴观察。公开事件只包含实例、类别和编号。可证明的工程、测试和报告由工具回执分类，数据分析可从经结构校验的 SVG、CSV 或 TSV 产物分类。 [局域网协作和加密中继](2026-12-07-desktop-peer-transports.md)
- 定向协作使用原生 `ask_peer`。审批绑定选定实例、发送正文、所需材料和专长。程序用查询相关度与本地口碑排名，明确点名时只用点名范围。入站任务复用 LangGraph，只读本实例公开的资料目录。已开始任务的可核对超时或中断降低口碑，正常咨询文本保持中性，只有可核对的结果增加口碑。
- 本地 SQLite 按房间哈希对回执和节点分区，重复回执去重。每日归档才把发现投影为概念到同伴的突触。无名片专长经过两次独立验证形成。默认初始分 0.55，奖励 0.08，惩罚 0.25。低于 0.48 且闲置 30 天的连接到期，新验证保留旧边历史并可建立后续边。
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

- **在新会话预载上一个会话的末轮**。可以直接接上省略主语的追问，每个独立新问题也会继承无关详情。近期目录把历史正文留到主动回查时装入。
- **为每轮加载远程语义向量**。语义向量适合处理关键词改写，配置的网关当前缺少远程嵌入接口。已有 SQLite 索引可离线完成会话隔离、字面校验和存量回填，近似中文检索由双字切分补足。
- **按层平铺单文件（如 `adapters/sqlite_graph.py`、`organs/search_eyes.py`） + 顶层集中存放 `skills/`**：初期文件数略少，但一旦单个驱动拆出 `schema.sql`、分词器或重试器，或专员附带专属工具与长篇 `SKILL.md`，文件会跨多个顶层目录散落，卸载或新增专员必须同时改动多处目录。
- **引入图数据库和 Web 框架作为硬依赖**。图数据库提供丰富的图查询。现阶段只需要少量索引候选和局部邻接，单文件 SQLite 足以表达这些操作。`GraphStore` 保留独立替换存储的入口。
- **沿用宿主 Shell 加命令词拦截**。这种做法容易访问宿主依赖。工作区同样运行应用，要把命令限制在快照和资源边界内，因此复用本机 Docker 引擎。内置镜像覆盖 Python 标准库，其他项目运行环境需要单独提供。
- **A2A Agent Card 配合目录服务**。适合与异构代理互操作。当前设计需要同一空间观察实绩和定向协作，Redis Streams 让两类事件共用已有的存储、租约和恢复机制。房间使用 Human Agent 的消息契约。 [A2A Agent Discovery](https://a2a-protocol.org/latest/topics/agent-discovery/) · [Redis Streams](https://redis.io/docs/latest/develop/use-cases/streaming/redis-py/)
- **让并行专员互发消息协商接口**。能即时对齐字段名，但每个专员的上下文随对话轮次增长，两只手容易互相客套或循环确认，跨运行时（LangGraph 与外部 CLI 子进程）也需要另一套进程间通道。黑板只有文件读写，任何能读写文件的执行器都能参与，条目留在 SQLite 里可复盘。
- **由宿主机 cron 调用复盘接口**。部署简单，难以读取应用是否空闲和跟踪两项作业的状态。应用内用 APScheduler 触发，SQLite 保留应用回执。 [APScheduler](https://apscheduler.readthedocs.io/en/3.x/userguide.html)
- **在非 Git 目录自建临时目录拷贝与覆盖回写机制**。对未建仓目录无需创建 `.git` 即可落盘单次改动，但无法复用 Git 提交链表达小脑串行接力、并行三方合并与冲突定位，也难以与原子引用锁快进合并统一。写与验收流程改为经脊髓审批引导建立本地 Git 基线提交，在 `.git/info/exclude` 隔离敏感与运行态路径后统一走 `WorktreeManager`。

## Consequences

- 会话库为每个合格轮次额外保存 FTS5 词项。目录和摘录保持固定上限，术语改写跨度较大时仍需要更具体的关键词或来源会话。
- **收益**：核心微内核可在纯内存字典桩与假模型下毫秒级完成全链路单测；新增手脚只需往 `organs/` 放入一个新文件夹，更换数据库或模型驱动只需在 `adapters/` 下平级新建子文件夹并修改 `bootstrap/` 一处装配代码；自带零第三方依赖的实时网页脑图看板开箱即跑。
- **代价**：子包数量比平铺脚本略多，新增跨层能力时需先在 `contracts/` 与 `ports/` 明确数据信封与协议签名，不能图省事跨层硬塞私有字段。

## 2026-12-06 专员 CLI、工作树与协作编排

独立桌面 Phase 1 引入内置专员和目录快照。本节描述 Git 与传统 CLI 路径。 [桌面版内置专员和目录快照](2026-12-07-desktop-standalone-worktrees.md)

### 设计目标

- 《Human Agent 类脑设计图解 2.0》第 1–3 页把意图理解和执行分给总管与专员。专员独立执行，同一会话仍可继续对话，工作产物和步骤留在任务详情。
- 第 4–5 页把学习和批准交给可核对的结果。外部 CLI 提供编辑和终端操作，应用验收提交、审批合并，并按测试退出码与审批决定记账。
- 专员模块实现说明书补充了独立工作树、依赖编排、协作备忘和夜间画像。编排属于单工作区内部执行，跨实例通信通过局域网发现或房间中继传输。 [局域网协作和加密中继](2026-12-07-desktop-peer-transports.md)

### 当前实现

- **入口**。工作台和终端对话照常输入需求。模型通过 `dispatch_organ` 派给单个专员，通过 `dispatch_plan` 提交有依赖或并行的多专员工单。三只外部专员由 `bootstrap/app.py` 装配独立驱动，并登记各自的器官节点。原有代码和检索专员仍通过 LangGraph 执行。编排中的检索步骤使用前序提交的只读工作树，并关闭文件写入和执行命令工具。
- **本机 CLI**。驱动先检查可运行的绝对路径。可用 `HUMAN_AGENT_<CODEX|CLAUDE|OPENCODE>_BIN` 指定路径，并用同一前缀的 `MODEL`、`BASE_URL`、`API_KEY` 指定模型和本机网关。默认复用项目的 `OPENAI_*` 配置。Claude 守卫依赖 2.1.295 起支持的 `onFailure: block`，OpenCode 驱动使用 2.x 命令和协议。
- **进程边界**。macOS 外层沙箱为 CLI 进程树限制文件读取、工作树写入和回环端口。Codex 由这个边界承担权限约束，避免本机版本再次应用内层 Seatbelt 策略时失败。Claude 的私有配置加载 `PreToolUse`，在实际工具调用前使用应用生成的脊髓规则，并在 Hook 故障时拦截。OpenCode 在专属回环端口运行带认证的本地服务。原始流写入 `data/logs/<task_id>_cli.jsonl`，任务卡接收简短步骤。
- **Git 与验收**。`WorktreeManagerPort` 提供 `has_baseline`、`inspect_baseline_bootstrap` 与 `bootstrap_baseline`。单 CLI 写工单（`CliSubAgentRuntime`）和含修改或验收命令的编排（`CerebellumOrchestrator`）在缺少基线提交时，先用临时 `GIT_DIR` 无损预检工作区候选文件，再经 `SpinalGuard` 的 `init_git_baseline` 规则挂起等待批准；批准后在锁内初始化 `main` 分支（或沿用已有空分支）、向 `.git/info/exclude` 写入运行态与敏感目录排除规则、创建初始基线提交（支持空目录 `--allow-empty` 及无索引快进），随后当场创建工作树继续执行。写操作在 `.human-agent-worktrees/` 下的任务分支落盘。Git 操作禁用仓库 Hook，并拒绝配置了外部过滤器、合并驱动或配置包含的仓库。程序在提交时检查工单范围，使用确定提交的干净快照运行既有 Docker 验收。审批看到分工、修改文件、提交号和退出码，也可以在审批前预览补丁。主分支只在明确批准后快进。程序锁定当前 Git 引用和索引，再检查目标提交、操作者的修改和同名忽略文件。
- **协作编排**。`CerebellumOrchestrator` 按依赖校验和分批派单。下游工作树继承上游提交，分支汇合时在临时工作树集成。冲突可交给参与的写专员解决，再以工作树和验收结果判断。验收失败可回打上游的工作树和 CLI 会话，并按上限重跑受影响的步骤。SQLite 保存步骤状态，`.human-agent/collab/<plan_id>/board.md` 是原子刷新的简报。有下游依赖的步骤通过专属备忘文件更新简报，工作台显示状态、范围、备忘和补丁。并行步骤通过看板对齐。调度器每 0.15 秒采集新增行，写入 `limb_plan_notes` 后原子刷新简报。单条备忘上限 800 字，看板保留最近 20 条，同伴重写文件不会产生重复条目。内置专员通过 `read_collab_board` 读取看板，上游可调用 `post_collab_note`。外部 CLI 的工单为上游提供专属备忘路径，为各步骤提供只读看板路径。内置专员的串行组合也进入协同习惯学习，`COMBO_ORGAN_LABELS` 提供名称，单专员战绩画像仍只统计三只外部 CLI。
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

- **入口与责任边界**。`contracts/` 定义 `HabitContextItem` 与 `TaskContextPack`，挂载于 `OrganTicket.context_pack` 和 `LimbPlan.context_pack`，`ports/subagent_runtime.py` 的 `SubAgentRuntime.run_task` 接收可选 `context_pack`。`SupervisorBrain` 在 `DISPATCH_ORGAN` 与 `DISPATCH_PLAN` 入口从 `DesktopSnapshot`、选中的 `applied_habit_ids`、同话题任务记录和已挂载回查笔记组装背景包。组合后的产物路径最多五条，渲染正文上限 1200 字。`CerebellumOrchestrator` 向子步骤透传 `plan.context_pack`。
- **隔离与权限边界**。跨实例 `ASK_PEER` 工单的 `context_pack` 恒为 `None`，发往共享空间的始终只有经人工审批的 `instruction`。`LangGraphSubAgentRuntime` 在非外援任务的首条用户消息追加只读参考背景段，并写入 `*_react_trace.json`；只读判定、原样命令提取与目标输出路径校验仍仅针对本轮 `user_request` 与工单结构化字段，不扫描历史摘录。`CliSubAgentRuntime` 仅在无 `cli_session_id` 的首次执行中拼入参考背景；携带 `cli_session_id` 续跑（补充材料或小脑验收回打）时跳过重复注入。

### 失败行为与旧数据迁移

- 首轮简单工单若背景与 `instruction` 完全重合，渲染结果为空，`context_pack` 保持 `None`，不增加额外提示体积。同会话内不同 `topic_id` 的任务产物互不混入。
- 新增契约字段均带默认值。`SupervisorBrain` 恢复 `pending_cli_topics` 快照时兼容缺少 `context_pack` 的旧 SQLite 会话记录，存在字典快照时还原为 `TaskContextPack` 与 `HabitContextItem` 实例。

### 验证方式与实测证据

- 单测 `tests/test_task_context_pack.py` 覆盖偏好与 `doc_path` 下发、同话题产物过滤、跨话题隔离、`ask_peer` 零注入、LangGraph 历史“只读”字样不误拦本轮写文件、CLI 会话续跑与小脑回打跳过重复注入、`dispatch_plan` 偏好解析，以及旧 SQLite 快照恢复；`tests/test_architecture_guardrails.py` 校验包边界。执行 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v` 全量 183 项通过（跳过 13 项可选外部服务实测）。
- 2026-12-06 在独立临时工作区用配置的真实 GLM 模型完成两轮连续任务复验：首轮录入“末行写版本代号 Aurora”偏好并依据 `notes/sprint.md` 生成 `reports/weekly.md`；次轮仅用指代词要求“把刚才生成的那份周报补一条依赖升级风险提示并更新原文件”，`task_*_react_trace.json` 核实专员自动收到包含用户原话、`current_goal`、已召回偏好、`本话题近期关联文件：reports/weekly.md` 及上一轮结论摘要的 `context_pack`，并原地更新文件保留三段式与末行代号。

## 2026-12-08 动态专员、统一验收与追派

### 设计目标

《Human Agent 类脑设计图解 2.0》第 1–5 页规定总管维护轻量图谱、手脚在独立环境执行、运行结论回到总管，以及现实结果和脊髓硬规则分别负责学习与安全。动态专员规格把这些约束扩展到声明式角色、人工管理、试用晋升和多轮追派。

### 入口与责任边界

- 对话明确要求创建角色时，大脑提交声明式提议。工作台使用 `/api/organs` 创建、编辑手册并调整生命周期。这两条入口委托 `DynamicOrganManager` 校验模板、字段和配额。工作区手册位于 `.human-agent/organs/<organ_id>/SKILL.md`。桌面版保存在应用私有目录。手册内容在执行时读取，文件访问沿用项目的目录固定和防链接机制。
- `SQLiteDynamicOrganStore` 在同一写事务内更新专员规格、图谱节点、归属突触与验收回执。试用与正式专员热接入总管和小脑。只读角色绑定受限工具集，工程与可选外部 CLI 复用原执行器。Git 工作树检查和合并都拒绝受保护路径的变更。合并审批引用的提交和目标版本由程序核对。 [SQLite 写事务](https://sqlite.org/lang_transaction.html)
- `SupervisorBrain` 使用限长的 `OrganReportPacket` 复核专员结果，并向用户总结、追问材料、继续同一专员或转派。同一任务保留一张任务卡及各轮回执。未合并的工作树和 CLI 会话可以续用。已合并的任务使用程序回执确认交付。终端原始输出和工具轨迹留在执行日志中。复核工单接收状态、简短结论、产物位置及经过过滤的可交付正文。
- 自动生成先检查当前是否存在可用垂直专员，再检查任务是否确有多步执行、模板权限、5 个试用和 20 个可路由角色的配额及同一领域淘汰后 24 小时冷却。用 `HUMAN_AGENT_AUTO_SPAWN_ORGAN` 配置 `auto`、`confirm` 或 `off`。自动绑定外部 CLI 要求显式开启 `HUMAN_AGENT_AUTO_SPAWN_CLI=1` 且对应运行器可用。
- 可塑性以根任务和实际执行专员为单位结算。写工单根据实际改动、退出码、指定验收和批准后的合并结果计分。追派成功使用折减奖励，明确纠正只回写相应的已交付回执。图谱的试用探索补偿在已有命中时附加。夜间整理沿用现有 APScheduler 和本地时区，按同夜标识衰减，将无活跃角色转为休眠或归档，并在一次事务中收敛重复项。
- Web 工作台按内置、正式、试用及休眠与淘汰显示专员。任务卡只显示当前状态和追派提示。运行详情可回看每轮指令和结论。

### 失败行为与旧数据

- 审批拒绝、脊髓违规、连续同错和两次追派上限由总管在采纳模型动作前处理。模型审阅超时或解析失败时通过总管发送程序回执。合并失败以工作树结果为准。正处于审批或复核的任务继续显示状态。
- 动态提案超配额或权限不匹配时继续使用可用内置专员。操作手册缺失或不可读时使用一句话定位，运行详情提醒修复。常规 SQLite 或文件写入失败回滚规格和图谱，并在条件允许时恢复手册旧内容。这次实现的文件替换补偿覆盖进程可处理的异常。
- 数据库启动用 `CREATE TABLE IF NOT EXISTS` 添加 `dynamic_organs` 及 `dynamic_organ_outcomes`。任务及睡眠回执的新增字段均有默认值。已淘汰节点与突触保留历史，复活创建新的有效归属突触。
- 真实 Git 验收发现，目标工作区不再干净时，旧的提前退出路径会遗留引用锁。退出前让 Git 中止引用事务。在正式更新前刷新隔离索引的文件状态，支持工作区恢复干净后的下一次批准。

### 改动文件

- 契约与端口为 `human_agent/contracts/{__init__,decision_models,dynamic_organ_models,graph_models}.py` 与 `human_agent/ports/{__init__,dynamic_organ_store,llm_client,subagent_runtime}.py`。
- 核心为 `human_agent/core/dynamic_organs/{__init__,gap,manager,nightly,plasticity}.py`、`human_agent/core/supervisor/{brain_loop,organ_review}.py`、`core/activation/spreader.py`、`core/orchestration/cerebellum.py`、`core/plasticity/scorer.py` 和 `core/spinal_guard/guard.py`。
- 持久化和夜间整理为 `human_agent/adapters/storage/sqlite/{__init__,dynamic_organs,store}.py`、`human_agent/adapters/storage/sqlite/schema.sql`、`human_agent/adapters/sleep/{__init__,dynamic_specialists}.py` 和 `human_agent/adapters/sleep/consolidator/worker.py`。
- 执行器与装配为 `human_agent/adapters/llm/openai_compat/{client,prompt_codec}.py`、`human_agent/adapters/subagent_runtime/langgraph_runner/{code_runtime,evidence,runner}.py`、`human_agent/adapters/subagent_runtime/cli_runner/{runtime,sandbox}.py`、`human_agent/adapters/subagent_runtime/command_sandbox/{__init__,workspace}.py`、`human_agent/adapters/subagent_runtime/worktree.py`、`human_agent/organs/dynamic/{__init__,organ}.py`、`human_agent/organs/cli_hands/__init__.py`、`human_agent/organs/{search_eyes,code_hands}/organ.py` 和 `human_agent/bootstrap/app.py`。
- Web 和 API 为 `human_agent/dashboard/api/server.py`、`web/src/App.tsx`、`web/src/components/organs/{OrganEditor,OrgansPage}.tsx`、`web/src/components/layout/{CommandPalette,Sidebar,TopBar}.tsx`、`web/src/components/chat/{SpecialistLivePane,TurnItem}.tsx`、`web/src/store/useNeuralStore.ts` 和 `web/src/types/neural.ts`。
- 新增 `tests/{test_dynamic_organs,test_organ_review,test_dynamic_organ_plasticity,test_dynamic_organ_sleep}.py`，扩展 `tests/{test_architecture_guardrails,test_worktree_manager}.py`。

### 验证方式与实测证据

- 逐阶段运行 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`，包含数据库迁移、写入回滚、并行配额、审批回执、验收故障及同夜重启。真实端口另接项目配置的 GLM 和本机隔离沙箱。
- 两个独立 SQLite 工作区在 2026-12-08 14:43:56（Asia/Shanghai）经现有 APScheduler 实际触发。各自保存当晚成功回执，试用权重从 `0.62` 降到 `0.527`。重启并重跑同一夜间日期后均保持 `0.527`。
- 真实试用工单首轮退出码 `1`，大脑保留同一根任务和工作树追派。下一轮退出码 `0`，最终合并前核对主工作区保持原值。批准后合并，摘要由 GLM 在最后一次复核生成。Chrome 刷新后仍从当前会话回放单张任务卡和两轮记录。
- Chrome 用 1440×980 和 390×844 验证专员管理、手册编辑、锁定切换、转试用与转正、淘汰及复活。页面刷新后读回持久化手册和状态。构建用 `npm --prefix web run build`。
- 旧 SQLite 副本通过完整性检查并从独立端口启动。Chrome 手动创建沙箱工程专员，发送单文件写工单。在批准按钮点击前读取目标文件为 `document_state=draft`。审核通过并合并后读取为 `document_state=archived`。网页刷新读回同一批准记录和大脑交付。
- 自动试用专员首次经追派交付后记录 `+0.04`。服务重启后，以同一专员执行另一项独立写工单，一次通过隔离验收并获批准后记录 `+0.08`。SQLite 读回两条成功回执，专员和概念突触均为 `ACTIVE`，权重 `0.74`。
- 第一阶段运行 294 项，跳过 8 项。第二阶段运行 303 项，跳过 8 项。最终命令运行 311 项，303 项通过，8 项按平台或 Docker 配置跳过。另启用真实 Docker 重跑，306 项通过，5 项按平台跳过。AST 架构门禁及前端构建通过。
- 实测使用 LangGraph 内置执行器和 macOS 原生隔离，外部 CLI 绑定覆盖配置与既有执行器自动化用例。夜间自动提议属于规格中的可选能力，实际自动生成入口是当前任务的专员能力缺口。

## 2026-12-10 阶段 0 收口：HCME `memory_fetch` 闭环、`supervisor/` 拆分与 Eval Harness

### 入口与责任边界

- **HCME v2 指针回查闭环**：`contracts/decision_models.py` 新增 `ActionType.FETCH_MEMORY`、`DesktopSnapshot.memory_fetch_available` 与 `BrainDecision.memory_uri`；`adapters/llm/openai_compat/prompt_codec.py` 新增 `MemoryFetchArgs` 与 `memory_fetch` 原生工具编解码；`HippocampalMemoryEngine.is_episode_excluded` 与 `SupervisorBrain` 的 `recall_helpers.fetch_memory_episode` 在调取 `mem://ep/<id>` 原始情景时强制校验用户排除名单（`excluded_episode_ids`），已屏蔽情景返回未找到并关闭后续拉取，未屏蔽情景以 `max_chars=2400` 挂载至 `recalled_notes` 供总管无损复核。
- **`core/supervisor/` 模块拆分**：将 `brain_loop.py` 中的回查/上下文包/指针展开逻辑拆入 `human_agent/core/supervisor/recall_helpers.py`，将审批载荷构造与任务取消收敛拆入 `human_agent/core/supervisor/approval_helpers.py`；两模块通过同包相对导入协作，保持 `SupervisorBrain` 公开接口与 `human_agent.core.supervisor.brain_loop` 日志命名不变，满足 AST 零耦合门禁。
- **回归评测门禁**：`scripts/eval_harness.py` 提供 15 题离线确定性评测（覆盖 HCME 压缩/指针展开/排除、72h 与双时态 PPR、脊髓拦截/会话白名单/取消、工具编解码与缺材防护、动态专员边界与旧库迁移）及 `--mode live` 真实模型端到端用例，支持 `--baseline` 回归比对并在 `pass_rate` 下降或任一原通过用例失败时返回非零退出码；报告默认写入 `data/logs/eval/latest.json`。

### 验证方式与实测证据

- 离线评测：`env -u OPENAI_API_KEY .venv/bin/python scripts/eval_harness.py --mode offline`（15/15 通过，HCME 上下文装配耗时 `< 80ms`）；回归测试：`tests/test_eval_harness.py` 与 `tests/test_hcme_memory_engine.py`。
- 全量单元测试：`env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v` 与前端 `cd web && npx tsc --noEmit && npm run build`。

## 2026-12-10 阶段 1 外部能力接入：MCP Client、`agentskills.io` 与内置联网检索

### 入口与责任边界

- **MCP Client 适配器（`human_agent/adapters/mcp/`）**：`JSONMCPConfigStore` 原子读写 `.human-agent/mcp_servers.json`（桌面模式为应用数据目录），并对含 `authorization`/`token`/`key`/`secret` 的头与环境变量脱敏；`MCPClientManager` 复用官方 `mcp` SDK（`stdio_client` / `streamable_http_client`）缓存工具并判定 `read_only`（基于 `readOnlyHint`、配置白名单及 `destructiveHint`）；`LangGraphSubAgentRuntime` 仅向非 `peer_review` 且存在已启用 MCP 服务的任务挂载 `mcp_search_tools` 与 `mcp_call_tool`，写/外联工具调用经 `SpinalGuard` 的 `mcp_external_action` 规则挂起待批（默认逐次审批）。
- **`agentskills.io` 开放技能标准（`human_agent/adapters/skills/`）**：`AgentSkillRegistry` 按工作区（`.agents/skills/`、`.human-agent/skills/`）优先于家目录（`~/.agents/skills/`）扫描 `SKILL.md` 与 `references/`、`scripts/`、`assets/`；通过 `skill_search`、`skill_load`、`skill_read_reference` 三层渐进式披露按需加载，禁止 `..` 与符号链接目录逃逸，并支持 `import_to_organ_proposal` 一键导入 `DynamicOrganManager`。
- **内置 `web_search`（`adapters/subagent_runtime/builtin_tools/web_search.py`）**：支持 `TAVILY_API_KEY`、`BRAVE_API_KEY` 与零配置 DuckDuckGo HTML 解析降级；仅向 `research` 工具集暴露，搜索结果经 `_parse_url` 校验后自动加入当前任务的 `fetch_webpage_text` 允许集合，仍受 `web_reader` 的公开 IP 与禁止重定向 SSRF 保护。
- **HTTP API 与工作台 UI**：`DashboardServer` 暴露 `/api/mcp/servers*` 与 `/api/skills*`；`web/src/components/organs/` 新增 `SkillsPanel.tsx`、`McpServersPanel.tsx` 并在 `OrgansPage.tsx` 提供三标签切换。

### 验证方式与实测证据

- 集成测试：`tests/test_mcp_integration.py`（真实 `FastMCP` stdio Server、审批拦截与 HTTP CRUD）、`tests/test_agent_skills.py`、`tests/test_web_search.py`、`tests/test_architecture_guardrails.py`。
- 18 题离线评测：`env -u OPENAI_API_KEY .venv/bin/python scripts/eval_harness.py --mode offline` 与全量 `unittest discover -s tests -v` + `web` 构建。

## 2026-12-10 阶段 2 程序性技能自学习与睡眠预编译（Trajectory Distillation + Sleep-time Compute）

### 设计目标与既有实现边界

- **设计目标**：让夜间/手动睡眠复盘从"仅提炼声明式 `HABIT` 偏好"演进为兼顾 **程序性工作流沉淀（`SKILL.md`）** 与 **工作区上下文预编译** 的双引擎闭环，并严格以确定性程序准入闸门（Admission Gate）防范退化覆写。
- **既有代码边界**：`SleepConsolidator` 原先只消费 `neural_events.jsonl` 提炼习惯并整理动态专员信用；`HippocampalMemoryEngine.consolidate()` 仅强化多次召回的情景稳定性，尚未从 `*_react_trace.json` 提炼多步工作流或向 `memory.db` 预编译工作区画像。

### 入口与责任边界

- **契约与端口**：`human_agent/contracts/skill_evolution_models.py` 定义 `TraceEvidence`、`SkillDraftProposal` 与 `WorkspaceBrief`（均经 `contracts/__init__.py` 导出）；`SleepReport` 新增带默认值的 `skill_drafts_created` 与 `precompiled_facts`；`human_agent/ports/skill_evolution.py` 定义 `SkillDraftStore` 与 `SkillEvolutionPort`（经 `ports/__init__.py` 导出）。
- **核心纯逻辑**：
  - `human_agent/core/skill_evolution/analyzer.py`（仅依赖标准库与 `contracts`）：`extract_trace_evidence` 解析工具序列、命令清单、`command_result.exit_code`（支持前期非零经后续修复并以 `exit_code == 0` 恢复的成功判定）及归一化错误签名；`evaluate_skill_candidates` 执行双路准入闸门——成功且 `step_count >= 3` 或多工具（`>= 2` 种）轨迹生成 `new_skill` 待审阅草案，同类错误签名在至少 `2` 份失败轨迹复现时生成 `refine_patch` 防坑补丁。
  - `human_agent/core/memory/engine.py` 新增 `collect_project_signals` 与 `store_workspace_brief`（使用基于 `sha256` 的确定性 `ws_map`/`ws_rules`/`ws_pitfalls` 节点与 `record_fact` 双时态失效机制，保持跨进程幂等且支持 `< 80ms` 热启动召回）。
- **适配器、装配、API 与工作台 UI**：
  - `human_agent/adapters/sleep/skill_draft_store.py`（`JSONSkillDraftStore`）：线程安全原子 JSON 持久化，保存 `processed_traces` 回执与 `known_fingerprints` 去重/拒绝记忆；损坏 JSON 启动降级为空态。
  - `human_agent/adapters/sleep/skill_distiller.py`（`TrajectorySkillDistiller`）：仅读未处理轨迹、从不直接覆写现有技能；`approve_draft` 执行严格 `^[a-z0-9][a-z0-9_-]{0,47}$` 目录白名单、符号链接拒绝与 `is_relative_to` 越界防护，将草案写入 `.human-agent/skills/<skill_id>/SKILL.md`（或仅向工作区内已有技能追加防坑章节，绝不修改用户家目录只读技能）。
  - `human_agent/adapters/sleep/context_precompiler.py`（`SleepContextPrecompiler`）：有界扫描工作区模块、标准入口与测试命令，并聚合近期约束/决策与近 30 份轨迹的高频报错签名写入 HCME v2。
  - `SleepConsolidator`、`bootstrap/app.py`、`DashboardServer`（`/api/skill-drafts`、`POST /api/skill-drafts/{id}/approve`、`/reject`）与 `web/src/components/organs/SkillsPanel.tsx`（睡眠复盘技能草案审阅卡片）完成全链路集成。

### 失败与回滚行为

- 睡眠期 LLM 情景蒸馏失败（`APIError`/`ValidationError`）仍沿用既有的游标不推进与下次睡眠重试逻辑，不提前消耗 `skill_distiller` 与 `context_precompiler`。
- 拒绝草案会持久保留其 `fingerprint` 于 `known_fingerprints`，后续相同报错或指令不再重复提议；批准写盘若发现同名 `new_skill` 已存在会拒绝覆盖并返回可读错误，已决草案禁止二次批准/拒绝。

### 验证方式与实测证据

- 新增回归测试：`tests/test_skill_distillation.py`（准入闸门、防静默覆盖、复现防坑补丁、拒绝记忆与 `DashboardServer` `/api/sleep` -> `/api/skill-drafts` -> `/api/skills` 端到端闭环）与 `tests/test_sleep_precompiler.py`（工作区预编译幂等性、结构变更双时态取代及 `< 80ms` 唤醒装配）。
- 21 题离线评测：`env -u OPENAI_API_KEY .venv/bin/python scripts/eval_harness.py --mode offline` 全部 21/21 通过（`p50=13.166ms`、`p95=70.914ms`、`max_context_assembly_ms=4.194ms`），全量单测 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v` 共 338 项通过（8 项按平台跳过），前端构建 `cd web && npx tsc --noEmit && npm run build` 零报错。

## 2026-12-10 阶段 3 全天候个人助理体验：用户定时 Cron、双向记忆 Markdown 与多端 IM 网关

### 设计目标与既有实现边界

- **设计目标**：补齐主动定时执行（Cron）、人类透明可控的 `USER.md`/`MEMORY.md` 双向视图以及飞书/Telegram 多端聊天接入，同时严格维持 `SpinalGuard` 对所有自动与外部入口的硬性审批兜底。
- **既有代码边界**：`channels/scheduler/nightly.py` 原先仅承担夜间睡眠复盘与同伴归档固定作业；`HippocampalMemoryEngine` 仅存于 `memory.db` 尚未提供人类直编 Markdown 桥接；`DashboardServer` 仅面向同源 Web/SSE 交互，尚无外部 IM Webhook 接入点。

### 入口与责任边界

- **契约与端口**：`human_agent/contracts/assistant_models.py` 定义 `UserScheduleSpec`、`MemoryMarkdownDocument`、`MemorySyncResult`、`IMChannelConfig`（含凭据脱敏）与 `IMInboundMessage`（经 `contracts/__init__.py` 导出）；`human_agent/ports/assistant.py` 定义 `UserSchedulePort`、`MemoryMarkdownPort` 与 `IMGatewayPort`（经 `ports/__init__.py` 导出）。
- **核心纯编码**：`human_agent/core/memory/markdown_codec.py` 提供无基建耦合的 `USER.md`/`MEMORY.md` 解析与标记区合并渲染（`SYNC_START`/`SYNC_END`），刷新系统摘要时不覆写人类在标记区外编写的条目；`HippocampalMemoryEngine.record_fact` 对 `user_md:` / `memory_md:` 节点置为持久化高优锚点并沿用双时态 `Invalidate-Not-Delete`。
- **通道、适配器、装配与界面**：
  - `human_agent/channels/scheduler/user_schedules.py`（`UserScheduleManager`）：复用 `APScheduler` 与 SQLite `user_schedules` 表持久化定时任务与执行回执（`run_count`、`last_status`、`last_error`），触发时通过 `NerveBus` 投递标准 `USER_MESSAGE` 进入总管与 `SpinalGuard`；支持立即触发、启停与跨重启恢复。
  - `human_agent/adapters/memory_markdown/bridge.py`（`WorkspaceMemoryMarkdownBridge`）：双向同步 `.human-agent/{USER,MEMORY}.md`（桌面模式为应用数据目录），拦截符号链接与目录越界并列入 `protected_paths`。
  - `human_agent/channels/im_gateway/{store,gateway}.py`（`JSONIMChannelStore` / `IMChannelGateway`）：支持飞书 `url_verification`、事件令牌/Telegram Secret Token 常时间比对（`hmac.compare_digest`）、发送者白名单、消息去重与飞书 HMAC-SHA256 出站签名；并将同一会话的 `BRAIN_REPLY` 与 `SPINAL_HOLD` 审批提醒回推至原 IM 聊天。
  - `human_agent/bootstrap/app.py` 统一装配并纳入生命周期起停与路径保护；`DashboardServer` 暴露 `/api/schedules*`、`/api/memory/markdown*` 与 `/api/im/*`（JSON 请求解析兼容 `PUT`）；`web/src/components/organs/` 新增 `SchedulesPanel.tsx`、`MemoryMarkdownPanel.tsx` 与 `ImGatewayPanel.tsx`。

### 失败与安全边界

- 定时触发与 IM 入站消息均与网页输入同路进入 `SupervisorBrain` 与 `SpinalGuard`，破坏性操作、未授权写操作或外部 MCP 调用在缺少人工工作台批准前绝不执行。
- IM 配置保存与接口返回默认脱敏 `bot_token`/`verification_token`/`signing_secret`/`webhook_url`，再次提交脱敏占位符 `******` 时保留原有密钥。

### 验证方式与实测证据

- 新增回归测试：`tests/test_user_schedules.py`、`tests/test_memory_markdown.py` 与 `tests/test_im_gateway.py`。
- 全量单测 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v` 共 345 项通过（8 项按平台跳过），24 题离线评测 `env -u OPENAI_API_KEY .venv/bin/python scripts/eval_harness.py --mode offline` 全部 24/24 通过（`p50=13.389ms`、`p95=72.718ms`、`max_context_assembly_ms=3.618ms`），前端构建 `cd web && npx tsc --noEmit && npm run build` 零报错。

## 2026-12-10 专员交付正文

### 设计目标

《Human Agent 类脑设计图解 2.0》第 1–3 页约定专员负责执行和消化原始日志，总管接收与任务相关的结论。第 4–5 页约定验收、审批和汇报以程序记录的实际结果为依据。报告、关键数据、表格和建议随正式回复交付，交接备忘用于步骤之间传递进度和契约。

### 入口与责任边界

- ReAct 以成功的 `post_collab_note` 工具回执定位交接前的正文。CLI 将工具回执与工单指定备忘文件的实际变化对照。最后一条回复仅含简短交接确认时，保留交接前最近的实质正文。带新结论的短消息按最终正文处理。
- `CerebellumOrchestrator` 从 `depends_on` 识别备忘写入方和终点。终点可读看板。需要通过看板共享契约的并行步骤可以接到一个共同的汇总或验收步骤。成功的编排以声明顺序汇总终点检查报告，短报告节省的额度分给其他报告。报告正文总计最多 3600 字符，结构化发现最多 800 字符，任务卡继续使用短状态摘要。
- `SubAgentRunOutput`、`OrganResult` 和 `OrganReportPacket` 使用 `deliverable_text` 传递正文。执行器保留原始日志。正文过滤内部路径和命令记录，保留表格与示例代码。复核可读取 `USER.md` 的表达偏好。回复漏掉表格、关键数值或建议时，总管用过滤后的报告交付。带写入的计划在获准合并后交付终点检查报告和程序回执。

### 失败行为与旧数据

- 工单缺少成功的写入回执或只能读到旧备忘时，最终正文以本轮最后的回答为准。复核服务不可用、返回流程套话或在最后一次追派后交付时，已有报告可直接呈现。拒绝审批、执行失败和验收失败的聊天回复及任务记录使用程序回执。
- 交付正文沿用任务记录的 `final_text` 和 `step_outputs` 保存。旧任务按现有摘要、回复和产物字段读取，旧看板备忘可按现有 SQLite 回执查看。这次变化无需改表或回填历史正文。

### 验证方式与实测证据

- 回归覆盖普通读文件后的修正结论、交接写入后的读回核对、多个终点的顺序和长度预算、短命令日志、复核漏交付及审批拒绝后的任务记录。多专员集成用例从 `USER_MESSAGE` 进入，经真实编排、独立 SQLite 和复核工单，断言用户收到的 `BRAIN_REPLY` 含完整报告。模型回复在回归用例中固定。
- 真实 Claude CLI 使用项目配置的模型网关，在含空格的临时工作区经 macOS 原生隔离向指定备忘写入一行。读回文件得到两项统计，配置的复核模型交付 Markdown 表格并保留两个文件数。另开启 `HUMAN_AGENT_TEST_DOCKER=1` 运行三项容器验收，快照读取、非零退出回执与超时清理均通过。
- 本轮全量 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v` 运行 369 项，361 项通过、8 项跳过。架构门禁与旧 SQLite 看板迁移用例均通过。

## 2026-12-11 专员全能配置与作用域隔离

### 设计目标

《Human Agent 专员全能配置设计图解》要求专员单独绑定 Skills、MCP 和三层记忆，独立设置模型、执行预算及可写目录。《Human Agent 类脑设计图解 2.0》第 1–5 页定义了总管派单、专员隔离执行和客观验收后的学习。能力模板和 SpinalGuard 提供权限上限。

### 入口与责任边界

- Web 的「基础配置」「工具与能力」「专属记忆」「模型与边界」使用同一版本化配置。专员创建和编辑经由 /api/organs 进入 DynamicOrganManager。运行时接收工单装配时的配置，后续配置变更在下一张工单生效。编辑器只提交改过的字段。
- SQLite 中的专员记录是结构化配置的权威来源。SKILL.md 支持 YAML Frontmatter。显式导入由存储适配器解析，核心校验配置和固定权限。结构化配置同步到已启用 Frontmatter 的手册，GET /api/organs/{id}/skill-frontmatter 提供可移植手册。运行时读取 Markdown 正文。
- Skills 按授权 ID 检索和读取，预装计入标题和正文。受限专员的工作区工具也隐藏已注册的技能目录。MCP 先过滤服务和工具，再在 LangGraph 工具中间件独立校验调用。未授权、未发现及违反只读上限的调用会直接被拒绝。已批准的外部操作仍要通过调用时校验。只读分类使用已注册服务的工具元数据及系统设置的只读清单。
- 用户偏好、项目材料、专员私有记忆及获准的小组记忆按配置装配。HCME 的事实、节点、话题、向量和 FTS 候选按命名空间读取。按需工具只收查询，沿用同一工单的范围和上下文预算。
- 人工编辑使用 GET/PUT /api/organs/{id}/memory，通过正文摘要判断并发更新。SQLite 专员事务保护 MEMORY.md 的原子替换和回滚。沙箱工程专员的直接写工具只写自身私有记忆，每条最多 500 字符，最多 32 条工具生成的记录。夜间整理从已通过的测试、命令或批准合并回执提取经验，以可重试的方式写入私有 Markdown 和 HCME。全局夜间整理和事实归档跳过私有专员材料。
- 模型档位由系统设置与凭证存储在运行时解析，持久化字段保存档位逻辑名及模型参数。LangGraph 限制模型轮数和工具调用数，并在超时时取消等待。内置代码和 CLI 复用隔离工作树及合并审批。可写目录采用工作区相对路径与目录子树，例如 docs/**。专员与工单均设置边界时取交集。固定参考文件通过工作区路径检查后读取限长摘录。
- CLI 保留执行器支持的参数。专员的预装、参考材料和记忆通过标准输入或私有临时文件传入。续跑凭证绑定原专员、隔离配置、模型和当前注入材料。隔离配置变化后使用新会话目录。编排验收命令继续使用 SpinalGuard 和现有命令沙箱。CLI 运行时的工具能力以各执行器的隔离支持为准，外部 Skills 仅用于预装，交互式 MCP 和 HCME 召回由内置执行器提供。

### 失败行为与旧数据迁移

- 启动用 PRAGMA table_info 判断迁移状态。dynamic_organs 增加 config_json 一列。旧记录的空对象解码为默认配置，Skills 和 MCP 使用 inherit_all。此后自动生成的试用专员默认关闭外部 Skills 和 MCP。既有回执表追加夜间经验待办字段。HCME 旧记录保留原标识和 FTS 内容，并归入 global 命名空间。
- JSON 和 YAML 在写入前验证。未知字段、凭证内容、无效档位及当前执行器不支持的配置返回错误。被删掉或不可读的预装 Skill 跳过。工作区或记忆文档出现越界、链接或体积错误时由文件适配器拦截。读取私有记忆失败时跳过相应背景。
- 文档保存出现错误时恢复事务中的原文件。记忆编辑冲突返回 409，浏览器保留草稿。夜间镜像按已持久化的回执重试，重复运行保留同一条经验。失败与未验收的工单不产生夜间笔记。

### 验证方式与实测证据

- 三阶段回归分别运行 382、394、420 项。最终 412 项通过、8 项因默认未开启容器验收或当前平台不符而跳过，包含两项 AST 门禁。另用实际 Docker 运行命令隔离套件，12 项通过。macOS Seatbelt 用例验证受限 CLI 不能修改目录边界之外的文件。
- 构造含历史专员且无 config_json 的 SQLite 库，重复启动后检查默认配置和手册正文。对现有 brain.db 与 memory.db 做只读备份，临时副本两次迁移后的记录计数一致，PRAGMA integrity_check 均返回 ok。历史记忆副本保留 15 个话题、14 个事件及 FTS 行、129 个节点、151 条边。
- 在本机 8796 端口的隔离工作区使用 Chromium 验证四个页签的创建、编辑、刷新和 YAML 导出。把最大步数从 17 改为 19 后刷新读回 19。私有正文带修订编号保存，刷新后读回原文。过期修订返回 409 的行为另由实际 HTTP 测试覆盖。TypeScript 检查和生产构建通过，构建仍报告超过 500 kB 的包。
- 真实 GLM 的雪松专员工单 task_1061ccb7f8d94f70 加载 cedar_handbook。工具检索只列出 cedar_docs.lookup_case，经一次审批后返回 CEDAR-7082。兰花专员工单 task_acc056df3b714cea 调用 organ_memory_recall，返回私有正文中的 ORCHID-5143。重启后在浏览器刷新兰花会话，仍可看到原任务结果。
- 使用实际 OpenCode 进程和本机夹具网关复验。网关读到选择的模型、温度 0.4、推理强度 medium 和该工单的私有提示。运行返回夹具编号，输入临时文件在退出后清理。Codex 和 Claude Code 的输入路径及配置约束有自动化回归。
- 服务重启后的新增两张工单在总管派单阶段遇到模型网关 HTTP 不可用，均保留了前端错误回执。前述成功模型结果来自首轮专项实测。

## 2026-12-11 GLM 网关复验与技能材料回执

### 故障证据

服务重启后报错的两次请求，在 Magpie 日志中对应 11:05:17 和 11:07:23 的上游 HTTP 524。两次耗时均约 125 秒，日志记录上游在代理读取期限内未返回完整响应。随后沿用原 GLM 路由调用真实流式生成，3.02 秒收到 HTTP 200，34.55 秒内返回指定校验文本。

### 入口与责任边界

总管将外部技能 ID 列为必需材料时，LangGraph 专员在调用成功的 `skill_load` 回执上核对该 ID。加载经过当前工单的技能范围和审批检查。有明确输入文件或网址的工单继续核对对应的独立读取回执。空正文、仅含 YAML 元数据及未授权的技能均无法提供读取证据。预装遇到无正文的技能会跳过。材料未满足时保留待补充状态。此处沿用现有工单和工具回执，无需迁移 SQLite 数据。

### 验证方式与实测证据

回归测试从 LangGraph 中间件和真实技能读取器进入，覆盖成功加载指定技能、独立文件路径、无正文技能及授权拒绝。原 GLM 路由完成的实际工单通过独立工作区的 HTTP 入口派单，交叉核对模型工具回执、审批回执和原会话中的最终回复。

- 最新代码冷启动后，雪松工单 `task_42f7e0bac1164af4` 以 `cedar_handbook` 为必需材料，实际加载技能。MCP 检索仅返回 `cedar_docs.lookup_case`，单次审批后通过本地 stdio MCP 调用，原会话回传 `CEDAR-7082`。
- 兰花工单 `task_e832519e51094e4e` 调用 `organ_memory_recall`，从本专员的测试私有记忆按需召回 `ORCHID-5143`，并在原会话回传。两张工单均由实配 GLM 完成，HTTP 读回状态均为 `completed`。
- 全量单测运行 421 项，413 项通过、8 项跳过。AST 架构门禁通过。
### 自主思考与主动感知

#### 设计目标

《Human Agent 类脑设计图解 2.0》第 1–5 页要求总管保持对话响应，专员按需取证，由程序决定权限和汇报时机。主动感知图解将这些要求扩展到环境信号，先用规则快筛，再按证据选择静默、只读核查、择机提醒或待审批提案。设计中的毫秒延迟和降噪比例是性能目标。 [主动感知设计方案](../../../../docs/SPEC_自主思考与主动感知架构.md)

#### 已实现行为

- 观察事件经 `HeartbeatScheduler`、监控 Webhook 或 IM 网关进入独立有界队列。工作区探针读取 Git 暂存路径和索引文件元数据、配置的测试退出码或日志尾部。守望探针关注超过 15 分钟无进展或连续失败的任务。每条观察最多附 600 字脱敏摘要，原始材料以本机受限引用留给查证。Git 巡检不触发内容过滤器。IM 渠道填写飞书机器人 open_id 或 Telegram 机器人用户名后启用群聊分流，私聊与直呼按正常对话处理。
- `SalienceGate` 先看静音、指纹、冷却及 SQLite 中的预算，再复用本地图谱索引和挂心线索。SQLite 在同一个写事务内校验状态并记账，每个工作区滚动一小时最多 12 次、24 小时最多 60 次，终判也计入。外部告警同样经过预算。高显著度故障可使用确定性的先验分数下限，图谱查询失败时使用先验分。默认 `observe_only` 执行本地过滤与观察记账，`active` 允许研判，`off` 暂停采集。
- 挂心事项可由对话的明确关注请求、研判或工作台登记。每个会话和工作区公共清单分别保留最多 30 条有效事项，默认 72 小时。匹配只向研判提供相关事项，临近到期由巡检时钟生成观察。会话删除时收起其提醒、取消待批提案并移除挂心事项，已消耗的预算保留。
- `ObservationAppraiser` 只返回结构化建议。L0 按 `ActionType.SILENT_LOG` 归档。L1 由本地探针或任务状态读取实际回执，检索专员只核对这一份材料，受 `read_only=True`、12 步和 45 秒上限约束。查证不提供命令、写入、外部工具或私有记忆写入能力。只读结论和原始回执一起进入终判，核实无需提醒时回到 L0。L2 复用勿扰与对话间隙队列。聊天区的提醒与审批从观察日志投影，内部判定和核查材料在观察抽屉查看。
- L3 操作以 `proactive=True` 工单交给 `SpinalGuard.check_or_hold(rule="proactive_action")`。批准后，文件修改在限定路径的隔离工作树执行，主分支合并使用现有的 Diff 与二次审批；命令限定为工单所示的原样命令，并且只执行一次；外发绑定已配置渠道、目标配置版本和审批时可见的正文。缺少可执行参数的提案进入审批后仍需要补全交付条件。关闭主动模式或屏蔽信号源会撤销对应的待批提案。取消结果与审批结论落库，服务重启恢复仍有效的待批提案与未发送的有效提醒，已开始的执行记录标为中断并等待人工核对。
- 反馈按来源类型及来源 ID 更新。每张已发出的卡片提交一次有效反馈。`helpful/handled` 降门槛 0.04，`dismissed` 升门槛 0.08 并倍增冷却，`mute_source` 持续拦截直到手动解除。夜间用客观反馈归并至少三次独立有用的来源，提炼试用期关注经验，同时到期挂心事项并删除 14 天前的观察。主动提案日志不进入普通会话的模型蒸馏批次。

#### 配置与失败行为

- `HUMAN_AGENT_PROACTIVE_INTERVAL_SEC` 配置探针间隔，默认 60 秒。`HUMAN_AGENT_PROACTIVE_TEST_REPORTS` 与 `HUMAN_AGENT_PROACTIVE_LOGS` 接收逗号分隔的工作区相对路径，默认分别为 `test-results.json` 和 `logs/application.log`。测试回执以 JSON 整数 `exit_code` 和可选 `summary` 表示。日志或材料越权、缺失、解析失败时跳过该来源。
- 配置 `HUMAN_AGENT_PROACTIVE_WEBHOOK_TOKEN` 后可向 `POST /api/proactive/webhook` 提交 `source_id`、`title`、`summary`，并通过 `X-HA-Observation-Token` 验证。可选 `severity_hint`、`incident_key`、`evidence_path`，其中证据路径必须已列入本机探针配置。队列满时监控和 IM 接入返回可重试响应，普通对话和审批队列继续处理。模型或核查失败以静默记录收口，预算预留仍计入当期。

#### 迁移与实测

- `SQLiteGraphStore` 启动时幂等创建 `prospective_intentions`、`observation_journal` 和 `attention_thresholds` 三张独立表。模式设置复用第三张表的专用记录。2026-12-11 对实际历史 `brain.db` 只读备份再升级，两次打开均通过 `PRAGMA integrity_check`，并保留 24 个神经元、19 条连接、22 个会话和 59 轮对话及原有表定义。
- 分阶段运行全量测试，覆盖 50 条重复信号、50 条低分信号、跨重启预算、只读超时、同会话提醒投影、审批拒绝零副作用、取消恢复、外发目的地变更、校准和夜间清理。实际排程触发清理并写入成功回执，同夜重启保留一次执行计数。 [主动感知快筛测试](../../../../tests/test_proactive_gate.py) · [审批与查证测试](../../../../tests/test_proactive_workflow.py) · [反馈与夜间测试](../../../../tests/test_proactive_feedback.py)
- 使用实际本地端口与配置的 GLM 复验。短时缓存波动直接记为 `SILENT_LOG`。专员查到重试回执 `exit_code=0` 后复判静默。结算测试回执 `exit_code=1` 且 12 项断言全部失败，查证后收到 L2 提醒。浏览器实测三档开关、观察抽屉、挂心清单增删、「有用」将门槛从 0.55 调到 0.51、「不是问题」将门槛调到 0.63 并将冷却翻倍、屏蔽及解除、桌面和移动视口刷新恢复。另一临时工作区用实际定时巡检读到新增的失败回执，仅观察模式的研判额度保持原值。
- 固定测试提案和真实 GLM 配置修改提案均走了实际浏览器与服务的审批链。拒绝保留原始文件。真实提案批准后，检索工具和补丁工具只处理工单约定的修改，代码专员在隔离工作树改动 `feature.toml`。浏览器查看实际 Diff 后批准合并，原工作区的配置校验通过。外发自动化测试使用本地模拟收件端，验证批准前零发送与目标配置变更拦截。另启用真实 Docker 烟测，验证快照读取、退出码和超时回收。
- 最终执行 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`，440 项中 432 项通过，8 项按平台或显式集成开关跳过。额外启用 Docker 的 12 项沙箱测试全部通过。AST 门禁、实际局域网发现及 WebSocket 中继回归通过。`npm --prefix web run build` 通过类型检查与构建，Vite 提示部分产物超过 500 kB。

## 2026-12-17 选型记忆、目标修订与习惯反馈

### 设计目标

《Human Agent 类脑设计图解 2.0》第 1 至 3 页要求总管按当前任务选取背景，专员根据工单执行。第 4 至 5 页将学习依据落在用户纠正和可核验的结果上。以下规则和数值来自本次实现与测试。

### 入口与责任边界

- `HippocampalMemoryEngine.ingest_episode` 和历史压缩共用用户陈述筛选。提问、比较、否定、假设、引用、代码块和助手回复不作为确认选型的依据。技术事实按数据库、沙箱、前端分别匹配，英文线索匹配完整单词。向量相似度须超过 0.25 才参与排名融合，重要性只参与排序。独立新问题不自动附带其他会话和话题的标题与回复摘要，明确追问历史仍可查目录和原文。
- 总管收到 `revise_goal` 时先等该会话的旧写入结束。桌面保留最近一轮，清掉旧的待补材料入口和挂载摘录。记忆卡保存新目标与话题内的序号边界，清理可追溯到旧任务的约束、否决项、决策、产物和压缩摘要。自动召回按每条候选所属话题的边界过滤，手工回查仍能找到旧原文。旧工单保留任务记录，不再向新目标续派或携带旧产物。切回历史话题后重新组装对应记忆。
- `SynapticPlasticity` 为没有有效概念或专员连接的习惯建立一条自身反馈连接。激活扩散结束后，直接命中的习惯才获得这条连接。共享概念只传播激活信号，习惯的反馈限于自己的连接。工单声明应用的习惯必须来自本轮召回。客观成功每次增加 0.08，连续两次成功转为正式连接。仅激活、缺材料和无验收结果均不计成功。
- 真实工单暴露了输入和输出识别的歧义。专员现将“生成…备忘录文件 blue1.md”等明确的输出描述纳入产物检查。输入文件仍须读取并核对原文，指定材料不匹配时禁止写入。

### 失败行为与旧数据

- 相同请求的迟到回执沿用原序号和原始用户输入，更新答复、产物及索引，不重新提交历史选型。同一会话的写入串行处理。目标写入过程中取消生成时，先等待已开始的数据库操作结束，并保存对应桌面。记忆组装失败会记录异常，继续使用当前桌面。
- 旧记忆卡缺少 `goal_after_seq` 时按 0 读取。重启后从所在话题的持久化序号继续分配。旧版已写入的技术选型不做猜测性改写，新确认的选型按原有双时态规则替代旧值。
- SQLite 初始化在事务中仅为未退役、有主题键、无任何历史连接的普通习惯补建试用连接，跳过 CLI 组合。初始权重 0.62，过去的激活次数不折算为成功。已有连接和主动遗忘记录保持不变。试用连接沿用原有失败淘汰和夜间衰减规则。

### 实测证据

- 在独立临时工作区使用项目配置的真实 GLM、持久化会话目录、总管和检索专员。先确认 PostgreSQL，再问“SQLite 是什么”，随后写诗的完整模型输入不含两种数据库名，第四个会话询问选型时回答 PostgreSQL，数据库也只有这一条生效的数据库选型。
- 原目标是统计代码行数。三轮对话后模型返回 `revise_goal`，桌面和记忆卡均只要求检查未使用的 import。修订时最近消息从 6 条减至 2 条，边界为 3，追问仍答新目标。中断、迟到回执、重启和共用概念时的误罚另用确定性测试覆盖。
- 初次使用“生成蓝杉备忘录文件 blue1.md”时，输出路径被误判为必读原文。一次请求超时，另一次返回缺材料，未取得成功回执。修复后用相同措辞连续两次读取并核对 `input.txt`，实际生成 `blue1.md` 和 `blue2.md`。逐份查看首行“蓝杉简讯”和第二行日期，两张工单的 `learning_outcome` 均为真。权重从 0.62 升至 0.70、0.78，状态从试用转为正式。
- 对工作区 SQLite 副本连续打开两次。7 条有效习惯中的无连接项从 5 条降到 0 条，原有 20 条连接逐行不变，重复打开后仍为 25 条，图谱库完整性检查通过。副本里没有旧版自动生成的技术选型。原工作区数据库未修改。
- `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v` 共 472 项，464 项通过，8 项因平台或 Docker 实测开关跳过。离线评测通过 27 项。专项回归见 [记忆与反馈测试](../../../../tests/test_brain_memory_feedback.py) 和 [生成文件与来源校验](../../../../tests/test_supervisor_v2.py)。
