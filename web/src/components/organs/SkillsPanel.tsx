import { useEffect, useState } from "react";
import { BookOpen, Check, CheckCircle2, ChevronDown, ChevronUp, Loader2, RefreshCw, Sparkles, X } from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import type { ExternalSkillDocument, ExternalSkillItem, SkillDraftProposalItem } from "@/types/neural";

const SOURCE_LABELS: Record<ExternalSkillItem["source"], string> = {
  workspace: "当前工作区",
  user_home: "本机家目录",
  custom: "自定义目录",
};

const DRAFT_STATUS_LABELS: Record<SkillDraftProposalItem["status"], { label: string; tone: "neutral" | "warn" | "ok" | "danger" }> = {
  pending: { label: "待审阅", tone: "warn" },
  approved: { label: "已批准", tone: "ok" },
  rejected: { label: "已拒绝", tone: "neutral" },
};

export function SkillsPanel({ onImported }: { onImported: () => void }) {
  const [skills, setSkills] = useState<ExternalSkillItem[]>([]);
  const [drafts, setDrafts] = useState<SkillDraftProposalItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [expanded, setExpanded] = useState<Record<string, ExternalSkillDocument>>({});
  const [expandedDrafts, setExpandedDrafts] = useState<Record<string, boolean>>({});
  const [busyId, setBusyId] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    Promise.all([
      fetchJson<{ skills: ExternalSkillItem[] }>("/api/skills", { signal: controller.signal }),
      fetchJson<{ drafts: SkillDraftProposalItem[] }>("/api/skill-drafts", { signal: controller.signal })
        .catch(() => ({ drafts: [] as SkillDraftProposalItem[] })),
    ])
      .then(([skillsRes, draftsRes]) => {
        if (!controller.signal.aborted) {
          setSkills(skillsRes.skills);
          setDrafts(draftsRes.drafts);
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

  async function handleDraftDecision(draft: SkillDraftProposalItem, decision: "approve" | "reject") {
    setBusyId(draft.draft_id);
    setError("");
    setNotice("");
    try {
      await fetchJson<{ draft: SkillDraftProposalItem }>(
        `/api/skill-drafts/${encodeURIComponent(draft.draft_id)}/${decision}`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        },
      );
      setNotice(
        decision === "approve"
          ? `已批准「${draft.name}」并写入工作区技能目录。`
          : `已拒绝「${draft.name}」，后续夜间复盘将跳过该候选方案。`,
      );
      setRefreshTick((v) => v + 1);
    } catch (err) {
      setError(err instanceof Error ? err.message : "处理技能草案失败。");
    } finally {
      setBusyId(null);
    }
  }

  const pendingDraftsCount = drafts.filter((d) => d.status === "pending").length;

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

      {drafts.length > 0 && (
        <div className="space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="space-y-0.5">
              <div className="flex items-center gap-2">
                <h3 className="text-sm font-semibold text-[var(--fg-primary)]">睡眠复盘技能草案</h3>
                {pendingDraftsCount > 0 && <Badge tone="warn">待审阅 {pendingDraftsCount}</Badge>}
              </div>
              <p className="text-xs text-[var(--fg-secondary)]">
                由夜间复盘从已验证多步轨迹与高频报错中提炼；需经你审阅批准后才会写入 `.human-agent/skills/`。
              </p>
            </div>
          </div>

          <div className="grid gap-3 md:grid-cols-2">
            {drafts.map((draft) => {
              const busy = busyId === draft.draft_id;
              const isOpen = Boolean(expandedDrafts[draft.draft_id]);
              const statusMeta = DRAFT_STATUS_LABELS[draft.status];
              return (
                <article key={draft.draft_id}
                  className="flex flex-col justify-between gap-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3.5">
                  <div className="space-y-1.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-sm font-semibold text-[var(--fg-primary)]">{draft.name}</span>
                      <Badge tone="neutral">{draft.kind === "refine_patch" ? "防坑补丁" : "新技能草案"}</Badge>
                      <Badge tone={statusMeta.tone}>{statusMeta.label}</Badge>
                    </div>
                    <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">{draft.description}</p>
                    <p className="text-[11px] leading-relaxed text-[var(--fg-secondary)]">{draft.evidence_summary}</p>
                    {draft.applied_path && (
                      <p className="truncate font-mono text-[11px] text-[var(--fg-secondary)]">落盘路径：{draft.applied_path}</p>
                    )}
                  </div>

                  {isOpen && (
                    <div className="max-h-56 overflow-y-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3">
                      <pre className="whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-[var(--fg-primary)]">
                        {draft.diff_preview || draft.skill_markdown}
                      </pre>
                    </div>
                  )}

                  <div className="flex flex-wrap items-center gap-2 border-t border-[var(--border-subtle)] pt-2">
                    <Button type="button" size="xs" variant="ghost" disabled={busy}
                      onClick={() => setExpandedDrafts((prev) => ({ ...prev, [draft.draft_id]: !isOpen }))}>
                      {isOpen ? <ChevronUp className="size-3.5" aria-hidden="true" /> : <ChevronDown className="size-3.5" aria-hidden="true" />}
                      {isOpen ? "收起草案内容" : "查看草案/补丁"}
                    </Button>
                    {draft.status === "pending" && (
                      <>
                        <Button type="button" size="xs" variant="neural" disabled={busy}
                          onClick={() => void handleDraftDecision(draft, "approve")}>
                          <Check className="size-3.5" aria-hidden="true" />批准落盘
                        </Button>
                        <Button type="button" size="xs" variant="secondary" disabled={busy}
                          onClick={() => void handleDraftDecision(draft, "reject")}>
                          <X className="size-3.5" aria-hidden="true" />拒绝
                        </Button>
                      </>
                    )}
                  </div>
                </article>
              );
            })}
          </div>
        </div>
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
