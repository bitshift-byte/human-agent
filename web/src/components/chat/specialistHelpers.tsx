import { useEffect, useState } from "react";
import { Circle, CircleAlert, CircleCheck, Clock3, LoaderCircle } from "lucide-react";
import type { ActiveTaskItem, ConversationTurn, TaskFeedItem, TaskStep } from "@/types/neural";

export const STATUS: Record<string, { label: string; tone: "neutral" | "neural" | "ok" | "warn" | "danger" }> = {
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

export const TIMELINE_STATUS = {
  running: { label: "执行中", Icon: LoaderCircle, color: "text-[var(--accent-neural)] motion-safe:animate-spin" },
  done: { label: "完成", Icon: CircleCheck, color: "text-[var(--status-ok)]" },
  error: { label: "失败", Icon: CircleAlert, color: "text-[var(--status-danger)]" },
  recorded: { label: "已记录", Icon: Circle, color: "text-[var(--fg-muted)]" },
};

export type TimelineEntry = {
  id: string;
  kind?: "tool" | "note" | "thinking";
  status: keyof typeof TIMELINE_STATUS;
  title: string;
  detail?: string;
  text?: string;
  input?: string;
  output?: string;
  duration_ms?: number;
  ts?: string;
};

export function getAutomaticStep(steps: TaskStep[], feed: TaskFeedItem[]) {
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
    (latest, step) => (!latest || changedAt(step) >= changedAt(latest) ? step : latest),
    undefined
  ) ?? steps[0];
}

export function getLegacyTimeline(task: ActiveTaskItem, step?: TaskStep): TimelineEntry[] {
  const prefix = step ? `${step.step_id} · ` : "";
  const history = (task.activity ?? [])
    .filter((text) => text.startsWith(prefix))
    .map((text) => text.slice(prefix.length).trim())
    .filter(Boolean);
  const rawMessages = history.length > 0 ? history : step?.detail ? [step.detail] : [];
  const messages = rawMessages.filter((msg, idx) => idx === 0 || msg !== rawMessages[idx - 1]);
  const status = step?.status ?? task.status;
  return messages.map((title, index) => {
    let appearance: TimelineEntry["status"] = "recorded";
    if (index === messages.length - 1 && status === "running") appearance = "running";
    if (index === messages.length - 1 && status === "failed") appearance = "error";
    return { id: `activity-${index}`, title, status: appearance };
  });
}

const SAFETY_BLOCKED_REASON_RE = /安全规则/;
const SAFETY_BLOCKED_TEXT_RE =
  /安全规则已拦截|任务已被安全规则拦截|不允许直接修改自身源码|当前工作区包含正在运行的 Human Agent/;

export function isSafetyBlockedTask(task: ActiveTaskItem): boolean {
  if (task.status !== "failed") return false;
  if (task.followup_timeline?.some((attempt) => SAFETY_BLOCKED_REASON_RE.test(attempt.reason ?? ""))) {
    return true;
  }
  const text = `${task.final_text ?? ""}\n${task.one_line_status ?? ""}`;
  return SAFETY_BLOCKED_TEXT_RE.test(text);
}

export function getTaskFailureDetail(task: ActiveTaskItem, turn: ConversationTurn): string {
  if (task.final_text?.trim()) return task.final_text.trim();
  const reply = turn.extraReplies?.filter((item) => item.task_id === task.task_id && !item.approval_id).at(-1);
  if (reply?.text?.trim()) return reply.text.trim();
  return (task.one_line_status ?? "").trim();
}

export function getTaskResult(task: ActiveTaskItem, turn: ConversationTurn): string {
  if (task.final_text?.trim()) return task.final_text;
  if (["pending", "running", "held"].includes(task.status)) return "";
  const reply = turn.extraReplies?.filter((item) => item.task_id === task.task_id && !item.approval_id).at(-1);
  if (reply?.text) return reply.text;
  if (turn.replyTaskId === task.task_id && turn.replyText) return turn.replyText;
  return STATUS[task.status] ? task.one_line_status : "";
}

export function ElapsedTime({ started }: { started: number }) {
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
    <span
      className="inline-flex shrink-0 items-center gap-1 font-mono text-[11px] tabular-nums text-[var(--fg-secondary)]"
      aria-label={`已运行 ${seconds} 秒`}
    >
      <Clock3 className="size-3" aria-hidden="true" />
      {clock}
    </span>
  );
}

export interface TaskSelection {
  task: ActiveTaskItem;
  turn: ConversationTurn;
}

export function getSessionTasks(turns: ConversationTurn[], tasksById: Record<string, ActiveTaskItem>) {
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
