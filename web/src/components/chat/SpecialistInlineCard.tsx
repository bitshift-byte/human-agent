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
  RotateCcw,
  ShieldAlert,
  Square,
} from "lucide-react";
import { ArtifactGallery } from "@/components/chat/ArtifactGallery";
import {
  ElapsedTime,
  STATUS,
  getAutomaticStep,
  getLegacyTimeline,
  getTaskFailureDetail,
  getTaskResult,
  isSafetyBlockedTask,
} from "@/components/chat/specialistHelpers";
import { StepTimeline } from "@/components/chat/StepTimeline";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { MarkdownView } from "@/components/ui/MarkdownView";
import { ActionTooltip, Badge, Button } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import { useNeuralStore } from "@/store/useNeuralStore";
import type { ActiveTaskItem, ConversationTurn, TaskFeedItem, TaskStep } from "@/types/neural";

const NO_STEPS: TaskStep[] = [];
const NO_FEED: TaskFeedItem[] = [];
const NO_ARTIFACTS: string[] = [];

const AUTO_CLOSE_STATUSES = new Set(["completed", "cancelled", "rejected", "interrupted", "needs_input"]);

function isTaskActive(status: string): boolean {
  return status === "running" || status === "held";
}

function summarizeLine(text: string): string {
  const lines = text
    .split(/\r?\n/)
    .map((line) =>
      line
        .replace(/^\s*(?:#{1,6}\s+|[-*•]\s+)/, "")
        .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
        .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
        .replace(/`([^`]+)`/g, "$1")
        .replace(/(\*\*|__|~~|\*)/g, "")
        .trim()
    )
    .filter(Boolean);
  if (!lines.length) return "";
  const first = lines[0];
  if (first.endsWith("：") && lines.length > 1) {
    return `${first}${lines[1]}`;
  }
  if (first.endsWith(":") && lines.length > 1) {
    return `${first} ${lines[1]}`;
  }
  return first;
}

function SpecialistThinkingBlock({
  text,
  active,
}: {
  text: string;
  active: boolean;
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
    <section
      aria-label="思考过程"
      className="overflow-hidden rounded-2xl bg-[var(--bg-surface)]"
    >
      <button
        type="button"
        aria-expanded={open}
        onClick={() => {
          userToggledRef.current = true;
          setOpen((v) => !v);
        }}
        className="flex w-full cursor-pointer items-center justify-between gap-2 px-3.5 py-2.5 text-left text-[13px] transition-colors hover:bg-[var(--bg-hover)] focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--accent-primary)]"
      >
        <span className="inline-flex items-center gap-1.5 font-medium text-[var(--fg-muted)]">
          <Brain
            className={cn(
              "size-3.5 shrink-0 text-[var(--accent-primary)]",
              active && "motion-safe:animate-pulse"
            )}
            aria-hidden="true"
          />
          <span className={cn(active && "text-shimmer")}>
            {active ? "正在思考…" : "已思考"}
          </span>
          <span className="font-mono text-[11px] tabular-nums text-[var(--fg-muted)]/85">
            · {text.length} 字
          </span>
        </span>
        <ChevronDown
          className={cn("size-3.5 text-[var(--fg-muted)] transition-transform duration-200", open && "rotate-180")}
          aria-hidden="true"
        />
      </button>
      <AnimatePresence initial={false}>
        {open && (
          <motion.div
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.18, ease: "easeOut" }}
            className="overflow-hidden border-t border-[var(--border-subtle)]"
          >
            <div
              ref={scrollRef}
              className="thinking-prose my-2.5 ml-3.5 max-h-52 overflow-y-auto whitespace-pre-wrap break-words rounded-r-xl border-l-2 border-[var(--border-strong)]/80 bg-[var(--bg-recessed)]/70 px-3.5 py-2.5 text-[13px] leading-[1.72] text-[var(--fg-secondary)] [overflow-wrap:anywhere]"
            >
              {text}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </section>
  );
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
  const rollbackTask = useNeuralStore((s) => s.rollbackTask);
  const pushToast = useNeuralStore((s) => s.pushToast);

  const active = isTaskActive(task.status);
  const running = task.status === "running";
  const [expanded, setExpanded] = useState<boolean>(active);
  const [selectedStepId, setSelectedStepId] = useState<string | null>(null);
  const [stopping, setStopping] = useState(false);
  const [rollingBack, setRollingBack] = useState(false);
  const [rollbackDialog, setRollbackDialog] = useState<{ mode: "normal" | "force"; files: string[] } | null>(null);
  const [copiedOutput, setCopiedOutput] = useState(false);

  const prevStatusRef = useRef<string>(task.status);
  const userToggledRef = useRef(false);
  const autoCloseTimerRef = useRef<number | null>(null);
  const timelineScrollRef = useRef<HTMLDivElement | null>(null);
  const answerScrollRef = useRef<HTMLDivElement | null>(null);
  const [answerOpenOverride, setAnswerOpenOverride] = useState<boolean | null>(null);

  const hasSeparateBelowReply = Boolean(
    turn.extraReplies?.some(
      (reply) =>
        reply.task_id === task.task_id &&
        !reply.approval_id &&
        Boolean((reply.preview_text ?? reply.text).trim())
    )
  );
  const hasSeparateBelowReplyRef = useRef(hasSeparateBelowReply);
  hasSeparateBelowReplyRef.current = hasSeparateBelowReply;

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
      if (task.status === "completed" && !hasSeparateBelowReplyRef.current) {
        return;
      }
      userToggledRef.current = false;
      autoCloseTimerRef.current = window.setTimeout(() => {
        autoCloseTimerRef.current = null;
        if (!userToggledRef.current && (task.status !== "completed" || hasSeparateBelowReplyRef.current)) {
          setExpanded(false);
        }
      }, 1200);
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
  const toolStepCount = useMemo(
    () => entries.filter((entry) => entry.kind !== "note" && entry.kind !== "thinking").length,
    [entries]
  );
  const displayedStepCount = toolStepCount > 0 ? toolStepCount : entries.length;
  const hasInlineThinking = useMemo(
    () => entries.some((entry) => entry.kind === "thinking"),
    [entries]
  );
  const isIdenticalToBelowReply = Boolean(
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
  const answerOpen = answerOpenOverride ?? true;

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
  const isFailed = task.status === "failed" || task.status === "rejected";
  const safetyBlocked = isSafetyBlockedTask(task);
  const failureDetail = isFailed ? getTaskFailureDetail(task, turn) : "";
  const statusMeta = safetyBlocked
    ? { label: "安全拦截", tone: "danger" as const }
    : STATUS[task.status] ?? { label: task.status, tone: "neutral" as const };
  const started = Date.parse(task.started_at ?? "");

  useEffect(() => {
    if (!expanded || !running) return;
    if (timelineScrollRef.current) {
      timelineScrollRef.current.scrollTop = timelineScrollRef.current.scrollHeight;
    }
  }, [expanded, running, entries.length, entries.at(-1)?.status]);

  useEffect(() => {
    if (!expanded || !answerOpen || !isAnswerStreaming) return;
    if (answerScrollRef.current) {
      answerScrollRef.current.scrollTop = answerScrollRef.current.scrollHeight;
    }
  }, [expanded, answerOpen, isAnswerStreaming, displayedAnswer]);

  const latestEntry = running ? feed.at(-1) : undefined;
  const isThinkingActive = Boolean(running && thinkingText && !displayedAnswer);
  const runningSteps = useMemo(() => steps.filter((step) => step.status === "running"), [steps]);
  const isParallelRunning = running && runningSteps.length >= 2;
  const latestSummary = latestEntry
    ? latestEntry.kind === "note"
      ? summarizeLine(latestEntry.text || "") || "正在说明"
      : latestEntry.kind === "thinking"
      ? "正在思考…"
      : [latestEntry.title, latestEntry.detail].filter(Boolean).join(" · ")
    : "";
  const headerSummary = isParallelRunning
    ? latestSummary
      ? `并行 ${runningSteps.length} 步 · ${latestSummary}`
      : `并行执行中 · ${runningSteps.map((s) => s.organ_name).slice(0, 3).join(" / ")}`
    : latestSummary
    ? latestSummary
    : isThinkingActive
    ? "正在思考…"
    : task.status === "completed"
    ? summarizeLine(task.one_line_status || taskResult) || "已完成"
    : summarizeLine(task.one_line_status) || statusMeta.label;

  const iconClass = "size-[18px] shrink-0";
  const statusIcon = running ? (
    <Loader2 aria-hidden className={cn(iconClass, "motion-safe:animate-spin text-[var(--accent-primary)]")} />
  ) : task.status === "completed" ? (
    <Check aria-hidden className={cn(iconClass, "text-[var(--status-ok)]")} />
  ) : task.status === "held" ? (
    <ShieldAlert aria-hidden className={cn(iconClass, "text-[var(--status-warn)]")} />
  ) : safetyBlocked ? (
    <ShieldAlert aria-hidden className={cn(iconClass, "text-[var(--status-danger)]")} />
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
      pushToast("复制失败，请检查剪贴板权限", "danger");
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

  const openRollbackDialog = (e: React.MouseEvent | React.KeyboardEvent) => {
    e.stopPropagation();
    if (rollingBack || !task.rollback?.available) return;
    setRollbackDialog({ mode: "normal", files: task.rollback.files });
  };

  const confirmRollback = async () => {
    if (!rollbackDialog || rollingBack) return;
    const isForce = rollbackDialog.mode === "force";
    setRollingBack(true);
    try {
      const result = await rollbackTask(task.task_id, isForce);
      if (!isForce && !result.ok && result.conflicts?.length) {
        setRollbackDialog({ mode: "force", files: result.conflicts });
        return;
      }
      setRollbackDialog(null);
    } finally {
      setRollingBack(false);
    }
  };

  return (
    <section
      data-specialist-task-id={task.task_id}
      data-specialist-expanded={expanded ? "true" : "false"}
      className={cn(
        "overflow-hidden rounded-[22px]",
        isFailed
          ? "border border-[var(--status-danger)]/35 bg-[var(--status-danger-soft)]/35"
          : "bg-[var(--bg-recessed)]",
        running && "live-scanline"
      )}
    >
      {/* Actions sit outside the toggle: a button cannot contain buttons. */}
      <div className="flex w-full min-w-0 items-center gap-1 pr-3">
        <button
          type="button"
          aria-expanded={expanded}
          onClick={toggleExpanded}
          className="flex min-w-0 flex-1 cursor-pointer items-center gap-3 rounded-l-[22px] py-2.5 pl-3 pr-2 text-left transition-colors hover:bg-[var(--bg-hover)] focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--accent-primary)]"
        >
          <span className="grid size-10 shrink-0 place-items-center rounded-[10px] bg-[var(--bg-container-high)]">
            {statusIcon}
          </span>
          <span className="min-w-0 flex-1">
            <span className="flex min-w-0 items-center gap-2">
              <span className="truncate text-sm font-medium leading-5">
                {task.organ_status === "trial" ? "试用专员 · " : ""}
                {task.organ_name}
              </span>
              {task.status !== "completed" && (
                <Badge tone={statusMeta.tone} className="shrink-0">{statusMeta.label}</Badge>
              )}
              {isParallelRunning && (
                <Badge tone="neural" className="shrink-0">并行 {runningSteps.length}/{steps.length}</Badge>
              )}
              {hasFollowups && <Badge tone="neutral" className="shrink-0">已追派</Badge>}
              {running && Number.isFinite(started) && <ElapsedTime key={started} started={started} />}
            </span>
            <span className="flex min-w-0 items-center gap-2 text-[13px] leading-[18px] text-[var(--fg-secondary)]">
              <span className="min-w-0 truncate">{headerSummary}</span>
              {!expanded && entries.length > 0 && (
                <span className="shrink-0 tabular-nums text-[var(--fg-muted)]">{displayedStepCount} 步</span>
              )}
              {!expanded && displayedPaths.length > 0 && (
                <span className="shrink-0 tabular-nums text-[var(--status-ok-ink)]">{displayedPaths.length} 份产物</span>
              )}
            </span>
          </span>
        </button>

        <div className="flex shrink-0 items-center gap-1">
          {(running || task.status === "held") && (
            <button
              type="button"
              aria-label="停止任务"
              onClick={(e) => void stopTask(e)}
              className="inline-flex h-7 shrink-0 cursor-pointer items-center gap-1.5 rounded-full bg-[var(--bg-container-high)] px-3 text-xs font-medium transition hover:brightness-95 dark:hover:brightness-125"
            >
              <Square className="h-2.5 w-2.5 fill-current" />
              <span>{stopping ? "停止中" : "停止"}</span>
            </button>
          )}

          {!running && task.rollback?.rolled_back && (
            <Badge tone="neutral" className="shrink-0">已回滚</Badge>
          )}

          {!running && task.rollback?.available && (
            <button
              type="button"
              disabled={rollingBack}
              onClick={(e) => openRollbackDialog(e)}
              className="inline-flex h-7 shrink-0 cursor-pointer items-center gap-1 rounded-full bg-[var(--bg-container-high)] px-2.5 text-xs font-medium text-[var(--fg-secondary)] transition hover:text-[var(--fg-primary)] hover:brightness-95 disabled:opacity-50 dark:hover:brightness-125"
              title="回滚该任务修改或新建的文件"
            >
              <RotateCcw className="size-3" aria-hidden="true" />
              <span>{rollingBack ? "回滚中" : "回滚改动"}</span>
            </button>
          )}

          {isOrchestration && (
            <button
              type="button"
              onClick={() => openBoard(task.task_id, false)}
              className="hidden h-7 shrink-0 cursor-pointer items-center rounded-full bg-[var(--bg-container-high)] px-3 text-xs font-medium transition hover:brightness-95 sm:inline-flex dark:hover:brightness-125"
            >
              协作看板
            </button>
          )}

          <ActionTooltip label="在右侧工作台展开" side="top">
            <button
              type="button"
              aria-label="在右侧工作台展开"
              onClick={() => openSpecialistTask(task.task_id)}
              className="hidden size-7 cursor-pointer place-items-center rounded-full text-[var(--fg-muted)] transition hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] sm:grid"
            >
              <PanelRightOpen className="size-3.5" aria-hidden="true" />
            </button>
          </ActionTooltip>

          <button
            type="button"
            aria-label={expanded ? "收起专员过程" : "展开专员过程"}
            onClick={toggleExpanded}
            className="grid size-7 shrink-0 cursor-pointer place-items-center rounded-full text-[var(--fg-muted)] transition hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)]"
          >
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

      {/* Always-visible failure / safety-interception callout */}
      {isFailed && failureDetail && (
        <div
          role="alert"
          className="mx-3 mb-3 flex items-start gap-2.5 rounded-2xl border border-[var(--status-danger)]/25 bg-[var(--bg-surface)] px-3.5 py-2.5 text-[13px] leading-relaxed"
        >
          {safetyBlocked ? (
            <ShieldAlert className="mt-0.5 size-4 shrink-0 text-[var(--status-danger)]" aria-hidden="true" />
          ) : (
            <AlertTriangle className="mt-0.5 size-4 shrink-0 text-[var(--status-danger)]" aria-hidden="true" />
          )}
          <div className="min-w-0 flex-1 space-y-0.5">
            <p className="font-semibold text-[var(--status-danger-ink)]">
              {safetyBlocked
                ? "安全规则已拦截，未执行修改"
                : task.status === "rejected"
                ? "操作未获批准"
                : "任务未能完成"}
            </p>
            <p className="whitespace-pre-wrap break-words text-[var(--fg-primary)]">
              {failureDetail}
            </p>
          </div>
        </div>
      )}

      {/* Expandable Inline Live Body */}
      <AnimatePresence initial={false}>
        {expanded && (
          <motion.div
            key="body"
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.22, ease: "easeOut" }}
            className="overflow-hidden"
          >
            <div className="space-y-2.5 px-3 pb-3 pt-1 text-xs">
              {/* Orchestration step switcher pills */}
              {isOrchestration && (
                <div className="flex flex-wrap items-center gap-1.5" aria-label="编排步骤">
                  <button
                    type="button"
                    onClick={() => setSelectedStepId("")}
                    className={cn(
                      "cursor-pointer rounded-full px-3 py-1 text-xs font-medium transition",
                      !currentStep
                        ? "bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)]"
                        : "bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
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
                          "inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-xs font-medium transition cursor-pointer",
                          activeStep
                            ? "bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)]"
                            : "bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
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

              {/* Thinking / Reasoning Block (legacy fallback when no inline thinking entries exist) */}
              {!hasInlineThinking && thinkingText && (
                <SpecialistThinkingBlock
                  text={thinkingText}
                  active={running && !displayedAnswer}
                />
              )}

              {/* Follow-up & Supervisor review timeline */}
              {hasFollowups && (
                <section
                  aria-label="大脑复核与追派"
                  className="space-y-1.5 rounded-2xl bg-[var(--bg-surface)] px-3.5 py-3"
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
                  className="rounded-2xl bg-[var(--bg-surface)] px-3.5 py-2.5"
                >
                  <div
                    ref={timelineScrollRef}
                    className="max-h-64 overflow-y-auto pr-1"
                  >
                    <StepTimeline
                      entries={entries}
                      headerTitle={feed.length > 0 ? "执行步骤" : "执行记录"}
                    />
                  </div>
                </section>
              )}

              {/* Model Live Streaming / Final Output inside the specialist card */}
              {displayedAnswer && !(isFailed && displayedAnswer.trim() === failureDetail.trim()) && (
                <section
                  aria-label="专员回答"
                  className="overflow-hidden rounded-2xl bg-[var(--bg-surface)]"
                >
                  <div className="flex items-center justify-between gap-2 px-3.5 py-2.5 text-xs">
                    <button
                      type="button"
                      aria-expanded={answerOpen}
                      onClick={() => setAnswerOpenOverride(!answerOpen)}
                      className={cn(
                        "flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 text-left font-medium focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]",
                        isAnswerStreaming ? "text-[var(--fg-primary)]" : "text-[var(--fg-secondary)]"
                      )}
                    >
                      <span>
                        {isAnswerStreaming
                          ? "专员回答（生成中）"
                          : currentStep
                          ? "步骤输出"
                          : isIdenticalToBelowReply
                          ? "专员回答（已同步至下方回复）"
                          : "专员回答"}
                      </span>
                      {isAnswerStreaming && (
                        <span className="h-1.5 w-1.5 rounded-full bg-[var(--accent-primary)] motion-safe:animate-pulse" aria-hidden="true" />
                      )}
                      <ChevronDown
                        className={cn("size-3.5 text-[var(--fg-muted)] transition-transform duration-150", answerOpen && "rotate-180")}
                        aria-hidden="true"
                      />
                    </button>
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
                  <AnimatePresence initial={false}>
                    {answerOpen && (
                      <motion.div
                        initial={{ height: 0, opacity: 0 }}
                        animate={{ height: "auto", opacity: 1 }}
                        exit={{ height: 0, opacity: 0 }}
                        transition={{ duration: 0.16, ease: "easeOut" }}
                        className="overflow-hidden border-t border-[var(--border-subtle)]"
                      >
                        <div ref={answerScrollRef} className="max-h-96 overflow-y-auto px-3.5 py-2.5">
                          <MarkdownView
                            text={displayedAnswer}
                            variant="compact"
                            streaming={isAnswerStreaming}
                            allowImages={false}
                          />
                        </div>
                      </motion.div>
                    )}
                  </AnimatePresence>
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
              {!entries.length && !displayedAnswer && !thinkingText && !displayedPaths.length && (
                <p className="py-1 text-[11.5px] text-[var(--fg-muted)]">
                  {task.one_line_status || (running ? "专员正在准备执行…" : "暂无详细执行记录")}
                </p>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
      <ConfirmDialog
        open={rollbackDialog !== null}
        onOpenChange={(open) => {
          if (!open && !rollingBack) setRollbackDialog(null);
        }}
        title={rollbackDialog?.mode === "force" ? "存在文件冲突，确认强制回滚？" : "确认回滚改动"}
        description={
          rollbackDialog?.mode === "force"
            ? "以下文件在任务结束后被修改过，强制回滚会覆盖当前内容。"
            : `将回滚该任务修改或新建的 ${rollbackDialog?.files.length ?? 0} 个文件：`
        }
        items={rollbackDialog?.files}
        confirmLabel={rollbackDialog?.mode === "force" ? "强制回滚" : "确认回滚"}
        tone={rollbackDialog?.mode === "force" ? "danger" : "primary"}
        busy={rollingBack}
        onConfirm={() => void confirmRollback()}
      />
    </section>
  );
}
