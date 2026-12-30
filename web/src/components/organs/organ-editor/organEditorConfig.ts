import { isNamedId, isPositiveBudget } from "@/lib/identifiers";
import type { ExecutionPolicyConfig, ModelOverrideConfig, OrganCapabilityProfile, OrganRuntimeConfig, OrganRuntimeConfigPatch } from "@/types/neural";

export const ORGAN_EDITOR_INPUT =
  "w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-sm text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:border-[var(--accent-primary)] focus:outline-none";

const DEFAULT_CONFIG: OrganRuntimeConfig = {
  schema_version: 1,
  skills: { mode: "inherit_all", preload_skills: [], allowed_skills: [], preload_char_budget: 4000 },
  mcp: { mode: "inherit_all", allowed_servers: [], allowed_tools: {}, read_only_only: false },
  memory: {
    inherit_user_profile: true,
    inherit_project_context: true,
    private_memory: true,
    shared_namespaces: [],
    recall_mode: "inject_only",
    write_policy: "nightly_distill",
    context_token_budget: 1200,
  },
  model: { provider_profile: null, model: null, temperature: null, reasoning_effort: null },
  execution: {
    max_steps: null,
    timeout_sec: null,
    disallowed_tools: [],
    extra_approval_tools: [],
    default_scope_paths: [],
    allow_web_search: null,
    pinned_reference_files: [],
    default_verify_command: null,
    output_style_hint: "",
    cli_model: null,
    cli_extra_args: [],
  },
  extra: {},
};

export function initialOrganConfig(saved?: OrganRuntimeConfig): OrganRuntimeConfig {
  return {
    ...DEFAULT_CONFIG,
    ...saved,
    skills: { ...DEFAULT_CONFIG.skills, ...saved?.skills },
    mcp: { ...DEFAULT_CONFIG.mcp, ...saved?.mcp },
    memory: { ...DEFAULT_CONFIG.memory, ...saved?.memory },
    model: { ...DEFAULT_CONFIG.model, ...saved?.model },
    execution: { ...DEFAULT_CONFIG.execution, ...saved?.execution },
  };
}

function changedFields<T extends object>(initial: T, next: T): Partial<T> | undefined {
  const changes: Partial<T> = {};
  for (const key of Object.keys(next) as (keyof T)[]) {
    if (JSON.stringify(initial[key]) !== JSON.stringify(next[key])) changes[key] = next[key];
  }
  return Object.keys(changes).length > 0 ? changes : undefined;
}

export function editedOrganConfig(initial: OrganRuntimeConfig, next: OrganRuntimeConfig): OrganRuntimeConfigPatch | undefined {
  const skills = changedFields(initial.skills, next.skills);
  const mcp = changedFields(initial.mcp, next.mcp);
  const memory = changedFields(initial.memory, next.memory);
  const model = changedFields(initial.model, next.model);
  const execution = changedFields(initial.execution, next.execution);
  if (!(skills || mcp || memory || model || execution)) return undefined;
  return { schema_version: next.schema_version, skills, mcp, memory, model, execution };
}

export function readOrganBudget(value: string): number | undefined {
  const budget = Number(value);
  return value.trim() && Number.isInteger(budget) && budget >= 0 && budget <= 8000 ? budget : undefined;
}

export function sharedMemoryGroups(value: string): string[] | undefined {
  const groups = [...new Set(value.replaceAll("、", ",").replaceAll("，", ",").replaceAll("\r", ",").replaceAll("\n", ",").split(",").map((group) => group.trim()).filter(Boolean))];
  return groups.every((group) => isNamedId(group.startsWith("shared:") ? group.slice(7) : group, 96, "_.-")) ? groups : undefined;
}

export interface RuntimeEditorDraft {
  temperature: string;
  maxSteps: string;
  timeout: string;
  scope: string;
  references: string;
  cliStrict: boolean;
  cliBudget: string;
  cliArchived: boolean;
  cliTitle: string;
}

function cliOption(args: string[], flag: string): string {
  const index = args.indexOf(flag);
  return index >= 0 ? args[index + 1] ?? "" : "";
}

export function runtimeEditorDraft(config: OrganRuntimeConfig): RuntimeEditorDraft {
  const { model, execution } = config;
  const args = execution.cli_extra_args;
  return {
    temperature: String(model.temperature ?? ""),
    maxSteps: String(execution.max_steps ?? ""),
    timeout: String(execution.timeout_sec ?? ""),
    scope: execution.default_scope_paths.join("\n"),
    references: execution.pinned_reference_files.join("\n"),
    cliStrict: args.includes("--strict-config"),
    cliBudget: cliOption(args, "--max-budget-usd"),
    cliArchived: args.includes("--archived"),
    cliTitle: cliOption(args, "--title"),
  };
}

export function maySetWriteScope(profile: OrganCapabilityProfile): boolean {
  return profile === "engineering_sandbox" || profile === "cli_delegate";
}

export function maySetTemperature(profile: OrganCapabilityProfile, backend: string): boolean {
  return profile !== "cli_delegate" || backend === "opencode";
}

function optionalNumber(value: string, min: number, max: number, integer = false): number | null | undefined {
  if (!value.trim()) return null;
  const number = Number(value);
  if (!Number.isFinite(number) || number < min || number > max || (integer && !Number.isInteger(number))) return undefined;
  return number;
}

function workspacePaths(value: string, scope = false): string[] | undefined {
  const paths = [...new Set(value.split("\n").map((line) => line.trim()).filter(Boolean))];
  if (paths.length > 128) return undefined;
  for (const path of paths) {
    const candidate = scope && path.endsWith("/**") ? path.slice(0, -3) : path;
    const parts = candidate.split("/");
    if (!candidate || candidate.startsWith("/") || parts.includes("..") || [...candidate].some((ch) => ch.charCodeAt(0) < 32 || "\\:*?[]".includes(ch))
      || (!scope && parts.every((part) => !part || part === ".")) || Array.from(path).length > 512) return undefined;
  }
  return paths;
}

type RuntimeValidation = { field: string; message: string } | { model: ModelOverrideConfig; execution: ExecutionPolicyConfig };

export function resolveRuntimeDraft(
  config: OrganRuntimeConfig,
  initial: OrganRuntimeConfig,
  draft: RuntimeEditorDraft,
  profile: OrganCapabilityProfile,
  backend: string,
): RuntimeValidation {
  const cli = profile === "cli_delegate";
  const writable = maySetWriteScope(profile);
  const temperature = maySetTemperature(profile, backend) ? optionalNumber(draft.temperature, 0, 2) : initial.model.temperature;
  if (temperature === undefined) return { field: "temperature", message: "温度须在 0 至 2 之间。" };
  const maxSteps = optionalNumber(draft.maxSteps, 1, 300, true);
  if (maxSteps === undefined) return { field: "max-steps", message: "最大步数须为 1 至 300 的整数。" };
  const timeout = optionalNumber(draft.timeout, 10, 3600);
  if (timeout === undefined) return { field: "timeout", message: "执行超时须在 10 至 3600 秒之间。" };
  const scope = writable ? workspacePaths(draft.scope, true) : initial.execution.default_scope_paths;
  if (!scope) return { field: "scope", message: "默认可写范围须为工作区相对路径，可以使用 docs/** 这类子树写法。" };
  const references = workspacePaths(draft.references);
  if (!references) return { field: "references", message: "固定参考文件须为工作区相对文件路径。" };
  const model = config.model.model?.trim() || null;
  const cliModel = cli ? config.execution.cli_model?.trim() || null : initial.execution.cli_model;
  const modelId = (id: string) => isNamedId(id, 192, "_.:/@-");
  if (model && !modelId(model)) return { field: "model-id", message: "具体模型标识无效。" };
  if (cli && cliModel && !modelId(cliModel)) return { field: "cli-model", message: "CLI 模型标识无效。" };

  let cliArgs = initial.execution.cli_extra_args;
  const originalArgs = runtimeEditorDraft(initial);
  if (cli && backend === "codex" && draft.cliStrict !== originalArgs.cliStrict) {
    cliArgs = draft.cliStrict ? ["--strict-config"] : [];
  }
  if (cli && backend === "claude_code" && draft.cliBudget !== originalArgs.cliBudget) {
    const budget = draft.cliBudget.trim();
    if (budget && !isPositiveBudget(budget)) {
      return { field: "cli-budget", message: "CLI 费用上限须为正数，整数和小数部分最多各 8 位。" };
    }
    cliArgs = budget ? ["--max-budget-usd", budget] : [];
  }
  if (cli && backend === "opencode" && (draft.cliArchived !== originalArgs.cliArchived || draft.cliTitle !== originalArgs.cliTitle)) {
    const title = draft.cliTitle.trim();
    if (title.startsWith("-") || Array.from(title).length > 80) {
      return { field: "cli-title", message: "CLI 会话标题最多 80 个字符，须以普通文本开头。" };
    }
    cliArgs = [...(draft.cliArchived ? ["--archived"] : []), ...(title ? ["--title", title] : [])];
  }

  return {
    model: { ...config.model, model, temperature },
    execution: {
      ...config.execution,
      max_steps: maxSteps,
      timeout_sec: timeout,
      default_scope_paths: scope,
      allow_web_search: profile === "research_readonly" ? config.execution.allow_web_search : initial.execution.allow_web_search,
      pinned_reference_files: references,
      default_verify_command: writable ? config.execution.default_verify_command?.trim() || null : initial.execution.default_verify_command,
      cli_model: cliModel,
      cli_extra_args: cliArgs,
    },
  };
}
