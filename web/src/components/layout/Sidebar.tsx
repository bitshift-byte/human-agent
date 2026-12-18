import { useEffect, useState } from "react";
import {
  Check,
  Loader2,
  MessageSquare,
  Network,
  Pencil,
  Pin,
  Plus,
  Settings,
  Trash2,
  X,
} from "lucide-react";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import { cn } from "@/lib/utils";
import { BrandLogo, type BrandLogoState } from "@/components/ui/BrandLogo";
import { ActionTooltip, Button, Kbd } from "@/components/ui/primitives";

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
    <section aria-label="在线同伴" className="mt-3 border-t border-[var(--border-subtle)] px-1.5 pt-2.5">
      <h2 className="text-[11px] font-medium text-[var(--fg-muted)]">在线同伴</h2>
      {peers.length ? (
        <ul tabIndex={0} aria-label="同伴列表" className="mt-1.5 max-h-28 space-y-1 overflow-y-auto rounded-sm focus-visible:outline">
          {peers.map((peer) => {
            const detail = [peer.title, ...peer.capabilities.map((capability) => capabilityLabels[capability])]
              .filter(Boolean).join(" · ");
            return (
              <li key={peer.peer_id} className="flex flex-col px-0.5 py-0.5 text-xs">
                <span className="truncate text-[var(--fg-primary)]" title={peer.name}>{peer.name}</span>
                {detail && <span className="truncate text-[10px] text-[var(--fg-muted)]" title={detail}>{detail}</span>}
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="py-1 text-[11px] text-[var(--fg-muted)]">
          {space.connected ? "暂未发现同伴" : "协作网络未连接"}
        </p>
      )}
    </section>
  );
}

export function Sidebar() {
  const [editingSessionId, setEditingSessionId] = useState<string | null>(null);
  const [editingTitle, setEditingTitle] = useState("");

  const activePage = useNeuralStore((s) => s.activePage);
  const setActivePage = useNeuralStore((s) => s.setActivePage);
  const neuronsCount = useNeuralStore((s) => s.neurons.length);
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

  const runningTasks = Object.values(tasksById).filter(
    (t) => t.status === "running"
  );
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

  return (
    <aside className="flex h-full w-64 shrink-0 flex-col justify-between border-r border-[var(--border-subtle)] bg-[var(--bg-sidebar)] select-none">
      <div className="flex min-h-0 flex-1 flex-col p-3.5">
        {/* Brand Header */}
        <div className="flex items-center justify-between px-1.5 pb-4 pt-0.5">
          <div className="flex items-center gap-2.5">
            <BrandLogo state={brandLogoState} size={28} label="Human Agent" />
            <span className="font-serif text-[16px] font-semibold tracking-[-0.01em] text-[var(--fg-primary)]">
              Human Agent
            </span>
          </div>

          <ActionTooltip label="新建对话" shortcut="⌘⇧N">
            <Button
              variant="ghost"
              size="icon"
              disabled={creatingSession}
              onClick={() => void startNewSession()}
              aria-label="新建对话"
            >
              {creatingSession ? (
                <Loader2 className="h-4 w-4 animate-spin" strokeWidth={1.75} />
              ) : (
                <Plus className="h-4 w-4" strokeWidth={1.75} />
              )}
            </Button>
          </ActionTooltip>
        </div>

        {/* Primary Navigation */}
        <nav aria-label="主导航" className="space-y-1 pb-3.5">
          <button
            type="button"
            onClick={() => setActivePage("chat")}
            aria-current={activePage === "chat" ? "page" : undefined}
            className={cn(
              "flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-[13px] font-medium transition-colors duration-150 ease-out cursor-pointer",
              activePage === "chat"
                ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-[var(--shadow-card)] border border-[var(--border-subtle)]"
                : "text-[var(--fg-secondary)] hover:bg-[var(--bg-elevated)] hover:text-[var(--fg-primary)] border border-transparent"
            )}
          >
            <span className="flex items-center gap-2.5">
              <MessageSquare
                className={cn("h-4 w-4", activePage === "chat" && "text-[var(--accent-primary)]")}
                strokeWidth={1.8}
              />
              <span>对话</span>
            </span>
            <Kbd>⌘1</Kbd>
          </button>

          <button
            type="button"
            onClick={() => setActivePage("neurons")}
            aria-current={activePage === "neurons" ? "page" : undefined}
            className={cn(
              "flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-[13px] font-medium transition-colors duration-150 ease-out cursor-pointer",
              activePage === "neurons"
                ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-[var(--shadow-card)] border border-[var(--border-subtle)]"
                : "text-[var(--fg-secondary)] hover:bg-[var(--bg-elevated)] hover:text-[var(--fg-primary)] border border-transparent"
            )}
          >
            <span className="flex items-center gap-2.5">
              <Network
                className={cn("h-4 w-4", activePage === "neurons" && "text-[var(--accent-primary)]")}
                strokeWidth={1.8}
              />
              <span>记忆与图谱</span>
            </span>
            <span className="font-mono text-xs tabular-nums text-[var(--fg-muted)]">
              {neuronsCount}
            </span>
          </button>
        </nav>

        {/* Durable Sessions List */}
        <div className="flex min-h-0 flex-1 flex-col border-t border-[var(--border-subtle)] pt-3.5">
          <div className="flex items-center justify-between px-2 pb-2 text-xs font-medium text-[var(--fg-muted)]">
            <span>历史对话</span>
            <div className="flex items-center gap-2">
              {heldApprovals.length > 0 && (
                <span className="rounded-full bg-[var(--status-danger-soft)] px-1.5 py-0.5 text-[10px] font-medium text-[var(--status-danger-ink)]">
                  {heldApprovals.length} 待确认
                </span>
              )}
              <span className="font-mono text-[11px] tabular-nums">{sessions.length}</span>
            </div>
          </div>

          <div className="flex-1 space-y-0.5 overflow-y-auto pr-0.5">
            {sessions.map((session) => {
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
                    "group flex w-full items-center gap-1 rounded-lg px-2.5 py-1.5 text-left text-[13px] transition-colors duration-150",
                    selected
                      ? "bg-[var(--bg-elevated)] font-medium text-[var(--fg-primary)] border-l-2 border-l-[var(--accent-primary)] rounded-l-sm"
                      : "text-[var(--fg-secondary)] hover:bg-[var(--bg-elevated)]/75 hover:text-[var(--fg-primary)]"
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
                      className="h-2 w-2 shrink-0 rounded-full bg-[var(--status-danger)]"
                      title={`${session.pending_approvals} 项待确认`}
                    />
                  ) : selected && runningTasks.length > 0 ? (
                    <Loader2 className="h-3 w-3 shrink-0 animate-spin text-[var(--accent-primary)]" />
                  ) : null}
                </div>
              );
            })}
            {sessions.length === 0 && (
              <p className="px-2 py-2 text-xs text-[var(--fg-muted)]">
                还没有对话记录
              </p>
            )}
          </div>
        </div>

        <SidebarPeers />
      </div>

      {/* Bottom Settings */}
      <div className="border-t border-[var(--border-subtle)] p-3.5 text-xs">
        <button
          type="button"
          onClick={() => setActivePage("settings")}
          aria-current={activePage === "settings" ? "page" : undefined}
          className={cn(
            "flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-[13px] font-medium transition-colors duration-150 cursor-pointer",
            activePage === "settings"
              ? "border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-[var(--shadow-card)]"
              : "border border-transparent text-[var(--fg-secondary)] hover:bg-[var(--bg-elevated)] hover:text-[var(--fg-primary)]"
          )}
        >
          <span className="flex items-center gap-2">
            <Settings
              className={cn("h-4 w-4", activePage === "settings" && "text-[var(--accent-primary)]")}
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
