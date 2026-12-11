# Human Agent 专员全能配置与作用域隔离架构设计方案

> **状态**：设计草案（SPEC）  
> **配套图解**：[Human Agent 专员全能配置设计图解（技能、MCP、记忆与运行边界版）.pdf](../Human%20Agent%20%E4%B8%93%E5%91%98%E5%85%A8%E8%83%BD%E9%85%8D%E7%BD%AE%E8%AE%BE%E8%AE%A1%E5%9B%BE%E8%A7%A3%EF%BC%88%E6%8A%80%E8%83%BD%E3%80%81MCP%E3%80%81%E8%AE%B0%E5%BF%86%E4%B8%8E%E8%BF%90%E8%A1%8C%E8%BE%B9%E7%95%8C%E7%89%88%EF%BC%89.pdf)  
> **设计依据**：《Human Agent 类脑设计图解 2.0（神经元大脑与躯体版）.pdf》（第 1–5 页）、[AGENTS.md](../AGENTS.md)、[SPEC_动态专员生成与类脑演进架构.md](SPEC_%E5%8A%A8%E6%80%81%E4%B8%93%E5%91%98%E7%94%9F%E6%88%90%E4%B8%8E%E7%B1%BB%E8%84%91%E6%BC%94%E8%BF%9B%E6%9E%B6%E6%9E%84.md)

---

## 1. 目标总览与设计对照

### 1.1 目标
当前专员在新建时仅能设置身份与粗粒度能力模板（`display_name`、`topic_key`、`core_summary`、`capability_profile`、`trigger_cues`、`skill_markdown`、`pinned`、`allowed_tools`、`runtime_backend`），而外部 **MCP 工具服务**、**外部 Skills（`SKILL.md`）**、**上下文与长期记忆**、**模型与预算参数** 均为全局共享一锅端，无法做到按专员精准装配与隔离。

本方案在不破坏现有 **Ports & Adapters + AST 架构门禁 + SpinalGuard 安全边界** 的前提下，为每个专员提供统一的版本化配置契约 `OrganRuntimeConfig`，支持给专员独立配置：
1. **Skill 绑定与预装**：按专员限定可见 `skill_id` 白名单，并支持将指定技能预注入该专员的系统指令；
2. **MCP 作用域与只读收紧**：按专员限定可见 `server_id`、工具白名单及强制只读，并在中间件层做二次硬校验；
3. **三层记忆作用域与写治理**：支持用户画像/项目上下文继承、专员私有 `MEMORY.md` + HCME 命名空间隔离、跨专员共享命名空间，以及基于客观验收门控的夜间蒸馏写回；
4. **模型、推理预算与执行边界**：支持专员级模型/温度/推理预算覆写（引用集中凭证库，不落明文密钥）、步数与超时上限、工具黑名单与加严审批、默认工作目录范围与验收命令、外部 CLI 参数透传；
5. **可扩展配置与 YAML Frontmatter 互操作**：通过 `schema_version` + `extra` 扩展槽容纳未来新配置（如定时绑定、通道路由），并支持与 `SKILL.md` 的 YAML Frontmatter 双向同步。

### 1.2 设计目标、代码已具备能力与本方案新增能力对照

> 严格区分「前沿设计目标」「代码已具备能力」与「本方案新增能力」，避免混淆设计态与运行态事实。

| 维度 | 前沿设计目标 | 代码已具备能力（已核查现状） | 本方案新增能力（待实现） |
| :--- | :--- | :--- | :--- |
| **专员配置形态** | 声明式统一配置，可版本化与人类可读（Claude Code YAML Frontmatter / Deep Agents） | `DynamicOrganSpec`（[dynamic_organ_models.py](../human_agent/contracts/dynamic_organ_models.py)）支持名称、领域、模板、触发词、手册、工具子集、执行器与锁定状态；SQLite 表 `dynamic_organs` 存储全量专员记录 | 新增 `OrganRuntimeConfig`（`schema_version=1`）嵌套契约；SQLite `dynamic_organs` 仅增 1 列 `config_json`；支持与 `.human-agent/organs/<organ_id>/SKILL.md` YAML Frontmatter 互操作 |
| **MCP 能力隔离** | 按子代理授权 Scoped MCP，渐进披露防 Context Bloat | [adapters/mcp/tools.py](../human_agent/adapters/mcp/tools.py) 已实现 `mcp_search_tools` + `mcp_call_tool` 渐进元工具；[runner.py](../human_agent/adapters/subagent_runtime/langgraph_runner/runner.py#L363-L413) 将所有 `enabled` 的 MCP 暴露给全部专员并做审批拦截 | `McpBindingConfig`（`inherit_all` / `scoped` / `none` + server/tool 白名单 + `read_only_only`）；检索过滤 + `@wrap_tool_call` 硬核验防伪造调用 |
| **Skills 能力装配** | 元数据索引 → 按需加载 → 预装注入，按子代理裁剪可见集合 | [adapters/skills/tools.py](../human_agent/adapters/skills/tools.py) 已实现 `skill_search` / `skill_load` / `skill_read_reference` 三层加载；[runner.py](../human_agent/adapters/subagent_runtime/langgraph_runner/runner.py#L499-L505) 全局暴露前 12 条技能摘要 | `SkillBindingConfig`：`allowed_skills` 裁剪可见范围 + `preload_skills` 受预算自动注入首轮提示词 |
| **专员级记忆与写治理** | 三层作用域（全局/组/私有）+ 严格写治理防 Memory Poisoning（*LEGOMem* / *MIRIX* / *E-mem*） | HCME v2（[memory_models.py](../human_agent/contracts/memory_models.py) 原生含 `specialist` 节点类型）；[bridge.py](../human_agent/adapters/memory_markdown/bridge.py) 双向同步全局 `USER.md` / `MEMORY.md`；[TaskContextPack](../human_agent/contracts/orchestration_models.py#L66-L128) 截断 1200 字注入；[organ_records.py](../human_agent/adapters/storage/sqlite/organ_records.py) 记账与夜间蒸馏 | `MemoryBindingConfig`：读通道控制继承/私有/共享组与按需检索工具 `organ_memory_recall`；写通道强制默认走客观验收后夜间蒸馏（`nightly_distill`）落入 `.human-agent/organs/<organ_id>/MEMORY.md` 与 HCME 私有命名空间，禁止污染全局事实 |
| **模型、预算与边界** | 模型分档降本、Guardrails、步数/超时硬预算、目录Scope 约束 | `LangGraphSubAgentRuntime` 写死全局 `OPENAI_MODEL`、`temperature=0.1`、`max_steps=100`；`CliSubAgentRuntime` 默认 `timeout=600`；`OrganTicket` 已支持 `scope_paths` 与 `verify_command` | `ModelOverrideConfig`（引用凭证库档位 `provider_profile`）+ `ExecutionPolicyConfig`（步数、超时、黑名单、加严审批工具、默认目录边界与默认验收命令） |

### 1.3 前沿工程实践与学术研究依据
- **Claude Code Custom Subagents**（`.claude/agents/*.md`）：YAML Frontmatter 统一声明 `model`、`effort`、`tools` / `disallowedTools`、`skills`、`mcpServers`、`memory`、`maxTurns`、`isolation`，实现单一子代理的上下文隔离阀（One-Way Context Valve）。
- **LangGraph Deep Agents / OpenCode**：提出 Context Quarantine 与 Tool Budget——主协调器只保留轻量路由能力，重工具集（MCP / Skills）仅按职责下放到对应 Subagent，并按 Agent / Assistant / User 分层隔离记忆路径。
- **Letta (MemGPT) / OpenAI Agents SDK / Google ADK**：将核心记忆块（Core Memory Blocks）、执行预算上限（Budgets）、声明式护栏（Guardrails）与生命周期钩子作为一等配置。
- **多智能体记忆隔离与写治理（2025–2026 研究共识）**：无隔离共享记忆是引发幻觉级联与 Memory Poisoning 的主因；*LEGOMem*（2025）验证了「编排级程序记忆」与「子代理程序记忆」应按角色隔离；*MIRIX*（2025）与 *E-mem*（2026）强调分层记忆池与上下文连续性重建；MCP Progressive Disclosure 范式指出通过元工具按需加载与按代理授权，可避免 20%–40% 的无效 Schema 上下文膨胀。

---

## 2. 架构红线与 Ports & Adapters 边界

1. **安全上限不可越权（Hard Envelope Principle）**：
   - `capability_profile`（`research_readonly` / `workspace_inspect` / `engineering_sandbox` / `cli_delegate`）与 `SpinalGuard` 永远是**权限天花板**。
   - `OrganRuntimeConfig` 只能**绑定或收紧**能力，绝不能让只读专员突破沙箱写文件或绕过审批调用写型 MCP。
2. **Ports & Adapters 依赖方向与 AST 门禁**（受 [test_architecture_guardrails.py](../tests/test_architecture_guardrails.py) 强制约束）：
   - `human_agent/contracts/`：存放 `OrganRuntimeConfig` 及子 dataclass（纯标准库）。
   - `human_agent/ports/`：扩展 `SubAgentRuntime.run_task` 与 `TicketRuntime` 契约，不引入具体框架或存储实现。
   - `human_agent/core/`：在 `DynamicOrganManager`（[manager.py](../human_agent/core/dynamic_organs/manager.py)）进行纯确定性的配置合法性校验与合并策略，严禁导入 `sqlite3`、`openai`、`adapters`、`organs`、`dashboard`。
   - `human_agent/adapters/`：由 `SQLiteDynamicOrganStore` 负责 `config_json` 迁移及私有 `MEMORY.md` 原子事务；由 `build_mcp_tools` / `build_skill_tools` / `LangGraphSubAgentRuntime` / `CliSubAgentRuntime` 负责运行时过滤与硬拦截。
   - `human_agent/organs/dynamic/`：由 `DynamicOrganAdapter`（[organ.py](../human_agent/organs/dynamic/organ.py)）合并工单覆盖与专员默认策略，透传配置到运行时。
   - 跨子包导入一律通过子包 `__init__.py` 公开出口。
3. **模型提议，程序裁决**：
   - 大脑自动创建专员时，默认只产出最小安全配置；核心密钥、权限裁决、记忆晋升与写回门控均由程序根据结构化状态执行。

---

## 3. 核心契约设计（`contracts/` & `ports/`）

### 3.1 `OrganRuntimeConfig` 契约定义（`human_agent/contracts/dynamic_organ_models.py`）

```python
@dataclass(slots=True)
class SkillBindingConfig:
    mode: Literal["inherit_all", "scoped", "none"] = "inherit_all"
    preload_skills: list[str] = field(default_factory=list)
    allowed_skills: list[str] = field(default_factory=list)
    preload_char_budget: int = 4000


@dataclass(slots=True)
class McpBindingConfig:
    mode: Literal["inherit_all", "scoped", "none"] = "inherit_all"
    allowed_servers: list[str] = field(default_factory=list)
    allowed_tools: dict[str, list[str]] = field(default_factory=dict)
    read_only_only: bool = False


@dataclass(slots=True)
class MemoryBindingConfig:
    inherit_user_profile: bool = True
    inherit_project_context: bool = True
    private_memory: bool = True
    shared_namespaces: list[str] = field(default_factory=list)
    recall_mode: Literal["inject_only", "on_demand_tool"] = "inject_only"
    write_policy: Literal["none", "nightly_distill", "private_direct"] = "nightly_distill"
    context_token_budget: int = 1200


@dataclass(slots=True)
class ModelOverrideConfig:
    provider_profile: str | None = None
    model: str | None = None
    temperature: float | None = None
    reasoning_effort: Literal["low", "medium", "high"] | None = None


@dataclass(slots=True)
class ExecutionPolicyConfig:
    max_steps: int | None = None
    timeout_sec: float | None = None
    disallowed_tools: list[str] = field(default_factory=list)
    extra_approval_tools: list[str] = field(default_factory=list)
    default_scope_paths: list[str] = field(default_factory=list)
    allow_web_search: bool | None = None
    pinned_reference_files: list[str] = field(default_factory=list)
    default_verify_command: str | None = None
    output_style_hint: str = ""
    cli_model: str | None = None
    cli_extra_args: list[str] = field(default_factory=list)


@dataclass(slots=True)
class OrganRuntimeConfig:
    schema_version: int = 1
    skills: SkillBindingConfig = field(default_factory=SkillBindingConfig)
    mcp: McpBindingConfig = field(default_factory=McpBindingConfig)
    memory: MemoryBindingConfig = field(default_factory=MemoryBindingConfig)
    model: ModelOverrideConfig = field(default_factory=ModelOverrideConfig)
    execution: ExecutionPolicyConfig = field(default_factory=ExecutionPolicyConfig)
    extra: dict[str, Any] = field(default_factory=dict)
```

- 在 `DynamicOrganSpec` 中新增字段：`config: OrganRuntimeConfig = field(default_factory=OrganRuntimeConfig)`，并同步导出 `OrganRuntimeConfig` 及五个子配置类到 `human_agent/contracts/__init__.py`。
- **向后兼容默认值**：当 `config_json` 为 `{}` 时，`SkillBindingConfig.mode` 与 `McpBindingConfig.mode` 均为 `"inherit_all"`，所有旧专员运行行为与改造前完全一致。

### 3.2 端口扩展（`human_agent/ports/subagent_runtime.py`）
- `SubAgentRuntime.run_task` 新增可选关键字参数 `organ_config: OrganRuntimeConfig | None = None`，默认 `None`，保证现有全部调用方与测试无需修改即可通过。
- `TicketRuntime.run_ticket` 保持不变或通过 `OrganTicket` 附带可选只读快照字段，避免破坏 `BuiltinCodeRuntime` 与 `CliSubAgentRuntime` 现有实现。

### 3.3 `SKILL.md` YAML Frontmatter 双向映射
在 `.human-agent/organs/<organ_id>/SKILL.md` 头部支持可选 YAML Frontmatter，字段命名贴合 Claude Code / `agentskills.io` 规范（如 `name`、`description`、`capability_profile`、`trigger_cues`、`skills`、`mcp_servers`、`memory`、`model`、`max_steps`），便于 Git 版本管理与外部文件导入导出。**裁决优先级**：以 `brain.db` 中的结构化记录为准，写入时同步渲染 Frontmatter；从外部导入 `SKILL.md` 时解析 Frontmatter 并经 `DynamicOrganManager` 校验入库。

---

## 4. 五大可配置域详细设计（入口、责任边界、失败行为）

### 4.1 Skills 绑定（`SkillBindingConfig`）
- **入口**：`OrganEditor`「工具与能力」页签 / `POST|PATCH /api/organs` → `DynamicOrganManager` 校验 → `DynamicOrganAdapter.execute` 透传 → `LangGraphSubAgentRuntime.run_task`。
- **责任边界**：
  - `build_skill_tools(registry, allowed_skill_ids=...)`（[adapters/skills/tools.py](../human_agent/adapters/skills/tools.py)）按 `mode` 与 `allowed_skills` 过滤 `skill_search`、`skill_load`、`skill_read_reference` 的返回与访问权限。
  - 若 `mode == "none"`，不挂载任何外部 Skill 工具，也不在 System Prompt 注入技能目录。
  - 若配置了 `preload_skills`，在组装 `static_system_prompt` 时由程序按顺序读取对应 `SKILL.md` 正文，严格受 `preload_char_budget`（上限如 8000 字符）截断控制。
- **失败行为**：
  - `preload_skills` 或 `allowed_skills` 中的某 `skill_id` 已被删除或不可读时，记录警告日志并跳过该条，**不阻断专员执行任务**；
  - 若模型尝试在 `skill_load` / `skill_read_reference` 中硬编码调用未授权的 `skill_id`，直接抛出 `ToolException("该专员未授权访问指定外部技能。")`。

### 4.2 MCP 作用域与双重护栏（`McpBindingConfig`）
- **入口**：`OrganEditor`「工具与能力」页签 / API → `DynamicOrganManager` 校验 → `LangGraphSubAgentRuntime`。
- **责任边界（双重硬闸门）**：
  1. **第一重（发现与工具暴露裁剪）**：`build_mcp_tools(registry, allowed_servers=..., allowed_tools=..., read_only_only=...)`（[adapters/mcp/tools.py](../human_agent/adapters/mcp/tools.py)）在 `mcp_search_tools` 时仅刷新和检索允许的 `server_id` 与工具名，并在 `read_only_only=True` 时屏蔽非只读工具；`mode == "none"` 时不挂载 MCP 元工具。
  2. **第二重（中间件执行拦截）**：在 [runner.py](../human_agent/adapters/subagent_runtime/langgraph_runner/runner.py#L385-L413) 的 `@wrap_tool_call` `require_action_approval` 中，当 `name == "mcp_call_tool"` 时再次校验 `server_id`、`tool_name` 是否在 `McpBindingConfig` 许可范围内，以及是否违背 `read_only_only` 或外层的 `capability_profile` 只读天花板。
- **失败行为**：
  - 模型幻觉或提示词注入伪造调用未授权 `server_id` / `tool_name` 时，中间件直接拦截并返回 `ToolMessage(..., status="error")`，不触发外部网络或进程调用；
  - 绑定的 MCP Server 当前未启用或断连时，`mcp_search_tools` 返回可操作的连接状态提示，不崩溃。

### 4.3 三层记忆架构与写治理（`MemoryBindingConfig`）
- **入口**：`OrganEditor`「专属记忆」页签 + `GET/PUT /api/organs/{id}/memory` + `SleepConsolidator` 夜间任务。
- **读通道（三层记忆池按预算装配）**：
  1. **全局与项目层**：按 `inherit_user_profile`（`USER.md` / 习惯神经元）和 `inherit_project_context`（`TaskContextPack` 与项目 `MEMORY.md`）决定是否注入，总长度受 `context_token_budget` 控制（利用 [memory_models.py](../human_agent/contracts/memory_models.py#L11) 的 `estimate_text_tokens` 估算）。
  2. **共享命名空间层**：若 `shared_namespaces` 非空，检索对应 `namespace` 的只读事实片段（如跨专员共享的 `"backend_api_spec"`）。
  3. **专员私有层**：若 `private_memory=True`，读取 `.human-agent/organs/<organ_id>/MEMORY.md`（由人类随时可审阅编辑，类似 Letta Core Memory Block）及 HCME 命名空间 `organ:<organ_id>`。
  4. **按需检索模式**：当 `recall_mode == "on_demand_tool"` 时，额外挂载只读工具 `organ_memory_recall(query)`，仅在允许的命名空间内执行 FTS5/语义检索，防止首轮上下文膨胀。
- **写通道（防 Memory Poisoning 严格写治理）**：
  - `write_policy == "none"`：运行期与夜间均不写私有记忆。
  - `write_policy == "nightly_distill"`（**默认推荐**）：专员运行期不可自写长期记忆；任务结束后若获得客观验收通过（退出码/测试通过/合并批准），才由夜间 `SleepConsolidator` / `OrganProfileDistiller` 将复盘经验写入该专员私有 `MEMORY.md` 与 `organ:<organ_id>` 命名空间。
  - `write_policy == "private_direct"`：为专员挂载受条数和字符上限控制的 `save_organ_memory` 工具，只允许写入其自身 `organ:<organ_id>` 私有记忆，**程序层永远禁止专员直接写入全局 `USER.md` 或全局项目事实**。
- **失败行为**：
  - 私有 `MEMORY.md` 损坏、超长或遇符号链接越界时，记录警告并跳过注入，降级为空私有记忆继续执行；
  - 写入越权命名空间或超字数上限时返回 `ToolMessage(..., status="error")`。

### 4.4 模型与推理参数（`ModelOverrideConfig`）
- **入口**：`OrganEditor`「模型与边界」页签；凭证管理复用系统设置与凭证库（[runtime_settings.py](../human_agent/ports/runtime_settings.py)）。
- **责任边界**：
  - 专员配置中**严禁存储任何 API Key 或密钥**，仅存 `provider_profile`（系统模型配置档位 ID）、`model`、`temperature`（校验区间 `[0.0, 2.0]`）与 `reasoning_effort`。
  - `LangGraphSubAgentRuntime` 解析配置时，若指定 `provider_profile`，从凭证/设置端口解析对应的 `base_url` 与 `api_key`；未指定则继承全局默认。
- **失败行为**：
  - 保存配置时若 `provider_profile` 不存在或 `temperature` 越界，接口返回 `400` 校验错误；
  - 运行期若指定的模型档位密钥缺失，返回明确可操作的错误提示（引导到系统设置补全凭证），不做无声静默篡改。

### 4.5 执行预算、工具细控与目录边界（`ExecutionPolicyConfig`）
- **入口**：`OrganEditor`「模型与边界」页签 + [DynamicOrganAdapter.execute](../human_agent/organs/dynamic/organ.py#L68)。
- **责任边界**：
  - **预算控制**：`max_steps`（范围 `1..300`）覆盖默认 100 步；`timeout_sec`（范围 `10..3600`）覆盖默认执行超时（`asyncio.timeout` 包裹 LangGraph 与 CLI 运行）。
  - **工具黑名单与加严审批**：在计算 `effective_tools()` 后再剔除 `disallowed_tools`（永不移除保底求助工具 `request_missing_input`）；将 `extra_approval_tools` 中的工具在 `require_action_approval` 中间件里强制送交 `SpinalGuard` 人工确认。
  - **默认工作边界与验收**：若工单未显式指定 `scope_paths` / `verify_command`，由 `DynamicOrganAdapter` 自动填入 `default_scope_paths` 与 `default_verify_command`（若工单已指定则取交集或以工单为准，绝不放大权限）。
  - **固定参考文件与联网开关**：`pinned_reference_files` 经工作区路径安全校验后只读注入参考清单；`allow_web_search=False` 可显式关闭 `research_readonly` 的联网搜索工具。
  - **外部 CLI 透传**：当 `capability_profile == "cli_delegate"` 时，允许透传白名单化的 `cli_model` 与受控 `cli_extra_args`（拒绝含破坏性越权标志的参数）给 `CodexDriver` / `ClaudeDriver` / `OpenCodeDriver`。

---

## 5. SQLite 持久化与旧数据兼容迁移

### 5.1 表结构升级（`human_agent/adapters/storage/sqlite/schema.sql` & `dynamic_organs.py`）
- `dynamic_organs` 表**仅增加 1 列**：
  ```sql
  config_json TEXT NOT NULL DEFAULT '{}'
  ```
- **幂等增量迁移**（遵循现有 [store.py](../human_agent/adapters/storage/sqlite/store.py#L62-L76) 模式）：
  - 启动初始化 `SQLiteDynamicOrganStore` 时检查 `PRAGMA table_info(dynamic_organs)`；若缺少 `config_json` 列，执行 `ALTER TABLE dynamic_organs ADD COLUMN config_json TEXT NOT NULL DEFAULT '{}'`。
  - 解码时对 `{}` 或缺省字段做容错反序列化并填回默认值，确保任意旧版 `brain.db` 无痛升级且行为零漂移。
- **私有记忆文件存储与事务一致**：
  - 私有 `MEMORY.md` 存放在与 `SKILL.md` 同级的安全目录 `.human-agent/organs/<organ_id>/MEMORY.md`（桌面版为 `desktop_root/organs/<organ_id>/MEMORY.md`），复用现有的符号链接检测与目录越界拦截，并纳入 `_skill_undo` 同等原子回滚保护。
- **HCME 命名空间扩展**：
  - 在 HCME v2 的记忆检索/写入表增加 `namespace TEXT NOT NULL DEFAULT 'global'` 索引字段，支持按 `global`、`organ:<organ_id>`、`shared:<group>` 过滤，旧记忆行全部默认为 `'global'`。

---

## 6. 前端交互设计与 API 扩展

### 6.1 API 接口扩展（`human_agent/dashboard/api/server.py`）
- `POST /api/organs` 与 `PATCH /api/organs/{organ_id}`：支持接收并部分更新 `config` JSON 对象（编辑页除 `capability_profile` 外，其余 `config` 子域均可热更新并在下一次任务生效）。
- `GET /api/organs/{organ_id}/memory` 与 `PUT /api/organs/{organ_id}/memory`：读取和人工直接修订专员私有 `MEMORY.md`（限长 65536 字符，原子写盘）。
- `GET /api/organs/options`（可选聚合辅助接口）：一次性返回当前可选的外部 Skills 列表、已配置 MCP Servers 及其工具清单、模型配置档位清单，供新建弹窗选项渲染。

### 6.2 前端渐进式配置弹窗（`web/src/components/organs/OrganEditor.tsx`）
保持日常使用低门槛，将表单整理为 **4 个清晰页签（Tabs）**，右上角/底部保留「能力模板天花板」提示徽章：
1. **基础配置**：专员名称、领域标识、定位描述、能力模板（创建时选定）、触发关键词、`SKILL.md`、锁定开关。
2. **工具与能力**：
   - **Skills**：选择「继承全部 / 仅限勾选 / 禁用」，勾选可见 Skill 列表与“启动时预装”开关；
   - **MCP 服务**：选择「继承全部 / 仅限勾选 / 禁用」，勾选允许的 `server_id`、按需细选工具白名单、以及“强制只读 MCP”开关；
   - **内置工具裁剪**：从能力模板默认工具中勾选剔除（`disallowed_tools`）或加严审批（`extra_approval_tools`）。
3. **专属记忆**：开关是否继承用户偏好与项目上下文、开启私有 `MEMORY.md`、选择写治理策略（默认「客观验收后夜间沉淀」）、查看或编辑当前专员的 `MEMORY.md`。
4. **模型与边界**：选择模型档位/具体模型、调整温度与推理强度、设置最大步数/超时、默认可写目录 Glob（如 `docs/**`）、默认验收命令、联网开关与固定参考文件。

---

## 7. 分阶段落地路线与验收清单

### 7.1 三阶段演进路线
- **Phase 1（统一配置骨架 + Skill/MCP 作用域与双重护栏）**：
  - 交付 `OrganRuntimeConfig`、`config_json` 迁移、`build_skill_tools` / `build_mcp_tools` 过滤、`@wrap_tool_call` 二次硬拦截、API `config` 字段及前端「工具与能力」Tab。
- **Phase 2（专员级三层记忆与写治理）**：
  - 交付私有 `MEMORY.md` 事务存储与 API、HCME `namespace` 隔离过滤、`organ_memory_recall` / 受控 `save_organ_memory` 工具、夜间验收后蒸馏写回及前端「专属记忆」Tab。
- **Phase 3（模型/预算/边界覆写 + YAML Frontmatter 互通）**：
  - 交付模型档位覆写、步数/超时预算、`default_scope_paths` / `default_verify_command`、CLI 透传、前端「模型与边界」Tab 及 `SKILL.md` YAML Frontmatter 双向同步。

### 7.2 验收测试标准
1. **旧数据与向后兼容测试**：加载无 `config_json` 列的历史 `brain.db`，确认自动迁移成功且已有专员按 `inherit_all` 正常执行。
2. **越权与防投毒单测**：
   - `McpBindingConfig(mode="scoped", allowed_servers=["docs"])` 时，模型试图调用 `github.create_issue` 必须被 `@wrap_tool_call` 中间件硬拦截；
   - `read_only` 能力模板即使在 `config` 中勾选写工具或 `private_direct`，程序层必须拒绝或强制只读；
   - `MemoryBindingConfig` 在任何模式下都不得允许专员工具修改全局 `USER.md` 或 `global` 事实。
3. **架构门禁与全量回归**：执行 `env -u OPENAI_API_KEY .venv/bin/python -m unittest discover -s tests -v`，确保 [test_architecture_guardrails.py](../tests/test_architecture_guardrails.py) 与全部单测通过。
4. **真实端口与真实模型复验**：启动本地服务并在实际页面验证 4 Tab 创建/编辑/保存/刷新持久化与私有 `MEMORY.md` 读写；在临时工作区用真实模型验证仅绑定特定 MCP/Skill 的专员可正确检索并触发预期拦截。
