import { useState } from "react";
import { Streamdown } from "streamdown";
import { cjk } from "@streamdown/cjk";
import {
  AlertTriangle,
  ArrowRight,
  Check,
  Copy,
  FileDiff,
  GitBranch,
  GitMerge,
  HelpCircle,
  Loader2,
  ShieldAlert,
  Sparkles,
  Users,
} from "lucide-react";
import type {
  ActiveTaskItem,
  ConversationTurn,
  HeldApproval,
} from "@/types/neural";
import { useNeuralStore } from "@/store/useNeuralStore";
import { cn, formatShortTime } from "@/lib/utils";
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

function extractNodeText(node: React.ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(extractNodeText).join("");
  if (node && typeof node === "object" && "props" in node) {
    const props = (node as { props?: { children?: React.ReactNode } }).props;
    return extractNodeText(props?.children);
  }
  return "";
}

function CodeBlock({
  lang,
  children,
}: {
  lang: string;
  children: React.ReactNode;
}) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    const raw = extractNodeText(children).replace(/\n$/, "");
    if (!raw) return;
    try {
      await navigator.clipboard.writeText(raw);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Ignore clipboard error
    }
  };

  return (
    <div className="my-2.5 overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)]">
      <div className="flex items-center justify-between border-b border-[var(--border-subtle)] px-3 py-1.5 text-[11px] text-[var(--fg-muted)]">
        <span className="font-mono">{lang || "code"}</span>
        <button
          type="button"
          onClick={() => void handleCopy()}
          className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] cursor-pointer"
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
      </div>
      <code className="block overflow-x-auto p-3 font-mono text-xs leading-relaxed text-[var(--fg-primary)]">
        {children}
      </code>
    </div>
  );
}

function MarkdownReplyBlock({
  text,
  isStreaming = false,
  isDanger = false,
  createdAt,
}: {
  text: string;
  isStreaming?: boolean;
  isDanger?: boolean;
  createdAt?: string;
}) {
  const [copied, setCopied] = useState(false);

  const copyAll = async () => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Ignore clipboard error
    }
  };

  return (
    <div
      className={cn(
        "group/reply prose-container text-sm leading-7 text-[var(--fg-primary)]",
        isDanger
          ? "rounded-xl border border-[var(--status-danger)]/35 bg-[var(--status-danger-soft)] px-3.5 py-2.5"
          : ""
      )}
    >
      <Streamdown
        mode={isStreaming ? "streaming" : "static"}
        isAnimating={isStreaming}
        animated={{
          animation: "fadeIn",
          duration: 160,
          stagger: 22,
          sep: "char",
        }}
        caret={isStreaming ? "block" : undefined}
        plugins={{ cjk }}
        controls={{ code: false, table: true }}
        components={{
          p: ({ children }) => (
            <p className="mb-2.5 last:mb-0 leading-relaxed">{children}</p>
          ),
          ul: ({ children }) => (
            <ul className="mb-2.5 list-disc space-y-1 pl-5">{children}</ul>
          ),
          ol: ({ children }) => (
            <ol className="mb-2.5 list-decimal space-y-1 pl-5">{children}</ol>
          ),
          code: ({ className, children }) => {
            const match = className?.match(/language-([\w-]+)/);
            if (match) {
              return <CodeBlock lang={match[1]}>{children}</CodeBlock>;
            }
            const textVal = extractNodeText(children);
            if (textVal.includes("\n")) {
              return <CodeBlock lang="">{children}</CodeBlock>;
            }
            return (
              <code className="rounded border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-1.5 py-0.5 font-mono text-xs">
                {children}
              </code>
            );
          },
          table: ({ children }) => (
            <div className="my-2.5 overflow-x-auto rounded-lg border border-[var(--border-subtle)]">
              <table className="w-full border-collapse text-xs">{children}</table>
            </div>
          ),
          th: ({ children }) => (
            <th className="border-b border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-left font-medium text-[var(--fg-secondary)]">
              {children}
            </th>
          ),
          td: ({ children }) => (
            <td className="border-b border-[var(--border-subtle)] px-3 py-2">
              {children}
            </td>
          ),
        }}
      >
        {text}
      </Streamdown>

      {!isStreaming && (
        <div className="mt-1 flex items-center gap-2.5 text-[11px] text-[var(--fg-muted)]">
          {createdAt && <span className="font-mono">{formatShortTime(createdAt)}</span>}
          <button
            type="button"
            onClick={() => void copyAll()}
            className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 opacity-0 transition group-hover/reply:opacity-100 hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] focus:opacity-100 cursor-pointer"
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
        </div>
      )}
    </div>
  );
}

function TaskExecutionCard({ task }: { task: ActiveTaskItem }) {
  const selected = useNeuralStore((state) => state.rightInspectorOpen && state.rightPanelTab === "specialist" && state.focusedTaskId === task.task_id);
  const openSpecialistTask = useNeuralStore((state) => state.openSpecialistTask);
  const running = task.status === "running";
  const active = running || task.status === "held";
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
    <button
      type="button"
      aria-pressed={selected}
      data-specialist-task-id={task.task_id}
      onClick={() => openSpecialistTask(task.task_id)}
      className={cn(
        "group flex w-full min-w-0 items-center gap-2.5 rounded-xl border px-3 py-2.5 text-left text-xs transition-colors cursor-pointer hover:bg-[var(--bg-hover)] focus-visible:outline-2 focus-visible:outline-[var(--accent-neural)]",
        selected
          ? "border-[var(--accent-neural)] bg-[var(--accent-neural-soft)]"
          : "border-[var(--border-subtle)] bg-[var(--bg-surface)]"
      )}
    >
      {icon}
      <span className="min-w-0 truncate font-medium text-[var(--fg-primary)]">
        {task.organ_status === "trial" ? "试用专员 · " : ""}{task.organ_name}
      </span>
      {Boolean(task.followup_timeline?.some((attempt) => attempt.round > 0)) && (
        <span className="shrink-0 text-[11px] text-[var(--fg-secondary)]">已追派</span>
      )}
      <span className="min-w-0 flex-1 truncate text-[var(--fg-secondary)]">{summary}</span>
      <span className="flex shrink-0 items-center gap-1 font-medium text-[var(--accent-neural)]">
        {active ? "查看实况" : "查看回放"}
        <ArrowRight aria-hidden className="h-3 w-3" />
      </span>
    </button>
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

function ApprovalGateCard({
  approval,
  onResolve,
  onViewPatch,
  hasPatch,
}: {
  approval: HeldApproval;
  onResolve: (taskId: string, approved: boolean) => Promise<void>;
  onViewPatch?: () => void;
  hasPatch?: boolean;
}) {
  const [submitting, setSubmitting] = useState(false);
  const status = approval.status ?? (approval.resolved ?? "pending");
  const isPending = status === "pending";

  const isMerge =
    approval.matched_rule === "merge_worktree_changes" ||
    (approval.reason || "").includes("合并到工单的目标分支") ||
    /^(?:统一合并编排改动|合并\s+\S+\s+的改动)/.test(approval.instruction || "");
  const isBaseline =
    approval.matched_rule === "init_git_baseline" ||
    (approval.reason || "").includes("建立初始基线提交") ||
    /^(?:初始化 Git 仓库并建立初始基线提交|建立 Git 初始基线提交)/.test(approval.instruction || "");
  const isPeer =
    approval.matched_rule === "peer_consultation" ||
    (approval.reason || "").includes("共享空间里的同伴");
  const isNeuralGate = isMerge || isBaseline;
  const showPatch = Boolean(hasPatch && isMerge && onViewPatch);

  const mergeInfo = isMerge ? parseMergeInstruction(approval.instruction) : null;
  const baselineInfo = isBaseline ? parseBaselineInstruction(approval.instruction) : null;

  const handleDecision = async (approved: boolean) => {
    if (submitting) return;
    setSubmitting(true);
    try {
      await onResolve(approval.task_id, approved);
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
        <div className="flex items-center justify-between gap-2 text-[11px] text-[var(--fg-muted)]">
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
                : "已允许执行"
              : isMerge
              ? "未合并（项目文件保持原样）"
              : isBaseline
              ? "未初始化（目录保持未改动）"
              : "已拒绝"}
          </span>
        </div>
      ) : (
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            {showPatch && (
              <Button variant="secondary" size="xs" onClick={onViewPatch}>
                <FileDiff className="h-3.5 w-3.5 text-[var(--accent-neural)]" />
                <span>查看改动 Diff</span>
              </Button>
            )}
          </div>
          <div className="flex items-center gap-2">
            <Button
              variant="secondary"
              size="xs"
              disabled={submitting}
              onClick={() => void handleDecision(false)}
            >
              {isMerge ? "暂不合并" : isBaseline ? "暂不初始化" : "取消"}
            </Button>
            <Button
              variant={isNeuralGate ? "primary" : "danger"}
              size="xs"
              disabled={submitting}
              onClick={() => void handleDecision(true)}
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
        <div className="flex justify-end">
          <div className="max-w-[84%] rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-4 py-2.5 text-sm leading-relaxed text-[var(--fg-primary)]">
            <div className="whitespace-pre-wrap break-words">
              {turn.userText}
            </div>
          </div>
        </div>
      )}

      {/* Agent Stream in Natural Chronological Order */}
      {hasAgentContent && (
        <div className="space-y-3 pl-0.5">
          {/* 1. Subtle Applied Habits Pill (only shown when habits actually matched, zero noise on normal chat) */}
          {recalledHabits.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 text-xs text-[var(--fg-muted)]">
              <Sparkles className="h-3 w-3 shrink-0 text-[var(--accent-neural)]" />
              <span>已参考偏好：</span>
              {recalledHabits.map((h) => (
                <button
                  key={h.neuron.neuron_id}
                  type="button"
                  onClick={() => selectNeuron(h.neuron.neuron_id, true)}
                  title={h.neuron.core_summary}
                  className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 py-0.5 text-[11px] text-[var(--fg-secondary)] hover:border-[var(--accent-neural)] hover:text-[var(--fg-primary)] transition cursor-pointer"
                >
                  {h.neuron.title}
                </button>
              ))}
              <button
                type="button"
                onClick={() => {
                  setRightPanelTab("memory");
                  openMemory(true);
                }}
                className="ml-1 text-[11px] text-[var(--fg-muted)] hover:text-[var(--fg-primary)] cursor-pointer"
              >
                详情 →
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
              isDanger={turn.replyLamp === "red" && approvalList.length === 0}
              createdAt={turn.replyCreatedAt}
            />
          ) : turn.pending ? (
            <div className="inline-flex items-center gap-2.5 py-1.5 text-xs">
              <span className="synaptic-dot-breathe inline-block h-1.5 w-1.5 rounded-full bg-[var(--accent-neural)]" />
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

          {turn.error && (
            <div className="rounded-xl border border-[var(--status-danger)]/35 bg-[var(--status-danger-soft)] px-3.5 py-2.5 text-xs text-[var(--status-danger)]">
              {turn.error}
            </div>
          )}
        </div>
      )}
    </article>
  );
}
