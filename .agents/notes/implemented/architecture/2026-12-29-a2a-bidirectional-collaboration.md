# Agent Note: 同伴协作网络的双向 A2A 协议集成

Status: implemented

## Problem

原有同伴协作网络通过局域网 mDNS 与无状态 WebSocket 盲中继实现 Human Agent 实例之间的互见与加密咨询，但无法与遵循 Linux Foundation / Google **Agent2Agent (A2A)** 协议的外部异构智能体互通，也无法将本机能力以标准 `AgentCard` 暴露给外部生态；同时前端「同伴协作网络」面板此前仅支持查看状态，缺少外部同伴接入管理和本地口碑分可视化。

## Decision

### 设计依据

- 《Human Agent 类脑设计图解 2.0》第 6–7 页将同伴识别分为“看制服（公开名片）”与“看实操/历史口碑（人脉突触）”。本次落地将 **A2A 作为标准互联协议层**，上层继续完全保留 Human Agent 的类脑认知与安全机制：
  - A2A `AgentCard` 仅作为公开能力声明；每次真实交付的成败结果沉淀在本地 `brain.db` 的 `peer_outcomes` 与人脉突触权重中。
  - 外发任何 A2A 任务前，仍必须通过 Spinal Guard（`peer_consultation`）人工审批。
  - 本机作为 A2A Server 被调用时，必须经显式鉴权（默认强制 Bearer Token / `X-API-Key`），执行端继续隔离在只读共享目录（默认 `data/peer_share`）与只读三工具（`list_workspace_dir`、`rg_search`、`read_file_slice`）。

### 入口与责任边界

1. **契约与端口**：
   - `human_agent/contracts/peer_models.py` 扩展 `PeerSkill`、`PeerCapabilityReputation`、`A2APeerConfig`、`A2AServerConfig`、`A2ATaskRecord` 与动态能力标签函数 `peer_capability_label()`，保持原有 6 类内置能力枚举完全兼容。
   - `human_agent/ports/peer_collaboration.py` 新增 `A2ACollaborationPort` 协议（继承 `PeerCollaboration`），严格保持 Ports & Adapters 依赖方向。
2. **核心图谱与口碑（`human_agent/core/peers/directory.py`）**：
   - `PeerDirectory` 支持匹配 A2A `AgentCard` 中的自定义技能（`id`、`name`、`tags`、`description`），在 `brain.db` 中为自定义技能创建 `concept_a2a_<hash>` 概念节点并与 `NeuronType.PEER` 建立可演化突触边，复用既有加权、降权与 30 天弱边过期剪枝逻辑。
   - 新增 `reputation_snapshot()` 向 UI 输出每位同伴各能力的本地口碑分（0–100）、已验证次数与来源（`a2a` / `declared` / `observed`）。
3. **轻量原生 A2A 适配器（`human_agent/adapters/a2a/`）**：
   - 复用已有依赖 `httpx` 与 `pydantic` 及内置 asyncio HTTP/SSE 服务，零新增重型服务端依赖。
   - `protocol.py`：兼容 A2A v0.3 / v1.0 `AgentCard`、`message/send`、`message/stream`、`tasks/get`、`tasks/cancel` 及 `SendMessage` 等别名。
   - `store.py`：原子写入 `a2a.json`（权限 `0600`，拒符号链接，校验 HTTP/HTTPS URL 与凭据掩码）。
   - `client.py`：自动探测 `/.well-known/agent-card.json` 与 `/.well-known/agent.json`，支持 SSE 流式进度推送与异步 `tasks/get` 轮询/超时取消；将 `completed` 记为 `verified=True`、`input-required` 记为 `needs_input=True, verified=None`（不扣口碑，复用 `pending_peer_topics` 追问）、失败或超时记为 `verified=False`（降权）。
   - `server.py`：有界内存任务表（200 条）与并发上限（4），复用只读共享目录执行器，支持取消与 SSE 状态/产物事件流。
   - `mdns_discovery.py` & `pairing.py`：基于 `zeroconf` 在 `_human-agent-a2a._tcp.local.` 上实现 A2A 局域网零配置广播与发现；仅广播受控公开元信息，发现侧严格校验同子网私有 IPv4 / 回环地址（防 SSRF）。支持「双向 6 位数字配对码确认」（`POST /a2a/pair/{request,poll,claim,cancel}`，仅限局域网/回环访问，120 秒过期）：双方同时弹出相同 6 位配对码，双方各点一次「确认配对」后自动一次性交换专属 Bearer Token（落盘至 `a2a.json` 的 `paired_tokens`，全程无需复制粘贴 Token，双开 Server 时一步完成双向互认）。
4. **聚合服务与 HTTP 路由**：
   - `human_agent/adapters/collaboration/unified.py` 提供 `UnifiedPeerCollaboration`，使现有 LAN mDNS / Relay 共享空间与双向 A2A 共存；即使 `HUMAN_AGENT_SPACE_MODE=disabled` 也可直接热配置 A2A。
   - `human_agent/dashboard/api/routes_a2a.py` 暴露标准协议端点（`GET /.well-known/agent-card.json`、`GET /.well-known/agent.json`、`POST /a2a`、`GET /a2a/tasks/<id>`）及受同源/桌面令牌保护的管理端点（`/api/peers/a2a/agents*`、`/api/peers/a2a/server`、`/api/peers/archive`）。
5. **前端界面**：
   - `web/src/components/organs/PeerSpacePanel.tsx` 与 `web/src/components/layout/Sidebar.tsx` 支持在线添加/刷新/启停/删除外部 A2A 智能体、配置并复制本机 A2A Server 地址与鉴权令牌、手动归档人脉，以及展示每位同伴各能力的本地口碑分进度条。

### 失败行为与旧数据兼容

- A2A Server 默认关闭；关闭状态下所有协议端点均返回 `404`。
- 开启鉴权时未带或携带错误 Bearer Token / `X-API-Key` 返回 `401 Unauthorized`（`WWW-Authenticate: Bearer`），且不执行任务。
- 远端 AgentCard 拉取失败不会阻断保存配置，会在 `last_error` 中展示具体失败原因并允许稍后重试刷新。
- 未配置任何 LAN/Relay 且未启用 A2A Server 与外部 Agent 时，`status.peer_space.enabled` 仍为 `False`，与旧单测和现有工作区零冲突。
- 旧 `brain.db` 无需结构迁移；原有 `peer_outcomes`、`neurons`、`synapses` 继续兼容，A2A 口碑隔离在独立 `room_key="a2a:federation"` 下。

## Alternatives considered

- **引入官方 `a2a-sdk`**：省去手写协议模型，但会引入 Starlette/Uvicorn 等重型服务端依赖，与项目无框架 asyncio HTTP/SSE 服务和轻量桌面打包目标冲突。基于 `httpx` + `pydantic` 的原生实现代码体量可控且便于严格控制 SSRF/超时/审批边界。
- **用 A2A 替代现有 LAN mDNS / Relay**：会丧失局域网零配置发现和受控实操脉冲（余光识人）体验。采用聚合共存模式后，内部同类继续享有 mDNS 零配置与余光脉冲，外部异构走标准 A2A，且全部汇聚到同一套本地人脉突触图谱与 Spinal Guard 审批。

## Verification

- **单元测试与架构门禁（沙箱内实测通过）**：
  - `test_a2a_collaboration.py`（6 项）：覆盖 AgentCard v0.3/v1.0 解析与构造、`a2a.json` `0600` 权限与密钥掩码/保留、自由 A2A 技能在 `PeerDirectory` 中的排序/口碑演化/图谱归档、Bearer/`X-API-Key` 鉴权、JSON-RPC `message/send` + SSE `message/stream` + `tasks/get` + `input-required` 追问、`DashboardServer` 协议端点与管理 API，以及 Spinal Guard `peer_consultation` 审批拦截（拒绝零外发、批准后执行一次并更新本地口碑）。
  - 回归验证：`test_peer_dispatch.py`、`test_peer_graph.py`、`test_peer_identity_crypto.py`、`test_architecture_guardrails.py`（AST 依赖边界、包公共门面、行数预算、禁静默吞异常）、`test_engineering_hardening.py`、`test_supervisor_v2.py`、`test_supervisor_state.py`、`test_system_settings_api.py`、`test_nightly_scheduler.py` 共 73 项全部通过（另有 4 项 `test_desktop_runtime.py` 回环 TCP 用例受命令沙箱无网络/端口监听限制未在沙箱内联网执行）。
- **前端构建验证**：`npm --prefix web run build`（`tsc -b && vite build`）零错误通过，产物已输出至 `web/dist/`。
- **双工作区真实端口 + 真实模型端到端实测（通过）**：
  - 使用两个独立临时工作区（Client A：`127.0.0.1:59483`；Server B：`127.0.0.1:59484`）与真实配置模型（`cpa/deepseek-v4-flash @ http://127.0.0.1:3425/v1`），在 `HUMAN_AGENT_SPACE_MODE=disabled` 下完整走通：
    1. 未启用 A2A Server 时 `GET /.well-known/agent-card.json` 返回 `404`。
    2. 经 `PATCH /api/peers/a2a/server` 启用后，`GET /.well-known/agent-card.json` 返回 `200`（技能 `['legal', 'research']`），未带鉴权访问 `POST /a2a` 返回 `401`。
    3. 实例 A 经 `POST /api/peers/a2a/agents` 通过真实 HTTP 拉取并发现实例 B 名片，初始本地口碑分 `55`。
    4. 实例 A 收到用户外援咨询请求后，真实模型调用原生 `ask_peer`，被 Spinal Guard 以 `peer_consultation` 拦截（此时实例 B 任务数 `0`）；拒绝审批后实例 B 仍为 `0`（无投递）。
    5. 重新发起并批准后，实例 A 经 A2A SSE `message/stream` 派单，实例 B 在只读 `data/peer_share` 中读取 `合规手册.md` 准确核对出违约金上限 `15%` 与审批码 `A2A-VERIFIED-9042`（且未泄露 `peer_share` 之外的私有文件），结果回传至实例 A 原对话。
    6. 本地 `legal` 口碑分由 `55` 涨至 `63`（`verified_count=1`），经 `POST /api/peers/archive` 在 `brain.db` 生成 `NeuronType.PEER` 节点「法务合规同伴B」，重启实例 A 后外部 A2A 配置与口碑分（`63` / `verified=1`）完整保留。
- **网络回环测试复验（通过）**：宿主机复跑 `test_peer_mesh.py`、`test_websocket_relay_wire.py`、`test_desktop_runtime.py`（24 项）与 `test_lan_mdns_wire.py`（3 项），全部通过。
- **双工作区 A2A 局域网 mDNS 零配置自动发现实测（通过）**：
  - 启动两个独立临时工作区（A `127.0.0.1:62424`、B `127.0.0.1:62425`），A 端未填入任何 URL。
  - B 端通过 `PATCH /api/peers/a2a/server` 开启 A2A Server 后自动广播 `_human-agent-a2a._tcp.local.`；A 端零配置自动发现 B、拉取 `/.well-known/agent-card.json`、识别技能 `['legal', 'research']` 并直接完成 A2A 委派回传。
  - B 端关闭 A2A Server 后自动注销 mDNS 广播，A 端自动移除该离线同伴。
