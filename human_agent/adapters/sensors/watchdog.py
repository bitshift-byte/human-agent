"""Read the progress clocks already kept by the supervisor."""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from human_agent.contracts import ActiveTaskItem, ObservationEvent, ObservationSourceKind
from human_agent.ports import ProactiveStore


class TaskWatchdog:
    def __init__(self, tasks: Callable[[], list[ActiveTaskItem]], stall_seconds: int = 900) -> None:
        self._tasks = tasks
        self._stall_seconds = stall_seconds

    async def collect(self) -> list[ObservationEvent]:
        now = datetime.now(timezone.utc)
        found = []
        for task in self._tasks():
            timestamp = task.last_progress_at or task.started_at
            stalled = task.status == "running" and (now - datetime.fromisoformat(timestamp)).total_seconds() >= self._stall_seconds
            repeated = task.status == "failed" and sum(row.get("status") == "failed" for row in task.step_details) >= 2
            if stalled or repeated:
                found.append(ObservationEvent.create(
                    ObservationSourceKind.TASK_WATCHDOG, f"task:{task.organ_id}", "任务迟迟没有推进" if stalled else "任务连续失败",
                    f"{task.organ_name}的任务 {task.task_id} " + ("长时间没有进度更新。" if stalled else "已经连续失败。"),
                    raw_ref=f"task:{task.task_id}", session_id=task.session_id, severity_hint=0.93,
                    incident_key=f"{task.task_id}:{timestamp}:{task.status}",
                ))
        return found[:30]

    async def read(self, observation: ObservationEvent) -> str:
        for task in self._tasks():
            if observation.raw_ref == f"task:{task.task_id}" and observation.session_id == task.session_id:
                return f"任务当前状态为 {task.status}。最近进度时间 {task.last_progress_at or task.started_at}。"
        return "任务已离开当前工作台的任务列表。"


class WatchlistClock:
    def __init__(self, store: ProactiveStore, check_pending: Callable[[], None] | None = None) -> None:
        self._store = store
        self._check_pending = check_pending

    async def collect(self) -> list[ObservationEvent]:
        if self._check_pending:
            self._check_pending()
        now = datetime.now(timezone.utc)
        due = self._store.due_intentions(
            now.isoformat(timespec="seconds"), (now + timedelta(minutes=15)).isoformat(timespec="seconds"),
        )
        return [
            ObservationEvent.create(
                ObservationSourceKind.PROSPECTIVE_DUE, item.intention_id, item.title,
                f"关注时限即将结束。{item.condition_summary}", session_id=item.session_id,
                raw_ref=f"intention:{item.intention_id}", severity_hint=.72,
            )
            for item in due
        ]
