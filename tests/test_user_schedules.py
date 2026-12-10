"""Tests for user-configurable Cron schedules, SpinalGuard safety, and HTTP CRUD."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import httpx

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.bootstrap import assemble_system
from human_agent.channels.scheduler import UserScheduleManager
from human_agent.contracts import ActionType, BrainDecision, EventKind, OrganResult, OrganTicket, UserScheduleSpec
from human_agent.core.bus import NerveBus
from human_agent.core.spinal_guard import SpinalGuard
from human_agent.core.supervisor import SupervisorBrain


class _FakeLLM:
    def __init__(self, decision: BrainDecision) -> None:
        self._decision = decision

    async def decide(self, snapshot) -> BrainDecision:
        return self._decision

    async def review_organ_result(self, snapshot, packet) -> dict:
        return {"action": "reply", "reply": packet.one_line_summary}


class _CountingOrgan:
    organ_id = "organ_code_hands"
    display_name = "代码手"
    trigger_cues = ["代码"]
    core_summary = "执行工作区指令"
    skill_doc_path = None

    def __init__(self) -> None:
        self.runs = 0

    async def execute(self, ticket: OrganTicket) -> OrganResult:
        self.runs += 1
        return OrganResult(ticket.task_id, self.organ_id, True, "ok")


class UserScheduleTests(unittest.IsolatedAsyncioTestCase):
    async def test_schedule_persistence_restart_receipt_and_spinal_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "brain.db"
            graph = SQLiteGraphStore(db_path)
            convs = graph.open_conversations()
            bus = NerveBus()

            mgr1 = UserScheduleManager(db_path=db_path, bus=bus, conversations=convs)
            with self.assertRaises(ValueError):
                mgr1.upsert_schedule(UserScheduleSpec("bad_cron", "Bad", "hi", "not a cron"))
            with self.assertRaises(ValueError):
                mgr1.upsert_schedule(UserScheduleSpec("bad_tz", "Bad", "hi", "0 9 * * *", timezone="Mars/Phobos"))

            saved = mgr1.upsert_schedule(UserScheduleSpec(
                schedule_id="daily_cleanup_check",
                name="Danger Check",
                prompt="清理临时目录 rm -rf /tmp/scheduled_test",
                cron_expr="0 9 * * 1-5",
                timezone="Asia/Shanghai",
            ))
            self.assertEqual(saved.run_count, 0)
            mgr1.close()

            # Reopen across restart and wire to real SupervisorBrain + SpinalGuard
            holds: list[dict] = []

            async def _collect_hold(ev) -> None:
                holds.append(dict(ev.payload))

            bus2 = NerveBus()
            bus2.subscribe(EventKind.SPINAL_HOLD, _collect_hold)
            mgr2 = UserScheduleManager(db_path=db_path, bus=bus2, conversations=convs)
            organ = _CountingOrgan()
            brain = SupervisorBrain(
                bus=bus2,
                store=graph,
                llm=_FakeLLM(BrainDecision(
                    ActionType.DISPATCH_ORGAN, "交给双手", target_organ=organ.organ_id,
                    organ_instruction="rm -rf /tmp/scheduled_test", expected_result="command",
                )),
                spinal_guard=SpinalGuard(),
                conversations=convs,
            )
            brain.register_organ(organ)
            bus2.start()
            mgr2.start()
            try:
                loaded = mgr2.list_schedules()
                self.assertEqual(len(loaded), 1)
                self.assertIsNotNone(loaded[0].next_run_at)

                ran = await mgr2.trigger_now("daily_cleanup_check")
                self.assertEqual(ran.run_count, 1)
                self.assertEqual(ran.last_status, "triggered")
                await bus2.drain_until_idle()

                # Destructive command in scheduled prompt must still trigger SPINAL_HOLD and never execute
                self.assertEqual(len(holds), 1)
                self.assertEqual(organ.runs, 0)
            finally:
                await mgr2.stop()
                await brain.stop()
                await bus2.stop()
                graph.close()

    async def test_dashboard_http_schedule_crud_and_trigger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = assemble_system(root, db_path=root / "brain.db", port=0, include_user_skills=False)
            assert app.dashboard is not None
            assert app.user_schedules is not None
            app.bus.start()
            if hasattr(app.user_schedules, "start"):
                app.user_schedules.start()
            await app.dashboard.start()
            base_url = f"http://127.0.0.1:{app.dashboard.bound_port}"
            try:
                async with httpx.AsyncClient(trust_env=False, base_url=base_url) as client:
                    create_resp = await client.post("/api/schedules", json={
                        "schedule_id": "morning_brief",
                        "name": "Morning Brief",
                        "cron_expr": "30 8 * * 1-5",
                        "prompt": "汇报今日待办",
                        "deliver_to_im": True,
                    })
                    self.assertEqual(create_resp.status_code, 201)
                    self.assertTrue(create_resp.json()["schedule"]["enabled"])

                    list_resp = await client.get("/api/schedules")
                    self.assertEqual(list_resp.status_code, 200)
                    self.assertEqual(len(list_resp.json()["schedules"]), 1)

                    patch_resp = await client.patch("/api/schedules/morning_brief", json={"enabled": False})
                    self.assertEqual(patch_resp.status_code, 200)
                    self.assertFalse(patch_resp.json()["schedule"]["enabled"])

                    trig_resp = await client.post("/api/schedules/morning_brief/trigger")
                    self.assertEqual(trig_resp.status_code, 200)
                    self.assertEqual(trig_resp.json()["schedule"]["run_count"], 1)

                    del_resp = await client.delete("/api/schedules/morning_brief")
                    self.assertEqual(del_resp.status_code, 200)
                    self.assertEqual((await client.get("/api/schedules")).json()["schedules"], [])
            finally:
                await app.dashboard.stop()
                if hasattr(app.user_schedules, "stop"):
                    await app.user_schedules.stop()
                await app.bus.stop()
                app.store.close()


if __name__ == "__main__":
    unittest.main()
