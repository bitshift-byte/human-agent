# Agent Note: 独立桌面版的命令隔离

Status: implemented

## Problem

命令工具和编排验收都需要独立执行边界。原有实现只会启动 Docker。缺少 Docker 客户端时，普通 Python 计算和项目测试会一起失败。桌面版还需在关闭网络和隔离文件的条件下提供可核对的退出码。

## Decision

### 设计依据

- 2.0 图解第 1、4、5 页把执行放在独立专员的隔离环境，验收和审批以实际结果为依据。3.0 图解及 Phase 2 计划要求原生进程隔离和轻量计算隔离两条路径。 [独立桌面版图解](../../../../docs/Human_Agent_独立桌面版类脑设计图解.md) · [实施计划](../../../../docs/PLAN_桌面端独立分发架构实现计划.md)

### 入口与边界

- `ports.CommandSandboxPort` 接收工作区快照来源并返回 `contracts.CommandArtifact`。启动层把同一个路由注入 `run_workspace_command`、单专员验收和编排验收。命令先经原脊髓规则，沙箱启动、退出码和超时由程序记录。工作树验收复制固定版本。命令获准在副本写入时，副本中的文件随运行销毁。
- `HUMAN_AGENT_SANDBOX=auto|native|microvm|docker` 控制路由。默认 `auto` 为已经安装 Monty 的简写 `python3 -c` 计算选择微沙箱，为其他命令选择当前 OS 原生后端。显式版本、命令串和 Monty 不支持的模块走系统命令分支。Monty 安装为 `microvm` 可选依赖，仅挂载过滤后的工作区副本，限制时间和内存。服务端可切回 `docker` 读库和测试。隔离启动失败时返回可操作的环境提示和结构化回执。 [Monty 资源限额](https://pydantic.dev/docs/monty/concepts/resource-limits/)
- macOS 使用 Seatbelt 限制文件路径、系统调用信息范围和全部网络。系统允许命令单进程执行并阻止启动子进程，使命令受同一个墙钟时限和进程组清理管理。原生模式可执行普通 Python 单测。需要管道或创建子进程的测试可在启用旧隔离环境时切换到 `docker`。CPU 时间和单文件大小由 rlimit 限制，内存由进程组 RSS 监视。 [Chromium Seatbelt 设计](https://chromium.googlesource.com/chromium/src/+/master/sandbox/mac/)
- Linux 使用可信 Bubblewrap 和用户命名空间。应用以普通用户运行，隔离进程使用独立的网络、PID、IPC 和 UTS 命名空间，撤销 capabilities，禁用嵌套用户命名空间。工作区默认只读，临时文件系统限额为 32 MiB。启动探测会拒绝不支持所需命名空间的系统。 [Bubblewrap 上游](https://github.com/containers/bubblewrap)
- Windows 通过无网络能力的低权限 AppContainer 和 Job Object，校验令牌和任务归属后才恢复子进程。命令取得一次性工作区和临时目录权限，Job 限制内存、进程数、CPU 时间和关闭回收。工作区锁使用 Windows 区域锁，Unix 保持 flock。Windows 原生测试依赖实际 Windows 内核。

### 旧数据与失败恢复

- 旧工作树、审批和 SQLite 数据使用原有结构。Docker 路径保留旧回执字段和资源边界。原生模式启动失败、超时或验收退出码非零时，中止合并并保留任务回执。Mac 与 Windows 的临时目录位于宿主磁盘，当前没有与 Linux tmpfs 等价的目录总量配额。

## Alternatives considered

- Docker 已有 CPU、网络、内存和临时盘边界，适合作为服务器兼容模式。桌面默认使用系统能力，普通用户无需拉镜像。
- 在内置 CPython 中用源码词法筛查限制脚本入口，可以保留完整 Python 环境。独立模式采用 Monty 提供受限语言运行时和可核验的资源限制，复杂命令继续由 OS 执行。
- 让 Seatbelt 默认允许子进程可支持更多 Shell 管道。进程组清理无法管理脱离会话的进程，因此桌面默认命令使用单进程约束。

## Consequences

- 常见项目测试可在关闭 Docker 依赖的情况下运行并生成原审批所需的验收结果。Linux 安装包需提供可信 Bubblewrap，系统内核也需允许建立用户命名空间。
- Windows 现有证据包括非 Windows 主机的失败封闭测试、编译和 ABI 布局核对。Windows 核心隔离行为仍需在实际 Windows 上验证。

## Verification

- 常规全量单测运行 254 项，18 项按环境跳过。接入临时 Redis 7 与真实 Docker 后运行 254 项，249 项通过，跳过 4 项 Windows 和 1 项 Linux 专属测试。旧 SQLite 备份验证及 AST 门禁通过。前端构建通过，仍有现有 Vite 分包提示。
- 18846 端口使用空 PATH、真实 GLM 和 `HUMAN_AGENT_SANDBOX=native` 启动 macOS 工作台。检索和两个独立代码步骤产生联合 Diff，阶段验收实际运行 `python3 -m unittest -v test_values`，退出码为 0。刷新后批准写回，单专员拒绝后源文件保持原样。Seatbelt 定向测试覆盖秘密文件、文件写入、回环网络、CPU 循环超时和子进程拒绝。另以无副作用的子进程调用验证直接 `posix_spawn` 也被拒绝。
- Linux ARM64 临时环境使用 Bubblewrap 0.12.0 和 UID/GID 65534。Bubblewrap 和原生路由共 6 项实测通过，覆盖正常单测、宿主文件和环境变量不可见、临时写入、网络、超时及无有效 capabilities。外部开发验证容器提供了建立内层命名空间所需的环境，应用命令由 Bubblewrap 隔离。
