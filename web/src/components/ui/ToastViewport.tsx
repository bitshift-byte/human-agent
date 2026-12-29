import { AnimatePresence, motion } from "motion/react";
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { cn } from "@/lib/utils";

const TONE_STYLES = {
  ok: {
    icon: "text-[var(--status-ok)]",
    border: "",
    Icon: CheckCircle2,
  },
  warn: {
    icon: "text-[var(--status-warn)]",
    border: "border border-[var(--status-warn)]/35",
    Icon: AlertTriangle,
  },
  danger: {
    icon: "text-[var(--status-danger)]",
    border: "border border-[var(--status-danger)]/35",
    Icon: XCircle,
  },
  neutral: {
    icon: "text-[var(--accent-primary)]",
    border: "",
    Icon: Info,
  },
} as const;

export function ToastViewport() {
  const toasts = useNeuralStore((s) => s.toasts);
  const dismissToast = useNeuralStore((s) => s.dismissToast);

  return (
    <div
      aria-live="polite"
      aria-atomic="false"
      className="pointer-events-none fixed inset-x-0 top-16 z-[90] mx-auto flex w-fit max-w-[min(92vw,32rem)] flex-col items-center gap-2"
    >
      <AnimatePresence initial={false}>
        {toasts.map((toast) => {
          const tone = TONE_STYLES[toast.tone ?? "neutral"];
          const Icon = tone.Icon;
          return (
            <motion.div
              key={toast.id}
              layout
              initial={{ opacity: 0, y: -8, scale: 0.98 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: -8, scale: 0.98 }}
              transition={{ duration: 0.18, ease: [0.4, 0, 0.2, 1] }}
              className={cn(
                "glass pointer-events-auto flex items-center gap-2 rounded-[22px] py-2.5 pl-3.5 pr-2.5 text-[13px] text-[var(--fg-primary)]",
                tone.border
              )}
              role="status"
            >
              <Icon className={cn("size-4 shrink-0", tone.icon)} aria-hidden="true" />
              <span className="min-w-0 flex-1 leading-snug">{toast.message}</span>
              <button
                type="button"
                aria-label="关闭提示"
                onClick={() => dismissToast(toast.id)}
                className="shrink-0 rounded-md p-0.5 text-[var(--fg-muted)] transition hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] cursor-pointer"
              >
                <X className="size-3.5" aria-hidden="true" />
              </button>
            </motion.div>
          );
        })}
      </AnimatePresence>
    </div>
  );
}
