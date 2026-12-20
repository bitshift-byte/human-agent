import { useEffect, useMemo, useState } from "react";
import { motion } from "motion/react";
import {
  Bot,
  Check,
  Loader2,
  MessageSquare,
  Network,
  Pencil,
  Pin,
  Plus,
  Search,
  Settings,
  Trash2,
  Users,
  X,
} from "lucide-react";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import { cn, formatModelLabel, formatRelativeTime } from "@/lib/utils";
import { BrandLogo, type BrandLogoState } from "@/components/ui/BrandLogo";
import { Kbd } from "@/components/ui/primitives";
import type { WorkspaceSession } from "@/types/neural";

interface PeerSpaceStatus {
  enabled: boolean;
  connected?: boolean;
  online_peers?: { peer_id: string; name: string; title: string; capabilities: string[] }[];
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
        if (!lifetime.signal.aborted) setSpace(next);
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
    const timer = window.setInterval(() => void refresh(), 5000);
    return () => {
      lifetime.abort();
      window.clearInterval(timer);
    };
  }, []);

  if (!space?.enabled) return null;
  const peers = space.online_peers ?? [];
  return (
    <details className="group/peers mb-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)]/70 px-2.5 py-2">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-2 text-[11px] font-medium text-[var(--fg-secondary)] [&::-webkit-details-marker]:hidden">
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
            const detail = [peer.title, ...peer.capabilities.map((c) => capabilityLabels[c])]
              .filter(Boolean).join(" · ");
            return (
              <li key={peer.peer_id} className="flex flex-col px-0.5 py-0.5 text-[11px]">
                <span className="truncate text-[var(--fg-primary)]" title={peer.name}>{peer.name}</span>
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

export function Sidebar() {
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null);
  const [editingTitle, setEditingTitle] = useState("");
  const [sessionFilter, setSessionFilter] = useState("");

  const activePage = useNeuralStore((s) => s.activePage);
  const settingsTab = useNeuralStore((s) => s.settingsTab);
  const setActivePage = useNeuralStore((s) => s.setActivePage);
  const openSettingsTab = useNeuralStore((s) => s.openSettingsTab);
  const neuronsCount = useNeuralStore((s) => s.neurons.length);
  const registeredOrgans = useNeuralStore((s) => s.registeredOrgans);
  const llmProvider = useNeuralStore((s) => s.llmProvider);
  const sessions = useNeuralStore((s) => s.sessions);
  const activeSessionId = useNeuralStore((s) => s.activeSessionId);
  const selectSession = useNeuralStore((s) => s.selectSession);
  const startNewSession = useNeuralStore((s) => s.startNewSession);
  const renameSession = useNeuralStore((s) => s.renameSession);
  const togglePinSession = useNeuralStore((s) => s.togglePinSession);
  const deleteSession = useNeuralStore((s) => s.deleteSession);
  const creatingSession = useNeuralStore((s) => s.creatingSession);

  const tasksById = useNeuralStore((s) => s.tasksById);
  const heldApprovals = useNeuralStore((s) => s.heldApprovals);
  const turns = useNeuralStore((s) => s.turns);
  const sessionReady = useNeuralStore((s) => s.sessionReady);
  const loadingHistory = useNeuralStore((s) => s.loadingHistory);
  const isSleeping = useNeuralStore((s) => s.isSleeping);
  const connectionState = useNeuralStore((s) => s.connectionState);

  const runningTasks = Object.values(tasksById).filter((t) => t.status === "running");
  const isReplying = turns.some((t) =>
    Boolean(t.pending && (t.streamingText || t.replyPreviewText) && !t.replyText)
  );
  const isLoadingOrThinking =
    !sessionReady ||
    loadingHistory ||
    creatingSession ||
    isSleeping ||
    connectionState === "connecting" ||
    connectionState === "reconnecting" ||
    runningTasks.length > 0 ||
    turns.some((t) => Boolean(t.pending && !t.streamingText && !t.replyText));
  const brandLogoState: BrandLogoState = isReplying
    ? "replying"
    : isLoadingOrThinking
    ? "thinking"
    : "idle";

  const readyOrgansCount = registeredOrgans.filter((o) => o.available !== false).length;
  const modelInfo = formatModelLabel(llmProvider);

  const isAgentsNav = activePage === "settings" && settingsTab === "agents";
  const isSettingsNav = activePage === "settings" && settingsTab !== "agents";

  const filteredSessions = useMemo(() => {
    const q = sessionFilter.trim().toLowerCase();
    if (!q) return sessions;
    return sessions.filter((s) => s.title.toLowerCase().includes(q));
  }, [sessions, sessionFilter]);

  const groupedSessions = useMemo(() => groupSessions(filteredSessions), [filteredSessions]);

  const connDot =
    connectionState === "connected"
      ? "bg-[var(--status-ok)]"
      : connectionState === "connecting" || connectionState === "reconnecting"
      ? "bg-[var(--status-warn)] motion-safe:animate-pulse"
      : "bg-[var(--status-danger)]";

  const connLabel =
    connectionState === "connected"
      ? "已连接"
      : connectionState === "connecting"
      ? "连接中"
      : connectionState === "reconnecting"
      ? "重连中"
      : "离线";

  return (
    <aside className="flex h-full w-64 shrink-0 flex-col justify-between border-r border-[var(--border-subtle)] bg-[var(--bg-sidebar)] select-none">
      <div className="flex min-h-0 flex-1 flex-col p-3">
        {/* Brand Header */}
        <div className="flex items-center justify-between px-1.5 pb-3 pt-0.5">
          <button
            type="button"
            onClick={() => setActivePage("chat")}
            className="flex items-center gap-2.5 text-left cursor-pointer"
          >
            <BrandLogo state={brandLogoState} size={26} label="Human Agent" />
            <div className="leading-none">
              <span className="text-[15px] font-semibold tracking-[-0.02em] text-[var(--fg-primary)]">
                Human Agent
              </span>
            </div>
          </button>
          <span
            className="inline-flex items-center gap-1 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-0.5 text-[10px] font-medium text-[var(--fg-muted)]"
            title={`实时连接状态：${connLabel}`}
          >
            <span className={cn("h-1.5 w-1.5 rounded-full", connDot)} aria-hidden="true" />
            <span>{connLabel}</span>
          </span>
        </div>

        {/* Prominent New Chat CTA */}
        <button
          type="button"
          disabled={creatingSession}
          onClick={() => void startNewSession()}
          className="mb-3 flex h-9 w-full items-center justify-between rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 text-[13px] font-medium text-[var(--fg-primary)] shadow-[var(--shadow-card)] transition-all duration-150 hover:border-[var(--accent-primary)]/45 hover:bg-[var(--bg-hover)]/50 active:scale-[0.985] disabled:opacity-50 cursor-pointer"
        >
          <span className="flex items-center gap-2">
            {creatingSession ? (
              <Loader2 className="size-4 animate-spin text-[var(--accent-primary)]" strokeWidth={1.85} />
            ) : (
              <Plus className="size-4 text-[var(--accent-primary)]" strokeWidth={2} />
            )}
            <span>新建对话</span>
          </span>
          <Kbd>⌘⇧N</Kbd>
        </button>

        {/* Primary Navigation with spring layoutId indicator */}
        <nav aria-label="主导航" className="space-y-0.5 pb-3">
          {[
            {
              id: "chat",
              label: "对话工作台",
              Icon: MessageSquare,
              active: activePage === "chat",
              onClick: () => setActivePage("chat"),
              trailing: heldApprovals.length > 0 ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-[var(--status-danger-soft)] px-1.5 py-0.5 font-mono text-[10px] font-semibold tabular-nums text-[var(--status-danger-ink)]">
                  <span className="h-1.5 w-1.5 rounded-full bg-[var(--status-danger)] motion-safe:animate-pulse" />
                  {heldApprovals.length}
                </span>
              ) : runningTasks.length > 0 ? (
                <span className="inline-flex items-center gap-1 rounded-full bg-[var(--accent-neural-soft)] px-1.5 py-0.5 font-mono text-[10px] font-semibold tabular-nums text-[var(--accent-neural-ink)]">
                  <span className="h-1.5 w-1.5 rounded-full bg-[var(--accent-primary)] motion-safe:animate-pulse" />
                  {runningTasks.length}
                </span>
              ) : (
                <Kbd>⌘1</Kbd>
              ),
            },
            {
              id: "neurons",
              label: "记忆与图谱",
              Icon: Network,
              active: activePage === "neurons",
              onClick: () => setActivePage("neurons"),
              trailing: neuronsCount > 0 ? (
                <span className="font-mono text-[11px] tabular-nums text-[var(--fg-muted)]">
                  {neuronsCount}
                </span>
              ) : (
                <Kbd>⌘2</Kbd>
              ),
            },
            {
              id: "agents",
              label: "专员与能力",
              Icon: Bot,
              active: isAgentsNav,
              onClick: () => openSettingsTab("agents"),
              trailing: (
                <span className="font-mono text-[11px] tabular-nums text-[var(--fg-muted)]">
                  {registeredOrgans.length > 0
                    ? `${readyOrgansCount}/${registeredOrgans.length}`
                    : "⌘3"}
                </span>
              ),
            },
          ].map(({ id, label, Icon, active, onClick, trailing }) => (
            <button
              key={id}
              type="button"
              onClick={onClick}
              aria-current={active ? "page" : undefined}
              className={cn(
                "relative flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-[13px] font-medium transition-colors duration-150 cursor-pointer",
                active
                  ? "text-[var(--fg-primary)]"
                  : "text-[var(--fg-secondary)] hover:bg-[var(--bg-elevated)]/70 hover:text-[var(--fg-primary)]"
              )}
            >
              {active && (
                <motion.span
                  layoutId="sidebar-active-nav"
                  transition={{ type: "spring", stiffness: 460, damping: 36 }}
                  aria-hidden="true"
                  className="absolute inset-0 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
                />
              )}
              <span className="relative z-10 flex items-center gap-2.5">
                <Icon
                  className={cn("h-4 w-4", active && "text-[var(--accent-primary)]")}
                  strokeWidth={1.8}
                />
                <span>{label}</span>
              </span>
              <span className="relative z-10">{trailing}</span>
            </button>
          ))}
        </nav>

        {/* Durable Sessions List */}
        <div className="flex min-h-0 flex-1 flex-col border-t border-[var(--border-subtle)] pt-3">
          <div className="flex items-center justify-between px-2 pb-2 text-[11px] font-medium text-[var(--fg-muted)]">
            <span>历史对话</span>
            <span className="font-mono tabular-nums">{sessions.length}</span>
          </div>

          {sessions.length > 5 && (
            <div className="relative mb-2 px-0.5">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-[var(--fg-muted)]" />
              <input
                type="search"
                value={sessionFilter}
                onChange={(e) => setSessionFilter(e.target.value)}
                placeholder="筛选对话…"
                aria-label="筛选历史对话"
                className="h-7 w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)]/80 pl-7 pr-2 text-xs text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:border-[var(--accent-primary)]/60 focus:outline-none"
              />
            </div>
          )}

          <div className="flex-1 space-y-3 overflow-y-auto pr-0.5">
            {groupedSessions.map((group) => (
              <div key={group.key} className="space-y-0.5">
                <div className="px-2 pb-0.5 text-[10px] font-medium tracking-wide text-[var(--fg-muted)]">
                  {group.label}
                </div>
                {group.items.map((session) => {
                  const selected =
                    activePage === "chat" && activeSessionId === session.session_id;
                  const isEditing = editingSessionId === session.session_id;
                  if (isEditing) {
                    return (
                      <form
                        key={session.session_id}
                        onSubmit={async (e) => {
                          e.preventDefault();
                          const nextTitle = editingTitle.trim();
                          setEditingSessionId(null);
                          if (nextTitle && nextTitle !== session.title) {
                            await renameSession(session.session_id, nextTitle);
                          }
                        }}
                        className="flex items-center gap-1 rounded-lg border border-[var(--accent-primary)] bg-[var(--bg-surface)] px-2 py-1"
                      >
                        <input
                          type="text"
                          value={editingTitle}
                          onChange={(e) => setEditingTitle(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === "Escape") setEditingSessionId(null);
                          }}
                          autoFocus
                          className="min-w-0 flex-1 bg-transparent text-[13px] text-[var(--fg-primary)] focus:outline-none"
                        />
                        <button
                          type="submit"
                          aria-label="保存标题"
                          className="rounded p-0.5 text-[var(--status-ok)] hover:bg-[var(--bg-hover)] cursor-pointer"
                        >
                          <Check className="h-3.5 w-3.5" />
                        </button>
                        <button
                          type="button"
                          aria-label="取消重命名"
                          onClick={() => setEditingSessionId(null)}
                          className="rounded p-0.5 text-[var(--fg-muted)] hover:bg-[var(--bg-hover)] cursor-pointer"
                        >
                          <X className="h-3.5 w-3.5" />
                        </button>
                      </form>
                    );
                  }
                  return (
                    <div
                      key={session.session_id}
                      className={cn(
                        "group relative flex w-full items-center gap-1 rounded-lg px-2.5 py-1.5 text-left text-[12.5px] transition-colors duration-150",
                        selected
                          ? "bg-[var(--bg-elevated)] font-medium text-[var(--fg-primary)] before:absolute before:left-0 before:top-1.5 before:bottom-1.5 before:w-0.5 before:rounded-full before:bg-[var(--accent-primary)]"
                          : "text-[var(--fg-secondary)] hover:bg-[var(--bg-elevated)]/65 hover:text-[var(--fg-primary)]"
                      )}
                    >
                      <button
                        type="button"
                        onClick={() => selectSession(session.session_id)}
                        title={session.title}
                        className="flex min-w-0 flex-1 items-center gap-1.5 text-left cursor-pointer"
                      >
                        {session.pinned && (
                          <Pin className="h-3 w-3 shrink-0 text-[var(--accent-primary)]" />
                        )}
                        <span className="truncate">{session.title}</span>
                      </button>

                      <div className="flex shrink-0 items-center gap-0.5 opacity-0 transition group-hover:opacity-100 focus-within:opacity-100">
                        <button
                          type="button"
                          aria-label={session.pinned ? "取消置顶" : "置顶对话"}
                          title={session.pinned ? "取消置顶" : "置顶对话"}
                          onClick={() => void togglePinSession(session.session_id, !session.pinned)}
                          className="rounded p-0.5 text-[var(--fg-muted)] hover:bg-[var(--bg-surface)] hover:text-[var(--fg-primary)] cursor-pointer"
                        >
                          <Pin className="h-3 w-3" />
                        </button>
                        <button
                          type="button"
                          aria-label="重命名对话"
                          title="重命名对话"
                          onClick={() => {
                            setEditingSessionId(session.session_id);
                            setEditingTitle(session.title);
                          }}
                          className="rounded p-0.5 text-[var(--fg-muted)] hover:bg-[var(--bg-surface)] hover:text-[var(--fg-primary)] cursor-pointer"
                        >
                          <Pencil className="h-3 w-3" />
                        </button>
                        <button
                          type="button"
                          aria-label="删除对话"
                          title="删除对话"
                          onClick={() => {
                            if (window.confirm(`删除对话「${session.title}」及其关联的对话记忆？\n已单独保存的偏好、文件和运行日志会保留。此操作无法撤销。`)) {
                              void deleteSession(session.session_id);
                            }
                          }}
                          className="rounded p-0.5 text-[var(--fg-muted)] hover:bg-[var(--status-danger-soft)] hover:text-[var(--status-danger)] cursor-pointer"
                        >
                          <Trash2 className="h-3 w-3" />
                        </button>
                      </div>

                      {session.pending_approvals > 0 ? (
                        <span
                          className="h-2 w-2 shrink-0 rounded-full bg-[var(--status-danger)] motion-safe:animate-pulse"
                          title={`${session.pending_approvals} 项待确认`}
                        />
                      ) : selected && runningTasks.length > 0 ? (
                        <Loader2 className="h-3 w-3 shrink-0 animate-spin text-[var(--accent-primary)]" />
                      ) : (
                        <span className="shrink-0 font-mono text-[10px] text-[var(--fg-muted)] group-hover:hidden">
                          {formatRelativeTime(session.updated_at).replace("刚刚", "现在")}
                        </span>
                      )}
                    </div>
                  );
                })}
              </div>
            ))}
            {filteredSessions.length === 0 && (
              <p className="px-2 py-3 text-xs text-[var(--fg-muted)]">
                {sessionFilter.trim() ? "没有匹配的对话" : "还没有对话记录"}
              </p>
            )}
          </div>
        </div>
      </div>

      {/* Bottom Compact Status + Settings */}
      <div className="border-t border-[var(--border-subtle)] p-3 text-xs">
        <SidebarPeers />
        <div className="mb-2 flex items-center justify-between gap-2 rounded-lg bg-[var(--bg-elevated)]/65 px-2.5 py-1.5 text-[11px] text-[var(--fg-secondary)]">
          <span className="truncate font-mono" title={modelInfo.detail}>
            {modelInfo.short}
          </span>
          <span className="shrink-0 font-mono text-[10px] tabular-nums text-[var(--fg-muted)]">
            {readyOrgansCount} 专员
          </span>
        </div>
        <button
          type="button"
          onClick={() => openSettingsTab("api")}
          aria-current={isSettingsNav ? "page" : undefined}
          className={cn(
            "flex w-full items-center justify-between rounded-xl px-2.5 py-2 text-[13px] font-medium transition-colors duration-150 cursor-pointer",
            isSettingsNav
              ? "border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-[var(--shadow-card)]"
              : "border border-transparent text-[var(--fg-secondary)] hover:bg-[var(--bg-elevated)]/70 hover:text-[var(--fg-primary)]"
          )}
        >
          <span className="flex items-center gap-2">
            <Settings
              className={cn("h-4 w-4", isSettingsNav && "text-[var(--accent-primary)]")}
              strokeWidth={1.8}
              aria-hidden="true"
            />
            <span>系统设置</span>
          </span>
          <Kbd>⌘,</Kbd>
        </button>
      </div>
    </aside>
  );
}
