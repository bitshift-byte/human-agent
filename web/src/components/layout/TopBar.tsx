import { Moon, PanelLeft, PanelRight, Settings2, Sun } from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { DESKTOP_QUERY, useMediaQuery } from "@/lib/useMediaQuery";
import { PRESENCE_DOT, usePresence } from "@/lib/presence";
import { ActionTooltip, Button } from "@/components/ui/primitives";
import { PersonaAvatar } from "@/components/ui/PersonaAvatar";
import { cn } from "@/lib/utils";

export function TopBar({ onOpenRuntimeSettings }: { onOpenRuntimeSettings?: () => void }) {
  const activePage = useNeuralStore((s) => s.activePage);
  const settingsTab = useNeuralStore((s) => s.settingsTab);
  const activeSession = useNeuralStore((s) => s.activeSession);
  const sessions = useNeuralStore((s) => s.sessions);
  const activeSessionId = useNeuralStore((s) => s.activeSessionId);
  const mainSessionId = useNeuralStore((s) => s.mainSessionId);
  const neurons = useNeuralStore((s) => s.neurons);
  const synapses = useNeuralStore((s) => s.synapses);
  const noticeCount = useNeuralStore((s) => s.proactiveSummary.noticeCount);
  const deferredYellow = useNeuralStore((s) => s.deferredYellow);
  const toggleDnd = useNeuralStore((s) => s.toggleDnd);
  const setLeftSidebarOpen = useNeuralStore((s) => s.setLeftSidebarOpen);
  const rightInspectorOpen = useNeuralStore((s) => s.rightInspectorOpen);
  const setRightInspectorOpen = useNeuralStore((s) => s.setRightInspectorOpen);
  const setRightPanelTab = useNeuralStore((s) => s.setRightPanelTab);
  const theme = useNeuralStore((s) => s.theme);
  const toggleTheme = useNeuralStore((s) => s.toggleTheme);
  const desktop = useMediaQuery(DESKTOP_QUERY);
  const presence = usePresence();

  const isChat = activePage === "chat";
  const currentSession = activeSession ?? sessions.find((s) => s.session_id === activeSessionId);
  const isSideChat = Boolean(currentSession && currentSession.session_id !== mainSessionId);
  const chatTitle = isSideChat ? currentSession?.title || "旁聊" : "Human Agent";
  const panelShowsPersona = desktop && rightInspectorOpen;
  const pageTitle =
    activePage === "neurons" ? "记忆与图谱" : settingsTab === "agents" ? "专员与能力" : "系统设置";
  const badgeCount = presence.runningTasks.length + noticeCount;
  const ThemeIcon = theme === "dark" ? Sun : Moon;

  const openPresence = () => {
    setRightPanelTab(presence.pendingApprovals > 0 ? "approvals" : "activity");
    setRightInspectorOpen(true);
  };

  return (
    <header className="relative z-20 grid h-15 shrink-0 grid-cols-[1fr_auto_1fr] items-center gap-2 bg-[var(--bg-app)] px-3 select-none">
      <div className="flex min-w-0 items-center gap-2">
        {isChat ? (
          <ActionTooltip label="展开/收起对话列表" shortcut="⌘B">
            <Button
              variant="ghost"
              size="icon"
              className="size-9"
              onClick={(e) => {
                e.currentTarget.blur();
                setLeftSidebarOpen((v) => !v);
              }}
              aria-label="切换左侧栏"
            >
              <PanelLeft className="size-[18px]" strokeWidth={1.75} />
            </Button>
          </ActionTooltip>
        ) : (
          <div className="flex min-w-0 items-baseline gap-2.5 pl-2 sm:pl-5">
            <h1 className="truncate text-[17px] font-semibold tracking-[-0.01em]">{pageTitle}</h1>
            {activePage === "neurons" && (
              <span className="hidden whitespace-nowrap text-xs tabular-nums text-[var(--fg-muted)] sm:inline">
                {neurons.length} 节点 · {synapses.filter((s) => s.status !== "expired").length} 有效连线
              </span>
            )}
          </div>
        )}
      </div>

      {isChat ? (
        <div className="flex min-w-0 justify-center">
          <h1 className="sr-only">{chatTitle}</h1>
          {panelShowsPersona ? (
            isSideChat && (
              <span className="max-w-72 truncate text-[15px] font-medium" aria-hidden="true">{chatTitle}</span>
            )
          ) : (
            <button
              type="button"
              onClick={openPresence}
              aria-label={`${chatTitle}，${presence.text}，查看动态`}
              className="flex min-w-0 max-w-[56vw] cursor-pointer items-center gap-2.5 rounded-full py-1 pl-1.5 pr-4 text-left transition-colors duration-150 hover:bg-[var(--bg-elevated)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)] sm:max-w-80"
            >
              <PersonaAvatar size={38} state={presence.logo} busy={presence.busy} />
              <span className="min-w-0">
                <span className="block truncate text-[14px] font-medium leading-[18px]">{chatTitle}</span>
                <span className="flex min-w-0 items-center gap-1.5 text-xs leading-4 text-[var(--fg-secondary)]">
                  <span className={cn("size-1.5 shrink-0 rounded-full", PRESENCE_DOT[presence.tone])} aria-hidden="true" />
                  <span className="truncate" role="status">{presence.text}</span>
                </span>
              </span>
            </button>
          )}
        </div>
      ) : <span />}

      <div className="flex min-w-0 items-center justify-end gap-1">
        {deferredYellow.length > 0 && (
          <Button
            variant="neural"
            size="xs"
            onClick={() => void toggleDnd()}
            title="点击关闭免打扰并查看暂存通知"
          >
            暂存 {deferredYellow.length}
          </Button>
        )}
        {!isChat && (
          <div className="flex md:hidden">
            {onOpenRuntimeSettings && (
              <Button variant="ghost" size="icon" className="size-9" aria-label="桌面设置" onClick={onOpenRuntimeSettings}>
                <Settings2 className="size-[18px]" strokeWidth={1.75} />
              </Button>
            )}
            <Button variant="ghost" size="icon" className="size-9" aria-label="切换主题" onClick={toggleTheme}>
              <ThemeIcon className="size-[18px]" strokeWidth={1.75} />
            </Button>
          </div>
        )}
        {isChat && (
          <ActionTooltip label="展开/收起工作台面板" shortcut="⌘I" side="left" align="center">
            <Button
              variant="ghost"
              size="icon"
              aria-label="工作台面板"
              aria-expanded={rightInspectorOpen}
              data-right-inspector-trigger
              onClick={(e) => {
                e.currentTarget.blur();
                setRightInspectorOpen((v) => !v);
              }}
              className={cn("relative size-9", rightInspectorOpen && "bg-[var(--bg-elevated)] text-[var(--fg-primary)]")}
            >
              <PanelRight className="size-[18px]" strokeWidth={1.75} />
              {badgeCount > 0 && !rightInspectorOpen && (
                <span className="absolute -right-0.5 -top-0.5 grid h-4 min-w-4 place-items-center rounded-full bg-[var(--accent-primary)] px-1 text-[10px] font-semibold leading-none tabular-nums text-[var(--accent-primary-fg)]">
                  {badgeCount}
                </span>
              )}
            </Button>
          </ActionTooltip>
        )}
      </div>

      {isChat && (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute inset-x-0 top-full h-7 bg-gradient-to-b from-[var(--bg-app)] to-transparent"
        />
      )}
    </header>
  );
}
