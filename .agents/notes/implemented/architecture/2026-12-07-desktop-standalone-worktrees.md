# Agent Note: 独立桌面版的内置代码专员和目录快照

Status: implemented

## Problem

内置检索和代码专员可以读写项目，但小脑编排的启用依赖外部 CLI。普通目录走旧 Git 引擎时，写入和验收需要批准初始化仓库。桌面分发规格要求用户在普通文件夹内预览、批准或拒绝隔离改动。现有编排已经包含验收和审批状态，所以迁移需要补齐适配器的行为。

## Decision

### 设计依据

- 2.0 图解第 1 至 3 页规定总管负责派单、专员在独立环境执行，第 4 至 5 页规定实测回执与人工审批时序。3.0 图解和 Phase 1 计划把内置专员和目录快照设为桌面版的默认工作方式。 [独立桌面版图解](../../../../docs/Human_Agent_独立桌面版类脑设计图解.md) · [实施计划](../../../../docs/PLAN_桌面端独立分发架构实现计划.md)

### 入口与边界

- `bootstrap/app.py` 组装 `TicketRuntime` 和 `WorktreeManagerPort`。总管继续通过 `dispatch_organ` 派单，通过 `dispatch_plan` 提交依赖和并行范围。小脑默认可以调度内置检索和多个内置代码专员。代码专员读取步骤指定的版本，把实际 Diff、文件清单和验收命令退出码交给编排或单任务审批。
- `HUMAN_AGENT_WORKTREE_BACKEND=auto` 在工作区为 Git 仓库根目录且 PATH 有 Git 时选用旧引擎，其余情况选用目录快照。可用 `git` 走原 Git 初始化审批，或用 `snapshot` 强制使用目录快照。`HUMAN_AGENT_DESKTOP=1` 默认关闭三只传统 CLI 专员，开发模式默认开启，可用 `HUMAN_AGENT_ENABLE_CLI_ORGANS=0|1` 覆盖。ACP v1 提供 stdio 握手、会话、工单和显式注册入口。进程隔离由接入方提供，默认未注册外部 ACP 进程。 [ACP stdio 传输](https://agentclientprotocol.com/protocol/v1/transports)
- 文件工具沿用 `WorkspaceFiles` 检查。检索按随包 `human_agent/bin/rg`、PATH 及带时限的 Python 回退寻找实现。正式随包放置二进制由分发阶段提供。精准补丁先匹配整组唯一上下文，再做 Python、JSON 或 TypeScript 语法预检，最后原子替换单文件。TypeScript 和 TSX 使用 Tree-sitter 的随 Python 分发组件，浏览器构建无需参与文件检查。 [Tree-sitter Python 接口](https://tree-sitter.github.io/py-tree-sitter/) · [TypeScript 语法定义](https://github.com/tree-sitter/tree-sitter-typescript)
- 快照引擎以文件内容 SHA-256、权限及父版本生成固定版本。多个任务共享只读内容对象，实际编辑副本拥有独立文件，macOS 尝试写时复制，其余情况使用独立文件复制。状态位于项目目录外的用户缓存。应用生成 Diff、复制验收版本和写回时校验内容摘要。项目内同名状态文件、Git 元数据、凭据文件、链接和运行数据不会进入普通目录快照。应用继续在现有 `data/` 和 `.human-agent/` 管理对话、回执和协作状态。
- 合并对共同基线做逐文件三方判断。遇到文本冲突时保留冲突标记供专员解决。二进制冲突和规范化路径碰撞终止集成。批准后检查主目录仍等于审批时的基线，检查分支头仍等于已验收的版本，再写回普通文件。写回失败按记录回滚，发现外部修改时保留线索并要求核对。单任务拒绝后清理任务副本，保留审批 Diff。编排拒绝沿用小脑保留分支现场的行为。运行中的服务使用工作区锁协调。

### 旧数据和恢复

- 现有 Git 分支和旧工单仍由 Git 引擎读取。目录快照在用户缓存自行记录版本。现有 SQLite 表、审批回执及产物引用沿用原结构。重启继续按既有规则将未完成的审批和运行标为中断。
- 一次目录扫描沿用文件工具的 5,000 个条目和 64 MiB 上限。文件内容按哈希去重。版本保存在用户缓存，历史对象清理与更大的工作区需评估保留期和磁盘用量。Windows 文件访问已接入重解析点检查和目录句柄，当前阶段的真实端口走查在 macOS 进行。

## Alternatives considered

- 继续用显式 Git 初始化能复用提交链、合并工具和成熟的原子引用保护。保留为兼容选项，普通目录默认使用内容寻址快照以满足无需系统 Git 的启动条件。 [原 Git 与 CLI 架构](2026-12-05-neural-supervisor-package-architecture.md)
- 嵌入 libgit2 可复用完整的 Git 语义。普通目录仍需要额外初始化一套仓库表示，各平台也需要维护二进制分发。当前阶段采用受控目录清单和有限三方合并，先覆盖工作区审批、依赖接力和并行文件。
- 使用硬链接可以快速起副本。编辑路径共享 inode，破坏编辑前主目录保持原样的约束。文件系统写时复制和独立文件复制具有单独的写入边界。 [Python 文件复制说明](https://docs.python.org/3.13/library/shutil.html)

## Consequences

- 普通目录可完成单专员写作、并行修改、隔离验收和统一审批。工作区状态变化时需要重新派单并复验。使用目录快照的项目不会自动生成 Git 历史。
- Phase 1 的实测使用 Docker 沙箱。命令入口在 Phase 2 接入原生隔离与 Monty。API 和旧库兼容性通过原测试入口复核，图形端延续原审批卡并显示独立的批准和合并结果。 [原生沙箱决策](2026-12-07-desktop-native-command-sandbox.md)

## Verification

- `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v` 运行 238 项，常规环境跳过 13 项。打开 Docker 实测并启动一次性 Redis 7 后 238 项全部通过。旧库用 SQLite 只读备份复验，原库保留，工单清单和完整性检查通过。
- `npm --prefix web run build` 通过。Vite 仍提示 Markdown 包超过 500 kB。
- 在 macOS 临时普通目录以只含 Docker 的 PATH 启动 18844 端口和配置的 GLM。真实 Chrome 会话先检索两处代码，再分别由两个内置代码专员并行修改，容器执行 `python3 -m unittest -v test_values` 并取得退出码 0。通过接口核对 Diff 后刷新页面并批准。项目文件在审批前保持原样，批准后准确写回。第二轮单专员通过真实模型提交修改，刷新后拒绝，原项目文件保持原样。两轮都保持普通目录，无 Git 初始化。
