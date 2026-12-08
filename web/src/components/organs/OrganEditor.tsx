import * as Dialog from "@radix-ui/react-dialog";
import { Loader2, X } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import type { ManagedOrgan } from "@/types/neural";

export const PROFILE_LABELS = {
  research_readonly: "只读检索",
  workspace_inspect: "工作区排查",
  engineering_sandbox: "沙箱工程",
  cli_delegate: "CLI 委派",
} as const;

const INPUT =
  "w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-app)] px-3 py-2 text-sm text-[var(--fg-primary)] focus:border-[var(--accent-neural)] focus:outline-none";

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
  const [profile, setProfile] = useState<ManagedOrgan["capability_profile"]>("workspace_inspect");
  const [pinned, setPinned] = useState(organ?.pinned ?? true);
  const [skill, setSkill] = useState("");
  const [originalSkill, setOriginalSkill] = useState<string | null>(null);
  const [loading, setLoading] = useState(Boolean(organ));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [skillError, setSkillError] = useState("");

  const endpoint = organ ? `/api/organs/${encodeURIComponent(organ.organ_id)}` : "/api/organs";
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

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (saving || loading) return;
    const cues = cueText.split(/[、，,\n]/).map((cue) => cue.trim()).filter(Boolean);
    const cuesChanged = !organ || cueText !== organ.trigger_cues.join("、");
    if (cuesChanged && (cues.length < 5 || cues.length > 10)) {
      setError("请填写 5 至 10 个触发词。");
      return;
    }
    if (!name.trim() || !summary.trim() || (!organ && !skill.trim())) {
      setError("请填写名称、定位和操作手册。");
      return;
    }
    const payload = organ ? {
      ...(name.trim() !== organ.display_name && { display_name: name }),
      ...(summary.trim() !== organ.core_summary && { core_summary: summary }),
      ...(cuesChanged && { trigger_cues: cues }),
      ...(pinned !== organ.pinned && { pinned }),
      ...(skill !== originalSkill && (originalSkill !== null || skill.trim()) && { skill_markdown: skill }),
    } : {
      display_name: name, core_summary: summary, trigger_cues: cues, capability_profile: profile,
      skill_markdown: skill, pinned, ...(topic.trim() && { topic_key: topic.trim() }),
    };
    if (organ && Object.keys(payload).length === 0) {
      close();
      return;
    }
    setSaving(true);
    setError("");
    try {
      const saved = await fetchJson<ManagedOrgan>(endpoint, {
        method: organ ? "PATCH" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      onSave(saved);
    } catch (err) {
      setError(err instanceof Error ? err.message : "专员保存失败。");
      setSaving(false);
    }
  }

  return (
    <Dialog.Root open onOpenChange={(open) => { if (!open && !saving) close(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/45 backdrop-blur-[2px]" />
        <Dialog.Content
          className="fixed left-1/2 top-1/2 z-50 flex max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-2xl -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-2xl border border-[var(--border-strong)] bg-[var(--bg-surface)] shadow-2xl"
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
          <header className="flex items-start justify-between gap-3 border-b border-[var(--border-subtle)] px-5 py-4">
            <div>
              <Dialog.Title className="text-base font-semibold text-[var(--fg-primary)]">
                {organ ? "编辑专员" : "新建专员"}
              </Dialog.Title>
              <Dialog.Description className="mt-1 text-xs text-[var(--fg-secondary)]">
                操作手册保存后会在下一次执行时生效。
              </Dialog.Description>
            </div>
            <Dialog.Close asChild>
              <Button type="button" variant="ghost" size="icon" aria-label="关闭专员编辑" disabled={saving}>
                <X className="size-4" aria-hidden="true" />
              </Button>
            </Dialog.Close>
          </header>
          <form onSubmit={(event) => void submit(event)} className="flex min-h-0 flex-1 flex-col">
            <fieldset disabled={saving} className="min-h-0 space-y-4 overflow-y-auto px-5 py-4">
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="grid gap-1.5 text-xs font-medium">
                  名称
                  <input name="display_name" className={INPUT} required maxLength={64} value={name}
                    onChange={(event) => setName(event.target.value)} />
                </label>
                {organ ? (
                  <label className="grid gap-1.5 text-xs font-medium">
                    能力模板
                    <input className={INPUT} readOnly value={organ.capability_profile ? PROFILE_LABELS[organ.capability_profile] : ""} />
                  </label>
                ) : (
                  <label className="grid gap-1.5 text-xs font-medium">
                    能力模板
                    <select className={INPUT} value={profile}
                      onChange={(event) => setProfile(event.target.value as ManagedOrgan["capability_profile"])}>
                      <option value="workspace_inspect">工作区排查</option>
                      <option value="research_readonly">只读检索</option>
                      <option value="engineering_sandbox">沙箱工程</option>
                    </select>
                  </label>
                )}
              </div>
              <label className="grid gap-1.5 text-xs font-medium">
                一句话定位
                <input className={INPUT} required maxLength={80} value={summary}
                  onChange={(event) => setSummary(event.target.value)} />
              </label>
              <label className="grid gap-1.5 text-xs font-medium">
                触发词
                <input className={INPUT} required value={cueText} onChange={(event) => setCueText(event.target.value)}
                  aria-describedby="organ-cue-hint" />
                <span id="organ-cue-hint" className="font-normal text-[var(--fg-secondary)]">5 至 10 个，用顿号或逗号分隔</span>
              </label>
              {!organ && (
                <label className="grid gap-1.5 text-xs font-medium">
                  领域标识（选填）
                  <input className={INPUT} maxLength={48} value={topic} onChange={(event) => setTopic(event.target.value)}
                    placeholder="例如 schema_review" />
                </label>
              )}
              <label className="grid gap-1.5 text-xs font-medium">
                操作手册（SKILL.md）
                <textarea className={`${INPUT} min-h-36 resize-y font-mono leading-relaxed`} disabled={loading}
                  required={!organ} maxLength={8000} value={skill}
                  placeholder={loading ? "正在读取…" : "填写执行步骤、材料要求和交付标准"}
                  onChange={(event) => setSkill(event.target.value)} />
              </label>
              {skillError && <p role="status" className="text-xs text-[var(--status-warn)]">{skillError}</p>}
              <label className="flex items-center gap-2 text-xs font-medium">
                <input type="checkbox" className="size-4 accent-[var(--accent-neural)]" checked={pinned}
                  onChange={(event) => setPinned(event.target.checked)} />
                锁定，免于自动休眠和淘汰
              </label>
            </fieldset>
            <footer className="flex flex-wrap items-center justify-end gap-2 border-t border-[var(--border-subtle)] px-5 py-3">
              {error && <p role="alert" className="grow text-xs text-[var(--status-danger)]">{error}</p>}
              <Dialog.Close asChild>
                <Button type="button" variant="ghost" disabled={saving}>取消</Button>
              </Dialog.Close>
              <Button type="submit" variant="primary" disabled={saving || loading}>
                {saving && <Loader2 className="size-3.5 motion-safe:animate-spin" aria-hidden="true" />}
                {organ ? "保存专员" : "创建专员"}
              </Button>
            </footer>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
