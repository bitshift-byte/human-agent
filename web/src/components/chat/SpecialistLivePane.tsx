import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDown,
  ArrowUpRight,
  Check,
  ChevronDown,
  ChevronRight,
  Circle,
  CircleAlert,
  CircleCheck,
  ClipboardList,
  Clock3,
  Code2,
  Copy,
  Cpu,
  Eye,
  LoaderCircle,
  Pin,
  ShieldAlert,
  Square,
} from "lucide-react";
import { TaskLearning } from "@/components/chat/TaskLearning";
import { ArtifactGallery } from "@/components/chat/ArtifactGallery";
import { MarkdownView } from "@/components/ui/MarkdownView";
import { Badge, Button } from "@/components/ui/primitives";
import { cn, formatShortTime } from "@/lib/utils";
import { useNeuralStore } from "@/store/useNeuralStore";
import type { ActiveTaskItem, ConversationTurn, TaskFeedItem, TaskStep } from "@/types/neural";

const NO_STEPS: TaskStep[] = [];
const NO_FEED: TaskFeedItem[] = [];
const NO_ARTIFACTS: string[] = [];
const TASK_OVERVIEW = "";
const SELECT_STYLE = "min-h-8 w-full min-w-0 appearance-none rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] py-1.5 pl-2.5 pr-7 text-xs text-[var(--fg-primary)] outline-offset-2 focus-visible:outline-[var(--accent-neural)]";

const STATUS: Record<string, { label: string; tone: "neutral" | "neural" | "ok" | "warn" | "danger" }> = {
  pending: { label: "待执行", tone: "neutral" },
  running: { label: "进行中", tone: "neural" },
  held: { label: "等待确认", tone: "warn" },
  completed: { label: "已完成", tone: "ok" },
  failed: { label: "未完成", tone: "danger" },
  needs_input: { label: "待补充", tone: "warn" },
  interrupted: { label: "已中断", tone: "warn" },
  cancelled: { label: "已取消", tone: "neutral" },
  rejected: { label: "已拒绝", tone: "danger" },
};

const TIMELINE_STATUS = {
  running: { label: "执行中", Icon: LoaderCircle, color: "text-[var(--accent-neural)] motion-safe:animate-spin" },
  done: { label: "完成", Icon: CircleCheck, color: "text-[var(--status-ok)]" },
  error: { label: "失败", Icon: CircleAlert, color: "text-[var(--status-danger)]" },
  recorded: { label: "已记录", Icon: Circle, color: "text-[var(--fg-muted)]" },
};

type TimelineEntry = {
  id: string;
  status: keyof typeof TIMELINE_STATUS;
  title: string;
  detail?: string;
  ts?: string;
};

interface TaskSelection {
  task: ActiveTaskItem;
  turn: ConversationTurn;
}

function getSessionTasks(turns: ConversationTurn[], tasksById: Record<string, ActiveTaskItem>) {
  const selections = new Map<string, TaskSelection>();
  for (const turn of turns) {
    for (const stored of turn.tasks ?? []) {
      selections.set(stored.task_id, { task: tasksById[stored.task_id] ?? stored, turn });
    }
    const dispatched = turn.dispatchedTaskId ? tasksById[turn.dispatchedTaskId] : undefined;
    if (dispatched && !selections.has(dispatched.task_id)) {
      selections.set(dispatched.task_id, { task: dispatched, turn });
    }
  }
  return Array.from(selections.values()).reverse();
}

function getAutomaticStep(steps: TaskStep[], feed: TaskFeedItem[]) {
  const updatedByStep = new Map<string, number>();
  for (const entry of feed) {
    if (!entry.step_id) continue;
    const timestamp = Date.parse(entry.ts) || 0;
    updatedByStep.set(entry.step_id, Math.max(timestamp, updatedByStep.get(entry.step_id) ?? 0));
  }

  const changedAt = (step: TaskStep) =>
    Math.max(Date.parse(step.updated_at ?? "") || 0, updatedByStep.get(step.step_id) ?? 0);
  const running = steps.filter((step) => step.status === "running");
  const candidates = running.length > 0 ? running : steps.filter((step) => step.status !== "pending");
  return candidates.reduce<TaskStep | undefined>(
    (latest, step) => !latest || changedAt(step) >= changedAt(latest) ? step : latest,
    undefined
  ) ?? steps[0];
}

function getLegacyTimeline(task: ActiveTaskItem, step?: TaskStep): TimelineEntry[] {
  const prefix = step ? `${step.step_id} · ` : "";
  const history = (task.activity ?? [])
    .filter((text) => text.startsWith(prefix))
    .map((text) => text.slice(prefix.length))
    .filter(Boolean);
  const messages = history.length > 0 ? history : step?.detail ? [step.detail] : [];
  const status = step?.status ?? task.status;
  return messages.map((title, index) => {
    let appearance: TimelineEntry["status"] = "recorded";
    if (index === messages.length - 1 && status === "running") appearance = "running";
    if (index === messages.length - 1 && status === "failed") appearance = "error";
    return { id: `activity-${index}`, title, status: appearance };
  });
}

function getTaskResult(task: ActiveTaskItem, turn: ConversationTurn): string {
  if (task.final_text?.trim()) return task.final_text;
  if (["pending", "running", "held"].includes(task.status)) return "";
  const reply = turn.extraReplies?.filter((item) => item.task_id === task.task_id && !item.approval_id).at(-1);
  if (reply?.text) return reply.text;
  if (turn.replyTaskId === task.task_id && turn.replyText) return turn.replyText;
  return STATUS[task.status] ? task.one_line_status : "";
}

function ElapsedTime({ started }: { started: number }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const seconds = Math.max(0, Math.floor((now - started) / 1000));
  const hours = Math.floor(seconds / 3600);
  const clock = [hours, Math.floor(seconds / 60) % 60, seconds % 60]
    .slice(hours > 0 ? 0 : 1)
    .map((value) => String(value).padStart(2, "0"))
    .join(":");
  return (
    <span className="inline-flex shrink-0 items-center gap-1 font-mono text-[11px] text-[var(--fg-secondary)]" aria-label={`已运行 ${seconds} 秒`}>
      <Clock3 className="size-3" aria-hidden="true" />
      {clock}
    </span>
  );
}

function WorkTicket({ request, step }: { request: string; step?: TaskStep }) {
  const paths = step?.scope_paths ?? [];
  if (!request && !paths.length && !step?.milestone) return null;
  const summary = request.trim().replace(/\s+/g, " ");
  return (
    <details className="group/ticket rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
      <summary className="flex min-h-8 cursor-pointer list-none items-center gap-2 rounded-lg px-2.5 py-1 text-xs font-medium text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] focus-visible:outline-2 focus-visible:outline-[var(--accent-neural)] [&::-webkit-details-marker]:hidden">
        <ClipboardList className="size-3.5 shrink-0" aria-hidden="true" />
        <span className="shrink-0">工单</span>
        <span className="min-w-0 flex-1 truncate font-normal">{summary}</span>
        <ChevronRight className="size-3.5 shrink-0 group-open/ticket:rotate-90" aria-hidden="true" />
      </summary>
      <div className="max-h-[min(10rem,24dvh)] min-w-0 space-y-2 overflow-y-auto overscroll-contain border-t border-[var(--border-subtle)] p-2.5 text-xs leading-relaxed text-[var(--fg-primary)] [overflow-wrap:anywhere]">
        {request && <p className="whitespace-pre-wrap">{request}</p>}
        {paths.length > 0 && (
          <div>
            <p className="text-[var(--fg-secondary)]">步骤范围</p>
            <code className="text-[11px]">{paths.join("、")}</code>
          </div>
        )}
        {step?.milestone && (
          <div>
            <p className="text-[var(--fg-secondary)]">交接备忘</p>
            <p className="whitespace-pre-wrap">{step.milestone}</p>
          </div>
        )}
      </div>
    </details>
  );
}

function Timeline({ entries, structured }: { entries: TimelineEntry[]; structured: boolean }) {
  return (
    <section className="min-w-0 space-y-3">
      <h3 className="text-xs font-semibold text-[var(--fg-primary)]">{structured ? "执行步骤时间线" : "执行记录"}</h3>
      <ol className="space-y-0">
        {entries.map(({ id, status, title, detail, ts }, index) => {
          const { label, Icon, color } = TIMELINE_STATUS[status];
          const time = formatShortTime(ts);
          return (
            <li key={id} className="relative flex min-w-0 gap-3 pb-3.5 last:pb-0">
              <div className="flex flex-col items-center">
                <span
                  className={cn(
                    "relative z-10 flex size-6 shrink-0 items-center justify-center rounded-full border font-mono text-[11px] tabular-nums",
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
                    <Icon className={cn("size-3.5", color)} aria-hidden="true" />
                  ) : (
                    <span>{index + 1}</span>
                  )}
                </span>
                {index < entries.length - 1 && (
                  <div className="my-1 w-px flex-1 bg-[var(--border-subtle)]" aria-hidden="true" />
                )}
              </div>
              <div className="min-w-0 flex-1 space-y-1 pt-0.5 [overflow-wrap:anywhere]">
                <div className="flex items-baseline justify-between gap-2">
                  <p className="min-w-0 text-xs font-semibold leading-relaxed text-[var(--fg-primary)]">
                    <span className="sr-only">{label}，</span>
                    {title}
                  </p>
                  {time && <time dateTime={ts} className="shrink-0 font-mono text-[11px] tabular-nums text-[var(--fg-muted)]">{time}</time>}
                </div>
                {detail && detail !== title && (
                  <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2.5 py-1.5 font-mono text-[11px] leading-relaxed text-[var(--fg-secondary)] whitespace-pre-wrap">
                    {detail}
                  </div>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function TaskOutput({ label, text, streaming = false }: { label: string; text: string; streaming?: boolean }) {
  const [copyState, setCopyState] = useState<"idle" | "copied" | "error">("idle");
  const [viewMode, setViewMode] = useState<"rendered" | "source">("rendered");
  const copyLabel = copyState === "copied" ? "已复制" : copyState === "error" ? "复制失败" : "复制";
  useEffect(() => {
    if (copyState === "idle") return;
    const timer = window.setTimeout(() => setCopyState("idle"), 1600);
    return () => window.clearTimeout(timer);
  }, [copyState]);

  const copyText = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopyState("copied");
    } catch {
      setCopyState("error");
    }
  };

  return (
    <section aria-label={label} className="min-w-0 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
      <div className="flex min-w-0 items-center justify-between gap-1 border-b border-[var(--border-subtle)] px-2.5 py-1">
        <h3 className="pl-0.5 text-xs font-semibold text-[var(--fg-primary)]">{label}</h3>
        <div className="flex items-center gap-1">
          <div className="inline-flex rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-0.5">
            <button
              type="button"
              onClick={() => setViewMode("rendered")}
              className={cn(
                "inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-[11px] transition",
                viewMode === "rendered"
                  ? "bg-[var(--bg-surface)] font-medium text-[var(--fg-primary)] shadow-2xs"
                  : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
              )}
              title="排版视图"
            >
              <Eye className="size-3" aria-hidden="true" />
              <span>阅读</span>
            </button>
            <button
              type="button"
              onClick={() => setViewMode("source")}
              className={cn(
                "inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-[11px] transition",
                viewMode === "source"
                  ? "bg-[var(--bg-surface)] font-medium text-[var(--fg-primary)] shadow-2xs"
                  : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
              )}
              title="原始 Markdown"
            >
              <Code2 className="size-3" aria-hidden="true" />
              <span>源码</span>
            </button>
          </div>
          <Button type="button" variant="ghost" size="xs" onClick={() => void copyText()} aria-label={`${copyLabel}${copyState === "idle" ? label : ""}`}>
            {copyState === "copied" ? <Check className="size-3.5 text-[var(--status-ok)]" aria-hidden="true" /> : <Copy className="size-3.5" aria-hidden="true" />}
            <span role="status">{copyLabel}</span>
          </Button>
        </div>
      </div>
      {viewMode === "source" ? (
        <pre className="overflow-x-auto px-3 py-2.5 font-mono text-[11.5px] leading-relaxed text-[var(--fg-primary)] whitespace-pre-wrap break-words">
          {text}
        </pre>
      ) : (
        <div className="px-3.5 py-3">
          <MarkdownView
            text={text}
            variant="compact"
            streaming={streaming}
            allowImages={false}
          />
        </div>
      )}
    </section>
  );
}

function TaskLiveView({
  task,
  turn,
  visible,
  onJumpToApproval,
}: TaskSelection & { visible: boolean; onJumpToApproval: (approvalId: string) => void }) {
  const drafts = useNeuralStore((s) => s.taskDrafts[task.task_id]);
  const openArtifactIndex = useNeuralStore((s) => s.focusedArtifactIndex);
  const focusedTaskId = useNeuralStore((s) => s.focusedTaskId);
  const clearFocusedArtifact = useNeuralStore((s) => s.clearFocusedArtifact);
  const cancelTask = useNeuralStore((s) => s.cancelTask);
  const [cancelling, setCancelling] = useState(false);
  const [pinnedStep, setPinnedStep] = useState<string | null>(null);
  const [pausedStep, setPausedStep] = useState<string | null>(null);
  const [hasNewOutput, setHasNewOutput] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const followBottom = useRef(true);
  const lastVisibleOutput = useRef<{
    content: readonly (string | undefined)[];
    automatic: string | null;
  } | null>(null);

  const steps = task.step_details ?? NO_STEPS;
  const feed = task.feed ?? NO_FEED;
  const taskResult = getTaskResult(task, turn);
  const automaticStep = useMemo(() => getAutomaticStep(steps, feed), [steps, feed]);
  const automaticSelection = taskResult ? TASK_OVERVIEW : automaticStep?.step_id ?? TASK_OVERVIEW;
  const validateSelection = (value: string | null) =>
    value === TASK_OVERVIEW || steps.some((item) => item.step_id === value) ? value : null;
  const pinnedSelection = validateSelection(pinnedStep);
  const automaticOutput = pinnedSelection === null ? automaticSelection : null;
  const selection = pinnedSelection ?? validateSelection(pausedStep) ?? automaticSelection;
  const step = steps.find((item) => item.step_id === selection);
  const stepId = step?.step_id;
  const result = step ? task.step_outputs?.[step.step_id] : taskResult;
  const draft = result ? "" : drafts?.[stepId ?? ""] ?? "";
  const status = STATUS[task.status] ?? { label: "状态未知", tone: "neutral" as const };
  const started = Date.parse(task.started_at ?? "");
  const structured = feed.length > 0;
  const entries = structured
    ? feed.filter((entry) => stepId ? entry.step_id === stepId : !entry.step_id)
    : getLegacyTimeline(task, step);
  const paths = task.artifact_paths ?? NO_ARTIFACTS;
  const artifactIndexes = step ? paths.flatMap(
    (path, index) => step.artifact_paths?.includes(path) ? [index] : []
  ) : undefined;
  const displayedPaths = artifactIndexes?.map((index) => paths[index]) ?? paths;
  const approvals = (turn.approvals ?? (turn.heldApproval ? [turn.heldApproval] : []))
    .filter((item) =>
      !item.resolved &&
      (!item.status || item.status === "pending") &&
      (item.parent_task_id === task.task_id || item.task_id === task.task_id)
    );
  const waitingText = step
    ? step.detail || (step.status === "pending" ? "等待执行" : "暂无执行记录")
    : (task.status === "running" && task.one_line_status) || "暂无执行记录";
  const revision = JSON.stringify({
    selection, entries, paths: displayedPaths, waitingText, followups: task.followup_timeline,
  });

  useLayoutEffect(() => {
    const scroll = scrollRef.current;
    if (!visible || !scroll) return;
    const output = [revision, result, draft];
    const previous = lastVisibleOutput.current;
    if (followBottom.current) {
      scroll.scrollTop = scroll.scrollHeight;
    } else if (previous && (
      output.some((value, index) => value !== previous.content[index]) ||
      (automaticOutput !== null && previous.automatic !== null && automaticOutput !== previous.automatic)
    )) {
      setHasNewOutput(true);
    }
    lastVisibleOutput.current = { content: output, automatic: automaticOutput };
  }, [visible, revision, result, draft, automaticOutput]);

  useEffect(() => {
    const content = contentRef.current;
    const scroll = scrollRef.current;
    if (!visible || !content || !scroll || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      if (followBottom.current) scroll.scrollTop = scroll.scrollHeight;
    });
    observer.observe(content);
    observer.observe(scroll);
    return () => observer.disconnect();
  }, [visible]);

  const jumpToLatest = () => {
    followBottom.current = true;
    setPausedStep(null);
    setHasNewOutput(false);
    if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  };

  const handleScroll = () => {
    const scroll = scrollRef.current;
    if (!visible || !scroll) return;
    const following = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight <= 24;
    if (following === followBottom.current) return;
    followBottom.current = following;
    setPausedStep(following ? null : selection);
    if (following) setHasNewOutput(false);
  };

  const shortTaskId = task.task_id.length > 10 ? task.task_id.slice(0, 10) : task.task_id;
  const roundCount = Math.max(1, task.followup_timeline?.length ?? 1);
  const stepMetricCount = steps.length > 0 ? steps.length : entries.length;

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
      <div className="shrink-0 space-y-3 border-b border-[var(--border-subtle)] px-4 py-3.5">
        <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-2 gap-y-2">
          <div className="flex min-w-0 items-center gap-2.5">
            <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)]">
              <Cpu className="size-4.5" aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-1.5">
                <h2 className="min-w-0 text-[13px] font-semibold text-[var(--fg-primary)] [overflow-wrap:anywhere]">
                  {task.organ_name || "专员"} · {task.status === "running" ? "执行实况" : "执行回放"}
                </h2>
                <Badge tone={status.tone} role="status">{status.label}</Badge>
              </div>
              <div className="mt-0.5 flex flex-wrap items-center gap-2 font-mono text-[11px] tabular-nums text-[var(--fg-muted)]">
                <span>工单 #{shortTaskId}</span>
                {task.started_at && <span>· {formatShortTime(task.started_at)}</span>}
              </div>
            </div>
          </div>
          <div className="flex shrink-0 items-center gap-1.5">
            {task.status === "running" && Number.isFinite(started) && <ElapsedTime key={started} started={started} />}
            {(task.status === "running" || task.status === "held") && (
              <Button
                type="button"
                variant="ghost"
                size="xs"
                disabled={cancelling}
                onClick={async () => {
                  setCancelling(true);
                  try {
                    await cancelTask(task.task_id);
                  } finally {
                    setCancelling(false);
                  }
                }}
                aria-label="停止任务"
                title="停止当前后台任务"
                className="text-[var(--status-danger)] hover:bg-[var(--status-danger-soft)]"
              >
                <Square className="size-3 fill-current" aria-hidden="true" />
                <span>{cancelling ? "停止中" : "停止"}</span>
              </Button>
            )}
          </div>
        </div>

        {/* Execution Summary Metrics Strip */}
        <div className="grid grid-cols-4 gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-[11px]">
          <div className="flex flex-col">
            <span className="text-[var(--fg-muted)]">当前状态</span>
            <span className="font-medium text-[var(--fg-primary)]">{status.label}</span>
          </div>
          <div className="flex flex-col">
            <span className="text-[var(--fg-muted)]">记录步数</span>
            <span className="font-mono font-medium tabular-nums text-[var(--fg-primary)]">{stepMetricCount} 步</span>
          </div>
          <div className="flex flex-col">
            <span className="text-[var(--fg-muted)]">产出文件</span>
            <span className="font-mono font-medium tabular-nums text-[var(--status-ok)]">{displayedPaths.length} 份</span>
          </div>
          <div className="flex flex-col">
            <span className="text-[var(--fg-muted)]">派单轮次</span>
            <span className="font-mono font-medium tabular-nums text-[var(--fg-primary)]">{roundCount} 轮</span>
          </div>
        </div>

        {steps.length > 0 && (
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            <div className="relative min-w-16 flex-1">
              <select
                aria-label="切换计划步骤"
                value={selection}
                onChange={(event) => {
                  setPinnedStep(event.target.value);
                  jumpToLatest();
                }}
                className={SELECT_STYLE}
              >
                <option value={TASK_OVERVIEW}>任务概览</option>
                {steps.map((item, index) => (
                  <option key={item.step_id} value={item.step_id}>
                    {index + 1}. {item.organ_name} · {STATUS[item.status]?.label ?? "状态未知"}
                    {item.attempt > 1 ? ` · 第 ${item.attempt} 次` : ""}
                  </option>
                ))}
              </select>
              <ChevronDown className="pointer-events-none absolute right-2 top-1/2 size-3.5 -translate-y-1/2 text-[var(--fg-secondary)]" aria-hidden="true" />
            </div>
            <Button
              variant="ghost"
              size={pinnedSelection !== null ? "xs" : "icon"}
              type="button"
              aria-label={pinnedSelection !== null ? "继续跟随" : "固定当前步骤"}
              title={pinnedSelection !== null ? undefined : "固定当前步骤"}
              onClick={() => {
                if (pinnedSelection !== null) {
                  setPinnedStep(null);
                  jumpToLatest();
                } else {
                  setPinnedStep(selection);
                }
              }}
            >
              {pinnedSelection !== null ? "继续跟随" : <Pin className="size-3.5" aria-hidden="true" />}
            </Button>
          </div>
        )}

        <WorkTicket request={task.request || turn.userText || ""} step={step} />
      </div>

      <div className="relative flex min-h-0 min-w-0 flex-1 flex-col">
        <div
          ref={scrollRef}
          onScroll={handleScroll}
          role="region"
          aria-label="专员输出"
          tabIndex={0}
          className="min-h-0 min-w-0 flex-1 overflow-x-hidden overflow-y-auto overscroll-contain focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--accent-neural)]"
        >
          <div ref={contentRef} className="min-w-0 space-y-4 px-3.5 py-3.5">
            {Boolean(task.followup_timeline?.some((attempt) => attempt.round > 0)) && (
              <section className="space-y-2" aria-label="大脑复核与追派">
                <h3 className="text-xs font-semibold text-[var(--fg-primary)]">大脑复核与追派</h3>
                <ol className="space-y-2 border-l border-[var(--border-subtle)] pl-3">
                  {task.followup_timeline?.map((attempt) => (
                    <li key={attempt.round} className="space-y-1 text-xs [overflow-wrap:anywhere]">
                      <div className="flex flex-wrap gap-x-2 gap-y-1">
                        <span className="font-medium text-[var(--fg-primary)]">{attempt.round ? `第 ${attempt.round} 次追派` : "初次派单"}</span>
                        <span className="text-[var(--fg-secondary)]">{attempt.organ_name}</span>
                        <span className="text-[var(--fg-secondary)]">{STATUS[attempt.status]?.label ?? attempt.status}</span>
                      </div>
                      {attempt.instruction && <p className="text-[var(--fg-secondary)]">{attempt.instruction}</p>}
                      {attempt.summary && <p className="text-[var(--fg-primary)]">{attempt.summary}</p>}
                      {attempt.reason && <p className="text-[var(--fg-secondary)]">{attempt.reason}</p>}
                    </li>
                  ))}
                </ol>
              </section>
            )}
            {entries.length > 0 && <Timeline entries={entries} structured={structured} />}
            {visible && turn.sessionId && turn.requestId && ["completed", "failed"].includes(task.status) && (
              <TaskLearning key={"learning-" + task.task_id} session={turn.sessionId} request={turn.requestId}
                root={task.task_id} completed={task.status === "completed"} />
            )}
            {result && <TaskOutput key={stepId ?? task.task_id} label={step ? "步骤结果" : "任务结果"} text={result} />}
            {draft && (
              <TaskOutput key={stepId ?? task.task_id} label="草稿" text={draft} streaming={task.status === "running" && (!step || step.status === "running")} />
            )}
            {paths.length > 0 && (
              <section hidden={displayedPaths.length === 0} className="min-w-0 space-y-2">
                <h3 className="text-xs font-semibold text-[var(--fg-primary)]">产物</h3>
                <ArtifactGallery
                  taskId={task.task_id}
                  paths={paths}
                  visibleIndexes={artifactIndexes}
                  compact
                  openIndexRequest={visible && focusedTaskId === task.task_id ? openArtifactIndex : null}
                  onClearOpenRequest={clearFocusedArtifact}
                />
              </section>
            )}
            {!entries.length && !result && !draft && !displayedPaths.length && (
              <p className="text-xs leading-relaxed text-[var(--fg-secondary)] [overflow-wrap:anywhere]">{waitingText}</p>
            )}
          </div>
        </div>
        {hasNewOutput && (
          <div className="pointer-events-none absolute inset-x-0 bottom-3 flex justify-center px-3">
            <Button type="button" size="sm" className="pointer-events-auto rounded-full shadow-md" onClick={() => {
              scrollRef.current?.focus({ preventScroll: true });
              jumpToLatest();
            }}>
              <ArrowDown className="size-3.5 text-[var(--accent-neural)]" aria-hidden="true" />
              新输出
            </Button>
          </div>
        )}
      </div>

      {approvals.length > 0 && (
        <div className="max-h-[min(8rem,22dvh)] shrink-0 space-y-1 overflow-y-auto overscroll-contain border-t border-[var(--status-warn)]/25 bg-[var(--accent-neural-soft)] px-3.5 py-2">
          {approvals.map((item) => (
            <div key={item.task_id} className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
              <span className="inline-flex min-w-0 items-center gap-1.5 text-xs font-medium text-[var(--fg-primary)]">
                <ShieldAlert className="size-3.5 shrink-0 text-[var(--status-warn)]" aria-hidden="true" />
                {approvals.length > 1 && item.organ_name ? `${item.organ_name}等待确认` : "等待确认"}
              </span>
              <Button variant="ghost" size="xs" type="button" onClick={() => onJumpToApproval(item.task_id)}>
                前往确认
                <ArrowUpRight className="size-3" aria-hidden="true" />
              </Button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function SpecialistLivePane({ visible, onJumpToApproval }: { visible: boolean; onJumpToApproval: (approvalId: string) => void }) {
  const turns = useNeuralStore((s) => s.turns);
  const sessionReady = useNeuralStore((s) => s.sessionReady);
  const tasksById = useNeuralStore((s) => s.tasksById);
  const focusedTaskId = useNeuralStore((s) => s.focusedTaskId);
  const openSpecialistTask = useNeuralStore((s) => s.openSpecialistTask);
  const tasks = useMemo(() => getSessionTasks(turns, tasksById), [turns, tasksById]);
  const selected = tasks.find(({ task }) => task.task_id === focusedTaskId)
    ?? tasks.find(({ task }) => task.status === "running" || task.status === "held")
    ?? tasks[0];

  if (!selected) {
    return (
      <div className="flex flex-1 flex-col items-center justify-center gap-2 px-4 py-8 text-center text-xs text-[var(--fg-secondary)]">
        <span className="grid size-9 place-items-center rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
          <Cpu className="size-4 text-[var(--fg-secondary)]" aria-hidden="true" />
        </span>
        <p>{sessionReady ? "本对话暂无专员任务" : "正在读取专员任务…"}</p>
      </div>
    );
  }

  return (
    <>
      {tasks.length > 1 && (
        <div className="relative shrink-0 border-b border-[var(--border-subtle)] px-3.5 py-2.5">
          <select
            aria-label="切换专员任务"
            value={selected.task.task_id}
            onChange={(event) => openSpecialistTask(event.target.value)}
            className={SELECT_STYLE}
          >
            {tasks.map(({ task, turn }) => {
              const request = (task.request || turn.userText || "").trim().replace(/\s+/g, " ");
              const summary = request.length > 32 ? `${request.slice(0, 32)}…` : request;
              return (
                <option key={task.task_id} value={task.task_id}>
                  {task.organ_name} · {STATUS[task.status]?.label ?? "状态未知"}{summary && ` · ${summary}`}
                </option>
              );
            })}
          </select>
          <ChevronDown className="pointer-events-none absolute right-5 top-1/2 size-3.5 -translate-y-1/2 text-[var(--fg-secondary)]" aria-hidden="true" />
        </div>
      )}
      <TaskLiveView key={selected.task.task_id} {...selected} visible={visible} onJumpToApproval={onJumpToApproval} />
    </>
  );
}
