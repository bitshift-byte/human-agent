import {
  Activity,
  FolderGit2,
  Moon,
  PanelLeft,
  PanelRight,
  Search,
  Settings2,
  Shield,
  Sun,
} from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { ActionTooltip, Badge, Button, Kbd } from "@/components/ui/primitives";

export function TopBar({ onOpenRuntimeSettings }: { onOpenRuntimeSettings?: () => void }) {
  const activePage = useNeuralStore((s) => s.activePage);
  const activeSession = useNeuralStore((s) => s.activeSession);
  const sessions = useNeuralStore((s) => s.sessions);
  const activeSessionId = useNeuralStore((s) => s.activeSessionId);
  const neurons = useNeuralStore((s) => s.neurons);
  const synapses = useNeuralStore((s) => s.synapses);
  const latestTrace = useNeuralStore((s) => s.latestTrace);
  const tasksById = useNeuralStore((s) => s.tasksById);
  const heldApprovals = useNeuralStore((s) => s.heldApprovals);
  const deferredYellow = useNeuralStore((s) => s.deferredYellow);
  const environment = useNeuralStore((s) => s.environment);
  const toggleDnd = useNeuralStore((s) => s.toggleDnd);

  const setLeftSidebarOpen = useNeuralStore((s) => s.setLeftSidebarOpen);
  const rightInspectorOpen = useNeuralStore((s) => s.rightInspectorOpen);
  const setRightInspectorOpen = useNeuralStore((s) => s.setRightInspectorOpen);
  const setCommandPaletteOpen = useNeuralStore((s) => s.setCommandPaletteOpen);
  const theme = useNeuralStore((s) => s.theme);
  const toggleTheme = useNeuralStore((s) => s.toggleTheme);

  const currentSession =
    activeSession ?? sessions.find((s) => s.session_id === activeSessionId);
  const pendingApprovalCount =
    currentSession?.pending_approvals || heldApprovals.length;
  const runningCount = Object.values(tasksById).filter(
    (t) => t.status === "running"
  ).length;

  const jumpToApproval = () => {
    const first = document.querySelector<HTMLElement>('[data-approval-pending="true"]');
    first?.scrollIntoView({ behavior: "smooth", block: "center" });
    first?.querySelector("button")?.focus({ preventScroll: true });
  };

  const liveSynapsesCount = synapses.filter(
    (s) => s.status !== "expired"
  ).length;
  const litCount = latestTrace?.top_nodes?.length ?? 0;

  return (
    <header className="flex h-11 shrink-0 items-center justify-between gap-3 border-b border-[var(--border-subtle)] bg-[var(--bg-app)] px-3.5 select-none">
      {/* Left: Sidebar Toggle + Title */}
      <div className="flex min-w-0 items-center gap-2">
        <ActionTooltip label="展开/收起导航栏" shortcut="⌘B">
          <Button
            variant="ghost"
            size="icon"
            onClick={() => setLeftSidebarOpen((v) => !v)}
            aria-label="切换左侧栏"
          >
            <PanelLeft className="h-4 w-4" strokeWidth={1.75} />
          </Button>
        </ActionTooltip>

        <span className="truncate text-sm font-medium text-[var(--fg-primary)]">
          {activePage === "neurons"
            ? "记忆与图谱"
            : activePage === "organs" ? "专员管理" : currentSession?.title || "新对话"}
        </span>

        {activePage === "neurons" ? (
          <Badge tone="neutral" className="hidden sm:inline-flex font-mono">
            {neurons.length} 节点 · {liveSynapsesCount} 有效连线
          </Badge>
        ) : activePage === "chat" && pendingApprovalCount > 0 ? (
          <button
            type="button"
            onClick={jumpToApproval}
            className="cursor-pointer"
            title="点击定位到待确认项"
          >
            <Badge tone="danger">{pendingApprovalCount} 项待确认</Badge>
          </button>
        ) : activePage === "chat" && runningCount > 0 ? (
          <Badge tone="neural">{runningCount} 项执行中</Badge>
        ) : null}
      </div>

      {/* Right: Environment Status + Quick Search + Deferred Notice + Theme + Runtime Details Toggle */}
      <div className="flex shrink-0 items-center gap-1.5">
        {environment?.workspace_name && (
          <div
            className="hidden xl:inline-flex items-center gap-1.5 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1 font-mono text-[11px] text-[var(--fg-secondary)]"
            title={`${environment.workspace_path}${environment.git_branch ? ` (${environment.git_branch})` : ""} · 隔离: ${environment.sandbox_mode}`}
          >
            <FolderGit2 className="h-3 w-3 shrink-0 text-[var(--accent-neural)]" />
            <span className="max-w-[120px] truncate">{environment.workspace_name}</span>
            {environment.git_branch && (
              <span className="text-[var(--fg-muted)]">
                · {environment.git_branch}
                {environment.git_dirty_count > 0 ? `*${environment.git_dirty_count}` : ""}
              </span>
            )}
            {environment.sandbox_mode && (
              <span className="inline-flex items-center gap-0.5 text-[10px] text-[var(--fg-muted)]">
                <Shield className="h-2.5 w-2.5" />
                {environment.sandbox_mode}
              </span>
            )}
          </div>
        )}

        {deferredYellow.length > 0 && (
          <button
            type="button"
            onClick={() => void toggleDnd()}
            className="rounded-md border border-[var(--accent-neural)]/40 bg-[var(--accent-neural-soft)] px-2 py-1 text-xs font-medium text-[var(--fg-primary)] transition hover:opacity-90 cursor-pointer"
            title="点击关闭免打扰并查看暂存通知"
          >
            暂存通知 {deferredYellow.length}
          </button>
        )}

        <Button
          variant="secondary"
          size="xs"
          onClick={() => setCommandPaletteOpen(true)}
          className="text-[var(--fg-secondary)]"
        >
          <Search className="h-3.5 w-3.5" strokeWidth={1.75} />
          <span className="hidden sm:inline">搜索</span>
          <Kbd className="ml-1 hidden sm:inline-flex">⌘K</Kbd>
        </Button>

        {onOpenRuntimeSettings && (
          <ActionTooltip label="桌面设置">
            <Button variant="ghost" size="icon" aria-label="桌面设置" onClick={onOpenRuntimeSettings}>
              <Settings2 className="h-4 w-4" strokeWidth={1.75} />
            </Button>
          </ActionTooltip>
        )}

        <ActionTooltip label={theme === "dark" ? "切换浅色模式" : "切换深色模式"}>
          <Button
            variant="ghost"
            size="icon"
            onClick={toggleTheme}
            aria-label="切换主题"
          >
            {theme === "dark" ? (
              <Sun className="h-4 w-4" strokeWidth={1.75} />
            ) : (
              <Moon className="h-4 w-4" strokeWidth={1.75} />
            )}
          </Button>
        </ActionTooltip>

        {activePage === "chat" && (
          <ActionTooltip label="查看本轮记忆与运行详情" shortcut="⌘I">
            <Button
              variant={rightInspectorOpen ? "secondary" : "ghost"}
              size="xs"
              aria-label="运行详情"
              aria-expanded={rightInspectorOpen}
              data-right-inspector-trigger
              onClick={() => setRightInspectorOpen((v) => !v)}
            >
              <Activity
                className="h-3.5 w-3.5 text-[var(--accent-neural)]"
                strokeWidth={1.8}
              />
              <span className="hidden md:inline">运行详情</span>
              {litCount > 0 && (
                <span className="font-mono text-[var(--accent-neural)]">
                  {litCount}
                </span>
              )}
              <PanelRight
                className="ml-0.5 h-3.5 w-3.5 text-[var(--fg-muted)]"
                strokeWidth={1.75}
              />
            </Button>
          </ActionTooltip>
        )}
      </div>
    </header>
  );
}
