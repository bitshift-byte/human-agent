import { useRef, useState } from "react";
import { ArrowUp, HelpCircle, Loader2 } from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { cn, formatModelLabel } from "@/lib/utils";

export function Composer() {
  const [input, setInput] = useState("");
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const sendMessage = useNeuralStore((s) => s.sendMessage);
  const llmProvider = useNeuralStore((s) => s.llmProvider);
  const tasksById = useNeuralStore((s) => s.tasksById);
  const turns = useNeuralStore((s) => s.turns);

  const runningTasks = Object.values(tasksById).filter(
    (t) => t.status === "running"
  );

  // Detect if the latest turn has a task waiting for user material supplement
  const lastTurn = turns[turns.length - 1];
  const waitingInputTask = (lastTurn?.tasks ?? []).find(
    (t) => t.status === "needs_input"
  );

  const modelInfo = formatModelLabel(llmProvider);

  const adjustHeight = () => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  };

  const handleSubmit = (e?: React.FormEvent) => {
    e?.preventDefault();
    const trimmed = input.trim();
    if (!trimmed) return;
    setInput("");
    if (textareaRef.current) {
      textareaRef.current.style.height = "auto";
    }
    void sendMessage(trimmed);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      handleSubmit();
    }
  };

  return (
    <div className="shrink-0 bg-[var(--bg-app)] px-4 pb-4 pt-2 sm:px-8">
      <form
        onSubmit={handleSubmit}
        className={cn(
          "mx-auto max-w-2xl overflow-hidden rounded-2xl border bg-[var(--bg-surface)] shadow-2xs transition-colors",
          waitingInputTask
            ? "border-[var(--status-warn)]/55 focus-within:border-[var(--status-warn)]"
            : "border-[var(--border-subtle)] focus-within:border-[var(--border-strong)]"
        )}
      >
        {waitingInputTask && (
          <div className="flex items-center gap-1.5 border-b border-[var(--border-subtle)] bg-[var(--accent-neural-soft)]/55 px-3.5 py-1.5 text-xs text-[var(--fg-primary)]">
            <HelpCircle className="h-3.5 w-3.5 shrink-0 text-[var(--status-warn)]" />
            <span className="truncate">
              {waitingInputTask.organ_name}正在等待补充信息，直接回复即可继续处理
            </span>
          </div>
        )}

        <div className="px-3.5 pb-1.5 pt-3">
          <textarea
            ref={textareaRef}
            rows={2}
            value={input}
            onChange={(e) => {
              setInput(e.target.value);
              adjustHeight();
            }}
            onKeyDown={handleKeyDown}
            placeholder={
              waitingInputTask
                ? "补充所需的文件路径或具体说明，按 Enter 发送..."
                : "直接交代任务，或用「记住：...」添加长期习惯..."
            }
            className="w-full resize-none bg-transparent text-sm leading-relaxed text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:outline-none"
          />
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-subtle)] px-3 py-2 text-xs text-[var(--fg-muted)]">
          <div className="flex min-w-0 items-center gap-3">
            <span
              className="inline-flex items-center gap-1.5 truncate font-mono text-[11px]"
              title={modelInfo.detail}
            >
              <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--accent-neural)]" />
              <span className="truncate">{modelInfo.short}</span>
            </span>

            {runningTasks.length > 0 && (
              <span className="hidden items-center gap-1.5 truncate text-[11px] text-[var(--fg-secondary)] sm:inline-flex">
                <Loader2 className="h-3 w-3 shrink-0 animate-spin text-[var(--accent-neural)]" />
                <span className="truncate">
                  {runningTasks[0].organ_name} 正在后台处理 · 可随时继续对话
                </span>
              </span>
            )}
          </div>

          <div className="flex items-center gap-2">
            <span className="hidden text-[11px] sm:inline">
              Enter 发送 · Shift+Enter 换行
            </span>
            <button
              type="submit"
              disabled={!input.trim()}
              aria-label="发送消息"
              className={cn(
                "flex h-7 w-7 items-center justify-center rounded-lg transition-all cursor-pointer",
                input.trim()
                  ? "bg-[var(--accent-primary)] text-[var(--accent-primary-fg)] hover:opacity-90"
                  : "bg-[var(--bg-elevated)] text-[var(--fg-muted)] cursor-not-allowed opacity-50"
              )}
            >
              <ArrowUp className="h-4 w-4" strokeWidth={2} />
            </button>
          </div>
        </div>
      </form>
    </div>
  );
}
