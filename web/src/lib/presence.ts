import { useMemo } from "react";
import type { BrandLogoState } from "@/components/ui/BrandLogo";
import { getAutomaticStep } from "@/components/chat/specialistHelpers";
import { useNeuralStore } from "@/store/useNeuralStore";
import type { ActiveTaskItem } from "@/types/neural";

export type PresenceTone = "ok" | "busy" | "warn" | "danger";

export interface Presence {
  text: string;
  tone: PresenceTone;
  logo: BrandLogoState;
  busy: boolean;
  pendingApprovals: number;
  runningTasks: ActiveTaskItem[];
}

export const PRESENCE_DOT: Record<PresenceTone, string> = {
  ok: "bg-[var(--status-ok)]",
  busy: "bg-[var(--accent-primary)] motion-safe:animate-pulse",
  warn: "bg-[var(--status-warn)]",
  danger: "bg-[var(--status-danger)]",
};

export function describeRunningTask(task: ActiveTaskItem): string {
  const latest = task.feed?.at(-1);
  const tool = latest?.kind === "note" ? (latest.text || latest.title) : latest?.title;
  const step = getAutomaticStep(task.step_details ?? [], task.feed ?? []);
  const detail = tool || step?.detail || task.one_line_status;
  const actor = step?.organ_name || task.organ_name;
  return [actor, detail].filter(Boolean).join(" · ");
}

export function usePendingApprovalCount(): number {
  return useNeuralStore((s) => {
    const session = s.activeSession ?? s.sessions.find((item) => item.session_id === s.activeSessionId);
    return (s.heldApprovals.length || session?.pending_approvals || 0) + s.proactiveSummary.pendingApprovalCount;
  });
}

/** Single source for what the agent is doing now: header chip, sidebar and right panel all read it. */
export function usePresence(): Presence {
  const connectionState = useNeuralStore((s) => s.connectionState);
  const sessionReady = useNeuralStore((s) => s.sessionReady);
  const isSleeping = useNeuralStore((s) => s.isSleeping);
  const tasksById = useNeuralStore((s) => s.tasksById);
  const turns = useNeuralStore((s) => s.turns);
  const pendingApprovals = usePendingApprovalCount();

  return useMemo(() => {
    const runningTasks = Object.values(tasksById).filter((task) => task.status === "running");
    const pendingTurns = turns.filter((turn) => turn.pending);
    const replying = pendingTurns.some((turn) => turn.streamingText || turn.replyPreviewText);
    const needsInput = turns.at(-1)?.tasks?.some((task) => task.status === "needs_input");
    const base = { pendingApprovals, runningTasks };

    if (connectionState === "offline") {
      return { ...base, text: "离线", tone: "danger", logo: "idle", busy: false };
    }
    if (connectionState === "reconnecting" || connectionState === "connecting") {
      const text = connectionState === "connecting" ? "正在连接…" : "正在重新连接…";
      return { ...base, text, tone: "warn", logo: "thinking", busy: false };
    }
    if (pendingApprovals > 0) {
      return { ...base, text: `等你确认 ${pendingApprovals} 项`, tone: "warn", logo: "idle", busy: false };
    }
    if (replying) return { ...base, text: "正在回复…", tone: "busy", logo: "replying", busy: true };
    if (runningTasks.length > 0) {
      const text = describeRunningTask(runningTasks[runningTasks.length - 1]);
      return { ...base, text, tone: "busy", logo: "thinking", busy: true };
    }
    if (pendingTurns.length > 0) return { ...base, text: "正在思考…", tone: "busy", logo: "thinking", busy: true };
    if (needsInput) return { ...base, text: "等你补充信息", tone: "warn", logo: "idle", busy: false };
    if (isSleeping) return { ...base, text: "正在整理记忆…", tone: "busy", logo: "thinking", busy: true };
    if (!sessionReady) return { ...base, text: "正在读取对话…", tone: "busy", logo: "thinking", busy: false };
    return { ...base, text: "在线", tone: "ok", logo: "idle", busy: false };
  }, [connectionState, sessionReady, isSleeping, tasksById, turns, pendingApprovals]);
}
