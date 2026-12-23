import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export function PanelSection({ title, count, children }: { title: string; count?: number; children: ReactNode }) {
  return (
    <section aria-label={title} className="pb-4">
      <h3 className="flex items-baseline gap-1.5 px-2 pb-1 pt-2 text-[15px] font-medium leading-5">
        {title}
        {count !== undefined && <span className="text-xs font-normal tabular-nums text-[var(--fg-muted)]">{count}</span>}
      </h3>
      {children}
    </section>
  );
}

export function PanelRow({
  icon,
  title,
  detail,
  meta,
  trailing,
  onClick,
}: {
  icon: ReactNode;
  title: ReactNode;
  detail?: ReactNode;
  meta?: ReactNode;
  trailing?: ReactNode;
  onClick?: () => void;
}) {
  const className = "flex w-full min-w-0 items-start gap-3 rounded-2xl p-2 text-left";
  const body = (
    <>
      <span className="grid size-10 shrink-0 place-items-center rounded-[10px] bg-[var(--bg-elevated)] text-[var(--fg-secondary)]">
        {icon}
      </span>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-medium leading-5">{title}</span>
        {detail && <span className="line-clamp-2 text-[13px] leading-[18px] text-[var(--fg-secondary)] [overflow-wrap:anywhere]">{detail}</span>}
        {meta && <span className="block text-xs leading-4 tabular-nums text-[var(--fg-muted)]">{meta}</span>}
      </span>
      {trailing}
    </>
  );
  if (!onClick) return <div className={className}>{body}</div>;
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        className,
        "cursor-pointer transition-colors duration-150 hover:bg-[var(--bg-hover)] focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--accent-primary)]"
      )}
    >
      {body}
    </button>
  );
}
