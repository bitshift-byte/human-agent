import { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowUp,
  Cpu,
  FileCode2,
  HelpCircle,
  Loader2,
  Paperclip,
  Shield,
  ShieldAlert,
  Square,
  X,
} from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { cn, formatModelLabel } from "@/lib/utils";
import type { ApprovalMode, TurnAttachment, WorkspaceFileItem } from "@/types/neural";

const APPROVAL_MODE_OPTIONS: { value: ApprovalMode; label: string; hint: string }[] = [
  { value: "untrusted", label: "严格审批", hint: "写入、命令、合并、外联和高危操作全部需要人工批准" },
  { value: "on-request", label: "按风险审批", hint: "默认模式：常规隔离操作放行，合并、建专员、外联和高危操作挂起审批" },
  { value: "workspace-auto", label: "开发免打扰", hint: "自动放行工作区开发动作与合并，仍拦截高危红线、外联 MCP 与同伴委派" },
  { value: "never", label: "跳过审批", hint: "跳过所有人工审批挂起（仍保留审计记录，仅建议用于隔离沙箱目录）" },
];

interface SlashCommandItem {
  cmd: string;
  label: string;
  description: string;
  action: "insert" | "run";
}

const SLASH_COMMANDS: SlashCommandItem[] = [
  { cmd: "/remember ", label: "/remember", description: "记住一条长期工作偏好", action: "insert" },
  { cmd: "/new", label: "/new", description: "开启一段新对话", action: "run" },
  { cmd: "/sleep", label: "/sleep", description: "立即整理并提炼长期记忆", action: "run" },
  { cmd: "/dnd", label: "/dnd", description: "切换免打扰模式", action: "run" },
  { cmd: "/neurons", label: "/neurons", description: "打开记忆与图谱视图", action: "run" },
  { cmd: "/organs", label: "/organs", description: "打开专员管理", action: "run" },
];

type MentionOption =
  | { kind: "file"; label: string; value: string; subtitle: string }
  | { kind: "organ"; label: string; value: string; subtitle: string };

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export function Composer() {
  const [input, setInput] = useState("");
  const [attachments, setAttachments] = useState<TurnAttachment[]>([]);
  const [uploading, setUploading] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [mentionQuery, setMentionQuery] = useState<string | null>(null);
  const [mentionFiles, setMentionFiles] = useState<WorkspaceFileItem[]>([]);
  const [selectedPopupIdx, setSelectedPopupIdx] = useState(0);

  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const sendMessage = useNeuralStore((s) => s.sendMessage);
  const cancelTurn = useNeuralStore((s) => s.cancelTurn);
  const cancelTask = useNeuralStore((s) => s.cancelTask);
  const uploadAttachment = useNeuralStore((s) => s.uploadAttachment);
  const searchWorkspaceFiles = useNeuralStore((s) => s.searchWorkspaceFiles);
  const openSpecialistTask = useNeuralStore((s) => s.openSpecialistTask);
  const startNewSession = useNeuralStore((s) => s.startNewSession);
  const runSleepCycle = useNeuralStore((s) => s.runSleepCycle);
  const toggleDnd = useNeuralStore((s) => s.toggleDnd);
  const approvalMode = useNeuralStore((s) => s.approvalMode);
  const setApprovalMode = useNeuralStore((s) => s.setApprovalMode);
  const setActivePage = useNeuralStore((s) => s.setActivePage);
  const openSettingsTab = useNeuralStore((s) => s.openSettingsTab);

  const llmProvider = useNeuralStore((s) => s.llmProvider);
  const tasksById = useNeuralStore((s) => s.tasksById);
  const heldApprovals = useNeuralStore((s) => s.heldApprovals);
  const turns = useNeuralStore((s) => s.turns);
  const registeredOrgans = useNeuralStore((s) => s.registeredOrgans);

  const runningTasks = Object.values(tasksById).filter(
    (t) => t.status === "running"
  );
  const pendingApprovalsCount = heldApprovals.length;

  const jumpToApproval = () => {
    const first = document.querySelector<HTMLElement>('[data-approval-pending="true"]');
    first?.scrollIntoView({ behavior: "smooth", block: "center" });
    first?.querySelector("button")?.focus({ preventScroll: true });
  };

  const lastTurn = turns[turns.length - 1];
  const pendingTurn = lastTurn?.pending && lastTurn.requestId ? lastTurn : null;
  const waitingInputTask = (lastTurn?.tasks ?? []).find(
    (t) => t.status === "needs_input"
  );

  const sessionTokens = useMemo(() => {
    let total = 0;
    for (const turn of turns) {
      if (turn.metrics?.total_tokens) {
        total += turn.metrics.total_tokens;
      } else if (turn.metrics?.input_tokens || turn.metrics?.output_tokens) {
        total += (turn.metrics.input_tokens ?? 0) + (turn.metrics.output_tokens ?? 0);
      }
      if (turn.metrics?.specialist_tokens) {
        total += turn.metrics.specialist_tokens;
      }
      if (turn.metrics?.review_tokens) {
        total += turn.metrics.review_tokens;
      }
    }
    return total;
  }, [turns]);

  const modelInfo = formatModelLabel(llmProvider);

  // Detect active "/" command popup (only at start of input)
  const slashMatches = useMemo(() => {
    if (!input.startsWith("/") || input.includes(" ") || input.includes("\n")) {
      return [];
    }
    const q = input.toLowerCase();
    return SLASH_COMMANDS.filter((item) => item.label.startsWith(q));
  }, [input]);

  // Fetch workspace files when "@" mention is active
  useEffect(() => {
    if (mentionQuery === null) {
      setMentionFiles([]);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => {
      void searchWorkspaceFiles(mentionQuery).then((files) => {
        if (!cancelled) setMentionFiles(files);
      });
    }, 120);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [mentionQuery, searchWorkspaceFiles]);

  const mentionOptions = useMemo<MentionOption[]>(() => {
    if (mentionQuery === null) return [];
    const q = mentionQuery.toLowerCase();
    const organs: MentionOption[] = registeredOrgans
      .filter(
        (o) =>
          o.available !== false &&
          (!q ||
            o.display_name.toLowerCase().includes(q) ||
            o.organ_id.toLowerCase().includes(q))
      )
      .slice(0, 5)
      .map((o) => ({
        kind: "organ",
        label: o.display_name,
        value: `@${o.display_name} `,
        subtitle: o.core_summary,
      }));
    const files: MentionOption[] = mentionFiles.slice(0, 10).map((f) => ({
      kind: "file",
      label: f.name,
      value: `@${f.path} `,
      subtitle: f.path,
    }));
    return [...organs, ...files];
  }, [mentionQuery, registeredOrgans, mentionFiles]);

  const activePopup =
    slashMatches.length > 0
      ? "slash"
      : mentionOptions.length > 0
      ? "mention"
      : null;

  useEffect(() => {
    setSelectedPopupIdx(0);
  }, [activePopup, mentionQuery, input]);

  const adjustHeight = () => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
  };

  const detectMention = (value: string, cursor: number) => {
    const before = value.slice(0, cursor);
    const match = before.match(/(?:^|\s)@([^\s@]{0,60})$/);
    setMentionQuery(match ? match[1] : null);
  };

  const applyMention = (opt: MentionOption) => {
    const el = textareaRef.current;
    const cursor = el?.selectionStart ?? input.length;
    const before = input.slice(0, cursor);
    const after = input.slice(cursor);
    const replaced = before.replace(/@([^\s@]{0,60})$/, opt.value);
    const next = replaced + after;
    setInput(next);
    setMentionQuery(null);
    requestAnimationFrame(() => {
      if (el) {
        el.focus();
        el.selectionStart = el.selectionEnd = replaced.length;
        adjustHeight();
      }
    });
  };

  const executeSlash = (item: SlashCommandItem) => {
    if (item.action === "insert") {
      const next = item.cmd === "/remember " ? "记住：" : item.cmd;
      setInput(next);
      requestAnimationFrame(() => {
        textareaRef.current?.focus();
        adjustHeight();
      });
      return;
    }
    setInput("");
    if (textareaRef.current) textareaRef.current.style.height = "auto";
    if (item.cmd === "/new") void startNewSession();
    else if (item.cmd === "/sleep") void runSleepCycle();
    else if (item.cmd === "/dnd") void toggleDnd();
    else if (item.cmd === "/neurons") setActivePage("neurons");
    else if (item.cmd === "/organs") openSettingsTab("agents");
  };

  const handleFiles = async (files: FileList | File[]) => {
    const list = Array.from(files).slice(0, Math.max(0, 6 - attachments.length));
    if (!list.length) return;
    setUploading(true);
    try {
      for (const file of list) {
        const uploaded = await uploadAttachment(file);
        if (uploaded) {
          setAttachments((prev) => [...prev, uploaded]);
        }
      }
    } finally {
      setUploading(false);
    }
  };

  const handleSubmit = (e?: React.FormEvent) => {
    e?.preventDefault();
    const trimmed = input.trim();
    if (!trimmed && attachments.length === 0) return;
    const finalText = trimmed || `请查看我附带的 ${attachments.length} 个文件。`;
    const pendingAttachments = attachments;
    setInput("");
    setAttachments([]);
    setMentionQuery(null);
    if (textareaRef.current) {
      textareaRef.current.style.height = "auto";
    }
    void sendMessage(finalText, pendingAttachments);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (activePopup) {
      const count = activePopup === "slash" ? slashMatches.length : mentionOptions.length;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        setSelectedPopupIdx((i) => (i + 1) % count);
        return;
      }
      if (e.key === "ArrowUp") {
        e.preventDefault();
        setSelectedPopupIdx((i) => (i - 1 + count) % count);
        return;
      }
      if ((e.key === "Enter" || e.key === "Tab") && !e.nativeEvent.isComposing) {
        e.preventDefault();
        if (activePopup === "slash") {
          executeSlash(slashMatches[selectedPopupIdx] ?? slashMatches[0]);
        } else {
          applyMention(mentionOptions[selectedPopupIdx] ?? mentionOptions[0]);
        }
        return;
      }
      if (e.key === "Escape") {
        e.preventDefault();
        setMentionQuery(null);
        return;
      }
    }

    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      handleSubmit();
    }
  };

  return (
    <div className="shrink-0 bg-[var(--bg-app)] px-5 pb-5 pt-2 sm:px-8">
      <div className="relative mx-auto max-w-3xl space-y-2">
        {/* Live Mission Dock: running tasks + pending approvals */}
        {(runningTasks.length > 0 || pendingApprovalsCount > 0) && (
          <div className="flex flex-wrap items-center gap-1.5 px-0.5">
            {pendingApprovalsCount > 0 && (
              <button
                type="button"
                onClick={jumpToApproval}
                className="inline-flex items-center gap-1.5 rounded-full border border-[var(--status-danger)]/35 bg-[var(--status-danger-soft)] px-2.5 py-1 text-[11px] font-medium text-[var(--status-danger-ink)] transition hover:brightness-105 active:scale-95 cursor-pointer"
              >
                <ShieldAlert className="size-3 shrink-0" aria-hidden="true" />
                <span>{pendingApprovalsCount} 项待确认 · 点击定位</span>
              </button>
            )}
            {runningTasks.map((task) => {
              const latestStep = task.feed?.at(-1)?.title || task.one_line_status;
              return (
                <div
                  key={task.task_id}
                  className="live-scanline inline-flex max-w-full items-center gap-1.5 rounded-full border border-[var(--accent-primary)]/30 bg-[var(--bg-surface)] pl-2.5 pr-1.5 py-1 text-[11px] text-[var(--fg-secondary)] shadow-[var(--shadow-card)]"
                >
                  <button
                    type="button"
                    onClick={() => openSpecialistTask(task.task_id)}
                    className="inline-flex min-w-0 items-center gap-1.5 hover:text-[var(--fg-primary)] cursor-pointer"
                    title="查看专员实况"
                  >
                    <Loader2 className="h-3 w-3 shrink-0 animate-spin text-[var(--accent-primary)]" />
                    <span className="max-w-[120px] truncate font-semibold text-[var(--fg-primary)]">
                      {task.organ_name}
                    </span>
                    {latestStep && (
                      <span className="hidden max-w-[160px] truncate text-[10.5px] text-[var(--fg-muted)] sm:inline">
                        {latestStep}
                      </span>
                    )}
                  </button>
                  <button
                    type="button"
                    onClick={() => void cancelTask(task.task_id)}
                    aria-label={`停止 ${task.organ_name}`}
                    title="停止此任务"
                    className="rounded-full p-0.5 text-[var(--fg-muted)] hover:bg-[var(--status-danger-soft)] hover:text-[var(--status-danger)] cursor-pointer"
                  >
                    <Square className="h-2.5 w-2.5 fill-current" />
                  </button>
                </div>
              );
            })}
          </div>
        )}

        {/* Slash or @Mention Autocomplete Popover */}
        {activePopup && (
          <div className="absolute bottom-full left-0 right-0 z-30 mb-1.5 max-h-56 overflow-y-auto rounded-xl border border-[var(--border-strong)] bg-[var(--bg-surface)] p-1.5 shadow-xl">
            <div className="px-2 py-1 text-[10px] font-medium text-[var(--fg-muted)]">
              {activePopup === "slash" ? "快捷命令（↑↓ 选择 · Enter 确认）" : "引用工作区文件或专员（↑↓ 选择 · Enter 插入）"}
            </div>
            {activePopup === "slash"
              ? slashMatches.map((item, idx) => (
                  <button
                    key={item.label}
                    type="button"
                    onMouseDown={(e) => {
                      e.preventDefault();
                      executeSlash(item);
                    }}
                    className={cn(
                      "flex w-full cursor-pointer items-center justify-between gap-3 rounded-lg px-2.5 py-1.5 text-left text-xs",
                      idx === selectedPopupIdx
                        ? "bg-[var(--bg-hover)] text-[var(--fg-primary)]"
                        : "text-[var(--fg-secondary)]"
                    )}
                  >
                    <span className="font-mono font-medium text-[var(--accent-neural)]">
                      {item.label}
                    </span>
                    <span className="truncate text-[11px] text-[var(--fg-muted)]">
                      {item.description}
                    </span>
                  </button>
                ))
              : mentionOptions.map((opt, idx) => (
                  <button
                    key={`${opt.kind}-${opt.value}`}
                    type="button"
                    onMouseDown={(e) => {
                      e.preventDefault();
                      applyMention(opt);
                    }}
                    className={cn(
                      "flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs",
                      idx === selectedPopupIdx
                        ? "bg-[var(--bg-hover)] text-[var(--fg-primary)]"
                        : "text-[var(--fg-secondary)]"
                    )}
                  >
                    <span className="flex min-w-0 items-center gap-2">
                      {opt.kind === "organ" ? (
                        <Cpu className="h-3.5 w-3.5 shrink-0 text-[var(--status-ok)]" />
                      ) : (
                        <FileCode2 className="h-3.5 w-3.5 shrink-0 text-[var(--accent-neural)]" />
                      )}
                      <span className="truncate font-medium text-[var(--fg-primary)]">
                        {opt.label}
                      </span>
                    </span>
                    <span className="max-w-[55%] truncate font-mono text-[10px] text-[var(--fg-muted)]">
                      {opt.subtitle}
                    </span>
                  </button>
                ))}
          </div>
        )}

        <form
          onSubmit={handleSubmit}
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDragging(false);
            if (e.dataTransfer.files?.length) {
              void handleFiles(e.dataTransfer.files);
            }
          }}
          className={cn(
            "relative overflow-hidden rounded-2xl border bg-[var(--bg-surface)] shadow-[var(--shadow-dock)] transition-all duration-150",
            dragging
              ? "border-[var(--accent-primary)] bg-[var(--accent-neural-soft)]/30 shadow-[var(--shadow-glow)]"
              : waitingInputTask
              ? "border-[var(--status-warn)]/60 focus-within:border-[var(--status-warn)]"
              : "border-[var(--border-subtle)] focus-within:border-[var(--accent-primary)]/55 focus-within:shadow-[var(--shadow-glow)]"
          )}
        >
          {dragging && (
            <div className="pointer-events-none absolute inset-0 z-20 flex items-center justify-center bg-[var(--accent-neural-soft)]/80 backdrop-blur-[1px] text-xs font-semibold text-[var(--accent-neural-ink)]">
              松开即可添加文件附件
            </div>
          )}
          {waitingInputTask && (
            <div className="flex items-center gap-1.5 border-b border-[var(--border-subtle)] bg-[var(--accent-neural-soft)]/55 px-3.5 py-1.5 text-xs text-[var(--fg-primary)]">
              <HelpCircle className="h-3.5 w-3.5 shrink-0 text-[var(--status-warn)]" />
              <span className="truncate">
                {waitingInputTask.organ_name}正在等待补充信息，直接回复即可继续处理
              </span>
            </div>
          )}

          {attachments.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 border-b border-[var(--border-subtle)] px-3 py-2">
              {attachments.map((att) => (
                <span
                  key={att.attachment_id}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2 py-1 text-[11px] text-[var(--fg-primary)]"
                >
                  <Paperclip className="h-3 w-3 text-[var(--accent-neural)]" />
                  <span className="max-w-[140px] truncate">{att.name}</span>
                  <span className="font-mono text-[10px] text-[var(--fg-muted)]">
                    {formatFileSize(att.size)}
                  </span>
                  <button
                    type="button"
                    aria-label={`移除 ${att.name}`}
                    onClick={() =>
                      setAttachments((prev) =>
                        prev.filter((item) => item.attachment_id !== att.attachment_id)
                      )
                    }
                    className="rounded p-0.5 text-[var(--fg-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] cursor-pointer"
                  >
                    <X className="h-3 w-3" />
                  </button>
                </span>
              ))}
            </div>
          )}

          <div className="px-3.5 pb-1.5 pt-3">
            <textarea
              ref={textareaRef}
              rows={2}
              value={input}
              onChange={(e) => {
                const next = e.target.value;
                setInput(next);
                detectMention(next, e.target.selectionStart ?? next.length);
                adjustHeight();
              }}
              onPaste={(e) => {
                const files = Array.from(e.clipboardData.files ?? []);
                if (files.length > 0) {
                  e.preventDefault();
                  void handleFiles(files);
                }
              }}
              onKeyDown={handleKeyDown}
              placeholder={
                waitingInputTask
                  ? "补充所需的文件路径或具体说明，按 Enter 发送..."
                  : "直接交代任务，输入 @ 引用文件/专员，/ 执行命令，或粘贴截图..."
              }
              className="w-full resize-none bg-transparent text-sm leading-relaxed text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:outline-none"
            />
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-subtle)] px-3 py-2 text-xs text-[var(--fg-muted)]">
            <div className="flex min-w-0 items-center gap-2.5">
              <input
                ref={fileInputRef}
                type="file"
                multiple
                className="hidden"
                onChange={(e) => {
                  if (e.target.files?.length) {
                    void handleFiles(e.target.files);
                  }
                  e.target.value = "";
                }}
              />
              <button
                type="button"
                disabled={uploading || attachments.length >= 6}
                onClick={() => fileInputRef.current?.click()}
                title="上传图片或文件附件（支持粘贴/拖拽）"
                aria-label="添加附件"
                className="inline-flex h-6 w-6 items-center justify-center rounded-md text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] disabled:opacity-40 cursor-pointer"
              >
                {uploading ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin text-[var(--accent-neural)]" />
                ) : (
                  <Paperclip className="h-3.5 w-3.5" />
                )}
              </button>

              <span
                className="inline-flex items-center gap-1.5 truncate rounded-full border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2.5 py-0.5 font-mono text-[11px] text-[var(--fg-primary)]"
                title={modelInfo.detail}
              >
                <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-[var(--accent-primary-container)]" />
                <span className="truncate">{modelInfo.short}</span>
              </span>

              <div
                className={cn(
                  "relative inline-flex h-6 items-center rounded-full border transition-colors",
                  approvalMode === "never"
                    ? "border-[var(--status-danger)]/45 bg-[var(--status-danger-soft)] text-[var(--status-danger-ink)]"
                    : approvalMode === "workspace-auto"
                    ? "border-[var(--status-warn)]/45 bg-[var(--status-warn-soft)] text-[var(--status-warn-ink)]"
                    : "border-[var(--border-subtle)] bg-[var(--bg-sidebar)] text-[var(--fg-secondary)] hover:border-[var(--border-strong)] hover:text-[var(--fg-primary)]"
                )}
                title={APPROVAL_MODE_OPTIONS.find((opt) => opt.value === approvalMode)?.hint}
              >
                <Shield className="pointer-events-none ml-2 size-3 shrink-0 opacity-80" aria-hidden="true" />
                <select
                  aria-label="审批粒度"
                  data-testid="approval-mode-select"
                  value={approvalMode}
                  onChange={(e) => void setApprovalMode(e.target.value as ApprovalMode)}
                  className="h-full appearance-none bg-transparent pl-1 pr-2 text-[11px] font-medium focus:outline-none cursor-pointer"
                  style={{ WebkitAppearance: "none", MozAppearance: "none", appearance: "none" }}
                >
                  {APPROVAL_MODE_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              </div>

              {sessionTokens > 0 && (
                <span
                  className="hidden font-mono text-[11px] tabular-nums text-[var(--fg-muted)] sm:inline"
                  title="本会话累计模型 Token 消耗"
                >
                  {(sessionTokens / 1000).toFixed(1)}k tok
                </span>
              )}
            </div>

            <div className="flex items-center gap-2.5">
              <span className="hidden text-xs text-[var(--fg-muted)] sm:inline">
                Enter 发送 · @ 引用 · / 命令
              </span>
              {pendingTurn && !input.trim() && attachments.length === 0 ? (
                <button
                  type="button"
                  onClick={() => void cancelTurn(pendingTurn.requestId!)}
                  aria-label="停止生成"
                  title="停止当前回复生成"
                  className="flex h-8 w-8 items-center justify-center rounded-full bg-[var(--status-danger)] text-white transition-all hover:opacity-90 cursor-pointer"
                >
                  <Square className="h-3 w-3 fill-current" />
                </button>
              ) : (
                <button
                  type="submit"
                  disabled={!input.trim() && attachments.length === 0}
                  aria-label="发送消息"
                  className={cn(
                    "flex h-8 w-8 items-center justify-center rounded-full transition-all cursor-pointer",
                    input.trim() || attachments.length > 0
                      ? "bg-[var(--accent-primary)] text-[var(--accent-primary-fg)] hover:opacity-90 shadow-[var(--shadow-card)]"
                      : "bg-[var(--bg-elevated)] text-[var(--fg-muted)] cursor-not-allowed opacity-55"
                  )}
                >
                  <ArrowUp className="h-4 w-4" strokeWidth={2} />
                </button>
              )}
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
