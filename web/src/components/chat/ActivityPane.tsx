import { useEffect, useMemo, useState } from "react";
import {
  CalendarClock,
  Check,
  CircleAlert,
  CircleSlash,
  Folder,
  GitBranch,
  HelpCircle,
  Loader2,
  Shield,
  ShieldAlert,
} from "lucide-react";
import { PanelRow, PanelSection } from "@/components/chat/PanelRow";
import { STATUS, getSessionTasks, type TaskSelection } from "@/components/chat/specialistHelpers";
import { Button } from "@/components/ui/primitives";
import { describeRunningTask } from "@/lib/presence";
import { formatRelativeTime } from "@/lib/utils";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import type { UserScheduleItem } from "@/types/neural";

const RECENT_LIMIT = 6;
const SCHEDULE_LIMIT = 3;

function TaskStatusIcon({ status }: { status: string }) {
  const className = "size-[18px]";
  if (status === "running") return <Loader2 className={`${className} text-[var(--accent-primary)] motion-safe:animate-spin`} aria-hidden="true" />;
  if (status === "held") return <ShieldAlert className={`${className} text-[var(--status-warn)]`} aria-hidden="true" />;
  if (status === "needs_input") return <HelpCircle className={`${className} text-[var(--status-warn)]`} aria-hidden="true" />;
  if (status === "completed") return <Check className={`${className} text-[var(--status-ok)]`} aria-hidden="true" />;
  if (status === "failed") return <CircleAlert className={`${className} text-[var(--status-danger)]`} aria-hidden="true" />;
  return <CircleSlash className={className} aria-hidden="true" />;
}

function TaskRow({ task, turn }: TaskSelection) {
  const openSpecialistTask = useNeuralStore((s) => s.openSpecialistTask);
  const status = STATUS[task.status]?.label ?? task.status;
  const request = (task.request || turn.userText || "").trim().replace(/\s+/g, " ");
  const artifacts = task.artifact_paths?.length ?? 0;
  return (
    <PanelRow
      icon={<TaskStatusIcon status={task.status} />}
      title={request || task.organ_name}
      detail={task.status === "running"
        ? describeRunningTask(task)
        : [
            task.organ_name,
            task.status !== "completed" && status,
            task.started_at && formatRelativeTime(task.started_at),
            artifacts > 0 && `${artifacts} 份产物`,
          ].filter(Boolean).join(" · ")}
      onClick={() => openSpecialistTask(task.task_id)}
    />
  );
}

function formatNextRun(value: string | null): string {
  const date = new Date(value ?? "");
  if (Number.isNaN(date.getTime())) return "等待排程";
  return date.toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });
}

function useSchedules(visible: boolean) {
  const [schedules, setSchedules] = useState<UserScheduleItem[]>([]);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!visible) return;
    const request = new AbortController();
    fetchJson<{ schedules: UserScheduleItem[] }>("/api/schedules", { signal: request.signal })
      .then((body) => {
        setSchedules(body.schedules.filter((item) => item.enabled));
        setFailed(false);
      })
      .catch(() => {
        if (!request.signal.aborted) setFailed(true);
      });
    return () => request.abort();
  }, [visible]);
  const upcoming = useMemo(
    () => [...schedules].sort((a, b) => (a.next_run_at ?? "9999").localeCompare(b.next_run_at ?? "9999")),
    [schedules]
  );
  return { upcoming, failed };
}

export function ActivityPane({ visible }: { visible: boolean }) {
  const turns = useNeuralStore((s) => s.turns);
  const tasksById = useNeuralStore((s) => s.tasksById);
  const sessionReady = useNeuralStore((s) => s.sessionReady);
  const environment = useNeuralStore((s) => s.environment);
  const openSettingsTab = useNeuralStore((s) => s.openSettingsTab);
  const [showAll, setShowAll] = useState(false);
  const { upcoming, failed } = useSchedules(visible);

  const tasks = useMemo(() => getSessionTasks(turns, tasksById), [turns, tasksById]);
  const running = tasks.filter(({ task }) => task.status === "running");
  // A question stops waiting once the chat has moved on, matching the composer hint and the presence text.
  const latestTurnId = turns.at(-1)?.id;
  const waiting = tasks.filter(({ task, turn }) =>
    task.status === "held" || (task.status === "needs_input" && turn.id === latestTurnId)
  );
  const recent = tasks.filter((item) => item.task.status !== "running" && !waiting.includes(item));
  const shownRecent = showAll ? recent : recent.slice(0, RECENT_LIMIT);

  return (
    <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-2 pb-3">
      {waiting.length > 0 && (
        <PanelSection title="等你处理" count={waiting.length}>
          {waiting.map((item) => <TaskRow key={item.task.task_id} {...item} />)}
        </PanelSection>
      )}
      {running.length > 0 && (
        <PanelSection title="正在进行" count={running.length}>
          {running.map((item) => <TaskRow key={item.task.task_id} {...item} />)}
        </PanelSection>
      )}

      <PanelSection title="定时任务" count={upcoming.length || undefined}>
        {upcoming.slice(0, SCHEDULE_LIMIT).map((item) => (
          <PanelRow
            key={item.schedule_id}
            icon={<CalendarClock className="size-[18px]" aria-hidden="true" />}
            title={item.name}
            detail={`下次 ${formatNextRun(item.next_run_at)}`}
            meta={item.run_count > 0 ? `已运行 ${item.run_count} 次` : "尚未运行"}
            onClick={() => openSettingsTab("schedules")}
          />
        ))}
        {upcoming.length === 0 && (
          <p className="px-2 pb-1 text-[13px] leading-5 text-[var(--fg-secondary)]">
            {failed ? "暂时读不到定时任务。" : "还没有定时任务。可以让它每天固定时间替你做一件事。"}
          </p>
        )}
        <Button variant="ghost" size="sm" className="-ml-1.5" onClick={() => openSettingsTab("schedules")}>
          {upcoming.length > 0 ? "查看所有定时任务" : "添加定时任务"}
        </Button>
      </PanelSection>

      <PanelSection title="最近任务" count={recent.length || undefined}>
        {shownRecent.map((item) => <TaskRow key={item.task.task_id} {...item} />)}
        {recent.length === 0 && (
          <p className="px-2 text-[13px] leading-5 text-[var(--fg-secondary)]">
            {sessionReady ? "交给专员的任务会出现在这里，点开可以看步骤和产物。" : "正在读取任务…"}
          </p>
        )}
        {recent.length > RECENT_LIMIT && (
          <Button variant="ghost" size="sm" className="-ml-1.5" aria-expanded={showAll} onClick={() => setShowAll((v) => !v)}>
            {showAll ? "收起" : `查看全部 ${recent.length} 项`}
          </Button>
        )}
      </PanelSection>

      {environment && (environment.workspace_name || environment.git_branch || environment.sandbox_mode) && (
        <PanelSection title="运行环境">
          <dl className="space-y-1.5 px-2 text-[13px] text-[var(--fg-secondary)]">
            {environment.workspace_name && (
              <div className="flex min-w-0 items-center gap-2" title={environment.workspace_path}>
                <dt><Folder className="size-4" aria-label="工作区" /></dt>
                <dd className="truncate">{environment.workspace_name}</dd>
              </div>
            )}
            {environment.git_branch && (
              <div className="flex min-w-0 items-center gap-2">
                <dt><GitBranch className="size-4" aria-label="分支" /></dt>
                <dd className="truncate">{environment.git_branch}</dd>
                {environment.git_dirty_count > 0 && (
                  <dd className="shrink-0 text-[var(--status-warn-ink)]">{environment.git_dirty_count} 项未提交</dd>
                )}
              </div>
            )}
            {environment.sandbox_mode && (
              <div className="flex min-w-0 items-center gap-2">
                <dt><Shield className="size-4" aria-label="沙箱模式" /></dt>
                <dd className="truncate">{environment.sandbox_mode}</dd>
              </div>
            )}
          </dl>
        </PanelSection>
      )}
    </div>
  );
}
