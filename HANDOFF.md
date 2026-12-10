# Human Agent 交接文档（2026-12-05）

> 新会话开场直接说：「读一下 `HANDOFF.md`，继续做」。

## 1. 项目一句话
类脑智能体：Supervisor = 神经元突触图谱大脑，Sub-Agents = 独立出力的手脚。
架构：Ports & Adapters 微内核 + NerveBus 事件总线 + 每个模块独占一个文件夹。
架构决策记录：`.agents/notes/implemented/architecture/2026-12-05-neural-supervisor-package-architecture.md`

## 2. 运行环境
- Python：`.venv`（uv 创建，`--system-site-packages` 复用本机 Python 3.13 的 langchain / langgraph / openai / numpy / pydantic）
- `run.py` 会自动切换到 `.venv/bin/python`
- 模型：`.env` 里配置（本地网关 `http://127.0.0.1:3425/v1`，模型 `https-cpa-apikey-chat/GLM`）。网关**不提供 embeddings 接口**。
- 测试：`env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`
- 日志：`data/logs/supervisor.log`（人读）、`data/logs/neural_events.jsonl`（全量）、`data/logs/<task>_react_trace.json`（专员 ReAct 轨迹）
- 本轮真实模型验收使用项目配置的本地网关。验收目录和 SQLite 数据库单独创建，工具只需要验收快照中的项目材料。

## 3. 2.0 对照补齐

- 开发说明见 `AGENTS.md`。当前实现优先复用 LangGraph 工具中间件、Docker、SQLite 索引和 Python 异步队列。
- 派单前检查原文和工单。实际工具命中规则时挂起当前操作，审批显示在原任务卡。终端执行使用本机 Docker 的只读快照。正常任务结果在当前回复之后推送，紧急告警独立处理。
- 执行任务按指定命令、退出状态和输出路径验收，资料任务先核对指定原文。普通阅读结果和材料不足没有学习权重。夜间提炼在 SQLite 事务中保存经验和批次回执，进程重启后可恢复未写完的游标。既有主题由用户显式修改，明确教授时保存用户的原文规则。
- 检索保留 SQLite FTS5 与本地向量，向量只重排索引候选。图只读取少量候选的局部两跳，已替换和停用的偏好只保留历史。旧库复制迁移的校验包含 SQLite 完整性、四段式偏好的再录入和停用。
- 两个看板共用 API 和事件。React 调试页默认 5173，Python 看板默认 8765。原请求、实际处理步骤及审批状态按任务 ID 关联。
- 2026-12-05 实测真实 GLM 的文本回复、四段式偏好保存与停用、运行时审批、测试退出码 0 和 1、读取指定材料并下载周报，以及手动触发的复盘。Python 全量 71 项通过，其中包含 3 项真实容器测试。旧库迁移保留 10 个节点和 7 条连线。在 8765 重启后检查了数据库和两个界面的接口。

## 4. MVP 历史验收

| 能力 | 已验证结果 |
| --- | --- |
| LangGraph 检索专员 | GLM 将周报派给眼睛专员。它列目录、检索、读取材料并写出三段式报告。 |
| LangGraph 编码专员 | GLM 将统计任务派给双手专员。它写入 Python 脚本、实际运行，并与 `wc -l` 交叉核对。 |
| SQLite 混合语义检索 | 本地同义簇按命中概念给权重。周报改写能召回周报节点，「帮我看看这个协议有没有坑」能召回法务节点。沿用原种子和阈值。 |
| Supervisor 原生工具 | 普通文本直接回复；Chat Completions 的 `dispatch_organ` 传入实际工单，`remember_habit` 写入用户明确要求的长期偏好。工具参数无效时整批不执行，向模型反馈具体错误并允许纠正一次。在线请求失败时直接回报错误，无 Key 时仍可运行本地演示。 |
| 危险派单审批 | 给定清库请求命中 `destructive_delete`。派单前检查用户原文与模型工单，看板展示两者；已有回归覆盖危险字样在改写后消失、获批后执行所展示工单。 |
| 夜间睡眠整理 | 三轮看板对话后，真实模型从日志中提取了“负责人、截止日期两列”的偏好，SQLite 新增一个习惯和两条 trial 突触。有效空结果、模型响应无效后重试及积压日志跨批处理均有回归。 |

## 5. 复核入口

- `README.md` 包含环境安装、启动、专员工厂和模型配置。架构笔记已补全专员运行时与嵌入检索的包拓扑。
- MVP 阶段全量 28 项测试通过，包括 2 项 AST 门禁。当前版本测试命令见第 2 节。
- 对话页通过事件流实时显示专员工具步骤。近期任务和对话随本次服务进程保留，刷新可重建。运行细节在折叠面板内。需要原始材料的工单按已读取并核对的摘录判断能否生成结果。没有原文时请用户补充。
- Playwright 验收记录见 `data/logs/conversation_acceptance/browser.json`。在代码专员工作过程中发送问候并收到回复，合同任务找不到原文时显示「待补充」。另验证页面刷新、390px 窄屏及专员文件下载。新版已在原端口 8765 运行。 最终版的真实 GLM 复验见同目录的 `contract.json`、`weekly.json` 和 `guard.json`。实测根据原始工作记录生成了包含风险预警的四段式周报。
- 原生工具的真实 GLM 看板验收记录在 `data/logs/native_supervisor_acceptance/results.json`。四项分别核对了普通回复没有工具调用、专员复制随机凭证落盘、明确教导的偏好写入独立 SQLite 数据库并生成 trial 边、危险工单拒绝后执行次数为零。最终版本的复验记录在 `data/logs/native_supervisor_acceptance/ha-native-glm-8qpue6xw/results.json`，审批场景使用只读的清库演练预检工单。两个目录均保存模型事件、专员轨迹与产物。若模型只要求补充清库目标，系统会直接显示这段回复；只有收到原生派单调用才创建审批工单。曾观测到的“只有文本却声称已派单”回执已加入纠错回归。
- 周报 `data/logs/task_f79fc46f_report.md`，工具记录 `data/logs/task_f79fc46f_react_trace.json`，共 10 次工具调用。
- 编码轨迹 `data/logs/task_7991f93d_react_trace.json`。可在根目录重跑 `.venv/bin/python scripts/count_human_agent_lines.py`。本次实测 68 个 Python 文件、3685 行（含空行和注释），明细在 `data/logs/task_7991f93d_linecount.log`。
- `data/logs/task_c774bb79_spinal_hold.log` 记录真实模型派单后的拦截结果。浏览器另用离线临时工作区验证了原文、待执行工单和拒绝按钮，拒绝后审批和任务列表都为空。
- `data/logs/acceptance_sleep.log` 与 `data/logs/acceptance_sleep_events.jsonl` 记录三次真实对话决策（每次状态均为 ok）和一次睡眠提炼。该记录来自当时使用 JSON 决策的版本。睡眠游标在模型响应有效、习惯写入后原子更新，损坏时从头重放。
- 项目已有 `.venv` 时，系统 Python 和虚拟环境入口均已验证。笔记目录、格式和归档脚本已运行；当前目录没有 Git 历史。


## 6. 运行边界

- 当前网关仅用于对话，语义验收使用本地 NumPy 哈希向量。可选远程 embeddings 路径需要支持对应接口的网关。
- 工程命令依赖本机 Docker Linux 引擎和 `python:3.13-slim` 镜像。外网在容器内关闭。快照过滤已知凭证和应用状态路径，凭证仍应放在受保护目录或工作区外。
- 跨实例协作按局域网发现（`lan`）或加密 WebSocket 中继（`relay`）启用。两个进程使用不同 `--workspace` 和身份密钥，外援只能查阅配置的共享资料。默认每天 03:00 自动运行本地复盘，开启共享空间时同夜独立归档同伴。入口、配置和回执查询见 `README.md`。
