"""Tests for ProprioceptionStore read-only snapshots, legacy DB migration, and Dashboard collab API."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from urllib.request import urlopen

from human_agent.adapters.sleep.consolidator import SleepConsolidator
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.channels.scheduler import HeartbeatScheduler
from human_agent.contracts import (
    EventKind,
    LimbPlan,
    LimbStatusRecord,
    LimbStepSpec,
    NeuralEvent,
    SignalLamp,
)
from human_agent.core.bus import NerveBus
from human_agent.core.supervisor import SupervisorBrain
from human_agent.dashboard.api import DashboardServer


def _sample_plan(plan_id: str = "plan_board_demo", session_id: str = "sess_alpha") -> LimbPlan:
    return LimbPlan(
        plan_id=plan_id,
        user_request="更新登录接口返回 access_token 并对齐前端与单测",
        session_id=session_id,
        request_id="req_001",
        steps=[
            LimbStepSpec(
                step_id="backend",
                organ_id="organ_codex",
                instruction="修改后端登录接口返回 access_token",
                scope_paths=["human_agent/api/"],
                expected_result="code_change",
            ),
            LimbStepSpec(
                step_id="frontend",
                organ_id="organ_claude_code",
                instruction="更新前端登录表单并对齐字段",
                scope_paths=["web/src/components/"],
                expected_result="code_change",
            ),
            LimbStepSpec(
                step_id="verify",
                organ_id="organ_code_hands",
                instruction="运行认证相关单元测试",
                depends_on=["backend", "frontend"],
                scope_paths=["tests/"],
                expected_result="verify",
                verify_command="pytest tests/test_auth.py",
                on_failure_retry_step="backend",
                max_retries=1,
                read_only=True,
            ),
        ],
    )


class _DummyLLM:
    provider_name = "dummy"


class TestProprioceptionBoardApi(unittest.IsolatedAsyncioTestCase):
    def test_snapshot_notes_and_sync_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            store = SQLiteGraphStore(workspace / "brain.db")
            try:
                board = store.open_proprioception(workspace)
                plan = _sample_plan()
                board_path = Path(board.init_plan_board(plan))
                self.assertTrue(board_path.is_file())

                board.update_step_status(LimbStatusRecord(
                    plan.plan_id, "backend", "organ_codex", "completed",
                    branch_name="ha/plan_board_demo/backend",
                    scope_paths=["human_agent/api/"],
                    milestone_note="/api/login 返回 access_token",
                    attempt=1,
                    detail="已完成接口改动",
                    artifact_paths=["data/logs/diff.patch"],
                ))
                board.append_note(plan.plan_id, "backend · organ_codex", "/api/login 返回 access_token 与 expires_in")

                plans = board.list_plans(session_id="sess_alpha")
                self.assertEqual(len(plans), 1)
                self.assertEqual(plans[0].plan_id, plan.plan_id)
                self.assertEqual(plans[0].step_count, 3)
                self.assertEqual(plans[0].completed_count, 1)
                self.assertEqual(plans[0].note_count, 1)
                self.assertGreater(plans[0].board_bytes, 0)

                snap = board.get_board_snapshot(plan.plan_id)
                self.assertIsNotNone(snap)
                assert snap is not None
                self.assertTrue(snap.board_in_sync)
                self.assertEqual(len(snap.step_specs), 3)
                self.assertEqual(len(snap.steps), 3)
                self.assertEqual(len(snap.notes), 1)
                self.assertTrue(snap.notes[0].created_at)
                self.assertIn("access_token", snap.board_markdown)
                self.assertEqual(snap.board_path, ".human-agent/collab/plan_board_demo/board.md")

                # Removing disk projection should gracefully fall back and mark board_in_sync=False
                board_path.unlink()
                stale_snap = board.get_board_snapshot(plan.plan_id)
                assert stale_snap is not None
                self.assertFalse(stale_snap.board_in_sync)
                self.assertIn("access_token", stale_snap.board_markdown)
            finally:
                store.close()

    def test_legacy_sqlite_without_note_created_at_migrates_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            db_path = workspace / "legacy.db"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE limb_plans (
                    plan_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE limb_step_states (
                    plan_id TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    position INTEGER NOT NULL,
                    state_json TEXT NOT NULL,
                    PRIMARY KEY (plan_id, step_id)
                );
                CREATE TABLE limb_plan_notes (
                    seq INTEGER PRIMARY KEY,
                    plan_id TEXT NOT NULL,
                    organ_id TEXT NOT NULL,
                    note TEXT NOT NULL
                );
                INSERT INTO limb_plans VALUES (
                    'plan_legacy_1', 'completed',
                    '{"plan_id":"plan_legacy_1","user_request":"旧版编排","steps":[]}',
                    '2026-01-01T00:00:00Z'
                );
                INSERT INTO limb_plan_notes VALUES (1, 'plan_legacy_1', 'organ_codex', '旧版痕迹无时间戳');
                """
            )
            conn.commit()
            conn.close()

            store = SQLiteGraphStore(db_path)
            try:
                board = store.open_proprioception(workspace)
                snap = board.get_board_snapshot("plan_legacy_1")
                assert snap is not None
                self.assertEqual(len(snap.notes), 1)
                self.assertEqual(snap.notes[0].note, "旧版痕迹无时间戳")
                self.assertEqual(snap.notes[0].created_at, "")
            finally:
                store.close()

    async def test_dashboard_collab_http_endpoints_and_sse_board_event(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            store = SQLiteGraphStore(workspace / "brain.db")
            bus = NerveBus()
            brain = SupervisorBrain(store=store, bus=bus, llm=_DummyLLM())
            board = store.open_proprioception(workspace)
            conversations = store.open_conversations()
            conversations.create_session("sess_alpha", "联调测试")
            plan = _sample_plan()
            board.init_plan_board(plan)
            board.append_note(plan.plan_id, "backend · organ_codex", "契约已锁定")

            server = DashboardServer(
                bus=bus,
                store=store,
                brain=brain,
                consolidator=SleepConsolidator(store=store, bus=bus),
                scheduler=HeartbeatScheduler(bus=bus),
                host="127.0.0.1",
                port=0,
                workspace_dir=workspace,
                conversations=conversations,
                proprioception=board,
            )
            await server.start()
            try:
                base = f"http://127.0.0.1:{server.bound_port}"
                list_payload = await asyncio.to_thread(
                    lambda: json.loads(urlopen(f"{base}/api/collab/plans?session_id=sess_alpha").read().decode("utf-8"))
                )
                self.assertEqual(len(list_payload["plans"]), 1)
                self.assertEqual(list_payload["plans"][0]["plan_id"], plan.plan_id)

                detail_payload = await asyncio.to_thread(
                    lambda: json.loads(urlopen(f"{base}/api/collab/plans/{plan.plan_id}").read().decode("utf-8"))
                )
                self.assertEqual(detail_payload["board"]["plan_id"], plan.plan_id)
                self.assertEqual(len(detail_payload["board"]["notes"]), 1)
                self.assertEqual(detail_payload["board"]["notes"][0]["note"], "契约已锁定")

                # Verify SSE workspace client receives real-time board event
                reader, writer = await asyncio.open_connection("127.0.0.1", server.bound_port)
                try:
                    writer.write(
                        f"GET /api/workspace/events?session_id=sess_alpha HTTP/1.1\r\n"
                        f"Host: 127.0.0.1:{server.bound_port}\r\n\r\n".encode("utf-8")
                    )
                    await writer.drain()
                    # Read headers and initial snapshot frame
                    while True:
                        line = await asyncio.wait_for(reader.readline(), timeout=3.0)
                        if line.startswith(b"event: snapshot"):
                            await reader.readline()
                            await reader.readline()
                            break

                    board.append_note(plan.plan_id, "frontend · organ_claude_code", "已对齐字段")
                    await bus.publish(NeuralEvent(
                        EventKind.BOARD_UPDATED,
                        SignalLamp.GREEN,
                        "cerebellum",
                        {"plan_id": plan.plan_id, "session_id": "sess_alpha", "reason": "note_added", "step_id": "frontend"},
                    ))
                    # Drain event until we see event: board
                    event_name = ""
                    data_line = ""
                    for _ in range(10):
                        raw_line = (await asyncio.wait_for(reader.readline(), timeout=3.0)).decode("utf-8").strip()
                        if raw_line.startswith("event:"):
                            event_name = raw_line.removeprefix("event:").strip()
                        elif raw_line.startswith("data:") and event_name == "board":
                            data_line = raw_line.removeprefix("data:").strip()
                            break
                    self.assertEqual(event_name, "board")
                    pushed = json.loads(data_line)
                    self.assertEqual(pushed["plan_id"], plan.plan_id)
                    self.assertEqual(pushed["reason"], "note_added")
                    self.assertEqual(len(pushed["board"]["notes"]), 2)
                finally:
                    writer.close()
                    await writer.wait_closed()
            finally:
                await server.stop()
                store.close()


if __name__ == "__main__":
    unittest.main()
