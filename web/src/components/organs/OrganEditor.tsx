import * as Dialog from "@radix-ui/react-dialog";
import { BookOpen, Bot, CheckCircle2, Download, Gauge, Loader2, Puzzle, ShieldCheck, SlidersHorizontal, X } from "lucide-react";
import { useEffect, useId, useMemo, useState, type FormEvent } from "react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import type { ManagedOrgan, OrganCapabilityProfile, OrganEditorOptions, OrganRuntimeConfig } from "@/types/neural";
import { cn } from "@/lib/utils";
import { filterNewCliToolSelection, OrganEditorCliTools, type CliToolSelection } from "./organ-editor/OrganEditorCliTools";
import { OrganEditorMemory, OrganMemoryDocument } from "./organ-editor/OrganEditorMemory";
import { OrganEditorRuntime } from "./organ-editor/OrganEditorRuntime";
import { OrganEditorTabs } from "./organ-editor/OrganEditorTabs";
import { OrganEditorTools } from "./organ-editor/OrganEditorTools";
import {
  editedOrganConfig, initialOrganConfig, ORGAN_EDITOR_INPUT as INPUT, readOrganBudget,
  resolveRuntimeDraft, runtimeEditorDraft, sharedMemoryGroups, type RuntimeEditorDraft,
} from "./organ-editor/organEditorConfig";

export const PROFILE_LABELS = {
  research_readonly: "只读检索",
  workspace_inspect: "工作区排查",
  engineering_sandbox: "沙箱工程",
  cli_delegate: "CLI 委派",
} as const;

const PROFILE_STRATEGIES: Array<{
  key: OrganCapabilityProfile;
  title: string;
  desc: string;
}> = [
  {
    key: "research_readonly",
    title: "只读检索",
    desc: "仅检索与阅读资料，禁止修改任何文件",
  },
  {
    key: "workspace_inspect",
    title: "工作区排查",
    desc: "在只读模式下排查工作区和分析文件结构",
  },
  {
    key: "engineering_sandbox",
    title: "沙箱工程",
    desc: "在隔离 Worktree 内改动并验收合并",
  },
];

const CLI_STRATEGY = { key: "cli_delegate", title: "CLI 委派", desc: "将任务交给已启用的 CLI 执行器" } as const;
const CLI_LABELS: Record<string, string> = { codex: "Codex", claude_code: "Claude Code", opencode: "OpenCode" };

type EditorTab = "basic" | "tools" | "memory" | "runtime";

export function OrganEditor({
  organ,
  close,
  restoreFocus,
  onSave,
}: {
  organ: ManagedOrgan | null;
  close: () => void;
  restoreFocus: () => void;
  onSave: (organ: ManagedOrgan) => void;
}) {
  const [name, setName] = useState(organ?.display_name ?? "");
  const [summary, setSummary] = useState(organ?.core_summary ?? "");
  const [topic, setTopic] = useState("");
  const [cueText, setCueText] = useState(organ?.trigger_cues.join("、") ?? "");
  const [profile, setProfile] = useState<OrganCapabilityProfile>(
    organ?.capability_profile ?? "workspace_inspect"
  );
  const [cliBackend, setCliBackend] = useState(organ?.runtime_backend ?? "");
  const [tab, setTab] = useState<EditorTab>("basic");
  const [savedInPlace, setSavedInPlace] = useState<ManagedOrgan | null>(null);
  const baseline = savedInPlace ?? organ;
  const initialConfig = useMemo(() => initialOrganConfig(baseline?.config), [baseline]);
  const [config, setConfig] = useState(initialConfig);
  const [cliTools, setCliTools] = useState<CliToolSelection>(() => ({
    disallowed_tools: initialConfig.execution.disallowed_tools,
    extra_approval_tools: initialConfig.execution.extra_approval_tools,
  }));
  const [runtimeDraft, setRuntimeDraft] = useState(() => runtimeEditorDraft(initialConfig));
  const [preloadBudget, setPreloadBudget] = useState(String(initialConfig.skills.preload_char_budget));
  const [memoryBudget, setMemoryBudget] = useState(String(initialConfig.memory.context_token_budget));
  const [namespaces, setNamespaces] = useState(initialConfig.memory.shared_namespaces.join("\n"));
  const [memoryDirty, setMemoryDirty] = useState(false);
  const [savingMemory, setSavingMemory] = useState(false);
  const [options, setOptions] = useState<OrganEditorOptions | null>(null);
  const [optionsError, setOptionsError] = useState("");
  const [optionsRequest, setOptionsRequest] = useState(0);
  const [pinned, setPinned] = useState(organ?.pinned ?? true);
  const [skill, setSkill] = useState("");
  const [originalSkill, setOriginalSkill] = useState<string | null>(null);
  const [loading, setLoading] = useState(Boolean(organ));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [skillError, setSkillError] = useState("");
  const [exportingSkill, setExportingSkill] = useState(false);
  const [skillExportError, setSkillExportError] = useState("");
  const busy = saving || savingMemory;
  const id = useId();
  const strategies = options?.cli_backends.length ? [...PROFILE_STRATEGIES, CLI_STRATEGY] : PROFILE_STRATEGIES;

  const parsedCues = useMemo(
    () => cueText.split(/[、，,\n]/).map((cue) => cue.trim()).filter(Boolean),
    [cueText]
  );

  const endpoint = organ ? `/api/organs/${encodeURIComponent(organ.organ_id)}` : "/api/organs";
  useEffect(() => {
    const controller = new AbortController();
    fetchJson<OrganEditorOptions>("/api/organs/options", { signal: controller.signal })
      .then((result) => { if (!controller.signal.aborted) setOptions(result); })
      .catch((err: Error) => { if (!controller.signal.aborted) setOptionsError(err.message); });
    return () => controller.abort();
  }, [optionsRequest]);

  useEffect(() => {
    if (!organ) return;
    const controller = new AbortController();
    fetchJson<{ skill_markdown: string }>(`${endpoint}/skill`, { signal: controller.signal })
      .then(({ skill_markdown }) => {
        if (controller.signal.aborted) return;
        setSkill(skill_markdown);
        setOriginalSkill(skill_markdown);
      })
      .catch((err: Error) => {
        if (!controller.signal.aborted) setSkillError(err.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [organ, endpoint]);

  function updateConfig<Section extends "skills" | "mcp" | "execution" | "memory" | "model">(section: Section, patch: Partial<OrganRuntimeConfig[Section]>) {
    setConfig((previous) => ({ ...previous, [section]: { ...previous[section], ...patch } }));
  }

  function updateRuntimeDraft<Key extends keyof RuntimeEditorDraft>(field: Key, value: RuntimeEditorDraft[Key]) {
    setRuntimeDraft((previous) => ({ ...previous, [field]: value }));
  }

  function retryOptions() {
    setOptionsError("");
    setOptionsRequest((request) => request + 1);
  }

  function selectProfile(next: OrganCapabilityProfile) {
    setProfile(next);
    if (next !== "engineering_sandbox" && config.memory.write_policy === "private_direct") {
      updateConfig("memory", { write_policy: "none" });
    }
  }

  function focusEditorField(panel: EditorTab, field: string) {
    setTab(panel);
    window.requestAnimationFrame(() => {
      const input = document.getElementById(`${id}-${field}`);
      const disclosure = input?.closest("details");
      if (disclosure) disclosure.open = true;
      input?.focus();
    });
  }

  function showValidationError(message: string, panel: EditorTab, field: string) {
    setError(message);
    focusEditorField(panel, field);
  }

  function closeEditor() {
    if (savedInPlace) onSave(savedInPlace);
    else close();
  }

  async function exportSkill() {
    if (exportingSkill || !organ) return;
    setExportingSkill(true);
    setSkillExportError("");
    try {
      const { skill_markdown } = await fetchJson<{ skill_markdown: string }>(`${endpoint}/skill-frontmatter`);
      const url = URL.createObjectURL(new Blob([skill_markdown], { type: "text/markdown;charset=utf-8" }));
      const download = document.createElement("a");
      download.href = url;
      download.download = "SKILL.md";
      download.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      setSkillExportError(err instanceof Error ? err.message : "导出操作手册失败。");
    } finally {
      setExportingSkill(false);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || loading) return;
    setError("");
    setNotice("");
    const cues = parsedCues;
    const cuesChanged = !baseline || cueText !== baseline.trigger_cues.join("、");
    if (!name.trim() || !summary.trim() || (!organ && !skill.trim())) {
      const field = !name.trim() ? "name" : !summary.trim() ? "summary" : "skill";
      showValidationError("请填写名称、定位和操作手册。", "basic", field);
      return;
    }
    if (cuesChanged && (cues.length < 5 || cues.length > 10)) {
      showValidationError("请填写 5 至 10 个触发词。", "basic", "cues");
      return;
    }
    if (!organ && profile === "cli_delegate" && !options?.cli_backends.includes(cliBackend)) {
      showValidationError("请选择已启用的 CLI 执行器。", "basic", "cli");
      return;
    }
    const cli = profile === "cli_delegate";
    const budget = readOrganBudget(preloadBudget);
    if (!cli && config.skills.mode !== "none" && budget === undefined) {
      showValidationError("预装字符上限须为 0 至 8000 的整数。", "tools", "budget");
      return;
    }
    const groups = sharedMemoryGroups(namespaces);
    if (!groups) {
      showValidationError("共享记忆组名称须以字母或数字开头，最多 96 字符，可含点、下划线和短横线。", "memory", "memory-groups");
      return;
    }
    const contextBudget = readOrganBudget(memoryBudget);
    if (contextBudget === undefined) {
      showValidationError("记忆上下文预算须为 0 至 8000 的整数。", "memory", "memory-budget");
      return;
    }
    const runtime = resolveRuntimeDraft(config, initialConfig, runtimeDraft, profile, cliBackend);
    if ("field" in runtime) {
      showValidationError(runtime.message, "runtime", runtime.field);
      return;
    }
    const templateTools = !organ ? options?.profile_tools[profile] : undefined;
    const { execution } = runtime;
    const toolPolicy = cli ? (organ ? cliTools : filterNewCliToolSelection(cliBackend, cliTools)) : {
      disallowed_tools: templateTools ? execution.disallowed_tools.filter((tool) => templateTools.includes(tool)) : execution.disallowed_tools,
      extra_approval_tools: templateTools ? execution.extra_approval_tools.filter((tool) => templateTools.includes(tool)) : execution.extra_approval_tools,
    };
    const configPatch = editedOrganConfig(initialConfig, {
      ...config,
      skills: cli ? initialConfig.skills : {
        ...config.skills,
        preload_char_budget: budget ?? initialConfig.skills.preload_char_budget,
      },
      mcp: cli ? initialConfig.mcp : config.mcp,
      model: runtime.model,
      execution: { ...execution, ...toolPolicy },
      memory: {
        ...config.memory,
        recall_mode: cli ? initialConfig.memory.recall_mode : config.memory.recall_mode,
        shared_namespaces: groups,
        context_token_budget: contextBudget,
      },
    });
    const payload = baseline ? {
      ...(name.trim() !== baseline.display_name && { display_name: name }),
      ...(summary.trim() !== baseline.core_summary && { core_summary: summary }),
      ...(cuesChanged && { trigger_cues: cues }),
      ...(pinned !== baseline.pinned && { pinned }),
      ...(skill !== originalSkill && (originalSkill !== null || skill.trim()) && { skill_markdown: skill }),
      ...(configPatch && { config: configPatch }),
    } : {
      display_name: name, core_summary: summary, trigger_cues: cues, capability_profile: profile,
      skill_markdown: skill, pinned, ...(topic.trim() && { topic_key: topic.trim() }),
      ...(profile === "cli_delegate" && { runtime_backend: cliBackend }),
      ...(configPatch && { config: configPatch }),
    };
    if (baseline && Object.keys(payload).length === 0) {
      if (memoryDirty) {
        setNotice("请使用正文下方的按钮保存记忆。");
        focusEditorField("memory", "memory-document");
      } else closeEditor();
      return;
    }
    setSaving(true);
    try {
      const saved = await fetchJson<ManagedOrgan>(endpoint, {
        method: organ ? "PATCH" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (memoryDirty) {
        const nextConfig = initialOrganConfig(saved.config);
        setSavedInPlace(saved);
        setConfig(nextConfig);
        setCliTools({
          disallowed_tools: nextConfig.execution.disallowed_tools,
          extra_approval_tools: nextConfig.execution.extra_approval_tools,
        });
        setRuntimeDraft(runtimeEditorDraft(nextConfig));
        setCueText(saved.trigger_cues.join("、"));
        setNamespaces(nextConfig.memory.shared_namespaces.join("\n"));
        setPreloadBudget(String(nextConfig.skills.preload_char_budget));
        setMemoryBudget(String(nextConfig.memory.context_token_budget));
        if ("skill_markdown" in payload) setOriginalSkill(skill);
        setNotice("专员配置已保存。");
        setSaving(false);
        focusEditorField("memory", "memory-document");
      } else onSave(saved);
    } catch (err) {
      setError(err instanceof Error ? err.message : "专员保存失败。");
      setSaving(false);
    }
  }

  const basicFields = (
    <>
      <div className="grid gap-3.5 sm:grid-cols-2">
        <label className="grid gap-1.5 text-xs font-medium text-[var(--fg-primary)]">
          专员名称
          <input
            id={`${id}-name`}
            name="display_name"
            className={INPUT}
            required
            maxLength={64}
            placeholder="如：文档校对专员"
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </label>

        {!organ ? (
          <label className="grid gap-1.5 text-xs font-medium text-[var(--fg-primary)]">
            领域标识（选填）
            <input
              className={INPUT}
              maxLength={48}
              value={topic}
              onChange={(event) => setTopic(event.target.value)}
              placeholder="例如 schema_review"
            />
          </label>
        ) : (
          <label className="grid gap-1.5 text-xs font-medium text-[var(--fg-primary)]">
            当前隔离策略
            <input
              className={cn(INPUT, "bg-[var(--bg-sidebar)] text-[var(--fg-secondary)]")}
              readOnly
              value={organ.capability_profile ? PROFILE_LABELS[organ.capability_profile] : ""}
            />
          </label>
        )}
      </div>

      <label className="grid gap-1.5 text-xs font-medium text-[var(--fg-primary)]">
        职责与定位（一句话描述）
        <input
          id={`${id}-summary`}
          className={INPUT}
          required
          maxLength={80}
          placeholder="负责检查项目 Markdown 文档结构、内部链接与术语一致性"
          value={summary}
          onChange={(event) => setSummary(event.target.value)}
        />
      </label>

      {!organ && (
        <fieldset className="min-w-0 space-y-2">
          <legend className="text-xs font-medium text-[var(--fg-primary)]">工作区隔离策略</legend>
          <div className={cn("grid gap-2.5", strategies.length === 4 ? "sm:grid-cols-2" : "sm:grid-cols-3")}>
            {strategies.map((strategy) => {
              const selected = profile === strategy.key;
              return (
                <label key={strategy.key} className="relative cursor-pointer">
                  <input
                    type="radio"
                    name={`${id}-profile`}
                    value={strategy.key}
                    checked={selected}
                  onChange={() => selectProfile(strategy.key)}
                    aria-label={strategy.title}
                    aria-describedby={`${id}-${strategy.key}-description`}
                    className="peer sr-only"
                  />
                  <span className={cn(
                    "flex h-full flex-col gap-1 rounded-xl border p-3 text-left transition-colors peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2 peer-focus-visible:outline-[var(--accent-primary)]",
                    selected ? "border-[var(--accent-primary)] bg-[var(--accent-neural-soft)]/45"
                      : "border-[var(--border-subtle)] bg-[var(--bg-sidebar)] hover:border-[var(--accent-primary)]/60"
                  )}>
                    <span className="flex items-center justify-between gap-1 text-[13px] font-semibold text-[var(--fg-primary)]">
                      {strategy.title}{selected && (
                        <CheckCircle2 className="size-4 shrink-0 text-[var(--accent-primary)]" aria-hidden="true" />
                      )}
                    </span>
                    <span id={`${id}-${strategy.key}-description`} className="text-[11px] leading-relaxed text-[var(--fg-secondary)]">
                      {strategy.desc}
                    </span>
                  </span>
                </label>
              );
            })}
          </div>
        </fieldset>
      )}

      {profile === "cli_delegate" && (
        <label className="grid gap-1.5 text-xs font-medium text-[var(--fg-primary)]">
          CLI 执行器
          {organ ? (
            <input className={cn(INPUT, "bg-[var(--bg-sidebar)]")} readOnly value={CLI_LABELS[cliBackend] ?? cliBackend} />
          ) : (
            <select id={`${id}-cli`} className={INPUT} required value={cliBackend} onChange={(event) => setCliBackend(event.target.value)}>
              <option value="">选择已启用的 CLI 执行器</option>
              {options?.cli_backends.map((backend) => <option key={backend} value={backend}>{CLI_LABELS[backend] ?? backend}</option>)}
            </select>
          )}
        </label>
      )}

      <div className="space-y-1.5">
        <div className="flex items-center justify-between text-xs">
          <label htmlFor={`${id}-cues`} className="font-medium text-[var(--fg-primary)]">
            触发关键词
          </label>
          <span
            className={cn(
              "font-mono text-[11px] tabular-nums",
              parsedCues.length >= 5 && parsedCues.length <= 10
                ? "text-[var(--status-ok)]"
                : "text-[var(--fg-muted)]"
            )}
          >
            {parsedCues.length} / 5–10 个
          </span>
        </div>
        <input
          id={`${id}-cues`}
          className={INPUT}
          required
          value={cueText}
          onChange={(event) => setCueText(event.target.value)}
          placeholder="文档、校对、Markdown、术语、链接检查（5 至 10 个，用顿号或逗号分隔）"
          aria-describedby={`${id}-cue-hint`}
        />
        {parsedCues.length > 0 && (
          <div className="flex flex-wrap gap-1.5 pt-1">
            {parsedCues.map((cue, idx) => (
              <span
                key={`${cue}-${idx}`}
                className="rounded-full bg-[var(--bg-surface-variant)] px-2.5 py-0.5 font-mono text-[11px] text-[var(--fg-secondary)]"
              >
                {cue}
              </span>
            ))}
          </div>
        )}
        <span id={`${id}-cue-hint`} className="block text-[11px] text-[var(--fg-muted)]">
          用顿号、逗号或换行分隔，用于总管激活记忆图谱并精准路由到该专员
        </span>
      </div>

      <div className="grid gap-1.5 text-xs font-medium text-[var(--fg-primary)]">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label htmlFor={`${id}-skill`}>操作手册（SKILL.md）</label>
          {organ && (
            <Button type="button" size="xs" variant="secondary" title="导出已保存的操作手册和专员配置"
              disabled={exportingSkill || loading} onClick={() => void exportSkill()}>
              {exportingSkill ? <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden="true" /> : <Download className="size-3.5" aria-hidden="true" />}
              导出 SKILL.md
            </Button>
          )}
        </div>
        <textarea
          id={`${id}-skill`}
          className={`${INPUT} min-h-36 resize-y font-mono text-xs leading-relaxed`}
          disabled={loading}
          required={!organ}
          aria-describedby={`${id}-skill-hint`}
          value={skill}
          placeholder={loading ? "正在读取…" : "填写执行步骤、材料要求和交付标准"}
          onChange={(event) => setSkill(event.target.value)}
        />
        <p id={`${id}-skill-hint`} className="text-xs font-normal leading-relaxed text-[var(--fg-secondary)]">
          支持粘贴带 YAML 头部的手册。表单中填写的字段优先。
        </p>
        {skillExportError && <p role="alert" className="text-xs text-[var(--status-danger-ink)]">{skillExportError}</p>}
      </div>

      {skillError && <p role="status" className="text-xs text-[var(--status-warn)]">{skillError}</p>}

      <label className="flex items-center gap-2 text-xs font-medium text-[var(--fg-primary)] cursor-pointer">
        <input
          type="checkbox"
          className="size-4 accent-[var(--accent-primary)]"
          checked={pinned}
          onChange={(event) => setPinned(event.target.checked)}
        />
        锁定专员，免于夜间整理时自动休眠与淘汰
      </label>
    </>
  );

  return (
    <Dialog.Root open onOpenChange={(open) => { if (!open && !busy) closeEditor(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-[var(--accent-inverse)]/35 backdrop-blur-[2px]" />
        <Dialog.Content
          className="fixed left-1/2 top-1/2 z-50 flex max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-2xl -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-[var(--shadow-dock)]"
          onEscapeKeyDown={(event) => { if (memoryDirty) event.preventDefault(); }}
          onInteractOutside={(event) => { if (memoryDirty) event.preventDefault(); }}
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            restoreFocus();
          }}
          onOpenAutoFocus={(event) => {
            const dialog = (event.target as HTMLElement | null);
            const field = dialog?.querySelector<HTMLInputElement>('input[name="display_name"]');
            if (field) {
              event.preventDefault();
              field.focus();
            }
          }}
        >
          <header className="flex shrink-0 items-start justify-between gap-3 border-b border-[var(--border-subtle)] px-4 py-4 sm:px-6">
            <div className="min-w-0 space-y-2">
              <div className="flex items-center gap-2.5">
                <span className="flex size-8 items-center justify-center rounded-lg bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)]">
                  <Bot className="size-4.5" aria-hidden="true" />
                </span>
                <Dialog.Title className="text-[19px] font-bold tracking-tight text-[var(--fg-primary)]">
                  {organ ? "编辑专员配置" : "新建自定义专员"}
                </Dialog.Title>
              </div>
              <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5">
                <Dialog.Description className="text-xs text-[var(--fg-secondary)]">
                  {organ ? "保存后的设置会在下一次执行时生效。" : "填写职责、能力模板和操作手册，创建后即可使用。"}
                </Dialog.Description>
                <Badge className="min-h-5">
                  <ShieldCheck className="size-3 shrink-0" aria-hidden="true" />
                  能力模板上限 · {PROFILE_LABELS[profile]}
                </Badge>
              </div>
            </div>
            <Dialog.Close asChild>
              <Button type="button" variant="ghost" size="icon" aria-label="关闭专员编辑" disabled={busy}>
                <X className="size-4" aria-hidden="true" />
              </Button>
            </Dialog.Close>
          </header>

          <form noValidate onSubmit={(event) => void submit(event)} className="flex min-h-0 flex-1 flex-col">
            <OrganEditorTabs<EditorTab>
              activeTab={tab}
              onSelect={setTab}
              disabled={busy}
              tabs={[
                { id: "basic", label: "基础配置", Icon: SlidersHorizontal, content: basicFields },
                { id: "tools", label: "工具与能力", Icon: Puzzle, content: profile === "cli_delegate" ? (
                  <OrganEditorCliTools
                    backend={cliBackend}
                    policy={cliTools}
                    update={(patch) => setCliTools((previous) => ({ ...previous, ...patch }))}
                  />
                ) : (
                  <OrganEditorTools
                    config={config}
                    profile={profile}
                    allowedTools={organ?.allowed_tools}
                    options={options}
                    optionsError={optionsError}
                    retryOptions={retryOptions}
                    budget={{ id: `${id}-budget`, value: preloadBudget, onChange: setPreloadBudget }}
                    update={updateConfig}
                  />
                ) },
                { id: "memory", label: "专属记忆", Icon: BookOpen, content: (
                  <>
                    <OrganEditorMemory
                      binding={config.memory}
                      profile={profile}
                      namespaces={{ id: `${id}-memory-groups`, value: namespaces, onChange: setNamespaces }}
                      budget={{ id: `${id}-memory-budget`, value: memoryBudget, onChange: setMemoryBudget }}
                      update={(patch) => updateConfig("memory", patch)}
                    />
                    {organ ? (
                      <OrganMemoryDocument
                        id={`${id}-memory-document`}
                        endpoint={`${endpoint}/memory`}
                        active={tab === "memory"}
                        saving={savingMemory}
                        onSavingChange={setSavingMemory}
                        onDirtyChange={setMemoryDirty}
                      />
                    ) : (
                      <p className="text-xs text-[var(--fg-secondary)]">创建专员后，可在此编辑其私有 MEMORY.md。</p>
                    )}
                  </>
                ) },
                { id: "runtime", label: "模型与边界", Icon: Gauge, content: (
                  <OrganEditorRuntime
                    id={id}
                    profile={profile}
                    backend={cliBackend}
                    model={config.model}
                    execution={config.execution}
                    draft={runtimeDraft}
                    options={options}
                    optionsError={optionsError}
                    retryOptions={retryOptions}
                    onDraftChange={updateRuntimeDraft}
                    onModelChange={(patch) => updateConfig("model", patch)}
                    onExecutionChange={(patch) => updateConfig("execution", patch)}
                  />
                ) },
              ]}
            />

            <footer className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-3.5 sm:px-6">
              <div className="min-w-0 flex-1">
                {error && <p role="alert" className="text-xs text-[var(--status-danger)]">{error}</p>}
                {notice && <p role="status" className="text-xs text-[var(--fg-secondary)]">{notice}</p>}
                {memoryDirty && <p className="text-xs text-[var(--fg-secondary)]">记忆正文有未保存修改。</p>}
              </div>
              <div className="flex items-center gap-2">
                <Dialog.Close asChild>
                  <Button type="button" variant="ghost" disabled={busy}>取消</Button>
                </Dialog.Close>
                <Button type="submit" variant="primary" disabled={busy || loading}>
                  {saving && <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden="true" />}
                  {organ ? "保存专员配置" : "创建专员"}
                </Button>
              </div>
            </footer>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
