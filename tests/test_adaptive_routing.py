"""Evidence-based assignment respects the original execution and authorization boundaries."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import (
    DynamicOrganSpec, OrganCapabilityProfile, OrganLifecycleStatus, OrganOrigin, OrganResult, OrganTicket,
)
from human_agent.core.dynamic_organs import DynamicOrganManager


def ticket(organ_id="organ_code_hands", task_id="new", text="运行前端单测", **kwargs):
    return OrganTicket(task_id, organ_id, text, user_request=text, expected_result=kwargs.pop("expected_result", "tests"),
                       **kwargs)


def engineer(organ_id="dyn_checks"):
    return DynamicOrganSpec(
        organ_id, "checks", "验收专员", OrganOrigin.MANUAL, OrganCapabilityProfile.ENGINEERING_SANDBOX,
        ["运行前端单测"], "在隔离环境验收", "SKILL.md", status=OrganLifecycleStatus.ACTIVE, runtime_backend="builtin_code",
    )


class AdaptiveRoutingTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        self.db = self.workspace / "old.db"
        with closing(sqlite3.connect(self.db)) as connection:
            connection.executescript("CREATE TABLE legacy(value TEXT); INSERT INTO legacy VALUES ('preserved');")
        self.manager = self.open_registry()
        self.router = self.manager.routing
        self.own = ticket()
        self.other = engineer()

    def open_registry(self):
        graph = SQLiteGraphStore(self.db)
        self.addCleanup(graph.close)
        return DynamicOrganManager(graph.open_dynamic_organs(self.workspace))

    def record(self, organ_id, i, *, ok=True, text="运行前端单测", rework=0, duration=800, steps=3):
        work = ticket(organ_id, f"{organ_id}-{i}", text, followup_round=rework)
        result = OrganResult(work.task_id, organ_id, ok, "", exit_code=0 if ok else 1, learning_outcome=ok)
        return self.router.record(work, result, duration_ms=duration, steps=steps)

    def select(self, work=None, candidate=None, **kwargs):
        work = work or self.own
        candidate = candidate or self.other
        return self.router.select(
            work, specs={candidate.organ_id: candidate},
            available_ids=kwargs.pop("available_ids", {work.organ_id, candidate.organ_id}),
            energies=kwargs.pop("energies", {}), **kwargs,
        )

    def histories(self, **primary):
        for i in range(3):
            self.assertTrue(self.record(self.own.organ_id, i, **primary))
            self.assertTrue(self.record(self.other.organ_id, i))

    def test_cold_start_and_task_type_isolation(self):
        self.assertEqual(self.select().organ_id, self.own.organ_id)
        for i in range(2):
            self.record(self.own.organ_id, i, ok=False)
            self.record(self.other.organ_id, i)
        self.assertEqual(self.select().organ_id, self.own.organ_id)
        self.record(self.own.organ_id, 2, ok=False)
        self.record(self.other.organ_id, 2)
        decision = self.select()
        self.assertEqual((decision.organ_id, decision.reason), (self.other.organ_id, "higher_score"))
        scores = {row["organ_id"]: row for row in decision.to_dict()["candidates"]}
        self.assertEqual(scores[self.own.organ_id]["failures"], 3)
        self.assertEqual(scores[self.other.organ_id]["successes"], 3)
        self.assertGreater(scores[self.other.organ_id]["score"], scores[self.own.organ_id]["score"])
        backend = self.select(ticket(text="运行后端单测"), energies={self.other.organ_id: .9})
        self.assertNotEqual(decision.task_type, backend.task_type)
        self.assertEqual(backend.organ_id, self.own.organ_id)
        self.assertEqual(self.select(ticket(expected_result="command")).organ_id, self.own.organ_id)

    def test_runtime_steps_and_rework_each_break_quality_ties_but_missing_is_not_zero(self):
        for measured in ({"duration": 60000}, {"steps": 32}, {"rework": 2}, {"duration": 0, "steps": None}):
            with self.subTest(measured=measured):
                for i in range(3):
                    self.record(self.own.organ_id, (i, str(measured)), **measured)
                    self.record(self.other.organ_id, (i, str(measured)))
                expected = self.other.organ_id if measured.get("duration", 1) else self.own.organ_id
                self.assertEqual(self.select().organ_id, expected)
                # Each comparison starts with a different empty database.
                self.db = self.db.with_name("next-" + self.db.name)
                self.router = self.open_registry().routing

    def test_recent_window_is_per_organ_and_queries_only_eligible_ids(self):
        for i in range(34):
            self.record(self.own.organ_id, i, ok=i < 2)
            self.record(self.other.organ_id, i)
            self.record("dyn_unrelated", i)
        with patch.object(self.manager.store, "routing_stats", wraps=self.manager.store.routing_stats) as query:
            decision = self.select()
        self.assertEqual(set(query.call_args.kwargs.get("organ_ids", [])), {self.own.organ_id, self.other.organ_id})
        self.assertEqual(decision.organ_id, self.other.organ_id)
        self.assertEqual([(row["samples"], row["successes"]) for row in decision.candidates], [(32, 0), (32, 32)])
        self.assertFalse(self.record(self.own.organ_id, 0))
        self.assertEqual(len(self.router.stats(decision.task_type)), 3)
        self.assertEqual(self.router.stats("command:frontend"), [])

    def test_read_only_inspection_needs_access_to_the_requested_source(self):
        work = ticket("organ_search_eyes", text="调研前端文档 https://example.test/", expected_result="inspect")
        candidate = replace(self.other, runtime_backend="langgraph", capability_profile=OrganCapabilityProfile.RESEARCH_READONLY)
        for organ_id in (candidate.organ_id, work.organ_id):
            for i in range(3):
                trial = replace(work, organ_id=organ_id, task_id=str(i))
                ok = organ_id == candidate.organ_id
                self.assertTrue(self.router.record(trial, OrganResult(trial.task_id, organ_id, ok, "", learning_outcome=ok)))
        def select(spec):
            return self.select(work, candidate=spec, energies={spec.organ_id: .9}).organ_id

        self.assertEqual(select(candidate), candidate.organ_id)
        self.assertEqual(select(replace(candidate, allowed_tools=["read_file_slice"])), work.organ_id)
        self.assertEqual(select(replace(candidate, capability_profile=OrganCapabilityProfile.WORKSPACE_INSPECT)), work.organ_id)
        self.assertEqual(select(replace(candidate, allowed_tools=["request_missing_input"])), work.organ_id)

    def test_actual_registered_sandbox_can_replace_builtin(self):
        spec = self.manager.create_manual({
            "display_name": "工程验收员", "capability_profile": "engineering_sandbox",
            "trigger_cues": ["运行前端单测", "单测验收", "检查界面", "测试页面", "前端验收"],
            "core_summary": "验收前端项目", "skill_markdown": "# 在沙箱运行前端测试",
        })
        self.other = self.manager.get_spec(spec.organ_id)
        self.histories(ok=False)
        self.assertEqual(self.select().organ_id, spec.organ_id)

    def test_protected_tickets_and_capabilities_are_never_replaced(self):
        self.histories(ok=False)
        self.assertEqual(self.select(locked=True).organ_id, self.own.organ_id)
        self.assertEqual(self.select(available_ids={self.own.organ_id}).organ_id, self.own.organ_id)
        for changes in (
            {"user_request": "让代码专员运行前端单测"}, {"user_request": "让验收专员运行前端单测"},
            {"cli_session_id": "existing"}, {"root_task_id": "existing"}, {"followup_round": 1},
            {"plan_id": "plan"}, {"peer_id": "peer"}, {"proactive": True},
            {"approved_command": "pytest"}, {"restricted_tools": ["read_file_slice"]}, {"read_only": True},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.select(replace(self.own, **changes)).organ_id, self.own.organ_id)
        for changes in (
            {"capability_profile": OrganCapabilityProfile.WORKSPACE_INSPECT},
            {"status": OrganLifecycleStatus.DORMANT}, {"status": OrganLifecycleStatus.TRIAL},
            {"allowed_tools": ["read_file_slice"]}, {"trigger_cues": ["测试无关"]},
            {"runtime_backend": "codex"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.select(candidate=replace(self.other, **changes)).organ_id, self.own.organ_id)
        self.other.config.execution.default_scope_paths = ["restricted/**"]
        self.assertEqual(self.select(replace(self.own, scope_paths=["public"])).organ_id, self.own.organ_id)

    def test_dynamic_source_never_expands_scope_tools_or_approval(self):
        source = replace(engineer("dyn_source"), display_name="原专员")
        work = ticket(source.organ_id, scope_paths=["src"])
        for i in range(3):
            self.record(source.organ_id, i, ok=False)
            self.record(self.other.organ_id, i)

        def chosen():
            return self.router.select(work, specs={spec.organ_id: spec for spec in (source, self.other)},
                                      available_ids={source.organ_id, self.other.organ_id}, energies={}).organ_id

        self.assertEqual(chosen(), self.other.organ_id)
        source.config.execution.extra_approval_tools = ["run_workspace_command"]
        self.assertEqual(chosen(), source.organ_id)
        source.config.execution.extra_approval_tools = []
        source.config.execution.default_scope_paths = ["src"]
        self.assertEqual(chosen(), source.organ_id)
        source.config.execution.default_scope_paths = []
        source.allowed_tools = ["run_workspace_command"]
        self.assertEqual(chosen(), source.organ_id)

    def test_cli_reassignment_and_manual_selection(self):
        ids = {"organ_codex", "organ_claude_code"}
        for organ_id in ids:
            success = organ_id == "organ_claude_code"
            for i in range(3):
                work = ticket(organ_id, str(i), "修复前端", expected_result="code_change")
                result = OrganResult(work.task_id, organ_id, success, "", verification_passed=success,
                                     verification_exit_code=0 if success else 1,
                                     merge_approved=True if success else None, changed_files=["src/a"], commit_sha="abc")
                self.assertTrue(self.router.record(work, result))
        for text, expected in (("修复前端", "organ_claude_code"), ("让 Codex 修复前端", "organ_codex")):
            decision = self.router.select(ticket("organ_codex", text=text, expected_result="code_change"),
                                          specs={}, available_ids=ids, energies={})
            self.assertEqual(decision.organ_id, expected)

    def test_unverified_delivery_denial_or_wrong_receipt_is_neutral(self):
        result = OrganResult(self.own.task_id, self.own.organ_id, True, "模型说成功")
        for changes in (
            {}, {"approval_denied": True, "verification_passed": False}, {"needs_input": True, "exit_code": 1},
            {"baseline_approved": False, "exit_code": -1}, {"merge_approved": False, "verification_passed": True},
            {"organ_id": "other", "learning_outcome": True}, {"task_id": "other", "learning_outcome": True},
        ):
            with self.subTest(changes=changes):
                self.assertFalse(self.router.record(self.own, replace(result, **changes)))
        self.assertFalse(self.router.record(self.own, replace(result, learning_outcome=True), allow_success=False))
        self.assertFalse(self.router.record(replace(self.own, expected_result="code_change"), result))
        self.assertFalse(self.router.record(replace(self.own, expected_result="file"), result))
        self.assertEqual(self.router.stats(), [])
        artifact = replace(result, artifact_paths=["out.md"], learning_outcome=True)
        self.assertTrue(self.router.record(replace(self.own, expected_result="file"), artifact))
        self.assertEqual(self.router.stats()[0].successes, 1)

    def test_only_final_root_receipt_survives_replay_correction_and_reopen(self):
        work = replace(self.own, task_id="retry", root_task_id="root", followup_round=1)
        result = OrganResult("retry", work.organ_id, True, "", learning_outcome=True, duration_ms=412)
        self.assertTrue(self.router.record(work, result, steps=5))
        self.assertFalse(self.router.record(work, result, steps=6))
        self.manager.correct_outcome(work.organ_id, "root")
        self.router = self.open_registry().routing
        self.assertFalse(self.router.correct(work.organ_id, "root"))
        self.assertFalse(self.router.record(work, result))
        stat, = self.router.stats()
        self.assertEqual((stat.samples, stat.successes, stat.corrections, stat.reworks), (1, 0, 1, 1))
        self.assertEqual((stat.mean_steps, stat.mean_duration_ms), (5, 412))
        with closing(sqlite3.connect(self.db)) as connection:
            self.assertEqual(connection.execute("SELECT * FROM legacy").fetchone(), ("preserved",))

    def test_corrected_winner_loses_to_original_and_stats_failure_keeps_original(self):
        self.histories(rework=1)
        self.assertEqual(self.select().organ_id, self.other.organ_id)
        self.assertTrue(self.router.correct(self.other.organ_id, f"{self.other.organ_id}-0"))
        self.assertEqual(self.select().organ_id, self.own.organ_id)
        with patch.object(self.manager.store, "routing_stats", side_effect=RuntimeError("store offline")):
            with self.assertLogs("human_agent.core.dynamic_organs", level="WARNING"):
                decision = self.select()
        self.assertEqual((decision.organ_id, decision.reason), (self.own.organ_id, "history_unavailable"))


if __name__ == "__main__":
    unittest.main()
