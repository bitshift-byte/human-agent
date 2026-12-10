import { useEffect, useState } from "react";
import { BookOpen, CheckCircle2, ChevronDown, ChevronUp, Loader2, RefreshCw, Sparkles } from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import type { ExternalSkillDocument, ExternalSkillItem } from "@/types/neural";

const SOURCE_LABELS: Record<ExternalSkillItem["source"], string> = {
  workspace: "当前工作区",
  user_home: "本机家目录",
  custom: "自定义目录",
};

export function SkillsPanel({ onImported }: { onImported: () => void }) {
  const [skills, setSkills] = useState<ExternalSkillItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [expanded, setExpanded] = useState<Record<string, ExternalSkillDocument>>({});
  const [busyId, setBusyId] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    fetchJson<{ skills: ExternalSkillItem[] }>("/api/skills", { signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted) {
          setSkills(res.skills);
          setError("");
        }
      })
      .catch((err: Error) => {
        if (!controller.signal.aborted) setError(err.message);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [refreshTick]);

  async function togglePreview(skillId: string) {
    if (expanded[skillId]) {
      setExpanded((prev) => {
        const next = { ...prev };
        delete next[skillId];
        return next;
      });
      return;
    }
    setBusyId(skillId);
    setError("");
    try {
      const res = await fetchJson<{ skill: ExternalSkillDocument }>(`/api/skills/${encodeURIComponent(skillId)}`);
      setExpanded((prev) => ({ ...prev, [skillId]: res.skill }));
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取技能详情失败。");
    } finally {
      setBusyId(null);
    }
  }

  async function handleImport(skill: ExternalSkillItem) {
    setBusyId(skill.skill_id);
    setError("");
    setNotice("");
    try {
      await fetchJson(`/api/skills/${encodeURIComponent(skill.skill_id)}/import`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ capability_profile: "research_readonly" }),
      });
      setNotice(`已将「${skill.name}」导入为正式专员，可在专员列表页查看或调整权限。`);
      onImported();
    } catch (err) {
      setError(err instanceof Error ? err.message : "导入专员失败。");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-3">
        <div className="space-y-0.5">
          <p className="text-sm font-medium text-[var(--fg-primary)]">兼容 agentskills.io 开放技能标准</p>
          <p className="text-xs text-[var(--fg-secondary)]">
            自动扫描工作区 `.agents/skills/`、`.human-agent/skills/` 及本机 `~/.agents/skills/`，支持按需加载与一键导入专员。
          </p>
        </div>
        <Button type="button" size="xs" variant="secondary" disabled={loading}
          onClick={() => setRefreshTick((v) => v + 1)}>
          <RefreshCw className="size-3.5" aria-hidden="true" />重新扫描
        </Button>
      </div>

      {error && <p role="alert" className="rounded-lg bg-[var(--status-danger-soft)] px-3 py-2 text-sm text-[var(--status-danger)]">{error}</p>}
      {notice && (
        <p role="status" className="flex items-center gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-sm text-[var(--fg-primary)]">
          <CheckCircle2 className="size-4 text-[var(--status-success)]" aria-hidden="true" />
          {notice}
        </p>
      )}
      {loading && (
        <p role="status" className="flex items-center gap-2 text-sm text-[var(--fg-secondary)]">
          <Loader2 className="size-4 motion-safe:animate-spin" aria-hidden="true" />正在扫描外部技能…
        </p>
      )}

      {!loading && skills.length === 0 && (
        <div className="rounded-xl border border-dashed border-[var(--border-subtle)] px-4 py-8 text-center text-sm text-[var(--fg-secondary)]">
          当前未发现外部 `SKILL.md` 技能目录。可在工作区 `.agents/skills/&lt;skill-name&gt;/SKILL.md` 添加。
        </div>
      )}

      <div className="grid gap-3 md:grid-cols-2">
        {skills.map((skill) => {
          const doc = expanded[skill.skill_id];
          const busy = busyId === skill.skill_id;
          return (
            <article key={skill.skill_id}
              className="flex flex-col justify-between gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-1.5">
                  <BookOpen className="size-4 text-[var(--fg-secondary)]" aria-hidden="true" />
                  <h3 className="text-sm font-semibold text-[var(--fg-primary)]">{skill.name}</h3>
                  <Badge tone="neutral">{SOURCE_LABELS[skill.source]}</Badge>
                  {skill.has_references && <Badge tone="neutral">含参考资料</Badge>}
                  {skill.has_scripts && <Badge tone="neutral">含脚本</Badge>}
                </div>
                <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">{skill.description}</p>
                <p className="truncate font-mono text-[11px] text-[var(--fg-secondary)]">{skill.skill_md_path}</p>
              </div>

              {doc && (
                <div className="max-h-60 overflow-y-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3">
                  <pre className="whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-[var(--fg-primary)]">
                    {doc.body_markdown}
                  </pre>
                </div>
              )}

              <div className="flex flex-wrap items-center gap-2 border-t border-[var(--border-subtle)] pt-2.5">
                <Button type="button" size="xs" variant="ghost" disabled={busy}
                  onClick={() => void togglePreview(skill.skill_id)}>
                  {doc ? <ChevronUp className="size-3.5" aria-hidden="true" /> : <ChevronDown className="size-3.5" aria-hidden="true" />}
                  {doc ? "收起手册" : "预览 SKILL.md"}
                </Button>
                <Button type="button" size="xs" variant="neural" disabled={busy}
                  onClick={() => void handleImport(skill)}>
                  <Sparkles className="size-3.5" aria-hidden="true" />导入为专员
                </Button>
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}
