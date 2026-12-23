import { AnimatePresence, motion } from "motion/react";
import { AlertTriangle, CheckCircle2, Info, X, XCircle } from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { cn } from "@/lib/utils";

const TONE_STYLES = {
  ok: {
    box: "border-[var(--status-ok)]/30 bg-[var(--bg-surface)] text-[var(--fg-primary)]",
    icon: "text-[var(--status-ok)]",
    Icon: CheckCircle2,
  },
  warn: {
    box: "border-[var(--status-warn)]/35 bg-[var(--bg-surface)] text-[var(--fg-primary)]",
    icon: "text-[var(--status-warn)]",
    Icon: AlertTriangle,
  },
  danger: {
    box: "border-[var(--status-danger)]/35 bg-[var(--bg-surface)] text-[var(--fg-primary)]",
    icon: "text-[var(--status-danger)]",
    Icon: XCircle,
  },
  neutral: {
    box: "border-[var(--border-strong)] bg-[var(--bg-surface)] text-[var(--fg-primary)]",
    icon: "text-[var(--accent-primary)]",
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
      className="pointer-events-none fixed top-16 right-5 z-[90] flex w-[min(92vw,22rem)] flex-col gap-2"
    >
      <AnimatePresence initial={false}>
        {toasts.map((toast) => {
          const tone = TONE_STYLES[toast.tone ?? "neutral"];
          const Icon = tone.Icon;
          return (
            <motion.div
              key={toast.id}
              layout
              initial={{ opacity: 0, y: -10, scale: 0.96 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: -6, scale: 0.96 }}
              transition={{ type: "spring", stiffness: 420, damping: 32 }}
              className={cn(
                "pointer-events-auto flex items-center gap-2.5 rounded-xl border px-3.5 py-2.5 text-xs font-medium shadow-[var(--shadow-dock)] backdrop-blur-md",
                tone.box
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
