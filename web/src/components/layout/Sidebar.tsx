import { useEffect, useState } from "react";
import {
  BellOff,
  BellRing,
  Check,
  ChevronDown,
  ChevronRight,
  Cpu,
  Loader2,
  MessageSquare,
  Moon,
  Network,
  Pencil,
  Pin,
  Plus,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import { cn } from "@/lib/utils";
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
    <section aria-label="在线同伴" className="mt-2 border-t border-[var(--border-subtle)] px-2 pt-2">
      <h2 className="text-[11px] font-medium text-[var(--fg-muted)]">在线同伴</h2>
      {peers.length ? (
        <ul tabIndex={0} aria-label="同伴列表" className="mt-1 max-h-28 space-y-1 overflow-y-auto rounded-sm focus-visible:outline">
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
  const [organsOpen, setOrgansOpen] = useState(false);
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

  const connectionState = useNeuralStore((s) => s.connectionState);
  const registeredOrgans = useNeuralStore((s) => s.registeredOrgans);
  const tasksById = useNeuralStore((s) => s.tasksById);
  const heldApprovals = useNeuralStore((s) => s.heldApprovals);
  const focusDndMode = useNeuralStore((s) => s.focusDndMode);
  const deferredYellow = useNeuralStore((s) => s.deferredYellow);
  const toggleDnd = useNeuralStore((s) => s.toggleDnd);
  const isSleeping = useNeuralStore((s) => s.isSleeping);
  const runSleepCycle = useNeuralStore((s) => s.runSleepCycle);

  const runningTasks = Object.values(tasksById).filter(
    (t) => t.status === "running"
  );
  const availableOrgansCount = registeredOrgans.filter(
    (o) => o.available !== false
  ).length;

  return (
    <aside className="flex h-full w-60 shrink-0 flex-col justify-between border-r border-[var(--border-subtle)] bg-[var(--bg-sidebar)] select-none">
      <div className="flex min-h-0 flex-1 flex-col p-3">
        {/* Brand Header */}
        <div className="flex items-center justify-between px-1.5 pb-3.5 pt-0.5">
          <div className="flex items-center gap-2.5">
            <div className="flex h-6 w-6 items-center justify-center rounded-md bg-[var(--accent-primary)] text-[var(--accent-primary-fg)]">
              <Sparkles className="h-3.5 w-3.5" strokeWidth={2} />
            </div>
            <span className="text-sm font-semibold tracking-tight text-[var(--fg-primary)]">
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
        <nav className="space-y-0.5 pb-3">
          <button
            type="button"
            onClick={() => setActivePage("chat")}
            className={cn(
              "flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors cursor-pointer",
              activePage === "chat"
                ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-2xs border border-[var(--border-subtle)]"
                : "text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] border border-transparent"
            )}
          >
            <span className="flex items-center gap-2">
              <MessageSquare className="h-3.5 w-3.5" strokeWidth={1.75} />
              <span>对话</span>
            </span>
            <Kbd>⌘1</Kbd>
          </button>

          <button
            type="button"
            onClick={() => setActivePage("neurons")}
            className={cn(
              "flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-xs font-medium transition-colors cursor-pointer",
              activePage === "neurons"
                ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-2xs border border-[var(--border-subtle)]"
                : "text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] border border-transparent"
            )}
          >
            <span className="flex items-center gap-2">
              <Network className="h-3.5 w-3.5" strokeWidth={1.75} />
              <span>记忆与图谱</span>
            </span>
            <span className="font-mono text-[11px] text-[var(--fg-muted)]">
              {neuronsCount}
            </span>
          </button>
          <button type="button" onClick={() => setActivePage("organs")}
            aria-current={activePage === "organs" ? "page" : undefined}
            className={cn(
              "flex w-full cursor-pointer items-center justify-between rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors",
              activePage === "organs"
                ? "border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-2xs"
                : "border-transparent text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)]",
            )}>
            <span className="flex items-center gap-2">
              <Cpu className="size-3.5" strokeWidth={1.75} aria-hidden="true" />
              专员管理
            </span>
            <Kbd>⌘3</Kbd>
          </button>
        </nav>

        {/* Durable Sessions List */}
        <div className="flex min-h-0 flex-1 flex-col border-t border-[var(--border-subtle)] pt-3">
          <div className="flex items-center justify-between px-2 pb-1.5 text-[11px] font-medium text-[var(--fg-muted)]">
            <span>历史对话</span>
            {heldApprovals.length > 0 ? (
              <span className="text-[var(--status-danger)]">
                {heldApprovals.length} 待确认
              </span>
            ) : null}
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
                    className="flex items-center gap-1 rounded-lg border border-[var(--accent-neural)] bg-[var(--bg-surface)] px-2 py-1"
                  >
                    <input
                      type="text"
                      value={editingTitle}
                      onChange={(e) => setEditingTitle(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Escape") setEditingSessionId(null);
                      }}
                      autoFocus
                      className="min-w-0 flex-1 bg-transparent text-xs text-[var(--fg-primary)] focus:outline-none"
                    />
                    <button
                      type="submit"
                      aria-label="保存标题"
                      className="rounded p-0.5 text-[var(--status-ok)] hover:bg-[var(--bg-hover)] cursor-pointer"
                    >
                      <Check className="h-3 w-3" />
                    </button>
                    <button
                      type="button"
                      aria-label="取消重命名"
                      onClick={() => setEditingSessionId(null)}
                      className="rounded p-0.5 text-[var(--fg-muted)] hover:bg-[var(--bg-hover)] cursor-pointer"
                    >
                      <X className="h-3 w-3" />
                    </button>
                  </form>
                );
              }
              return (
                <div
                  key={session.session_id}
                  className={cn(
                    "group flex w-full items-center gap-1 rounded-lg px-2 py-1.5 text-left text-xs transition-colors",
                    selected
                      ? "bg-[var(--bg-surface)] font-medium text-[var(--fg-primary)] border border-[var(--border-subtle)]"
                      : "text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] border border-transparent"
                  )}
                >
                  <button
                    type="button"
                    onClick={() => selectSession(session.session_id)}
                    title={session.title}
                    className="flex min-w-0 flex-1 items-center gap-1.5 text-left cursor-pointer"
                  >
                    {session.pinned && (
                      <Pin className="h-3 w-3 shrink-0 text-[var(--accent-neural)]" />
                    )}
                    <span className="truncate">{session.title}</span>
                  </button>
                  <div className="flex shrink-0 items-center gap-0.5 opacity-0 transition group-hover:opacity-100 focus-within:opacity-100">
                    <button
                      type="button"
                      aria-label={session.pinned ? "取消置顶" : "置顶对话"}
                      title={session.pinned ? "取消置顶" : "置顶对话"}
                      onClick={() => void togglePinSession(session.session_id, !session.pinned)}
                      className="rounded p-0.5 text-[var(--fg-muted)] hover:bg-[var(--bg-elevated)] hover:text-[var(--fg-primary)] cursor-pointer"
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
                      className="rounded p-0.5 text-[var(--fg-muted)] hover:bg-[var(--bg-elevated)] hover:text-[var(--fg-primary)] cursor-pointer"
                    >
                      <Pencil className="h-3 w-3" />
                    </button>
                    <button
                      type="button"
                      aria-label="删除对话"
                      title="删除对话"
                      onClick={() => {
                        if (window.confirm(`确定删除对话「${session.title}」吗？`)) {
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
                    <Loader2 className="h-3 w-3 shrink-0 animate-spin text-[var(--accent-neural)]" />
                  ) : null}
                </div>
              );
            })}
            {sessions.length === 0 && (
              <p className="px-2 py-2 text-[11px] text-[var(--fg-muted)]">
                还没有对话记录
              </p>
            )}
          </div>
        </div>

        <SidebarPeers />

        {/* Collapsible Registered Organs Summary */}
        {registeredOrgans.length > 0 && (
          <div className="mt-2 border-t border-[var(--border-subtle)] pt-2">
            <button
              type="button"
              onClick={() => setOrgansOpen((v) => !v)}
              className="flex w-full items-center justify-between rounded-md px-2 py-1 text-[11px] font-medium text-[var(--fg-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] transition-colors cursor-pointer"
            >
              <span className="flex items-center gap-1.5">
                <Cpu className="h-3 w-3" />
                <span>
                  专员状态（{availableOrgansCount}/{registeredOrgans.length} 就绪）
                </span>
              </span>
              {organsOpen ? (
                <ChevronDown className="h-3 w-3" />
              ) : (
                <ChevronRight className="h-3 w-3" />
              )}
            </button>

            {organsOpen && (
              <div className="mt-1 max-h-36 space-y-0.5 overflow-y-auto pr-0.5">
                {registeredOrgans.map((organ) => {
                  const isAvailable = organ.available !== false;
                  const busy = runningTasks.some(
                    (t) => t.organ_id === organ.organ_id
                  );
                  const tip = !isAvailable
                    ? organ.availability_detail || "当前环境不可用"
                    : organ.core_summary;
                  return (
                    <div
                      key={organ.organ_id}
                      className={cn(
                        "flex items-center justify-between gap-2 rounded-md px-2 py-1 text-xs",
                        isAvailable
                          ? "text-[var(--fg-secondary)]"
                          : "text-[var(--fg-muted)] opacity-70"
                      )}
                      title={tip}
                    >
                      <span className="truncate">{organ.display_name}</span>
                      <span className="flex shrink-0 items-center gap-1.5 text-[10px]">
                        {!isAvailable && (
                          <span className="text-[var(--fg-muted)]">未就绪</span>
                        )}
                        <span
                          className={cn(
                            "h-1.5 w-1.5 rounded-full",
                            busy
                              ? "bg-[var(--accent-neural)] animate-pulse"
                              : isAvailable
                              ? "bg-[var(--status-ok)]/75"
                              : "bg-[var(--border-strong)]"
                          )}
                        />
                      </span>
                    </div>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Bottom Status & Controls */}
      <div className="space-y-2 border-t border-[var(--border-subtle)] p-3 text-xs">
        <div className="flex items-center justify-between rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1.5">
          <span className="flex items-center gap-2 text-[var(--fg-secondary)]">
            <span
              className={cn(
                "h-2 w-2 rounded-full",
                connectionState === "connected"
                  ? "bg-[var(--status-ok)]"
                  : connectionState === "reconnecting"
                  ? "bg-[var(--status-warn)] animate-pulse"
                  : "bg-[var(--status-danger)]"
              )}
            />
            <span>
              {connectionState === "connected"
                ? "服务在线"
                : connectionState === "reconnecting"
                ? "重连中..."
                : "连接中..."}
            </span>
          </span>
          {runningTasks.length > 0 ? (
            <span className="font-mono text-[11px] text-[var(--accent-neural)]">
              {runningTasks.length} 执行中
            </span>
          ) : null}
        </div>

        <div className="grid grid-cols-2 gap-1.5">
          <Button
            variant={focusDndMode ? "neural" : "secondary"}
            size="xs"
            onClick={() => void toggleDnd()}
            title="开启后后台完工通知先暂存，不打断你当前对话"
            className="w-full justify-center"
          >
            {focusDndMode ? (
              <BellOff className="h-3 w-3" />
            ) : (
              <BellRing className="h-3 w-3" />
            )}
            <span>
              {focusDndMode
                ? deferredYellow.length > 0
                  ? `免打扰(${deferredYellow.length})`
                  : "免打扰中"
                : "免打扰"}
            </span>
          </Button>

          <Button
            variant="secondary"
            size="xs"
            disabled={isSleeping}
            onClick={() => void runSleepCycle()}
            title="从最近任务提炼长期经验并清理失效偏好"
            className="w-full justify-center"
          >
            {isSleeping ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : (
              <Moon className="h-3 w-3" />
            )}
            <span>{isSleeping ? "整理中" : "整理记忆"}</span>
          </Button>
        </div>
      </div>
    </aside>
  );
}
