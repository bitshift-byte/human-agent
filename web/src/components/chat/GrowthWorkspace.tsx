import { useState } from "react";
import { motion } from "motion/react";
import * as Dialog from "@radix-ui/react-dialog";
import { ChartNoAxesColumn, Compass, NotebookTabs, Target, UsersRound, X } from "lucide-react";
import { Button } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import { DecisionBoard } from "./DecisionBoard";
import { GoalBoard } from "./GoalBoard";
import { GrowthMetrics } from "./GrowthMetrics";
import { SkillGrowth } from "./SkillGrowth";
import { SpecialistGrowth } from "./SpecialistGrowth";

const sections = [
  { id: "goals", title: "目标", fullTitle: "长期目标", icon: Target, component: GoalBoard },
  { id: "decisions", title: "决策", fullTitle: "决策", icon: Compass, component: DecisionBoard },
  { id: "skills", title: "技能", fullTitle: "技能", icon: NotebookTabs, component: SkillGrowth },
  { id: "specialists", title: "专员", fullTitle: "专员", icon: UsersRound, component: SpecialistGrowth },
  { id: "metrics", title: "评估", fullTitle: "评估", icon: ChartNoAxesColumn, component: GrowthMetrics },
] as const;

export function GrowthInspectorPanel({ sessionId }: { sessionId: string | null }) {
  const [selected, select] = useState(0);
  const Content = sections[selected].component;

  if (!sessionId) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-2 px-5 py-10 text-center text-xs text-[var(--fg-muted)]">
        <span className="grid size-10 place-items-center rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)]">
          <Compass className="size-4.5 text-[var(--fg-secondary)]" aria-hidden="true" />
        </span>
        <p>开始对话后，这里将追踪长期目标、关键决策、技能沉淀与评估指标。</p>
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      <div className="shrink-0 border-b border-[var(--border-subtle)] px-3 py-2.5">
        <nav
          aria-label="成长记录"
          className="grid grid-cols-5 gap-1 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-1"
        >
          {sections.map(({ id, title, icon: Icon }, index) => {
            const active = index === selected;
            return (
              <button
                key={id}
                type="button"
                aria-pressed={active}
                onClick={() => select(index)}
                className={cn(
                  "relative flex items-center justify-center gap-1 rounded-lg px-1.5 py-1.5 text-[11px] font-medium transition-colors cursor-pointer",
                  active
                    ? "text-[var(--fg-primary)]"
                    : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                )}
              >
                {active && (
                  <motion.span
                    layoutId="growth-subtab-pill"
                    transition={{ type: "spring", stiffness: 460, damping: 36 }}
                    aria-hidden="true"
                    className="absolute inset-0 rounded-lg bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
                  />
                )}
                <Icon
                  className={cn(
                    "relative z-10 hidden size-3 @[320px]:block",
                    active && "text-[var(--accent-primary)]"
                  )}
                  aria-hidden="true"
                />
                <span className="relative z-10 whitespace-nowrap">{title}</span>
              </button>
            );
          })}
        </nav>
      </div>

      <div key={selected} className="min-h-0 flex-1 overflow-y-auto overscroll-contain p-4">
        <Content key={sessionId} sessionId={sessionId} />
      </div>
    </div>
  );
}

export function GrowthWorkspace({ sessionId }: { sessionId: string }) {
  return (
    <Dialog.Root>
      <Dialog.Trigger asChild>
        <Button size="xs" variant="ghost" className="ml-auto shrink-0">
          <Compass className="h-3.5 w-3.5" aria-hidden />目标与成长
        </Button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/35 backdrop-blur-[2px]" />
        <Dialog.Content className="fixed inset-y-0 right-0 z-50 flex w-full max-w-2xl flex-col border-l border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-2xl">
          <header className="flex items-center justify-between border-b border-[var(--border-subtle)] px-5 py-4">
            <Dialog.Title className="text-base font-semibold tracking-[-0.02em] text-[var(--fg-primary)]">
              目标与成长
            </Dialog.Title>
            <Dialog.Description className="sr-only">
              查看本次对话的计划、技能和评估，以及整个工作区的专员表现。
            </Dialog.Description>
            <Dialog.Close asChild>
              <Button size="icon" variant="ghost" aria-label="关闭目标与成长">
                <X className="h-4 w-4" />
              </Button>
            </Dialog.Close>
          </header>
          <GrowthInspectorPanel sessionId={sessionId} />
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
