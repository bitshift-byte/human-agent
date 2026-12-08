from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from human_agent.channels import scheduler


class TestNightlySettings(unittest.TestCase):
    def test_default_schedule(self) -> None:
        self.assertTrue(hasattr(scheduler, "NightlySettings"), "Nightly settings are missing")
        settings = scheduler.NightlySettings.from_env({})

        self.assertTrue(settings.enabled)
        self.assertEqual(settings.at, time(3))
        self.assertEqual(settings.timezone, ZoneInfo("Asia/Shanghai"))

    def test_explicit_schedule_accepts_seconds(self) -> None:
        settings = scheduler.NightlySettings.from_env({
            "HUMAN_AGENT_SLEEP_ENABLED": "off",
            "HUMAN_AGENT_SLEEP_TIME": "01:02:03",
            "HUMAN_AGENT_TIMEZONE": "UTC",
        })

        self.assertFalse(settings.enabled)
        self.assertEqual(settings.at, time(1, 2, 3))
        self.assertEqual(settings.timezone, ZoneInfo("UTC"))

    def test_invalid_configuration_names_the_setting(self) -> None:
        for name, value in (
            ("HUMAN_AGENT_SLEEP_TIME", "25:00"),
            ("HUMAN_AGENT_SLEEP_TIME", "0300"),
            ("HUMAN_AGENT_TIMEZONE", "Area/Invalid"),
            ("HUMAN_AGENT_SLEEP_ENABLED", "maybe"),
        ):
            with self.subTest(name=name, value=value):
                with self.assertRaisesRegex(ValueError, name):
                    scheduler.NightlySettings.from_env({name: value})


class TestNightlyScheduler(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / "brain.db"

    def make_scheduler(self, run, *, settings=None, is_idle=lambda: True):
        nightly = scheduler.NightlyScheduler(
            settings or scheduler.NightlySettings(), db_path=self.db_path, run=run, is_idle=is_idle,
        )
        self.addAsyncCleanup(nightly.stop)
        return nightly

    async def test_restart_catches_up_once_inside_window_using_existing_database(self) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute("CREATE TABLE legacy_data (name TEXT)")
            conn.execute("INSERT INTO legacy_data VALUES ('retained')")

        called = asyncio.Event()
        invocations = 0

        async def run() -> bool:
            nonlocal invocations
            invocations += 1
            called.set()
            return True

        # 04:00 on Dec 5 in the configured timezone, while the UTC date is Dec 4.
        now = datetime(2026, 12, 4, 20, tzinfo=UTC)
        with patch.object(scheduler.NightlyScheduler, "_now", return_value=now):
            first = self.make_scheduler(run)
            first.start()
            await asyncio.wait_for(called.wait(), timeout=2)
            self.assertEqual(first.status()["last_occurrence"]["state"], "succeeded")
            await first.stop()

            reopened = self.make_scheduler(run)
            reopened.start()
            await reopened._run_if_due()
            receipt = reopened.status()["last_occurrence"]
            self.assertEqual(receipt["night"], "2026-12-05")
            self.assertEqual(receipt["attempts"], 1)
            self.assertEqual(invocations, 1)

        with closing(sqlite3.connect(self.db_path)) as conn:
            self.assertEqual(conn.execute("SELECT name FROM legacy_data").fetchone(), ("retained",))

    async def test_desktop_shutdown_cancels_a_slow_nightly_job_and_preserves_retry(self) -> None:
        started = asyncio.Event()

        async def slow_model() -> bool:
            started.set()
            await asyncio.Event().wait()
            return True

        async def recovered_model() -> bool:
            return True

        now = datetime(2026, 12, 4, 20, tzinfo=UTC)
        with patch.object(scheduler.NightlyScheduler, "_now", return_value=now):
            first = self.make_scheduler(slow_model)
            first.start()
            await asyncio.wait_for(started.wait(), 2)
            await asyncio.wait_for(first.stop(cancel_running=True), 2)
            self.assertEqual(first.status()["last_occurrence"]["state"], "deferred")
            reopened = self.make_scheduler(recovered_model)
            reopened.start()
            await reopened._run_if_due()
            receipt = reopened.status()["last_occurrence"]
            self.assertEqual((receipt["state"], receipt["attempts"]), ("succeeded", 2))

    async def test_restart_outside_window_skips_expired_occurrence(self) -> None:
        async def run() -> bool:
            self.fail("An expired occurrence must not invoke the callback")

        nightly = self.make_scheduler(run)
        now = datetime(2026, 12, 5, 1, 1, tzinfo=UTC)  # 09:01 local
        with patch.object(scheduler.NightlyScheduler, "_now", return_value=now):
            nightly.start()
            await nightly._run_if_due()
            self.assertIsNone(nightly.status()["last_occurrence"])

    async def test_catch_up_uses_cron_fire_instant_across_daylight_saving_gap(self) -> None:
        async def run() -> bool:
            return True

        settings = scheduler.NightlySettings(at=time(2, 30), timezone=ZoneInfo("America/New_York"))
        nightly = self.make_scheduler(run, settings=settings)
        # Cron fires this skipped wall time at 07:30 UTC, with one second of catch-up remaining.
        now = datetime(2026, 3, 8, 13, 29, 59, tzinfo=UTC)
        with patch.object(scheduler.NightlyScheduler, "_now", return_value=now):
            nightly.start()
            await nightly._run_if_due()
            await nightly.stop()

        receipt = nightly.status()["last_occurrence"]
        self.assertIsNotNone(receipt)
        self.assertEqual(receipt["state"], "succeeded")
        self.assertEqual(datetime.fromisoformat(receipt["scheduled_at"]), datetime(2026, 3, 8, 7, 30, tzinfo=UTC))

    async def test_retry_after_incomplete_callback_is_durable(self) -> None:
        async def incomplete() -> bool:
            return False

        async def complete() -> bool:
            return True

        now = datetime(2026, 12, 4, 20, tzinfo=UTC)
        with patch.object(scheduler.NightlyScheduler, "_now", return_value=now):
            first = self.make_scheduler(incomplete)
            first.start()
            await first._run_if_due()
            failed = first.status()["last_occurrence"]
            self.assertEqual(failed["state"], "failed")
            self.assertEqual(failed["attempts"], 1)
            await first.stop()

        with patch.object(scheduler.NightlyScheduler, "_now", return_value=now + timedelta(minutes=2)):
            reopened = self.make_scheduler(complete)
            reopened.start()
            await reopened._run_if_due()
            recovered = reopened.status()["last_occurrence"]
            self.assertEqual(recovered["attempts"], 2)
            self.assertEqual(recovered["state"], "succeeded")

    async def test_failed_receipt_write_retries_without_running_callback_again(self) -> None:
        callbacks = 0

        async def run() -> bool:
            nonlocal callbacks
            callbacks += 1
            return True

        nightly = self.make_scheduler(run)
        now = datetime(2026, 12, 4, 20, tzinfo=UTC)
        with patch.object(scheduler.NightlyScheduler, "_now", return_value=now):
            nightly.start()
            real_write = nightly._write_receipt

            def fail_success_write(connection, occurrence, state, **fields):
                if state == "succeeded":
                    raise sqlite3.OperationalError("database is locked")
                return real_write(connection, occurrence, state, **fields)

            with patch.object(nightly, "_write_receipt", side_effect=fail_success_write):
                with self.assertLogs("human_agent.channels.scheduler.nightly", level="ERROR"):
                    await nightly._run_if_due()
            await nightly._run_if_due()

        self.assertEqual(callbacks, 1)
        self.assertEqual(nightly.status()["last_occurrence"]["state"], "succeeded")

    async def test_pending_success_retries_after_fresh_execution_cutoff(self) -> None:
        callbacks = 0

        async def run() -> bool:
            nonlocal callbacks
            callbacks += 1
            return True

        nightly = self.make_scheduler(run)
        now = datetime(2026, 12, 5, 0, 59, 30, tzinfo=UTC)
        with patch.object(scheduler.NightlyScheduler, "_now", return_value=now) as clock:
            nightly.start()
            real_write = nightly._write_receipt

            def fail_success_write(connection, occurrence, state, **fields):
                if state == "succeeded":
                    raise sqlite3.OperationalError("database is locked")
                return real_write(connection, occurrence, state, **fields)

            with patch.object(nightly, "_write_receipt", side_effect=fail_success_write):
                with self.assertLogs("human_agent.channels.scheduler.nightly", level="ERROR"):
                    await nightly._run_if_due()
                retry = now + timedelta(minutes=1)
                self.assertEqual(datetime.fromisoformat(nightly.status()["next_run_at"]), retry)
                clock.return_value = retry
                with self.assertLogs("human_agent.channels.scheduler.nightly", level="ERROR"):
                    await nightly._run_if_due()
                retry += timedelta(minutes=1)
                self.assertEqual(datetime.fromisoformat(nightly.status()["next_run_at"]), retry)
                clock.return_value = retry
            await nightly._run_if_due()
            await nightly.stop()

        self.assertEqual(callbacks, 1)
        self.assertEqual(nightly.status()["last_occurrence"]["state"], "succeeded")

    async def test_jobs_share_database_and_keep_independent_receipts(self) -> None:
        calls = []

        async def sleep() -> bool:
            calls.append("sleep")
            return True

        async def archive() -> bool:
            calls.append("peer_archive")
            return calls.count("peer_archive") > 1

        now = datetime(2026, 12, 4, 20, tzinfo=UTC)
        with patch.object(scheduler.NightlyScheduler, "_now", return_value=now):
            sleep_job = self.make_scheduler(sleep)
            peer_job = scheduler.NightlyScheduler(
                scheduler.NightlySettings(), db_path=self.db_path, run=archive,
                is_idle=lambda: True, job_name="peer_archive",
            )
            self.addAsyncCleanup(peer_job.stop)
            sleep_job.start()
            peer_job.start()
            await sleep_job._run_if_due()
            await peer_job._run_if_due()
            self.assertEqual(sleep_job.status()["last_occurrence"]["state"], "succeeded")
            self.assertEqual(peer_job.status()["last_occurrence"]["state"], "failed")
            await peer_job.stop()
            await sleep_job.stop()

            sleep_job.start()
            peer_job.start()
            await sleep_job._run_if_due()
            await peer_job._run_if_due()
            self.assertEqual(peer_job.status()["last_occurrence"]["state"], "succeeded")
            self.assertEqual(peer_job.status()["last_occurrence"]["attempts"], 2)

        self.assertEqual(calls, ["sleep", "peer_archive", "peer_archive"])
        with closing(sqlite3.connect(self.db_path)) as conn:
            self.assertEqual(
                conn.execute("SELECT state, attempts FROM nightly_occurrences").fetchone(),
                ("succeeded", 1),
            )
            self.assertEqual(
                conn.execute("SELECT state, attempts FROM nightly_peer_archive_occurrences").fetchone(),
                ("succeeded", 2),
            )

    async def test_cron_defers_until_idle_and_retries_failure(self) -> None:
        now = datetime.now(UTC)
        scheduled = (now + timedelta(seconds=2)).time().replace(microsecond=0)
        settings = scheduler.NightlySettings(at=scheduled, timezone=ZoneInfo("UTC"))
        complete = asyncio.Event()
        checked_states = []
        callbacks = 0

        def is_idle() -> bool:
            receipt = nightly.status()["last_occurrence"]
            checked_states.append(receipt["state"] if receipt else None)
            return len(checked_states) > 1

        async def run() -> bool:
            nonlocal callbacks
            callbacks += 1
            if callbacks == 1:
                return False
            complete.set()
            return True

        with patch.object(scheduler.NightlyScheduler, "_RETRY_DELAY", timedelta(milliseconds=100)):
            nightly = self.make_scheduler(run, settings=settings, is_idle=is_idle)
            nightly.start()
            expected = (now + timedelta(seconds=2)).replace(microsecond=0)
            self.assertEqual(datetime.fromisoformat(nightly.status()["next_run_at"]), expected)
            await asyncio.wait_for(complete.wait(), timeout=5)
            self.assertEqual(checked_states, [None, "deferred", "failed"])
            self.assertEqual(nightly.status()["last_occurrence"]["attempts"], 2)
            self.assertEqual(nightly.status()["last_occurrence"]["state"], "succeeded")

    async def test_stop_waits_for_running_callback_and_persists_result(self) -> None:
        running = asyncio.Event()
        finish = asyncio.Event()

        async def run() -> bool:
            running.set()
            await finish.wait()
            return True

        with patch.object(scheduler.NightlyScheduler, "_now", return_value=datetime(2026, 12, 4, 20, tzinfo=UTC)):
            nightly = self.make_scheduler(run)
            nightly.start()
            try:
                await asyncio.wait_for(running.wait(), timeout=2)
                self.assertEqual(nightly.status()["last_occurrence"]["state"], "running")
                stopping = asyncio.create_task(nightly.stop())
                await asyncio.sleep(0)
                self.assertFalse(stopping.done())
            finally:
                finish.set()
            await asyncio.wait_for(stopping, timeout=2)
            self.assertIsNone(nightly.status()["next_run_at"])
            self.assertEqual(nightly.status()["last_occurrence"]["state"], "succeeded")


if __name__ == "__main__":
    unittest.main()
