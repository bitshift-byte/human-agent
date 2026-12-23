# Agent Note: 独立桌面版安装、配置与进程生命周期

Status: implemented

## Problem

源码工作台需要独立安装 Python，使用工作区中的配置和虚拟环境。桌面发布需要从安装包直接启动，并在可写的用户目录保留会话、日志、任务产物和夜间回执。工作台仍通过原有 Ports & Adapters 和审批路径执行模型提出的任务。

## Decision

### 设计依据

2.0 图解第 4–5 页要求保留人工审批和夜间整理。独立桌面版图解与 Phase 4 计划将工作台生命周期接入 Tauri，通过系统目录和钥匙串实现独立安装。 [独立桌面版图解](../../../../docs/Human_Agent_独立桌面版类脑设计图解.md) · [实施计划](../../../../docs/PLAN_桌面端独立分发架构实现计划.md)

### 入口与责任

- `desktop/scripts/prepare_sidecar.py` 校验并准备 Python 3.13、固定哈希的核心 wheel、ripgrep 和前端。Linux 包带 Bubblewrap，执行前探测受信安装包与系统候选，使用通过实际命名空间探测的版本。用户命名空间受限制时，命令返回可操作的隔离错误。 [原生命令隔离](2026-12-07-desktop-native-command-sandbox.md)
- Tauri 从只读资源启动 `run.py`，由 Python 一次绑定 `127.0.0.1:0` 并写就绪记录。壳生成随机 256 位令牌，完成带令牌的健康检查后创建工作台。令牌只注入当前主页面，工作台经请求头访问 API、SSE 和任务文件。Tauri capability 使用这一端口的来源地址，原生命令再次检查当前窗口标签和 `/workspace/` 路径，导航拒绝外部网页。
- `DesktopPaths` 装配标准用户目录。配置记录模型地址、名称、工作区、沙箱及协作选项。凭据适配器按服务来源写入 Keychain、Credential Manager 或 Secret Service，API 只返回掩码与配置状态。配置文件原子替换。进程在切换网关途中中断时，原网关仍读取自己的凭据。安装目录和应用数据目录与可选项目目录互斥。
- 原生壳只保存当前工作台鉴权后可读的任务文件。桌面预览与保存限 64 MiB，HTML 在无脚本的沙箱内显示。保存位置由用户通过原生对话框明确选择。文件已存在时返回错误并保留原内容。批准改动继续经过原工作树集成与回执。 [内置专员和隔离快照](2026-12-07-desktop-standalone-worktrees.md)
- 工作台窗口关闭时保留引擎，托盘与系统通知可打开待审批。配置变更重启引擎并换用新端口与令牌。退出走带鉴权的停机请求，断开余下本机连接，暂停调度，取消等待模型的夜间任务并记录延后，最后截断 SQLite WAL。夜间任务可在既有时间窗内补跑。壳进程异常离开时，随包引擎从父进程持有的连接管道收到 EOF 后进入相同停机路径。 [协作和夜间回执](2026-12-07-desktop-peer-transports.md)
- 构建矩阵生成 Apple Silicon DMG、Windows x64 MSI 和 Linux x64 AppImage。`desktop-v*` 标签需要相应签名凭据。macOS 流水线配置 Developer ID 签名和 notarization，Windows 配置 Authenticode，Linux 生成并校验独立 OpenPGP 签名。手动构建支持无发布证书的测试包。 [构建矩阵](../../../../.github/workflows/build-desktop.yml) · [Tauri macOS 签名](https://v2.tauri.app/distribute/sign/macos/) · [Apple 公证](https://developer.apple.com/documentation/security/notarizing-macos-software-before-distribution) · [Tauri Windows 签名](https://v2.tauri.app/distribute/sign/windows/)

### 旧库与回退

源码模式沿用 `run.py`、`.env` 和原工作区数据路径。桌面首次运行在 AppData 建库，也可以用退出或 SQLite 备份后的旧 `brain.db` 初始化 AppData。现有 SQLite 迁移保留历史数据，工作区设置仍通过向导完成。安装包包含本地协作和隔离后端，源码部署可按需选择 Docker 隔离适配器。

### 2026-12-13 首次启动可稍后连接模型

- 3.0 图解第 5 页把模型、工作区与协作放在首次启动向导中。桌面版允许推迟模型连接，仍需用户明确选择专员可以访问的目录。
- `RuntimeSettingsForm` 点击「稍后设置」后只向 `POST /api/settings/runtime` 提交工作区、隔离与协作选项。跳过时忽略填到一半的模型草稿。桌面设置和系统设置保存无关选项时也不提交未修改的主模型。
- `RuntimeSettingsStore` 用有效工作区判断 `configured`。全新安装没有模型时，`settings.json` 的 `model` 为空，不读取遗留模型凭据，也不启用本地 Ollama。已有模型按原配置读取，旧配置和 SQLite 均无需迁移。目录失效会重新进入向导，校验失败保留原配置。
- 桌面引擎复用已有离线模式。新对话页和右上角「桌面设置」都能打开连接表单。配置云端模型仍需对应密钥，回环地址支持无密钥的本地服务。保存并重启后使用新模型，仍保留原会话。

## Alternatives considered

- 复用系统 Python 可以减少应用包体积。固定解释器、wheel 与检索二进制让同一安装包在缺少开发工具的环境里运行，也使原生沙箱能识别所用 Python。
- 为工作台和 Python 使用不同来源可以隔开静态资源与 API。这里使用同一回环来源，保留现有 React 路由、文件端点和 SSE，原生能力由窗口与端口范围限制。
- 在工作区存储设置可以沿用开发环境的 `.env`。桌面设置使用系统凭据库，允许项目目录独立备份、共享或更换。

## Consequences

- 安装包可以直接提供工作台和专员运行时。安装包体积包含 Python 与核心依赖，平台的原生沙箱功能受操作系统权限和版本约束。
- 本机 HTTP 服务只有窗口当前会话可调用。进程重启时正在运行的任务和审批使用原有中断记录，夜间模型任务留下可补跑回执。

## Verification

- Chrome 通过最终 DMG 内的 Python 启动实际回环服务，从首次配置进入工作台。验证了 Keychain 写入、启动时读取、掩码、鉴权 SSE、真实 GLM、Seatbelt 执行 Python 单测、通知深链、Diff 与批准写回，以及退出后的 SQLite 完整性和 WAL 状态。浏览器驱动模拟了原生目录选择和重启桥接。
- macOS 从 DMG 复制出应用，在空 PATH 与独立 AppData 中启动真实 WKWebView。原生目录选择器返回实际项目路径，保存设置后壳创建新回环端口。原生工作台经本机测试网关调用真实 GLM，内置专员在 Seatbelt 内以退出码 0 完成 Python 单测并生成 Diff。检查待审批时，项目文件仍为原值。
- 从最终 DMG 启动内置引擎，用旧 SQLite 的备份初始化隔离 AppData，保留 35 条历史会话轮次。关闭父进程连接管道后，引擎以退出码 0 结束。另以 `SIGTERM` 结束安装包的 Tauri 主进程，随包引擎也结束。两次 SQLite 完整性检查均为 `ok`，WAL 已清空。
- 全量单测收集 288 项。常规运行跳过 18 项，接入真实 Docker 和一次性 Redis 7 后通过 283 项，另 5 项在当前平台跳过。AST 架构门禁、前端构建、Rust 5 项测试和 DMG 校验通过。停机回归覆盖半开的 HTTP 请求、夜间模型等待和重启补跑。
- 在 Linux ARM64 的一次性开发容器中模拟随包探测遭拒，系统 Bubblewrap 接手真实命名空间探测并执行隔离命令。测试使用外层容器的用户命名空间支持。Windows 与 Ubuntu 的安装包实测，以及正式证书和公证流水线，仍需相应系统与发行凭据。当前 Apple Silicon 测试包采用临时签名。
- 解锁后回查上一轮原生实例，21:25 收到人工批准回执，工作区测试文件的返回值由 3 变为 14，实际合并 1 个文件。随后从最终 DMG 安装到新的临时目录，在独立 AppData 启动。macOS 中 Human Agent 的通知开关原为关闭，验收时临时开启，应用显示「已允许系统通知」。主机在第二轮测试任务提交前再次锁屏，系统通知点击、文件保存、托盘退出及通知设置复原仍待走查。当前实测用独立 AppData 和空 PATH 复现缺少开发工具的环境。

### 2026-12-12 桌面依赖与启动复验

- `pyproject.toml` 中的 MCP 运行时已经被主程序引用，旧版 `desktop/scripts/requirements.lock` 遗漏该依赖。按仓库固定的 uv 版本和锁文件头部命令重新解析，补齐 `mcp==1.30.0` 及其传递依赖和哈希。构建继续按锁安装，既有配置和数据库路径不变。
- `tests/test_desktop_runtime.py` 校验主依赖及 desktop、microvm 两组可选依赖的名称和版本范围。缺项会在测试中指出包名。已在 macOS Apple Silicon 临时目录用锁文件安装到独立 Python 3.13 运行时，执行项目自带的随包引擎检查，验证 SQLite、Monty、ripgrep 和启动导入。本次未制作签名安装包，也未在 Windows、Linux 运行安装器。

### 2026-12-13 首次设置与后续连接复验

- `tests/test_desktop_runtime.py` 覆盖只设工作区、配置重读、拒绝无密钥的云端连接、补配模型、清除凭据和切换服务。删除配置文件后，旧凭据不会在首次启动时被自动启用。全量单测 460 项，452 项通过，8 项因 Docker 或操作系统条件跳过。前端构建、Rust 5 项测试、Apple Silicon 测试包签名检查和 DMG 校验通过。
- Chrome 连接实际桌面引擎，模拟原生目录选择和重启桥接。输入不完整的模型地址、名称与测试密钥后点击「稍后设置」，请求中没有模型或密钥字段。受保护目录被拒绝，改选普通目录后进入离线工作台。核对了刷新后的待审批与取消、右上角补配、真实 GLM 问答、只读检索进度与完成后的回放。
- 从 DMG 复制出原生应用，在独立数据目录观察到工作区步骤、启动端口切换和离线首页。另用包内引擎在临时工作区先离线问候，经 `/api/settings/system` 补配模型，重启后沿用原会话调用真实 GLM。测试使用本机转发和一次性钥匙串凭据，结束后清除该凭据，SQLite 完整性检查通过。未验证 Windows 与 Linux 安装包。

### 2026-12-23 CI desktop-rust-checks 夹具

- **设计目标**：`cargo test` 仍走 Tauri `build.rs`，需要 `externalBin`、`resources`（`engine/`）和 `frontendDist`（`web/dist`）路径存在；完整随包引擎仍由默认 `prepare_sidecar.py` 在真实前端构建后生成。
- **代码行为**：`--for-cargo-test` 用与正式打包相同的 `launcher.rs`/`rustc` 路径生成 sidecar，并写入可被完整打包替换的 `engine/` 夹具标记；缺少 `web/dist/index.html` 时补最小占位。CI `desktop-rust-checks` 在 `cargo test` 前调用该模式。
- **实测**：干净工作区执行 `python desktop/scripts/prepare_sidecar.py --for-cargo-test` 后，`cargo test --locked --manifest-path desktop/src-tauri/Cargo.toml` 5/5 通过；`tests/test_prepare_sidecar_cargo_fixtures.py` 覆盖夹具生成与标记区分。
