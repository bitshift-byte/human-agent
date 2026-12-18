import { useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { ChartNoAxesColumn, Compass, NotebookTabs, Target, UsersRound, X } from "lucide-react";
import { Button } from "@/components/ui/primitives";
import { DecisionBoard } from "./DecisionBoard";
import { GoalBoard } from "./GoalBoard";
import { GrowthMetrics } from "./GrowthMetrics";
import { SkillGrowth } from "./SkillGrowth";
import { SpecialistGrowth } from "./SpecialistGrowth";

const sections = [
  { title: "长期目标", icon: Target, component: GoalBoard },
  { title: "决策", icon: Compass, component: DecisionBoard },
  { title: "技能", icon: NotebookTabs, component: SkillGrowth },
  { title: "专员", icon: UsersRound, component: SpecialistGrowth },
  { title: "评估", icon: ChartNoAxesColumn, component: GrowthMetrics },
];

export function GrowthWorkspace({ sessionId }: { sessionId: string }) {
  const [selected, select] = useState(0);
  const Content = sections[selected].component;
  return (
    <Dialog.Root>
      <Dialog.Trigger asChild>
        <Button size="xs" variant="ghost" className="ml-auto shrink-0">
          <Compass className="h-3.5 w-3.5" aria-hidden />目标与成长
        </Button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/25" />
        <Dialog.Content className="fixed inset-y-0 right-0 z-50 flex w-full max-w-2xl flex-col border-l border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-2xl">
          <header className="flex items-center justify-between px-5 pb-3 pt-5">
            <Dialog.Title className="font-serif text-xl font-semibold text-[var(--fg-primary)]">目标与成长</Dialog.Title>
            <Dialog.Description className="sr-only">查看本次对话的计划、技能和评估，以及整个工作区的专员表现。</Dialog.Description>
            <Dialog.Close asChild><Button size="icon" variant="ghost" aria-label="关闭目标与成长"><X className="h-4 w-4" /></Button></Dialog.Close>
          </header>
          <nav aria-label="成长记录" className="flex gap-1 overflow-x-auto border-b border-[var(--border-subtle)] px-3 sm:px-5">
            {sections.map(({ title, icon: Icon }, index) => (
              <button key={title} type="button" aria-pressed={index === selected} onClick={() => select(index)}
                className={"flex items-center gap-1.5 whitespace-nowrap border-b-2 px-2 py-3 text-[13px] font-medium sm:px-4 " +
                  (index === selected ? "border-[var(--accent-primary)] text-[var(--accent-primary)]" : "border-transparent text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]")}>
                <Icon className="hidden h-4 w-4 sm:block" aria-hidden />{title}
              </button>
            ))}
          </nav>
          <div key={selected} className="min-h-0 flex-1 overflow-y-auto overscroll-contain p-5">
            <Content key={sessionId} sessionId={sessionId} />
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
