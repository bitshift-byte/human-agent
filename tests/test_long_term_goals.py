"""Long-term planning is scoped to confirmed steps and real task evidence."""

import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.bootstrap import assemble_system
from human_agent.contracts import (
    ActionType, BrainDecision, ChatTurn, GoalPlan, OrganResult, VerifiedFile, SemanticReview,
)
from human_agent.core.goals import GoalManager, GoalConflict


def proposal():
    return GoalPlan.model_validate({"steps": [
        {"instruction": "整理第一份材料到 a.md", "acceptance": "首份记录含蓝杉", "artifact": "a.md", "contains": "蓝杉"},
        {"instruction": "核对 a.md 并给出结论", "acceptance": "给出可复查的结论"},
    ]})


class GoalStateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Path(self.directory.name) / "brain.db"
        store = SQLiteGraphStore(self.db)
        self.addCleanup(store.close)
        self.history = store.open_conversations()
        for s in ("a", "b"):
            self.history.create_session(s)
        self.planner = AsyncMock()
        self.planner.propose_goal.return_value = proposal()
        self.manager = GoalManager(self.history, self.planner, "one")
        self.goal = await self.manager.change("a", {"action": "create", "title": "蓝杉调研"})

    async def act(self, action, goal=None, **kwargs):
        g = goal or self.goal
        return await self.manager.change("a", {"action": action, "goal_id": g.goal_id, "revision": g.revision, **kwargs})

    async def test_stale_duplicate_cannot_dispatch_or_overwrite_other_sessions(self):
        running = await self.act("run")
        self.assertTrue(running.inflight)
        with self.assertRaises(GoalConflict):
            await self.act("run")
        with self.assertRaises(ValueError):
            await self.act("replan", running)
        other = GoalManager(self.history, self.planner, "two")
        self.assertEqual(other.list("a"), [])
        self.assertEqual(self.manager.list("b"), [])
        self.assertIsNone(self.manager.observe(ChatTurn("b", running.inflight, "nothing", status="failed")))
        self.assertEqual(self.manager.list("a")[0], running)
        self.history.delete_session("a")
        self.history.create_session("a")
        self.assertEqual(self.manager.list("a"), [])

    async def test_goal_ticket_does_not_treat_future_paths_or_own_output_as_sources(self):
        from human_agent.adapters.subagent_runtime.langgraph_runner.targets import required_sources, output_paths
        plan = {"action": "create", "title": "读 src.txt 和 next.txt，生成 card-a.md 和 card-b.md",
                "steps": [{"instruction": "读 src.txt，生成 card-a.md", "artifact": "card-a.md",
                           "acceptance": "card-a.md 包含原始日期", "contains": "日期"}]}
        goal = await self.manager.change("a", plan)
        running = await self.act("run", goal)
        text = self.manager.turn(running).user_text
        self.assertEqual(required_sources("src.txt", text), {"src.txt"})
        self.assertEqual(output_paths(text), {"card-a.md"})
        self.assertNotIn("next.txt", text)

    async def test_planner_cannot_write_into_recreated_session(self):
        async def delayed(*args):
            self.history.delete_session("a")
            self.history.create_session("a")
            return proposal()
        self.planner.propose_goal.side_effect = delayed
        with self.assertRaises(GoalConflict):
            await self.manager.change("a", {"action": "create", "title": "旧目标"})
        self.assertFalse(self.manager.list("a"))

    async def test_restart_between_steps_clears_auto_flag(self):
        running = await self.act("run_all")
        self.manager._advance(running, running.current, "已核对")
        self.manager.recover()
        recovered = self.manager.list("a")[0]
        self.assertFalse(recovered.auto)
        self.assertEqual(recovered.current.status, "ready")

    async def test_restart_blocks_interrupted_dispatch_and_retry_uses_a_new_id(self):
        running = await self.act("run_all")
        with_store = SQLiteGraphStore(self.db)
        self.addCleanup(with_store.close)
        reopened = GoalManager(with_store.open_conversations(), self.planner, "one")
        reopened.recover()
        blocked = reopened.list("a")[0]
        self.assertEqual(blocked.status, "blocked")
        self.assertFalse(blocked.auto)
        retry = await self.act("run", blocked)
        self.assertNotEqual(retry.inflight, running.inflight)
        self.assertIsNone(reopened.observe(ChatTurn("a", running.inflight, "old", status="replied")))

    async def test_claim_is_not_delivery_completed_prefix_survives_revision(self):
        running = await self.act("run_all")
        review = self.manager.observe(ChatTurn("a", running.inflight, "claim", status="replied"))
        self.assertEqual(review.steps[0].status, "review")
        self.assertFalse(review.auto)
        done = await self.act("accept", review)
        self.assertEqual(done.steps[0].evidence, "用户已验收")
        self.planner.propose_goal.return_value = GoalPlan.model_validate({"steps": [
            {"instruction": "改为核对日期", "acceptance": "日期无遗漏"}]})
        new = await self.act("replan", done, note="只核对日期")
        self.assertEqual(new.steps[0], done.steps[0])
        self.assertEqual(new.steps[1].instruction, "改为核对日期")
        self.assertFalse(new.auto)
        paused = await self.act("pause", new)
        with self.assertRaises(ValueError):
            await self.act("run", paused)
        active = await self.act("resume", paused)
        self.assertEqual((await self.act("cancel", active)).status, "cancelled")

    async def test_invalid_or_privileged_plan_fields_do_not_authorize_execution(self):
        for extra in ({"approved": True}, {"status": "done"}, {"artifact": "../escape"}, {"artifact": "/private/key"}):
            with self.assertRaises(ValueError):
                GoalPlan.model_validate({"steps": [{"instruction": "整理", "acceptance": "核对", **extra}]})
        with self.assertRaises(ValueError):
            await self.act("accept")
        self.assertEqual(self.history.list_turns("a", 20), [])


class GoalHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            self.b = assemble_system(Path(self.tmp.name), port=0)
        self.b.bus.start()
        url = await self.b.dashboard.start()
        self.client = httpx.AsyncClient(base_url=url, trust_env=False)
        self.addAsyncCleanup(self.shutdown)
        await self.client.post("/api/sessions", json={"session_id": "study"})
        self.url = "/api/goals?session_id=study"
        self.b.brain._llm.propose_goal = AsyncMock(return_value=proposal())
        self.b.brain._llm.decide = AsyncMock(side_effect=[
            BrainDecision(ActionType.DISPATCH_ORGAN, "开始整理", target_organ="organ_code_hands",
                          organ_instruction="整理材料到 a.md", expected_result="file"),
            BrainDecision(ActionType.REPLY_NOW, "已经核对。"),
        ])

    async def shutdown(self):
        await self.client.aclose()
        await self.b.dashboard.stop()
        await self.b.bus.stop()
        await self.b.brain.stop()
        self.b.telemetry.close()
        self.b.store.close()

    async def post(self, action, goal=None):
        data = {"action": action, "title": "蓝杉调研"} if not goal else {
            "action": action, "goal_id": goal["goal_id"], "revision": goal["revision"]}
        reply = await self.client.post(self.url, json=data)
        self.assertEqual(reply.status_code, 200, reply.text)
        return reply.json()["goals"][0]

    async def wait_state(self, status):
        async with asyncio.timeout(5):
            while True:
                current = (await self.client.get(self.url)).json()["goals"][0]
                if current["status"] == status:
                    return current
                await asyncio.sleep(.015)

    async def test_verified_file_advances_once_then_waits_for_user_review(self):
        async def write(ticket):
            path = Path(self.tmp.name) / "a.md"
            path.write_text("蓝杉材料")
            digest = self.b.brain.goals.review.verifier.digest("a.md")
            return OrganResult(ticket.task_id, ticket.organ_id, True, "文件已生成", artifact_paths=["a.md"],
                               file_readback=lambda: VerifiedFile("a.md", digest, ("蓝杉材料",)))
        self.b.brain._llm.scrutinize = AsyncMock(return_value=SemanticReview(
            status="passed", detail="原文要求已满足", references=[{"document":"draft","line":1}]))
        with patch.object(self.b.brain._organs["organ_code_hands"], "execute", side_effect=write):
            response = await self.client.post(self.url, json={"action":"create","title":"蓝杉调研","semantic_review":True})
            goal = response.json()["goals"][0]
            self.assertEqual(goal["status"], "active")
            await self.post("run_all", goal)
            state = await self.wait_state("blocked")
            self.assertEqual([s["status"] for s in state["steps"]], ["done", "review"])
            self.assertEqual(len((await self.client.get("/api/sessions/study")).json()["turns"]), 2)
            self.assertEqual((await self.post("accept", state))["status"], "completed")

    async def test_model_proposals_are_not_user_preferences_or_scheduled_actions(self):
        self.b.brain._llm.decide = AsyncMock(return_value=BrainDecision(ActionType.MANAGE_SCHEDULE, "已创建"))
        url = self.url
        data = {"action": "create", "title": "研究数据存储", "steps": [
            {"instruction": "数据库改用 PostgreSQL，先写迁移评估", "acceptance": "仅输出计划"}]}
        row = (await self.client.post(url, json=data)).json()["goals"][0]
        with patch.object(self.b.brain, "_reflect_choices") as choices, patch.object(
            self.b.brain, "_schedule_memory_ingest",
        ) as ingest, patch.object(self.b.brain, "_execute_schedule_action") as schedule:
            await self.post("run", row)
            blocked = await self.wait_state("blocked")
            self.assertEqual(blocked["steps"][0]["status"], "blocked")
            choices.assert_not_called()
            ingest.assert_not_called()
            schedule.assert_not_called()

    async def test_bad_readback_stops_automatic_progress(self):
        async def mismatch(ticket):
            return OrganResult(ticket.task_id, ticket.organ_id, True, "声称完成", artifact_paths=["a.md"],
                               file_readback=lambda: VerifiedFile("a.md", "abc", ("另一份材料",)))
        with patch.object(self.b.brain._organs["organ_code_hands"], "execute", side_effect=mismatch):
            goal = await self.post("create")
            await self.post("run_all", goal)
            state = await self.wait_state("blocked")
            self.assertEqual(state["steps"][0]["status"], "blocked")
            self.assertEqual(self.b.brain._llm.decide.await_count, 1)
            stats = self.b.brain.dynamic_organs.routing.stats()
            self.assertFalse(any(s.successes for s in stats))
