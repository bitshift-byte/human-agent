"""Evidence-backed coaching, isolated proposals and reversible consolidation."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import OrganOutcome, OrganResult, OrganTicket, TaskContextPack
from human_agent.core.dynamic_organs import DynamicOrganManager, OrganPlasticityEngine
from test_dynamic_organ_plasticity import proposed


class SpecialistGrowthTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.db = self.root / "legacy.db"
        with closing(sqlite3.connect(self.db)) as conn:
            conn.executescript("""
                CREATE TABLE organ_routing_receipts (
                    sequence INTEGER PRIMARY KEY, project_key TEXT NOT NULL,
                    root_task_id TEXT NOT NULL, task_id TEXT NOT NULL, organ_id TEXT NOT NULL,
                    task_type TEXT NOT NULL, success INTEGER NOT NULL, rework INTEGER NOT NULL,
                    duration_ms INTEGER, steps INTEGER, observed_at TEXT NOT NULL, corrected_at TEXT,
                    UNIQUE(project_key, organ_id, root_task_id)
                );
            """)
        self.manager = self.open()
        self.work = OrganTicket("new", "organ_code_hands", "运行前端单测 SECRET", expected_result="tests")

    def open(self, workspace=None):
        db = SQLiteGraphStore(self.db)
        self.addCleanup(db.close)
        return DynamicOrganManager(db.open_dynamic_organs(workspace or self.root), auto_spawn="confirm")

    def record(self, root, ok, **changes):
        work = replace(self.work, task_id=root, **changes)
        result = OrganResult(work.task_id, work.organ_id, ok, "SECRET", exit_code=0 if ok else 1,
                             verification_passed=ok, verification_exit_code=0 if ok else 1)
        return self.manager.routing.record(work, result)

    def test_lessons_survive_reopen_and_never_contain_outputs_or_change_permissions(self):
        self.assertTrue(self.record("one", True))
        self.assertTrue(self.record("two", False))
        self.assertFalse(self.record("two", False))
        growth = self.open().growth
        (profile,) = growth.snapshot()["profiles"]
        (row,) = profile["capabilities"]
        self.assertEqual((row["successes"], row["failures"]), (1, 1))
        self.assertNotIn("SECRET", json.dumps(profile))
        ticket = replace(self.work, context_pack=TaskContextPack(recent_context="原有上下文"),
                         restricted_tools=["read_file_slice"])
        prepared = growth.prepare(ticket)
        self.assertEqual(replace(prepared, context_pack=ticket.context_pack), ticket)
        rendered = prepared.context_pack.render()
        self.assertIn("验收通过", rendered)
        self.assertIn("验收失败", rendered)
        self.assertIn("原有上下文", rendered)
        self.assertNotIn("SECRET", rendered)
        self.assertEqual(growth.prepare(prepared), prepared)
        self.assertIsNone(self.open(self.root / "another").growth.prepare(self.work).context_pack)
        for args in ({"peer_id": "peer"}, {"organ_id": "other"}, {"instruction": "后端单测"}, {"proactive": True}):
            self.assertIsNone(growth.prepare(replace(self.work, **args)).context_pack)
        self.manager.correct_outcome(self.work.organ_id, "one")
        text = growth.prepare(self.work).context_pack.render()
        self.assertIn("纠正", text)
        self.assertNotIn("验收通过", text)

    def test_clean_success_history_skips_coaching_injection_and_keeps_profile_stats(self):
        from human_agent.contracts import VerifiedFile

        file_work = OrganTicket("ok-1", "organ_search_eyes", "导出结算订单 CSV", expected_result="file")
        for i in range(4):
            work = replace(file_work, task_id=f"ok-{i}", root_task_id=f"ok-{i}")
            target = "data/artifacts/settlement.csv"
            receipt = VerifiedFile(target, "sha256:" + "0" * 64, ("order_id,amount_yuan",))
            result = OrganResult(
                work.task_id, work.organ_id, True, "done", exit_code=0,
                artifact_paths=[target], file_readback=lambda r=receipt: r,
            )
            self.assertTrue(self.manager.routing.record(work, result))
        growth = self.open().growth
        (profile,) = growth.snapshot()["profiles"]
        (row,) = profile["capabilities"]
        self.assertEqual((row["successes"], row["failures"], row["reworks"]), (4, 0, 0))
        self.assertIn("readback", row["evidence_codes"])
        # Clean success-only history must not inject coaching into context_pack.
        clean_ticket = replace(file_work, task_id="next-clean")
        self.assertIsNone(growth.prepare(clean_ticket).context_pack)
        preserved = replace(clean_ticket, context_pack=TaskContextPack(recent_context="原有上下文"))
        self.assertEqual(growth.prepare(preserved).context_pack.recent_context, "原有上下文")
        # Once an actionable failure/correction/rework occurs, coaching resumes without post-write readback advice.
        bad_ticket = replace(file_work, task_id="fail-1", root_task_id="fail-1")
        bad_result = OrganResult(
            bad_ticket.task_id, bad_ticket.organ_id, False, "bad", exit_code=1,
            verification_passed=False, verification_exit_code=1,
        )
        self.assertTrue(self.manager.routing.record(bad_ticket, bad_result))
        coached = growth.prepare(clean_ticket)
        self.assertIsNotNone(coached.context_pack)
        rendered = coached.context_pack.render()
        self.assertIn("同类任务经验（仅供参考）", rendered)
        self.assertNotIn("交付前再次核对路径和内容", rendered)
        self.assertIn("写入前核对路径与格式即可", rendered)

    def test_only_independent_unresolved_root_failures_generate_confirmable_trial(self):
        self.record("a", False)
        self.record("a-handoff", False, organ_id="organ_codex", root_task_id="a")
        self.assertFalse(self.manager.growth.snapshot()["proposals"])
        self.record("a-fixed", True, organ_id="organ_claude_code", root_task_id="a")
        self.record("b", False)
        self.assertFalse(self.manager.growth.snapshot()["proposals"])
        self.record("c", False)
        (proposal,) = self.manager.growth.snapshot()["proposals"]
        self.assertEqual(proposal["kind"], "trial")
        self.assertEqual(self.manager.store.list_specs(), [])
        with self.assertRaises(ValueError):
            self.open(self.root / "other").growth.decide(proposal["proposal_id"], approved=True)
        self.manager.growth.decide(proposal["proposal_id"], approved=False)
        self.assertEqual(self.open().growth.snapshot()["proposals"], [])
        self.assertEqual(self.manager.store.list_specs(), [])
        self.record("d", False)
        (current,) = self.manager.growth.snapshot()["proposals"]
        self.manager.growth.decide(current["proposal_id"], approved=True)
        (spec,) = self.manager.store.list_specs()
        self.assertEqual((spec.status.value, spec.config.mcp.mode, spec.config.skills.mode), ("trial", "none", "none"))
        self.assertEqual(spec.capability_profile.value, "engineering_sandbox")
        self.assertIn("前端", spec.trigger_cues)
        self.assertNotIn("SECRET", self.manager.read_skill(spec.organ_id))
        with self.assertRaises(ValueError):
            self.manager.growth.decide(current["proposal_id"], approved=True)

    def test_attached_file_extensions_are_categories_without_spaces(self):
        from human_agent.core.dynamic_organs.domains import assignment_domain
        self.assertEqual(assignment_domain("检查 abc.xlsx"), "sheets")
        self.assertEqual(assignment_domain("检查 abc.PPTX"), "presentation")
        self.assertEqual(assignment_domain("检查 abc.pptxnew"), "general")

    def test_spreadsheet_and_translation_gaps_do_not_mix_or_enable_writes(self):
        for i, text in enumerate(["核对 Excel 数据", "翻译合同", "核对电子表格"]):
            self.record(str(i), False, expected_result="inspect", instruction=text)
        (proposal,) = self.manager.growth.snapshot()["proposals"]
        self.assertIn("表格", proposal["title"])
        self.manager.growth.decide(proposal["proposal_id"], approved=True)
        (spec,) = self.manager.store.list_specs()
        self.assertEqual(spec.capability_profile.value, "workspace_inspect")
        other = replace(self.work, instruction="汇总另一件事", expected_result="inspect")
        self.assertIsNone(self.manager.growth.prepare(other).context_pack)

    def test_unverified_results_cannot_promote_and_active_failures_are_recoverable(self):
        ticket = replace(self.work, expected_result="inspect")
        self.assertIsNone(OrganPlasticityEngine.is_success(ticket, OrganResult("new", ticket.organ_id, True, "done")))
        for result in (
            OrganResult("new", ticket.organ_id, False, "模型声称错误"),
            OrganResult("new", ticket.organ_id, False, "容器不可用", exit_code=-1, verification_passed=False),
            OrganResult("other", ticket.organ_id, True, "错误的工单", verification_passed=True),
        ):
            self.assertIsNone(OrganPlasticityEngine.is_success(ticket, result))
        spec = self.manager.create_trial(proposed(), expected_result="inspect", approved=True)
        self.manager.lifecycle(spec.organ_id, "promote")
        for i in range(2):
            self.manager.record_outcome(OrganOutcome(str(i), spec.organ_id, False))
        weak = self.manager.get_spec(spec.organ_id)
        self.assertEqual(weak.status.value, "dormant")
        self.assertLess(weak.weight, spec.weight)
        self.assertEqual(self.manager.lifecycle(spec.organ_id, "revive").status.value, "active")

    def manual(self, name, **changes):
        raw = asdict(proposed())
        raw.pop("anchor_concept_id")
        raw.pop("rationale")
        return self.manager.create_manual({**raw, "display_name": name, "pinned": False, **changes})

    def test_merge_requires_stable_compatible_idle_pair_and_rolls_back_on_failure(self):
        winner = self.manual("甲", pinned=True)
        loser = self.manual("乙", trigger_cues=[*winner.trigger_cues[:-1], "extra cue"])
        self.manager.write_memory(loser.organ_id, "不可传给甲")
        growth = self.manager.growth
        (proposal,) = growth.snapshot()["proposals"]
        self.assertEqual(proposal["kind"], "merge")
        self.assertEqual(growth.snapshot(busy={loser.organ_id})["proposals"], [])
        with self.assertRaises(ValueError):
            growth.decide(proposal["proposal_id"], approved=True, busy={winner.organ_id})
        self.manager.edit(loser.organ_id, {"config": {"mcp": {"mode": "none"}}})
        with self.assertRaises(ValueError):
            growth.decide(proposal["proposal_id"], approved=True)
        self.manager.edit(loser.organ_id, {"config": {"mcp": {"mode": "inherit_all"}}})
        (proposal,) = growth.snapshot()["proposals"]
        with patch.object(self.manager.store, "save_growth_decision", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                growth.decide(proposal["proposal_id"], approved=True)
        self.assertEqual(self.manager.get_spec(loser.organ_id).status.value, "active")
        self.assertNotIn("extra cue", self.manager.get_spec(winner.organ_id).trigger_cues)
        growth.decide(proposal["proposal_id"], approved=True)
        kept = self.manager.get_spec(winner.organ_id)
        self.assertIn("extra cue", kept.trigger_cues)
        self.assertEqual((kept.config, kept.allowed_tools), (winner.config, winner.allowed_tools))
        self.assertEqual(self.manager.read_memory(loser.organ_id), "不可传给甲")
        self.assertEqual(self.manager.read_memory(winner.organ_id), "")
        self.assertEqual(self.manager.get_spec(loser.organ_id).retired_reason, "merged_into:" + winner.organ_id)

    def test_api_refuses_client_capabilities_and_boolean_lookalikes(self):
        from human_agent.dashboard.api.specialist_growth import specialist_growth_request
        brain = SimpleNamespace(dynamic_organs=self.manager, busy_organ_ids=lambda: set(), list_managed_organs=lambda: [])
        self.record("a", False)
        self.record("b", False)
        status, data = specialist_growth_request(brain, "GET", {})
        self.assertEqual(status, 200)
        proposal_id = data["proposals"][0]["proposal_id"]
        for payload in ({"approved": 1}, {"approved": True, "allowed_tools": ["write_workspace_file"]}, {}):
            status, _ = specialist_growth_request(brain, "POST", {"proposal_id": proposal_id, **payload})
            self.assertEqual(status, 400)
        self.assertFalse(self.manager.store.list_specs())
        status, _ = specialist_growth_request(brain, "POST", {"proposal_id": proposal_id, "approved": True})
        self.assertEqual(status, 200)
        status, _ = specialist_growth_request(brain, "POST", {"proposal_id": proposal_id, "approved": True})
        self.assertEqual(status, 409)


class GrowthDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_settled_delivery_coaches_only_the_next_matching_dispatch(self):
        from human_agent.contracts import BrainReviewAction, BrainReviewDecision, EventKind, NeuralEvent, SignalLamp
        from human_agent.core.bus import NerveBus
        from human_agent.core.supervisor import SupervisorBrain
        from test_organ_review import Reviewer, Worker

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        graph = SQLiteGraphStore()
        self.addCleanup(graph.close)
        manager = DynamicOrganManager(graph.open_dynamic_organs(Path(tmp.name)), auto_spawn="off")
        bus = NerveBus()
        brain = SupervisorBrain(bus, graph, Reviewer([BrainReviewDecision(BrainReviewAction.DELIVER)] * 3))
        self.addAsyncCleanup(bus.stop)
        self.addAsyncCleanup(brain.stop)
        worker = Worker("first", [
            dict(success=False, one_line_summary="SECRET", verification_passed=False, verification_exit_code=1, exit_code=1),
            dict(success=True, one_line_summary="done", verification_passed=True),
            dict(success=True, one_line_summary="done", verification_passed=True),
        ])
        brain.register_organ(worker)
        brain.set_dynamic_organs(manager, lambda spec: worker)
        finished = asyncio.Queue()
        bus.tap(lambda e: finished.put_nowait(e.payload["task_id"])
                if e.kind == EventKind.BRAIN_REPLY and e.payload.get("task_id") else None)
        bus.start()
        for index, text in enumerate(["检查前端测试", "前端检查", "检查后端测试"]):
            await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {
                "text": text, "session_id": f"session_{index}", "request_id": f"request_{index}",
            }))
            await asyncio.wait_for(finished.get(), 3)
        first, next_match, other = worker.tickets
        self.assertNotIn("验收失败", str(first.context_pack))
        self.assertIn("验收失败", next_match.context_pack.render())
        self.assertNotIn("SECRET", next_match.context_pack.render())
        self.assertNotIn("验收失败", str(other.context_pack))
        self.assertEqual(sum(r.samples for r in manager.routing.stats()), 3)

    async def test_live_dashboard_rejects_stale_trial_and_keeps_decision_after_reload(self):
        import os

        import httpx

        from human_agent.bootstrap import assemble_system

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with patch.dict(os.environ, {"HUMAN_AGENT_AUTO_SPAWN_ORGAN": "confirm"}):
            bundle = assemble_system(Path(tmp.name), port=0)
        self.addCleanup(bundle.store.close)
        self.addCleanup(bundle.telemetry.close)
        self.addAsyncCleanup(bundle.bus.stop)
        self.addAsyncCleanup(bundle.brain.stop)
        self.addAsyncCleanup(bundle.dashboard.stop)
        bundle.bus.start()
        manager = bundle.brain.dynamic_organs
        path = "/api/organs/growth"
        async with httpx.AsyncClient(base_url=await bundle.dashboard.start(), trust_env=False) as client:
            for root in ("r1", "r2"):
                work = OrganTicket(root, "organ_code_hands", "运行前端单测", expected_result="tests")
                self.assertTrue(manager.routing.record(work, OrganResult(root, work.organ_id, False, "wrong", exit_code=1)))
            response = await client.get(path)
            self.assertEqual(response.status_code, 200, response.text)
            (proposal,) = response.json()["proposals"]
            decision = {"proposal_id": proposal["proposal_id"], "approved": True}
            responses = await asyncio.gather(*(client.post(path, json=decision) for _ in range(2)))
            self.assertEqual(sorted(r.status_code for r in responses), [200, 409])
            reloaded = (await client.get(path)).json()
            self.assertFalse(reloaded["proposals"])
            self.assertEqual(sum(row["status"] == "trial" for row in reloaded["profiles"]), 1)
            (trial,) = manager.store.list_specs()
            self.assertIn(trial.organ_id, bundle.brain._organs)
            self.assertFalse(bundle.brain.busy_organ_ids())
