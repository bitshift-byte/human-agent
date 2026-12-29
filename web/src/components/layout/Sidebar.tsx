import { useEffect, useMemo, useState } from "react";
import { Check, Loader2, MessageCircle, Pencil, Pin, Plus, Search, Trash2, Users, X } from "lucide-react";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import { PRESENCE_DOT, usePresence } from "@/lib/presence";
import { cn, formatModelLabel, formatRelativeTime } from "@/lib/utils";
import { ActionTooltip } from "@/components/ui/primitives";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { PersonaAvatar } from "@/components/ui/PersonaAvatar";
import type { WorkspaceSession } from "@/types/neural";

interface PeerSpaceStatus {
  enabled: boolean;
  connected?: boolean;
  online_peers?: {
    peer_id: string;
    name: string;
    title: string;
    capabilities: string[];
    protocol?: "mesh" | "a2a";
    reputation?: { score: number }[];
  }[];
}

const capabilityLabels: Record<string, string> = {
  engineering: "工程",
  testing: "测试",
  research: "检索",
  report: "报告",
  data_analysis: "数据分析",
  legal: "法务资料",
};

function SidebarPeers() {
  const [space, setSpace] = useState<PeerSpaceStatus | null>(null);
  const openSettingsTab = useNeuralStore((s) => s.openSettingsTab);

  useEffect(() => {
    const lifetime = new AbortController();
    let timer: number | undefined;
    let pending = false;
    async function refresh() {
      if (pending) return;
      pending = true;
      const request = new AbortController();
      const cancel = () => request.abort();
      const deadline = window.setTimeout(cancel, 4000);
      lifetime.signal.addEventListener("abort", cancel, { once: true });
      try {
        const next = await fetchJson<PeerSpaceStatus>("/api/peers", { signal: request.signal });
        if (!lifetime.signal.aborted) {
          setSpace(next);
          if (!next.enabled && timer !== undefined) {
            window.clearInterval(timer);
            timer = undefined;
          }
        }
      } catch {
        if (!lifetime.signal.aborted) {
          setSpace((previous) => previous?.enabled ? { enabled: true, connected: false } : previous);
        }
      } finally {
        window.clearTimeout(deadline);
        lifetime.signal.removeEventListener("abort", cancel);
        pending = false;
      }
    }
    void refresh();
    timer = window.setInterval(() => void refresh(), 5000);
    return () => {
      lifetime.abort();
      if (timer !== undefined) window.clearInterval(timer);
    };
  }, []);

  if (!space?.enabled) return null;
  const peers = space.online_peers ?? [];
  return (
    <details className="group/peers rounded-xl px-2.5 py-2 transition-colors hover:bg-[var(--bg-hover)]">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-2 text-xs font-medium text-[var(--fg-secondary)] [&::-webkit-details-marker]:hidden">
        <span className="flex items-center gap-1.5">
          <Users className="size-3.5 text-[var(--fg-muted)]" aria-hidden="true" />
          <span>在线同伴</span>
          <span className="font-mono text-[10px] tabular-nums text-[var(--fg-muted)]">
            {peers.length}
          </span>
        </span>
        <button
          type="button"
          onClick={(e) => {
            e.preventDefault();
            e.stopPropagation();
            openSettingsTab("peers");
          }}
          className="text-[10px] font-medium text-[var(--accent-primary)] hover:underline cursor-pointer"
        >
          详情
        </button>
      </summary>
      {peers.length ? (
        <ul aria-label="同伴列表" className="mt-1.5 max-h-24 space-y-1 overflow-y-auto border-t border-[var(--border-subtle)] pt-1.5">
          {peers.map((peer) => {
            const detail = [peer.title, ...peer.capabilities.map((c) => capabilityLabels[c] ?? c)]
              .filter(Boolean).join(" · ");
            const topScore = peer.reputation?.[0]?.score;
            return (
              <li key={peer.peer_id} className="flex flex-col px-0.5 py-0.5 text-[11px]">
                <span className="flex items-center justify-between gap-1.5">
                  <span className="truncate text-[var(--fg-primary)]" title={peer.name}>{peer.name}</span>
                  <span className="flex shrink-0 items-center gap-1 font-mono text-[9px] text-[var(--fg-muted)]">
                    {peer.protocol === "a2a" && <span className="rounded bg-[var(--bg-elevated)] px-1 text-[var(--accent-primary)]">A2A</span>}
                    {typeof topScore === "number" && <span>{topScore}分</span>}
                  </span>
                </span>
                {detail && <span className="truncate text-[10px] text-[var(--fg-muted)]" title={detail}>{detail}</span>}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="mt-1 text-[10px] text-[var(--fg-muted)]">
          {space.connected ? "暂未发现同伴" : "协作网络未连接"}
        </p>
      )}
    </details>
  );
}

function groupSessions(sessions: WorkspaceSession[]) {
  const now = Date.now();
  const startOfToday = new Date();
  startOfToday.setHours(0, 0, 0, 0);
  const todayMs = startOfToday.getTime();
  const sevenDaysMs = todayMs - 6 * 24 * 60 * 60 * 1000;

  const pinned: WorkspaceSession[] = [];
  const today: WorkspaceSession[] = [];
  const week: WorkspaceSession[] = [];
  const earlier: WorkspaceSession[] = [];

  for (const s of sessions) {
    if (s.pinned) {
      pinned.push(s);
      continue;
    }
    const ts = Date.parse(s.updated_at) || now;
    if (ts >= todayMs) today.push(s);
    else if (ts >= sevenDaysMs) week.push(s);
    else earlier.push(s);
  }

  return [
    { key: "pinned", label: "置顶", items: pinned },
    { key: "today", label: "今天", items: today },
    { key: "week", label: "近 7 天", items: week },
    { key: "earlier", label: "更早", items: earlier },
  ].filter((g) => g.items.length > 0);
}

const ROW_ACTION =
  "grid size-6 cursor-pointer place-items-center rounded-full text-[var(--fg-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]";

function RenameForm({ session, onDone }: { session: WorkspaceSession; onDone: () => void }) {
  const [title, setTitle] = useState(session.title);
  const renameSession = useNeuralStore((s) => s.renameSession);
  return (
    <form
      onSubmit={(e) => {
        e.preventDefault();
        const next = title.trim();
        onDone();
        if (next && next !== session.title) void renameSession(session.session_id, next);
      }}
      className="flex h-9 items-center gap-0.5 rounded-xl bg-[var(--bg-elevated)] pl-3 pr-1.5 ring-2 ring-[var(--accent-primary)]/60"
    >
      <input
        type="text"
        aria-label="对话标题"
        value={title}
        onChange={(e) => setTitle(e.target.value)}
        onKeyDown={(e) => {
          if (e.key !== "Escape") return;
          e.preventDefault();
          e.stopPropagation();
          onDone();
        }}
        autoFocus
        className="min-w-0 flex-1 bg-transparent text-[13px] focus:outline-none"
      />
      <button type="submit" aria-label="保存标题" className={cn(ROW_ACTION, "text-[var(--status-ok)]")}>
        <Check className="size-3.5" />
      </button>
      <button type="button" aria-label="取消重命名" onClick={onDone} className={ROW_ACTION}>
        <X className="size-3.5" />
      </button>
    </form>
  );
}

function SessionRow({
  session,
  selected,
  running,
  onRename,
  onRequestDelete,
}: {
  session: WorkspaceSession;
  selected: boolean;
  running: boolean;
  onRename: () => void;
  onRequestDelete: () => void;
}) {
  const selectSession = useNeuralStore((s) => s.selectSession);
  const setMainSession = useNeuralStore((s) => s.setMainSession);
  const togglePinSession = useNeuralStore((s) => s.togglePinSession);
  const pinLabel = session.pinned ? "取消置顶" : "置顶对话";

  return (
    <div
      className={cn(
        "group relative flex h-9 w-full items-center rounded-xl pr-1.5 text-[13px] transition-colors duration-150",
        selected ? "bg-[var(--bg-elevated)] font-medium" : "hover:bg-[var(--bg-hover)]"
      )}
    >
      <button
        type="button"
        onClick={() => selectSession(session.session_id)}
        aria-current={selected ? "true" : undefined}
        title={session.title}
        className="flex h-full min-w-0 flex-1 cursor-pointer items-center gap-1.5 rounded-xl pl-3 text-left focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]"
      >
        {session.pinned && <Pin className="size-3 shrink-0 text-[var(--fg-muted)]" aria-label="已置顶" />}
        <span className="truncate">{session.title}</span>
      </button>

      <div className="pointer-events-none flex w-0 shrink-0 items-center overflow-hidden opacity-0 group-focus-within:pointer-events-auto group-focus-within:w-auto group-focus-within:opacity-100 group-hover:pointer-events-auto group-hover:w-auto group-hover:opacity-100 pointer-coarse:pointer-events-auto pointer-coarse:w-auto pointer-coarse:opacity-100">
        <button
          type="button"
          aria-label="设为主对话"
          title="设为主对话"
          onClick={() => setMainSession(session.session_id)}
          className={ROW_ACTION}
        >
          <MessageCircle className="size-3.5" />
        </button>
        <button
          type="button"
          aria-label={pinLabel}
          title={pinLabel}
          onClick={() => void togglePinSession(session.session_id, !session.pinned)}
          className={ROW_ACTION}
        >
          <Pin className={cn("size-3.5", session.pinned && "fill-current")} />
        </button>
        <button type="button" aria-label="重命名对话" title="重命名对话" onClick={onRename} className={ROW_ACTION}>
          <Pencil className="size-3.5" />
        </button>
        <button
          type="button"
          aria-label="删除对话"
          title="删除对话"
          onClick={onRequestDelete}
          className={cn(ROW_ACTION, "hover:bg-[var(--status-danger-soft)] hover:text-[var(--status-danger)]")}
        >
          <Trash2 className="size-3.5" />
        </button>
      </div>

      {session.pending_approvals > 0 ? (
        <span
          role="img"
          aria-label={`${session.pending_approvals} 项待确认`}
          title={`${session.pending_approvals} 项待确认`}
          className="mx-1.5 size-2 shrink-0 rounded-full bg-[var(--status-danger)]"
        />
      ) : running ? (
        <Loader2 className="mx-1.5 size-3.5 shrink-0 animate-spin text-[var(--accent-primary)]" aria-label="任务进行中" />
      ) : (
        <span className="shrink-0 px-1.5 text-[11px] font-normal tabular-nums text-[var(--fg-muted)] group-focus-within:hidden group-hover:hidden pointer-coarse:hidden">
          {formatRelativeTime(session.updated_at).replace("刚刚", "现在")}
        </span>
      )}
    </div>
  );
}

export function Sidebar() {
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<WorkspaceSession | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [sessionFilter, setSessionFilter] = useState("");
  const [remoteMatches, setRemoteMatches] = useState<Set<string> | null>(null);

  const registeredOrgans = useNeuralStore((s) => s.registeredOrgans);
  const llmProvider = useNeuralStore((s) => s.llmProvider);
  const sessions = useNeuralStore((s) => s.sessions);
  const activeSessionId = useNeuralStore((s) => s.activeSessionId);
  const mainSessionId = useNeuralStore((s) => s.mainSessionId);
  const selectSession = useNeuralStore((s) => s.selectSession);
  const deleteSession = useNeuralStore((s) => s.deleteSession);
  const startNewSession = useNeuralStore((s) => s.startNewSession);
  const creatingSession = useNeuralStore((s) => s.creatingSession);
  const presence = usePresence();

  const readyOrgansCount = registeredOrgans.filter((o) => o.available !== false).length;
  const modelInfo = formatModelLabel(llmProvider);
  const mainSession = sessions.find((s) => s.session_id === mainSessionId);
  const mainSelected = Boolean(mainSession) && activeSessionId === mainSessionId;
  const query = sessionFilter.trim().toLowerCase();

  useEffect(() => {
    const trimmed = sessionFilter.trim();
    if (!trimmed) {
      setRemoteMatches(null);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void fetchJson<{ results: { session_id: string }[] }>(
        `/api/sessions/search?q=${encodeURIComponent(trimmed)}&limit=30`,
        { signal: controller.signal }
      )
        .then((res) => {
          if (!controller.signal.aborted) {
            setRemoteMatches(new Set((res.results ?? []).map((item) => item.session_id)));
          }
        })
        .catch(() => {
          if (!controller.signal.aborted) setRemoteMatches(null);
        });
    }, 220);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [sessionFilter]);

  const runningSessionIds = useMemo(() => {
    const ids = new Set<string>();
    if (presence.runningTasks.length > 0 && activeSessionId) ids.add(activeSessionId);
    return ids;
  }, [presence.runningTasks.length, activeSessionId]);

  const matchesFilter = (session: WorkspaceSession) =>
    !query ||
    session.title.toLowerCase().includes(query) ||
    Boolean(remoteMatches?.has(session.session_id));

  const sideChats = useMemo(
    () => sessions.filter((s) => s.session_id !== mainSessionId),
    [sessions, mainSessionId]
  );
  const groupedSessions = useMemo(
    () => groupSessions(query ? sideChats.filter(matchesFilter) : sideChats),
    [sideChats, query, remoteMatches]
  );
  const showMain = mainSession && matchesFilter(mainSession);

  return (
    <aside
      aria-label="对话列表"
      className="flex h-full w-[280px] shrink-0 flex-col border-r border-[var(--border-subtle)] bg-[var(--bg-app)] select-none"
    >
      <div className="flex h-15 shrink-0 items-center gap-2 px-3">
        <label className="flex h-9 min-w-0 flex-1 items-center gap-2 rounded-full bg-[var(--bg-elevated)] pl-3 pr-2 focus-within:ring-2 focus-within:ring-[var(--accent-primary)]/50">
          <Search className="size-4 shrink-0 text-[var(--fg-secondary)]" aria-hidden="true" />
          <input
            type="search"
            value={sessionFilter}
            onChange={(e) => setSessionFilter(e.target.value)}
            placeholder="筛选对话"
            aria-label="筛选历史对话"
            className="min-w-0 flex-1 bg-transparent text-[13px] placeholder:text-[var(--fg-secondary)] focus:outline-none"
          />
          {sessionFilter && (
            <button
              type="button"
              aria-label="清空筛选"
              onClick={() => setSessionFilter("")}
              className="grid size-5 shrink-0 cursor-pointer place-items-center rounded-full text-[var(--fg-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)]"
            >
              <X className="size-3" />
            </button>
          )}
        </label>
        <ActionTooltip label="新建旁聊" shortcut="⌘⇧N">
          <button
            type="button"
            aria-label="新建旁聊"
            disabled={creatingSession}
            onClick={() => void startNewSession()}
            className="grid size-9 shrink-0 cursor-pointer place-items-center rounded-full bg-[var(--bg-elevated)] transition hover:brightness-95 focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)] disabled:opacity-50 dark:hover:brightness-125"
          >
            {creatingSession ? <Loader2 className="size-4 animate-spin" /> : <Plus className="size-[18px]" />}
          </button>
        </ActionTooltip>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 pb-3">
        {showMain && (
          <button
            type="button"
            onClick={() => selectSession(mainSession.session_id)}
            aria-current={mainSelected ? "true" : undefined}
            title={mainSession.title}
            className={cn(
              "flex w-full cursor-pointer items-center gap-3 rounded-2xl p-2 text-left transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]",
              mainSelected ? "bg-[var(--bg-elevated)]" : "hover:bg-[var(--bg-hover)]"
            )}
          >
            <PersonaAvatar size={40} state={mainSelected ? presence.logo : "idle"} busy={mainSelected && presence.busy} />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-sm font-medium leading-5">主对话</span>
              <span className="flex items-center gap-1.5 text-xs leading-4 text-[var(--fg-secondary)]">
                {mainSelected && (
                  <span className={cn("size-1.5 shrink-0 rounded-full", PRESENCE_DOT[presence.tone])} aria-hidden="true" />
                )}
                <span className="truncate">{mainSelected ? presence.text : mainSession.title}</span>
              </span>
            </span>
            {!mainSelected && mainSession.pending_approvals > 0 && (
              <span
                role="img"
                aria-label={`${mainSession.pending_approvals} 项待确认`}
                className="mr-1.5 size-2 shrink-0 rounded-full bg-[var(--status-danger)]"
              />
            )}
          </button>
        )}

        {groupedSessions.map((group) => (
          <section key={group.key} aria-label={`旁聊 · ${group.label}`} className="space-y-px">
            <h2 className="flex h-9 items-end px-3 pb-1.5 text-xs font-medium text-[var(--fg-muted)]">{group.label}</h2>
            {group.items.map((session) =>
              editingSessionId === session.session_id ? (
                <RenameForm key={session.session_id} session={session} onDone={() => setEditingSessionId(null)} />
              ) : (
                <SessionRow
                  key={session.session_id}
                  session={session}
                  selected={activeSessionId === session.session_id}
                  running={runningSessionIds.has(session.session_id)}
                  onRename={() => setEditingSessionId(session.session_id)}
                  onRequestDelete={() => setDeleteTarget(session)}
                />
              )
            )}
          </section>
        ))}

        {!showMain && groupedSessions.length === 0 ? (
          <p className="px-3 py-4 text-[13px] text-[var(--fg-muted)]">{query ? "没有匹配的对话" : "还没有对话记录"}</p>
        ) : !query && groupedSessions.length === 0 ? (
          <p className="px-3 py-4 text-[13px] leading-relaxed text-[var(--fg-muted)]">
            想单独聊一件事，可以新建旁聊，不会打断主对话。
          </p>
        ) : null}
      </div>

      <div className="shrink-0 px-3 pb-3">
        <SidebarPeers />
        <p className="flex items-center justify-between gap-2 px-2.5 pt-1.5 text-[11px] text-[var(--fg-muted)]">
          <span className="truncate" title={modelInfo.detail}>{modelInfo.short}</span>
          <span className="shrink-0 tabular-nums">{readyOrgansCount} 位专员</span>
        </p>
      </div>

      <ConfirmDialog
        open={deleteTarget !== null}
        onOpenChange={(open) => { if (!open) setDeleteTarget(null); }}
        title={`删除对话「${deleteTarget?.title ?? ""}」？`}
        description="将移除这段对话及其关联的对话记忆。\n已单独保存的偏好、文件和运行日志会保留，此操作无法撤销。"
        confirmLabel="删除对话"
        tone="danger"
        busy={deleting}
        onConfirm={async () => {
          if (!deleteTarget) return;
          setDeleting(true);
          try {
            await deleteSession(deleteTarget.session_id);
            setDeleteTarget(null);
          } finally {
            setDeleting(false);
          }
        }}
      />
    </aside>
  );
}
