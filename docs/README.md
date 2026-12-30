# Human Agent 文档索引

本仓库同时保存主线运行规范与历史阶段设计文档。为控制维护面，以下明确主线模块、冻结子系统、文档归档以及安全兜底契约。

## 1. 主线 vs 冻结子系统

| 类别 | 模块 / 目录 | 状态 | 控制开关 |
| --- | --- | --- | --- |
| 主线核心 | `core/supervisor/`、`core/memory/`、`core/orchestration/`、`core/spinal_guard/`、`dashboard/api/`、`web/` | 活跃维护与日常 dogfood | 默认开启 |
| 冻结子系统 | `core/cognition/`（19 个文件已通过 AST 门禁锁定） | 冻结，不新增隐喻模块 | `HUMAN_AGENT_DECISIONS=0` |
| 冻结子系统 | `adapters/peer_space/`、`adapters/collaboration/` | 冻结，仅修回归 | `HUMAN_AGENT_SPACE_MODE=disabled` |
| 冻结子系统 | `channels/im_gateway/` | 冻结，仅修回归 | `HUMAN_AGENT_ENABLE_IM_GATEWAY=0` |

## 2. 设计图解 PDF（已迁入 `docs/design/`）

根目录的 5 份受跟踪设计图解 PDF 已通过 `git mv` 归入 `docs/design/`，避免污染仓库根视图：

- `docs/design/Human Agent 类脑设计图解 2.0（神经元大脑与躯体版）.pdf`（总管/专员/审批核心参考）
- `docs/design/Human Agent 类脑设计图解 3.0（全联想神经网络大脑版）.pdf`（去上下文主轴、统一联想图谱与跨机群居演进蓝图）
- `docs/design/Human Agent 类脑设计图解 3.0（独立躯体与桌面分发版）.pdf`
- `docs/design/Human Agent 专员全能配置设计图解（技能、MCP、记忆与运行边界版）.pdf`
- `docs/design/Human Agent 自主思考与主动感知设计图解（双系统快筛、前瞻记忆与分级行动版）.pdf`
- `docs/design/Human Agent 设计构想与核心原理整理（定稿版）.pdf`

## 3. SPEC / PLAN 文档分类

### 主线活跃规范
- `SPEC_全联想神经网络大脑架构（去上下文主轴与统一记忆图谱）.md`（V3.0 全联想大脑主干规范，已于 2026-12-29 100% 落地替代锯齿上下文与双库双轨；详见 `.agents/notes/implemented/architecture/2026-12-29-v3-associative-neural-brain.md`）
- `SPEC_下一代通用验收引擎_动态清单与独立验证眼架构.md`（动态验收清单、三层验收管道与独立只读验证眼重构设计）
- `REVIEW_工程现状与类脑理念落差评估.md`（2026-12-28 架构与理念落差评审及 P0–P2 收敛路线）
- `SPEC_前端工作台体验与Agent可观测性升级方案.md`
- `SPEC_桌面端独立分发架构_去Docker去Redis与内置手脚迁移方案.md`
- `PLAN_大脑机制缺陷清单与逐项优化路线图.md`

### 历史阶段规范（作为契约与回溯参考，不随每次小改动同步重写）
- `SPEC_锯齿形免压缩上下文窗口与按需检索架构.md`（已由 V3.0「1+1+1」极简意识帧彻底替代）
- `SPEC_下一代类脑记忆与上下文引擎架构.md`（已合并收敛入 V3.0 统一联想记忆图谱）
- `SPEC_专员模块_外部CLI手脚与小脑协同实现方案.md`
- `SPEC_大脑上下文记忆_话题目录与主动回查机制.md`
- `SPEC_跨会话情景记忆与渐进式回查架构.md`
- `SPEC_专员全能配置与作用域隔离架构.md`
- `SPEC_动态专员生成与类脑演进架构.md`
- `SPEC_自主思考与主动感知架构.md`
- `PLAN_桌面端独立分发架构实现计划.md`
- `HANDOFF_跨会话情景记忆实现交接.md`
- `Human_Agent_专员模块类脑设计图解.md`
- `Human_Agent_独立桌面版类脑设计图解.md`

## 4. 脊髓规则（SpinalGuard）纵深防御契约

`core/spinal_guard/` 中的全零正则字符串/AST 规则匹配仅作为**第一层低延迟预筛**，不单独承担不可绕过的安全保证。真正兜底由三层共同成立：

1. **规则预筛（SpinalGuard）**：匹配明显危险操作与工单元数据，立即挂起生成 `SPINAL_HOLD`。
2. **审批挂起（Human-in-the-Loop）**：所有受保护动作、定向同伴工单与工具调用均须经用户确认后放行，拒绝则不执行。
3. **运行隔离（Sandbox）**：命令与文件操作限定在原生隔离（macOS Seatbelt / Linux Bubblewrap）、Docker 容器或 MicroVM 沙箱中执行，隔离不可用时直接返回可操作错误。
