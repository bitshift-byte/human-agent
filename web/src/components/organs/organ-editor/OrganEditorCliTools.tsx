import type { ExecutionPolicyConfig } from "@/types/neural";

const DENY_OPTIONS = [
  { value: "run_workspace_command", label: "禁用 CLI 命令工具", aliases: ["bash", "shell", "command", "exec_command", "run_workspace_command"] },
  { value: "read_file_slice", label: "禁用文件读取", aliases: ["read", "read_file", "read_file_slice", "view_file_outline"] },
  { value: "list_workspace_dir", label: "禁用目录浏览", aliases: ["list", "glob", "list_workspace_dir"] },
  { value: "rg_search", label: "禁用文件搜索", aliases: ["grep", "search", "rg_search"] },
  { value: "write_workspace_file", label: "禁用文件修改", aliases: ["write", "edit", "apply_patch", "write_workspace_file"] },
];
const APPROVAL_OPTIONS = [
  { value: "run_workspace_command", label: "验收命令需审批" },
  { value: "merge_worktree_changes", label: "合并变更加严审批" },
];
const CHECK = "flex min-h-7 cursor-pointer items-center gap-2 text-xs font-medium text-[var(--fg-primary)]";
const INPUT = "size-4 shrink-0 accent-[var(--accent-primary)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]";

export type CliToolSelection = Pick<ExecutionPolicyConfig, "disallowed_tools" | "extra_approval_tools">;

function supportedDenials(backend: string) {
  if (backend === "codex") return DENY_OPTIONS.slice(0, 1);
  if (backend === "claude_code" || backend === "opencode") return DENY_OPTIONS;
  return [];
}

export function filterNewCliToolSelection(backend: string, selection: CliToolSelection): CliToolSelection {
  const allowed = new Set(supportedDenials(backend).flatMap(({ aliases }) => aliases));
  return { ...selection, disallowed_tools: selection.disallowed_tools.filter((tool) => allowed.has(tool.toLowerCase())) };
}

export function OrganEditorCliTools({ backend, policy, update }: {
  backend: string;
  policy: CliToolSelection;
  update: (patch: Partial<CliToolSelection>) => void;
}) {
  const options = supportedDenials(backend);
  const needsVerifyApproval = policy.extra_approval_tools.includes("run_workspace_command");

  return (
    <section aria-label="CLI 工具" className="space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3.5 sm:p-4">
      <h3 className="text-sm font-semibold text-[var(--fg-primary)]">CLI 工具</h3>
      <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">CLI 委派使用其执行器的工具设置。</p>
      {options.length ? (
        <>
          <div className="grid gap-x-3 gap-y-1 sm:grid-cols-2">
            {options.map(({ value, label, aliases }) => {
              const deny = (tool: string) => aliases.includes(tool.toLowerCase());
              return (
                <label key={value} className={CHECK}>
                  <input
                    type="checkbox"
                    className={INPUT}
                    checked={policy.disallowed_tools.some(deny)}
                    onChange={(event) => {
                      const other = policy.disallowed_tools.filter((tool) => !deny(tool));
                      update({ disallowed_tools: event.target.checked ? [...other, value] : other });
                    }}
                  />
                  {label}
                </label>
              );
            })}
          </div>
          <div className="space-y-1 border-t border-[var(--border-subtle)] pt-2">
            {APPROVAL_OPTIONS.map(({ value, label }) => (
              <label key={value} className={CHECK}>
                <input
                  type="checkbox"
                  className={INPUT}
                  checked={policy.extra_approval_tools.includes(value)}
                  onChange={(event) => {
                    const current = policy.extra_approval_tools;
                    update({ extra_approval_tools: event.target.checked ? [...current, value] : current.filter((tool) => tool !== value) });
                  }}
                />
                {label}
              </label>
            ))}
          </div>
          {needsVerifyApproval && (
            <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">CLI 命令工具已关闭。系统将在运行验收命令前发出审批请求。</p>
          )}
        </>
      ) : <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">在基础配置中选择执行器后，可进一步约束其工具。</p>}
    </section>
  );
}
