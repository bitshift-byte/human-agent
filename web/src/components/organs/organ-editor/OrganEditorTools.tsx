import { ChevronRight, Loader2 } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import type {
  ExecutionPolicyConfig,
  McpBindingConfig,
  OrganBindingMode,
  OrganCapabilityProfile,
  OrganEditorOptions,
  OrganMcpServerOption,
  OrganRuntimeConfig,
  SkillBindingConfig,
} from "@/types/neural";
import { ORGAN_EDITOR_INPUT } from "./organEditorConfig";

const SECTION = "space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3.5 sm:p-4";
const TITLE = "text-sm font-semibold text-[var(--fg-primary)]";
const HINT = "text-xs leading-relaxed text-[var(--fg-secondary)]";
const DISCLOSURE = "flex cursor-pointer list-none items-center gap-1.5 rounded-md text-xs font-medium text-[var(--fg-primary)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)] [&::-webkit-details-marker]:hidden";

function withSelection(values: string[], value: string, selected: boolean): string[] {
  return selected ? [...values, value] : values.filter((entry) => entry !== value);
}

function Checkbox({
  label, accessibleName, checked, disabled = false, onChange,
}: {
  label: string;
  accessibleName?: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className={cn("flex min-h-7 min-w-0 max-w-full items-center gap-1.5 text-xs text-[var(--fg-primary)]", disabled ? "opacity-60" : "cursor-pointer")}>
      <input
        type="checkbox"
        aria-label={accessibleName}
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
        className="size-4 shrink-0 accent-[var(--accent-primary)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]"
      />
      <span className="min-w-0 [overflow-wrap:anywhere]">{label}</span>
    </label>
  );
}

function BindingMode({ name, mode, onChange }: {
  name: string;
  mode: OrganBindingMode;
  onChange: (mode: OrganBindingMode) => void;
}) {
  return (
    <label className="grid max-w-60 gap-1.5 text-xs font-medium text-[var(--fg-primary)]">
      {name}访问范围
      <select className={ORGAN_EDITOR_INPUT} value={mode} onChange={(event) => onChange(event.target.value as OrganBindingMode)}>
        <option value="inherit_all">继承全部</option>
        <option value="scoped">仅限勾选</option>
        <option value="none">禁用</option>
      </select>
    </label>
  );
}

function SkillBinding({ binding, catalog, budget, update }: {
  binding: SkillBindingConfig;
  catalog?: OrganEditorOptions["skills"];
  budget: { id: string; value: string; onChange: (value: string) => void };
  update: (value: Partial<SkillBindingConfig>) => void;
}) {
  const scoped = binding.mode === "scoped";
  const knownIds = new Set(catalog?.map((entry) => entry.skill_id));
  const savedIds = new Set([...binding.allowed_skills, ...binding.preload_skills]);
  const missing = [...savedIds].filter((id) => !knownIds.has(id));
  const skills = [...(catalog ?? []), ...missing.map((id) => ({ skill_id: id, name: id, description: "当前技能目录中未找到此项。" }))];
  const [expanded, setExpanded] = useState(scoped || binding.preload_skills.length > 0);

  return (
    <section className={SECTION} aria-label="外部 Skills">
      <h3 className={TITLE}>外部 Skills</h3>
      <BindingMode name="Skills " mode={binding.mode} onChange={(mode) => {
        if (mode === "scoped") setExpanded(true);
        update({ mode });
      }} />
      {binding.mode !== "none" && (
        <details className="group/skills space-y-2.5" open={expanded} onToggle={(event) => setExpanded(event.currentTarget.open)}>
          <summary className={DISCLOSURE}>
            <ChevronRight className="size-3.5 shrink-0 group-open/skills:rotate-90" aria-hidden="true" />
            {scoped ? "选择可用及预装技能" : "选择预装技能"}
          </summary>
          <p className={HINT}>
            {scoped ? "勾选允许后，可按需查找该技能或在任务开始时预装。" : "预装的技能会在任务开始时载入。"}
          </p>
          {catalog && (skills.length ? (
            <ul className="divide-y divide-[var(--border-subtle)] rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
              {skills.map(({ skill_id: id, name, description }) => {
                const allowed = binding.allowed_skills.includes(id);
                const canPreload = !scoped || allowed;
                const preloaded = binding.preload_skills.includes(id);
                const known = knownIds.has(id);
                const accessibleName = name === id ? name : `${name} (${id})`;
                return (
                  <li key={id} className="grid min-w-0 gap-x-3 gap-y-1 px-3 py-2.5 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-start">
                    <div className="min-w-0 space-y-0.5">
                      <p className="break-words text-xs font-medium text-[var(--fg-primary)]">
                        {name}{name !== id && <span className="ml-2 break-all font-mono text-[11px] text-[var(--fg-muted)]">{id}</span>}
                      </p>
                      {description && <p className={cn(HINT, "break-words")}>{description}</p>}
                    </div>
                    <div className="flex flex-wrap gap-x-3">
                      {scoped && (
                        <Checkbox
                          label="允许" accessibleName={`允许技能 ${accessibleName}`} checked={allowed} disabled={!known && !allowed}
                          onChange={(checked) => update({ allowed_skills: withSelection(binding.allowed_skills, id, checked) })}
                        />
                      )}
                      <Checkbox
                        label="预装" accessibleName={`预装技能 ${accessibleName}`} checked={preloaded && (canPreload || !known)}
                        disabled={known ? !canPreload : !preloaded}
                        onChange={(checked) => update({ preload_skills: withSelection(binding.preload_skills, id, checked) })}
                      />
                    </div>
                  </li>
                );
              })}
            </ul>
          ) : <p className={HINT}>当前没有已注册的外部技能。</p>)}
          <div className="grid max-w-60 gap-1.5 text-xs font-medium text-[var(--fg-primary)]">
            <label htmlFor={budget.id}>预装字符上限</label>
            <input
              id={budget.id}
              type="number"
              min={0}
              max={8000}
              step={1}
              value={budget.value}
              aria-describedby={`${budget.id}-hint`}
              onChange={(event) => budget.onChange(event.target.value)}
              className={ORGAN_EDITOR_INPUT}
            />
            <span id={`${budget.id}-hint`} className={HINT}>输入 0 可停用预装。</span>
          </div>
        </details>
      )}
    </section>
  );
}

function McpServerBinding({
  server, selected, tools, readOnly, known, onServerToggle, onToolsChange,
}: {
  server: OrganMcpServerOption;
  selected: boolean;
  tools: string[] | undefined;
  readOnly: boolean;
  known: boolean;
  onServerToggle: (selected: boolean) => void;
  onToolsChange: (tools: string[] | undefined) => void;
}) {
  const knownTools = new Set(server.tools.map((tool) => tool.name));
  const savedTools = (tools ?? []).filter((name) => !knownTools.has(name));
  const visibleTools = [
    ...server.tools,
    ...savedTools.map((name) => ({ name, description: "当前工具清单中未找到此项。", read_only: false })),
  ];
  const toolSelection = tools === undefined ? "全部工具" : tools.length ? `已选 ${tools.length} 项` : "未选择工具";
  const accessibleSuffix = server.display_name === server.server_id ? "" : ` (${server.server_id})`;

  return (
    <li className="space-y-2 px-3 py-2.5">
      <div className="flex min-w-0 flex-wrap items-center gap-x-2">
        <Checkbox
          label={server.display_name} accessibleName={`允许 MCP 服务 ${server.display_name}${accessibleSuffix}`} checked={selected}
          disabled={!known && !selected} onChange={onServerToggle}
        />
        <span className="break-all font-mono text-[11px] text-[var(--fg-muted)]">{known ? server.server_id : "未找到该服务"}</span>
        {known && !server.enabled && <span className={HINT}>全局已停用</span>}
      </div>
      {selected && (
        <details className="group/tools space-y-2 rounded-md bg-[var(--bg-sidebar)] px-2.5 py-2">
          <summary className={DISCLOSURE}>
            <ChevronRight className="size-3.5 shrink-0 group-open/tools:rotate-90" aria-hidden="true" />
            {toolSelection}
          </summary>
          <label className="grid max-w-60 gap-1.5 text-xs font-medium text-[var(--fg-primary)]">
            工具访问范围
            <select
              aria-label={`${server.display_name}工具访问范围${accessibleSuffix}`}
              className={ORGAN_EDITOR_INPUT}
              value={tools === undefined ? "all" : "selected"}
              onChange={(event) => onToolsChange(event.target.value === "all" ? undefined : [])}
            >
              <option value="all">继承该服务的全部工具</option>
              <option value="selected">仅限勾选的工具</option>
            </select>
          </label>
          {tools !== undefined && (visibleTools.length ? (
            <ul className="divide-y divide-[var(--border-subtle)]">
              {visibleTools.map((tool) => {
                const checked = tools.includes(tool.name);
                const available = knownTools.has(tool.name);
                return (
                  <li key={tool.name} className="min-w-0 space-y-0.5 py-1.5">
                    <div className="flex min-w-0 flex-wrap items-center gap-x-2">
                      <Checkbox
                        label={tool.name} accessibleName={`允许工具 ${server.display_name} ${tool.name}${accessibleSuffix}`} checked={checked}
                        disabled={!checked && (!available || (readOnly && !tool.read_only))}
                        onChange={(allowed) => onToolsChange(withSelection(tools, tool.name, allowed))}
                      />
                      {available && (
                        <span className={HINT}>
                          {tool.read_only ? "只读" : readOnly ? "当前只读限制下不可用" : "非只读"}
                        </span>
                      )}
                    </div>
                    {tool.description && <p className={cn(HINT, "break-words pl-5")}>{tool.description}</p>}
                  </li>
                );
              })}
            </ul>
          ) : <p className={HINT}>暂无工具清单。可在 MCP 设置中刷新该服务。</p>)}
          {tools?.length === 0 && <p className={HINT}>此服务的全部工具都将被拒绝。</p>}
        </details>
      )}
    </li>
  );
}

function McpBinding({ binding, catalog, enforcedReadOnly, update }: {
  binding: McpBindingConfig;
  catalog?: OrganMcpServerOption[];
  enforcedReadOnly: boolean;
  update: (value: Partial<McpBindingConfig>) => void;
}) {
  const knownIds = new Set(catalog?.map((server) => server.server_id));
  const servers = [
    ...(catalog ?? []),
    ...binding.allowed_servers.filter((id) => !knownIds.has(id)).map((id) => ({
      server_id: id, display_name: id, enabled: false, tools: [],
    })),
  ];
  const readOnly = enforcedReadOnly || binding.read_only_only;

  function setTools(id: string, tools: string[] | undefined) {
    if (tools !== undefined) {
      update({ allowed_tools: { ...binding.allowed_tools, [id]: tools } });
      return;
    }
    const allowedTools = { ...binding.allowed_tools };
    delete allowedTools[id];
    update({ allowed_tools: allowedTools });
  }

  return (
    <section className={SECTION} aria-label="MCP 服务">
      <h3 className={TITLE}>MCP 服务</h3>
      <BindingMode name="MCP " mode={binding.mode} onChange={(mode) => update({ mode })} />
      {binding.mode !== "none" && (
        <div className="space-y-0.5">
          <Checkbox label="强制只读 MCP" checked={readOnly} disabled={enforcedReadOnly}
            onChange={(value) => update({ read_only_only: value })} />
          {enforcedReadOnly && <p className={HINT}>能力模板始终只允许只读 MCP 工具。</p>}
        </div>
      )}
      {binding.mode === "scoped" && catalog && (servers.length ? (
        <ul className="divide-y divide-[var(--border-subtle)] rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
          {servers.map((server) => {
            const id = server.server_id;
            return (
              <McpServerBinding
                key={id} server={server} selected={binding.allowed_servers.includes(id)}
                tools={Object.hasOwn(binding.allowed_tools, id) ? binding.allowed_tools[id] : undefined}
                readOnly={readOnly} known={knownIds.has(id)}
                onServerToggle={(checked) => update({ allowed_servers: withSelection(binding.allowed_servers, id, checked) })}
                onToolsChange={(tools) => setTools(id, tools)}
              />
            );
          })}
        </ul>
      ) : <p className={HINT}>当前没有已配置的 MCP 服务。</p>)}
    </section>
  );
}

function BuiltinToolPolicy({ execution, tools, allowedTools, update }: {
  execution: ExecutionPolicyConfig;
  tools?: string[];
  allowedTools?: string[];
  update: (value: Partial<ExecutionPolicyConfig>) => void;
}) {
  const { disallowed_tools: denied, extra_approval_tools: approval } = execution;

  return (
    <section className={SECTION} aria-label="内置工具">
      <h3 className={TITLE}>内置工具</h3>
      {tools && (tools.length ? (
        <details className="group/builtin space-y-2.5">
          <summary className={DISCLOSURE}>
            <ChevronRight className="size-3.5 shrink-0 group-open/builtin:rotate-90" aria-hidden="true" />
            裁剪工具与加严审批
          </summary>
          <p className={HINT}>只可收紧能力模板内的工具。请求补充材料的工具始终可用。</p>
          <ul className="divide-y divide-[var(--border-subtle)] rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
            {tools.map((name) => {
              const protectedTool = name === "request_missing_input";
              const allowed = protectedTool || !allowedTools?.length || allowedTools.includes(name);
              const disabled = denied.includes(name);
              const needsApproval = approval.includes(name);
              return (
                <li key={name} className="grid min-w-0 gap-x-3 gap-y-1 px-3 py-2 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-start">
                  <div className="min-w-0 pt-1">
                    <code className="block break-all font-mono text-[11px] text-[var(--fg-primary)]">{name}</code>
                    {!allowed && <span className={HINT}>不在该专员原有白名单内</span>}
                  </div>
                  <div className="flex flex-wrap gap-x-3">
                    <Checkbox
                      label="禁用" accessibleName={`禁用 ${name}`} checked={disabled && !protectedTool}
                      disabled={protectedTool || (!allowed && !disabled)}
                      onChange={(checked) => update({ disallowed_tools: withSelection(denied, name, checked) })}
                    />
                    <Checkbox
                      label="加严审批" accessibleName={`加严审批 ${name}`} checked={needsApproval}
                      disabled={protectedTool || ((!allowed || disabled) && !needsApproval)}
                      onChange={(checked) => update({ extra_approval_tools: withSelection(approval, name, checked) })}
                    />
                  </div>
                </li>
              );
            })}
          </ul>
        </details>
      ) : <p className={HINT}>当前能力模板没有可配置的内置工具。</p>)}
    </section>
  );
}

type ToolConfigSection = "skills" | "mcp" | "execution";

export function OrganEditorTools({
  config, profile, allowedTools, options, optionsError, retryOptions, budget, update,
}: {
  config: Pick<OrganRuntimeConfig, ToolConfigSection>;
  profile: OrganCapabilityProfile;
  allowedTools?: string[];
  options: OrganEditorOptions | null;
  optionsError: string;
  retryOptions: () => void;
  budget: { id: string; value: string; onChange: (value: string) => void };
  update: <Section extends ToolConfigSection>(section: Section, value: Partial<OrganRuntimeConfig[Section]>) => void;
}) {
  return (
    <>
      {!options && (optionsError ? (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--status-warn)]/40 px-3 py-2">
          <p role="status" className={HINT}>无法读取配置选项。{optionsError}</p>
          <Button type="button" variant="secondary" size="xs" onClick={retryOptions}>重试</Button>
        </div>
      ) : (
        <p role="status" className={cn(HINT, "flex items-center gap-1.5")}>
          <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden="true" />
          正在读取技能与工具选项…
        </p>
      ))}
      <SkillBinding binding={config.skills} catalog={options?.skills} budget={budget} update={(value) => update("skills", value)} />
      <McpBinding
        binding={config.mcp}
        catalog={options?.mcp_servers}
        enforcedReadOnly={profile === "research_readonly" || profile === "workspace_inspect"}
        update={(value) => update("mcp", value)}
      />
      <BuiltinToolPolicy
        execution={config.execution}
        tools={options?.profile_tools[profile]}
        allowedTools={allowedTools}
        update={(value) => update("execution", value)}
      />
    </>
  );
}
