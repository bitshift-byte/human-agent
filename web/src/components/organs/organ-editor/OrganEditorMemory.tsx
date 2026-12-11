import { FileText, Loader2, Save } from "lucide-react";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/primitives";
import { fetchApi } from "@/lib/desktop";
import { fetchJson } from "@/store/useNeuralStore";
import type { MemoryBindingConfig, OrganCapabilityProfile } from "@/types/neural";
import { ORGAN_EDITOR_INPUT } from "./organEditorConfig";

const SECTION = "space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3.5 sm:p-4";
const TITLE = "text-sm font-semibold text-[var(--fg-primary)]";
const HINT = "text-xs leading-relaxed text-[var(--fg-secondary)]";
const FIELD = "grid gap-1.5 text-xs font-medium text-[var(--fg-primary)]";
const MAX_MARKDOWN_CHARS = 65536;

type TextField = { id: string; value: string; onChange: (value: string) => void };

export function OrganEditorMemory({ binding, profile, namespaces, budget, update }: {
  binding: MemoryBindingConfig;
  profile: OrganCapabilityProfile;
  namespaces: TextField;
  budget: TextField;
  update: (patch: Partial<MemoryBindingConfig>) => void;
}) {
  const cli = profile === "cli_delegate";
  const directWrite = profile === "engineering_sandbox" && binding.private_memory;
  const scopeOptions = [
    { field: "inherit_user_profile", label: "继承用户偏好" },
    { field: "inherit_project_context", label: "继承项目上下文" },
    { field: "private_memory", label: "启用专员私有记忆" },
  ] as const;

  return (
    <>
      <section className={SECTION} aria-label="记忆读取范围">
        <h3 className={TITLE}>记忆读取范围</h3>
        <div className="space-y-1">
          {scopeOptions.map(({ field, label }) => (
            <label key={field} className="flex min-h-7 cursor-pointer items-center gap-2 text-xs font-medium text-[var(--fg-primary)]">
              <input
                type="checkbox"
                checked={binding[field]}
                onChange={(event) => {
                  const enabled = event.target.checked;
                  const disableDirect = field === "private_memory" && !enabled && binding.write_policy === "private_direct";
                  update({ [field]: enabled, ...(disableDirect && { write_policy: "none" }) });
                }}
                className="size-4 shrink-0 accent-[var(--accent-primary)] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]"
              />
              {label}
            </label>
          ))}
        </div>
        <div className={FIELD}>
          <label htmlFor={namespaces.id}>共享记忆组</label>
          <textarea
            id={namespaces.id}
            aria-describedby={`${namespaces.id}-hint`}
            rows={2}
            className={`${ORGAN_EDITOR_INPUT} resize-y font-mono text-xs`}
            value={namespaces.value}
            placeholder="例如 api_contract、team-notes"
            onChange={(event) => namespaces.onChange(event.target.value)}
          />
          <p id={`${namespaces.id}-hint`} className={HINT}>只读访问这些组的共享记忆，每行填写一个组名，也可用逗号分隔。</p>
        </div>
      </section>

      <section className={SECTION} aria-label="召回与写入">
        <h3 className={TITLE}>召回与写入</h3>
        <div className="grid gap-3 sm:grid-cols-2">
          {cli ? (
            <div className={FIELD}>
              <span>召回方式</span>
              <p className={HINT}>CLI 在任务开始时注入记忆。</p>
            </div>
          ) : (
            <label className={FIELD}>
              召回方式
              <select
                className={ORGAN_EDITOR_INPUT}
                value={binding.recall_mode}
                onChange={(event) => update({ recall_mode: event.target.value as MemoryBindingConfig["recall_mode"] })}
              >
                <option value="inject_only">任务开始时注入</option>
                <option value="on_demand_tool">支持按需检索</option>
              </select>
            </label>
          )}
          <div className={FIELD}>
            <label htmlFor={budget.id}>上下文预算</label>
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
            <p id={`${budget.id}-hint`} className={HINT}>单位为 token，输入 0 可关闭记忆注入。</p>
          </div>
        </div>
        <div className={FIELD}>
          <label htmlFor={`${budget.id}-write-policy`}>写入策略</label>
          <select
            id={`${budget.id}-write-policy`}
            aria-describedby={`${budget.id}-write-policy-hint`}
            className={ORGAN_EDITOR_INPUT}
            value={binding.write_policy}
            onChange={(event) => update({ write_policy: event.target.value as MemoryBindingConfig["write_policy"] })}
          >
            <option value="none">关闭自动写入</option>
            <option value="nightly_distill">客观验收后夜间沉淀</option>
            <option value="private_direct" disabled={!directWrite}>运行时写入专员私有记忆</option>
          </select>
          <p id={`${budget.id}-write-policy-hint`} className={HINT}>
            {binding.private_memory
              ? "运行时写入仅适用于开启私有记忆的沙箱工程专员。"
              : "专员私有记忆已停用，自动写入暂停。"}
          </p>
        </div>
      </section>
    </>
  );
}

type MemoryDocument = { memory_markdown: string; revision?: string };

export function OrganMemoryDocument({ id, endpoint, active, saving, onSavingChange, onDirtyChange }: {
  id: string;
  endpoint: string;
  active: boolean;
  saving: boolean;
  onSavingChange: (saving: boolean) => void;
  onDirtyChange: (dirty: boolean) => void;
}) {
  const [saved, setSaved] = useState<MemoryDocument | null>(null);
  const [content, setContent] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [conflict, setConflict] = useState<"pending" | "loading" | MemoryDocument | null>(null);
  const comparison = typeof conflict === "object" ? conflict : null;
  const dirty = saved !== null && content !== saved.memory_markdown;
  const charCount = Array.from(content).length;

  useEffect(() => {
    if (!active || saved !== null) return;
    const controller = new AbortController();
    setError("");
    fetchJson<MemoryDocument>(endpoint, { signal: controller.signal })
      .then((document) => {
        if (controller.signal.aborted) return;
        setSaved(document);
        setContent(document.memory_markdown);
      })
      .catch((err: unknown) => {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "读取记忆正文失败。");
      });
    return () => controller.abort();
  }, [active, attempt, endpoint, saved]);

  async function loadLatest() {
    setConflict("loading");
    try {
      setConflict(await fetchJson<MemoryDocument>(endpoint));
      setError("");
    } catch (err) {
      setConflict("pending");
      setError(err instanceof Error ? err.message : "读取最新记忆正文失败。");
    }
  }

  async function saveMarkdown() {
    const expected = comparison ?? saved;
    if (saving || !dirty || !expected || (conflict && !comparison)) return;
    if (charCount > MAX_MARKDOWN_CHARS || content.includes("\0")) {
      setError("记忆正文最多 65536 字符，且不能含空字符。");
      return;
    }
    setError("");
    setNotice("");
    onSavingChange(true);
    try {
      const response = await fetchApi(endpoint, {
        method: "PUT",
        cache: "no-store",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ memory_markdown: content, ...(expected.revision && { expected_revision: expected.revision }) }),
      });
      const document: (MemoryDocument & { error?: string }) | null = await response.json().catch(() => null);
      if (response.status === 409) {
        setConflict("pending");
        setError(document?.error || "记忆正文已有新版本。请读取最新正文并合并修改。");
        return;
      }
      if (!response.ok || typeof document?.memory_markdown !== "string") {
        throw new Error(document?.error || `保存记忆正文失败 (${response.status})。`);
      }
      setSaved(document);
      setContent(document.memory_markdown);
      setConflict(null);
      onDirtyChange(false);
      setNotice("记忆正文已保存。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存记忆正文失败。");
    } finally {
      onSavingChange(false);
    }
  }

  function useLatest() {
    if (!comparison) return;
    setSaved(comparison);
    setContent(comparison.memory_markdown);
    setConflict(null);
    onDirtyChange(false);
    setError("");
    setNotice("已加载最新记忆正文。");
  }

  return (
    <section className={SECTION} aria-label="私有记忆文档">
      {saved === null ? (
        <>
          <h3 className={TITLE}>记忆正文（MEMORY.md）</h3>
          {error ? (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p role="alert" className="text-xs text-[var(--status-danger-ink)]">{error}</p>
              <Button type="button" size="xs" variant="secondary" onClick={() => setAttempt((value) => value + 1)}>重试读取</Button>
            </div>
          ) : (
            <p role="status" className={`flex items-center gap-1.5 ${HINT}`}>
              <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden="true" />
              正在读取记忆正文…
            </p>
          )}
        </>
      ) : (
        <>
          <label htmlFor={id} className={`flex items-center gap-1.5 ${TITLE}`}>
            <FileText className="size-4 shrink-0 text-[var(--accent-primary)]" aria-hidden="true" />
            记忆正文（MEMORY.md）
          </label>
          <p id={`${id}-hint`} className={HINT}>在这里直接修订专员的私有笔记，正文通过下方按钮保存。</p>
          <textarea
            id={id}
            aria-describedby={`${id}-hint`}
            value={content}
            onChange={(event) => {
              const next = event.target.value;
              setContent(next);
              setNotice("");
              onDirtyChange(next !== saved.memory_markdown);
            }}
            rows={7}
            maxLength={MAX_MARKDOWN_CHARS * 2}
            placeholder="当前暂无私有记忆。"
            className={`${ORGAN_EDITOR_INPUT} min-h-36 resize-y font-mono text-xs leading-relaxed`}
          />
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className={`${HINT} tabular-nums`}>{charCount} / {MAX_MARKDOWN_CHARS} 字符</span>
            {!conflict && (
              <Button type="button" variant="secondary" size="sm" disabled={!dirty || saving} onClick={() => void saveMarkdown()}>
                {saving ? <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden="true" /> : <Save className="size-3.5" aria-hidden="true" />}
                保存记忆正文
              </Button>
            )}
          </div>
          {error && <p role="alert" className="text-xs text-[var(--status-danger-ink)]">{error}</p>}
          {conflict && (comparison ? (
            <div className="space-y-2.5 rounded-lg border border-[var(--border-subtle)] p-3">
              <label htmlFor={`${id}-latest`} className={TITLE}>最新已保存的记忆正文</label>
              <p id={`${id}-latest-hint`} className={HINT}>对照最新版本，在上方草稿中合并修改后保存。</p>
              <textarea
                id={`${id}-latest`}
                aria-describedby={`${id}-latest-hint`}
                className={`${ORGAN_EDITOR_INPUT} resize-y font-mono text-xs leading-relaxed`}
                readOnly
                rows={5}
                value={comparison.memory_markdown}
              />
              <div className="flex flex-wrap justify-end gap-2">
                <Button type="button" size="sm" variant="ghost" onClick={useLatest}>采用最新正文</Button>
                <Button type="button" size="sm" variant="secondary" disabled={!dirty || saving} onClick={() => void saveMarkdown()}>
                  {saving ? <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden="true" /> : <Save className="size-3.5" aria-hidden="true" />}
                  保存合并后的正文
                </Button>
              </div>
            </div>
          ) : (
            <Button type="button" variant="secondary" size="sm" onClick={() => void loadLatest()} disabled={conflict === "loading"}>
              {conflict === "loading" && <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden="true" />}
              读取最新正文
            </Button>
          ))}
          {notice && <p role="status" className="text-xs text-[var(--status-ok-ink)]">{notice}</p>}
        </>
      )}
    </section>
  );
}
