"""Exercise real consented goal tickets, staging, SQLite settlement and execution rollback."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, Mock, patch

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.adapters.subagent_runtime.command_sandbox import WorkspaceBoundaryError
from human_agent.adapters.verified_delivery import StagedDelivery
from human_agent.contracts import OrganResult, OrganTicket
from human_agent.core.cognition import Decisions
from human_agent.core.goals import DeliveryReview, GoalManager


class MonthlyTrial(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = 1000
        self.counter = 0
        self.connect()
        self.h.create_session("a")
        self.h.create_session("b")
        self.gen = self.h.session_generation("a")
        self.service.handle("a", "settings", dict(request_id="enable", generation=self.gen,
                                                   enabled=True, training=True, skills=True))
        self.options = dict(task_type="monthly_sales", scope="session", limit=3, days=2)

    def connect(self):
        self.db = SQLiteGraphStore(self.root / "brain.db")
        self.addCleanup(self.db.close)
        self.h = self.db.open_conversations()
        self.verifier = AcceptanceVerifier(self.root, enhanced=True)
        review = DeliveryReview(self.h, "p", self.verifier, StagedDelivery(self.root),
                                repairs_enabled=True, clock=lambda: self.now)
        self.goals = GoalManager(self.h, Mock(scrutinize=AsyncMock(return_value=[])), "p", review)
        self.service = Decisions(self.goals, clock=lambda: self.now)
        self.goals.decisions = self.service

    def scope(self):
        return self.h.decision_scope("p", "a", self.gen)

    def test_terminal_receipt_without_skill_settles_outstanding_reservation(self):
        from human_agent.core.cognition.learning import _refresh_uses
        item = dict(id="claim", uses=[dict(root="one", status="reserved")])
        self.assertTrue(_refresh_uses(item, {"one":dict(report=dict(outcome="failed"))}))
        self.assertEqual(item["uses"][0]["status"], "unobserved")

    def post(self, action, **options):
        self.counter += 1
        data = dict(generation=self.gen, request_id=f"op{self.counter}")
        data.update(options)
        return self.service.handle("a", action, data)

    def train(self):
        return self.post("train_skills")

    def change(self, action, **options):
        return self.post(action, **dict(self.options, **options))

    def items(self):
        return self.service.view("a")["skill_versions"]

    async def draft(self, n, *, session="a", semantic=False, original=None, wrong_amount=False, fixed=False):
        source = f"month{n}.txt"
        output = f"report{n}.md"
        body = original or (f"华南本月销售额 {120*n} 万元。\n"
                            f"华东本月销售额 {120*n} 万元，上月 {100*n} 万元，上年同月 {80*n} 万元。")
        (self.root / source).write_text(body)
        request = f"根据 {source} 写华东本月销售额月报，引用原文"
        if fixed:
            request += f" {source}:L1"
        step = dict(instruction=request, artifact=output, acceptance="核对金额、环比、同比")
        goal = await self.goals.change(session, dict(action="create", title="月报", semantic_review=semantic,
                                                    steps=[step]))
        goal = await self.goals.change(session, dict(action="run", goal_id=goal.goal_id, revision=goal.revision,
                                                    allow_repair=True))
        turn = self.goals.turn(goal)
        self.h.add_turn(turn)
        task = f"task{session}{n}"
        ticket = self.goals.prepare(OrganTicket(task, "organ_search_eyes", turn.user_text, session_id=session,
                                    request_id=goal.inflight, expected_result="file",
                                    user_request=turn.user_text, goal_step=True))
        receipts = {}
        text = (f"\ufeff# 月报\r\n华东本月销售额 {120*n+int(wrong_amount)} 万元，"
                f"环比增长 20%，同比增长 50% [{source}:L1]\r\n")
        with self.goals.review.publisher.scope(ticket.requirements):
            tools = {t.name: t for t in build_workspace_tools(self.root, write_receipts=receipts)}
            tools["write_workspace_file"].func(output, text)
        result = OrganResult(task, ticket.organ_id, True, "ok", artifact_paths=[output], file_readback=receipts[output])
        await self.goals.scrutinize(ticket, result)
        self.assertFalse((self.root / output).exists())
        return ticket, result, text

    def deliver(self, ticket, result):
        goal = self.goals._running(ticket.session_id, ticket.request_id)
        try:
            audit = self.goals.assess(ticket, result)
        except Exception:
            self.goals.block(goal, "中断")
            raise
        goal.current.audit = audit
        if audit["outcome"] == "passed":
            self.goals._advance(goal, goal.current, "核对通过")
        else:
            self.goals.block(goal, "待复核")
        return audit

    async def fail(self, n, **options):
        ticket, result, _ = await self.draft(n, **options)
        report = self.deliver(ticket, result)
        self.assertNotEqual(report["outcome"], "passed")
        self.assertFalse((self.root / f"report{n}.md").exists())
        return report

    async def evidence(self):
        for n in (1, 2, 3):
            report = await self.fail(n)
            self.assertEqual([r["status"] for r in report["citation_reviews"]], ["passed", "failed", "passed"])

    async def approve(self, **options):
        await self.evidence()
        self.options.update(skill_id=self.train()["id"], **options)
        preview = self.change("preview_skill")["preview"]
        self.assertEqual(self.change("activate_skill", **preview)["status"], "active")
        return preview

    async def test_synthetic_validation_rehearsal_resume_and_restart(self):
        await self.evidence()
        available = iter([True, True, False])
        self.assertFalse(self.service.consolidate("2026-12-18", idle=lambda: next(available)))
        batch, = self.service.view("a")["skill_nights"]
        self.assertEqual(batch["status"], "deferred")
        self.assertGreater(batch["evaluated"], 0)
        self.assertEqual(self.items(), [])
        for _ in range(2):
            self.db.close()
            self.connect()
            self.assertTrue(self.service.consolidate("2026-12-18"))
        batch, = self.service.view("a")["skill_nights"]
        self.assertEqual(batch["evaluated"], 70)
        self.assertEqual(batch["reproduced"], 3)
        self.assertTrue(self.service.consolidate("2026-12-19"))
        self.assertEqual(self.service.view("a")["skill_nights"][-1]["created"], 0)
        item, = self.items()
        self.assertEqual(item["status"], "pending")
        self.assertEqual(item["scores"]["refused"], 10)
        self.assertEqual(item["scores"]["regressions"], 0)
        self.assertEqual(item["scores"]["passed"] - item["scores"]["baseline"], 30)
        self.assertNotIn("month1.txt", str(item))
        self.assertNotIn("华东", str(item))
        await self.fail(4)

    async def test_only_independent_correctable_roots_with_consent(self):
        await self.fail(1)
        await self.fail(2)
        self.assertEqual(self.train()["created"], 0)
        await self.fail(3, wrong_amount=True)
        await self.fail(4, fixed=True)
        await self.fail(5, session="b")
        self.assertEqual(self.train()["created"], 0)
        await self.fail(6)
        self.h.revoke_acceptance("p", "taska1")
        self.assertEqual(self.train()["created"], 0)

    async def test_only_line_changes_then_rollback_after_last_use(self):
        await self.approve(limit=1)
        ticket, result, text = await self.draft(4, semantic=True)
        self.assertIsNotNone(result.prepared_repair)
        expected = text.replace(":L1]", ":L2]")
        self.assertEqual(self.goals.planner.scrutinize.await_args.args[1], expected)
        audit = self.deliver(ticket, result)
        self.assertEqual(audit["outcome"], "passed")
        self.assertTrue(audit["skill"]["applied"])
        self.assertEqual(audit["patch"]["fields"][0]["field"], "citation")
        self.assertEqual((self.root / "report4.md").read_bytes(), expected.encode())
        self.assertEqual(audit["artifact_digest"], sha256(expected.encode()).hexdigest())
        self.assertEqual(self.items()[0]["uses"][0]["status"], "passed")
        self.assertEqual(self.items()[0]["status"], "expired")
        await self.fail(5)

    async def test_retire_during_semantic_review_rejects_late_callback(self):
        approval = await self.approve()
        ticket, result, _ = await self.draft(4, semantic=True)
        self.change("retire_skill")
        with self.assertRaises(ValueError):
            self.deliver(ticket, result)
        with self.assertRaises(ValueError):
            self.change("activate_skill", **approval)
        self.assertFalse((self.root / "report4.md").exists())
        self.assertEqual(self.items()[0]["status"], "retired")

    async def test_target_edit_source_change_and_ambiguous_values(self):
        await self.approve()
        report = await self.fail(4, original="华东本月销售额 480 万元。\n华东本月销售额 600 万元。")
        self.assertFalse(report["skill"]["applied"])
        ticket, result, _ = await self.draft(5, semantic=True)
        (self.root / "report5.md").write_bytes(b"external edit")
        with self.assertRaises(WorkspaceBoundaryError):
            self.deliver(ticket, result)
        self.assertEqual((self.root / "report5.md").read_bytes(), b"external edit")
        ticket, result, _ = await self.draft(6)
        (self.root / "month1.txt").write_text("changed")
        with self.assertRaises(ValueError):
            self.deliver(ticket, result)
        self.assertEqual(self.items()[0]["status"], "paused")
        self.assertFalse((self.root / "report6.md").exists())

    async def test_approval_denial_and_tamper(self):
        await self.approve()
        ticket, result, _ = await self.draft(4)
        result.approval_denied = True
        with self.assertRaises(ValueError):
            self.deliver(ticket, result)
        self.assertFalse((self.root / "report4.md").exists())
        self.assertEqual(self.items()[0]["uses"][0]["status"], "unobserved")
        ticket, result, _ = await self.draft(5, semantic=True)
        digest, candidate, start = result.prepared_repair()
        result.prepared_repair = lambda: (digest, candidate + "\n", start)
        with self.assertRaises(ValueError):
            self.deliver(ticket, result)
        self.assertEqual(self.items()[0]["status"], "paused")
        self.assertFalse((self.root / "report5.md").exists())

    async def test_bound_preview_scope_expiry_and_source_revocation(self):
        await self.evidence()
        self.options.update(skill_id=self.train()["id"])
        preview = self.change("preview_skill")["preview"]
        with self.assertRaises(ValueError):
            self.change("activate_skill", **dict(preview, limit=4))
        self.now += 901
        with self.assertRaises(ValueError):
            self.change("activate_skill", **preview)
        preview = self.change("preview_skill")["preview"]
        self.change("activate_skill", **preview)
        with self.scope():
            self.h.put_decision("withdrawn_source", sha256(b"month1.txt").hexdigest(), dict(at=self.now))
        self.assertEqual(self.items()[0]["status"], "paused")
        await self.fail(4)

    async def test_two_objectively_failed_citation_repairs_pause(self):
        await self.approve()
        prior = self.verifier.verify_text

        def fail_readback(spec, text):
            checks = prior(spec, text)
            if ":L2]" in text:
                next(c for c in checks if c["key"] == "citation")["status"] = "failed"
            return checks

        with patch.object(self.verifier, "verify_text", fail_readback):
            for n in (4, 5):
                report = await self.fail(n)
                self.assertTrue(report["skill"]["failed"])
        self.assertEqual(self.items()[0]["status"], "paused")

    async def test_approval_replay_cannot_restore_retired_or_expired_authority(self):
        await self.evidence()
        self.options.update(skill_id=self.train()["id"])
        preview = self.change("preview_skill")["preview"]
        params = dict(preview, request_id="authorize")
        self.change("activate_skill", **params)
        self.assertTrue(self.change("activate_skill", **params)["replayed"])
        self.assertEqual(self.service.view("b")["skill_versions"], [])
        self.now += self.options["days"] * 86400
        self.assertEqual(self.items()[0]["status"], "expired")
        self.assertTrue(self.change("activate_skill", **params)["replayed"])
        self.assertEqual(self.items()[0]["status"], "expired")
        await self.fail(4)

    async def test_training_revocation_forgets_nonactivated_failure_pool(self):
        await self.evidence()
        self.post("settings", enabled=True, training=True, skills=False)
        with self.assertRaises(ValueError):
            self.train()
        self.post("settings", enabled=True, training=True, skills=True)
        self.assertEqual(self.train()["created"], 0)
        self.assertFalse(self.items())

    async def test_remove_action_or_add_code_invalidates_version(self):
        await self.approve()
        with self.scope():
            item = self.h.decision_event("skill", self.options["skill_id"])
            item["steps"][-1] = "run_shell"
            self.h.put_decision("skill", item["id"], item)
        self.assertEqual(self.items()[0]["status"], "paused")
        await self.fail(4)

    async def test_user_correction_retracts_positive_credit(self):
        await self.approve()
        ticket, result, _ = await self.draft(4)
        self.assertEqual(self.deliver(ticket, result)["outcome"], "passed")
        self.assertEqual(self.items()[0]["uses"][0]["status"], "passed")
        self.goals.revoke(ticket.task_id)
        self.assertEqual(self.items()[0]["uses"][0]["status"], "withdrawn")
        self.assertEqual(self.items()[0]["status"], "paused")

    async def test_unit_conversion_and_extra_blank_lines_only_move_the_citation(self):
        await self.approve()
        source = ("华南本月销售额 480 万元。\n\n\n"
                  "华东本月销售额 4800000 元，上月 4000000 元，上年同月 3200000 元。")
        ticket, result, text = await self.draft(4, original=source)
        audit = self.deliver(ticket, result)
        self.assertTrue(audit["skill"]["applied"])
        self.assertEqual((self.root / "report4.md").read_bytes(), text.replace(":L1]", ":L4]").encode())
        await self.fail(5, session="b")
        self.assertEqual(len(self.items()[0]["uses"]), 1)

    async def test_revoke_at_the_last_publication_boundary(self):
        await self.approve()
        ticket, result, _ = await self.draft(4)
        original = self.h.confirm_publication

        def revoke_before_publish(*args):
            approved = original(*args)
            self.change("retire_skill")
            return approved

        with patch.object(self.h, "confirm_publication", revoke_before_publish):
            with self.assertRaisesRegex(ValueError, "已停用"):
                self.deliver(ticket, result)
        self.assertFalse((self.root / "report4.md").exists())
        self.assertEqual(self.items()[0]["status"], "retired")

    async def test_disabling_runtime_switch_stops_inflight_skill(self):
        await self.approve()
        ticket, result, _ = await self.draft(4, semantic=True)
        self.goals.review.skills_enabled = False
        with self.assertRaisesRegex(ValueError, "已关闭"):
            self.deliver(ticket, result)
        self.assertFalse((self.root / "report4.md").exists())
        self.assertNotIn("skill", await self.fail(5))
