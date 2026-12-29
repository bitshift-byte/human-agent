import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { AnimatePresence, motion } from "motion/react";
import {
  ArrowUp,
  Check,
  ChevronDown,
  Cpu,
  FileCode2,
  FolderOpen,
  HelpCircle,
  Loader2,
  Paperclip,
  Plus,
  Shield,
  ShieldAlert,
  Square,
  X,
} from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { cn, formatModelLabel } from "@/lib/utils";
import { useInView } from "@/lib/useInView";
import type { ActiveTaskItem, ApprovalMode, TurnAttachment, WorkspaceFileItem } from "@/types/neural";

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
  { cmd: "/new", label: "/new", description: "新建一段旁聊", action: "run" },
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

function FloatingPill({ children }: { children: ReactNode }) {
  return (
    <motion.div
      initial={{ opacity: 0, y: 6 }}
      animate={{ opacity: 1, y: 0 }}
      exit={{ opacity: 0, y: 6 }}
      transition={{ duration: 0.16, ease: [0.4, 0, 0.2, 1] }}
      className="glass pointer-events-auto inline-flex max-w-full items-center rounded-full text-xs"
    >
      {children}
    </motion.div>
  );
}

/** Stands in for the task card only while that card is scrolled out of view. */
function RunningTaskPill({ task }: { task: ActiveTaskItem }) {
  const openSpecialistTask = useNeuralStore((s) => s.openSpecialistTask);
  const cancelTask = useNeuralStore((s) => s.cancelTask);
  const cardInView = useInView(`[data-specialist-task-id="${CSS.escape(task.task_id)}"]`);
  const latest = task.feed?.at(-1);
  const latestStep = (latest?.kind === "note" ? (latest.text || latest.title) : latest?.title) || task.one_line_status;
  return (
    <AnimatePresence initial={false}>
      {!cardInView && (
        <FloatingPill key="pill">
          <button
            type="button"
            onClick={() => openSpecialistTask(task.task_id)}
            className="inline-flex h-8 min-w-0 cursor-pointer items-center gap-1.5 pl-3"
            title="查看专员实况"
          >
            <Loader2 className="size-3 shrink-0 text-[var(--accent-primary)] motion-safe:animate-spin" aria-hidden="true" />
            <span className="max-w-[120px] truncate font-medium">{task.organ_name}</span>
            {latestStep && (
              <span className="hidden max-w-[180px] truncate text-[var(--fg-muted)] sm:inline">{latestStep}</span>
            )}
          </button>
          <button
            type="button"
            onClick={() => void cancelTask(task.task_id)}
            aria-label={`停止 ${task.organ_name}`}
            title="停止此任务"
            className="mx-1.5 grid size-6 shrink-0 cursor-pointer place-items-center rounded-full text-[var(--fg-muted)] hover:bg-[var(--status-danger-soft)] hover:text-[var(--status-danger)]"
          >
            <Square className="size-2.5 fill-current" aria-hidden="true" />
          </button>
        </FloatingPill>
      )}
    </AnimatePresence>
  );
}

export function Composer() {
  const [input, setInput] = useState("");
  const [attachments, setAttachments] = useState<TurnAttachment[]>([]);
  const [uploading, setUploading] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [mentionQuery, setMentionQuery] = useState<string | null>(null);
  const [mentionFiles, setMentionFiles] = useState<WorkspaceFileItem[]>([]);
  const [selectedPopupIdx, setSelectedPopupIdx] = useState(0);
  const [approvalMenuOpen, setApprovalMenuOpen] = useState(false);
  const [wsMenuOpen, setWsMenuOpen] = useState(false);
  const [wsDraft, setWsDraft] = useState("");
  const [wsError, setWsError] = useState<string | null>(null);
  const [wsSaving, setWsSaving] = useState(false);

  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const approvalMenuRef = useRef<HTMLDivElement | null>(null);
  const wsMenuRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!wsMenuOpen) return;
    const onPointerDown = (e: PointerEvent) => {
      if (wsMenuRef.current && !wsMenuRef.current.contains(e.target as Node)) {
        setWsMenuOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setWsMenuOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [wsMenuOpen]);

  useEffect(() => {
    if (!approvalMenuOpen) return;
    const onPointerDown = (e: PointerEvent) => {
      if (approvalMenuRef.current && !approvalMenuRef.current.contains(e.target as Node)) {
        setApprovalMenuOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setApprovalMenuOpen(false);
      }
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [approvalMenuOpen]);

  const sendMessage = useNeuralStore((s) => s.sendMessage);
  const cancelTurn = useNeuralStore((s) => s.cancelTurn);
  const uploadAttachment = useNeuralStore((s) => s.uploadAttachment);
  const searchWorkspaceFiles = useNeuralStore((s) => s.searchWorkspaceFiles);
  const startNewSession = useNeuralStore((s) => s.startNewSession);
  const runSleepCycle = useNeuralStore((s) => s.runSleepCycle);
  const toggleDnd = useNeuralStore((s) => s.toggleDnd);
  const approvalMode = useNeuralStore((s) => s.approvalMode);
  const setApprovalMode = useNeuralStore((s) => s.setApprovalMode);
  const activeSession = useNeuralStore((s) => s.activeSession);
  const activeSessionId = useNeuralStore((s) => s.activeSessionId);
  const defaultWorkspace = useNeuralStore((s) => s.defaultWorkspace);
  const setSessionWorkspace = useNeuralStore((s) => s.setSessionWorkspace);
  const boundWorkspace = activeSession?.workspace_root || "";
  const effectiveWorkspace = boundWorkspace || defaultWorkspace;
  const workspaceLabel = effectiveWorkspace
    ? effectiveWorkspace.split(/[\\/]/).filter(Boolean).pop() || effectiveWorkspace
    : "默认工作区";
  const applyWorkspace = async (value: string) => {
    if (!activeSessionId || wsSaving) return;
    setWsSaving(true);
    setWsError(null);
    const err = await setSessionWorkspace(activeSessionId, value);
    setWsSaving(false);
    if (err) {
      setWsError(err);
    } else {
      setWsMenuOpen(false);
    }
  };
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
  const nextApprovalSelector = pendingApprovalsCount > 0 ? `#${CSS.escape(`task-approval-${heldApprovals[0].task_id}`)}` : null;
  const approvalInView = useInView(nextApprovalSelector);

  const jumpToApproval = () => {
    const first = nextApprovalSelector ? document.querySelector<HTMLElement>(nextApprovalSelector) : null;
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
    el.style.height = `${Math.min(el.scrollHeight, 192)}px`;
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
    <div className="px-3 pb-2.5 sm:px-6">
      <div className="pointer-events-auto relative mx-auto max-w-3xl space-y-2">
        <div className="pointer-events-none absolute inset-x-0 bottom-full z-10 mb-2 flex flex-wrap items-center gap-1.5 px-0.5">
          <AnimatePresence initial={false}>
            {pendingApprovalsCount > 0 && !approvalInView && (
              <FloatingPill key="approval">
                <button
                  type="button"
                  onClick={jumpToApproval}
                  className="inline-flex h-8 cursor-pointer items-center gap-1.5 px-3 font-medium text-[var(--fg-primary)]"
                >
                  <ShieldAlert className="size-3.5 shrink-0 text-[var(--status-warn)]" aria-hidden="true" />
                  <span>{pendingApprovalsCount} 项等你确认</span>
                </button>
              </FloatingPill>
            )}
          </AnimatePresence>
          {runningTasks.map((task) => (
            <RunningTaskPill key={task.task_id} task={task} />
          ))}
        </div>

        <AnimatePresence>
          {activePopup && (
            <motion.div
              key={activePopup}
              role="listbox"
              aria-label={activePopup === "slash" ? "快捷命令" : "引用工作区文件或专员"}
              initial={{ opacity: 0, y: 6, scale: 0.98 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 6, scale: 0.98 }}
              transition={{ duration: 0.14, ease: [0.4, 0, 0.2, 1] }}
              className="absolute bottom-full left-0 right-0 z-30 glass mb-2 max-h-64 overflow-y-auto overscroll-contain rounded-[22px] p-2"
            >
              <div className="px-2 py-1 text-[10px] font-medium text-[var(--fg-muted)]">
                {activePopup === "slash" ? "快捷命令（↑↓ 选择 · Enter 确认）" : "引用工作区文件或专员（↑↓ 选择 · Enter 插入）"}
              </div>
              {activePopup === "slash"
                ? slashMatches.map((item, idx) => (
                    <button
                      key={item.label}
                      type="button"
                      role="option"
                      aria-selected={idx === selectedPopupIdx}
                      onMouseDown={(e) => {
                        e.preventDefault();
                        executeSlash(item);
                      }}
                      className={cn(
                        "flex w-full cursor-pointer items-center justify-between gap-3 rounded-xl px-3 py-2 text-left text-[13px] transition-colors hover:bg-[var(--bg-hover)]",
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
                      role="option"
                      aria-selected={idx === selectedPopupIdx}
                      onMouseDown={(e) => {
                        e.preventDefault();
                        applyMention(opt);
                      }}
                      className={cn(
                        "flex w-full cursor-pointer items-center justify-between gap-2 rounded-xl px-3 py-2 text-left text-[13px] transition-colors hover:bg-[var(--bg-hover)]",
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
            </motion.div>
          )}
        </AnimatePresence>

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
          onClick={(e) => {
            if (e.target === e.currentTarget) textareaRef.current?.focus();
          }}
          className={cn(
            "glass relative cursor-text overflow-hidden rounded-[30px] p-2.5 transition-shadow duration-150 focus-within:shadow-[var(--shadow-composer-focus)]",
            dragging
              ? "border border-[var(--accent-primary)]"
              : waitingInputTask
              ? "border border-[var(--border-strong)]"
              : "border border-transparent"
          )}
        >
          {dragging && (
            <div className="pointer-events-none absolute inset-0 z-20 flex items-center justify-center bg-[var(--accent-neural-soft)]/80 backdrop-blur-[1px] text-xs font-semibold text-[var(--accent-neural-ink)]">
              松开即可添加文件附件
            </div>
          )}
          {waitingInputTask && (
            <div className="flex items-center gap-1.5 px-2 pb-2 pt-0.5 text-[13px] text-[var(--status-warn-ink)]">
              <HelpCircle className="h-3.5 w-3.5 shrink-0 text-[var(--status-warn)]" />
              <span className="truncate">
                {waitingInputTask.organ_name}正在等待补充信息，直接回复即可继续处理
              </span>
            </div>
          )}

          {attachments.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 px-1 pb-2">
              {attachments.map((att) => (
                <span
                  key={att.attachment_id}
                  className="inline-flex items-center gap-1.5 rounded-full bg-[var(--bg-hover)] py-1 pl-3 pr-1.5 text-xs text-[var(--fg-primary)]"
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

          <div className="flex items-end gap-1.5">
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
              className="grid size-9 shrink-0 place-items-center rounded-full text-[var(--fg-primary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] disabled:opacity-40 cursor-pointer"
            >
              {uploading ? (
                <Loader2 className="size-[18px] animate-spin text-[var(--accent-neural)]" />
              ) : (
                <Plus className="size-5" strokeWidth={1.9} />
              )}
            </button>
            <textarea
              ref={textareaRef}
              rows={1}
              aria-label="消息"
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
                  ? "补充文件路径或具体说明"
                  : "发消息，@ 引用文件或专员，/ 执行命令"
              }
              className="max-h-48 min-h-6 min-w-0 flex-1 resize-none self-center bg-transparent text-base leading-6 sm:text-[15px] sm:leading-6 text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:outline-none"
            />
            {pendingTurn && !input.trim() && attachments.length === 0 ? (
              <button
                type="button"
                onClick={() => void cancelTurn(pendingTurn.requestId!)}
                aria-label="停止生成"
                title="停止当前回复生成"
                className="grid size-9 shrink-0 cursor-pointer place-items-center rounded-full bg-[var(--accent-inverse)] text-[var(--accent-inverse-fg)] transition hover:opacity-85"
              >
                <Square className="h-3 w-3 fill-current" />
              </button>
            ) : (
              <button
                type="submit"
                disabled={!input.trim() && attachments.length === 0}
                aria-label="发送消息"
                className={cn(
                  "grid size-9 shrink-0 cursor-pointer place-items-center rounded-full transition-[background-color,color,filter] duration-150",
                  input.trim() || attachments.length > 0
                    ? "bg-[var(--accent-primary)] text-[var(--accent-primary-fg)] hover:brightness-95"
                    : "cursor-default bg-[var(--bg-hover)] text-[var(--fg-muted)]"
                )}
              >
                <ArrowUp className="size-5" strokeWidth={2.1} />
              </button>
            )}
          </div>
        </form>

        <div className="flex min-h-7 items-center justify-between gap-2 px-2 text-xs text-[var(--fg-muted)]">
          <div className="flex min-w-0 items-center gap-1">
          <div ref={approvalMenuRef} className="relative">
            <button
              type="button"
              aria-label="审批粒度"
              aria-haspopup="listbox"
              aria-expanded={approvalMenuOpen}
              data-testid="approval-mode-select"
              onClick={() => setApprovalMenuOpen((v) => !v)}
              title={APPROVAL_MODE_OPTIONS.find((opt) => opt.value === approvalMode)?.hint}
              className={cn(
                "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-full px-2.5 text-xs transition-colors hover:bg-[var(--bg-hover)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]",
                approvalMode === "never"
                  ? "text-[var(--status-danger-ink)]"
                  : approvalMode === "workspace-auto"
                  ? "text-[var(--status-warn-ink)]"
                  : "hover:text-[var(--fg-primary)]"
              )}
            >
              <Shield className="size-3 shrink-0 opacity-80" aria-hidden="true" />
              <span>{APPROVAL_MODE_OPTIONS.find((opt) => opt.value === approvalMode)?.label}</span>
              <ChevronDown
                className={cn("size-3 shrink-0 opacity-70 transition-transform duration-150", approvalMenuOpen && "rotate-180")}
                aria-hidden="true"
              />
            </button>
            <AnimatePresence>
              {approvalMenuOpen && (
                <motion.div
                  role="listbox"
                  aria-label="选择审批粒度"
                  initial={{ opacity: 0, y: 6, scale: 0.98 }}
                  animate={{ opacity: 1, y: 0, scale: 1 }}
                  exit={{ opacity: 0, y: 6, scale: 0.98 }}
                  transition={{ duration: 0.14, ease: [0.4, 0, 0.2, 1] }}
                  className="absolute bottom-full left-0 z-30 mb-2 w-72 rounded-[20px] bg-[var(--bg-surface)]/95 p-1.5 backdrop-blur-xl ring-1 ring-inset ring-[var(--glass-border)] shadow-[var(--shadow-dock)]"
                >
                  {APPROVAL_MODE_OPTIONS.map((opt) => {
                    const selected = opt.value === approvalMode;
                    return (
                      <button
                        key={opt.value}
                        type="button"
                        role="option"
                        aria-selected={selected}
                        onClick={() => {
                          setApprovalMenuOpen(false);
                          void setApprovalMode(opt.value);
                        }}
                        className={cn(
                          "flex w-full cursor-pointer items-start justify-between gap-2.5 rounded-2xl px-3 py-2 text-left transition-colors hover:bg-[var(--bg-hover)]",
                          selected && "bg-[var(--bg-hover)]"
                        )}
                      >
                        <span className="min-w-0 space-y-0.5">
                          <span
                            className={cn(
                              "block text-[13px] font-medium leading-tight",
                              opt.value === "never"
                                ? "text-[var(--status-danger-ink)]"
                                : opt.value === "workspace-auto"
                                ? "text-[var(--status-warn-ink)]"
                                : "text-[var(--fg-primary)]"
                            )}
                          >
                            {opt.label}
                          </span>
                          <span className="block text-[11px] leading-snug text-[var(--fg-muted)]">
                            {opt.hint}
                          </span>
                        </span>
                        {selected && (
                          <Check className="mt-0.5 size-3.5 shrink-0 text-[var(--accent-primary)]" aria-hidden="true" />
                        )}
                      </button>
                    );
                  })}
                </motion.div>
              )}
            </AnimatePresence>
          </div>
          {activeSessionId && (
            <div ref={wsMenuRef} className="relative min-w-0">
              <button
                type="button"
                aria-label="会话工作目录"
                aria-haspopup="dialog"
                aria-expanded={wsMenuOpen}
                data-testid="session-workspace-select"
                onClick={() => {
                  setWsError(null);
                  setWsDraft(boundWorkspace);
                  setWsMenuOpen((v) => !v);
                }}
                title={effectiveWorkspace || "绑定本会话的本地项目目录"}
                className={cn(
                  "inline-flex h-7 max-w-[180px] cursor-pointer items-center gap-1.5 rounded-full px-2.5 text-xs transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]",
                  boundWorkspace && "text-[var(--accent-primary)]"
                )}
              >
                <FolderOpen className="size-3 shrink-0 opacity-80" aria-hidden="true" />
                <span className="truncate">{workspaceLabel}</span>
              </button>
              <AnimatePresence>
                {wsMenuOpen && (
                  <motion.div
                    role="dialog"
                    aria-label="切换本会话工作目录"
                    initial={{ opacity: 0, y: 6, scale: 0.98 }}
                    animate={{ opacity: 1, y: 0, scale: 1 }}
                    exit={{ opacity: 0, y: 6, scale: 0.98 }}
                    transition={{ duration: 0.14, ease: [0.4, 0, 0.2, 1] }}
                    className="absolute bottom-full left-0 z-30 mb-2 w-80 rounded-[20px] bg-[var(--bg-surface)]/95 p-3 backdrop-blur-xl ring-1 ring-inset ring-[var(--glass-border)] shadow-[var(--shadow-dock)] space-y-2.5"
                  >
                    <div className="space-y-0.5">
                      <p className="text-[13px] font-medium text-[var(--fg-primary)]">本会话工作目录</p>
                      <p className="truncate text-[11px] text-[var(--fg-muted)]" title={effectiveWorkspace}>
                        当前：{effectiveWorkspace || "默认工作区"}
                      </p>
                    </div>
                    <input
                      type="text"
                      value={wsDraft}
                      onChange={(e) => setWsDraft(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter") {
                          e.preventDefault();
                          void applyWorkspace(wsDraft);
                        }
                      }}
                      placeholder="/Users/.../project 或 ~/project"
                      className="w-full rounded-xl bg-[var(--bg-hover)] px-2.5 py-1.5 text-xs text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:outline-2 focus:outline-[var(--accent-primary)]"
                    />
                    {wsError && (
                      <p className="text-[11px] leading-snug text-[var(--status-danger-ink)]">{wsError}</p>
                    )}
                    <div className="flex items-center justify-between gap-2 pt-0.5">
                      <button
                        type="button"
                        disabled={!boundWorkspace || wsSaving}
                        onClick={() => void applyWorkspace("")}
                        className="cursor-pointer rounded-full px-2.5 py-1 text-[11px] text-[var(--fg-muted)] transition hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] disabled:cursor-default disabled:opacity-40"
                      >
                        恢复默认
                      </button>
                      <button
                        type="button"
                        disabled={wsSaving || !wsDraft.trim()}
                        onClick={() => void applyWorkspace(wsDraft)}
                        className="cursor-pointer rounded-full bg-[var(--accent-primary)] px-3 py-1 text-[11px] font-medium text-[var(--accent-primary-fg)] transition hover:brightness-95 disabled:cursor-default disabled:opacity-40"
                      >
                        {wsSaving ? "校验中…" : "应用"}
                      </button>
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          )}
          </div>
          <span className="flex min-w-0 items-center gap-1.5 pr-1" title={modelInfo.detail}>
            <span className="truncate">{modelInfo.short}</span>
            {sessionTokens > 0 && (
              <span className="shrink-0 tabular-nums" title="本会话累计模型 Token 消耗">
                · {(sessionTokens / 1000).toFixed(1)}k tok
              </span>
            )}
          </span>
        </div>
      </div>
    </div>
  );
}
