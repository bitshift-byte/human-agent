"""User-configurable recurring cron schedules backed by SQLite + APScheduler."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
from datetime import UTC
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.events import EVENT_SCHEDULER_SHUTDOWN
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from human_agent.contracts import (
    ChatTurn, EventKind, NeuralEvent, SignalLamp, UserScheduleSpec, new_span_id, new_trace_id, utc_now_iso,
)
from human_agent.core.bus import NerveBus
from human_agent.ports import ConversationStore

_LOG = logging.getLogger(__name__)
_VALID_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


def _is_valid_id(value: str) -> bool:
    return 1 <= len(value) <= 48 and all(ch in _VALID_ID_CHARS for ch in value)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_schedules (
    schedule_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    prompt TEXT NOT NULL,
    cron_expr TEXT NOT NULL,
    timezone TEXT NOT NULL,
    session_id TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    deliver_to_im INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_run_at TEXT,
    last_status TEXT,
    last_error TEXT,
    run_count INTEGER NOT NULL DEFAULT 0
)
"""


def _parse_cron_trigger(cron_expr: str, timezone_name: str) -> CronTrigger:
    try:
        tz = ZoneInfo(timezone_name)
    except (ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError(f"无效的时区：{timezone_name}") from exc
    parts = cron_expr.split()
    if len(parts) != 5:
        raise ValueError("Cron 表达式必须包含 5 个字段（分 时 日 月 周），例如 '0 9 * * 1-5'。")
    try:
        return CronTrigger.from_crontab(cron_expr, timezone=tz)
    except ValueError as exc:
        raise ValueError(f"无效的 Cron 表达式（{cron_expr}）：{exc}") from exc


class UserScheduleManager:
    """Durable user cron scheduler that injects scheduled prompts onto NerveBus."""

    def __init__(
        self,
        *,
        db_path: str | Path,
        bus: NerveBus,
        conversations: ConversationStore | None = None,
        max_schedules: int = 50,
    ) -> None:
        self._db_path = db_path
        self._bus = bus
        self._conversations = conversations
        self._max_schedules = max(1, max_schedules)
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._scheduler: AsyncIOScheduler | None = None
        self._run_lock = asyncio.Lock()

    def _connection(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is None:
                if str(self._db_path) != ":memory:":
                    Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(self._db_path, timeout=5, check_same_thread=False)
                conn.row_factory = sqlite3.Row
                conn.execute(_SCHEMA)
                conn.commit()
                self._conn = conn
            return self._conn

    @staticmethod
    def _job_id(schedule_id: str) -> str:
        return f"user-sched-{schedule_id}"

    def _row_to_spec(self, row: sqlite3.Row) -> UserScheduleSpec:
        spec = UserScheduleSpec(
            schedule_id=str(row["schedule_id"]),
            name=str(row["name"]),
            prompt=str(row["prompt"]),
            cron_expr=str(row["cron_expr"]),
            timezone=str(row["timezone"]),
            session_id=str(row["session_id"]) if row["session_id"] else None,
            enabled=bool(row["enabled"]),
            deliver_to_im=bool(row["deliver_to_im"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
            last_run_at=str(row["last_run_at"]) if row["last_run_at"] else None,
            last_status=str(row["last_status"]) if row["last_status"] else None,
            last_error=str(row["last_error"]) if row["last_error"] else None,
            run_count=int(row["run_count"] or 0),
        )
        if self._scheduler is not None and spec.enabled:
            job = self._scheduler.get_job(self._job_id(spec.schedule_id))
            if job is not None and getattr(job, "next_run_time", None) is not None:
                spec.next_run_at = job.next_run_time.isoformat()
        return spec

    def _sync_job(self, spec: UserScheduleSpec) -> None:
        if self._scheduler is None:
            return
        job_id = self._job_id(spec.schedule_id)
        if self._scheduler.get_job(job_id) is not None:
            self._scheduler.remove_job(job_id)
        if spec.enabled:
            trigger = _parse_cron_trigger(spec.cron_expr, spec.timezone)
            self._scheduler.add_job(
                self._fire_schedule,
                trigger,
                id=job_id,
                args=[spec.schedule_id],
                replace_existing=True,
            )

    def start(self) -> None:
        if self._scheduler is not None:
            return
        schedules = self.list_schedules()
        scheduler = AsyncIOScheduler(
            timezone=UTC,
            job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 300},
        )
        self._scheduler = scheduler
        try:
            for item in schedules:
                self._sync_job(item)
            scheduler.start()
        except BaseException:
            self._scheduler = None
            raise

    async def stop(self) -> None:
        async with self._run_lock:
            if self._scheduler is not None:
                scheduler, self._scheduler = self._scheduler, None
                stopped = asyncio.Event()
                scheduler.add_listener(lambda _: stopped.set(), EVENT_SCHEDULER_SHUTDOWN)
                scheduler.shutdown()
                await stopped.wait()
        self.close()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def list_schedules(self) -> list[UserScheduleSpec]:
        with self._lock:
            rows = self._connection().execute(
                "SELECT * FROM user_schedules ORDER BY updated_at DESC, schedule_id ASC"
            ).fetchall()
        return [self._row_to_spec(row) for row in rows]

    def get_schedule(self, schedule_id: str) -> UserScheduleSpec | None:
        clean = schedule_id.strip()
        if not clean:
            return None
        with self._lock:
            row = self._connection().execute(
                "SELECT * FROM user_schedules WHERE schedule_id = ?", (clean,)
            ).fetchone()
        return self._row_to_spec(row) if row is not None else None

    def upsert_schedule(self, spec: UserScheduleSpec) -> UserScheduleSpec:
        sid = spec.schedule_id.strip() or f"sched_{uuid4().hex[:8]}"
        if not _is_valid_id(sid):
            raise ValueError("定时任务编号仅支持 1-48 位字母、数字、下划线或连字符。")
        name = spec.name.strip()[:80]
        if not name:
            raise ValueError("请填写定时任务名称。")
        prompt = spec.prompt.strip()[:2000]
        if not prompt:
            raise ValueError("请填写定时任务触发指令。")
        cron_expr = " ".join(spec.cron_expr.split())
        timezone = (spec.timezone or "Asia/Shanghai").strip()
        _parse_cron_trigger(cron_expr, timezone)
        session_id = spec.session_id.strip() if spec.session_id else None
        if session_id and not _is_valid_id(session_id):
            raise ValueError("会话编号格式无效。")

        now = utc_now_iso()
        with self._lock:
            conn = self._connection()
            existing = conn.execute(
                "SELECT * FROM user_schedules WHERE schedule_id = ?", (sid,)
            ).fetchone()
            if existing is None:
                total = conn.execute("SELECT COUNT(*) FROM user_schedules").fetchone()[0]
                if total >= self._max_schedules:
                    raise ValueError(f"定时任务数量已达上限（{self._max_schedules}）。")
                conn.execute(
                    """INSERT INTO user_schedules (
                        schedule_id, name, prompt, cron_expr, timezone, session_id,
                        enabled, deliver_to_im, created_at, updated_at, run_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
                    (sid, name, prompt, cron_expr, timezone, session_id, int(spec.enabled), int(spec.deliver_to_im), now, now),
                )
            else:
                conn.execute(
                    """UPDATE user_schedules
                       SET name = ?, prompt = ?, cron_expr = ?, timezone = ?,
                           session_id = ?, enabled = ?, deliver_to_im = ?, updated_at = ?
                       WHERE schedule_id = ?""",
                    (name, prompt, cron_expr, timezone, session_id, int(spec.enabled), int(spec.deliver_to_im), now, sid),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM user_schedules WHERE schedule_id = ?", (sid,)).fetchone()
        saved = self._row_to_spec(row)
        self._sync_job(saved)
        return self.get_schedule(sid) or saved

    def set_enabled(self, schedule_id: str, enabled: bool) -> UserScheduleSpec:
        clean = schedule_id.strip()
        now = utc_now_iso()
        with self._lock:
            conn = self._connection()
            cur = conn.execute(
                "UPDATE user_schedules SET enabled = ?, updated_at = ? WHERE schedule_id = ?",
                (int(enabled), now, clean),
            )
            conn.commit()
            if cur.rowcount == 0:
                raise KeyError(f"找不到定时任务：{schedule_id}")
        updated = self.get_schedule(clean)
        assert updated is not None
        self._sync_job(updated)
        return self.get_schedule(clean) or updated

    def delete_schedule(self, schedule_id: str) -> bool:
        clean = schedule_id.strip()
        with self._lock:
            conn = self._connection()
            cur = conn.execute("DELETE FROM user_schedules WHERE schedule_id = ?", (clean,))
            conn.commit()
            removed = cur.rowcount > 0
        if removed and self._scheduler is not None:
            job_id = self._job_id(clean)
            if self._scheduler.get_job(job_id) is not None:
                self._scheduler.remove_job(job_id)
        return removed

    async def trigger_now(self, schedule_id: str) -> UserScheduleSpec:
        return await self._fire_schedule(schedule_id.strip())

    async def _fire_schedule(self, schedule_id: str) -> UserScheduleSpec:
        async with self._run_lock:
            spec = self.get_schedule(schedule_id)
            if spec is None:
                raise KeyError(f"找不到定时任务：{schedule_id}")
            session_id = spec.session_id or f"sched_{spec.schedule_id}"
            request_id = f"sched_{spec.schedule_id}_{uuid4().hex[:8]}"
            now = utc_now_iso()

            try:
                trace_id, root_span_id = new_trace_id(), new_span_id()
                if self._conversations is not None:
                    self._conversations.create_session(session_id, f"定时任务：{spec.name}")
                    self._conversations.add_turn(ChatTurn(session_id, request_id, spec.prompt, trace_id=trace_id, root_span_id=root_span_id))
                await self._bus.publish(NeuralEvent(
                    kind=EventKind.USER_MESSAGE,
                    lamp=SignalLamp.YELLOW,
                    source="user_schedule",
                    payload={
                        "text": spec.prompt,
                        "session_id": session_id,
                        "request_id": request_id,
                        "schedule_id": spec.schedule_id,
                        "deliver_to_im": spec.deliver_to_im,
                    },
                    trace_id=trace_id,
                    span_id=root_span_id,
                ))
                status, err = "triggered", None
            except Exception as exc:
                _LOG.exception("Failed firing user schedule %s", schedule_id)
                status, err = "failed", f"{type(exc).__name__}: {exc}"

            with self._lock:
                conn = self._connection()
                conn.execute(
                    """UPDATE user_schedules
                       SET last_run_at = ?, last_status = ?, last_error = ?, run_count = run_count + 1, updated_at = ?
                       WHERE schedule_id = ?""",
                    (now, status, err, now, spec.schedule_id),
                )
                conn.commit()
            refreshed = self.get_schedule(spec.schedule_id)
            assert refreshed is not None
            return refreshed
