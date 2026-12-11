import { Loader2 } from "lucide-react";
import { Button } from "@/components/ui/primitives";
import type { ExecutionPolicyConfig, ModelOverrideConfig, OrganCapabilityProfile, OrganEditorOptions } from "@/types/neural";
import { maySetTemperature, maySetWriteScope, ORGAN_EDITOR_INPUT, type RuntimeEditorDraft } from "./organEditorConfig";

const SECTION = "space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3.5 sm:p-4";
const TITLE = "text-sm font-semibold text-[var(--fg-primary)]";
const FIELD = "grid gap-1.5 text-xs font-medium text-[var(--fg-primary)]";
const HINT = "text-xs leading-relaxed text-[var(--fg-secondary)]";
const CHECK = "flex min-h-7 items-center gap-2 text-xs font-medium text-[var(--fg-primary)]";
const CHECK_INPUT = "size-4 shrink-0 accent-[var(--accent-primary)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]";

export function OrganEditorRuntime({
  id, profile, backend, model, execution, draft, options, optionsError, retryOptions,
  onDraftChange, onModelChange, onExecutionChange,
}: {
  id: string;
  profile: OrganCapabilityProfile;
  backend: string;
  model: ModelOverrideConfig;
  execution: ExecutionPolicyConfig;
  draft: RuntimeEditorDraft;
  options: OrganEditorOptions | null;
  optionsError: string;
  retryOptions: () => void;
  onDraftChange: <Key extends keyof RuntimeEditorDraft>(field: Key, value: RuntimeEditorDraft[Key]) => void;
  onModelChange: (patch: Partial<ModelOverrideConfig>) => void;
  onExecutionChange: (patch: Partial<ExecutionPolicyConfig>) => void;
}) {
  const cli = profile === "cli_delegate";
  const selectedProfile = options?.model_profiles.find(({ id }) => id === model.provider_profile);

  return (
    <>
      <section className={SECTION} aria-label="模型设置">
        <h3 className={TITLE}>模型设置</h3>
        {!options && (optionsError ? (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p role="status" className={HINT}>无法读取模型档位。{optionsError}</p>
            <Button type="button" size="xs" variant="secondary" onClick={retryOptions}>重试</Button>
          </div>
        ) : (
          <p role="status" className={`flex items-center gap-1.5 ${HINT}`}>
            <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden="true" />
            正在读取模型档位…
          </p>
        ))}
        <div className="grid gap-3 sm:grid-cols-2">
          <label className={FIELD}>
            模型档位
            <select
              className={ORGAN_EDITOR_INPUT}
              value={model.provider_profile ?? ""}
              disabled={!options}
              onChange={(event) => onModelChange({ provider_profile: event.target.value || null })}
            >
              <option value="">继承系统默认</option>
              {model.provider_profile && !selectedProfile && (
                <option value={model.provider_profile} disabled>
                  {model.provider_profile}{options ? "（档位已失效）" : ""}
                </option>
              )}
              {options?.model_profiles.map((entry) => (
                <option key={entry.id} value={entry.id}>{entry.label}{entry.available ? "" : "（凭证待配置）"}</option>
              ))}
            </select>
          </label>
          <label className={FIELD}>
            具体模型
            <input
              id={`${id}-model-id`}
              className={ORGAN_EDITOR_INPUT}
              value={model.model ?? ""}
              maxLength={192}
              onChange={(event) => onModelChange({ model: event.target.value || null })}
              placeholder={selectedProfile?.model || "沿用档位默认模型"}
            />
          </label>
          {maySetTemperature(profile, backend) && (
            <label className={FIELD}>
              温度
              <input
                id={`${id}-temperature`}
                className={ORGAN_EDITOR_INPUT}
                type="number"
                min={0}
                max={2}
                step="any"
                value={draft.temperature}
                onChange={(event) => onDraftChange("temperature", event.target.value)}
                placeholder="留空继承默认"
              />
            </label>
          )}
          <label className={FIELD}>
            推理强度
            <select
              className={ORGAN_EDITOR_INPUT}
              value={model.reasoning_effort ?? ""}
              onChange={(event) => onModelChange({ reasoning_effort: (event.target.value || null) as ModelOverrideConfig["reasoning_effort"] })}
            >
              <option value="">继承默认</option>
              <option value="low">低</option>
              <option value="medium">中</option>
              <option value="high">高</option>
            </select>
          </label>
        </div>
        {cli && <p className={HINT}>CLI 使用自身执行环境，推理强度由执行器支持情况决定。</p>}
      </section>

      <section className={SECTION} aria-label="执行预算">
        <h3 className={TITLE}>执行预算</h3>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className={FIELD}>
            最大步数
            <input
              id={`${id}-max-steps`}
              className={ORGAN_EDITOR_INPUT}
              type="number"
              min={1}
              max={300}
              step={1}
              value={draft.maxSteps}
              onChange={(event) => onDraftChange("maxSteps", event.target.value)}
              placeholder="留空继承默认"
            />
          </label>
          <label className={FIELD}>
            执行超时（秒）
            <input
              id={`${id}-timeout`}
              className={ORGAN_EDITOR_INPUT}
              type="number"
              min={10}
              max={3600}
              step="any"
              value={draft.timeout}
              onChange={(event) => onDraftChange("timeout", event.target.value)}
              placeholder="留空继承默认"
            />
          </label>
        </div>
        <label className={FIELD}>
          联网搜索工具
          <select
            className={`${ORGAN_EDITOR_INPUT} max-w-64 disabled:opacity-70`}
            disabled={profile !== "research_readonly"}
            value={profile !== "research_readonly" ? "off" : String(execution.allow_web_search ?? "inherit")}
            onChange={(event) => {
              const value = event.target.value;
              onExecutionChange({ allow_web_search: value === "inherit" ? null : value === "true" });
            }}
          >
            {profile === "research_readonly" ? (
              <>
                <option value="inherit">继承能力模板</option>
                <option value="false">关闭</option>
                <option value="true">使用模板允许的联网搜索</option>
              </>
            ) : <option value="off">当前模板下已关闭</option>}
          </select>
        </label>
      </section>

      <section className={SECTION} aria-label="工作边界与交付">
        <h3 className={TITLE}>工作边界与交付</h3>
        {maySetWriteScope(profile) && (
          <>
            <div className={FIELD}>
              <label htmlFor={`${id}-scope`}>默认可写范围</label>
              <textarea
                id={`${id}-scope`}
                aria-describedby={`${id}-scope-hint`}
                className={`${ORGAN_EDITOR_INPUT} resize-y font-mono text-xs`}
                rows={2}
                value={draft.scope}
                onChange={(event) => onDraftChange("scope", event.target.value)}
                placeholder="docs/**"
              />
              <p id={`${id}-scope-hint`} className={HINT}>每行一个工作区相对路径。目录及子树可写为 docs/**。</p>
            </div>
            <label className={FIELD}>
              默认验收命令
              <input
                className={`${ORGAN_EDITOR_INPUT} font-mono text-xs`}
                value={execution.default_verify_command ?? ""}
                maxLength={4096}
                onChange={(event) => onExecutionChange({ default_verify_command: event.target.value || null })}
                placeholder="例如 npm test"
              />
            </label>
          </>
        )}
        <div className={FIELD}>
          <label htmlFor={`${id}-references`}>固定参考文件</label>
          <textarea
            id={`${id}-references`}
            aria-describedby={`${id}-references-hint`}
            className={`${ORGAN_EDITOR_INPUT} resize-y font-mono text-xs`}
            rows={2}
            value={draft.references}
            onChange={(event) => onDraftChange("references", event.target.value)}
            placeholder="AGENTS.md"
          />
          <p id={`${id}-references-hint`} className={HINT}>每行一个工作区相对文件路径，用于任务开始时提供参考。</p>
        </div>
        <label className={FIELD}>
          输出格式提示
          <textarea
            className={`${ORGAN_EDITOR_INPUT} resize-y`}
            rows={2}
            value={execution.output_style_hint}
            maxLength={4096}
            onChange={(event) => onExecutionChange({ output_style_hint: event.target.value })}
            placeholder="例如按严重程度列出风险和对应证据"
          />
        </label>
      </section>

      {cli && (
        <section className={SECTION} aria-label="CLI 运行参数">
          <h3 className={TITLE}>CLI 运行参数</h3>
          <label className={FIELD}>
            CLI 模型
            <input
              id={`${id}-cli-model`}
              className={ORGAN_EDITOR_INPUT}
              value={execution.cli_model ?? ""}
              maxLength={192}
              onChange={(event) => onExecutionChange({ cli_model: event.target.value || null })}
              placeholder="优先于上方模型，留空沿用模型设置"
            />
          </label>
          {backend === "codex" && (
            <label className={`${CHECK} cursor-pointer`}>
              <input type="checkbox" className={CHECK_INPUT} checked={draft.cliStrict} onChange={(event) => onDraftChange("cliStrict", event.target.checked)} />
              启用严格配置校验
            </label>
          )}
          {backend === "claude_code" && (
            <label className={FIELD}>
              CLI 费用上限（美元）
              <input
                id={`${id}-cli-budget`}
                type="number"
                min={0}
                step="any"
                className={ORGAN_EDITOR_INPUT}
                value={draft.cliBudget}
                onChange={(event) => onDraftChange("cliBudget", event.target.value)}
                placeholder="留空沿用执行器默认"
              />
            </label>
          )}
          {backend === "opencode" && (
            <>
              <label className={`${CHECK} cursor-pointer`}>
                <input type="checkbox" className={CHECK_INPUT} checked={draft.cliArchived} onChange={(event) => onDraftChange("cliArchived", event.target.checked)} />
                归档 CLI 会话
              </label>
              <label className={FIELD}>
                CLI 会话标题
                <input
                  id={`${id}-cli-title`}
                  className={ORGAN_EDITOR_INPUT}
                  value={draft.cliTitle}
                  maxLength={160}
                  onChange={(event) => onDraftChange("cliTitle", event.target.value)}
                />
              </label>
            </>
          )}
          {!backend && <p className={HINT}>在基础配置中选择 CLI 执行器后可设置其运行参数。</p>}
        </section>
      )}
    </>
  );
}
