import { useEffect, useMemo, useState } from "react";
import {
  ArrowRight,
  BookOpen,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Loader2,
  RefreshCw,
  Search,
  Sparkles,
  X,
} from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import type { ExternalSkillDocument, ExternalSkillItem, SkillDraftProposalItem } from "@/types/neural";
import { cn } from "@/lib/utils";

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

type SourceFilter = "all" | ExternalSkillItem["source"];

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
  const [sourceFilter, setSourceFilter] = useState<SourceFilter>("all");
  const [query, setQuery] = useState("");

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
  const workspaceCount = skills.filter((s) => s.source === "workspace").length;
  const homeCount = skills.filter((s) => s.source === "user_home").length;
  const customCount = skills.filter((s) => s.source === "custom").length;

  const filteredSkills = useMemo(() => {
    const q = query.trim().toLowerCase();
    return skills
      .filter((s) => sourceFilter === "all" || s.source === sourceFilter)
      .filter((s) => {
        if (!q) return true;
        return (
          s.name.toLowerCase().includes(q) ||
          s.description.toLowerCase().includes(q) ||
          s.skill_md_path.toLowerCase().includes(q)
        );
      });
  }, [skills, sourceFilter, query]);

  const filterChips: Array<{ id: SourceFilter; label: string; count: number }> = [
    { id: "all", label: "全部技能", count: skills.length },
    { id: "workspace", label: "当前工作区", count: workspaceCount },
    { id: "user_home", label: "本机家目录", count: homeCount },
    ...(customCount > 0 ? [{ id: "custom" as const, label: "自定义目录", count: customCount }] : []),
  ];

  return (
    <section className="space-y-4">
      {/* Header Banner */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-3">
        <div className="space-y-0.5">
          <p className="text-sm font-semibold text-[var(--fg-primary)]">兼容 agentskills.io 开放技能标准</p>
          <p className="text-xs text-[var(--fg-secondary)]">
            自动扫描工作区 <code className="font-mono">.agents/skills/</code>、<code className="font-mono">.human-agent/skills/</code> 及本机 <code className="font-mono">~/.agents/skills/</code>，支持按需预览与一键导入专员。
          </p>
        </div>
        <Button
          type="button"
          size="sm"
          variant="secondary"
          disabled={loading}
          onClick={() => setRefreshTick((v) => v + 1)}
        >
          <RefreshCw className={cn("size-3.5", loading && "animate-spin")} aria-hidden="true" />
          <span>重新扫描</span>
        </Button>
      </div>

      {/* Filter & Search Strip */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-1.5">
          {filterChips.map((chip) => {
            const selected = sourceFilter === chip.id;
            return (
              <button
                key={chip.id}
                type="button"
                aria-pressed={selected}
                onClick={() => setSourceFilter(chip.id)}
                className={cn(
                  "rounded-full px-3 py-1 text-xs font-medium tabular-nums transition-colors duration-150 cursor-pointer",
                  selected
                    ? "bg-[var(--accent-inverse)] text-[var(--accent-inverse-fg)] shadow-[var(--shadow-card)]"
                    : "text-[var(--fg-secondary)] hover:bg-[var(--bg-surface)] hover:text-[var(--fg-primary)]"
                )}
              >
                {chip.label} ({chip.count})
              </button>
            );
          })}
        </div>

        <div className="relative w-full sm:w-64">
          <Search className="pointer-events-none absolute left-3 top-1/2 size-3.5 -translate-y-1/2 text-[var(--fg-muted)]" aria-hidden="true" />
          <input
            type="search"
            aria-label="搜索外部技能"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="搜索技能名称或路径..."
            className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] py-1.5 pl-8.5 pr-3 text-xs text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
          />
        </div>
      </div>

      {error && (
        <p role="alert" className="rounded-xl border border-[var(--status-danger)]/30 bg-[var(--status-danger-soft)] px-3.5 py-2.5 text-sm text-[var(--status-danger-ink)]">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="flex items-center gap-2 rounded-xl border border-[var(--status-ok)]/25 bg-[var(--status-ok-soft)] px-3.5 py-2.5 text-sm text-[var(--status-ok-ink)]">
          <CheckCircle2 className="size-4 shrink-0" aria-hidden="true" />
          {notice}
        </p>
      )}
      {loading && (
        <p role="status" className="flex items-center gap-2 text-sm text-[var(--fg-secondary)]">
          <Loader2 className="size-4 motion-safe:animate-spin text-[var(--accent-primary)]" aria-hidden="true" />
          <span>正在扫描外部技能…</span>
        </p>
      )}

      {/* Sleep-Distilled Skill Drafts */}
      {drafts.length > 0 && (
        <div className="space-y-3 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="space-y-0.5">
              <div className="flex items-center gap-2">
                <h3 className="text-sm font-semibold text-[var(--fg-primary)]">睡眠复盘技能草案</h3>
                {pendingDraftsCount > 0 && <Badge tone="warn">待审阅 {pendingDraftsCount}</Badge>}
              </div>
              <p className="text-xs text-[var(--fg-secondary)]">
                由夜间复盘从已验证多步轨迹与高频报错中提炼；需经你审阅批准后才会写入 <code className="font-mono">.human-agent/skills/</code>。
              </p>
            </div>
          </div>

          <div className="grid gap-3 md:grid-cols-2">
            {drafts.map((draft) => {
              const busy = busyId === draft.draft_id;
              const isOpen = Boolean(expandedDrafts[draft.draft_id]);
              const statusMeta = DRAFT_STATUS_LABELS[draft.status];
              return (
                <article
                  key={draft.draft_id}
                  className="flex flex-col justify-between gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 shadow-[var(--shadow-card)]"
                >
                  <div className="space-y-1.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-sm font-semibold text-[var(--fg-primary)]">{draft.name}</span>
                      <Badge tone="neutral">{draft.kind === "refine_patch" ? "防坑补丁" : "新技能草案"}</Badge>
                      <Badge tone={statusMeta.tone}>{statusMeta.label}</Badge>
                    </div>
                    <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">{draft.description}</p>
                    <p className="text-[11px] leading-relaxed text-[var(--fg-muted)]">{draft.evidence_summary}</p>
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

                  <div className="flex flex-wrap items-center gap-2 border-t border-[var(--border-subtle)] pt-2.5">
                    <Button
                      type="button"
                      size="xs"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => setExpandedDrafts((prev) => ({ ...prev, [draft.draft_id]: !isOpen }))}
                    >
                      {isOpen ? <ChevronUp className="size-3.5" aria-hidden="true" /> : <ChevronDown className="size-3.5" aria-hidden="true" />}
                      {isOpen ? "收起草案内容" : "查看草案/补丁"}
                    </Button>
                    {draft.status === "pending" && (
                      <>
                        <Button
                          type="button"
                          size="xs"
                          variant="neural"
                          disabled={busy}
                          onClick={() => void handleDraftDecision(draft, "approve")}
                        >
                          <Check className="size-3.5" aria-hidden="true" />批准落盘
                        </Button>
                        <Button
                          type="button"
                          size="xs"
                          variant="secondary"
                          disabled={busy}
                          onClick={() => void handleDraftDecision(draft, "reject")}
                        >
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

      {!loading && filteredSkills.length === 0 && (
        <div className="rounded-2xl border border-dashed border-[var(--border-strong)] bg-[var(--bg-sidebar)]/60 px-6 py-10 text-center text-sm text-[var(--fg-secondary)]">
          {skills.length === 0
            ? "当前未发现外部 SKILL.md 技能目录。可在工作区 .agents/skills/<skill-name>/SKILL.md 添加。"
            : "没有找到匹配的技能，请尝试调整筛选条件或检索关键词。"}
        </div>
      )}

      {/* 3-Column Skills Grid */}
      <div className="grid grid-cols-1 items-stretch gap-4 md:grid-cols-2 xl:grid-cols-3">
        {filteredSkills.map((skill) => {
          const doc = expanded[skill.skill_id];
          const busy = busyId === skill.skill_id;
          return (
            <article
              key={skill.skill_id}
              className="flex h-full flex-col justify-between gap-3.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)] transition-colors hover:border-[var(--border-strong)]"
            >
              <div className="space-y-2.5">
                <header className="flex items-start justify-between gap-2">
                  <div className="min-w-0 space-y-1">
                    <div className="flex items-center gap-1.5">
                      <BookOpen className="size-4 shrink-0 text-[var(--accent-primary)]" aria-hidden="true" />
                      <h3 className="truncate text-[15px] font-semibold text-[var(--fg-primary)]">{skill.name}</h3>
                    </div>
                    <p className="truncate font-mono text-[11px] text-[var(--fg-muted)]" title={skill.skill_md_path}>
                      {skill.skill_md_path}
                    </p>
                  </div>
                  <Badge tone={skill.source === "workspace" ? "ok" : "neutral"} className="shrink-0">
                    {SOURCE_LABELS[skill.source]}
                  </Badge>
                </header>

                <p className="text-[13px] leading-relaxed text-[var(--fg-secondary)]">{skill.description}</p>

                {(skill.has_references || skill.has_scripts || skill.allowed_tools.length > 0) && (
                  <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
                    {skill.has_references && (
                      <span className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2 py-0.5 text-[11px] text-[var(--fg-secondary)]">
                        含参考资料
                      </span>
                    )}
                    {skill.has_scripts && (
                      <span className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2 py-0.5 text-[11px] text-[var(--fg-secondary)]">
                        含脚本
                      </span>
                    )}
                    {skill.allowed_tools.slice(0, 2).map((tool) => (
                      <span
                        key={tool}
                        className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2 py-0.5 font-mono text-[11px] text-[var(--fg-secondary)]"
                      >
                        {tool}
                      </span>
                    ))}
                  </div>
                )}
              </div>

              {doc && (
                <div className="max-h-56 overflow-y-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3">
                  <pre className="whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-[var(--fg-primary)]">
                    {doc.body_markdown}
                  </pre>
                </div>
              )}

              <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-subtle)] pt-3">
                <Button
                  type="button"
                  size="xs"
                  variant="ghost"
                  disabled={busy}
                  onClick={() => void togglePreview(skill.skill_id)}
                >
                  {doc ? <ChevronUp className="size-3.5" aria-hidden="true" /> : <ChevronDown className="size-3.5" aria-hidden="true" />}
                  {doc ? "收起定义" : "查看定义"}
                </Button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleImport(skill)}
                  className="inline-flex items-center gap-1 text-xs font-semibold text-[var(--accent-primary)] hover:underline disabled:opacity-50 cursor-pointer"
                >
                  <Sparkles className="size-3.5" aria-hidden="true" />
                  <span>导入为专员</span>
                  <ArrowRight className="size-3.5" aria-hidden="true" />
                </button>
              </footer>
            </article>
          );
        })}
      </div>
    </section>
  );
}
