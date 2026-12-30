import { useEffect, useRef, useState, type ReactNode } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  BookmarkCheck,
  BookmarkPlus,
  Brain,
  Check,
  ChevronDown,
  CircleSlash,
  Copy,
  FileDiff,
  GitBranch,
  GitMerge,
  Info,
  ListTree,
  MessageSquareReply,
  Paperclip,
  RotateCcw,
  ShieldAlert,
  Sparkles,
  Users,
} from "lucide-react";
import { SpecialistInlineCard } from "@/components/chat/SpecialistInlineCard";
import { TaskFeedbackButtons } from "@/components/chat/TaskLearning";
import type {
  ActiveTaskItem,
  ConversationTurn,
  HeldApproval,
  TurnMetrics,
} from "@/types/neural";
import { useNeuralStore } from "@/store/useNeuralStore";
import { cn, formatShortTime } from "@/lib/utils";
import { MarkdownView } from "@/components/ui/MarkdownView";
import { Badge, Button } from "@/components/ui/primitives";

function SupervisorThinkingBlock({
  text,
  streaming,
}: {
  text: string;
  streaming: boolean;
}) {
  const [open, setOpen] = useState(streaming);
  const userToggledRef = useRef(false);
  const prevStreamingRef = useRef(streaming);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const prev = prevStreamingRef.current;
    prevStreamingRef.current = streaming;
    if (!prev && streaming) {
      userToggledRef.current = false;
      setOpen(true);
    } else if (prev && !streaming && !userToggledRef.current) {
      setOpen(false);
    }
  }, [streaming]);

  useEffect(() => {
    if (streaming && open && scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [streaming, open, text]);

  return (
    <div className="max-w-[86%] text-[13px]">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => {
          userToggledRef.current = true;
          setOpen((v) => !v);
        }}
        className="-ml-1 inline-flex cursor-pointer items-center gap-1.5 rounded-full px-2 py-1 text-[var(--fg-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]"
      >
        <Brain
          className={cn(
            "size-3.5 shrink-0 text-[var(--accent-primary)]",
            streaming && "motion-safe:animate-pulse"
          )}
          aria-hidden="true"
        />
        <span className={cn(streaming && "text-shimmer")}>
          {streaming ? "正在思考…" : "已思考"}
        </span>
        <span className="font-mono text-[11px] tabular-nums text-[var(--fg-muted)]/85">
          · {text.length} 字
        </span>
        <ChevronDown
          className={cn("size-3.5 transition-transform duration-200", open && "rotate-180")}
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
            className="overflow-hidden"
          >
            <div
              ref={scrollRef}
              className="thinking-prose mt-1.5 max-h-52 overflow-y-auto whitespace-pre-wrap rounded-r-xl border-l-2 border-[var(--border-strong)]/80 bg-[var(--bg-recessed)]/70 px-3.5 py-2.5 text-[13px] leading-[1.72] text-[var(--fg-secondary)] [overflow-wrap:anywhere]"
            >
              {text}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

const BUBBLE_ACTION =
  "grid size-7 cursor-pointer place-items-center rounded-full text-[var(--fg-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)] disabled:cursor-default";

function describeMetrics(metrics: TurnMetrics | undefined): string {
  if (!metrics) return "";
  const seconds = (ms: number) => `${(ms / 1000).toFixed(1)} 秒`;
  const tokens = (count: number) => `${count.toLocaleString()} tok`;
  const cacheRate = metrics.cached_tokens && metrics.input_tokens
    ? `（${Math.min(100, Math.round((metrics.cached_tokens / metrics.input_tokens) * 100))}%）`
    : "";
  return [
    metrics.model && `模型：${metrics.model}`,
    metrics.end_to_end_ms && `端到端耗时：${seconds(metrics.end_to_end_ms)}`,
    metrics.elapsed_ms && `总管耗时：${seconds(metrics.elapsed_ms)}`,
    metrics.input_tokens != null && `总管输入：${tokens(metrics.input_tokens)}`,
    metrics.output_tokens != null && `总管输出：${tokens(metrics.output_tokens)}`,
    metrics.specialist_tokens && `专员消耗：${tokens(metrics.specialist_tokens)}`,
    metrics.review_tokens && `复核消耗：${tokens(metrics.review_tokens)}`,
    metrics.cached_tokens && `缓存命中：${tokens(metrics.cached_tokens)}${cacheRate}`,
  ].filter(Boolean).join("\n");
}

function RunDetails({ createdAt, metrics }: { createdAt?: string; metrics?: TurnMetrics }) {
  const [open, setOpen] = useState(false);
  const details = describeMetrics(metrics);
  if (!details) return null;
  return (
    <span className="relative">
      <button
        type="button"
        aria-label="本轮用量"
        aria-expanded={open}
        title="本轮用量"
        onClick={() => setOpen((v) => !v)}
        onBlur={() => setOpen(false)}
        onKeyDown={(e) => {
          if (e.key === "Escape") setOpen(false);
        }}
        className={cn(BUBBLE_ACTION, open && "bg-[var(--bg-hover)] text-[var(--fg-primary)]")}
      >
        <Info className="size-3.5" aria-hidden="true" />
      </button>
      {open && (
        <span
          role="status"
          className="glass absolute bottom-full left-0 z-20 mb-1.5 w-max max-w-64 whitespace-pre-line rounded-xl px-3 py-2 text-left text-xs leading-relaxed tabular-nums text-[var(--fg-primary)] sm:left-auto sm:right-0"
        >
          {createdAt && `${formatShortTime(createdAt)}\n`}
          {details}
        </span>
      )}
    </span>
  );
}

function MarkdownReplyBlock({
  text,
  isStreaming = false,
  isReplying = false,
  isDanger = false,
  createdAt,
  metrics,
  feedbackTarget,
  onOpenTrace,
}: {
  text: string;
  isStreaming?: boolean;
  isReplying?: boolean;
  isDanger?: boolean;
  createdAt?: string;
  metrics?: TurnMetrics;
  feedbackTarget?: { session: string; request: string; taskId: string };
  onOpenTrace?: () => void;
}) {
  const [copied, setCopied] = useState(false);
  const [pinnedToMemory, setPinnedToMemory] = useState(false);
  const workingState = useNeuralStore((s) => s.latestDesktop?.memory_context?.working_state ?? s.memoryContext?.working_state);
  const updateWorkingState = useNeuralStore((s) => s.updateWorkingState);
  const pushToast = useNeuralStore((s) => s.pushToast);

  const copyAll = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      pushToast("已复制回复内容", "ok");
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      pushToast("复制失败，请检查剪贴板权限", "danger");
    }
  };

  const pinToMemory = async () => {
    if (!workingState || pinnedToMemory) return;
    const summary = text
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/[#>*`_\-\[\]]+/g, " ")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 100);
    if (!summary) return;
    await updateWorkingState(workingState.topic_id, {
      decisions: [...workingState.decisions, { text: summary }],
    });
    setPinnedToMemory(true);
    pushToast("已存入当前任务记忆卡", "ok");
  };

  const memoryLabel = pinnedToMemory ? "已存入任务记忆" : "存入任务记忆";

  return (
    <div className="group/reply flex flex-col items-start gap-1 sm:flex-row sm:items-end">
      <div className={cn("bubble bubble-agent min-w-0 max-w-full sm:max-w-[86%]", isDanger && "bubble-danger")}>
        <MarkdownView text={text} variant="chat" streaming={isStreaming} />
      </div>

      {!isReplying && (
        <div
          className={cn(
            "flex shrink-0 items-center transition-opacity duration-150 pointer-coarse:opacity-100",
            copied || pinnedToMemory
              ? "opacity-100"
              : "opacity-0 group-focus-within/reply:opacity-100 group-hover/reply:opacity-100"
          )}
        >
          <button
            type="button"
            onClick={() => void copyAll()}
            aria-label={copied ? "已复制" : "复制回复内容"}
            title={createdAt ? `复制回复内容 · ${formatShortTime(createdAt)}` : "复制回复内容"}
            className={BUBBLE_ACTION}
          >
            {copied ? <Check className="size-3.5 text-[var(--status-ok)]" /> : <Copy className="size-3.5" />}
          </button>
          {feedbackTarget && !isDanger && (
            <TaskFeedbackButtons
              compact
              session={feedbackTarget.session}
              request={feedbackTarget.request}
              taskId={feedbackTarget.taskId}
            />
          )}
          {workingState && !isDanger && (
            <button
              type="button"
              onClick={() => void pinToMemory()}
              disabled={pinnedToMemory}
              aria-label={memoryLabel}
              title={memoryLabel}
              className={BUBBLE_ACTION}
            >
              {pinnedToMemory ? (
                <BookmarkCheck className="size-3.5 text-[var(--status-ok)]" />
              ) : (
                <BookmarkPlus className="size-3.5" />
              )}
            </button>
          )}
          {onOpenTrace && (
            <button
              type="button"
              onClick={onOpenTrace}
              aria-label="查看调用链追踪"
              title="查看调用链追踪"
              className={BUBBLE_ACTION}
            >
              <ListTree className="size-3.5" />
            </button>
          )}
          <RunDetails createdAt={createdAt} metrics={metrics} />
        </div>
      )}
    </div>
  );
}

interface ParsedMergeInfo {
  branch: string;
  commit: string;
  files: string[];
  verification: string;
  extraLines: string[];
}

function isMergeHeader(text: string): boolean {
  return text.startsWith("统一合并编排改动") || (text.startsWith("合并 ") && text.split("\n", 1)[0].includes(" 的改动"));
}

function isBaselineHeader(text: string): boolean {
  return text.startsWith("初始化 Git 仓库并建立初始基线提交") || text.startsWith("建立 Git 初始基线提交");
}

function parseMergeInstruction(raw: string): ParsedMergeInfo | null {
  const lines = raw
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
  if (!lines.length) return null;
  if (!isMergeHeader(lines[0])) {
    return null;
  }
  let branch = "";
  let commit = "";
  let files: string[] = [];
  let verification = "";
  const extraLines: string[] = [];

  for (const line of lines.slice(1)) {
    if (line.startsWith("分支 ")) {
      branch = line.slice(3).trim();
    } else if (line.startsWith("提交 ")) {
      commit = line.slice(3).trim();
    } else if (line.startsWith("文件 ")) {
      files = line
        .slice(3)
        .split("、")
        .map((s) => s.trim())
        .filter(Boolean);
    } else if (line.startsWith("验收 ") || line.includes("验收退出码") || line === "步骤验收已通过" || line === "未指定验收命令") {
      verification = line.startsWith("验收 ") ? line.slice(2).trimStart() : line;
    } else {
      extraLines.push(line);
    }
  }
  return { branch, commit, files, verification, extraLines };
}

interface ParsedBaselineInfo {
  branch: string;
  directory: string;
  scope: string;
  samples: string[];
}

function parseBaselineInstruction(raw: string): ParsedBaselineInfo | null {
  const lines = raw
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
  if (!lines.length) return null;
  if (!isBaselineHeader(lines[0])) {
    return null;
  }
  let branch = "";
  let directory = "";
  let scope = "";
  let samples: string[] = [];
  for (const line of lines.slice(1)) {
    if (line.startsWith("目录 ")) {
      directory = line.slice(3).trim();
    } else if (line.startsWith("分支 ")) {
      branch = line.slice(3).trim();
    } else if (line.startsWith("范围 ")) {
      scope = line.slice(3).trim();
    } else if (line.startsWith("示例 ")) {
      samples = line
        .slice(3)
        .split("、")
        .map((s) => s.trim())
        .filter(Boolean);
    }
  }
  return { branch, directory, scope, samples };
}

/** Everyday tool calls held by policy. Any other rule, including an unknown one, keeps the red warning style. */
const ROUTINE_RULES = new Set(["shell_command", "workspace_write", "organ_extra_tool_approval"]);

const APPROVAL_ROW =
  "flex w-full min-w-0 cursor-pointer items-center gap-2 rounded-full px-1 py-1 text-left text-[13px] text-[var(--fg-secondary)] transition-colors hover:text-[var(--fg-primary)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]";

function isMergeApproval(approval: HeldApproval): boolean {
  return (
    approval.approval_kind === "merge" ||
    approval.matched_rule === "merge_worktree_changes" ||
    (approval.reason || "").includes("合并到工单的目标分支") ||
    isMergeHeader(approval.instruction || "")
  );
}

function isBaselineApproval(approval: HeldApproval): boolean {
  return (
    approval.approval_kind === "git_baseline" ||
    approval.matched_rule === "init_git_baseline" ||
    (approval.reason || "").includes("建立初始基线提交") ||
    isBaselineHeader(approval.instruction || "")
  );
}

function getApprovalStatus(approval: HeldApproval): string {
  return approval.status ?? approval.resolved ?? "pending";
}

function describeDecision(approval: HeldApproval): string {
  const status = getApprovalStatus(approval);
  if (status === "interrupted") return "已中断";
  if (status === "approved") {
    return isMergeApproval(approval) ? "已批准" : isBaselineApproval(approval) ? "已建立基线" : "已允许";
  }
  if (status === "rejected") {
    return isMergeApproval(approval) ? "未合并" : isBaselineApproval(approval) ? "未初始化" : "已取消";
  }
  return "待确认";
}

/** Decided approvals of one turn: a single line, or one disclosure that counts each outcome. */
function DecidedApprovals({ approvals, renderCard }: { approvals: HeldApproval[]; renderCard: (approval: HeldApproval) => ReactNode }) {
  if (approvals.length < 2) return <>{approvals.map(renderCard)}</>;
  const outcomes = new Map<string, number>();
  for (const approval of approvals) {
    const outcome = describeDecision(approval);
    outcomes.set(outcome, (outcomes.get(outcome) ?? 0) + 1);
  }
  const allApproved = approvals.every((approval) => getApprovalStatus(approval) === "approved");
  const SummaryIcon = allApproved ? Check : ShieldAlert;
  return (
    <details className="group/decided">
      <summary className={cn(APPROVAL_ROW, "list-none [&::-webkit-details-marker]:hidden")}>
        <SummaryIcon className={cn("size-3.5 shrink-0", allApproved && "text-[var(--status-ok)]")} aria-hidden="true" />
        <span className="tabular-nums">
          {[...outcomes].map(([outcome, count]) => `${outcome} ${count} 项操作`).join("，")}
        </span>
        <ChevronDown
          className="size-3.5 shrink-0 text-[var(--fg-muted)] transition-transform duration-200 group-open/decided:rotate-180"
          aria-hidden="true"
        />
      </summary>
      <div className="space-y-0.5 pl-[22px] pt-0.5">{approvals.map(renderCard)}</div>
    </details>
  );
}

export function ApprovalGateCard({
  approval,
  showRequest,
  onResolve,
  onViewPatch,
  hasPatch,
}: {
  approval: HeldApproval;
  /** False when the thread already shows the request. A follow-up joins earlier messages and ends with the latest one. */
  showRequest: boolean;
  onResolve: (
    taskId: string,
    approved: boolean,
    options?: { feedback?: string; grantScope?: "once" | "session_rule" }
  ) => Promise<void>;
  onViewPatch?: () => void;
  hasPatch?: boolean;
}) {
  const [submitting, setSubmitting] = useState(false);
  const [showFeedback, setShowFeedback] = useState(false);
  const [feedbackText, setFeedbackText] = useState("");
  const [expanded, setExpanded] = useState(false);
  const status = getApprovalStatus(approval);
  const isPending = status === "pending";

  const isMerge = isMergeApproval(approval);
  const isBaseline = isBaselineApproval(approval);
  const isPeer =
    approval.approval_kind === "peer" ||
    approval.matched_rule === "peer_consultation" ||
    (approval.reason || "").includes("共享空间里的同伴");
  const isNeuralGate = isMerge || isBaseline;
  const isRoutine = ROUTINE_RULES.has(approval.matched_rule ?? "");
  const showPatch = Boolean(hasPatch && isMerge && onViewPatch);

  const mergeInfo = isMerge ? parseMergeInstruction(approval.instruction) : null;
  const baselineInfo = isBaseline ? parseBaselineInstruction(approval.instruction) : null;

  const handleDecision = async (
    approved: boolean,
    options?: { feedback?: string; grantScope?: "once" | "session_rule" }
  ) => {
    if (submitting) return;
    setSubmitting(true);
    try {
      await onResolve(approval.task_id, approved, options);
      setShowFeedback(false);
      setFeedbackText("");
    } finally {
      setSubmitting(false);
    }
  };

  const title = isMerge
    ? "代码改动已就绪，确认是否合并"
    : isBaseline
    ? "工作区尚未建立 Git 基线，确认初始化"
    : isPeer
    ? "确认向共享空间同伴发送请求"
    : isRoutine
    ? `${approval.organ_name || "专员"}想执行一项操作`
    : "敏感操作需要你的确认";

  const badgeText = describeDecision(approval);

  if (!isPending && !expanded) {
    return (
      <button type="button" aria-expanded={false} onClick={() => setExpanded(true)} className={APPROVAL_ROW}>
        {status === "approved" ? (
          <Check className="size-3.5 shrink-0 text-[var(--status-ok)]" aria-hidden="true" />
        ) : (
          <CircleSlash className="size-3.5 shrink-0" aria-hidden="true" />
        )}
        <span className="shrink-0">{badgeText}</span>
        <span className="min-w-0 truncate text-[var(--fg-muted)]">
          {(approval.instruction || title).trim().split("\n")[0]}
        </span>
        <ChevronDown className="size-3.5 shrink-0 text-[var(--fg-muted)]" aria-hidden="true" />
      </button>
    );
  }

  return (
    <div
      data-approval-pending={isPending ? "true" : undefined}
      className={cn(
        "space-y-3.5 rounded-[22px] border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-[13px]",
        isPending && "shadow-[var(--shadow-float)]"
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div
          className={cn(
            "flex items-center gap-2 text-[15px] font-medium",
            isNeuralGate || isRoutine ? "text-[var(--fg-primary)]" : "text-[var(--status-danger-ink)]"
          )}
        >
          {isMerge ? (
            <GitMerge className="h-4 w-4 shrink-0 text-[var(--accent-neural)]" />
          ) : isBaseline ? (
            <GitBranch className="h-4 w-4 shrink-0 text-[var(--accent-neural)]" />
          ) : isPeer ? (
            <Users className="h-4 w-4 shrink-0 text-[var(--accent-neural)]" />
          ) : (
            <ShieldAlert className={cn("h-4 w-4 shrink-0", isRoutine && "text-[var(--status-warn)]")} />
          )}
          <span>{title}</span>
        </div>
        {!isPending && (
          <div className="flex items-center gap-1.5">
            <Badge tone={status === "approved" ? "ok" : "neutral"}>{badgeText}</Badge>
            <Button type="button" variant="ghost" size="xs" aria-expanded onClick={() => setExpanded(false)}>
              收起
            </Button>
          </div>
        )}
      </div>

      {approval.reason && (
        <div className="text-[var(--fg-secondary)]">{approval.reason}</div>
      )}

      {mergeInfo ? (
        <div className="rounded-2xl bg-[var(--bg-sidebar)] p-3 space-y-2">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-[var(--fg-secondary)]">
            {mergeInfo.branch && (
              <span>
                分支：<code className="font-mono text-[var(--fg-primary)]">{mergeInfo.branch}</code>
              </span>
            )}
            {mergeInfo.commit && (
              <span>
                提交：<code className="font-mono text-[var(--fg-primary)]">{mergeInfo.commit.slice(0, 8)}</code>
              </span>
            )}
            {mergeInfo.verification && (
              <span>
                验证：<strong className="font-medium text-[var(--fg-primary)]">{mergeInfo.verification}</strong>
              </span>
            )}
          </div>

          {mergeInfo.files.length > 0 && (
            <div className="flex flex-wrap gap-1.5 pt-0.5">
              {mergeInfo.files.map((f) => (
                <code
                  key={f}
                  className="rounded-md bg-[var(--bg-surface)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--fg-primary)]"
                >
                  {f}
                </code>
              ))}
            </div>
          )}

          {mergeInfo.extraLines.length > 0 && (
            <pre className="overflow-x-auto pt-1 font-mono text-[11px] leading-relaxed text-[var(--fg-muted)] whitespace-pre-wrap">
              {mergeInfo.extraLines.join("\n")}
            </pre>
          )}
        </div>
      ) : baselineInfo ? (
        <div className="rounded-2xl bg-[var(--bg-sidebar)] p-3 space-y-2">
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-[var(--fg-secondary)]">
            {baselineInfo.branch && (
              <span>
                分支：<code className="font-mono text-[var(--fg-primary)]">{baselineInfo.branch}</code>
              </span>
            )}
            {baselineInfo.scope && (
              <span>
                范围：<strong className="font-medium text-[var(--fg-primary)]">{baselineInfo.scope}</strong>
              </span>
            )}
          </div>
          {baselineInfo.directory && (
            <div className="text-[11px] text-[var(--fg-muted)] break-all">
              目录：<code className="font-mono text-[var(--fg-secondary)]">{baselineInfo.directory}</code>
            </div>
          )}
          {baselineInfo.samples.length > 0 && (
            <div className="flex flex-wrap gap-1.5 pt-0.5">
              {baselineInfo.samples.map((f) => (
                <code
                  key={f}
                  className="rounded-md bg-[var(--bg-surface)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--fg-primary)]"
                >
                  {f}
                </code>
              ))}
            </div>
          )}
        </div>
      ) : (
        <div className="space-y-2">
          {showRequest && (
            <div className="space-y-1 rounded-2xl bg-[var(--bg-sidebar)] px-3.5 py-3">
              <div className="text-xs text-[var(--fg-muted)]">你的需求</div>
              <div className="whitespace-pre-wrap leading-relaxed">{approval.user_request}</div>
            </div>
          )}
          <div
            role="group"
            aria-label={`即将执行的操作（${approval.organ_name || approval.organ_id || "专员"}）`}
            className="whitespace-pre-wrap rounded-2xl bg-[var(--bg-sidebar)] px-3.5 py-3 font-mono text-[13px] leading-relaxed [overflow-wrap:anywhere]"
          >
            {approval.instruction}
          </div>
        </div>
      )}

      {status === "interrupted" ? (
        <div className="text-right text-[11px] text-[var(--fg-muted)]">
          等待已结束，如需继续请重新发起。
        </div>
      ) : !isPending ? (
        <div className="space-y-1.5 text-[11px] text-[var(--fg-muted)]">
          <div className="flex items-center justify-between gap-2">
            <span>
              {showPatch ? (
                <button
                  type="button"
                  onClick={onViewPatch}
                  className="inline-flex items-center gap-1 text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] underline underline-offset-2 cursor-pointer"
                >
                  <FileDiff className="h-3.5 w-3.5" />
                  <span>查看代码改动 Diff</span>
                </button>
              ) : null}
            </span>
            <span>
              处理结果：{status === "approved"
                ? isMerge
                  ? "已批准合并"
                  : isBaseline
                  ? "已初始化 Git 基线并继续执行"
                  : approval.grant_scope === "session_rule"
                  ? "已允许（本会话同类免确认）"
                  : "已允许执行"
                : isMerge
                ? "未合并（项目文件保持原样）"
                : isBaseline
                ? "未初始化（目录保持未改动）"
                : "已拒绝"}
            </span>
          </div>
          {approval.decision_feedback && (
            <div className="rounded-xl bg-[var(--bg-sidebar)] px-3 py-2 text-[11px] text-[var(--fg-secondary)]">
              拒绝意见：{approval.decision_feedback}
            </div>
          )}
        </div>
      ) : (
        <div className="space-y-2">
          {showFeedback && (
            <div className="flex items-center gap-2">
              <input
                type="text"
                value={feedbackText}
                onChange={(e) => setFeedbackText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && feedbackText.trim()) {
                    e.preventDefault();
                    void handleDecision(false, { feedback: feedbackText });
                  }
                }}
                placeholder="说明拒绝原因或修改建议，按 Enter 提交..."
                className="min-w-0 flex-1 rounded-full bg-[var(--bg-elevated)] px-3.5 py-2 text-[13px] text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-primary)]/50"
                autoFocus
              />
              <Button
                variant="secondary"
                size="sm"
                disabled={submitting || !feedbackText.trim()}
                onClick={() => void handleDecision(false, { feedback: feedbackText })}
              >
                发送并拒绝
              </Button>
            </div>
          )}
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5">
              {showPatch && (
                <Button variant="secondary" size="sm" onClick={onViewPatch}>
                  <FileDiff className="h-3.5 w-3.5 text-[var(--accent-neural)]" />
                  <span>查看改动 Diff</span>
                </Button>
              )}
              <Button
                variant="ghost"
                size="sm"
                disabled={submitting}
                onClick={() => setShowFeedback((v) => !v)}
              >
                <MessageSquareReply className="h-3.5 w-3.5" />
                <span>{showFeedback ? "收起意见" : "带意见拒绝"}</span>
              </Button>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="secondary"
                size="sm"
                disabled={submitting}
                onClick={() => void handleDecision(false)}
              >
                {isMerge ? "暂不合并" : isBaseline ? "暂不初始化" : "取消"}
              </Button>
              {approval.allow_session_grant && !isNeuralGate && (
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={submitting}
                  onClick={() => void handleDecision(true, { grantScope: "session_rule" })}
                >
                  本会话允许同类
                </Button>
              )}
              <Button
                variant={isNeuralGate || isRoutine ? "primary" : "danger"}
                size="sm"
                disabled={submitting}
                onClick={() => void handleDecision(true, { grantScope: "once" })}
              >
                {submitting
                  ? "正在提交…"
                  : isMerge
                  ? "批准合并"
                  : isBaseline
                  ? "确认初始化并继续"
                  : isPeer
                  ? "确认发送"
                  : "允许执行"}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function UserMessageBubble({
  text,
  createdAt,
}: {
  text: string;
  createdAt?: string;
}) {
  const [copied, setCopied] = useState(false);
  const pushToast = useNeuralStore((s) => s.pushToast);

  const copyMessage = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      pushToast("已复制消息", "ok");
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      pushToast("复制失败，请检查剪贴板权限", "danger");
    }
  };

  return (
    <div className="group/user flex w-full items-end justify-end gap-1">
      <div
        className={cn(
          "flex shrink-0 items-center transition-opacity duration-150 pointer-coarse:opacity-100",
          copied
            ? "opacity-100"
            : "opacity-0 group-focus-within/user:opacity-100 group-hover/user:opacity-100"
        )}
      >
        <button
          type="button"
          onClick={() => void copyMessage()}
          aria-label={copied ? "已复制" : "复制消息"}
          title={createdAt ? `复制消息 · ${formatShortTime(createdAt)}` : "复制消息"}
          className={BUBBLE_ACTION}
        >
          {copied ? <Check className="size-3.5 text-[var(--status-ok)]" /> : <Copy className="size-3.5" />}
        </button>
      </div>
      <div
        className="bubble bubble-user thinking-prose max-w-[78%] whitespace-pre-wrap text-[15px] leading-[1.62]"
        title={createdAt ? formatShortTime(createdAt) : undefined}
      >
        {text}
      </div>
    </div>
  );
}

export function TurnItem({
  turn,
  task,
}: {
  turn: ConversationTurn;
  task?: ActiveTaskItem;
}) {
  const selectNeuron = useNeuralStore((s) => s.selectNeuron);
  const openMemory = useNeuralStore((s) => s.setRightInspectorOpen);
  const setRightPanelTab = useNeuralStore((s) => s.setRightPanelTab);
  const openSpecialistTask = useNeuralStore((s) => s.openSpecialistTask);
  const openTrace = useNeuralStore((s) => s.openTrace);
  const resolveApproval = useNeuralStore((s) => s.resolveApproval);
  const sendMessage = useNeuralStore((s) => s.sendMessage);

  const traceNodes = turn.trace?.top_nodes ?? [];
  const recalledHabits = traceNodes.filter(
    (item) => item.neuron.neuron_type === "habit"
  );
  const isStreaming = Boolean(!turn.replyText && turn.streamingText && turn.pending);
  const taskList =
    turn.tasks && turn.tasks.length > 0 ? turn.tasks : task ? [task] : [];
  const displayedText = turn.replyPreviewText || turn.replyText || turn.streamingText || "";
  const approvalList =
    turn.approvals && turn.approvals.length > 0
      ? turn.approvals
      : turn.heldApproval
      ? [turn.heldApproval]
      : [];
  const approvalIds = new Set(approvalList.map((a) => a.task_id));

  // Filter out pure duplicate system notice ("专员要执行一项需要批准的操作。")
  // and replies whose exact text is already shown as a failed specialist card's inline output.
  const failedTaskTexts = new Set(
    taskList
      .filter((t) => t.status === "failed" && (t.final_text || t.one_line_status))
      .map((t) => (t.final_text || t.one_line_status).trim())
  );
  const visibleExtraReplies = (turn.extraReplies ?? []).filter(
    (r) => !(r.approval_id && approvalIds.has(r.approval_id)) && !failedTaskTexts.has((r.preview_text ?? r.text).trim())
  );

  const renderApproval = (approval: HeldApproval) => {
    const ownerId = approval.parent_task_id ?? approval.task_id;
    const owner = taskList.find((item) => item.task_id === ownerId);
    const patchIndex = owner?.artifact_paths?.findIndex((path) => path.split("/").at(-1) === `${ownerId}_changes.patch`) ?? -1;
    return (
      <div key={approval.task_id} id={`task-approval-${approval.task_id}`} tabIndex={-1} className="rounded-[22px]">
        <ApprovalGateCard
          approval={approval}
          showRequest={!turn.userText?.trim() || !approval.user_request.trim().endsWith(turn.userText.trim())}
          onResolve={resolveApproval}
          hasPatch={patchIndex >= 0}
          onViewPatch={patchIndex >= 0 ? () => openSpecialistTask(ownerId, patchIndex) : undefined}
        />
      </div>
    );
  };

  const hasAgentContent =
    recalledHabits.length > 0 ||
    Boolean(turn.plasticity?.length) ||
    Boolean(turn.thinkingText || turn.streamingThinking) ||
    taskList.length > 0 ||
    approvalList.length > 0 ||
    Boolean(displayedText) ||
    visibleExtraReplies.length > 0 ||
    Boolean(turn.error) ||
    Boolean(turn.pending);

  return (
    <motion.article
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.2, ease: [0.4, 0, 0.2, 1] }}
      className="space-y-2"
    >
      {turn.userText && (
        <div className="flex flex-col items-end gap-1.5">
          <UserMessageBubble text={turn.userText} createdAt={turn.userCreatedAt} />
          {turn.attachments && turn.attachments.length > 0 && (
            <div className="flex max-w-[78%] flex-wrap justify-end gap-1.5">
              {turn.attachments.map((att, idx) => (
                <span
                  key={`${att.attachment_id || att.rel_path}-${idx}`}
                  title={att.rel_path}
                  className="inline-flex items-center gap-1.5 rounded-full bg-[var(--bg-elevated)] px-3 py-1 text-xs text-[var(--fg-secondary)]"
                >
                  <Paperclip className="size-3" aria-hidden="true" />
                  <span className="max-w-[160px] truncate">{att.name}</span>
                </span>
              ))}
            </div>
          )}
        </div>
      )}

      {hasAgentContent && (
        <div className="space-y-2">
          {recalledHabits.length > 0 && (
            <div className="flex flex-wrap items-center gap-x-1 gap-y-0.5 px-1 text-xs text-[var(--fg-muted)]">
              <button
                type="button"
                onClick={() => {
                  setRightPanelTab("memory");
                  openMemory(true);
                }}
                className="cursor-pointer rounded-full py-0.5 hover:text-[var(--fg-primary)]"
              >
                参考了 {recalledHabits.length} 条长期偏好
              </button>
              {recalledHabits.map((h) => (
                <button
                  key={h.neuron.neuron_id}
                  type="button"
                  onClick={() => selectNeuron(h.neuron.neuron_id, true)}
                  title={h.neuron.core_summary}
                  className="max-w-56 cursor-pointer truncate rounded-full px-2 py-0.5 text-[var(--accent-neural-ink)] transition-colors hover:bg-[var(--accent-neural-soft)]"
                >
                  {h.neuron.title}
                </button>
              ))}
            </div>
          )}

          {turn.plasticity
            ?.filter(
              (p) =>
                p.reason === "habit_encoded" ||
                p.reason === "habit_forgotten" ||
                p.reason === "user_correction"
            )
            .map((p) => (
              <div
                key={p.id}
                className="px-1 text-xs"
              >
                <span className="flex items-center gap-1.5 text-[var(--fg-secondary)]">
                  <Sparkles className="h-3.5 w-3.5 shrink-0 text-[var(--accent-neural)]" />
                  {p.reason === "habit_encoded" && p.newNeuron ? (
                    <span>
                      已记住偏好：
                      <button
                        type="button"
                        onClick={() => selectNeuron(p.newNeuron!.neuron_id, true)}
                        className="ml-1 font-medium text-[var(--fg-primary)] underline decoration-[var(--border-strong)] underline-offset-2 hover:decoration-[var(--accent-neural)] cursor-pointer"
                      >
                        {p.newNeuron.core_summary}
                      </button>
                    </span>
                  ) : p.reason === "habit_forgotten" && p.forgottenNeuron ? (
                    <span>已停用偏好：{p.forgottenNeuron.title}</span>
                  ) : p.reason === "user_correction" ? (
                    <span>已记录你的纠正，后续将调整处理方式</span>
                  ) : (
                    <span>偏好记忆已更新</span>
                  )}
                </span>
              </div>
            ))}

          {(turn.thinkingText || turn.streamingThinking) && (
            <SupervisorThinkingBlock
              text={turn.thinkingText || turn.streamingThinking || ""}
              streaming={Boolean(turn.pending)}
            />
          )}

          {displayedText ? (
            <MarkdownReplyBlock
              text={displayedText}
              isStreaming={isStreaming}
              isReplying={isStreaming || Boolean(turn.pending && displayedText)}
              isDanger={turn.replyLamp === "red" && approvalList.length === 0}
              createdAt={turn.replyCreatedAt}
              metrics={turn.metrics}
              feedbackTarget={(() => {
                const completedTask = [...taskList].reverse().find((t) => t.status === "completed");
                if (!completedTask || !turn.sessionId || !turn.requestId) return undefined;
                return { session: turn.sessionId, request: turn.requestId, taskId: completedTask.task_id };
              })()}
              onOpenTrace={
                turn.traceId || (turn.sessionId && turn.requestId)
                  ? () => openTrace({
                      traceId: turn.traceId,
                      sessionId: turn.sessionId,
                      requestId: turn.requestId,
                    })
                  : undefined
              }
            />
          ) : turn.pending && !turn.thinkingText && !turn.streamingThinking ? (
            <div className="bubble bubble-agent inline-flex items-center" role="status" aria-label="正在思考">
              <span className="typing-dots" aria-hidden="true"><span /><span /><span /></span>
            </div>
          ) : null}

          {taskList.map((item) => (
            <SpecialistInlineCard key={item.task_id} task={item} turn={turn} />
          ))}

          <DecidedApprovals
            approvals={approvalList.filter((item) => getApprovalStatus(item) !== "pending")}
            renderCard={renderApproval}
          />
          <AnimatePresence initial={false}>
            {approvalList
              .filter((item) => getApprovalStatus(item) === "pending")
              .map((approval) => (
                <motion.div
                  key={approval.task_id}
                  initial={{ height: 0, opacity: 0 }}
                  animate={{ height: "auto", opacity: 1, transitionEnd: { overflow: "visible" } }}
                  exit={{ height: 0, opacity: 0, overflow: "hidden", pointerEvents: "none" }}
                  transition={{ duration: 0.24, ease: [0.4, 0, 0.2, 1] }}
                  style={{ overflow: "hidden" }}
                >
                  {renderApproval(approval)}
                </motion.div>
              ))}
          </AnimatePresence>

          {visibleExtraReplies.map((reply) => (
            <MarkdownReplyBlock
              key={reply.event_id}
              text={reply.preview_text ?? reply.text}
              isDanger={reply.lamp === "red"}
              createdAt={reply.created_at}
            />
          ))}

          {turn.error && (
            <div className="bubble bubble-agent bubble-danger flex w-fit max-w-[86%] items-center justify-between gap-3 text-sm text-[var(--status-danger-ink)]">
              <span>{turn.error}</span>
              {turn.userText && (
                <Button
                  type="button"
                  variant="secondary"
                  size="xs"
                  onClick={() => void sendMessage(turn.userText!, turn.attachments)}
                >
                  <RotateCcw className="h-3 w-3" />
                  <span>重试</span>
                </Button>
              )}
            </div>
          )}
        </div>
      )}
    </motion.article>
  );
}
