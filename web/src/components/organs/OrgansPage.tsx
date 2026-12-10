import { useEffect, useRef, useState } from "react";
import { Loader2, Lock, Plus, RefreshCw } from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import type { ManagedOrgan } from "@/types/neural";
import { OrganEditor, PROFILE_LABELS } from "./OrganEditor";
import { ImGatewayPanel } from "./ImGatewayPanel";
import { McpServersPanel } from "./McpServersPanel";
import { MemoryMarkdownPanel } from "./MemoryMarkdownPanel";
import { SchedulesPanel } from "./SchedulesPanel";
import { SkillsPanel } from "./SkillsPanel";

const GROUPS = [
  { key: "builtin", title: "内置专员" },
  { key: "active", title: "正式专员" },
  { key: "trial", title: "试用中" },
  { key: "inactive", title: "休眠与已淘汰" },
] as const;

function group(organ: ManagedOrgan): typeof GROUPS[number]["key"] {
  if (organ.origin === "builtin") return "builtin";
  if (organ.status === "dormant" || organ.status === "retired") return "inactive";
  return organ.status;
}

type Action = "pinned" | "promote" | "retire" | "revive" | "demote";

function OrganCard({
  organ,
  edit,
  perform,
  busy,
}: {
  organ: ManagedOrgan;
  edit: (button: HTMLButtonElement) => void;
  perform: (action: Action) => void;
  busy: boolean;
}) {
  const builtin = organ.origin === "builtin";
  const archived = group(organ) === "inactive";
  return (
    <article className="min-w-0 space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3.5 py-3.5">
      <div className="min-w-0 space-y-1.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <h3 className="min-w-0 break-words text-sm font-semibold text-[var(--fg-primary)]">{organ.display_name}</h3>
          {!builtin && organ.pinned && (
            <Badge><Lock className="size-3" aria-hidden="true" />已锁定</Badge>
          )}
          {archived && <Badge tone="neutral">{organ.status === "dormant" ? "休眠" : "已淘汰"}</Badge>}
          {builtin && organ.available === false && <Badge tone="warn">不可用</Badge>}
        </div>
        <p className="break-words text-xs leading-relaxed text-[var(--fg-secondary)]">{organ.core_summary}</p>
      </div>
      {!builtin && (
        <dl className="flex flex-wrap gap-x-2 gap-y-1 text-[11px] text-[var(--fg-secondary)]">
          {organ.capability_profile && <div><dt className="sr-only">能力</dt><dd>{PROFILE_LABELS[organ.capability_profile]}</dd></div>}
          <div><dt className="sr-only">来源</dt><dd>{organ.origin === "manual" ? "手动创建" : "自动生成"}</dd></div>
          <div className="flex gap-1">
            <dt>通过</dt><dd className="tabular-nums">{organ.total_passed}</dd>
            <dt>失败</dt><dd className="tabular-nums">{organ.total_failed}</dd>
          </div>
          {organ.weight !== null && (
            <div className="flex gap-1"><dt>信用</dt><dd className="tabular-nums">{Math.round(organ.weight * 100)}%</dd></div>
          )}
        </dl>
      )}
      {!builtin && (
        <div className="flex flex-wrap gap-1.5 border-t border-[var(--border-subtle)] pt-2.5">
          <Button type="button" size="xs" onClick={(event) => edit(event.currentTarget)} disabled={busy}>编辑</Button>
          <Button type="button" size="xs" variant="ghost" disabled={busy} onClick={() => perform("pinned")}>
            {organ.pinned ? "解锁" : "锁定"}
          </Button>
          {organ.status === "trial" && (
            <Button type="button" size="xs" variant="neural" disabled={busy} onClick={() => perform("promote")}>转正</Button>
          )}
          {archived ? (
            <Button type="button" size="xs" variant="neural" disabled={busy} onClick={() => perform("revive")}>复活</Button>
          ) : (
            <>
              {organ.status === "active" && (
                <Button type="button" size="xs" variant="ghost" disabled={busy} onClick={() => perform("demote")}>转为试用</Button>
              )}
              <Button type="button" size="xs" variant="ghost" className="text-[var(--status-danger)]"
                disabled={busy} onClick={() => perform("retire")}>淘汰</Button>
            </>
          )}
        </div>
      )}
    </article>
  );
}

export function OrgansPage() {
  const [tab, setTab] = useState<"organs" | "skills" | "mcp" | "schedules" | "memory" | "im">("organs");
  const [organs, setOrgans] = useState<ManagedOrgan[]>([]);
  const [editor, setEditor] = useState<ManagedOrgan | null | undefined>(undefined);
  const [pending, setPending] = useState<Set<string>>(new Set());
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const report = useNeuralStore((state) => state.latestSleepReport);
  const revision = useNeuralStore((state) => state.organRegistryRevision);
  const createButton = useRef<HTMLButtonElement>(null);
  const editorOpener = useRef<HTMLButtonElement | null>(null);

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

  return (
    <main className="@container min-h-0 min-w-0 flex-1 overflow-y-auto">
      <div className="mx-auto flex w-full max-w-[98rem] flex-col gap-5 px-4 py-5 sm:px-6 sm:py-7">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <h1 className="text-xl font-semibold tracking-tight text-[var(--fg-primary)]">专员管理</h1>
            <div role="tablist" aria-label="专员与扩展视图" className="inline-flex rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-0.5">
              {([
                { key: "organs", label: "专员列表" },
                { key: "skills", label: "外部技能 (SKILL.md)" },
                { key: "mcp", label: "MCP 工具服务" },
                { key: "schedules", label: "定时任务" },
                { key: "memory", label: "记忆文件" },
                { key: "im", label: "IM 网关" },
              ] as const).map((item) => (
                <button
                  key={item.key}
                  type="button"
                  role="tab"
                  aria-selected={tab === item.key}
                  onClick={() => setTab(item.key)}
                  className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                    tab === item.key
                      ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-xs"
                      : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                  }`}
                >
                  {item.label}
                </button>
              ))}
            </div>
          </div>
          {tab === "organs" && (
            <div className="flex items-center gap-2">
              <Button type="button" variant="secondary" size="icon" aria-label="刷新专员列表" disabled={loading || pending.size > 0}
                onClick={() => { setLoading(true); setError(""); setRefresh((value) => value + 1); }}>
                <RefreshCw className="size-3.5" aria-hidden="true" />
              </Button>
              <Button ref={createButton} type="button" variant="primary" size="md" disabled={loading}
                onClick={(event) => { editorOpener.current = event.currentTarget; setEditor(null); }}>
                <Plus className="size-4" aria-hidden="true" />新建专员
              </Button>
            </div>
          )}
        </div>

        {tab === "skills" && (
          <SkillsPanel onImported={() => { setRefresh((value) => value + 1); }} />
        )}
        {tab === "mcp" && <McpServersPanel />}
        {tab === "schedules" && <SchedulesPanel />}
        {tab === "memory" && <MemoryMarkdownPanel />}
        {tab === "im" && <ImGatewayPanel />}

        {tab === "organs" && (
          <>
            {error && <p role="alert" className="rounded-lg bg-[var(--status-danger-soft)] px-3 py-2 text-sm text-[var(--status-danger)]">{error}</p>}
            {loading && (
              <p role="status" className="flex items-center gap-2 text-sm text-[var(--fg-secondary)]">
                <Loader2 className="size-4 motion-safe:animate-spin" aria-hidden="true" />正在读取专员…
              </p>
            )}
            {(!loading || organs.length > 0) && (
              <div className="grid items-start gap-3 @[36rem]:grid-cols-2 @[68rem]:grid-cols-4">
                {GROUPS.map(({ key, title }) => {
                  const members = organs.filter((organ) => group(organ) === key);
                  return (
                    <section key={key} aria-labelledby={`organs-${key}`}
                      className="min-w-0 space-y-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3">
                      <div className="flex items-center justify-between px-0.5">
                        <h2 id={`organs-${key}`} className="text-xs font-semibold text-[var(--fg-primary)]">{title}</h2>
                        <span className="text-xs tabular-nums text-[var(--fg-secondary)]">{members.length}</span>
                      </div>
                      {members.length === 0 && <p className="px-0.5 pb-1 text-xs text-[var(--fg-secondary)]">暂无专员</p>}
                      {members.map((organ) => (
                        <OrganCard key={organ.organ_id} organ={organ} busy={pending.has(organ.organ_id)}
                          edit={(button) => { editorOpener.current = button; setEditor(organ); }} perform={(action) => void perform(organ, action)} />
                      ))}
                    </section>
                  );
                })}
              </div>
            )}
            {Boolean(report?.organ_lifecycle_changes?.length) && (
              <section className="space-y-2" aria-label="本轮夜间整理">
                <h2 className="text-sm font-semibold">本轮夜间整理</h2>
                <ul className="space-y-1 text-xs text-[var(--fg-secondary)]">
                  {report?.organ_lifecycle_changes?.map((entry, index) => <li key={`${entry}-${index}`}>{entry}</li>)}
                </ul>
              </section>
            )}
          </>
        )}
      </div>
      {editor !== undefined && (
        <OrganEditor key={editor?.organ_id ?? "new"} organ={editor}
          close={() => setEditor(undefined)}
          restoreFocus={() => {
            const target = editorOpener.current;
            if (target?.isConnected) target.focus();
            else createButton.current?.focus();
          }}
          onSave={(saved) => { update(saved); setEditor(undefined); }} />
      )}
    </main>
  );
}
