import hashlib
import tempfile
import unittest
from pathlib import Path

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.verified_delivery import StagedDelivery
from human_agent.core.goals import DeliveryReview, GoalConflict, GoalManager


class PlanTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        db = SQLiteGraphStore(self.root / "db")
        self.addCleanup(db.close)
        self.history = db.open_conversations()
        self.history.create_session("s")
        self.goals = GoalManager(
            self.history,
            None,
            "p",
            DeliveryReview(
                self.history, "p", AcceptanceVerifier(self.root), StagedDelivery(self.root), repairs_enabled=True
            ),
        )
        for f in ("east.txt", "south.txt"):
            (self.root / f).write_text("活动日期为 2026-12-18。")

    async def create(self):
        rows = [("east.txt", "e.md"), ("south.txt", "s.md"), ("e.md", "total.md")]
        return await self.goals.change(
            "s",
            {
                "action": "create",
                "title": "统计",
                "steps": [
                    dict(instruction=f"读取 {source}，只写一行活动日期", artifact=artifact, acceptance="只要日期")
                    for source, artifact in rows
                ],
            },
        )

    async def test_dependency_preview_and_version(self):
        g = await self.create()
        for step in g.steps[:2]:
            step.status = "done"
            (self.root / step.artifact).write_text("2026-12-18")
            step.audit = {"artifact_digest": hashlib.sha256(b"2026-12-18").hexdigest()}
        self.goals._save(g, "核验")
        (self.root / "east.txt").write_text("活动日期为 2026-12-19。")
        view = self.goals.impact(g)
        self.assertEqual(view["redo"], [1, 3])
        self.assertEqual(view["reuse"], [2])
        req = dict(action="refresh_plan", preview=view["digest"], revision=g.revision, goal_id=g.goal_id)
        (self.root / "east.txt").write_text("活动日期为 2026-12-20。")
        with self.assertRaises(GoalConflict):
            await self.goals.change("s", req)
        req["preview"] = self.goals.impact(g)["digest"]
        g = await self.goals.change("s", req)
        self.assertEqual([s.status for s in g.steps], ["ready", "done", "ready"])
        self.assertFalse(g.auto)
        self.assertFalse(self.goals.impact(g)["redo"])
        self.assertEqual(g.steps[0].requirements["previous"], g.steps[1].audit["artifact_digest"])

    async def test_previews_pin_targets_and_resolve_dependency(self):
        from human_agent.core.cognition import Decisions, DecisionError
        g=await self.create()
        for step in g.steps[:2]:
            step.status="done"
            (self.root/step.artifact).write_text("2026-12-18")
            step.audit={"artifact_digest":hashlib.sha256(b"2026-12-18").hexdigest(),"outcome":"passed"}
        g.budget={"cents":20}
        self.goals._save(g,"核验")
        d=Decisions(self.goals)
        def post(action,request,**data):
            return d.handle("s",action,dict(generation=self.history.session_generation("s"),request_id=request,**data))
        post("settings","start",enabled=True,training=False)
        args=dict(goal_id=g.goal_id,plan_revision=g.revision)
        plan=post("preview","p",minutes=15,**args)
        self.assertEqual(plan["selected"],"inspect",plan["advice"])
        self.assertTrue(plan["requires_staging"])
        args.update(preview_id=plan["id"],snapshot_id=plan["snapshot_id"])
        with self.assertRaises(DecisionError):
            post("confirm","no-consent",**args)
        (self.root/"total.md").write_text("手工编辑")
        with self.assertRaises(DecisionError):
            post("confirm","stale",allow_repair=True,**args)
        self.assertFalse(self.goals.list("s")[0].inflight)
        (self.root/"total.md").unlink()
        run=post("confirm","ok",allow_repair=True,**args)
        self.assertTrue(run["dispatch"].allow_repair)
        self.assertTrue(d.valid_run("s",run["run_id"]))
        from human_agent.contracts import OrganTicket
        ticket=OrganTicket("step","organ_code_hands","写入报告",session_id="s",request_id=run["run_id"],
                           expected_result="code_change",goal_step=True)
        prepared=self.goals.prepare(ticket)
        self.assertEqual(prepared.expected_result,"file")
        self.assertTrue(prepared.stage_file)
        self.assertEqual(prepared.scope_paths,["total.md"])
        post("settings","stop",enabled=False,training=False)
        self.assertFalse(d.valid_run("s",run["run_id"]))
        (self.root/"east.txt").write_text("日期已变化")
        self.assertIn(1,self.goals.impact(g)["redo"])

    async def test_reject_cycle(self):
        with self.assertRaises(ValueError):
            await self.goals.change(
                "s",
                dict(
                    action="create",
                    title="test",
                    steps=[
                        dict(instruction=f"读取 {a}，只要日期", artifact=b, acceptance="日期")
                        for a, b in [("a.md", "b.md"), ("b.md", "a.md")]
                    ],
                ),
            )

    async def test_negated_material_is_not_read_during_planning(self):
        from human_agent.contracts import GoalStep
        from unittest.mock import patch

        step = GoalStep(
            instruction="根据 secret.txt 写华东本月销售额", artifact="report.md", acceptance="金额正确"
        )
        with patch.object(self.goals.review.verifier, "digest") as read:
            for disallowed in (
                "不要读取 secret.txt",
                "不用 secret.txt",
                "secret.txt 禁止读取",
                "do not read secret.txt",
                "生成文件 secret.txt",
            ):
                with self.assertRaises(ValueError):
                    self.goals.review.freeze(step, "根据 east.txt 写华东本月销售额，" + disallowed)
            read.assert_not_called()

    async def test_real_staging_one_repair_and_one_advisory(self):
        from unittest.mock import AsyncMock, Mock, patch
        from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
        from human_agent.contracts import OrganResult, OrganTicket

        (self.root / "sales.txt").write_text("华东本月销售额 120 万元，华南本月销售额 100 万元。")
        self.goals.planner = Mock(scrutinize=AsyncMock(return_value=[]))
        g = await self.goals.change(
            "s",
            dict(
                action="create",
                title="月报",
                semantic_review=True,
                steps=[
                    dict(
                        instruction="根据 sales.txt 写华东本月销售额月报，引用 sales.txt:L1",
                        artifact="report.md",
                        acceptance="核对金额",
                    )
                ],
            ),
        )
        g = await self.goals.change(
            "s", dict(action="run", goal_id=g.goal_id, revision=g.revision, allow_repair=True)
        )
        turn = self.goals.turn(g)
        self.history.add_turn(turn)
        ticket = self.goals.prepare(
            OrganTicket(
                "task",
                "organ_search_eyes",
                turn.user_text,
                session_id="s",
                request_id=g.inflight,
                expected_result="file",
                user_request=turn.user_text,
                goal_step=True,
            )
        )
        receipts = {}
        with self.goals.review.publisher.scope(ticket.requirements):
            tools = {t.name: t for t in build_workspace_tools(self.root, write_receipts=receipts)}
            tools["write_workspace_file"].func("report.md", "华东本月销售额 100 万元 [sales.txt:L1]")
        result = OrganResult(
            "task", ticket.organ_id, True, "ok", artifact_paths=["report.md"], file_readback=receipts["report.md"]
        )
        verifier = self.goals.review.verifier
        with patch.object(verifier, "repair", wraps=verifier.repair) as repair:
            await self.goals.scrutinize(ticket, result)
            audit = self.goals.assess(ticket, result)
            self.assertEqual(repair.call_count, 1)
        self.assertTrue(audit["corrected"], audit)
        self.assertEqual(audit["patch"]["lines"], [1])
        self.assertEqual((self.root / "report.md").read_text(), "华东本月销售额 120 万元 [sales.txt:L1]")
        self.assertEqual(self.goals.planner.scrutinize.await_count, 1)
        self.assertIn("120 万元", self.goals.planner.scrutinize.await_args.args[1])
        (self.root / "report.md").write_text("华东本月销售额 1200000 元 [sales.txt:L1]")
        self.assertEqual(self.goals.review.compare_edit(audit)["unit"], "元")

    async def test_revoked_upstream_preference_blocks_auto_dispatch(self):
        g = await self.create()
        for step in g.steps[:2]:
            step.status = "done"
            (self.root / step.artifact).write_text("ok")
            step.audit = dict(artifact_digest=hashlib.sha256(b"ok").hexdigest())
        g.steps[0].audit["rule"] = dict(id="withdrawn", unit="元")
        self.goals._save(g, "saved")
        self.assertEqual(self.goals.impact(g)["redo"], [1, 3])
        with self.assertRaises(GoalConflict):
            self.goals.reserve(g, auto=True)
        self.assertEqual(self.goals.list("s")[0].status, "blocked")
