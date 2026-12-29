"""Run a workspace's night work at its local time, with bounded recovery."""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.events import EVENT_SCHEDULER_SHUTDOWN
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger


_LOG = logging.getLogger(__name__)
_JOB_TABLES = {
    "sleep": "nightly_occurrences",
    "peer_archive": "nightly_peer_archive_occurrences",
}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS {table} (
    night TEXT PRIMARY KEY,
    scheduled_at TEXT NOT NULL,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    detail TEXT
)
"""


@dataclass(frozen=True)
class NightlySettings:
    enabled: bool = True
    at: time = time(3)
    timezone: ZoneInfo = field(default_factory=lambda: ZoneInfo("Asia/Shanghai"))

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> NightlySettings:
        env = os.environ if environ is None else environ
        enabled = env.get("HUMAN_AGENT_SLEEP_ENABLED", "true").strip().lower()
        true_values = {"1", "true", "yes", "on"}
        if enabled not in true_values | {"0", "false", "no", "off"}:
            raise ValueError("HUMAN_AGENT_SLEEP_ENABLED must be true or false")

        raw_time = env.get("HUMAN_AGENT_SLEEP_TIME", "03:00").strip()
        try:
            time_parts = raw_time.split(":")
            if len(time_parts) not in (2, 3) or any(
                len(part) != 2 or not (part.isascii() and part.isdecimal()) for part in time_parts
            ):
                raise ValueError(raw_time)
            at = time.fromisoformat(raw_time)
        except ValueError as exc:
            raise ValueError("HUMAN_AGENT_SLEEP_TIME must be a valid HH:MM or HH:MM:SS") from exc

        timezone_name = env.get("HUMAN_AGENT_TIMEZONE", "Asia/Shanghai").strip()
        try:
            timezone = ZoneInfo(timezone_name)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError(f"HUMAN_AGENT_TIMEZONE is not a valid IANA timezone: {timezone_name!r}") from exc
        return cls(enabled=enabled in true_values, at=at, timezone=timezone)


class NightlyScheduler:
    """One active scheduler per job and workspace database, with durable receipts."""

    _CATCH_UP_WINDOW = timedelta(hours=6)
    _RETRY_DELAY = timedelta(minutes=1)
    _RETRY_JOB_ID = "nightly-retry"

    def __init__(
        self,
        settings: NightlySettings,
        *,
        db_path: str | Path,
        run: Callable[[], Awaitable[bool]],
        is_idle: Callable[[], bool],
        job_name: Literal["sleep", "peer_archive"] = "sleep",
    ) -> None:
        if job_name not in _JOB_TABLES:
            raise ValueError(f"Unknown nightly job {job_name!r}")
        self._job_name = job_name
        self._table = _JOB_TABLES[job_name]
        self._settings = settings
        self._db_path = db_path
        self._run = run
        self._is_idle = is_idle
        self._run_lock = asyncio.Lock()
        self._trigger = CronTrigger(
            hour=settings.at.hour, minute=settings.at.minute, second=settings.at.second,
            timezone=settings.timezone,
        )
        self._scheduler: AsyncIOScheduler | None = None
        self._connection: sqlite3.Connection | None = None
        self._stopping = False
        self._active_run: asyncio.Task | None = None
        self._last_occurrence: dict | None = None
        self._pending_success: datetime | None = None

    def start(self) -> None:
        if self._connection is not None:
            return
        connection = sqlite3.connect(self._db_path, timeout=1)
        connection.row_factory = sqlite3.Row
        scheduler = None
        try:
            connection.execute(_SCHEMA.format(table=self._table))
            last = connection.execute(
                f"SELECT * FROM {self._table} ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
            self._last_occurrence = dict(last) if last is not None else None
            if self._settings.enabled:
                scheduler = AsyncIOScheduler(
                    timezone=UTC,
                    job_defaults={
                        "coalesce": True,
                        "max_instances": 1,
                        "misfire_grace_time": int(self._CATCH_UP_WINDOW.total_seconds()),
                    },
                )
                scheduler.add_job(self._run_if_due, self._trigger, id=f"nightly-{self._job_name}")
                due = self._due_occurrence(self._now())
                if due is not None and not self._already_succeeded(due):
                    scheduler.add_job(self._run_if_due, id=self._RETRY_JOB_ID)
                scheduler.start()
        except BaseException:
            connection.close()
            raise
        self._connection = connection
        self._scheduler = scheduler
        self._stopping = False

    async def stop(self, *, cancel_running: bool = False) -> None:
        self._stopping = True
        if self._scheduler is not None:
            self._scheduler.pause()
        if cancel_running and self._active_run is not None:
            self._active_run.cancel()
        # The APScheduler 3.x asyncio executor cancels in-flight jobs on shutdown.
        async with self._run_lock:
            try:
                if self._scheduler is not None:
                    scheduler, self._scheduler = self._scheduler, None
                    stopped = asyncio.Event()
                    scheduler.add_listener(lambda _: stopped.set(), EVENT_SCHEDULER_SHUTDOWN)
                    scheduler.shutdown()
                    await stopped.wait()
            finally:
                if self._connection is not None:
                    try:
                        self._flush_success(self._connection)
                    except sqlite3.Error:
                        _LOG.exception(
                            "Could not persist the completed nightly %s receipt before shutdown", self._job_name,
                        )
                    finally:
                        self._connection.close()
                        self._connection = None

    def status(self) -> dict:
        next_run = None
        if self._scheduler is not None and not self._stopping:
            next_run = min(
                (job.next_run_time.astimezone(UTC) for job in self._scheduler.get_jobs()), default=None,
            )
        settings = self._settings
        return {
            "enabled": settings.enabled,
            "schedule_time": settings.at.isoformat(timespec="seconds" if settings.at.second else "minutes"),
            "timezone": settings.timezone.key,
            "next_run_at": next_run.astimezone(settings.timezone).isoformat() if next_run else None,
            "last_occurrence": self._last_occurrence.copy() if self._last_occurrence else None,
        }

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    def _due_occurrence(self, now: datetime) -> datetime | None:
        earliest = now - self._CATCH_UP_WINDOW
        # Start one day earlier so CronTrigger sees any wall time skipped by a DST jump.
        due = self._trigger.get_next_fire_time(None, earliest - timedelta(days=1))
        while due is not None and due < earliest:
            due = self._trigger.get_next_fire_time(due, now)
        return due if due is not None and due <= now else None

    def _already_succeeded(self, occurrence: datetime) -> bool:
        last = self._last_occurrence
        return bool(last and last["night"] == occurrence.date().isoformat() and last["state"] == "succeeded")

    def _write_receipt(
        self, connection: sqlite3.Connection, occurrence: datetime, state: str, *,
        attempts: int = 0, detail: str | None = None,
    ) -> bool:
        with connection:
            receipt = connection.execute(
                f"""
                INSERT INTO {self._table} (night, scheduled_at, state, attempts, updated_at, detail)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(night) DO UPDATE SET
                    scheduled_at = excluded.scheduled_at,
                    state = excluded.state,
                    attempts = {self._table}.attempts + excluded.attempts,
                    updated_at = excluded.updated_at,
                    detail = excluded.detail
                WHERE {self._table}.state != 'succeeded'
                RETURNING *
                """,
                (
                    occurrence.date().isoformat(), occurrence.isoformat(), state, attempts,
                    self._now().isoformat(timespec="microseconds"), detail,
                ),
            ).fetchone()
        if receipt is not None:
            self._last_occurrence = dict(receipt)
        return receipt is not None

    def _flush_success(self, connection: sqlite3.Connection) -> None:
        if self._pending_success is None:
            return
        self._write_receipt(connection, self._pending_success, "succeeded")
        self._pending_success = None
        if self._scheduler is not None and self._scheduler.get_job(self._RETRY_JOB_ID) is not None:
            self._scheduler.remove_job(self._RETRY_JOB_ID)

    def _schedule_retry(self, occurrence: datetime | None) -> None:
        if self._scheduler is None or self._stopping:
            return
        next_run = self._now() + self._RETRY_DELAY
        if self._pending_success is None and (
            occurrence is None or next_run > occurrence.astimezone(UTC) + self._CATCH_UP_WINDOW
        ):
            return
        self._scheduler.add_job(
            self._run_if_due, "date", run_date=next_run, id=self._RETRY_JOB_ID,
            replace_existing=True, misfire_grace_time=None,
        )

    async def _run_if_due(self) -> None:
        if self._run_lock.locked():
            return
        async with self._run_lock:
            connection = self._connection
            if self._stopping or connection is None or self._scheduler is None:
                return
            occurrence = self._due_occurrence(self._now())
            try:
                self._flush_success(connection)
                if occurrence is None or self._already_succeeded(occurrence):
                    return
                if not self._is_idle():
                    if self._write_receipt(connection, occurrence, "deferred", detail="有对话或任务正在处理。"):
                        self._schedule_retry(occurrence)
                    return
                if not self._write_receipt(connection, occurrence, "running", attempts=1):
                    return

                detail = "夜间整理需要重试。"
                self._active_run = asyncio.current_task()
                try:
                    succeeded = await self._run()
                except asyncio.CancelledError:
                    if not self._stopping:
                        raise
                    self._write_receipt(connection, occurrence, "deferred", detail="应用退出，启动后可补跑。")
                    return
                except Exception as exc:
                    _LOG.exception("Nightly %s occurrence %s failed", self._job_name, occurrence.isoformat())
                    succeeded = False
                    detail = f"夜间整理遇到错误（{type(exc).__name__}）。"
                finally:
                    self._active_run = None
                if succeeded:
                    # Retain a finished callback's result if its receipt write must be retried.
                    self._pending_success = occurrence
                    self._flush_success(connection)
                else:
                    self._write_receipt(connection, occurrence, "failed", detail=detail)
                    self._schedule_retry(occurrence)
            except sqlite3.Error:
                _LOG.exception(
                    "Could not record nightly %s occurrence %s", self._job_name, occurrence or self._pending_success,
                )
                self._schedule_retry(occurrence)
