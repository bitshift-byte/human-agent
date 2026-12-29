"""Unit tests for POST /api/feedback and 30-day shadow delivery metrics/reporting."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from human_agent.adapters.storage.sqlite.shadow import SQLiteShadowStore
from human_agent.core.bus import NerveBus
from human_agent.core.cognition import ShadowDeliveryObserver
from human_agent.dashboard.api.routes_admin import _feedback_request

ROOT = Path(__file__).resolve().parents[1]


def _load_shadow_report_module():
    spec = importlib.util.spec_from_file_location("eval_shadow_report", ROOT / "scripts" / "eval_shadow_report.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeWriter:
    def __init__(self) -> None:
        self.chunks: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.chunks.append(data)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None

    def is_closing(self) -> bool:
        return False

    def response(self) -> tuple[int, dict]:
        raw = b"".join(self.chunks)
        head, _, body = raw.partition(b"\r\n\r\n")
        status = int(head.splitlines()[0].split()[1])
        return status, json.loads(body.decode("utf-8"))


class FeedbackEndpointTest(unittest.IsolatedAsyncioTestCase):
    def _make_server(self, *, tasks=None, experience=None, review_ok=True):
        bus = NerveBus()
        captured = []
        bus.tap(lambda ev: captured.append(ev))
        reviewed = []
        task_list = tasks if tasks is not None else [SimpleNamespace(task_id="task_1", status="completed")]
        turn = SimpleNamespace(tasks=task_list)
        exp_map = experience if experience is not None else {
            "task_1": [
                {"habit_id": "habit_a", "reviewable": True},
                {"habit_id": "habit_b", "reviewable": False},
            ]
        }

        class _Brain:
            def task_experience(self, tid: str):
                return exp_map.get(tid, [])

            def review_habit(self, tid: str, hid: str, outcome: str) -> bool:
                reviewed.append((tid, hid, outcome))
                return review_ok

        class _History:
            def get_turn(self, sid: str, rid: str):
                if sid == "sess_1" and rid == "req_1":
                    return turn
                return None

        server = SimpleNamespace(_brain=_Brain(), _history=_History(), _bus=bus)
        return server, reviewed, captured

    async def test_validation_errors(self) -> None:
        server, _, _ = self._make_server()
        cases = [
            ("GET", {}, 405),
            ("POST", {"session_id": "sess_1", "request_id": "req_1", "polarity": "meh"}, 400),
            ("POST", {"session_id": "bad id!", "request_id": "req_1", "polarity": "positive"}, 400),
            ("POST", {"session_id": "sess_1", "request_id": "missing", "polarity": "positive"}, 404),
            ("POST", {"session_id": "sess_1", "request_id": "req_1", "task_id": "nope", "polarity": "positive"}, 404),
        ]
        for method, payload, expected in cases:
            writer = _FakeWriter()
            await _feedback_request(server, writer, method, payload)  # type: ignore[arg-type]
            status, _ = writer.response()
            self.assertEqual(status, expected)

    async def test_positive_and_negative_feedback_wire_to_review_habit(self) -> None:
        server, reviewed, captured = self._make_server()
        w1 = _FakeWriter()
        await _feedback_request(
            server, w1, "POST",  # type: ignore[arg-type]
            {"session_id": "sess_1", "request_id": "req_1", "polarity": "positive", "note": "good"},
        )
        status, body = w1.response()
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["outcome"], "accepted")
        self.assertEqual(body["updated_habits"], [{"task_id": "task_1", "habit_id": "habit_a"}])
        self.assertEqual(body["skipped_habits"], [{"task_id": "task_1", "habit_id": "habit_b", "reason": "not_reviewable"}])
        self.assertEqual(reviewed, [("task_1", "habit_a", "accepted")])
        self.assertEqual(captured[-1].payload["reason"], "user_feedback")
        self.assertTrue(captured[-1].payload["has_note"])

        w2 = _FakeWriter()
        await _feedback_request(
            server, w2, "POST",  # type: ignore[arg-type]
            {"session_id": "sess_1", "request_id": "req_1", "task_id": "task_1", "polarity": "negative", "habit_id": "habit_a"},
        )
        status2, body2 = w2.response()
        self.assertEqual(status2, 200)
        self.assertEqual(body2["outcome"], "corrected")
        self.assertEqual(reviewed[-1], ("task_1", "habit_a", "corrected"))


class ShadowMetricsAndReportTest(unittest.TestCase):
    def test_empty_metrics(self) -> None:
        summary = ShadowDeliveryObserver.summarize_metrics(())
        self.assertEqual(summary["samples"], 0)
        self.assertIsNone(summary["first_pass_delta"])
        self.assertIsNone(summary["duration_delta_ms"])

    def test_mixed_buckets_and_cli_report(self) -> None:
        mod = _load_shadow_report_module()
        with tempfile.TemporaryDirectory() as tmp:
            missing = mod.build_shadow_report(Path(tmp) / "absent.db")
            self.assertFalse(missing["exists"])
            self.assertEqual(missing["count"], 0)

            db_path = Path(tmp) / "shadow.db"
            store = SQLiteShadowStore(db_path)
            try:
                obs = ShadowDeliveryObserver(enabled=True, store=store)
                obs.observe(
                    root_task_id="t1", session_id="s1", task_kind="code", organ_id="codex",
                    first_pass=True, duration_ms=1000.0, intuition_item_ids=("h1",), recorded_at=100.0,
                )
                obs.observe(
                    root_task_id="t2", session_id="s1", task_kind="code", organ_id="codex",
                    first_pass=True, duration_ms=1200.0, intuition_item_ids=("h1",), recorded_at=100.0 + 86400.0 * 2,
                )
                obs.observe(
                    root_task_id="t3", session_id="s2", task_kind="doc", organ_id="claude",
                    first_pass=False, failed_check_keys=("citation",), duration_ms=2000.0,
                    intuition_item_ids=(), recorded_at=100.0 + 86400.0 * 5,
                )
                obs.observe(
                    root_task_id="t4", session_id="s2", task_kind="doc", organ_id="claude",
                    first_pass=True, duration_ms=1600.0, intuition_item_ids=(), recorded_at=100.0 + 86400.0 * 10,
                )
                snap = obs.snapshot(min_samples=1)
                summary = snap["summary"]
                self.assertEqual(summary["samples"], 4)
                self.assertEqual(summary["session_count"], 2)
                self.assertEqual(summary["intuition_hit_rate"], 0.5)
                self.assertEqual(summary["with_intuition"]["first_pass_rate"], 1.0)
                self.assertEqual(summary["without_intuition"]["first_pass_rate"], 0.5)
                self.assertEqual(summary["first_pass_delta"], 0.5)
                self.assertEqual(summary["duration_delta_ms"], -700.0)
                self.assertEqual(summary["time_span_days"], 10.0)
            finally:
                store.close()

            report = mod.build_shadow_report(db_path, min_samples=1)
            self.assertTrue(report["exists"])
            self.assertEqual(report["count"], 4)
            text = mod.format_report(report)
            self.assertIn("With intuition:", text)
            self.assertIn("Delta (with - without):", text)
            self.assertIn("citation:", text)


if __name__ == "__main__":
    unittest.main()
