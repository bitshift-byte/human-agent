import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import { Check, ChevronDown } from "lucide-react";
import { cn } from "@/lib/utils";

export interface GlassSelectOption {
  value: string;
  label: string;
  hint?: string;
}

export function GlassSelect({
  value,
  options,
  onChange,
  "aria-label": ariaLabel,
  className,
  menuAlign = "left",
}: {
  value: string;
  options: GlassSelectOption[];
  onChange: (value: string) => void;
  "aria-label": string;
  className?: string;
  menuAlign?: "left" | "right";
}) {
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const selected = options.find((opt) => opt.value === value) ?? options[0];

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  return (
    <div ref={rootRef} className={cn("relative min-w-0", className)}>
      <button
        type="button"
        aria-label={ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="flex min-h-8 w-full min-w-0 cursor-pointer items-center justify-between gap-2 rounded-full bg-[var(--bg-elevated)] py-1.5 pl-3.5 pr-2.5 text-left text-xs text-[var(--fg-primary)] transition-colors hover:brightness-95 focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)] dark:hover:brightness-115"
      >
        <span className="min-w-0 flex-1 truncate">{selected?.label ?? ""}</span>
        <ChevronDown
          className={cn(
            "size-3.5 shrink-0 text-[var(--fg-secondary)] transition-transform duration-150",
            open && "rotate-180"
          )}
          aria-hidden="true"
        />
      </button>

      <AnimatePresence>
        {open && (
          <motion.div
            role="listbox"
            aria-label={ariaLabel}
            initial={{ opacity: 0, y: 4, scale: 0.98 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 4, scale: 0.98 }}
            transition={{ duration: 0.14, ease: [0.4, 0, 0.2, 1] }}
            className={cn(
              "glass absolute top-full z-40 mt-1.5 max-h-64 min-w-full w-max max-w-[min(22rem,85vw)] overflow-y-auto overscroll-contain rounded-[20px] p-1.5",
              menuAlign === "right" ? "right-0" : "left-0"
            )}
          >
            {options.map((opt) => {
              const active = opt.value === value;
              return (
                <button
                  key={opt.value}
                  type="button"
                  role="option"
                  aria-selected={active}
                  onClick={() => {
                    setOpen(false);
                    if (opt.value !== value) onChange(opt.value);
                  }}
                  className={cn(
                    "flex w-full cursor-pointer items-start justify-between gap-2.5 rounded-2xl px-3 py-2 text-left text-xs transition-colors hover:bg-[var(--bg-hover)]",
                    active && "bg-[var(--bg-hover)] font-medium text-[var(--fg-primary)]"
                  )}
                >
                  <span className="min-w-0 space-y-0.5">
                    <span className="block truncate leading-snug text-[var(--fg-primary)]">
                      {opt.label}
                    </span>
                    {opt.hint && (
                      <span className="block text-[11px] font-normal leading-snug text-[var(--fg-muted)]">
                        {opt.hint}
                      </span>
                    )}
                  </span>
                  {active && (
                    <Check className="mt-0.5 size-3.5 shrink-0 text-[var(--accent-primary)]" aria-hidden="true" />
                  )}
                </button>
              );
            })}
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
