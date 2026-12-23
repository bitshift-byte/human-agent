import { TIMELINE_STATUS, type TimelineEntry } from "@/components/chat/specialistHelpers";
import { cn, formatShortTime } from "@/lib/utils";

/** Execution log shared by the thread card and the side panel. The thread truncates details, the panel wraps them. */
export function StepTimeline({ entries, wrapDetails = false }: { entries: TimelineEntry[]; wrapDetails?: boolean }) {
  return (
    <ol className="space-y-0.5">
      {entries.map(({ id, status, title, detail, ts }, index) => {
        const { label, Icon, color } = TIMELINE_STATUS[status];
        const time = formatShortTime(ts);
        const showTime = Boolean(time) && time !== formatShortTime(entries[index - 1]?.ts);
        const extra = detail && detail !== title ? detail : "";
        return (
          <li key={id} className="flex min-w-0 items-start gap-2 py-[3px] text-[13px] leading-5">
            <Icon className={cn("mt-[3px] size-3.5 shrink-0", color)} aria-hidden="true" />
            <div className={cn("min-w-0 flex-1", !wrapDetails && "flex items-baseline gap-2")}>
              <span className="shrink-0">
                <span className="sr-only">{label}，</span>
                {title}
              </span>
              {extra && (
                <span
                  title={wrapDetails ? undefined : extra}
                  className={cn(
                    "font-mono text-xs text-[var(--fg-muted)]",
                    wrapDetails ? "block whitespace-pre-wrap [overflow-wrap:anywhere]" : "min-w-0 truncate"
                  )}
                >
                  {extra}
                </span>
              )}
            </div>
            {showTime && (
              <time dateTime={ts} className="shrink-0 text-xs tabular-nums text-[var(--fg-muted)]">{time}</time>
            )}
          </li>
        );
      })}
    </ol>
  );
}
