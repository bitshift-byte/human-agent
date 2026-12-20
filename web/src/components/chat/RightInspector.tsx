import { useId, useRef, type KeyboardEvent } from "react";
import { motion } from "motion/react";
import { Activity, Brain, Compass, Network, Radar, X } from "lucide-react";
import { NeuralInspector } from "@/components/chat/NeuralInspector";
import { SpecialistLivePane } from "@/components/chat/SpecialistLivePane";
import { ProactiveInspectorPanel } from "@/components/chat/ProactiveWorkspace";
import { GrowthInspectorPanel } from "@/components/chat/GrowthWorkspace";
import { ProprioceptionPanel } from "@/components/collab/ProprioceptionPanel";
import { Button } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import { type RightPanelTab, useNeuralStore } from "@/store/useNeuralStore";

const TABS = [
  { id: "specialist", label: "实况", ariaLabel: "专员实况", Icon: Activity },
  { id: "board", label: "协作", ariaLabel: "协作看板", Icon: Network },
  { id: "memory", label: "记忆", ariaLabel: "上下文与记忆", Icon: Brain },
  { id: "proactive", label: "感知", ariaLabel: "自主感知", Icon: Radar },
  { id: "growth", label: "成长", ariaLabel: "目标与成长", Icon: Compass },
] as const;

export function RightInspector({
  onClose,
  onJumpToApproval,
  onMemoryNavigate,
}: {
  onClose: () => void;
  onJumpToApproval: (approvalId: string) => void;
  onMemoryNavigate?: () => void;
}) {
  const tab = useNeuralStore((s) => s.rightPanelTab);
  const activeSessionId = useNeuralStore((s) => s.activeSessionId);
  const memoryKey = useNeuralStore((s) => `${s.activeSessionId}:${s.memoryRevision}`);
  const setTab = useNeuralStore((s) => s.setRightPanelTab);
  const hasRunningTask = useNeuralStore((s) =>
    Object.values(s.tasksById).some((t) => t.status === "running")
  );
  const hasRunningBoard = useNeuralStore((s) =>
    s.collabPlans.some((p) => p.status === "running" || p.status === "waiting_approval")
  );
  const proactiveNoticeCount = useNeuralStore((s) => s.proactiveSummary.noticeCount);
  const uniqueId = useId();
  const tabButtons = useRef<Partial<Record<RightPanelTab, HTMLButtonElement>>>({});

  const handleTabKey = (event: KeyboardEvent<HTMLButtonElement>, selected: RightPanelTab) => {
    const order: RightPanelTab[] = ["specialist", "board", "memory", "proactive", "growth"];
    const idx = order.indexOf(selected);
    let next: RightPanelTab;
    switch (event.key) {
      case "ArrowLeft":
        next = order[(idx - 1 + order.length) % order.length];
        break;
      case "ArrowRight":
        next = order[(idx + 1) % order.length];
        break;
      case "Home":
        next = order[0];
        break;
      case "End":
        next = order[order.length - 1];
        break;
      default:
        return;
    }
    event.preventDefault();
    setTab(next);
    tabButtons.current[next]?.focus();
  };

  return (
    <aside
      aria-label="工作台面板"
      className="@container flex h-full min-h-0 w-full min-w-0 flex-col bg-[var(--bg-surface)]"
    >
      <div className="flex shrink-0 items-center gap-1.5 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-2">
        <div
          role="tablist"
          aria-label="工作台视图"
          className="grid min-w-0 flex-1 grid-cols-5 gap-0.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-0.5"
        >
          {TABS.map(({ id, label, ariaLabel, Icon }) => {
            const selected = tab === id;
            const showDot =
              (id === "specialist" && hasRunningTask) ||
              (id === "board" && hasRunningBoard) ||
              (id === "proactive" && proactiveNoticeCount > 0);
            return (
              <button
                key={id}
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
                  "relative inline-flex min-w-0 cursor-pointer items-center justify-center gap-1 whitespace-nowrap rounded-lg px-1.5 py-1.5 text-[11.5px] font-medium transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]",
                  selected
                    ? "text-[var(--fg-primary)]"
                    : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                )}
              >
                {selected && (
                  <motion.span
                    layoutId="inspector-active-tab"
                    transition={{ type: "spring", stiffness: 460, damping: 36 }}
                    aria-hidden="true"
                    className="absolute inset-0 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
                  />
                )}
                <Icon
                  className={cn(
                    "relative z-10 hidden size-3.5 shrink-0 @[340px]:block",
                    selected ? "text-[var(--accent-primary)]" : "text-[var(--fg-muted)]"
                  )}
                  aria-hidden="true"
                />
                <span className="relative z-10">{label}</span>
                {showDot && (
                  <span
                    className={cn(
                      "relative z-10 size-1.5 shrink-0 rounded-full motion-safe:animate-pulse",
                      id === "proactive" ? "bg-[var(--accent-tertiary)]" : "bg-[var(--accent-primary)]"
                    )}
                    aria-hidden="true"
                  />
                )}
              </button>
            );
          })}
        </div>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="h-7 w-7 shrink-0"
          onClick={onClose}
          aria-label="关闭工作台面板"
        >
          <X className="size-4" aria-hidden="true" />
        </Button>
      </div>

      <div
        id={`${uniqueId}-panel-specialist`}
        role="tabpanel"
        aria-labelledby={`${uniqueId}-tab-specialist`}
        hidden={tab !== "specialist"}
        className={cn("min-h-0 min-w-0 flex-1", tab === "specialist" && "flex flex-col")}
      >
        <SpecialistLivePane visible={tab === "specialist"} onJumpToApproval={onJumpToApproval} />
      </div>
      <div
        id={`${uniqueId}-panel-board`}
        role="tabpanel"
        aria-labelledby={`${uniqueId}-tab-board`}
        hidden={tab !== "board"}
        className={cn("min-h-0 min-w-0 flex-1", tab === "board" && "flex flex-col")}
      >
        <ProprioceptionPanel visible={tab === "board"} />
      </div>
      <div
        id={`${uniqueId}-panel-memory`}
        role="tabpanel"
        aria-labelledby={`${uniqueId}-tab-memory`}
        hidden={tab !== "memory"}
        className={cn("min-h-0 min-w-0 flex-1", tab === "memory" && "flex flex-col")}
      >
        {tab === "memory" && <NeuralInspector key={memoryKey} onClose={onMemoryNavigate} />}
      </div>
      <div
        id={`${uniqueId}-panel-proactive`}
        role="tabpanel"
        aria-labelledby={`${uniqueId}-tab-proactive`}
        hidden={tab !== "proactive"}
        className={cn("min-h-0 min-w-0 flex-1", tab === "proactive" && "flex flex-col")}
      >
        {tab === "proactive" && (
          <ProactiveInspectorPanel key={activeSessionId ?? "workspace"} sessionId={activeSessionId} />
        )}
      </div>
      <div
        id={`${uniqueId}-panel-growth`}
        role="tabpanel"
        aria-labelledby={`${uniqueId}-tab-growth`}
        hidden={tab !== "growth"}
        className={cn("min-h-0 min-w-0 flex-1", tab === "growth" && "flex flex-col")}
      >
        {tab === "growth" && <GrowthInspectorPanel sessionId={activeSessionId} />}
      </div>
    </aside>
  );
}
