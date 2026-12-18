import { useId, useRef, type KeyboardEvent } from "react";
import { Activity, Brain, Network, X } from "lucide-react";
import { NeuralInspector } from "@/components/chat/NeuralInspector";
import { SpecialistLivePane } from "@/components/chat/SpecialistLivePane";
import { ProprioceptionPanel } from "@/components/collab/ProprioceptionPanel";
import { Button } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import { useNeuralStore } from "@/store/useNeuralStore";

const TABS = [
  { id: "specialist", label: "专员实况", Icon: Activity },
  { id: "board", label: "协作看板", Icon: Network },
  { id: "memory", label: "上下文与记忆", Icon: Brain },
] as const;

type InspectorTab = typeof TABS[number]["id"];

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
  const memoryKey = useNeuralStore((s) => `${s.activeSessionId}:${s.memoryRevision}`);
  const setTab = useNeuralStore((s) => s.setRightPanelTab);
  const hasRunningBoard = useNeuralStore((s) =>
    s.collabPlans.some((p) => p.status === "running" || p.status === "waiting_approval")
  );
  const uniqueId = useId();
  const tabButtons = useRef<Partial<Record<InspectorTab, HTMLButtonElement>>>({});

  const handleTabKey = (event: KeyboardEvent<HTMLButtonElement>, selected: InspectorTab) => {
    const order: InspectorTab[] = ["specialist", "board", "memory"];
    const idx = order.indexOf(selected);
    let next: InspectorTab;
    switch (event.key) {
      case "ArrowLeft":
        next = order[(idx - 1 + order.length) % order.length];
        break;
      case "ArrowRight":
        next = order[(idx + 1) % order.length];
        break;
      case "Home":
        next = "specialist";
        break;
      case "End":
        next = "memory";
        break;
      default:
        return;
    }
    event.preventDefault();
    setTab(next);
    tabButtons.current[next]?.focus();
  };

  return (
    <aside aria-label="运行详情" className="@container flex h-full min-h-0 w-full min-w-0 flex-col bg-[var(--bg-surface)]">
      <div className="flex shrink-0 items-center gap-1 border-b border-[var(--border-subtle)] px-3 pt-1">
        <div role="tablist" aria-label="运行详情视图" className="flex min-w-0 flex-1 items-stretch gap-3">
          {TABS.map(({ id, label, Icon }) => {
            const selected = tab === id;
            return (
              <button
                key={id}
                id={`${uniqueId}-tab-${id}`}
                type="button"
                role="tab"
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
                  "inline-flex min-w-0 cursor-pointer items-center justify-center gap-1.5 whitespace-nowrap border-b-2 px-0.5 py-2.5 text-xs font-medium transition-colors duration-150 focus-visible:rounded-t-md focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--accent-primary)]",
                  selected
                    ? "border-[var(--accent-primary)] text-[var(--accent-primary)]"
                    : "border-transparent text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                )}
              >
                <Icon className={cn("hidden size-3.5 shrink-0 @[260px]:block", selected && "text-[var(--accent-primary)]")} aria-hidden="true" />
                {label}
                {id === "board" && hasRunningBoard && (
                  <span className="size-1.5 rounded-full bg-[var(--accent-primary)] animate-pulse" aria-hidden="true" />
                )}
              </button>
            );
          })}
        </div>
        <Button type="button" variant="ghost" size="icon" className="mb-0.5 h-7 w-7 shrink-0" onClick={onClose} aria-label="关闭运行详情">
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
    </aside>
  );
}
