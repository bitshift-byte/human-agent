import {
  Activity,
  GitBranch,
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
import { cn } from "@/lib/utils";

export function TopBar({ onOpenRuntimeSettings }: { onOpenRuntimeSettings?: () => void }) {
  const activePage = useNeuralStore((s) => s.activePage);
  const settingsTab = useNeuralStore((s) => s.settingsTab);
  const activeSession = useNeuralStore((s) => s.activeSession);
  const sessions = useNeuralStore((s) => s.sessions);
  const activeSessionId = useNeuralStore((s) => s.activeSessionId);
  const neurons = useNeuralStore((s) => s.neurons);
  const synapses = useNeuralStore((s) => s.synapses);
  const latestTrace = useNeuralStore((s) => s.latestTrace);
  const tasksById = useNeuralStore((s) => s.tasksById);
  const heldApprovals = useNeuralStore((s) => s.heldApprovals);
  const proactiveSummary = useNeuralStore((s) => s.proactiveSummary);
  const deferredYellow = useNeuralStore((s) => s.deferredYellow);
  const toggleDnd = useNeuralStore((s) => s.toggleDnd);
  const connectionState = useNeuralStore((s) => s.connectionState);

  const setLeftSidebarOpen = useNeuralStore((s) => s.setLeftSidebarOpen);
  const rightInspectorOpen = useNeuralStore((s) => s.rightInspectorOpen);
  const setRightInspectorOpen = useNeuralStore((s) => s.setRightInspectorOpen);
  const setRightPanelTab = useNeuralStore((s) => s.setRightPanelTab);
  const setCommandPaletteOpen = useNeuralStore((s) => s.setCommandPaletteOpen);
  const theme = useNeuralStore((s) => s.theme);
  const toggleTheme = useNeuralStore((s) => s.toggleTheme);
  const environment = useNeuralStore((s) => s.environment);

  const currentSession =
    activeSession ?? sessions.find((s) => s.session_id === activeSessionId);
  const pendingApprovalCount =
    (currentSession?.pending_approvals || heldApprovals.length) +
    proactiveSummary.pendingApprovalCount;
  const runningCount = Object.values(tasksById).filter(
    (t) => t.status === "running"
  ).length;

  const jumpToApproval = () => {
    const first = document.querySelector<HTMLElement>('[data-approval-pending="true"]');
    first?.scrollIntoView({ behavior: "smooth", block: "center" });
    first?.querySelector("button")?.focus({ preventScroll: true });
  };

  const openInspectorAt = (tab: "specialist" | "proactive") => {
    setRightPanelTab(tab);
    setRightInspectorOpen(true);
  };

  const liveSynapsesCount = synapses.filter((s) => s.status !== "expired").length;
  const litCount = latestTrace?.top_nodes?.length ?? 0;
  const inspectorBadgeCount = runningCount + proactiveSummary.noticeCount + (litCount > 0 ? 1 : 0);

  const pageTitle =
    activePage === "neurons"
      ? "记忆与图谱"
      : activePage === "settings"
      ? settingsTab === "agents"
        ? "专员与能力"
        : "系统设置"
      : currentSession?.title || "新对话";

  return (
    <header className="flex h-13 shrink-0 items-center justify-between gap-3 border-b border-[var(--border-subtle)] bg-[var(--bg-app)]/90 px-4 backdrop-blur-md select-none">
      {/* Left: Sidebar Toggle + Clean Sans Title + Single Live Status Pill */}
      <div className="flex min-w-0 items-center gap-2.5">
        <ActionTooltip label="展开/收起导航栏" shortcut="⌘B">
          <Button
            variant="ghost"
            size="icon"
            onClick={(e) => {
              e.currentTarget.blur();
              setLeftSidebarOpen((v) => !v);
            }}
            aria-label="切换左侧栏"
          >
            <PanelLeft className="h-4 w-4" strokeWidth={1.75} />
          </Button>
        </ActionTooltip>

        <h1 className="truncate text-[15px] font-semibold tracking-[-0.02em] text-[var(--fg-primary)]">
          {pageTitle}
        </h1>

        {activePage === "neurons" ? (
          <span className="hidden sm:inline-flex items-center font-mono text-[11px] tabular-nums text-[var(--fg-muted)]">
            {neurons.length} 节点 · {liveSynapsesCount} 有效连线
          </span>
        ) : activePage === "chat" ? (
          pendingApprovalCount > 0 ? (
            <button
              type="button"
              onClick={jumpToApproval}
              className="cursor-pointer transition-transform active:scale-95"
              title="点击定位到待确认项"
            >
              <Badge tone="danger" pulse>
                {pendingApprovalCount} 项待确认
              </Badge>
            </button>
          ) : runningCount > 0 ? (
            <button
              type="button"
              onClick={() => openInspectorAt("specialist")}
              className="cursor-pointer transition-transform active:scale-95"
              title="点击查看专员实况"
            >
              <Badge tone="neural" pulse>
                {runningCount} 项执行中
              </Badge>
            </button>
          ) : proactiveSummary.noticeCount > 0 ? (
            <button
              type="button"
              onClick={() => openInspectorAt("proactive")}
              className="cursor-pointer transition-transform active:scale-95"
              title="点击查看主动提醒"
            >
              <Badge tone="tertiary" pulse>
                {proactiveSummary.noticeCount} 条感知提醒
              </Badge>
            </button>
          ) : connectionState === "connected" ? (
            <Badge tone="ok" className="hidden sm:inline-flex">
              <span className="h-1.5 w-1.5 rounded-full bg-[var(--status-ok)]" aria-hidden="true" />
              就绪
            </Badge>
          ) : (
            <Badge tone="warn" pulse className="hidden sm:inline-flex">
              {connectionState === "connecting" ? "连接中" : connectionState === "reconnecting" ? "重连中" : "离线"}
            </Badge>
          )
        ) : null}
      </div>

      {/* Right: Env Pill + Search + Theme + Unified Workbench Toggle */}
      <div className="flex shrink-0 items-center gap-1.5">
        {environment && (environment.workspace_name || environment.git_branch || environment.sandbox_mode) && (
          <div
            className="hidden xl:inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1 font-mono text-[11px] text-[var(--fg-secondary)] shadow-[var(--shadow-card)]"
            title={`工作区：${environment.workspace_path || environment.workspace_name}${environment.git_branch ? `\n分支：${environment.git_branch}（${environment.git_dirty_count} 项未提交）` : ""}\n沙箱模式：${environment.sandbox_mode}`}
          >
            {environment.workspace_name && (
              <span className="max-w-[110px] truncate text-[var(--fg-primary)]">
                {environment.workspace_name}
              </span>
            )}
            {environment.git_branch && (
              <span className="inline-flex items-center gap-0.5 text-[var(--fg-secondary)]">
                <GitBranch className="h-3 w-3 opacity-70" aria-hidden="true" />
                <span className="max-w-[90px] truncate">{environment.git_branch}</span>
                {environment.git_dirty_count > 0 && (
                  <span className="ml-0.5 rounded bg-[var(--status-warn-soft)] px-1 text-[10px] text-[var(--status-warn-ink)] tabular-nums">
                    *{environment.git_dirty_count}
                  </span>
                )}
              </span>
            )}
            {environment.sandbox_mode && (
              <span className="inline-flex items-center gap-0.5 text-[var(--fg-muted)]">
                <Shield className="h-3 w-3 opacity-70" aria-hidden="true" />
                <span>{environment.sandbox_mode}</span>
              </span>
            )}
          </div>
        )}

        {deferredYellow.length > 0 && (
          <button
            type="button"
            onClick={() => void toggleDnd()}
            className="rounded-full border border-[var(--accent-primary)]/30 bg-[var(--accent-neural-soft)] px-2.5 py-1 text-[11px] font-medium text-[var(--accent-neural-ink)] transition hover:brightness-105 cursor-pointer tabular-nums"
            title="点击关闭免打扰并查看暂存通知"
          >
            暂存 {deferredYellow.length}
          </button>
        )}

        <Button
          variant="secondary"
          size="xs"
          onClick={() => setCommandPaletteOpen(true)}
          className="h-8 gap-2 px-2.5 text-[var(--fg-secondary)]"
        >
          <Search className="h-3.5 w-3.5" strokeWidth={1.75} />
          <span className="hidden sm:inline">搜索</span>
          <Kbd className="hidden sm:inline-flex">⌘K</Kbd>
        </Button>

        {onOpenRuntimeSettings && (
          <ActionTooltip label="桌面设置">
            <Button variant="ghost" size="xs" aria-label="桌面设置" onClick={onOpenRuntimeSettings} className="h-8">
              <Settings2 className="h-4 w-4" strokeWidth={1.75} />
              <span className="hidden sm:inline">桌面设置</span>
            </Button>
          </ActionTooltip>
        )}

        <ActionTooltip label={theme === "dark" ? "切换浅色模式" : "切换深色模式"}>
          <Button
            variant="ghost"
            size="icon"
            onClick={(e) => {
              e.currentTarget.blur();
              toggleTheme();
            }}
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
          <ActionTooltip label="展开/收起工作台面板" shortcut="⌘I" side="left" align="center">
            <Button
              variant={rightInspectorOpen ? "neural" : "secondary"}
              size="xs"
              aria-label="工作台面板"
              aria-expanded={rightInspectorOpen}
              data-right-inspector-trigger
              onClick={(e) => {
                e.currentTarget.blur();
                setRightInspectorOpen((v) => !v);
              }}
              className={cn(
                "h-8 px-2.5 gap-1.5",
                !rightInspectorOpen && "text-[var(--fg-secondary)]"
              )}
            >
              <Activity
                className={cn(
                  "h-3.5 w-3.5",
                  runningCount > 0 || rightInspectorOpen
                    ? "text-[var(--accent-primary)]"
                    : "text-[var(--fg-muted)]"
                )}
                strokeWidth={1.85}
              />
              <span className="hidden md:inline">工作台</span>
              {inspectorBadgeCount > 0 && !rightInspectorOpen && (
                <span className="rounded-full bg-[var(--accent-primary)] px-1.5 py-0 font-mono text-[10px] font-semibold leading-4 tabular-nums text-[var(--accent-primary-fg)]">
                  {runningCount > 0 ? runningCount : proactiveSummary.noticeCount > 0 ? proactiveSummary.noticeCount : litCount}
                </span>
              )}
              <PanelRight
                className="ml-0.5 h-3.5 w-3.5 opacity-70"
                strokeWidth={1.75}
              />
            </Button>
          </ActionTooltip>
        )}
      </div>
    </header>
  );
}
