import { useMemo, useState } from "react";
import { Filter, Sparkles } from "lucide-react";
import { cn, formatShortTime } from "@/lib/utils";
import type { BoardNoteRecord } from "@/types/neural";

const PROJECTION_WINDOW = 20;

export function StigmergyTrail({
  notes,
  selectedStepId,
  onSelectAuthorStep,
  compact = false,
}: {
  notes: BoardNoteRecord[];
  selectedStepId?: string | null;
  onSelectAuthorStep?: (stepId: string) => void;
  compact?: boolean;
}) {
  const [filterStep, setFilterStep] = useState<string>("all");
  const [showArchived, setShowArchived] = useState(false);

  const authorSteps = useMemo(() => {
    const ids = new Set<string>();
    for (const note of notes) {
      const head = note.organ_id.split("·")[0]?.trim();
      if (head) ids.add(head);
    }
    return Array.from(ids);
  }, [notes]);

  const ordered = useMemo(() => [...notes].reverse(), [notes]);
  const projectedSeqFloor = useMemo(() => {
    if (notes.length <= PROJECTION_WINDOW) return 0;
    return notes[notes.length - PROJECTION_WINDOW]?.seq ?? 0;
  }, [notes]);

  const filtered = useMemo(() => {
    return ordered.filter((note) => {
      if (filterStep !== "all") {
        const head = note.organ_id.split("·")[0]?.trim();
        if (head !== filterStep) return false;
      }
      if (!showArchived && projectedSeqFloor > 0 && note.seq < projectedSeqFloor) {
        return false;
      }
      return true;
    });
  }, [ordered, filterStep, showArchived, projectedSeqFloor]);

  const archivedCount = useMemo(
    () => (projectedSeqFloor > 0 ? notes.filter((n) => n.seq < projectedSeqFloor).length : 0),
    [notes, projectedSeqFloor]
  );

  if (notes.length === 0) {
    return (
      <div className="flex flex-col items-center justify-center gap-1.5 py-6 text-center text-xs text-[var(--fg-muted)]">
        <Sparkles className="size-4 opacity-50" aria-hidden="true" />
        <span>暂无专员交接记录</span>
        <span className="text-[11px] opacity-80">专员完成关键节点后会在这里留下说明，供后续专员接力参考</span>
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2">
      {!compact && authorSteps.length > 1 && (
        <div className="flex flex-wrap items-center gap-1">
          <Filter className="mr-0.5 size-3 text-[var(--fg-muted)]" aria-hidden="true" />
          <button
            type="button"
            onClick={() => setFilterStep("all")}
            className={cn(
              "cursor-pointer rounded-md px-1.5 py-0.5 text-[11px] transition",
              filterStep === "all"
                ? "bg-[var(--accent-neural-soft)] font-medium text-[var(--fg-primary)]"
                : "text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)]"
            )}
          >
            全部 ({notes.length})
          </button>
          {authorSteps.map((step) => (
            <button
              key={step}
              type="button"
              onClick={() => setFilterStep(step)}
              className={cn(
                "cursor-pointer rounded-md px-1.5 py-0.5 font-mono text-[11px] transition",
                filterStep === step
                  ? "bg-[var(--accent-neural-soft)] font-medium text-[var(--fg-primary)]"
                  : "text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)]"
              )}
            >
              {step}
            </button>
          ))}
        </div>
      )}

      <ol className="relative space-y-2 pl-3.5 before:absolute before:bottom-2 before:left-[5px] before:top-2 before:w-px before:bg-[var(--border-subtle)]">
        {filtered.map((note) => {
          const stepGuess = note.organ_id.split("·")[0]?.trim() ?? "";
          const isProjected = projectedSeqFloor === 0 || note.seq >= projectedSeqFloor;
          const isHighlighted = Boolean(selectedStepId && stepGuess === selectedStepId);
          return (
            <li key={note.seq} className="relative">
              <span
                className={cn(
                  "absolute -left-[13px] top-3 size-2 rounded-full border bg-[var(--bg-surface)]",
                  isHighlighted
                    ? "border-[var(--accent-neural)] bg-[var(--accent-neural)]"
                    : "border-[var(--border-strong)]"
                )}
                aria-hidden="true"
              />
              <div
                onClick={() => stepGuess && onSelectAuthorStep?.(stepGuess)}
                className={cn(
                  "rounded-lg border bg-[var(--bg-surface)] px-2.5 py-2 text-xs transition",
                  onSelectAuthorStep && "cursor-pointer hover:border-[var(--border-strong)]",
                  isHighlighted
                    ? "border-[var(--accent-neural)] bg-[var(--accent-neural-soft)]/35"
                    : "border-[var(--border-subtle)]"
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-1.5 font-mono text-[11px] text-[var(--fg-secondary)]">
                    <span className="font-semibold text-[var(--fg-primary)]">#{note.seq}</span>
                    {note.created_at && (
                      <>
                        <span>·</span>
                        <span>{formatShortTime(note.created_at)}</span>
                      </>
                    )}
                    <span>·</span>
                    <span className="truncate">{note.organ_id}</span>
                  </div>
                  {!isProjected && (
                    <span className="shrink-0 rounded-full bg-[var(--bg-elevated)] px-1.5 py-0.5 text-[10px] text-[var(--fg-muted)]">
                      早期记录
                    </span>
                  )}
                </div>
                <p className="mt-1 whitespace-pre-wrap break-words leading-relaxed text-[var(--fg-primary)]">
                  {note.note}
                </p>
              </div>
            </li>
          );
        })}
      </ol>

      {archivedCount > 0 && (
        <button
          type="button"
          onClick={() => setShowArchived((v) => !v)}
          className="cursor-pointer rounded-md border border-dashed border-[var(--border-strong)] px-2 py-1 text-[11px] text-[var(--fg-secondary)] transition hover:bg-[var(--bg-hover)]"
        >
          {showArchived
            ? "收起更早的交接记录"
            : `展开更早的 ${archivedCount} 条交接记录`}
        </button>
      )}
    </div>
  );
}
