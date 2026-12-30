"""Public-boundary tests for staged publication, feedback and interruption."""
import asyncio
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.bootstrap import assemble_system
from human_agent.contracts import ActionType, BrainDecision, OrganResult, OrganTicket, SemanticReview

STEP = dict(instruction="请读取 input2.txt，生成文件 card.md。只写两行，第一行写蓝杉简讯，第二行只写原文中的活动日期。",
            acceptance="第一行为蓝杉简讯，第二行为 input2.txt 中活动日期，格式为 YYYY-MM-DD。",
            artifact="card.md", contains="蓝杉简讯")


class ReflectionTests(unittest.TestCase):
    def test_last_five_flags_two_misses_then_three_consecutive_clears(self):
        from human_agent.core.goals import risk_profile
        def evidence(status):
            return {"key": "date", "status": status}
        missed = [evidence(s) for s in ["failed","passed","passed","failed","passed"]]
        self.assertFalse(risk_profile(missed[:4])[0]["risk"])
        self.assertTrue(risk_profile(missed)[0]["risk"])
        self.assertFalse(risk_profile(missed + [evidence("passed")] * 2)[0]["risk"])
        self.assertFalse(risk_profile([evidence("unknown")] * 9 + missed[:2])[0]["risk"])

    def test_project_isolation_one_grade_and_late_correction(self):
        with tempfile.TemporaryDirectory() as d:
            db = SQLiteGraphStore(Path(d) / "brain.db")
            self.addCleanup(db.close)
            store = db.open_conversations()
            store.create_session("x")
            generation = store.session_generation("x")
            ticket = OrganTicket("r1", "eyes", "test", session_id="x")
            report = {"root":"r1", "outcome":"passed", "checks":[{"key":"date","status":"passed"}]}
            self.assertTrue(store.settle_acceptance("p", generation, ticket, "file", report))
            self.assertFalse(store.settle_acceptance("p", generation, ticket, "file", report))
            self.assertFalse(store.acceptance_history("q","eyes","file"))
            self.assertTrue(store.revoke_acceptance("p","r1"))
            self.assertFalse(store.revoke_acceptance("p","r1"))
            self.assertEqual(store.acceptance_history("p","eyes","file")[0]["status"],"unknown")
            store.delete_session("x")
            store.create_session("x")
            self.assertFalse(store.settle_acceptance("p", generation, ticket, "file", report))
            self.assertFalse(store.acceptance_history("p","eyes","file"))


class StagingTests(unittest.TestCase):
    def test_staged_write_cannot_overwrite_an_edit_or_redirect_the_path(self):
        from human_agent.adapters.verified_delivery import StagedDelivery
        from langchain_core.tools import ToolException
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            staging = StagedDelivery(root)
            spec = {"artifact":"card.md"}
            staging.pin(spec)
            receipts = {}
            with staging.scope(spec):
                tools = {t.name:t for t in build_workspace_tools(root,write_receipts=receipts)}
                with self.assertRaises(ToolException):
                    tools["write_workspace_file"].func("wrong.md","bad")
                tools["write_workspace_file"].func("card.md","ok")
                self.assertIn("ok",tools["read_file_slice"].func("card.md"))
            self.assertFalse((root/"wrong.md").exists())
            self.assertFalse((root/"card.md").exists())
            (root/"card.md").write_text("user edit")
            with self.assertRaises(ValueError):
                staging.publish(receipts["card.md"],"fix")
            self.assertEqual((root/"card.md").read_text(),"user edit")


class DeliveryHttpTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root/"input2.txt"
        self.src.write_text("活动日期为 2026-12-18。")
        self.dest = self.root/"card.md"
        self.url = "/api/goals?session_id=card"
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            self.app = assemble_system(self.root, port=0)
        self.app.bus.start()
        self.c = httpx.AsyncClient(base_url=await self.app.dashboard.start(), trust_env=False)
        self.addAsyncCleanup(self.shutdown)
        await self.c.post("/api/sessions",json={"session_id":"card"})
        self.app.brain._llm.decide = AsyncMock(return_value=BrainDecision(
            ActionType.DISPATCH_ORGAN, "开始核对", target_organ="organ_search_eyes",
            organ_instruction=STEP["instruction"], expected_result="file"))
        self.patch = patch.object(self.app.brain._organs["organ_search_eyes"],"execute",side_effect=self.write)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.written = asyncio.Event()
        self.release = asyncio.Event()
        self.text = "蓝杉简讯\n2026-12-17\n"

    async def shutdown(self):
        await self.c.aclose()
        await self.app.dashboard.stop()
        await self.app.bus.stop()
        await self.app.brain.stop()
        self.app.telemetry.close()
        self.app.store.close()

    async def write(self,ticket):
        receipts = {}
        tools = {t.name:t for t in build_workspace_tools(self.root,write_receipts=receipts)}
        await tools["write_workspace_file"].ainvoke({"rel_path":"card.md","content":self.text})
        self.written.set()
        await self.release.wait()
        return OrganResult(ticket.task_id,ticket.organ_id,True,"已生成，日期为17日",artifact_paths=["card.md"],
                           file_readback=receipts["card.md"],learning_outcome=True)

    async def start(self,repair=True, *, semantic=True, step=STEP):
        self.wrong = SemanticReview(status="failed", detail="活动日与原文不符。",
            references=[{"document":"draft","line":2},{"document":"input2.txt","line":1}],
            correction={"line":2,"replacement":"2026-12-18"})
        self.right = SemanticReview(status="passed", detail="标题及活动日期与来源一致。",
            references=[{"document":"draft","line":2},{"document":"input2.txt","line":1}])
        self.reviewer = AsyncMock(side_effect=[self.wrong, self.right])
        self.app.brain._llm.scrutinize = self.reviewer
        res = await self.c.post(self.url,json={"action":"create","title":"生成活动卡","steps":[step],"semantic_review":semantic})
        self.assertEqual(res.status_code,200,res.text)
        goal = res.json()["goals"][0]
        req = {"action":"run","goal_id":goal["goal_id"],"revision":goal["revision"],"allow_repair":repair}
        run = await self.c.post(self.url,json=req)
        self.assertEqual(run.status_code,200,run.text)
        self.assertEqual((await self.c.post(self.url,json=req)).status_code,409)
        await asyncio.wait_for(self.written.wait(),3)
        return run.json()["goals"][0]

    async def finish(self):
        self.release.set()
        async with asyncio.timeout(5):
            while True:
                goal = (await self.c.get(self.url)).json()["goals"][0]
                if goal["status"]!="running":
                    return goal
                await asyncio.sleep(.015)

    async def test_repair_only_mismatched_field_then_recheck_and_publish(self):
        await self.start()
        self.assertFalse(self.dest.exists())
        goal = await self.finish()
        self.assertEqual(goal["status"],"completed",goal)
        self.assertEqual(self.dest.read_text(),"蓝杉简讯\n2026-12-18\n")
        audit = goal["steps"][0]["audit"]
        self.assertTrue(audit["corrected"] and audit["first_failed"])
        self.assertEqual(audit["repair_count"],1)
        self.assertEqual(self.reviewer.await_count, 2)
        self.assertIn("2026-12-17", self.reviewer.await_args_list[0].args[1])
        self.assertIn("2026-12-18", self.reviewer.await_args_list[1].args[1])
        self.assertIn("input2.txt:L1", next(c for c in audit["checks"] if c["key"] == "semantic")["evidence"])
        self.assertTrue(all(row["status"]=="passed" for row in audit["checks"]))
        turn = (await self.c.get("/api/sessions/card")).json()["turns"][0]
        self.assertNotIn("17日",turn["replies"][-1]["text"])
        self.assertEqual(len(turn["tasks"]),1)

    async def test_settlement_failure_reports_published_file_and_stops(self):
        await self.start()
        with patch.object(self.app.brain.goals.history, "settle_acceptance", side_effect=OSError("disk full")):
            goal = await self.finish()
        self.assertEqual(goal["status"], "blocked")
        self.assertTrue(self.dest.exists())
        self.assertTrue(goal["steps"][0]["audit"]["published"])
        last = (await self.c.get("/api/sessions/card")).json()["turns"][-1]
        self.assertNotIn("未发布", last["replies"][-1]["text"])
        self.assertEqual(last["tasks"][0]["artifact_paths"], ["card.md"])

    async def test_retry_is_one_independent_sample(self):
        await self.start(False)
        goal = await self.finish()
        self.text = "蓝杉简讯\n2026-12-18"
        resp = await self.c.post(self.url, json={"action":"run", "goal_id":goal["goal_id"], "revision":goal["revision"]})
        self.assertEqual(resp.status_code, 200)
        goal = await self.finish()
        self.assertEqual(goal["status"], "completed")
        audit = goal["steps"][0]["audit"]
        self.assertTrue(audit["first_failed"])
        self.assertEqual(audit["attempts"], 2)
        self.assertEqual(audit["first_checks"][-1]["status"], "failed")
        review = self.app.brain.goals.review
        history = review.history.acceptance_history(review.project, "organ_search_eyes", audit["task_type"])
        self.assertEqual([h["status"] for h in history if h["key"] == "semantic"], ["failed"])

    async def test_approved_dependency_uses_producer_receipt_and_rechecks_at_completion(self):
        import hashlib
        manager = self.app.brain.goals
        self.src.unlink()
        first = dict(instruction="生成文件 input2.txt，首行写活动日期。", artifact="input2.txt",
                     contains="活动日期", acceptance="含日期")
        goal = await manager.change("card", {"action":"create", "title":"双步骤", "steps":[first, STEP]})
        goal = manager.reserve(goal, auto=True)
        self.src.write_text("活动日期为 2026-12-18。")
        digest = hashlib.sha256(self.src.read_bytes()).hexdigest()
        goal.current.audit = {"outcome":"passed", "artifact_digest":digest}
        goal = manager._advance(goal, goal.current, "已核对")
        goal = manager.reserve(goal, auto=True)
        self.assertEqual(goal.current.requirements["sources"][0]["digest"], digest)
        self.src.write_text("活动日期已变更。")
        goal = manager._advance(goal, goal.current, "已核对")
        self.assertEqual(goal.status, "blocked")
        self.assertIn("input2.txt", goal.current.evidence)

    async def test_crash_after_publish_resolves_intent_without_repeating(self):
        import hashlib
        manager = self.app.brain.goals
        goal = await manager.change("card", {"action":"create", "title":"卡片", "steps":[STEP]})
        goal.allow_repair = True
        goal = manager.reserve(goal, auto=True)
        self.dest.write_text("蓝杉简讯\n2026-12-18")
        digest = hashlib.sha256(self.dest.read_bytes()).hexdigest()
        self.assertTrue(manager.history.reserve_publication(
            goal, manager.history.session_generation("card"), "fixture", 1, digest))
        manager.recover()
        updated = manager.list("card")[0]
        self.assertEqual(updated.status, "blocked")
        self.assertIn("一致", updated.current.evidence)
        self.assertFalse(updated.auto or updated.allow_repair)
        self.assertEqual(self.dest.read_text(), "蓝杉简讯\n2026-12-18")

    async def test_approved_card_and_named_material_do_not_require_foreign_history(self):
        from dataclasses import replace
        from human_agent.contracts import DesktopSnapshot
        from unittest.mock import Mock
        brain = self.app.brain
        skill = Mock()
        skill.prepare_ticket.side_effect = lambda t: replace(t, method_card_title="青松快讯",
                                                             routing={"skill_match": {"selected": "verified"}})
        with patch.object(brain, "skill_evolution", skill):
            for text, expected in (("请读取 input2.txt，按上次样式生成文件 pine.md。", False),
                                   ("按上次样式生成文件 pine.md。", True),
                                   ("请读取 missing.txt，按上次样式生成文件 pine.md。", True)):
                desk = DesktopSnapshot("", [], [], [], text, memory_fetch_available=True)
                _, prepared, _ = await brain._decide_with_recall(None, desk, "card", {"session_id":"card"})
                self.assertEqual(prepared.recall_available, expected)
                self.assertEqual(prepared.memory_fetch_available, expected)
                if not expected:
                    self.assertIn("本对话", prepared.recall_notice)

    async def test_failed_candidate_remains_in_correction_denominator(self):
        await self.start()
        self.reviewer.side_effect = [self.wrong, self.wrong]
        goal = await self.finish()
        audit = goal["steps"][0]["audit"]
        self.assertTrue(audit["correction_eligible"])
        self.assertFalse(audit["corrected"])
        self.assertEqual(audit["repair_count"], 1)
        self.assertFalse(self.dest.exists())

    async def test_refuse_to_repair_after_user_edit(self):
        await self.start()
        self.dest.write_text("用户刚写入")
        goal = await self.finish()
        self.assertEqual(goal["status"],"blocked")
        self.assertEqual(self.dest.read_text(),"用户刚写入")
        self.assertFalse(goal["steps"][0]["audit"].get("corrected"))

    async def test_source_changed_and_auto_pause(self):
        await self.start()
        self.src.write_text("活动日期为 2026-12-20。")
        self.assertEqual((await self.finish())["status"],"blocked")
        self.assertFalse(self.dest.exists())

    async def test_disable_before_review_preserves_original(self):
        goal = await self.start()
        resp = await self.c.post(self.url,json={"action":"stop_repair","goal_id":goal["goal_id"],"revision":goal["revision"]})
        self.assertEqual(resp.status_code,200)
        self.assertEqual((await self.finish())["status"],"blocked")
        self.assertFalse(self.dest.exists())

    async def test_no_opt_in_wrong_date_is_not_success(self):
        await self.start(False)
        goal = await self.finish()
        self.assertEqual(goal["status"],"blocked",goal)
        self.assertNotIn("2026-12-18",self.dest.read_text())
        self.assertEqual(goal["steps"][0]["audit"]["outcome"],"failed")
        self.assertFalse(any(row.successes for row in self.app.brain.dynamic_organs.routing.stats()))

    async def test_web_form_requires_manual_acceptance_without_consent(self):
        await self.start(False, semantic=False, step={**STEP, "contains": ""})
        goal = await self.finish()
        self.assertEqual(goal["steps"][0]["status"], "review")
        self.assertEqual(goal["steps"][0]["audit"]["outcome"], "unknown")
        self.reviewer.assert_not_awaited()
        self.assertFalse(any(row.successes for row in self.app.brain.dynamic_organs.routing.stats()))

    async def test_missing_evidence_cannot_publish_or_learn(self):
        await self.start()
        self.reviewer.side_effect = [SemanticReview(status="passed", detail="ok", references=[])]
        goal = await self.finish()
        self.assertEqual(goal["status"], "blocked")
        self.assertFalse(self.dest.exists())

    async def test_web_form_does_not_mistake_a_matching_title_for_correct_content(self):
        await self.start(False, step={**STEP, "contains": ""})
        goal = await self.finish()
        self.assertEqual(goal["steps"][0]["audit"]["outcome"], "failed")
        request, candidate, sources = self.reviewer.await_args.args
        self.assertIn(STEP["acceptance"], request)
        self.assertEqual(candidate, self.text)
        self.assertEqual(sources, {"input2.txt": self.src.read_text()})
