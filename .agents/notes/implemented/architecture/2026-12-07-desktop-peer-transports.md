# Agent Note: 独立桌面版的局域网协作和加密中继

Status: implemented

## Problem

原共享空间通过 Redis 保存在线租约、受控观察和工单回执。普通桌面用户缺少 Redis 时无法发现同伴，也无法发起咨询。迁移需要沿用总管的审批与夜间归档，同时提供可恢复的点对点投递。

## Decision

### 设计依据

- 2.0 图解第 6、7 页定义受控名片、客观战绩观察、夜间人脉归档与按历史信誉选人。3.0 方案把桌面发现改为局域网 mDNS，并保留可选加密房间中继。 [独立桌面版图解](../../../../docs/Human_Agent_独立桌面版类脑设计图解.md) · [实施计划](../../../../docs/PLAN_桌面端独立分发架构实现计划.md)

### 入口与边界

- `WorkspacePeerService` 依赖 `ports.PeerTransport`，保持现有总管协作端口、`ask_peer` 审批和 `PeerDirectory`。工作台侧栏从 `GET /api/peers` 读取在线名片。名片的发现和能力排行由各自既有渠道提供，缺少能力标签的在线同伴仍显示。
- `HUMAN_AGENT_SPACE_MODE=disabled|lan|relay` 切换传输。桌面模式默认启用 `lan`，源码开发启动默认单实例（`disabled`）。原 Redis Streams 传输、`HUMAN_AGENT_SPACE_URL`、`HUMAN_AGENT_INSTANCE_ID` 与 `redis` 可选依赖已移除。
- `lan` 会通过 mDNS 注册 `_human-agent._tcp.local.`。局域网接口广播受控实例标识、公开显示名、专长和指纹。当前发现范围为同子网 IPv4。直连 WebSocket 验证目标和签名，网卡状态变化时重新发现并注册。 [python-zeroconf 接口](https://python-zeroconf.readthedocs.io/en/latest/api.html)
- `relay` 使用 `HUMAN_AGENT_SPACE_RELAY_URL` 和 `HUMAN_AGENT_SPACE_ROOM_CODE`。远程客户端要求 WSS，回环测试可用 WS。中继转发密文、受控公共事件和在线名片。可在本机运行 `.venv/bin/python scripts/peer_relay_server.py --host 127.0.0.1 --port 8764`。直接提供公网 WSS 时传入 PEM 证书的 `--cert` 和私钥的 `--key`，或在回环端口前配置 TLS 反向代理。中继不保留聊天或离线队列。现阶段提供 Human Agent 协议，外部 A2A 工单互操作保留在设计范围。 [WebSocket 服务端接口](https://websockets.readthedocs.io/en/stable/reference/asyncio/server.html)
- Ed25519 签名把名片和事件绑定到首次启动生成的身份。定向工单、结果和确认回执使用 X25519、HKDF 和 ChaCha20-Poly1305 加密。公开脉冲正文仅有经过白名单校验的能力类别和工作编号。房间码承担发现和路由，签名验证的是实例密钥。只有现有审批授权的发送端工单才进入投递队列。收件端仍使用单独的只读共享目录。 [X25519 文档](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/x25519/)

### 回执与旧库

- 局域网与中继共享本地 SQLite 队列。发送端重试到收到对应回执或工单过期。接收端按发送实例和工单号去重，服务中断后把已开始的工单标为结果未知，待执行的工单可恢复。慢连接按上次发送时间重新排队。公开观察独立补发，重连时最多传最近 32 条本地脉冲。
- 协作队列按工作区和房间隔离，在应用数据目录持久化身份与回执。原 `brain.db` 中已归档的历史同伴节点与突触继续保留。夜间人脉仍由 APScheduler 调度，归档结果和执行回执写入原 `brain.db`。本地队列有持久的数据时，传输离线仍可归档已发现的记录。

## Alternatives considered

- 只保留 Redis 容易复用租约和 Streams 补投，适合已有服务端部署。普通桌面协作采用局域网直连和本地回执，因此低成本安装即可发现同伴。
- 使用中心房间服务器保存消息可以给离线机器补投。当前转发端保留在线路由，重试和去重在各端的 SQLite 执行，避免把工单和审批内容交给中心保存。
- 应用层仅用房间口令加密可以简化加入。口令优先为可输入的房间标识，任务内容使用每台机器持有的公钥身份密钥单独加密。

## Consequences

- 桌面应用可在普通局域网无 Redis 地发现同伴，并保留原审批、私有工单和夜间人脉记录。中继能看到连接地址、路由标识和公开名片。持续离线超过任务有效期的请求保留超时结果。
- 不支持组播或网络被隔离时，局域网发现可能离线，聊天和本地工作仍可用。Windows 的身份保护代码走 DPAPI，当前真实身份交换与 LAN 测试在 macOS 验证。

## Verification

- 全量单测运行 281 项。常规环境跳过 18 项，启用真实 Docker 和一次性 Redis 7 后 276 项通过，5 项因当前平台跳过。AST 门禁、旧 SQLite 备份测试和前端构建通过。
- macOS 两个 LAN 实例使用自动选取的网络接口、独立临时工作区和独立 SQLite。工作台 18852、18853 显示彼此。真实 GLM 发起的工单在刷新后被拒绝，对端没有执行痕迹。重新发起并批准后，对端从只读共享目录读取测试资料，结果回到原请求对应的对话。检索专员生成真实文件后发出公开脉冲，接收端持久化消息正文只有类别和编号。模拟缺少 Redis Python 依赖后，LAN 启动和注册仍通过。
- 同次验收用真实 Redis 在 18854、18855 复验发现、拒绝、批准和脉冲。两种传输都在北京时间 20:08:00 由真实调度时钟触发归档。各工作区生成一条成功回执并持久化同伴节点，重启后回执的内容和次数一致。
- WSS 用临时可信证书实测转发两个完整实例的定向密文工单，收到匹配的结果。公开正文校验、跨房间隔离、重连和拒绝不合法名片由 10 项回环 WebSocket 测试覆盖。Chrome 在桌面和 390 × 844 视口检查了同伴列表。
