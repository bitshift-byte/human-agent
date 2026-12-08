# Human Agent 类脑设计图解 3.0（独立躯体与桌面分发版）

> `ARCHITECTURE & DESIGN BLUEPRINT · V3.0 STANDALONE DESKTOP EDITION`
> **核心愿景**：脱掉开发者专属的笨重外接管线（Docker、Redis、第三方编码 CLI 与系统 Git），为神经元大脑长出**自带免疫皮肤、原生双手、后悔快照与声波听觉**的完整自给自足躯体，打包成普通人双击即可装进自己电脑的独立桌面应用。

> [!IMPORTANT]
> **独立个体全景公式**：
> `Human Agent 桌面版 = 神经元图谱大脑（Supervisor）+ 原生双手与后悔快照（内置 ACI & 免 Git）+ 系统免疫皮肤（免 Docker 原生沙箱）+ 零配置声波社交（免 Redis 局域网/中继）+ Tauri 轻量躯壳`

---

## 一、为什么必须“脱掉外骨骼”？从机房走向每个人的电脑

在原型期，智能体像躺在实验室里的半机械人——自己只有一颗大脑，干活要插着 **Docker 容器管**、说话要连着 **Redis 总机房**、写代码要借用别人的 **Claude Code / Codex 机械臂**。开发者不觉得麻烦，但任何一个下载安装包的普通用户，绝不会为了装一个助手先去配一整套程序员全家桶。

```mermaid
flowchart LR
    subgraph Old["过去：插满外接管线的“实验室原型”"]
        direction TB
        O1["需装 Docker Desktop (500MB+ 虚拟机)"]
        O2["需搭 Redis 服务器 (配连接串才能社交)"]
        O3["需装 Codex / Claude CLI + 系统 Git + Python"]
        O4["手改 .env 配置文件才能启动"]
    end

    subgraph New["现在：自给自足的“独立生命体安装包”"]
        direction TB
        N1["系统原生免疫皮肤 (5ms 秒开，零容器依赖)"]
        N2["同屋声波直连 + 房间码信使 (零数据库配置)"]
        N3["出厂自带敏捷双手 + 内置文件时光机"]
        N4["双击 .dmg / .exe 即用，托盘 24h 安静值守"]
    end

    Old ==>|"躯体自给化迁移\n(大脑 core 零改动)"| New
```

| 对比维度 | 开发者外接管线模式（现状） | 独立桌面生命体模式（3.0 目标） |
| :--- | :--- | :--- |
| **首次安装门槛** | 需装 Python、Docker、Git、Redis、第三方 CLI，门槛极高 | **双击一个安装包（`.dmg` / `.msi`）即刻运行**，零前置环境 |
| **后台资源开销** | Docker 虚拟机常驻吃数 GB 内存，拉起容器慢 | **原生进程 + 系统 WebView**，空闲内存几十 MB，5 毫秒响应 |
| **核心大脑改动量** | 大脑微内核已通过 `ports/` 与外设完全解耦 | **`core/` 大脑代码零推翻**，仅升级外围躯体适配器 |

---

## 二、脱掉笨重太空服（去 Docker）：长出贴身的“系统免疫皮肤”

传统做法为了怕手脚闯祸，每次运行脚本都套上一整件几百兆的“Docker 太空服”。类脑独立版借鉴 **Anthropic `srt`**、**OpenAI `codex-rs`** 与学术界 ***Sandlock / IsolateGPT*** 架构，直接使用操作系统内核自带的“免疫皮肤”贴身防护。

```mermaid
flowchart TD
    Brain["大脑下发计算 / 脚本 / 测试工单"] --> Router{"按任务轻重自动选皮肤"}

    Router -->|"写脚本算数据 / 处理表格 / 画图表"| Tier1["第一层：语言级微细胞 (Pydantic Monty / WASI)\n• Rust 安全 Python 虚拟机，1~5ms 瞬时跑完\n• 内存物理隔绝，Mac / Win / Linux 100% 一致"]
    Router -->|"跑终端命令 / 项目构建与验收测试"| Tier2["第二层：系统内核免疫皮肤 (OS Native Sandbox)\n• macOS: Seatbelt (sandbox-exec)\n• Windows: Job Objects + Restricted Token / AppContainer\n• Linux: Landlock LSM + Seccomp"]

    Tier1 & Tier2 --> Rules["底层铁律：默认断外网 · 只准写任务临时目录 · 物理屏蔽 ~/.ssh 与密钥"]
    Rules -->|"碰到删库 / 外发 / 改主目录"| Spinal["脊髓条件反射秒挂起 -> 桌面红灯弹窗等你拍板"]
```

* **平时轻装上阵**：不用装 Docker，不用拉镜像，电脑不发烫、风扇不狂转。
* **贴身内核结界**：直接调用苹果、微软、Linux 系统内核自带的权限锁——手脚就算中了提示词注入，也摸不到你的微信记录、浏览器密码和私钥文件。
* **双层配合脊髓**：静态目录边界由操作系统内核死锁（越界直接拒绝），动态危险动作由 `SpinalGuard` 脊髓层秒级弹窗让你拍板。

---

## 三、撤掉中心电话总机（去 Redis）：同屋声波直连，异地信使传书

人类交朋友不需要每个人家里先装一台电信局交换机（Redis）。借鉴 ***Internet of Agents (IoA)***、***DeLM*** 论文与 **Apple AirDrop / LocalSend / A2A** 机制，把“中心数据库排队”升级为自然的**两级声波社交**：

```mermaid
flowchart LR
    subgraph LAN["1. 同处一室（同一 Wi-Fi 办公室 / 家庭）"]
        direction TB
        A["你的电脑 Agent"] <-->|"mDNS 声波余光自动发现\n点对点签名直连 (零配置)"| B["同事的电脑 Agent"]
    end

    subgraph WAN["2. 跨城远程协作（不同网络）"]
        direction TB
        A2["你的电脑 Agent"] <-->|"输入同一个房间码\n端到端加密 (E2EE)"| Relay["轻量无状态信使驿站\n(WebSocket 盲中继，不存隐私)"]
        Relay <-->|"只转密文信封"| C["远端伙伴 Agent"]
    end
```

* **同屋自动看见（mDNS 零配置）**：两台装了 Human Agent 的电脑连上同一个办公室 Wi-Fi，就像两位同事走进同一间屋子——自动通过本地组播“看见”对方的公开工牌与专长，**不用配一行 IP 或数据库地址**。
* **异地房间码直通（无状态盲中继）**：不在同一个局域网时，填一个房间口令即可通过轻量 WebSocket 驿站加密传书；驿站只管递信封、看不见内容，所有**人脉口碑分依然只记在每个人自己电脑的 `brain.db` 里**。
* **外发必经审批**：和以前一样，公开余光只广播“修好了某类问题”的匿名战绩；真正要向别人请教发工单（`ask_peer`），必须先弹窗经你点头才发出。

---

## 四、告别借手干活（去外部 CLI & 系统 Git）：长出原生双手与时光快照

不能指望普通用户的电脑里装了付费的 Claude Code、Codex，甚至不能指望他的 Windows 电脑装了程序员的 `git` 命令。借鉴普林斯顿 ***SWE-agent (ACI)*** 论文与 **Block Goose / Zed ACP** 标准，把双手彻底收归自带，同时保留外挂插槽：

```mermaid
flowchart TD
    Cerebellum["小脑协调器 Cerebellum (串行接力 / 双手并行 / 失败回打)"]

    Cerebellum --> Native["出厂标配：原生灵巧双手 (Built-in ACI)\n• 内置 5MB 极速搜索器 (ripgrep)\n• 结构化精准手术刀 (apply_patch + 语法自检)\n• 直接支持多专员并行分工与小脑编排"]
    Cerebellum --> TimeMachine["出厂标配：内置文件时光机 (免系统 Git)\n• 内嵌 libgit2 / 写时复制 (CoW) 快照引擎\n• 普通桌面文件夹也能隔离试改、看 Diff、一键批准或回滚"]
    Cerebellum -.->|"极客可选插槽"| ACP["标准外设接口 (ACP / MCP 协议)\n电脑装了 Claude Code / Codex / Office 插件可一键挂载"]
```

| 能力维度 | 旧方案（绑死外部 CLI + 系统 Git） | 3.0 方案（原生 ACI 双手 + 标准外设槽） |
| :--- | :--- | :--- |
| **普通用户开箱体验** | 没装外部 CLI 就没法跑多专员写编排；非 Git 文件夹受限 | **装完即拥有完整检索、编码、改文档、画图表与多手协同能力** |
| **普通文件夹防改坏** | 依赖电脑系统已安装 `git` 命令行 | **自带内置时光快照**，桌面随便建个文件夹也能先看修改对比再拍板 |
| **极客扩展性** | 每支持一个 CLI 都要写脆弱的私有输出解析器 | 统一走 **ACP / MCP 国际标准插槽**，有外设自动增强，没外设绝不报错 |

---

## 五、装进一个安装包：Tauri 轻量躯壳 + 24 小时贴身管家

借鉴 **Jan.ai、Cherry Studio、Goose Desktop** 的成熟桌面工程实践，不选笨重的 Electron（空壳上百兆），而是采用 **Tauri v2（Rust 原生壳）+ 内嵌独立 Python 引擎（Sidecar）**：

```mermaid
flowchart LR
    Icon["用户双击安装包\n(.dmg / .msi / .AppImage)"] --> Shell["Tauri v2 原生轻量躯壳 (~12MB)\n• 直接渲染现有 React 19 工作台与神经元脑图\n• 系统托盘常驻 + 红灯原生弹窗通知 + 自动更新"]
    Shell -->|"随机本机端口 + 一次性密钥"| Engine["随包内嵌 Python 3.13 心脏 (Sidecar)\n• 自带全套大脑、SQLite 记忆库与原生手脚\n• 用户电脑无需安装 Python"]
    Engine --> Vault["系统级隐私保险箱\n• 记忆库落盘标准 AppData 目录\n• API Key 存入系统钥匙串 (Keychain)，告别手改 .env"]
```

1. **首次打开像普通 App 一样丝滑**：弹出简洁引导卡——选一个常用模型（填 API Key 或一键连本机免费的 Ollama）、选一个工作文件夹，30 秒开聊。
2. **合上窗口不等于“脑死亡”**：点关闭退回右上角/右下角系统托盘安静休眠（几乎不占 CPU），定时巡检到异常亮红灯原生通知，凌晨空闲自动完成“睡眠修剪突触”。

---

## 六、站在巨人肩膀上：前沿论文与标杆工程参考

| 改造领域 | 核心学术论文 / 标准协议 | 对标优秀开源与商业实现 | Human Agent 吸收的精华 |
| :--- | :--- | :--- | :--- |
| **免容器安全沙箱** | ***Sandlock*** (2025/2026 无特权内核沙箱)<br>***IsolateGPT*** (NDSS 2025 能力隔离) | **Anthropic `srt`**<br>**OpenAI `codex-rs`**<br>**Pydantic `Monty`** | 静态内核锁死目录与外网 + 动态脊髓审批 + 毫秒级脚本微虚拟机 |
| **去中心化群居协作** | ***Internet of Agents (IoA)*** (ICLR)<br>***DeLM*** (2026 异步去气泡协作)<br>**Google / LF `A2A` 协议** | **LocalSend (`mDNS`)**<br>**Iroh (QUIC P2P)**<br>**Syncthing 盲中继** | 同 Wi-Fi 零配置声波互见 + 跨网房间码端到端加密传书，彻底告别 Redis |
| **原生手脚与外设解耦** | ***SWE-agent (ACI)*** (Princeton NeurIPS)<br>**Zed & JetBrains `ACP` 协议** | **Block `Goose` Desktop**<br>**OpenHands-ACI** | 自带 `ripgrep` + `apply_patch` + 内嵌快照时光机；外部 CLI 退为可选插件 |
| **轻量跨平台桌面分发** | OS Sidecar & Capability Security | **Jan.ai / Cherry Studio / AnythingLLM** | Tauri v2 原生壳 + `python-build-standalone` 内嵌运行时 + 系统钥匙串管密钥 |

---

## 七、一张表看懂：人体进化映射与四步落地路线

### 1. 全景结构映射表

| 人体生理结构 | 过去（实验室外接态） | 3.0 独立桌面版模块 | 对普通用户的直接价值 |
| :--- | :--- | :--- | :--- |
| **大脑皮层 & 海马体** | `Supervisor` + `SQLite` | **原封不动保留**（迁入系统 AppData） | 越用越懂你、跨会话不断片、换话题不串台 |
| **免疫皮肤（防闯祸）** | 外接笨重的 Docker 引擎 | **`Monty` 微沙箱 + 三端 OS 原生内核沙箱** | 不用装 Docker，跑代码秒开且严防碰隐私文件 |
| **敏捷双手（干实活）** | 借用外部 Codex / Claude CLI | **内置 ACI 编码与检索专员 + ACP 可选插槽** | 不花冤枉钱装第三方工具，开箱就能改代码做报告 |
| **动作后悔药（防改坏）** | 依赖电脑装过 `git` 命令行 | **内嵌快照时光机（`pygit2` / CoW 快照）** | 普通桌面文件夹也能先看修改对比、点同意才覆盖 |
| **耳朵与嗓子（找同伴）** | 必须自己架设 Redis 服务器 | **mDNS 局域网自动发现 + 房间码加密中继** | 同办公室打开软件自动认识同事 Agent，零配置协作 |
| **完整躯壳（住进电脑）** | 命令行敲 `python run.py` | **Tauri v2 安装包 + 托盘管家 + 钥匙串** | 双击图标就能用，关窗口后台值守，API Key 安全加密 |

### 2. 四步平滑换装路线（每步独立可用、不伤大脑分毫）

1. **第一步（长出原生双手）**：强化内置 `代码专员`（补齐结构化补丁与内置 `ripgrep`）并接入小脑编排；引入免系统 `git` 的快照隔离；外部 CLI 改为可选插件。
2. **第二步（换上免疫皮肤）**：落地三端 OS 原生沙箱与 `Monty` 脚本沙箱，把 Docker 降级为服务端可选项。
3. **第三步（开通声波社交）**：落地 mDNS 局域网零配置发现与轻量 WebSocket 房间中继，彻底移除客户端 Redis 依赖。
4. **第四步（封装独立安装包）**：套上 Tauri v2 桌面壳与内嵌 Python 运行时，加上首次启动图形化向导与系统钥匙串，一键编译出 Mac / Windows / Linux 安装包。
