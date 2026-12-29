import { useId, useRef, type KeyboardEvent, type ReactNode } from "react";
import { motion } from "motion/react";
import { Activity, Brain, ChevronLeft, Compass, ListTree, Network, Radar, ShieldCheck, X } from "lucide-react";
import { ActivityPane } from "@/components/chat/ActivityPane";
import { ApprovalsPane } from "@/components/chat/ApprovalsPane";
import { NeuralInspector } from "@/components/chat/NeuralInspector";
import { SpecialistLivePane } from "@/components/chat/SpecialistLivePane";
import { TraceTreePane } from "@/components/chat/TraceTreePane";
import { ProactiveInspectorPanel } from "@/components/chat/ProactiveWorkspace";
import { GrowthInspectorPanel } from "@/components/chat/GrowthWorkspace";
import { ProprioceptionPanel } from "@/components/collab/ProprioceptionPanel";
import { PersonaAvatar } from "@/components/ui/PersonaAvatar";
import { ActionTooltip, Button } from "@/components/ui/primitives";
import { PRESENCE_DOT, usePresence } from "@/lib/presence";
import { cn } from "@/lib/utils";
import { type RightPanelTab, useNeuralStore } from "@/store/useNeuralStore";

type TabId = Exclude<RightPanelTab, "specialist">;

const TABS: { id: TabId; label: string; ariaLabel: string; Icon: typeof Activity }[] = [
  { id: "activity", label: "动态", ariaLabel: "任务动态", Icon: Activity },
  { id: "approvals", label: "批准", ariaLabel: "批准记录", Icon: ShieldCheck },
  { id: "board", label: "协作", ariaLabel: "协作看板", Icon: Network },
  { id: "memory", label: "记忆", ariaLabel: "上下文与记忆", Icon: Brain },
  { id: "trace", label: "追踪", ariaLabel: "调用链追踪", Icon: ListTree },
  { id: "proactive", label: "感知", ariaLabel: "自主感知", Icon: Radar },
  { id: "growth", label: "成长", ariaLabel: "目标与成长", Icon: Compass },
];

export function RightInspector({
  onClose,
  onJumpToApproval,
  onMemoryNavigate,
}: {
  onClose: () => void;
  onJumpToApproval: (approvalId: string) => void;
  onMemoryNavigate?: () => void;
}) {
  const panelTab = useNeuralStore((s) => s.rightPanelTab);
  const activeSessionId = useNeuralStore((s) => s.activeSessionId);
  const memoryKey = useNeuralStore((s) => `${s.activeSessionId}:${s.memoryRevision}`);
  const setTab = useNeuralStore((s) => s.setRightPanelTab);
  const hasRunningBoard = useNeuralStore((s) =>
    s.collabPlans.some((p) => p.status === "running" || p.status === "waiting_approval")
  );
  const proactiveNoticeCount = useNeuralStore((s) => s.proactiveSummary.noticeCount);
  const presence = usePresence();
  const uniqueId = useId();
  const tabButtons = useRef<Partial<Record<TabId, HTMLButtonElement>>>({});

  // One specialist's live run is a detail view inside 动态.
  const showsSpecialist = panelTab === "specialist";
  const tab: TabId = panelTab === "specialist" ? "activity" : panelTab;
  const showsProfile = panelTab === "activity" || panelTab === "approvals";

  const dots: Partial<Record<TabId, string>> = {
    activity: presence.runningTasks.length > 0 ? "bg-[var(--accent-primary)]" : undefined,
    approvals: presence.pendingApprovals > 0 ? "bg-[var(--status-danger)]" : undefined,
    board: hasRunningBoard ? "bg-[var(--accent-primary)]" : undefined,
    proactive: proactiveNoticeCount > 0 ? "bg-[var(--accent-tertiary)]" : undefined,
  };

  const handleTabKey = (event: KeyboardEvent<HTMLButtonElement>, selected: TabId) => {
    const index = TABS.findIndex(({ id }) => id === selected);
    const target = {
      ArrowLeft: (index - 1 + TABS.length) % TABS.length,
      ArrowRight: (index + 1) % TABS.length,
      Home: 0,
      End: TABS.length - 1,
    }[event.key];
    if (target === undefined) return;
    event.preventDefault();
    const next = TABS[target].id;
    setTab(next);
    tabButtons.current[next]?.focus();
  };

  const panels: Record<TabId, ReactNode> = {
    activity: (
      <>
        {showsSpecialist && (
          <div className="shrink-0 px-2 pb-1">
            <Button variant="ghost" size="sm" onClick={() => setTab("activity")}>
              <ChevronLeft className="-ml-1 size-4" aria-hidden="true" />
              全部动态
            </Button>
          </div>
        )}
        <div className={cn("min-h-0 flex-1 flex-col", showsSpecialist ? "hidden" : "flex")}>
          <ActivityPane visible={panelTab === "activity"} />
        </div>
        <div className={cn("min-h-0 min-w-0 flex-1 flex-col", showsSpecialist ? "flex" : "hidden")}>
          <SpecialistLivePane visible={showsSpecialist} onJumpToApproval={onJumpToApproval} />
        </div>
      </>
    ),
    approvals: tab === "approvals" && <ApprovalsPane onJumpToApproval={onJumpToApproval} />,
    board: <ProprioceptionPanel visible={tab === "board"} />,
    memory: tab === "memory" && <NeuralInspector key={memoryKey} onClose={onMemoryNavigate} />,
    trace: tab === "trace" && <TraceTreePane visible={tab === "trace"} />,
    proactive: tab === "proactive" && (
      <ProactiveInspectorPanel key={activeSessionId ?? "workspace"} sessionId={activeSessionId} />
    ),
    growth: tab === "growth" && <GrowthInspectorPanel sessionId={activeSessionId} />,
  };

  const status = (
    <span className="flex min-w-0 items-center gap-1.5 text-[13px] leading-[18px] text-[var(--fg-secondary)]">
      <span className={cn("size-2 shrink-0 rounded-full", PRESENCE_DOT[presence.tone])} aria-hidden="true" />
      <span className="truncate" role="status">{presence.text}</span>
    </span>
  );

  return (
    <aside
      aria-label="工作台面板"
      className="@container relative flex h-full min-h-0 w-full min-w-0 flex-col bg-[var(--bg-app)]"
    >
      <Button
        type="button"
        variant="ghost"
        size="icon"
        className="absolute right-3 top-3 z-10 size-9"
        onClick={onClose}
        aria-label="关闭工作台面板"
      >
        <X className="size-[18px]" aria-hidden="true" />
      </Button>

      {showsProfile ? (
        <div className="flex shrink-0 flex-col items-center px-12 pb-5 pt-7 text-center">
          <PersonaAvatar size={104} state={presence.logo} busy={presence.busy} />
          <p className="mt-3 text-xl font-medium leading-7">Human Agent</p>
          <div className="max-w-full">{status}</div>
        </div>
      ) : (
        <div className="flex h-15 shrink-0 items-center gap-2.5 pl-4 pr-14">
          <PersonaAvatar size={36} state={presence.logo} busy={presence.busy} />
          <div className="min-w-0">
            <p className="truncate text-sm font-medium leading-[18px]">Human Agent</p>
            {status}
          </div>
        </div>
      )}

      <div className="shrink-0 px-4 pb-3">
        <div role="tablist" aria-label="工作台视图" className="flex rounded-full bg-[var(--bg-elevated)] p-1">
          {TABS.map(({ id, label, ariaLabel, Icon }) => {
            const selected = tab === id;
            return (
              <ActionTooltip key={id} label={label}>
                <button
                  id={`${uniqueId}-tab-${id}`}
                  type="button"
                  role="tab"
                  aria-label={ariaLabel}
                  aria-selected={selected}
                  aria-controls={`${uniqueId}-panel-${id}`}
                  tabIndex={selected ? 0 : -1}
                  ref={(element) => {
                    if (element) tabButtons.current[id] = element;
                    else delete tabButtons.current[id];
                  }}
                  onClick={() => setTab(id)}
                  onKeyDown={(event) => handleTabKey(event, id)}
                  className={cn(
                    "relative flex h-8 min-w-0 flex-auto cursor-pointer items-center justify-center rounded-full px-1.5 text-[13px] font-medium transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]",
                    selected ? "text-[var(--fg-primary)]" : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                  )}
                >
                  {selected && (
                    <motion.span
                      layoutId={`${uniqueId}-active-tab`}
                      transition={{ duration: 0.18, ease: [0.4, 0, 0.2, 1] }}
                      aria-hidden="true"
                      className="absolute inset-0 rounded-full bg-[var(--bg-segment)] shadow-[var(--shadow-float)]"
                    />
                  )}
                  <span className="relative flex items-center gap-1.5">
                    <Icon className="size-[17px] shrink-0" strokeWidth={1.9} aria-hidden="true" />
                    {selected && <span className="whitespace-nowrap">{label}</span>}
                    {dots[id] && !selected && (
                      <span className={cn("absolute -right-1 -top-0.5 size-1.5 rounded-full", dots[id])} aria-hidden="true" />
                    )}
                  </span>
                </button>
              </ActionTooltip>
            );
          })}
        </div>
      </div>

      {TABS.map(({ id }) => (
        <div
          key={id}
          id={`${uniqueId}-panel-${id}`}
          role="tabpanel"
          aria-labelledby={`${uniqueId}-tab-${id}`}
          hidden={tab !== id}
          className={cn("min-h-0 min-w-0 flex-1", tab === id && "flex flex-col")}
        >
          {panels[id]}
        </div>
      ))}
    </aside>
  );
}
