import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  BookmarkCheck,
  BookmarkPlus,
  Brain,
  Check,
  ChevronDown,
  Copy,
  FileDiff,
  GitBranch,
  GitMerge,
  MessageSquareReply,
  Paperclip,
  RotateCcw,
  ShieldAlert,
  Sparkles,
  Users,
} from "lucide-react";
import { SpecialistInlineCard } from "@/components/chat/SpecialistInlineCard";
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

function SupervisorThinkingBlock({
  text,
  streaming,
}: {
  text: string;
  streaming: boolean;
}) {
  const [open, setOpen] = useState(streaming);
  const prevStreaming = useRef(streaming);

  useEffect(() => {
    if (prevStreaming.current && !streaming) {
      setOpen(false);
    } else if (!prevStreaming.current && streaming) {
      setOpen(true);
    }
    prevStreaming.current = streaming;
  }, [streaming]);

  return (
    <div className="overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-recessed)]/70 text-xs">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left text-[11.5px] font-medium text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] cursor-pointer"
      >
        <span className="inline-flex items-center gap-1.5">
          <Brain
            className={cn(
              "size-3.5 text-[var(--accent-primary)]",
              streaming && "motion-safe:animate-pulse"
            )}
            aria-hidden="true"
          />
          <span>{streaming ? "正在思考…" : "已思考"}</span>
        </span>
        <span className="inline-flex items-center gap-1 font-mono text-[10px] text-[var(--fg-muted)]">
          <span>{text.length} 字</span>
          <ChevronDown
            className={cn("size-3.5 transition-transform duration-200", open && "rotate-180")}
            aria-hidden="true"
          />
        </span>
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
            <div className="max-h-48 overflow-y-auto whitespace-pre-wrap break-words px-3 py-2 text-[11.5px] leading-relaxed text-[var(--fg-secondary)]">
              {text}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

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
  const pushToast = useNeuralStore((s) => s.pushToast);

  const copyAll = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      pushToast("已复制回复内容", "ok");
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
    pushToast("已存入当前任务记忆卡", "ok");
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
          <BrandLogo state="replying" size={16} />
          <span>正在回复…</span>
        </div>
      ) : (
        <div className={cn(
          "mt-1.5 flex items-center gap-2 text-[11px] text-[var(--fg-muted)] transition-opacity duration-150",
          copied || pinnedToMemory ? "opacity-100" : "opacity-0 group-hover/reply:opacity-100 focus-within:opacity-100"
        )}>
          {createdAt && <span className="font-mono tabular-nums">{formatShortTime(createdAt)}</span>}
          <button
            type="button"
            onClick={() => void copyAll()}
            className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 transition hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] cursor-pointer"
            title="复制回复内容"
          >
            {copied ? (
              <>
                <Check className="h-3 w-3 text-[var(--status-ok)]" />
                <span>已复制</span>
              </>
            ) : (
              <>
                <Copy className="h-3 w-3" />
                <span>复制</span>
              </>
            )}
          </button>
          {workingState && !isDanger && (
            <button
              type="button"
              onClick={() => void pinToMemory()}
              disabled={pinnedToMemory}
              className="inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 transition hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] disabled:opacity-75 cursor-pointer"
              title="将此结论要点存入当前任务记忆卡"
            >
              {pinnedToMemory ? (
                <>
                  <BookmarkCheck className="h-3 w-3 text-[var(--status-ok)]" />
                  <span>已存入任务记忆</span>
                </>
              ) : (
                <>
                  <BookmarkPlus className="h-3 w-3" />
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
        "rounded-2xl border border-l-[3px] bg-[var(--bg-surface)] p-4 space-y-3 text-xs transition-shadow",
        isNeuralGate
          ? "border-[var(--border-subtle)] border-l-[var(--accent-neural)]"
          : "border-[var(--border-subtle)] border-l-[var(--status-danger)]",
        isPending
          ? isNeuralGate
            ? "shadow-[var(--shadow-glow)]"
            : "shadow-[0_0_0_3px_color-mix(in_srgb,var(--status-danger)_14%,transparent)]"
          : "shadow-[var(--shadow-card)]"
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

  const shimmerStatusText = turn.trace
    ? recalledHabits.length > 0
      ? `已关联 ${recalledHabits.length} 条偏好，正在思考…`
      : "正在组织回复…"
    : "正在思考…";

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
      transition={{ duration: 0.22, ease: "easeOut" }}
      className="space-y-3.5"
    >
      {/* User Prompt */}
      {turn.userText && (
        <div className="flex flex-col items-end gap-1.5">
          <div className="max-w-[82%] rounded-2xl rounded-tr-sm border border-[var(--border-subtle)] bg-[var(--bg-container-high)] px-4 py-2.5 text-[14px] leading-relaxed text-[var(--fg-primary)] shadow-[var(--shadow-card)]">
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
        <div className="space-y-3 pl-0.5">
          {/* Supervisor Anchor Header */}
          <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--fg-muted)]">
            <div className="inline-flex items-center gap-2">
              <BrandLogo
                state={isStreaming ? "replying" : turn.pending ? "thinking" : "idle"}
                size={18}
              />
              <span className="font-semibold text-[var(--fg-secondary)]">总管</span>
              {turn.replyCreatedAt && (
                <span className="font-mono tabular-nums">{formatShortTime(turn.replyCreatedAt)}</span>
              )}
            </div>
            {turn.metrics && (turn.metrics.total_tokens || turn.metrics.input_tokens || turn.metrics.specialist_tokens || turn.metrics.elapsed_ms || turn.metrics.end_to_end_ms || turn.metrics.model) ? (
              <div
                className="flex flex-wrap items-center gap-2 font-mono text-[10px] tabular-nums text-[var(--fg-muted)]"
                title={
                  [
                    turn.metrics.model ? `模型：${turn.metrics.model}` : "",
                    turn.metrics.input_tokens != null ? `总管输入：${turn.metrics.input_tokens.toLocaleString()} tok` : "",
                    turn.metrics.output_tokens != null ? `总管输出：${turn.metrics.output_tokens.toLocaleString()} tok` : "",
                    turn.metrics.specialist_tokens ? `专员消耗：${turn.metrics.specialist_tokens.toLocaleString()} tok` : "",
                    turn.metrics.review_tokens ? `复核消耗：${turn.metrics.review_tokens.toLocaleString()} tok` : "",
                    turn.metrics.elapsed_ms ? `总管耗时：${(turn.metrics.elapsed_ms / 1000).toFixed(1)}s` : "",
                    turn.metrics.end_to_end_ms ? `端到端耗时：${(turn.metrics.end_to_end_ms / 1000).toFixed(1)}s` : "",
                    turn.metrics.cached_tokens ? `KV-Cache 命中：${turn.metrics.cached_tokens.toLocaleString()} tok` : "",
                  ].filter(Boolean).join(" · ") || undefined
                }
              >
                {turn.metrics.end_to_end_ms && turn.metrics.elapsed_ms && turn.metrics.end_to_end_ms > turn.metrics.elapsed_ms ? (
                  <span>
                    {(turn.metrics.end_to_end_ms / 1000).toFixed(1)}s (总管 {(turn.metrics.elapsed_ms / 1000).toFixed(1)}s)
                  </span>
                ) : (turn.metrics.end_to_end_ms || turn.metrics.elapsed_ms) ? (
                  <span>{(((turn.metrics.end_to_end_ms ?? turn.metrics.elapsed_ms) ?? 0) / 1000).toFixed(1)}s</span>
                ) : null}
                {(turn.metrics.total_tokens || turn.metrics.input_tokens || turn.metrics.specialist_tokens) ? (
                  <span>
                    {turn.metrics.specialist_tokens
                      ? `总管 ${(((turn.metrics.total_tokens ?? ((turn.metrics.input_tokens ?? 0) + (turn.metrics.output_tokens ?? 0))) || 0) / 1000).toFixed(1)}k · 专员 ${(turn.metrics.specialist_tokens / 1000).toFixed(1)}k tok`
                      : `${(((turn.metrics.total_tokens ?? ((turn.metrics.input_tokens ?? 0) + (turn.metrics.output_tokens ?? 0))) || 0) / 1000).toFixed(1)}k tok`}
                  </span>
                ) : null}
                {turn.metrics.cached_tokens ? (
                  <span className="rounded-full bg-[var(--status-ok-soft)] px-1.5 py-0.5 text-[var(--status-ok-ink)]">
                    缓存 {turn.metrics.input_tokens
                      ? `${Math.min(100, Math.round((turn.metrics.cached_tokens / turn.metrics.input_tokens) * 100))}%`
                      : `${(turn.metrics.cached_tokens / 1000).toFixed(1)}k`}
                  </span>
                ) : null}
              </div>
            ) : null}
          </div>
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

          {/* 3. Supervisor Thinking Block (auto-closes once reply starts/completes) */}
          {(turn.thinkingText || turn.streamingThinking) && (
            <SupervisorThinkingBlock
              text={turn.thinkingText || turn.streamingThinking || ""}
              streaming={Boolean(turn.pending && !displayedText)}
            />
          )}

          {/* 4. Supervisor Brain Initial Natural Reply / Streaming */}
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

          {/* 5. Inline Specialist Live Cards (steps, thinking, live output, auto-close on done) */}
          {taskList.map((item) => (
            <SpecialistInlineCard key={item.task_id} task={item} turn={turn} />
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

          {turn.error && (
            <div className="flex items-center justify-between gap-2 rounded-xl border border-[var(--status-danger)]/35 bg-[var(--status-danger-soft)] px-3.5 py-2.5 text-xs text-[var(--status-danger-ink)]">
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
