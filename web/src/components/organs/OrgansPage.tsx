import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowRight,
  Bot,
  Code2,
  Cpu,
  FolderSearch,
  GitBranch,
  Lock,
  Plus,
  RefreshCw,
  Terminal,
} from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { BrandLogo } from "@/components/ui/BrandLogo";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import type { ManagedOrgan } from "@/types/neural";
import { OrganEditor, PROFILE_LABELS } from "./OrganEditor";
import { cn } from "@/lib/utils";

type LifecycleFilter = "all" | "builtin" | "active" | "trial" | "inactive";

function group(organ: ManagedOrgan): Exclude<LifecycleFilter, "all"> {
  if (organ.origin === "builtin") return "builtin";
  if (organ.status === "dormant" || organ.status === "retired") return "inactive";
  return organ.status;
}

type Action = "pinned" | "promote" | "retire" | "revive" | "demote";

function getOrganIcon(organ: ManagedOrgan) {
  const id = organ.organ_id.toLowerCase();
  if (id.includes("search") || id.includes("research")) return FolderSearch;
  if (id.includes("claude") || id.includes("codex") || id.includes("opencode")) return Terminal;
  if (id.includes("code") || organ.capability_profile === "engineering_sandbox") return Code2;
  if (organ.capability_profile === "cli_delegate") return GitBranch;
  return Bot;
}

function OrganCard({
  organ,
  running,
  edit,
  perform,
  busy,
}: {
  organ: ManagedOrgan;
  running: boolean;
  edit: (button: HTMLButtonElement) => void;
  perform: (action: Action) => void;
  busy: boolean;
}) {
  const builtin = organ.origin === "builtin";
  const bucket = group(organ);
  const archived = bucket === "inactive";
  const Icon = getOrganIcon(organ);
  const isAvailable = organ.available !== false;

  return (
    <article
      className={cn(
        "flex h-full min-w-0 flex-col justify-between gap-4 rounded-2xl border p-5 transition-all duration-150",
        archived
          ? "border-[var(--border-subtle)] bg-[var(--bg-sidebar)] opacity-85"
          : "border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)] hover:-translate-y-0.5 hover:border-[var(--accent-primary)]/40 hover:shadow-[var(--shadow-dock)]"
      )}
    >
      <div className="min-w-0 space-y-2.5">
        <header className="flex items-start justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2.5">
            <span
              className={cn(
                "flex size-9 shrink-0 items-center justify-center rounded-lg border",
                organ.organ_id === "code_hands"
                  ? "border-[var(--accent-primary-container)]/40 bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)]"
                  : organ.organ_id === "search_eyes"
                  ? "border-[var(--border-subtle)] bg-[var(--bg-sidebar)] text-[var(--accent-tertiary)]"
                  : "border-[var(--border-subtle)] bg-[var(--bg-sidebar)] text-[var(--accent-primary)]"
              )}
            >
              <Icon className="size-4.5" aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <h3 className="min-w-0 break-words text-[15px] font-semibold leading-snug text-[var(--fg-primary)]">
                {organ.display_name}
              </h3>
              {!builtin && (
                <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-[var(--fg-muted)]">
                  <span>{organ.origin === "manual" ? "手动创建" : "自动生成"}</span>
                  {organ.capability_profile && (
                    <span>· {PROFILE_LABELS[organ.capability_profile]}</span>
                  )}
                </div>
              )}
            </div>
          </div>

          <div className="flex shrink-0 flex-wrap items-center gap-1">
            {!builtin && organ.pinned && (
              <Badge tone="neutral">
                <Lock className="size-3" aria-hidden="true" />
                已锁定
              </Badge>
            )}
            {running && <Badge tone="neural">执行中</Badge>}
            {builtin ? (
              isAvailable ? (
                <Badge tone="ok">就绪</Badge>
              ) : (
                <Badge tone="warn">不可用</Badge>
              )
            ) : bucket === "active" ? (
              <Badge tone="ok">正式专员</Badge>
            ) : bucket === "trial" ? (
              <Badge tone="warn">试用中</Badge>
            ) : (
              <Badge tone="neutral">{organ.status === "dormant" ? "休眠" : "已淘汰"}</Badge>
            )}
          </div>
        </header>

        <p className="break-words text-[13px] leading-relaxed text-[var(--fg-secondary)]">
          {organ.core_summary}
        </p>

        {!builtin && organ.trigger_cues.length > 0 && (
          <div className="flex flex-wrap gap-1 pt-0.5">
            {organ.trigger_cues.slice(0, 4).map((cue) => (
              <span
                key={cue}
                className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2 py-0.5 font-mono text-[11px] text-[var(--fg-secondary)]"
              >
                {cue}
              </span>
            ))}
            {organ.trigger_cues.length > 4 && (
              <span className="px-1 py-0.5 font-mono text-[11px] text-[var(--fg-muted)]">
                +{organ.trigger_cues.length - 4}
              </span>
            )}
          </div>
        )}
      </div>

      <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-subtle)] pt-3">
        {builtin ? (
          <>
            <span className="font-mono text-xs tabular-nums text-[var(--fg-muted)]">
              {organ.capability_profile ? PROFILE_LABELS[organ.capability_profile] : "系统原生器官"}
            </span>
            <span className="inline-flex items-center gap-1 text-xs font-medium text-[var(--fg-secondary)]">
              <Cpu className="size-3.5 text-[var(--status-ok)]" aria-hidden="true" />
              <span>核心内置</span>
            </span>
          </>
        ) : (
          <>
            <div className="flex items-center gap-2 font-mono text-xs tabular-nums text-[var(--fg-secondary)]">
              <span>通过 {organ.total_passed}</span>
              <span className="text-[var(--fg-muted)]">·</span>
              <span>失败 {organ.total_failed}</span>
              {organ.weight !== null && (
                <>
                  <span className="text-[var(--fg-muted)]">·</span>
                  <span className="text-[var(--accent-primary)]">{Math.round(organ.weight * 100)}%</span>
                </>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <Button type="button" size="xs" variant="secondary" onClick={(event) => edit(event.currentTarget)} disabled={busy}>
                编辑
              </Button>
              <Button type="button" size="xs" variant="ghost" disabled={busy} onClick={() => perform("pinned")}>
                {organ.pinned ? "解锁" : "锁定"}
              </Button>
              {organ.status === "trial" && (
                <Button type="button" size="xs" variant="neural" disabled={busy} onClick={() => perform("promote")}>
                  转正
                </Button>
              )}
              {archived ? (
                <Button type="button" size="xs" variant="neural" disabled={busy} onClick={() => perform("revive")}>
                  复活
                </Button>
              ) : (
                <>
                  {organ.status === "active" && (
                    <Button type="button" size="xs" variant="ghost" disabled={busy} onClick={() => perform("demote")}>
                      转为试用
                    </Button>
                  )}
                  <Button
                    type="button"
                    size="xs"
                    variant="ghost"
                    className="text-[var(--status-danger)] hover:bg-[var(--status-danger-soft)]"
                    disabled={busy}
                    onClick={() => perform("retire")}
                  >
                    淘汰
                  </Button>
                </>
              )}
            </div>
          </>
        )}
      </footer>
    </article>
  );
}

export function OrgansManagementPanel() {
  const [lifecycleFilter, setLifecycleFilter] = useState<LifecycleFilter>("all");
  const [organs, setOrgans] = useState<ManagedOrgan[]>([]);
  const [editor, setEditor] = useState<ManagedOrgan | null | undefined>(undefined);
  const [pending, setPending] = useState<Set<string>>(new Set());
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const report = useNeuralStore((state) => state.latestSleepReport);
  const revision = useNeuralStore((state) => state.organRegistryRevision);
  const tasksById = useNeuralStore((state) => state.tasksById);
  const createButton = useRef<HTMLButtonElement>(null);
  const editorOpener = useRef<HTMLButtonElement | null>(null);

  const runningOrganIds = useMemo(
    () => new Set(Object.values(tasksById).filter((t) => t.status === "running").map((t) => t.organ_id)),
    [tasksById]
  );

  useEffect(() => {
    const controller = new AbortController();
    fetchJson<{ organs: ManagedOrgan[] }>("/api/organs", { signal: controller.signal })
      .then((result) => { if (!controller.signal.aborted) setOrgans(result.organs); })
      .catch((err: Error) => { if (!controller.signal.aborted) setError(err.message); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [refresh, revision]);

  function update(updated: ManagedOrgan) {
    setOrgans((previous) => {
      if (!previous.some((item) => item.organ_id === updated.organ_id)) return [...previous, updated];
      return previous.map((item) => item.organ_id === updated.organ_id ? updated : item);
    });
  }

  async function perform(organ: ManagedOrgan, action: Action) {
    const organId = organ.organ_id;
    if (pending.has(organId)) return;
    setPending((previous) => new Set(previous).add(organId));
    setError("");
    const endpoint = `/api/organs/${encodeURIComponent(organId)}`;
    try {
      const updated = await fetchJson<ManagedOrgan>(action === "pinned" ? endpoint : `${endpoint}/lifecycle`, {
        method: action === "pinned" ? "PATCH" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(action === "pinned" ? { pinned: !organ.pinned } : { action }),
      });
      update(updated);
    } catch (err) {
      setError(err instanceof Error ? err.message : "专员操作失败。");
    } finally {
      setPending((previous) => new Set([...previous].filter((id) => id !== organId)));
    }
  }

  const counts = useMemo(() => {
    const map = { builtin: 0, active: 0, trial: 0, inactive: 0 };
    for (const o of organs) {
      map[group(o)] += 1;
    }
    return map;
  }, [organs]);

  const customOrgans = useMemo(() => organs.filter((o) => o.origin !== "builtin"), [organs]);
  const builtinOrgans = useMemo(() => organs.filter((o) => o.origin === "builtin"), [organs]);
  const readyBuiltinCount = builtinOrgans.filter((o) => o.available !== false).length;

  const visibleOrgans = useMemo(() => {
    if (lifecycleFilter === "all") return organs;
    return organs.filter((o) => group(o) === lifecycleFilter);
  }, [organs, lifecycleFilter]);

  const readyTotalCount = useMemo(
    () => organs.filter((o) => group(o) !== "inactive" && o.available !== false).length,
    [organs]
  );

  const filterOptions: Array<{ key: LifecycleFilter; label: string; count: number }> = [
    { key: "all", label: "全部专员", count: organs.length },
    { key: "builtin", label: "内置核心", count: counts.builtin },
    { key: "active", label: "正式专员", count: counts.active },
    { key: "trial", label: "试用中", count: counts.trial },
    { key: "inactive", label: "休眠与已淘汰", count: counts.inactive },
  ];

  return (
    <section aria-label="专员管理与生命周期" className="space-y-4">
      {error && (
        <p role="alert" className="rounded-xl border border-[var(--status-danger)]/30 bg-[var(--status-danger-soft)] px-3.5 py-2.5 text-sm text-[var(--status-danger-ink)]">
          {error}
        </p>
      )}

      {/* Lifecycle Filter Strip + Actions */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-3 shadow-[var(--shadow-card)]">
        <div className="flex flex-wrap items-center gap-1.5">
          {filterOptions.map((opt) => {
            const selected = lifecycleFilter === opt.key;
            return (
              <button
                key={opt.key}
                type="button"
                aria-pressed={selected}
                onClick={() => setLifecycleFilter(opt.key)}
                className={cn(
                  "rounded-full px-3 py-1 text-xs font-medium tabular-nums transition-colors duration-150 cursor-pointer",
                  selected
                    ? "bg-[var(--accent-inverse)] text-[var(--accent-inverse-fg)] shadow-[var(--shadow-card)]"
                    : "border border-transparent text-[var(--fg-secondary)] hover:bg-[var(--bg-sidebar)] hover:text-[var(--fg-primary)]"
                )}
              >
                {opt.label} ({opt.count})
              </button>
            );
          })}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span className="font-mono text-xs tabular-nums text-[var(--fg-secondary)]">
            {readyTotalCount}/{organs.length} 就绪 · {readyBuiltinCount}/{builtinOrgans.length} 内置核心
          </span>
          <Button
            type="button"
            variant="secondary"
            size="icon"
            aria-label="刷新专员列表"
            disabled={loading || pending.size > 0}
            onClick={() => { setLoading(true); setError(""); setRefresh((value) => value + 1); }}
          >
            <RefreshCw className="size-4" aria-hidden="true" />
          </Button>
          <Button
            ref={createButton}
            type="button"
            variant="primary"
            size="sm"
            disabled={loading}
            onClick={(event) => { editorOpener.current = event.currentTarget; setEditor(null); }}
          >
            <Plus className="size-4" aria-hidden="true" />
            <span>新建专员</span>
          </Button>
        </div>
      </div>

      {loading && (
        <p role="status" className="flex items-center gap-2.5 text-sm text-[var(--fg-secondary)]">
          <BrandLogo state="thinking" size={20} />
          <span>正在读取专员…</span>
        </p>
      )}

      {(!loading || organs.length > 0) && (
        <>
          {visibleOrgans.length > 0 ? (
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="font-serif text-[19px] font-medium tracking-[-0.01em] text-[var(--fg-primary)] tabular-nums">
                  {filterOptions.find((f) => f.key === lifecycleFilter)?.label} ({visibleOrgans.length})
                </h3>
                <span className="text-xs text-[var(--fg-secondary)]">
                  {lifecycleFilter === "builtin" || lifecycleFilter === "all"
                    ? "系统原生集成的 ReAct 执行器官与自定义专员"
                    : "点击编辑可调整触发词与 SKILL.md 操作手册"}
                </span>
              </div>

              <div className="grid grid-cols-1 items-stretch gap-4 md:grid-cols-2">
                {visibleOrgans.map((organ) => (
                  <OrganCard
                    key={organ.organ_id}
                    organ={organ}
                    running={runningOrganIds.has(organ.organ_id)}
                    busy={pending.has(organ.organ_id)}
                    edit={(button) => { editorOpener.current = button; setEditor(organ); }}
                    perform={(action) => void perform(organ, action)}
                  />
                ))}
              </div>
            </div>
          ) : (
            <div className="rounded-2xl border border-dashed border-[var(--border-subtle)] bg-[var(--bg-sidebar)]/60 p-8 text-center text-sm text-[var(--fg-secondary)]">
              当前分类下暂无专员。
            </div>
          )}

          {customOrgans.length === 0 && !loading && (
            <div
              aria-label="自定义专员生命周期"
              className="flex flex-col items-start justify-between gap-4 rounded-2xl border border-dashed border-[var(--border-strong)] bg-[var(--bg-sidebar)] p-6 sm:flex-row sm:items-center"
            >
              <div className="flex max-w-xl items-start gap-3.5">
                <span className="flex size-10 shrink-0 items-center justify-center rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--accent-primary)] shadow-[var(--shadow-card)]">
                  <Bot className="size-5" aria-hidden="true" />
                </span>
                <div className="space-y-1">
                  <h3 className="text-[15px] font-semibold text-[var(--fg-primary)]">
                    尚未创建自定义专员
                  </h3>
                  <p className="text-[13px] leading-relaxed text-[var(--fg-secondary)]">
                    新建的自定义专员将从「试用中」开始累积客观验收，通过后自动晋升为「正式专员」；长期未触发的专员会自动进入「休眠与已淘汰」。
                  </p>
                </div>
              </div>

              <Button
                type="button"
                variant="secondary"
                size="md"
                onClick={(event) => { editorOpener.current = event.currentTarget; setEditor(null); }}
                className="shrink-0"
              >
                <Plus className="size-4 text-[var(--accent-primary)]" aria-hidden="true" />
                <span>创建第一个自定义专员</span>
                <ArrowRight className="size-3.5 text-[var(--fg-muted)]" aria-hidden="true" />
              </Button>
            </div>
          )}
        </>
      )}

      {Boolean(report?.organ_lifecycle_changes?.length) && (
        <div className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-4" aria-label="本轮夜间整理">
          <h3 className="text-sm font-semibold text-[var(--fg-primary)]">本轮夜间整理</h3>
          <ul className="space-y-1 text-xs text-[var(--fg-secondary)]">
            {report?.organ_lifecycle_changes?.map((entry, index) => <li key={`${entry}-${index}`}>{entry}</li>)}
          </ul>
        </div>
      )}

      {editor !== undefined && (
        <OrganEditor
          key={editor?.organ_id ?? "new"}
          organ={editor}
          close={() => setEditor(undefined)}
          restoreFocus={() => {
            const target = editorOpener.current;
            if (target?.isConnected) target.focus();
            else createButton.current?.focus();
          }}
          onSave={(saved) => { update(saved); setEditor(undefined); }}
        />
      )}
    </section>
  );
}
