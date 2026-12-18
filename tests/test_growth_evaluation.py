"""Observable growth needs scoped receipts and a fair paired comparison."""

import copy
import hashlib
import os
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import ActiveTaskItem, ChatTurn, EventKind, NeuralEvent, OrganRoutingReceipt, SignalLamp
from human_agent.dashboard.api.workspace import project_turn


class GrowthEvaluationTests(unittest.TestCase):
    def test_trace_reads_actual_usage_once_and_preserves_legacy_shape(self):
        turn = ChatTurn("s", "r", "private")
        for payload in [
            {"usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14, "cached_tokens": 7},
             "total_tokens": 14},
            {"input_tokens": 2, "output_tokens": 3, "total_tokens": 5},
        ]:
            project_turn(turn, NeuralEvent(EventKind.LLM_TRACE, SignalLamp.GREEN, "model", payload), None)
        self.assertEqual(turn.metrics, {"input_tokens": 12, "output_tokens": 7, "total_tokens": 19, "cached_tokens": 7})

    def test_empty_population_has_no_zero_scores(self):
        from human_agent.dashboard.api.evaluation import growth_metrics

        report = growth_metrics(None, None, None, "empty", None)
        for metric in report["metrics"].values():
            self.assertIsNone(metric["value"])
            self.assertEqual(metric["samples"], 0)
        self.assertEqual(report["assessed_tasks"], 0)

    def test_only_visible_settled_receipts_rework_and_corrections_count_once(self):
        from human_agent.dashboard.api.evaluation import growth_metrics

        graph = SQLiteGraphStore()
        self.addCleanup(graph.close)
        history = graph.open_conversations()
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root)
            organs = graph.open_dynamic_organs(workspace)
            other = graph.open_dynamic_organs(workspace / "other")
            for session in ("s", "other"):
                history.create_session(session)
            for index, (session, success) in enumerate([
                ("s", False), ("s", False), ("s", True), ("s", True), ("s", True), ("s", True), ("other", True),
            ]):
                task_id = f"t{index}"
                task = ActiveTaskItem(task_id, "a", "private", "private", status="completed" if success else "failed",
                                      organ_origin="brain_generated")
                turn = ChatTurn(session, task_id, "private", status="replied", tasks=[task],
                                metrics={"total_tokens": 22} if index == 2 else {})
                history.add_turn(turn)
                receipt = OrganRoutingReceipt(task_id, task_id, "a", "file:test", success, index == 2, 100, 2)
                (other if index == 5 else organs).save_routing_receipt(receipt)
                if index == 3:
                    organs.correct_routing_receipt("a", task_id, "now")
            graph._conn.execute("""UPDATE organ_routing_receipts SET evidence_code =
                                 CASE success WHEN 0 THEN 'verification_failed' ELSE 'readback' END""")
            proactive = SimpleNamespace(workspace_observations=lambda *a, **k: [
                {"feedback": feedback} for feedback in ("helpful", "dismissed", None, "handled")
            ])
            skill = SimpleNamespace(growth_drafts=lambda sid: [SimpleNamespace(
                status="approved", verification_receipt="private", usage={"t2": "failed", "t4": "passed"},
            )])
            report = growth_metrics(graph, history, proactive, "s", workspace, skill)
        self.assertNotIn("private", json.dumps(report))
        self.assertEqual(report["assessed_tasks"], 5)
        self.assertEqual(report["metrics"]["first_pass"]["value"], .2)
        self.assertEqual(report["metrics"]["repeated_errors"]["value"], .5)
        self.assertEqual(report["metrics"]["elapsed_ms"]["value"], 100)
        self.assertEqual(report["metrics"]["tokens"]["samples"], 1)
        self.assertEqual(report["metrics"]["proactive_helpful"]["value"], .5)
        self.assertEqual(report["features"]["skills"]["passed"], 1)
        self.assertEqual(report["features"]["specialists"]["samples"], 5)

    def test_goal_mismatch_and_violated_rule_do_not_count_as_success(self):
        from human_agent.dashboard.api.evaluation import growth_metrics

        graph = SQLiteGraphStore()
        self.addCleanup(graph.close)
        history = graph.open_conversations()
        history.create_session("s")
        with tempfile.TemporaryDirectory() as root:
            workspace = Path(root)
            organs = graph.open_dynamic_organs(workspace)
            project = hashlib.sha256(os.fsencode(workspace.resolve())).hexdigest()
            for key, check in [("a", "mismatch"), ("b", ""), ("c", "review")]:
                task = ActiveTaskItem(key, "a", "private", "private", status="completed", goal_check=check)
                history.add_turn(ChatTurn("s", key, "private", status="replied", tasks=[task]))
                organs.save_routing_receipt(OrganRoutingReceipt(key, key, "a", "file:test", True, False, None, 2))
            graph._conn.execute("""
                INSERT INTO habit_feedback VALUES (?, 'b', 'b', 'h', 'private', 'violated', '', '', 'passed', 'now')
            """, (project,))
            for scope, state in [(project, "completed"), (project, "blocked"), ("other", "completed")]:
                graph._conn.execute("""
                    INSERT INTO workspace_goals(project_key, session_id, goal_id, revision, state_json)
                    VALUES (?, 's', ?, 1, ?)
                """, (scope, state, json.dumps({"status": state})))
            result = growth_metrics(graph, history, None, "s", workspace)
        self.assertEqual(result["metrics"]["first_pass"]["value"], 0)
        self.assertEqual(result["metrics"]["first_pass"]["samples"], 2)
        self.assertIsNone(result["metrics"]["elapsed_ms"]["value"])
        self.assertEqual(result["features"]["goals"], {"completed": 1, "blocked": 1, "samples": 2})

    def test_incomplete_token_traces_are_not_a_cost_saving(self):
        from human_agent.dashboard.api.evaluation import growth_metrics

        turn = ChatTurn("s", "r", "private", status="replied")
        for payload in ({"usage": {"total_tokens": 100}}, {"status": "ok", "model": "model"}):
            project_turn(turn, NeuralEvent(EventKind.LLM_TRACE, SignalLamp.GREEN, "model", payload), None)
        history = SimpleNamespace(list_turns=lambda *a, **k: [turn])
        report = growth_metrics(None, history, None, "s", None)
        self.assertIsNone(report["metrics"]["tokens"]["value"])


class PairedGrowthTests(unittest.TestCase):
    @staticmethod
    def arm():
        return {
            "schema": 1, "mode": "live", "controls": {"model": "m", "suite": "fixed"},
            "source": "a", "repeats": 3,
            "trials": [{"id": key, "repeat": repeat, "passed": key == "a", "elapsed_ms": 10,
                        "first_pass": key == "a", "tokens": None, "repeated_errors": False}
                       for key in ("a", "b") for repeat in range(3)],
        }

    def test_pairing_counts_independent_tasks_and_suppresses_claims(self):
        from human_agent.core.evaluation import compare

        base = self.arm()
        now = copy.deepcopy(base)
        now["source"] = "b"
        now["trials"].reverse()
        for row in now["trials"]:
            row.update(passed=True, first_pass=True, tokens=11, elapsed_ms=6)
        result = compare(base, now)
        self.assertEqual(result["independent_tasks"], 2)
        self.assertEqual(result["paired_runs"], 6)
        self.assertEqual(result["improved"], ["b"])
        self.assertEqual(result["regressed"], [])
        self.assertEqual(result["metrics"]["first_pass"]["relative_change"], 1)
        self.assertEqual(result["metrics"]["elapsed_ms"]["relative_change"], -.4)
        self.assertIsNone(result["metrics"]["tokens"]["relative_change"])
        self.assertIsNone(result["metrics"]["repeated_errors"]["relative_change"])
        self.assertIsNone(result["metrics"]["first_pass"]["target_met"])

    def test_missing_repeat_excludes_the_whole_task_from_cost_comparison(self):
        from human_agent.core.evaluation import compare

        base, now = self.arm(), self.arm()
        for row in base["trials"]:
            row["tokens"] = 12
        for row in now["trials"]:
            row["tokens"] = 6 if row["id"] == "b" else 2
        now["trials"][0]["tokens"] = None
        metrics = compare(base, now)["metrics"]["tokens"]
        self.assertEqual(metrics["paired_runs"], 3)
        self.assertEqual(metrics["tasks"], 1)
        self.assertEqual(metrics["relative_change"], -.5)
        self.assertIsNone(metrics["delta_ci95"])
        self.assertIsNone(metrics["target_met"])

    def test_unpaired_duplicate_or_incompatible_runs_rejected(self):
        from human_agent.core.evaluation import compare

        for change in [
            lambda data: data["controls"].update(model="different"),
            lambda data: data["trials"].pop(),
            lambda data: data["trials"].append(data["trials"][0]),
            lambda data: data["trials"][0].update(repeat=4),
            lambda data: data["trials"][0].update(tokens=-1),
            lambda data: data["trials"][0].update(tokens=0),
            lambda data: data["trials"][0].update(tokens=1.5),
            lambda data: data["trials"][0].update(first_pass=True, passed=False),
            lambda data: data["trials"][0].update(elapsed_ms=float("nan")),
        ]:
            base, now = self.arm(), self.arm()
            change(now)
            with self.assertRaises(ValueError):
                compare(base, now)


class GrowthRunnerTests(unittest.TestCase):
    def test_growth_checks_fail_closed_and_do_not_report_simulated_product_gains(self):
        import asyncio
        from unittest.mock import patch
        from scripts import eval_growth

        class Example(unittest.TestCase):
            def test_pass(self):
                pass

            @unittest.skip("private reason")
            def test_skipped(self):
                pass

        with patch.object(eval_growth, "_growth_checks", lambda: list(unittest.defaultTestLoader.loadTestsFromTestCase(Example))):
            report = asyncio.run(eval_growth.evaluate("growth", 2))
        self.assertEqual((report["passed"], report["independent_tasks"]), (2, 2))
        self.assertNotIn("private reason", json.dumps(report))
        self.assertIsNone(report["metrics"]["first_pass"]["value"])
        self.assertIsNone(eval_growth.compare(report, report)["metrics"]["elapsed_ms"]["target_met"])
        with patch.object(eval_growth, "_growth_checks", return_value=[]), self.assertRaises(ValueError):
            asyncio.run(eval_growth.evaluate("growth", 1))

    def test_live_guard_and_token_coverage(self):
        from scripts.eval_harness import CaseOutcome, _live_outcome

        case = CaseOutcome("live_remember_habit_sqlite", "Live", True, 14, "sensitive")
        result = _live_outcome(case, [{"status": "request_error", "attempts": 1}])
        self.assertFalse(result.passed)
        self.assertIsNone(result.tokens)
        case = CaseOutcome("live_remember_habit_sqlite", "Live", True, 14, "sensitive")
        result = _live_outcome(case, [{"status": "ok", "attempts": 2, "usage": {"total_tokens": 8}}])
        self.assertIsNone(result.tokens)
        self.assertFalse(result.first_pass)

    def test_runner_strips_task_text_and_keeps_regressions_separate(self):
        import asyncio
        from unittest.mock import patch
        from scripts import eval_growth

        async def offline():
            return {"cases": [{"id": "regression", "detail": "private prompt", "dimension": "secret",
                               "latency_ms": 9, "passed": True}]}

        with patch.object(eval_growth.harness, "run_offline_eval", offline):
            report = asyncio.run(eval_growth.evaluate("offline", 2))
        self.assertNotIn("private prompt", json.dumps(report))
        self.assertNotIn("secret", json.dumps(report))
        self.assertEqual(report["independent_tasks"], 1)
        self.assertEqual(report["passed"], 2)
        self.assertIsNone(report["metrics"]["first_pass"]["value"])
        self.assertIsNone(report["metrics"]["tokens"]["value"])


class GrowthHttpTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_projection_is_read_only_and_omits_text_and_other_sessions(self):
        import asyncio
        from unittest.mock import patch

        import httpx

        from human_agent.bootstrap import assemble_system
        from scripts.eval_growth import workspace_snapshot

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            system = assemble_system(Path(tmp), port=0)
            system.bus.start()
            try:
                url = await system.dashboard.start()
                async with httpx.AsyncClient(base_url=url, trust_env=False) as client:
                    history = system.store.open_conversations()
                    for name, tokens in (("a", 17), ("b", 101)):
                        history.create_session(name)
                        history.add_turn(ChatTurn(name, name, "secret", status="replied",
                                                  metrics={"total_tokens": tokens}))
                    path = "/api/evaluation?session_id=a"
                    response = await client.get(path)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertNotIn("secret", response.text)
                    self.assertEqual(response.json()["metrics"]["tokens"]["value"], 17)
                    self.assertEqual((await client.post(path, json={})).status_code, 405)
                    self.assertEqual((await client.get(path + "&session_id=b")).status_code, 404)
                    self.assertEqual((await client.get("/api/evaluation?session_id=unknown")).status_code, 404)
                    snapshot = await asyncio.to_thread(workspace_snapshot, system.dashboard.bound_port, "b")
                    self.assertEqual(snapshot["metrics"]["tokens"]["value"], 101)
                    self.assertNotIn("secret", json.dumps(snapshot))
            finally:
                await system.dashboard.stop()
                await system.brain.stop()
                await system.bus.stop()
                system.telemetry.close()
                system.store.close()
