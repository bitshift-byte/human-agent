import { ArtifactGallery } from "./ArtifactGallery";
import { useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  BookmarkCheck,
  BookmarkPlus,
  Check,
  Copy,
  FileDiff,
  GitBranch,
  GitMerge,
  HelpCircle,
  Loader2,
  MessageSquareReply,
  Paperclip,
  RotateCcw,
  ShieldAlert,
  Sparkles,
  Square,
  Users,
} from "lucide-react";
import type {
  ActiveTaskItem,
  ConversationTurn,
  HeldApproval,
} from "@/types/neural";
import { useNeuralStore } from "@/store/useNeuralStore";
import { cn, formatShortTime } from "@/lib/utils";
import { MarkdownView } from "@/components/ui/MarkdownView";
import { BrandLogo } from "@/components/ui/BrandLogo";
import { Badge, Button } from "@/components/ui/primitives";

const TASK_STATUS_LABELS: Record<string, string> = {
  running: "处理中",
  held: "等待确认",
  completed: "已完成",
  failed: "未完成",
  cancelled: "已取消",
  needs_input: "等待补充信息",
  interrupted: "已中断",
  rejected: "未合并",
};

function MarkdownReplyBlock({
  text,
  isStreaming = false,
  isReplying = false,
  isDanger = false,
  createdAt,
}: {
  text: string;
  isStreaming?: boolean;
  isReplying?: boolean;
  isDanger?: boolean;
  createdAt?: string;
}) {
  const [copied, setCopied] = useState(false);
  const [pinnedToMemory, setPinnedToMemory] = useState(false);
  const workingState = useNeuralStore((s) => s.latestDesktop?.memory_context?.working_state ?? s.memoryContext?.working_state);
  const updateWorkingState = useNeuralStore((s) => s.updateWorkingState);

  const copyAll = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Ignore clipboard error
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
  };

  return (
    <div
      className={cn(
        "group/reply",
        isDanger
          ? "rounded-xl border border-[var(--status-danger)]/35 bg-[var(--status-danger-soft)] px-3.5 py-2.5"
          : ""
      )}
    >
      <MarkdownView text={text} variant="chat" streaming={isStreaming} />

      {isReplying ? (
        <div className="mt-2 inline-flex items-center gap-2 text-xs text-[var(--fg-muted)]">
          <BrandLogo state="replying" size={18} />
          <span>正在回复…</span>
        </div>
      ) : (
        <div className="mt-2 flex items-center gap-3 text-xs text-[var(--fg-muted)]">
          {createdAt && <span className="font-mono text-[11px] tabular-nums">{formatShortTime(createdAt)}</span>}
          <button
            type="button"
            onClick={() => void copyAll()}
            className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 transition hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] cursor-pointer"
            title="复制回复内容"
          >
            {copied ? (
              <>
                <Check className="h-3.5 w-3.5 text-[var(--status-ok)]" />
                <span>已复制</span>
              </>
            ) : (
              <>
                <Copy className="h-3.5 w-3.5" />
                <span>复制</span>
              </>
            )}
          </button>
          {workingState && !isDanger && (
            <button
              type="button"
              onClick={() => void pinToMemory()}
              disabled={pinnedToMemory}
              className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 transition hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] disabled:opacity-75 cursor-pointer"
              title="将此结论要点存入当前任务记忆卡"
            >
              {pinnedToMemory ? (
                <>
                  <BookmarkCheck className="h-3.5 w-3.5 text-[var(--status-ok)]" />
                  <span>已存入任务记忆</span>
                </>
              ) : (
                <>
                  <BookmarkPlus className="h-3.5 w-3.5" />
                  <span>存入任务记忆</span>
                </>
              )}
            </button>
          )}
        </div>
      )}
    </div>
  );
}

function TaskExecutionCard({ task }: { task: ActiveTaskItem }) {
  const selected = useNeuralStore((state) => state.rightInspectorOpen && state.rightPanelTab === "specialist" && state.focusedTaskId === task.task_id);
  const openSpecialistTask = useNeuralStore((state) => state.openSpecialistTask);
  const openBoard = useNeuralStore((state) => state.openBoard);
  const cancelTask = useNeuralStore((state) => state.cancelTask);
  const [stopping, setStopping] = useState(false);
  const isOrchestration = Boolean(task.step_details && task.step_details.length > 0);
  const running = task.status === "running";
  const active = running || task.status === "held";
  const recentFeed = running ? (task.feed ?? []).slice(-2) : [];
  const latestTool = running && task.step_details?.length ? task.feed?.at(-1) : undefined;
  const latestAction = latestTool
    ? [latestTool.title, latestTool.detail].filter(Boolean).join(" · ")
    : task.one_line_status.split(/\r?\n/, 1)[0].replace(/^\s*#{1,6}\s+/, "").trim();
  const status = TASK_STATUS_LABELS[task.status] ?? task.status;
  const summary = task.status === "completed" ? status : latestAction || status;
  const iconClass = "h-3.5 w-3.5 shrink-0";
  const icon = running ? <Loader2 aria-hidden className={cn(iconClass, "motion-safe:animate-spin text-[var(--accent-neural)]")} />
    : task.status === "completed" ? <Check aria-hidden className={cn(iconClass, "text-[var(--status-ok)]")} />
    : task.status === "held" ? <ShieldAlert aria-hidden className={cn(iconClass, "text-[var(--status-warn)]")} />
    : task.status === "needs_input" ? <HelpCircle aria-hidden className={cn(iconClass, "text-[var(--status-warn)]")} />
    : <AlertTriangle aria-hidden className={cn(iconClass, "text-[var(--status-danger)]")} />;

  return (
    <div
      className={cn(
        "overflow-hidden rounded-xl border transition-colors duration-150",
        selected
          ? "border-2 border-[var(--accent-primary)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
          : "border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:border-[var(--accent-primary)]/60"
      )}
    >
      <button
        type="button"
        aria-pressed={selected}
        data-specialist-task-id={task.task_id}
        onClick={() => openSpecialistTask(task.task_id)}
        className="group flex w-full min-w-0 items-center gap-2.5 px-3.5 py-2.5 text-left text-xs transition-colors cursor-pointer hover:bg-[var(--bg-sidebar)]/60 focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]"
      >
        {icon}
        <span className="min-w-0 truncate text-[13px] font-semibold text-[var(--fg-primary)]">
          {task.organ_status === "trial" ? "试用专员 · " : ""}{task.organ_name}
        </span>
        {Boolean(task.followup_timeline?.some((attempt) => attempt.round > 0)) && (
          <span className="shrink-0 rounded-full bg-[var(--bg-elevated)] px-2 py-0.5 text-[10px] font-medium text-[var(--fg-secondary)]">已追派</span>
        )}
        <span className="min-w-0 flex-1 truncate text-[13px] text-[var(--fg-secondary)]">{summary}</span>
        {active && (
          <span
            role="button"
            tabIndex={0}
            aria-label="停止任务"
            onClick={async (e) => {
              e.stopPropagation();
              if (stopping) return;
              setStopping(true);
              try {
                await cancelTask(task.task_id);
              } finally {
                setStopping(false);
              }
            }}
            onKeyDown={async (e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                e.stopPropagation();
                if (stopping) return;
                setStopping(true);
                try {
                  await cancelTask(task.task_id);
                } finally {
                  setStopping(false);
                }
              }
            }}
            className="inline-flex shrink-0 items-center gap-1 rounded-md border border-[var(--status-danger)]/30 bg-[var(--status-danger-soft)] px-2 py-0.5 text-[11px] font-medium text-[var(--status-danger-ink)] hover:opacity-90"
          >
            <Square className="h-2.5 w-2.5 fill-current" />
            <span>{stopping ? "停止中" : "停止"}</span>
          </span>
        )}
        {isOrchestration && (
          <span
            role="button"
            tabIndex={0}
            onClick={(e) => {
              e.stopPropagation();
              openBoard(task.task_id, false);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" || e.key === " ") {
                e.preventDefault();
                e.stopPropagation();
                openBoard(task.task_id, false);
              }
            }}
            className="shrink-0 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2 py-0.5 text-[11px] font-medium text-[var(--fg-primary)] transition hover:border-[var(--accent-primary)] hover:text-[var(--accent-primary)]"
          >
            协作看板
          </span>
        )}
        <span className="flex shrink-0 items-center gap-1 text-[13px] font-medium text-[var(--accent-primary)]">
          {selected ? "已展开" : active ? "查看实况" : "查看回放"}
          <ArrowRight aria-hidden className="h-3.5 w-3.5" />
        </span>
      </button>
      {recentFeed.length > 0 && (
        <div className="border-t border-[var(--border-subtle)] bg-[var(--bg-sidebar)]/60 px-3 py-1.5 space-y-1">
          {recentFeed.map((entry) => (
            <div key={entry.id} className="flex items-center gap-2 text-[11px] text-[var(--fg-secondary)]">
              <span
                className={cn(
                  "h-1.5 w-1.5 shrink-0 rounded-full",
                  entry.status === "running"
                    ? "bg-[var(--accent-neural)] animate-pulse"
                    : entry.status === "error"
                    ? "bg-[var(--status-danger)]"
                    : "bg-[var(--status-ok)]"
                )}
              />
              <span className="shrink-0 font-medium text-[var(--fg-primary)]">{entry.title}</span>
              {entry.detail && entry.detail !== entry.title && (
                <span className="min-w-0 truncate font-mono text-[10px] text-[var(--fg-muted)]">
                  {entry.detail}
                </span>
              )}
            </div>
          ))}
        </div>
      )}
      {isOrchestration && task.status === "completed" && task.artifact_paths?.some(
        (path) => /^(data\/artifacts|app-artifacts)\//.test(path)
      ) && !task.artifact_paths.some((path) => path.endsWith(".patch")) && (
        <div className="@container border-t border-[var(--border-subtle)] px-3 py-2">
          <h4 className="mb-1 text-xs font-medium text-[var(--fg-secondary)]">交付文件</h4>
          <ArtifactGallery taskId={task.task_id} paths={task.artifact_paths} compact />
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

function parseMergeInstruction(raw: string): ParsedMergeInfo | null {
  const lines = raw
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);
  if (!lines.length) return null;
  if (!/^(?:统一合并编排改动|合并\s+\S+\s+的改动)/.test(lines[0])) {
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
      verification = line.replace(/^验收\s+/, "");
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
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);
  if (!lines.length) return null;
  if (!/^(?:初始化 Git 仓库并建立初始基线提交|建立 Git 初始基线提交)/.test(lines[0])) {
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

export function ApprovalGateCard({
  approval,
  onResolve,
  onViewPatch,
  hasPatch,
}: {
  approval: HeldApproval;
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
  const status = approval.status ?? (approval.resolved ?? "pending");
  const isPending = status === "pending";

  const isMerge =
    approval.approval_kind === "merge" ||
    approval.matched_rule === "merge_worktree_changes" ||
    (approval.reason || "").includes("合并到工单的目标分支") ||
    /^(?:统一合并编排改动|合并\s+\S+\s+的改动)/.test(approval.instruction || "");
  const isBaseline =
    approval.approval_kind === "git_baseline" ||
    approval.matched_rule === "init_git_baseline" ||
    (approval.reason || "").includes("建立初始基线提交") ||
    /^(?:初始化 Git 仓库并建立初始基线提交|建立 Git 初始基线提交)/.test(approval.instruction || "");
  const isPeer =
    approval.approval_kind === "peer" ||
    approval.matched_rule === "peer_consultation" ||
    (approval.reason || "").includes("共享空间里的同伴");
  const isNeuralGate = isMerge || isBaseline;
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
    : "敏感操作需要你的确认";

  const badgeText =
    status === "approved"
      ? isMerge
        ? "已批准"
        : isBaseline
        ? "已建立基线"
        : "已允许"
      : status === "rejected"
      ? isMerge
        ? "未合并"
        : isBaseline
        ? "未初始化"
        : "已取消"
      : status === "interrupted"
      ? "已中断"
      : "待确认";

  return (
    <div
      data-approval-pending={isPending ? "true" : undefined}
      className={cn(
        "rounded-xl border border-l-2 bg-[var(--bg-surface)] p-3.5 space-y-3 text-xs",
        isNeuralGate
          ? "border-[var(--border-subtle)] border-l-[var(--accent-neural)]"
          : "border-[var(--border-subtle)] border-l-[var(--status-danger)]"
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div
          className={cn(
            "flex items-center gap-2 font-semibold",
            isNeuralGate ? "text-[var(--fg-primary)]" : "text-[var(--status-danger)]"
          )}
        >
          {isMerge ? (
            <GitMerge className="h-4 w-4 shrink-0 text-[var(--accent-neural)]" />
          ) : isBaseline ? (
            <GitBranch className="h-4 w-4 shrink-0 text-[var(--accent-neural)]" />
          ) : isPeer ? (
            <Users className="h-4 w-4 shrink-0 text-[var(--accent-neural)]" />
          ) : (
            <ShieldAlert className="h-4 w-4 shrink-0" />
          )}
          <span>{title}</span>
        </div>
        <Badge
          tone={
            status === "approved"
              ? "ok"
              : status === "interrupted" || status === "rejected"
              ? "neutral"
              : isNeuralGate
              ? "neural"
              : "danger"
          }
        >
          {badgeText}
        </Badge>
      </div>

      {approval.reason && (
        <div className="text-[var(--fg-secondary)]">{approval.reason}</div>
      )}

      {mergeInfo ? (
        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3 space-y-2">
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
                  className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--fg-primary)]"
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
        <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3 space-y-2">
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
                  className="rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--fg-primary)]"
                >
                  {f}
                </code>
              ))}
            </div>
          )}
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-2.5 space-y-1">
            <div className="text-[11px] text-[var(--fg-muted)]">你的需求</div>
            <div className="whitespace-pre-wrap leading-relaxed text-[var(--fg-primary)]">
              {approval.user_request}
            </div>
          </div>
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-2.5 space-y-1">
            <div className="text-[11px] text-[var(--fg-muted)]">
              即将执行的操作 ({approval.organ_name || approval.organ_id || "专员"})
            </div>
            <div className="whitespace-pre-wrap font-mono text-[11px] leading-relaxed text-[var(--fg-primary)]">
              {approval.instruction}
            </div>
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
            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2.5 py-1.5 text-[11px] text-[var(--fg-secondary)]">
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
                className="min-w-0 flex-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-app)] px-2.5 py-1.5 text-xs text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:border-[var(--accent-neural)] focus:outline-none"
                autoFocus
              />
              <Button
                variant="secondary"
                size="xs"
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
                <Button variant="secondary" size="xs" onClick={onViewPatch}>
                  <FileDiff className="h-3.5 w-3.5 text-[var(--accent-neural)]" />
                  <span>查看改动 Diff</span>
                </Button>
              )}
              <Button
                variant="ghost"
                size="xs"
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
                size="xs"
                disabled={submitting}
                onClick={() => void handleDecision(false)}
              >
                {isMerge ? "暂不合并" : isBaseline ? "暂不初始化" : "取消"}
              </Button>
              {approval.allow_session_grant && !isNeuralGate && (
                <Button
                  variant="secondary"
                  size="xs"
                  disabled={submitting}
                  onClick={() => void handleDecision(true, { grantScope: "session_rule" })}
                >
                  本会话允许同类
                </Button>
              )}
              <Button
                variant={isNeuralGate ? "primary" : "danger"}
                size="xs"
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

  // Filter out pure duplicate system notice ("专员要执行一项需要批准的操作。") when the approval card itself is shown
  const visibleExtraReplies = (turn.extraReplies ?? []).filter(
    (r) => !(r.approval_id && approvalIds.has(r.approval_id))
  );

  const shimmerStatusText = turn.trace
    ? recalledHabits.length > 0
      ? `已关联 ${recalledHabits.length} 条偏好，正在思考…`
      : "正在组织回复…"
    : "正在思考…";

  const hasAgentContent =
    recalledHabits.length > 0 ||
    Boolean(turn.plasticity?.length) ||
    taskList.length > 0 ||
    approvalList.length > 0 ||
    Boolean(displayedText) ||
    visibleExtraReplies.length > 0 ||
    Boolean(turn.error) ||
    Boolean(turn.pending);

  return (
    <article className="space-y-3.5">
      {/* User Prompt */}
      {turn.userText && (
        <div className="flex flex-col items-end gap-1.5">
          <div className="max-w-[82%] rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-container-high)] px-4.5 py-3 text-[14px] leading-relaxed text-[var(--fg-primary)]">
            <div className="whitespace-pre-wrap break-words">
              {turn.userText}
            </div>
          </div>
          {turn.attachments && turn.attachments.length > 0 && (
            <div className="flex max-w-[82%] flex-wrap justify-end gap-1.5">
              {turn.attachments.map((att, idx) => (
                <span
                  key={`${att.attachment_id || att.rel_path}-${idx}`}
                  title={att.rel_path}
                  className="inline-flex items-center gap-1 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-0.5 text-[11px] text-[var(--fg-secondary)]"
                >
                  <Paperclip className="h-3 w-3 text-[var(--accent-primary)]" />
                  <span className="max-w-[160px] truncate">{att.name}</span>
                </span>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Agent Stream in Natural Chronological Order */}
      {hasAgentContent && (
        <div className="space-y-3.5 pl-0.5">
          {/* 1. Referenced Preferences Strip (Progressive Disclosure) */}
          {recalledHabits.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3.5 py-2 text-xs">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="inline-flex items-center gap-1 font-medium text-[var(--accent-primary)]">
                  <Sparkles className="h-3.5 w-3.5 shrink-0" />
                  <span>已参考 {recalledHabits.length} 条长期偏好</span>
                </span>
                {recalledHabits.map((h, idx) => (
                  <button
                    key={h.neuron.neuron_id}
                    type="button"
                    onClick={() => selectNeuron(h.neuron.neuron_id, true)}
                    title={h.neuron.core_summary}
                    className={cn(
                      "rounded-full px-2.5 py-0.5 text-xs font-medium transition cursor-pointer",
                      idx === 0
                        ? "bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)] hover:opacity-90"
                        : "border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:border-[var(--accent-primary)] hover:text-[var(--fg-primary)]"
                    )}
                  >
                    {h.neuron.title}
                  </button>
                ))}
              </div>
              <button
                type="button"
                onClick={() => {
                  setRightPanelTab("memory");
                  openMemory(true);
                }}
                className="font-medium text-[var(--accent-primary)] hover:underline cursor-pointer"
              >
                查看图谱 →
              </button>
            </div>
          )}

          {/* 2. Human-friendly Habit Saved / Updated Notice */}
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
                className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--border-subtle)] border-l-2 border-l-[var(--accent-neural)] bg-[var(--bg-surface)] px-3 py-2 text-xs"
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

          {/* 3. Supervisor Brain Initial Natural Reply / Streaming */}
          {displayedText ? (
            <MarkdownReplyBlock
              text={displayedText}
              isStreaming={isStreaming}
              isReplying={isStreaming || Boolean(turn.pending && displayedText)}
              isDanger={turn.replyLamp === "red" && approvalList.length === 0}
              createdAt={turn.replyCreatedAt}
            />
          ) : turn.pending ? (
            <div className="inline-flex items-center gap-2.5 py-1.5 text-xs">
              <BrandLogo state="thinking" size={20} />
              <span className="text-shimmer font-medium tracking-tight">
                {shimmerStatusText}
              </span>
            </div>
          ) : null}

          {/* 4. Specialist shortcuts */}
          {taskList.map((item) => (
            <TaskExecutionCard key={item.task_id} task={item} />
          ))}

          {/* 5. Approval Confirmation Cards */}
          {approvalList.map((approval) => {
            const ownerId = approval.parent_task_id ?? approval.task_id;
            const owner = taskList.find((item) => item.task_id === ownerId);
            const patchIndex = owner?.artifact_paths?.findIndex((path) => path.split("/").at(-1) === `${ownerId}_changes.patch`) ?? -1;
            return (
              <div key={approval.task_id} id={`task-approval-${approval.task_id}`} tabIndex={-1}>
                <ApprovalGateCard
                  approval={approval}
                  onResolve={resolveApproval}
                  hasPatch={patchIndex >= 0}
                  onViewPatch={patchIndex >= 0 ? () => openSpecialistTask(ownerId, patchIndex) : undefined}
                />
              </div>
            );
          })}

          {/* 6. Supervisor Follow-up Replies */}
          {visibleExtraReplies.map((reply) => (
            <MarkdownReplyBlock
              key={reply.event_id}
              text={reply.preview_text ?? reply.text}
              isDanger={reply.lamp === "red"}
              createdAt={reply.created_at}
            />
          ))}

          {turn.metrics && (turn.metrics.total_tokens || turn.metrics.input_tokens || turn.metrics.elapsed_ms) ? (
            <div className="flex flex-wrap items-center gap-2 font-mono text-[10px] text-[var(--fg-muted)]">
              {turn.metrics.elapsed_ms ? (
                <span>耗时 {(turn.metrics.elapsed_ms / 1000).toFixed(1)}s</span>
              ) : null}
              {(turn.metrics.total_tokens || turn.metrics.input_tokens) ? (
                <span>
                  {((turn.metrics.total_tokens ?? ((turn.metrics.input_tokens ?? 0) + (turn.metrics.output_tokens ?? 0))) / 1000).toFixed(1)}k tok
                </span>
              ) : null}
            </div>
          ) : null}

          {turn.error && (
            <div className="flex items-center justify-between gap-2 rounded-xl border border-[var(--status-danger)]/35 bg-[var(--status-danger-soft)] px-3.5 py-2.5 text-xs text-[var(--status-danger)]">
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
    </article>
  );
}
