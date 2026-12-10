import { useState } from "react";
import { Check, CheckCircle2, Code2, Copy, Eye, FileText, TriangleAlert } from "lucide-react";
import { cn } from "@/lib/utils";
import { MarkdownView } from "@/components/ui/MarkdownView";
import type { PlanBoardSnapshot } from "@/types/neural";
import { estimateTokens, formatBytes } from "./boardHelpers";

export function BoardProjectionView({
  board,
  compact = false,
}: {
  board: PlanBoardSnapshot;
  compact?: boolean;
}) {
  const [mode, setMode] = useState<"source" | "rendered">(compact ? "source" : "rendered");
  const [copiedPath, setCopiedPath] = useState(false);
  const [copiedBody, setCopiedBody] = useState(false);

  const tokens = estimateTokens(board.board_markdown);

  const copyText = async (value: string, setter: (v: boolean) => void) => {
    try {
      await navigator.clipboard.writeText(value);
      setter(true);
      window.setTimeout(() => setter(false), 1600);
    } catch {
      // Clipboard unavailable
    }
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-2">
        <div className="flex min-w-0 items-center gap-2">
          <FileText className="size-3.5 shrink-0 text-[var(--accent-neural)]" aria-hidden="true" />
          <code className="truncate font-mono text-[11px] text-[var(--fg-primary)]" title={board.board_path}>
            {board.board_path}
          </code>
          <button
            type="button"
            onClick={() => void copyText(board.board_path, setCopiedPath)}
            className="inline-flex shrink-0 cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-[10px] text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)]"
            title="复制 board.md 路径"
          >
            {copiedPath ? <Check className="size-3 text-[var(--status-ok)]" /> : <Copy className="size-3" />}
            {copiedPath ? "已复制" : "路径"}
          </button>
        </div>

        <div className="flex items-center gap-1.5">
          <span className="font-mono text-[11px] text-[var(--fg-muted)]">
            {formatBytes(board.board_bytes)} (~{tokens} tok)
          </span>
          <div className="inline-flex rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-0.5">
            <button
              type="button"
              onClick={() => setMode("rendered")}
              className={cn(
                "inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-[11px] transition",
                mode === "rendered"
                  ? "bg-[var(--bg-surface)] font-medium text-[var(--fg-primary)] shadow-2xs"
                  : "text-[var(--fg-secondary)]"
              )}
            >
              <Eye className="size-3" aria-hidden="true" />
              渲染
            </button>
            <button
              type="button"
              onClick={() => setMode("source")}
              className={cn(
                "inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-[11px] transition",
                mode === "source"
                  ? "bg-[var(--bg-surface)] font-medium text-[var(--fg-primary)] shadow-2xs"
                  : "text-[var(--fg-secondary)]"
              )}
            >
              <Code2 className="size-3" aria-hidden="true" />
              源码
            </button>
          </div>
          {!compact && (
            <button
              type="button"
              onClick={() => void copyText(board.board_markdown, setCopiedBody)}
              className="inline-flex cursor-pointer items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1 text-[11px] text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)]"
            >
              {copiedBody ? <Check className="size-3 text-[var(--status-ok)]" /> : <Copy className="size-3" />}
              {copiedBody ? "已复制 Markdown" : "复制全文"}
            </button>
          )}
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3">
        {mode === "source" ? (
          <pre className="whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed text-[var(--fg-primary)]">
            {board.board_markdown}
          </pre>
        ) : (
          <MarkdownView text={board.board_markdown} variant="compact" />
        )}
      </div>

      <div className="flex items-center justify-between gap-2 text-[11px]">
        {board.board_in_sync ? (
          <span className="inline-flex items-center gap-1 text-[var(--status-ok)]">
            <CheckCircle2 className="size-3.5" aria-hidden="true" />
            协作文档已同步
          </span>
        ) : (
          <span className="inline-flex items-center gap-1 text-[var(--status-warn)]">
            <TriangleAlert className="size-3.5" aria-hidden="true" />
            正在展示最新实时状态
          </span>
        )}
        <span className="text-[var(--fg-muted)]">仅本次协作专员可见</span>
      </div>
    </div>
  );
}
