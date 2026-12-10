"""Unit tests for workbench upgrades: session lifecycle, FTS search, task cancellation, and structured approvals."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from threading import RLock

from human_agent.adapters.storage.sqlite import SQLiteConversationStore, SQLiteGraphStore
from human_agent.contracts import (
    ActiveTaskItem,
    ChatApproval,
    ChatReply,
    ChatTurn,
    EventKind,
    NeuralEvent,
    OrganResult,
    OrganTicket,
    SignalLamp,
)
from human_agent.core.bus import NerveBus
from human_agent.core.supervisor import SupervisorBrain
from human_agent.dashboard.api import DashboardServer


class _DummyLLM:
    provider_name = "test-llm"
    review_enabled = False


class _SlowOrgan:
    organ_id = "slow_worker"
    display_name = "慢速专员"
    core_summary = "用于测试取消任务"
    skill_doc_path = None
    capability_profile = "workspace_inspect"
    trigger_cues = ("检查",)

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = False

    async def execute(self, ticket: OrganTicket) -> OrganResult:
        self.started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return OrganResult(ticket.task_id, self.organ_id, True, "done")


class WorkbenchUpgradesTest(unittest.TestCase):
    def test_legacy_workspace_db_migrates_pinned_and_reads_old_turns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "workspace.db"
            conn = sqlite3.connect(db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            # Simulate an older workspace_sessions table without the pinned column.
            conn.executescript(
                """
                CREATE TABLE workspace_sessions (
                    session_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_sequence INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE workspace_turns (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    state_json TEXT NOT NULL,
                    incomplete INTEGER NOT NULL DEFAULT 0,
                    pending_approvals INTEGER NOT NULL DEFAULT 0,
                    UNIQUE (session_id, request_id)
                );
                CREATE TABLE workspace_artifacts (
                    task_id TEXT NOT NULL,
                    file_index INTEGER NOT NULL,
                    path TEXT NOT NULL,
                    PRIMARY KEY (task_id, file_index)
                );
                CREATE TABLE workspace_context (
                    session_id TEXT PRIMARY KEY,
                    state_json TEXT NOT NULL
                );
                """
            )
            conn.execute(
                "INSERT INTO workspace_sessions (session_id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
                ("legacy-1", "旧会话标题", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z"),
            )
            legacy_turn = {
                "session_id": "legacy-1",
                "request_id": "req-legacy",
                "user_text": "帮我查一下季度报表",
                "created_at": "2026-01-01T00:00:01Z",
                "sequence": 1,
                "status": "replied",
                "error": None,
                "activation": None,
                "replies": [
                    {
                        "event_id": "ev1",
                        "text": "季度报表已经整理完成，营收同比增长 18%。",
                        "created_at": "2026-01-01T00:00:02Z",
                        "lamp": "yellow",
                    }
                ],
                "tasks": [],
                "approvals": [
                    {
                        "task_id": "ap1",
                        "organ_name": "代码专员",
                        "user_request": "改代码",
                        "instruction": "修改 api",
                        "reason": "需要确认",
                        "created_at": "2026-01-01T00:00:01Z",
                        "status": "approved",
                    }
                ],
            }
            conn.execute(
                "INSERT INTO workspace_turns (sequence, session_id, request_id, state_json, incomplete, pending_approvals) VALUES (?, ?, ?, ?, 0, 0)",
                (1, "legacy-1", "req-legacy", json.dumps(legacy_turn, ensure_ascii=False)),
            )
            conn.commit()

            store = SQLiteConversationStore(conn, RLock())
            sessions = store.list_sessions()
            self.assertEqual(len(sessions), 1)
            self.assertFalse(sessions[0].pinned)

            turns = store.list_turns("legacy-1", 10)
            self.assertEqual(len(turns), 1)
            self.assertEqual(turns[0].approvals[0].approval_kind, "generic")
            self.assertFalse(turns[0].approvals[0].allow_session_grant)
            self.assertEqual(turns[0].attachments, [])
            self.assertEqual(turns[0].metrics, {})

            # Test rename, pin sorting, search, and delete
            store.create_session("s2", "另一个会话")
            updated = store.update_session("legacy-1", title="已重命名季度复盘", pinned=True)
            self.assertIsNotNone(updated)
            assert updated is not None
            self.assertTrue(updated.pinned)
            self.assertEqual(updated.title, "已重命名季度复盘")

            ordered = store.list_sessions()
            self.assertEqual(ordered[0].session_id, "legacy-1")

            hits_title = store.search_sessions("季度复盘")
            self.assertEqual(hits_title[0]["session_id"], "legacy-1")
            self.assertEqual(hits_title[0]["match_type"], "title")

            hits_body = store.search_sessions("营收同比增长")
            self.assertEqual(hits_body[0]["session_id"], "legacy-1")
            self.assertEqual(hits_body[0]["match_type"], "message")

            self.assertTrue(store.delete_session("legacy-1"))
            self.assertIsNone(store.get_session("legacy-1"))
            conn.close()

    def test_cancel_running_task_and_session_approval_whitelist(self) -> None:
        async def run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                graph = SQLiteGraphStore(Path(tmp) / "brain.db")
                bus = NerveBus()
                brain = SupervisorBrain(bus, graph, _DummyLLM())  # type: ignore[arg-type]
                organ = _SlowOrgan()
                brain.register_organ(organ)  # type: ignore[arg-type]

                events: list[NeuralEvent] = []
                bus.tap(events.append)

                ticket = OrganTicket(
                    task_id="task_slow_1",
                    organ_id=organ.organ_id,
                    instruction="运行耗时检查",
                    user_request="帮我跑检查",
                    session_id="sess_1",
                    request_id="req_1",
                )
                brain._start_task(organ, ticket, "开始处理", "req_1")  # type: ignore[arg-type]
                await asyncio.wait_for(organ.started.wait(), timeout=2.0)

                res = brain.cancel_task("task_slow_1")
                self.assertTrue(res["ok"])
                self.assertEqual(res["status"], "cancelled")
                await asyncio.sleep(0.05)
                self.assertTrue(organ.cancelled)

                # Idempotent second cancel
                res2 = brain.cancel_task("task_slow_1")
                self.assertTrue(res2["ok"])
                self.assertEqual(res2["status"], "cancelled")

                # Verify approval feedback & session_rule whitelist
                held_ticket = OrganTicket(
                    task_id="task_hold_1",
                    organ_id=organ.organ_id,
                    instruction="rm -rf /tmp/demo",
                    user_request="删除文件",
                    session_id="sess_1",
                    request_id="req_2",
                )
                verdict = brain._spinal.check_or_hold(held_ticket, rule="destructive_delete")
                self.assertFalse(verdict.allowed)
                await brain._on_approval_resolved(
                    NeuralEvent(
                        kind=EventKind.APPROVAL_RESOLVED,
                        lamp=SignalLamp.RED,
                        source="human_chairman",
                        payload={
                            "task_id": "task_hold_1",
                            "approved": False,
                            "feedback": "不要删目录，只清理 .log 文件",
                            "grant_scope": "session_rule",
                        },
                    )
                )
                released = [ev for ev in events if ev.kind == EventKind.SPINAL_RELEASED and ev.payload.get("task_id") == "task_hold_1"]
                self.assertEqual(len(released), 1)
                self.assertEqual(released[0].payload.get("feedback"), "不要删目录，只清理 .log 文件")
                self.assertNotIn("destructive_delete", brain._session_approved_rules.get("sess_1", set()))

                graph.close()

        asyncio.run(run())

    def test_workspace_file_listing_filters_ignored_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "app.py").write_text("print(1)\n", encoding="utf-8")
            (root / ".git").mkdir()
            (root / ".git" / "config").write_text("", encoding="utf-8")
            (root / "node_modules").mkdir()
            (root / "node_modules" / "pkg.js").write_text("", encoding="utf-8")

            graph = SQLiteGraphStore(root / "brain.db")
            bus = NerveBus()
            brain = SupervisorBrain(bus, graph, _DummyLLM())  # type: ignore[arg-type]
            server = DashboardServer(
                bus=bus, store=graph, brain=brain,
                consolidator=None, scheduler=None, workspace_dir=root,  # type: ignore[arg-type]
            )
            files = server._list_workspace_files("", 30)
            paths = [item["path"] for item in files]
            self.assertIn("src/app.py", paths)
            self.assertFalse(any(p.startswith(".git") or p.startswith("node_modules") for p in paths))

            env_summary = server._environment_summary()
            self.assertEqual(env_summary["workspace_name"], root.name)
            self.assertIsNone(env_summary["git_branch"])
            graph.close()


if __name__ == "__main__":
    unittest.main()
