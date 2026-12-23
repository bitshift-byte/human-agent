import { useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  AlertTriangle,
  Brain,
  Check,
  ChevronDown,
  Copy,
  HelpCircle,
  Loader2,
  PanelRightOpen,
  ShieldAlert,
  Square,
} from "lucide-react";
import { ArtifactGallery } from "@/components/chat/ArtifactGallery";
import {
  ElapsedTime,
  STATUS,
  TIMELINE_STATUS,
  getAutomaticStep,
  getLegacyTimeline,
  getTaskResult,
} from "@/components/chat/specialistHelpers";
import { MarkdownView } from "@/components/ui/MarkdownView";
import { Badge, Button } from "@/components/ui/primitives";
import { cn, formatShortTime } from "@/lib/utils";
import { useNeuralStore } from "@/store/useNeuralStore";
import type { ActiveTaskItem, ConversationTurn, TaskFeedItem, TaskStep } from "@/types/neural";

const NO_STEPS: TaskStep[] = [];
const NO_FEED: TaskFeedItem[] = [];
const NO_ARTIFACTS: string[] = [];

const AUTO_CLOSE_STATUSES = new Set(["completed", "cancelled", "rejected", "interrupted"]);

function isTaskActive(status: string): boolean {
  return status === "running" || status === "held" || status === "needs_input";
}

function summarizeLine(text: string): string {
  return text.split(/\r?\n/, 1)[0].replace(/^\s*#{1,6}\s+/, "").trim();
}

export function SpecialistInlineCard({
  task,
  turn,
}: {
  task: ActiveTaskItem;
  turn: ConversationTurn;
}) {
  const drafts = useNeuralStore((s) => s.taskDrafts[task.task_id]);
  const liveThinking = useNeuralStore((s) => s.taskThinking[task.task_id]);
  const openSpecialistTask = useNeuralStore((s) => s.openSpecialistTask);
  const openBoard = useNeuralStore((s) => s.openBoard);
  const cancelTask = useNeuralStore((s) => s.cancelTask);
  const pushToast = useNeuralStore((s) => s.pushToast);

  const active = isTaskActive(task.status);
  const running = task.status === "running";
  const [expanded, setExpanded] = useState<boolean>(active);
  const [selectedStepId, setSelectedStepId] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [copiedOutput, setCopiedOutput] = useState(false);

  const prevStatusRef = useRef<string>(task.status);
  const userToggledRef = useRef(false);
  const autoCloseTimerRef = useRef<number | null>(null);
  const timelineScrollRef = useRef<HTMLDivElement | null>(null);
  const thinkingScrollRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const prev = prevStatusRef.current;
    prevStatusRef.current = task.status;
    if (prev === task.status) return;

    if (autoCloseTimerRef.current !== null) {
      window.clearTimeout(autoCloseTimerRef.current);
      autoCloseTimerRef.current = null;
    }

    const wasActive = isTaskActive(prev);
    const nowActive = isTaskActive(task.status);

    if (!wasActive && nowActive) {
      userToggledRef.current = false;
      setExpanded(true);
    } else if (wasActive && AUTO_CLOSE_STATUSES.has(task.status)) {
      userToggledRef.current = false;
      autoCloseTimerRef.current = window.setTimeout(() => {
        autoCloseTimerRef.current = null;
        if (!userToggledRef.current) {
          setExpanded(false);
        }
      }, 350);
    }
  }, [task.status]);

  useEffect(() => {
    return () => {
      if (autoCloseTimerRef.current !== null) {
        window.clearTimeout(autoCloseTimerRef.current);
      }
    };
  }, []);

  const steps = task.step_details ?? NO_STEPS;
  const feed = task.feed ?? NO_FEED;
  const isOrchestration = steps.length > 0;
  const automaticStep = useMemo(() => getAutomaticStep(steps, feed), [steps, feed]);
  const effectiveStepId =
    selectedStepId !== null
      ? selectedStepId || undefined
      : running
      ? automaticStep?.step_id
      : undefined;
  const currentStep = effectiveStepId
    ? steps.find((s) => s.step_id === effectiveStepId)
    : undefined;

  const entries = useMemo(() => {
    if (feed.length > 0) {
      return currentStep
        ? feed.filter((item) => item.step_id === currentStep.step_id)
        : feed;
    }
    return getLegacyTimeline(task, currentStep);
  }, [feed, task, currentStep]);

  const taskResult = getTaskResult(task, turn);
  const resultText = currentStep
    ? task.step_outputs?.[currentStep.step_id] ?? ""
    : taskResult;
  const draftText = resultText ? "" : drafts?.[currentStep?.step_id ?? ""] ?? "";
  const displayedAnswer = resultText || draftText;
  const isAnswerStreaming = Boolean(!resultText && draftText && running);
  const replyAlreadyShownBelow = Boolean(
    !running &&
      !currentStep &&
      task.status !== "failed" &&
      displayedAnswer.trim() &&
      turn.extraReplies?.some(
        (reply) =>
          reply.task_id === task.task_id &&
          !reply.approval_id &&
          (reply.preview_text ?? reply.text).trim() === displayedAnswer.trim()
      )
  );

  const thinkingText = currentStep
    ? liveThinking?.[currentStep.step_id] || task.step_thinking?.[currentStep.step_id] || ""
    : liveThinking?.[""] || task.thinking_text || "";

  const paths = task.artifact_paths ?? NO_ARTIFACTS;
  const artifactIndexes = currentStep
    ? paths.flatMap((path, index) => (currentStep.artifact_paths?.includes(path) ? [index] : []))
    : undefined;
  const displayedPaths = artifactIndexes?.map((index) => paths[index]) ?? paths;

  const followups = task.followup_timeline ?? [];
  const hasFollowups = followups.some((attempt) => attempt.round > 0);
  const statusMeta = STATUS[task.status] ?? { label: task.status, tone: "neutral" as const };
  const started = Date.parse(task.started_at ?? "");
  const stepCount = isOrchestration ? steps.length : entries.length;

  useEffect(() => {
    if (!expanded || !running) return;
    if (timelineScrollRef.current) {
      timelineScrollRef.current.scrollTop = timelineScrollRef.current.scrollHeight;
    }
  }, [expanded, running, entries.length, entries.at(-1)?.status]);

  useEffect(() => {
    if (!expanded || !running || !thinkingText) return;
    if (thinkingScrollRef.current) {
      thinkingScrollRef.current.scrollTop = thinkingScrollRef.current.scrollHeight;
    }
  }, [expanded, running, thinkingText]);

  const latestTool = running ? feed.at(-1) : undefined;
  const headerSummary = latestTool
    ? [latestTool.title, latestTool.detail].filter(Boolean).join(" · ")
    : task.status === "completed"
    ? summarizeLine(task.one_line_status || taskResult) || "已完成"
    : summarizeLine(task.one_line_status) || statusMeta.label;

  const iconClass = "h-3.5 w-3.5 shrink-0";
  const statusIcon = running ? (
    <Loader2 aria-hidden className={cn(iconClass, "motion-safe:animate-spin text-[var(--accent-primary)]")} />
  ) : task.status === "completed" ? (
    <Check aria-hidden className={cn(iconClass, "text-[var(--status-ok)]")} />
  ) : task.status === "held" ? (
    <ShieldAlert aria-hidden className={cn(iconClass, "text-[var(--status-warn)]")} />
  ) : task.status === "needs_input" ? (
    <HelpCircle aria-hidden className={cn(iconClass, "text-[var(--status-warn)]")} />
  ) : (
    <AlertTriangle aria-hidden className={cn(iconClass, "text-[var(--status-danger)]")} />
  );

  const toggleExpanded = () => {
    userToggledRef.current = true;
    if (autoCloseTimerRef.current !== null) {
      window.clearTimeout(autoCloseTimerRef.current);
      autoCloseTimerRef.current = null;
    }
    setExpanded((v) => !v);
  };

  const copyAnswer = async () => {
    if (!displayedAnswer) return;
    try {
      await navigator.clipboard.writeText(displayedAnswer);
      setCopiedOutput(true);
      pushToast("已复制专员回答", "ok");
      window.setTimeout(() => setCopiedOutput(false), 1500);
    } catch {
      // Ignore clipboard failure
    }
  };

  const stopTask = async (e: React.MouseEvent | React.KeyboardEvent) => {
    e.stopPropagation();
    if (stopping) return;
    setStopping(true);
    try {
      await cancelTask(task.task_id);
    } finally {
      setStopping(false);
    }
  };

  const hasThinkingFallback =
    !thinkingText && running && !displayedAnswer && Boolean(task.one_line_status);

  return (
    <section
      data-specialist-task-id={task.task_id}
      data-specialist-expanded={expanded ? "true" : "false"}
      className={cn(
        "overflow-hidden rounded-2xl border bg-[var(--bg-surface)] shadow-[var(--shadow-card)] transition-colors duration-150",
        running
          ? "live-scanline border-[var(--accent-primary)]/45 border-l-2 border-l-[var(--accent-primary)]"
          : task.status === "completed"
          ? "border-[var(--border-subtle)] border-l-2 border-l-[var(--status-ok)] hover:border-[var(--border-strong)]"
          : task.status === "held" || task.status === "needs_input"
          ? "border-[var(--status-warn)]/40 border-l-2 border-l-[var(--status-warn)]"
          : task.status === "failed" || task.status === "rejected"
          ? "border-[var(--status-danger)]/40 border-l-2 border-l-[var(--status-danger)]"
          : "border-[var(--border-subtle)] hover:border-[var(--border-strong)]"
      )}
    >
      {/* Persistent Accordion Header (actions sit outside <button> for valid HTML/a11y) */}
      <div className="group flex w-full min-w-0 items-center gap-1 pr-2 transition-colors hover:bg-[var(--bg-sidebar)]/60">
        <button
          type="button"
          aria-expanded={expanded}
          onClick={toggleExpanded}
          className="flex min-w-0 flex-1 items-center gap-2.5 py-2.5 pl-3.5 pr-1 text-left text-xs focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)] cursor-pointer"
        >
          {statusIcon}
          <span className="min-w-0 shrink-0 truncate text-[13px] font-semibold text-[var(--fg-primary)]">
            {task.organ_status === "trial" ? "试用专员 · " : ""}
            {task.organ_name}
          </span>
          <Badge tone={statusMeta.tone} pulse={running} className="shrink-0">
            {statusMeta.label}
          </Badge>
          {hasFollowups && (
            <span className="shrink-0 rounded-full bg-[var(--bg-elevated)] px-2 py-0.5 text-[10px] font-medium text-[var(--fg-secondary)]">
              已追派
            </span>
          )}
          <span className="min-w-0 flex-1 truncate text-[12px] text-[var(--fg-secondary)]">
            {headerSummary}
          </span>

          {running && Number.isFinite(started) && <ElapsedTime key={started} started={started} />}

          {!expanded && stepCount > 0 && (
            <span className="hidden shrink-0 font-mono text-[11px] tabular-nums text-[var(--fg-muted)] sm:inline">
              {stepCount} 步
            </span>
          )}
          {!expanded && displayedPaths.length > 0 && (
            <span className="hidden shrink-0 font-mono text-[11px] tabular-nums text-[var(--status-ok)] sm:inline">
              {displayedPaths.length} 产物
            </span>
          )}
        </button>

        <div className="flex shrink-0 items-center gap-1">
          {(running || task.status === "held") && (
            <button
              type="button"
              aria-label="停止任务"
              onClick={(e) => void stopTask(e)}
              className="inline-flex shrink-0 items-center gap-1 rounded-md border border-[var(--status-danger)]/30 bg-[var(--status-danger-soft)] px-2 py-0.5 text-[11px] font-medium text-[var(--status-danger-ink)] hover:opacity-90 cursor-pointer"
            >
              <Square className="h-2.5 w-2.5 fill-current" />
              <span>{stopping ? "停止中" : "停止"}</span>
            </button>
          )}

          {isOrchestration && (
            <button
              type="button"
              onClick={() => openBoard(task.task_id, false)}
              className="hidden shrink-0 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2 py-0.5 text-[11px] font-medium text-[var(--fg-primary)] transition hover:border-[var(--accent-primary)] hover:text-[var(--accent-primary)] sm:inline-flex cursor-pointer"
            >
              协作看板
            </button>
          )}

          <button
            type="button"
            title="在右侧工作台展开"
            aria-label="在右侧工作台展开"
            onClick={() => openSpecialistTask(task.task_id)}
            className="hidden rounded-md p-1 text-[var(--fg-muted)] transition hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] sm:inline-flex cursor-pointer"
          >
            <PanelRightOpen className="size-3.5" aria-hidden="true" />
          </button>

          <button
            type="button"
            aria-label={expanded ? "收起专员过程" : "展开专员过程"}
            onClick={toggleExpanded}
            className="inline-flex shrink-0 items-center gap-0.5 rounded-md px-1.5 py-1 text-[11.5px] font-medium text-[var(--fg-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] cursor-pointer"
          >
            <span className="hidden sm:inline">{expanded ? "收起" : "展开"}</span>
            <ChevronDown
              className={cn(
                "size-4 transition-transform duration-200",
                expanded && "rotate-180"
              )}
              aria-hidden="true"
            />
          </button>
        </div>
      </div>

      {/* Expandable Inline Live Body */}
      <AnimatePresence initial={false}>
        {expanded && (
          <motion.div
            key="body"
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.22, ease: "easeOut" }}
            className="overflow-hidden border-t border-[var(--border-subtle)] bg-[var(--bg-sidebar)]/40"
          >
            <div className="space-y-3 p-3.5 text-xs">
              {/* Orchestration step switcher pills */}
              {isOrchestration && (
                <div className="flex flex-wrap items-center gap-1.5" aria-label="编排步骤">
                  <button
                    type="button"
                    onClick={() => setSelectedStepId("")}
                    className={cn(
                      "rounded-full border px-2.5 py-1 text-[11px] font-medium transition cursor-pointer",
                      !currentStep
                        ? "border-[var(--accent-primary)]/45 bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)]"
                        : "border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                    )}
                  >
                    总览
                  </button>
                  {steps.map((step, idx) => {
                    const activeStep = currentStep?.step_id === step.step_id;
                    const stepTone =
                      step.status === "completed"
                        ? "text-[var(--status-ok)]"
                        : step.status === "running"
                        ? "text-[var(--accent-primary)]"
                        : step.status === "failed"
                        ? "text-[var(--status-danger)]"
                        : "text-[var(--fg-muted)]";
                    return (
                      <button
                        key={step.step_id}
                        type="button"
                        onClick={() => setSelectedStepId(step.step_id)}
                        className={cn(
                          "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-medium transition cursor-pointer",
                          activeStep
                            ? "border-[var(--accent-primary)]/45 bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)]"
                            : "border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                        )}
                      >
                        <span className={cn("font-mono text-[10px]", stepTone)}>
                          {idx + 1}.
                        </span>
                        <span className="max-w-[140px] truncate">{step.organ_name}</span>
                      </button>
                    );
                  })}
                </div>
              )}

              {/* Thinking / Reasoning Block */}
              {(thinkingText || hasThinkingFallback) && (
                <section
                  aria-label="思考过程"
                  className="rounded-xl border border-[var(--border-subtle)] border-l-2 border-l-[var(--accent-primary)]/60 bg-[var(--bg-recessed)]/75 px-3 py-2.5 space-y-1.5"
                >
                  <div className="flex items-center justify-between gap-2 text-[11px]">
                    <span className="inline-flex items-center gap-1.5 font-medium text-[var(--fg-secondary)]">
                      <Brain
                        className={cn(
                          "size-3.5 text-[var(--accent-primary)]",
                          running && !displayedAnswer && "motion-safe:animate-pulse"
                        )}
                        aria-hidden="true"
                      />
                      <span>{running && !displayedAnswer ? "正在思考…" : "思考过程"}</span>
                    </span>
                    {thinkingText && (
                      <span className="font-mono text-[10px] text-[var(--fg-muted)] tabular-nums">
                        {thinkingText.length} 字
                      </span>
                    )}
                  </div>
                  <div
                    ref={thinkingScrollRef}
                    className="max-h-44 overflow-y-auto whitespace-pre-wrap break-words text-[11.5px] leading-relaxed text-[var(--fg-secondary)]"
                  >
                    {thinkingText || task.one_line_status}
                  </div>
                </section>
              )}

              {/* Follow-up & Supervisor review timeline */}
              {hasFollowups && (
                <section
                  aria-label="大脑复核与追派"
                  className="space-y-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2.5"
                >
                  <h4 className="text-[11px] font-semibold text-[var(--fg-primary)]">复核与追派</h4>
                  <ol className="space-y-1.5 border-l border-[var(--border-subtle)] pl-2.5">
                    {followups.map((attempt) => (
                      <li key={attempt.round} className="space-y-0.5 text-[11px] [overflow-wrap:anywhere]">
                        <div className="flex flex-wrap gap-x-2">
                          <span className="font-medium text-[var(--fg-primary)]">
                            {attempt.round ? `第 ${attempt.round} 次追派` : "初次派单"}
                          </span>
                          <span className="text-[var(--fg-secondary)]">{attempt.organ_name}</span>
                          <span className="text-[var(--fg-muted)]">
                            {STATUS[attempt.status]?.label ?? attempt.status}
                          </span>
                        </div>
                        {attempt.reason && <p className="text-[var(--fg-secondary)]">{attempt.reason}</p>}
                        {attempt.summary && <p className="text-[var(--fg-primary)]">{attempt.summary}</p>}
                      </li>
                    ))}
                  </ol>
                </section>
              )}

              {/* Execution Steps Timeline */}
              {entries.length > 0 && (
                <section
                  aria-label="执行步骤"
                  className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2.5 space-y-2"
                >
                  <div className="flex items-center justify-between text-[11px]">
                    <h4 className="font-semibold text-[var(--fg-primary)]">
                      {feed.length > 0 ? "执行步骤" : "执行记录"}
                    </h4>
                    <span className="font-mono text-[10px] tabular-nums text-[var(--fg-muted)]">
                      {entries.length} 步
                    </span>
                  </div>
                  <div
                    ref={timelineScrollRef}
                    className="max-h-60 overflow-y-auto pr-1"
                  >
                    <ol className="space-y-0">
                      {entries.map(({ id, status, title, detail, ts }, index) => {
                        const { label, Icon, color } = TIMELINE_STATUS[status];
                        const time = formatShortTime(ts);
                        return (
                          <li key={id} className="relative flex min-w-0 gap-2.5 pb-2.5 last:pb-0">
                            <div className="flex flex-col items-center">
                              <span
                                className={cn(
                                  "relative z-10 flex size-5 shrink-0 items-center justify-center rounded-full border font-mono text-[10px] tabular-nums",
                                  status === "running"
                                    ? "border-[var(--accent-primary-container)] bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)]"
                                    : status === "done"
                                    ? "border-[var(--status-ok)]/30 bg-[var(--status-ok-soft)] text-[var(--status-ok-ink)]"
                                    : status === "error"
                                    ? "border-[var(--status-danger)]/35 bg-[var(--status-danger-soft)] text-[var(--status-danger-ink)]"
                                    : "border-[var(--border-subtle)] bg-[var(--bg-sidebar)] text-[var(--fg-secondary)]"
                                )}
                              >
                                {status === "running" || status === "error" ? (
                                  <Icon className={cn("size-3", color)} aria-hidden="true" />
                                ) : (
                                  <span>{index + 1}</span>
                                )}
                              </span>
                              {index < entries.length - 1 && (
                                <div className="my-0.5 w-px flex-1 bg-[var(--border-subtle)]" aria-hidden="true" />
                              )}
                            </div>
                            <div className="min-w-0 flex-1 space-y-0.5 pt-0.5 [overflow-wrap:anywhere]">
                              <div className="flex items-baseline justify-between gap-2">
                                <p className="min-w-0 text-[11.5px] font-medium leading-snug text-[var(--fg-primary)]">
                                  <span className="sr-only">{label}，</span>
                                  {title}
                                </p>
                                {time && (
                                  <time
                                    dateTime={ts}
                                    className="shrink-0 font-mono text-[10px] tabular-nums text-[var(--fg-muted)]"
                                  >
                                    {time}
                                  </time>
                                )}
                              </div>
                              {detail && detail !== title && (
                                <div className="rounded-md bg-[var(--bg-sidebar)] px-2 py-1 font-mono text-[10.5px] leading-relaxed text-[var(--fg-secondary)] whitespace-pre-wrap">
                                  {detail}
                                </div>
                              )}
                            </div>
                          </li>
                        );
                      })}
                    </ol>
                  </div>
                </section>
              )}

              {/* Model Live Streaming / Final Output */}
              {displayedAnswer && !replyAlreadyShownBelow && (
                <section
                  aria-label="模型回答"
                  className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] overflow-hidden"
                >
                  <div className="flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] px-3 py-1.5 text-[11px]">
                    <span className="inline-flex items-center gap-1.5 font-semibold text-[var(--fg-primary)]">
                      <span>{isAnswerStreaming ? "模型回答（生成中）" : currentStep ? "步骤输出" : "模型回答"}</span>
                      {isAnswerStreaming && (
                        <span className="h-1.5 w-1.5 rounded-full bg-[var(--accent-primary)] motion-safe:animate-pulse" aria-hidden="true" />
                      )}
                    </span>
                    <Button
                      type="button"
                      variant="ghost"
                      size="xs"
                      className="h-6 px-2 text-[11px]"
                      onClick={() => void copyAnswer()}
                    >
                      {copiedOutput ? (
                        <Check className="size-3 text-[var(--status-ok)]" aria-hidden="true" />
                      ) : (
                        <Copy className="size-3" aria-hidden="true" />
                      )}
                      <span>{copiedOutput ? "已复制" : "复制"}</span>
                    </Button>
                  </div>
                  <div className="max-h-96 overflow-y-auto px-3.5 py-2.5">
                    <MarkdownView
                      text={displayedAnswer}
                      variant="compact"
                      streaming={isAnswerStreaming}
                      allowImages={false}
                    />
                  </div>
                </section>
              )}

              {/* Inline Artifacts */}
              {displayedPaths.length > 0 && (
                <section aria-label="交付文件" className="space-y-1.5">
                  <h4 className="text-[11px] font-semibold text-[var(--fg-secondary)]">
                    产出文件 ({displayedPaths.length})
                  </h4>
                  <ArtifactGallery
                    taskId={task.task_id}
                    paths={paths}
                    visibleIndexes={artifactIndexes}
                    compact
                  />
                </section>
              )}

              {/* Minimal waiting placeholder when no steps/thinking/output yet */}
              {!entries.length && !displayedAnswer && !thinkingText && !hasThinkingFallback && !displayedPaths.length && (
                <p className="py-1 text-[11.5px] text-[var(--fg-muted)]">
                  {task.one_line_status || (running ? "专员正在准备执行…" : "暂无详细执行记录")}
                </p>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </section>
  );
}
