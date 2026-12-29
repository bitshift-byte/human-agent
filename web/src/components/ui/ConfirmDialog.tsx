import * as Dialog from "@radix-ui/react-dialog";
import { AnimatePresence, motion } from "motion/react";
import { Button } from "@/components/ui/primitives";

export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  items,
  confirmLabel = "确认",
  cancelLabel = "取消",
  tone = "primary",
  busy = false,
  onConfirm,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: string;
  items?: string[];
  confirmLabel?: string;
  cancelLabel?: string;
  tone?: "primary" | "danger";
  busy?: boolean;
  onConfirm: () => void | Promise<void>;
}) {
  return (
    <Dialog.Root open={open} onOpenChange={(next) => { if (!busy) onOpenChange(next); }}>
      <AnimatePresence>
        {open && (
          <Dialog.Portal forceMount>
            <Dialog.Overlay asChild forceMount>
              <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.16, ease: [0.4, 0, 0.2, 1] }}
                className="fixed inset-0 z-50 bg-black/35 backdrop-blur-[2px]"
              />
            </Dialog.Overlay>
            <div className="pointer-events-none fixed inset-0 z-50 grid place-items-center p-4">
              <Dialog.Content asChild forceMount>
                <motion.div
                  initial={{ opacity: 0, scale: 0.96, y: 8 }}
                  animate={{ opacity: 1, scale: 1, y: 0 }}
                  exit={{ opacity: 0, scale: 0.96, y: 6 }}
                  transition={{ duration: 0.18, ease: [0.4, 0, 0.2, 1] }}
                  className="glass pointer-events-auto w-full max-w-md space-y-4 rounded-[24px] p-5 text-[var(--fg-primary)] focus:outline-none"
                >
                  <div className="space-y-1.5">
                    <Dialog.Title className="text-[16px] font-semibold leading-snug tracking-[-0.01em]">
                      {title}
                    </Dialog.Title>
                    <Dialog.Description className="whitespace-pre-line text-[13px] leading-relaxed text-[var(--fg-secondary)]">
                      {description}
                    </Dialog.Description>
                  </div>

                  {items && items.length > 0 && (
                    <ul className="max-h-40 space-y-1 overflow-y-auto overscroll-contain rounded-2xl bg-[var(--bg-recessed)] px-3 py-2.5 font-mono text-[11.5px] leading-relaxed text-[var(--fg-primary)]">
                      {items.slice(0, 12).map((item) => (
                        <li key={item} className="truncate" title={item}>
                          {item}
                        </li>
                      ))}
                      {items.length > 12 && (
                        <li className="text-[var(--fg-muted)]">…等 {items.length} 项</li>
                      )}
                    </ul>
                  )}

                  <div className="flex items-center justify-end gap-2 pt-1">
                    <Dialog.Close asChild>
                      <Button type="button" variant="secondary" size="sm" disabled={busy}>
                        {cancelLabel}
                      </Button>
                    </Dialog.Close>
                    <Button
                      type="button"
                      variant={tone === "danger" ? "danger" : "primary"}
                      size="sm"
                      disabled={busy}
                      onClick={() => void onConfirm()}
                    >
                      {busy ? "处理中…" : confirmLabel}
                    </Button>
                  </div>
                </motion.div>
              </Dialog.Content>
            </div>
          </Dialog.Portal>
        )}
      </AnimatePresence>
    </Dialog.Root>
  );
}
