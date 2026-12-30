"""Publication must use this task's reviewed draft and stop on changed state."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.adapters.verified_delivery import StagedDelivery
from human_agent.contracts import OrganResult, OrganTicket, SemanticReview, VerifiedFile
from human_agent.core.goals import DeliveryReview, GoalManager


class Boundaries(unittest.IsolatedAsyncioTestCase):
    async def prepare(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "source.txt").write_text("蓝杉简讯")
        graph = SQLiteGraphStore(self.root / "brain.db")
        self.addCleanup(graph.close)
        history = graph.open_conversations()
        history.create_session("s")
        publisher = StagedDelivery(self.root)
        review = DeliveryReview(history, "p", AcceptanceVerifier(self.root), publisher, repairs_enabled=True)
        planner = AsyncMock()
        planner.scrutinize.return_value = SemanticReview(
            status="passed", detail="标题与来源相符。",
            references=[{"document": "draft", "line": 1}, {"document": "source.txt", "line": 1}],
        )
        self.goals = GoalManager(history, planner, "p", review)
        step = dict(instruction="读取 source.txt 生成标题", acceptance="核对来源", artifact="report.md")
        goal = await self.goals.change("s", dict(action="create", title="报告", semantic_review=True, steps=[step]))
        goal = await self.goals.change("s", dict(action="run", goal_id=goal.goal_id,
                                                  revision=goal.revision, allow_repair=True))
        turn = self.goals.turn(goal)
        history.add_turn(turn)
        self.ticket = self.goals.prepare(OrganTicket(
            "task", "organ_search_eyes", turn.user_text, session_id="s", request_id=turn.request_id,
            expected_result="file", goal_step=True,
        ))
        receipts = {}
        with publisher.scope(self.ticket.requirements):
            tools = {t.name: t for t in build_workspace_tools(self.root, write_receipts=receipts)}
            await tools["write_workspace_file"].ainvoke({"rel_path": "report.md", "content": "蓝杉简讯"})
        self.result = OrganResult("task", self.ticket.organ_id, True, "已暂存", artifact_paths=["report.md"],
                                  file_readback=receipts["report.md"])
        self.semantic = await self.goals.scrutinize(self.ticket, self.result)

    async def test_stop_signal(self):
        for attr in ("approval_denied", "needs_input", "spinal_violation", "success"):
            await self.prepare()
            setattr(self.result, attr, attr != "success")
            with self.assertRaises(ValueError):
                self.goals.assess(self.ticket, self.result, semantic=self.semantic)
            self.assertFalse((self.root / "report.md").exists())

    async def test_changed_readback(self):
        await self.prepare()
        publisher = self.goals.review.publisher
        original = publisher.publish

        def changed(*args):
            reader = original(*args)
            moments = iter([reader(), VerifiedFile("report.md", "0" * 64, ())])
            return lambda: next(moments)

        with patch.object(publisher, "publish", changed):
            report = self.goals.assess(self.ticket, self.result, semantic=self.semantic)
        self.assertEqual(report["outcome"], "unknown")
        self.assertTrue(report["published"])

    async def test_source_change_after_approval_blocks_publication(self):
        await self.prepare()
        (self.root / "source.txt").write_text("晚到的修改")
        report = self.goals.assess(self.ticket, self.result, semantic=self.semantic)
        self.assertEqual(report["outcome"], "failed")
        self.assertFalse((self.root / "report.md").exists())
