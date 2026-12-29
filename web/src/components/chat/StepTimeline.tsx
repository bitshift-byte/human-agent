import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import { Brain, Check, ChevronDown, Copy } from "lucide-react";
import { TIMELINE_STATUS, type TimelineEntry } from "@/components/chat/specialistHelpers";
import { MarkdownView } from "@/components/ui/MarkdownView";
import { cn, formatShortTime } from "@/lib/utils";

const AUTO_COLLAPSE_DELAY_MS = 900;

function formatDuration(ms?: number): string {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return "";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

function countOutputLines(text: string): number {
  if (!text) return 0;
  return text.split("\n").length;
}

function CopySnippetButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);

  const onCopy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    } catch {
      // Ignore clipboard failures in restricted environments.
    }
  };

  return (
    <button
      type="button"
      onClick={() => void onCopy()}
      aria-label={copied ? `已复制${label}` : `复制${label}`}
      title={copied ? "已复制" : `复制${label}`}
      className={cn(
        "inline-flex h-5 cursor-pointer items-center gap-1 rounded px-1.5 text-[10.5px] font-medium text-[var(--fg-muted)] transition-[opacity,background-color,color] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] hover:opacity-100 focus-visible:opacity-100 focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]",
        copied ? "opacity-100" : "opacity-65"
      )}
    >
      {copied ? (
        <Check className="size-3 text-[var(--status-ok)]" aria-hidden="true" />
      ) : (
        <Copy className="size-3" aria-hidden="true" />
      )}
      <span>{copied ? "已复制" : "复制"}</span>
    </button>
  );
}

function FormattedToolInput({ text }: { text: string }) {
  const lines = text.split("\n");
  return (
    <div className="max-h-36 space-y-0.5 overflow-y-auto font-mono text-[11px] leading-relaxed [overflow-wrap:anywhere]">
      {lines.map((line, idx) => {
        const match = /^([a-zA-Z_][\w-]{0,40}):\s?(.*)$/.exec(line);
        if (match) {
          return (
            <div key={`${idx}-${match[1]}`} className="whitespace-pre-wrap">
              <span className="text-[var(--fg-muted)]">{match[1]}:</span>{" "}
              <span className="text-[var(--fg-primary)]">{match[2]}</span>
            </div>
          );
        }
        return (
          <div key={idx} className="whitespace-pre-wrap text-[var(--fg-secondary)]">
            {line}
          </div>
        );
      })}
    </div>
  );
}

function InlineThinkingEntry({
  text,
  active,
  time,
  ts,
  hasAnyTime,
  showTime,
}: {
  text: string;
  active: boolean;
  time: string;
  ts: string;
  hasAnyTime: boolean;
  showTime: boolean;
}) {
  const [open, setOpen] = useState(active);
  const userToggledRef = useRef(false);
  const prevActiveRef = useRef(active);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const prev = prevActiveRef.current;
    prevActiveRef.current = active;
    if (!prev && active) {
      userToggledRef.current = false;
      setOpen(true);
    } else if (prev && !active && !userToggledRef.current) {
      setOpen(false);
    }
  }, [active]);

  useEffect(() => {
    if (active && open && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [active, open, text]);

  return (
    <li className="my-1 min-w-0">
      <div className="flex min-w-0 items-center gap-2 py-[3px] text-[13px] leading-5">
        <Brain
          className={cn(
            "size-3.5 shrink-0 text-[var(--accent-primary)]",
            active && "motion-safe:animate-pulse"
          )}
          aria-hidden="true"
        />
        <button
          type="button"
          aria-expanded={open}
          onClick={() => {
            userToggledRef.current = true;
            setOpen((v) => !v);
          }}
          className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 rounded-md px-1 -mx-1 py-0.5 text-left transition-colors hover:bg-[var(--bg-hover)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]"
        >
          <span className={cn("shrink-0 font-medium text-[var(--fg-muted)]", active && "text-shimmer")}>
            {active ? "正在思考…" : "已思考"}
          </span>
          <span className="font-mono text-[11px] tabular-nums text-[var(--fg-muted)]/85">
            · {text.length} 字
          </span>
          <span className="ml-auto flex shrink-0 items-center gap-2 self-center">
            {hasAnyTime && (showTime ? (
              <time dateTime={ts} className="w-9 text-right text-[11px] tabular-nums text-[var(--fg-muted)]">
                {time}
              </time>
            ) : (
              <span className="w-9 shrink-0" aria-hidden="true" />
            ))}
            <span className="grid size-4 place-items-center text-[var(--fg-muted)]">
              <ChevronDown
                className={cn("size-3.5 transition-transform duration-150", open && "rotate-180")}
                aria-hidden="true"
              />
            </span>
          </span>
        </button>
      </div>
      <AnimatePresence initial={false}>
        {open && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.16, ease: "easeOut" }}
            className="overflow-hidden"
          >
            <div
              ref={scrollRef}
              className="thinking-prose mb-2 ml-[22px] mt-1 max-h-52 overflow-y-auto whitespace-pre-wrap break-words rounded-r-xl border-l-2 border-[var(--border-strong)]/80 bg-[var(--bg-recessed)]/70 px-3 py-2 text-[12.5px] leading-[1.68] text-[var(--fg-secondary)] [overflow-wrap:anywhere]"
            >
              {text}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </li>
  );
}

/**
 * Execution log shared by the thread card and the side panel.
 * Preference A: each tool expands while running, displays structured input/output,
 * and auto-collapses after output finishes (or when the next tool begins).
 * Manual toggles always override automatic collapse.
 */
export function StepTimeline({
  entries,
  wrapDetails = false,
  showBulkToggle = true,
  headerTitle,
}: {
  entries: TimelineEntry[];
  wrapDetails?: boolean;
  showBulkToggle?: boolean;
  headerTitle?: string;
}) {
  const [openMap, setOpenMap] = useState<Record<string, boolean>>({});
  const userToggledRef = useRef<Set<string>>(new Set());
  const prevStatusRef = useRef<Map<string, TimelineEntry["status"]>>(new Map());
  const collapseTimersRef = useRef<Map<string, number>>(new Map());

  useEffect(() => {
    const prevStatuses = prevStatusRef.current;
    const timers = collapseTimersRef.current;
    const hasNewerRunning = new Map<string, boolean>();
    let seenRunning = false;
    for (let i = entries.length - 1; i >= 0; i--) {
      const entry = entries[i];
      hasNewerRunning.set(entry.id, seenRunning);
      if (entry.status === "running") seenRunning = true;
    }

    const updates: Record<string, boolean> = {};
    let changed = false;

    for (const entry of entries) {
      const prev = prevStatuses.get(entry.id);
      prevStatuses.set(entry.id, entry.status);
      const userLocked = userToggledRef.current.has(entry.id);
      const hasIO = Boolean(entry.input || entry.output);

      if (entry.status === "running") {
        if (timers.has(entry.id)) {
          window.clearTimeout(timers.get(entry.id));
          timers.delete(entry.id);
        }
        if (!userLocked && prev !== "running") {
          updates[entry.id] = true;
          changed = true;
        }
      } else if (entry.status === "error" && hasIO) {
        if (timers.has(entry.id)) {
          window.clearTimeout(timers.get(entry.id));
          timers.delete(entry.id);
        }
        if (!userLocked && prev === "running") {
          updates[entry.id] = true;
          changed = true;
        }
      } else if (entry.status === "done" && prev === "running" && !userLocked) {
        if (hasNewerRunning.get(entry.id)) {
          updates[entry.id] = false;
          changed = true;
        } else if (!timers.has(entry.id)) {
          const id = entry.id;
          const timer = window.setTimeout(() => {
            timers.delete(id);
            if (!userToggledRef.current.has(id)) {
              setOpenMap((curr) => (curr[id] === false ? curr : { ...curr, [id]: false }));
            }
          }, AUTO_COLLAPSE_DELAY_MS);
          timers.set(id, timer);
        }
      } else if (entry.status === "done" && hasNewerRunning.get(entry.id) && !userLocked) {
        if (timers.has(entry.id)) {
          window.clearTimeout(timers.get(entry.id));
          timers.delete(entry.id);
        }
        updates[entry.id] = false;
        changed = true;
      }
    }

    if (changed) {
      setOpenMap((curr) => ({ ...curr, ...updates }));
    }
  }, [entries]);

  useEffect(() => {
    const timers = collapseTimersRef.current;
    return () => {
      for (const timer of timers.values()) {
        window.clearTimeout(timer);
      }
      timers.clear();
    };
  }, []);

  const toolCount = entries.filter((e) => e.kind !== "note" && e.kind !== "thinking").length;
  const displayedStepCount = toolCount > 0 ? toolCount : entries.length;
  const expandableEntries = entries.filter(
    (e) => e.kind !== "note" && e.kind !== "thinking" && Boolean(e.input || e.output || e.status === "running")
  );
  const allExpanded =
    expandableEntries.length > 0 &&
    expandableEntries.every((e) => openMap[e.id] ?? e.status === "running");
  const hasAnyTime = entries.some((entry, index) => {
    const time = formatShortTime(entry.ts);
    return Boolean(time) && time !== formatShortTime(entries[index - 1]?.ts);
  });

  const toggleEntry = (id: string, currentlyOpen: boolean) => {
    userToggledRef.current.add(id);
    const timer = collapseTimersRef.current.get(id);
    if (timer !== undefined) {
      window.clearTimeout(timer);
      collapseTimersRef.current.delete(id);
    }
    setOpenMap((curr) => ({ ...curr, [id]: !currentlyOpen }));
  };

  const toggleAll = () => {
    const targetOpen = !allExpanded;
    const next: Record<string, boolean> = {};
    for (const entry of expandableEntries) {
      userToggledRef.current.add(entry.id);
      const timer = collapseTimersRef.current.get(entry.id);
      if (timer !== undefined) {
        window.clearTimeout(timer);
        collapseTimersRef.current.delete(entry.id);
      }
      next[entry.id] = targetOpen;
    }
    setOpenMap((curr) => ({ ...curr, ...next }));
  };

  return (
    <div className="space-y-1.5">
      {headerTitle ? (
        <div className="flex items-center justify-between gap-2 pb-0.5">
          <h4 className="text-xs font-medium text-[var(--fg-secondary)]">{headerTitle}</h4>
          <div className="flex items-center gap-2 text-xs text-[var(--fg-muted)]">
            <span className="tabular-nums">{displayedStepCount} 步</span>
            {showBulkToggle && expandableEntries.length >= 2 && (
              <>
                <span className="h-3 w-px bg-[var(--border-subtle)]" aria-hidden="true" />
                <button
                  type="button"
                  onClick={toggleAll}
                  className="cursor-pointer rounded-full px-2 py-0.5 text-[11px] text-[var(--fg-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]"
                >
                  {allExpanded ? "收起全部" : "展开全部"}
                </button>
              </>
            )}
          </div>
        </div>
      ) : (
        showBulkToggle && expandableEntries.length >= 2 && (
          <div className="flex justify-end pb-0.5">
            <button
              type="button"
              onClick={toggleAll}
              className="cursor-pointer rounded-full px-2 py-0.5 text-[11px] text-[var(--fg-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]"
            >
              {allExpanded ? "收起全部" : "展开全部"}
            </button>
          </div>
        )
      )}
      <ol className="space-y-0.5">
        {entries.map((entry, index) => {
          const { id, kind, status, title, detail, text, input, output, duration_ms, ts } = entry;
          const time = formatShortTime(ts);
          const showTime = Boolean(time) && time !== formatShortTime(entries[index - 1]?.ts);
          const noteText = text || title;
          if (kind === "thinking" && text) {
            return (
              <InlineThinkingEntry
                key={id}
                text={text}
                active={status === "running"}
                time={time}
                ts={ts ?? ""}
                hasAnyTime={hasAnyTime}
                showTime={showTime}
              />
            );
          }
          if (kind === "note" && noteText) {
            return (
              <li key={id} className="my-1.5 min-w-0">
                <div className="flex items-start gap-2 border-l-2 border-[var(--border-strong)]/60 py-1 pl-3">
                  <div className="min-w-0 flex-1">
                    <MarkdownView
                      text={noteText}
                      variant="compact"
                      allowImages={false}
                      className="text-[13px] leading-[1.68] text-[var(--fg-primary)]"
                    />
                  </div>
                  {hasAnyTime && showTime && (
                    <time dateTime={ts} className="mt-0.5 w-9 shrink-0 text-right text-[11px] tabular-nums text-[var(--fg-muted)]">
                      {time}
                    </time>
                  )}
                </div>
              </li>
            );
          }
          const { label, Icon, color } = TIMELINE_STATUS[status];
          const durationText = formatDuration(duration_ms);
          const extra = detail && detail !== title ? detail : "";
          const expandable = Boolean(input || output || status === "running");
          const isOpen = expandable ? (openMap[id] ?? status === "running") : false;
          const lineCount = output ? countOutputLines(output) : 0;

          return (
            <li key={id} className="min-w-0">
              <div className="flex min-w-0 items-center gap-2 py-[3px] text-[13px] leading-5">
                <Icon className={cn("size-3.5 shrink-0", color)} aria-hidden="true" />
                {expandable ? (
                  <button
                    type="button"
                    aria-expanded={isOpen}
                    onClick={() => toggleEntry(id, isOpen)}
                    className={cn(
                      "flex min-w-0 flex-1 cursor-pointer items-baseline gap-2 rounded-md px-1 -mx-1 py-0.5 text-left transition-colors hover:bg-[var(--bg-hover)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]"
                    )}
                  >
                    <span className="shrink-0 font-medium text-[var(--fg-primary)]">
                      <span className="sr-only">{label}，</span>
                      {title}
                    </span>
                    {extra && (
                      <span
                        title={wrapDetails ? undefined : extra}
                        className={cn(
                          "font-mono text-xs text-[var(--fg-muted)]",
                          wrapDetails ? "whitespace-pre-wrap [overflow-wrap:anywhere]" : "min-w-0 flex-1 truncate"
                        )}
                      >
                        {extra}
                      </span>
                    )}
                    <span className="ml-auto flex shrink-0 items-center gap-2 self-center">
                      {durationText && (
                        <span className="font-mono text-[10.5px] tabular-nums text-[var(--fg-muted)]/85">
                          {durationText}
                        </span>
                      )}
                      {hasAnyTime && (showTime ? (
                        <time dateTime={ts} className="w-9 text-right text-[11px] tabular-nums text-[var(--fg-muted)]">
                          {time}
                        </time>
                      ) : (
                        <span className="w-9 shrink-0" aria-hidden="true" />
                      ))}
                      <span className="grid size-4 place-items-center text-[var(--fg-muted)]">
                        <ChevronDown
                          className={cn(
                            "size-3.5 transition-transform duration-150",
                            isOpen && "rotate-180"
                          )}
                          aria-hidden="true"
                        />
                      </span>
                    </span>
                  </button>
                ) : (
                  <div className="flex min-w-0 flex-1 items-baseline gap-2 py-0.5">
                    <span className="shrink-0">
                      <span className="sr-only">{label}，</span>
                      {title}
                    </span>
                    {extra && (
                      <span
                        title={wrapDetails ? undefined : extra}
                        className={cn(
                          "font-mono text-xs text-[var(--fg-muted)]",
                          wrapDetails ? "whitespace-pre-wrap [overflow-wrap:anywhere]" : "min-w-0 flex-1 truncate"
                        )}
                      >
                        {extra}
                      </span>
                    )}
                    <span className="ml-auto flex shrink-0 items-center gap-2 self-center">
                      {durationText && (
                        <span className="font-mono text-[10.5px] tabular-nums text-[var(--fg-muted)]/85">
                          {durationText}
                        </span>
                      )}
                      {hasAnyTime && (showTime ? (
                        <time dateTime={ts} className="w-9 text-right text-[11px] tabular-nums text-[var(--fg-muted)]">
                          {time}
                        </time>
                      ) : (
                        <span className="w-9 shrink-0" aria-hidden="true" />
                      ))}
                      {expandableEntries.length > 0 && <span className="size-4 shrink-0" aria-hidden="true" />}
                    </span>
                  </div>
                )}
              </div>

              <AnimatePresence initial={false}>
                {isOpen && (
                  <motion.div
                    initial={{ height: 0, opacity: 0 }}
                    animate={{ height: "auto", opacity: 1 }}
                    exit={{ height: 0, opacity: 0 }}
                    transition={{ duration: 0.16, ease: "easeOut" }}
                    className="overflow-hidden"
                  >
                    <div className="mb-2 ml-[22px] mt-1 divide-y divide-[var(--border-subtle)] rounded-xl bg-[var(--bg-recessed)]/85 ring-1 ring-inset ring-[var(--border-subtle)]/75 text-[11.5px]">
                      {input && (
                        <div className="space-y-1 px-3 py-2">
                          <div className="flex items-center justify-between gap-2">
                            <span className="text-[10.5px] font-semibold tracking-wide text-[var(--fg-muted)]">
                              输入
                            </span>
                            <CopySnippetButton text={input} label="输入" />
                          </div>
                          <FormattedToolInput text={input} />
                        </div>
                      )}
                      <div className="space-y-1 px-3 py-2">
                        <div className="flex items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <span className="text-[10.5px] font-semibold tracking-wide text-[var(--fg-muted)]">
                              输出
                            </span>
                            {status === "error" && (
                              <span className="rounded bg-[var(--status-danger-soft)] px-1.5 py-0.5 text-[10px] font-medium leading-none text-[var(--status-danger-ink)]">
                                调用失败
                              </span>
                            )}
                            {output && lineCount > 0 && (
                              <span className="font-mono text-[10px] tabular-nums text-[var(--fg-muted)]">
                                {lineCount} 行
                              </span>
                            )}
                          </div>
                          {output && <CopySnippetButton text={output} label="输出" />}
                        </div>
                        {output ? (
                          <pre
                            className={cn(
                              "max-h-52 overflow-y-auto whitespace-pre-wrap break-words font-mono text-[11px] leading-relaxed [overflow-wrap:anywhere]",
                              status === "error" ? "text-[var(--status-danger-ink)]" : "text-[var(--fg-primary)]"
                            )}
                          >
                            {output}
                          </pre>
                        ) : status === "running" ? (
                          <p className="inline-flex items-center gap-1.5 text-[11px] text-[var(--fg-muted)]">
                            <span className="size-1.5 rounded-full bg-[var(--accent-primary)] motion-safe:animate-pulse" aria-hidden="true" />
                            <span>执行中…</span>
                          </p>
                        ) : (
                          <p className="text-[11px] text-[var(--fg-muted)]">无文本输出</p>
                        )}
                      </div>
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </li>
          );
        })}
      </ol>
    </div>
  );
}
