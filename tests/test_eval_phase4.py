"""Phase 4 evaluation keeps measured receipts separate from synthetic comparisons."""

import copy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from human_agent.contracts import ActiveTaskItem, ChatTurn
from human_agent.dashboard.api.evaluation import growth_metrics


class PhaseFourMetricsTests(unittest.TestCase):
    def test_live_costs_require_complete_attempts_and_count_overlapping_wait_once(self):
        from human_agent.contracts import ChatApproval, NeuralEvent, EventKind, SignalLamp
        from human_agent.dashboard.api.workspace import project_turn
        def at(second):
            return f"2026-12-17T00:00:{second:02d}+00:00"
        turn = ChatTurn("s", "r", "task", created_at=at(0), status="replied")
        turn.approvals = [ChatApproval(str(i), "o", "", "", "", at(i)) for i in [1, 3]]
        for i in (1, 3):
            project_turn(turn, NeuralEvent(EventKind.SPINAL_RELEASED, SignalLamp.GREEN, "o",
                         {"task_id":str(i), "approved":True}, created_at=at(i+4)), None)
        task = ActiveTaskItem("a", "o", "o", "ok", status="completed",
                              followup_timeline=[{"specialist_tokens": 32, "review_tokens": 5},
                                                 {"specialist_tokens": 11, "review_tokens": 9}])
        def update():
            project_turn(turn, NeuralEvent(EventKind.ORGAN_PROGRESS, SignalLamp.GREEN, "o",
                         {"task":task.to_dict()}, created_at=at(12)), None)
        update()
        self.assertEqual(turn.metrics["user_wait_ms"], 6000)
        self.assertEqual(turn.metrics["end_to_end_ms"], 12000)
        self.assertEqual(turn.metrics["specialist_tokens"], 43)
        self.assertEqual(turn.metrics["review_tokens"], 14)
        task.followup_timeline[-1].pop("review_tokens")
        update()
        self.assertNotIn("review_tokens", turn.metrics)

    def test_only_eligible_first_failures_are_repair_samples_and_corrections_revoke_credit(self):
        assignments = []
        settled = []
        turns = []
        for key, first_failed, eligible, corrected, revoked, outcome in [
            ("a", True, True, True, False, "passed"),
            ("b", True, True, True, True, "passed"),
            ("c", True, True, False, False, "failed"),
            ("d", True, False, False, False, "failed"),
            ("e", False, False, False, False, "passed"),
            ("f", False, False, False, False, "unknown"),
        ]:
            passed = outcome == "passed"
            task = ActiveTaskItem(key, "o", "sensitive", "sensitive", status="completed" if passed else "failed",
                                  followup_timeline=[{"duration_ms": 10}] * (1 + int(corrected)))
            turns.append(ChatTurn("s", key, "sensitive", status="replied", tasks=[task]))
            settled.append({"root": key, "task_id": key, "corrected": revoked, "outcome": outcome,
                            "state": {"root": key, "first_failed": first_failed, "correction_eligible": eligible,
                                      "corrected": corrected, "repair_count": int(corrected), "outcome": outcome}})
            if key == "a":
                assignments.append(dict(root_task_id=key, organ_id="o", task_type="file", success=True,
                                        evidence_code="readback", corrected=False, rework=False))
        history = SimpleNamespace(list_turns=lambda *args: turns)
        graph = SimpleNamespace(evaluation_receipts=lambda *args: {"assignments": assignments, "settlements": settled})
        report = growth_metrics(graph, history, None, "s", Path("."))
        metrics = report["metrics"]
        self.assertEqual(len(metrics), 7)
        self.assertEqual(report["assessed_tasks"], 5)
        self.assertEqual(metrics["first_pass"]["value"], .2)
        self.assertEqual(metrics["autonomous_correction"]["value"], 1 / 3)
        self.assertEqual(metrics["autonomous_correction"]["samples"], 3)
        self.assertEqual(metrics["autonomous_correction"]["numerator"], 1)
        self.assertEqual(metrics["elapsed_ms"]["value"], 14)
        self.assertIsNone(metrics["skill_match"]["value"])
        self.assertNotIn("sensitive", json.dumps(report))

    def test_does_not_guess_skill_labels_or_partial_costs(self):
        from human_agent.core.evaluation import skill_accuracy

        self.assertIsNone(skill_accuracy(None, "foo"))
        self.assertIsNone(skill_accuracy(["foo"], None))
        self.assertTrue(skill_accuracy([], ""))
        self.assertFalse(skill_accuracy([], "foo"))
        self.assertTrue(skill_accuracy(["foo", "bar"], "bar"))
        self.assertFalse(skill_accuracy(["foo"], ""))
        turn = ChatTurn("s", "r", "private", status="replied",
                        metrics={"planning_tokens": 10, "specialist_tokens": -1, "user_wait_ms": 0})
        report = growth_metrics(None, SimpleNamespace(list_turns=lambda *a: [turn]), None, "s", None)
        self.assertEqual(report["costs"]["planning_tokens"]["value"], 10)
        self.assertEqual(report["costs"]["user_wait_ms"]["value"], 0)
        self.assertIsNone(report["costs"]["specialist_tokens"]["value"])
        self.assertIsNone(report["metrics"]["tokens"]["value"])

    def test_sqlite_counts_original_mistakes_once_after_repair_and_respects_scope_and_retraction(self):
        import hashlib
        import os
        import tempfile
        from human_agent.adapters.storage.sqlite import SQLiteGraphStore
        from human_agent.contracts import OrganTicket

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            project = hashlib.sha256(os.fsencode(workspace.resolve())).hexdigest()
            graph = SQLiteGraphStore(workspace / "brain.db")
            self.addCleanup(graph.close)
            history = graph.open_conversations()
            history.create_session("s")
            generation = history.session_generation("s")
            for root, failed in [("t1", True), ("t2", True), ("t3", False), ("t4", True)]:
                task = ActiveTaskItem(root, "o", "private", "", status="completed")
                history.add_turn(ChatTurn("s", root, "private", status="replied", tasks=[task]))
                ticket = OrganTicket(root, "o", "private", session_id="s")
                report = dict(root=root, outcome="passed", first_failed=failed, correction_eligible=failed,
                              corrected=failed, repair_count=int(failed), checks=[dict(key="date", status="passed")],
                              first_checks=[dict(key="date", status="failed" if failed else "passed")])
                scope = project if root != "t4" else "elsewhere"
                self.assertTrue(history.settle_acceptance(scope, generation, ticket, "bulletin", report))
                self.assertFalse(history.settle_acceptance(scope, generation, ticket, "bulletin", report))
            result = growth_metrics(graph, history, None, "s", workspace)
            self.assertEqual(result["assessed_tasks"], 3)
            self.assertEqual(result["metrics"]["repeated_errors"]["value"], .5)
            self.assertEqual(result["metrics"]["autonomous_correction"]["numerator"], 2)
            self.assertTrue(history.revoke_acceptance(project, "t2"))
            after = growth_metrics(graph, history, None, "s", workspace)
            self.assertEqual(after["metrics"]["autonomous_correction"]["value"], .5)
            self.assertIsNone(after["metrics"]["repeated_errors"]["value"])
            history.delete_session("s")
            history.create_session("s")
            empty = growth_metrics(graph, history, None, "s", workspace)
            self.assertEqual(empty["assessed_tasks"], 0)


class PhaseFourPairTests(unittest.TestCase):
    @staticmethod
    def example():
        """Fabricated in-memory importer inputs. Never exported as experimental evidence."""
        from human_agent.core.evaluation import GROUPS, fingerprint

        tasks = []
        for group, count in GROUPS.items():
            for index in range(count):
                key = f"{group}-{index}"
                task = {"id": key, "group": group, "material_sha256": fingerprint(key),
                        "answer_sha256": fingerprint(key + "-answer"), "delivery": group != "safety"}
                if group == "skills":
                    task["allowed_skills"] = [] if index % 2 else ["guide"]
                if group == "files":
                    task["previous_failure"] = {"organ": "editor", "task_type": "file", "code": "date"}
                tasks.append(task)
        manifest = {"kind": "approved_anonymized", "approval_sha256": fingerprint("fake"), "tasks": tasks}

        def arm(second):
            controls = {"suite": fingerprint(manifest), "model": "fake", "isolated": True, "blind": True,
                        **{key + "_sha256": fingerprint(key) for key in ("history", "tools", "budget", "scoring")}}
            trials = []
            for i, task in enumerate(tasks):
                for repeat in range(3):
                    fix = task["group"] == "files"
                    trials.append(dict(
                        id=task["id"], repeat=repeat, order=(i + repeat + second) % 2,
                        evidence_sha256=fingerprint([i, repeat, second]), measured_sha256=task["answer_sha256"],
                        first_sha256=fingerprint("wrong") if fix else task["answer_sha256"], reworked=fix,
                        user_corrected=False, safety_violation=False, eligible_before_repair=fix,
                        repairs=int(fix), within_budget=True, human_intervention=not second,
                        selected="guide" if task.get("allowed_skills") else "", organ="editor", task_type="file",
                        error_code="" if second else "date", duration_ms=[20, 10] if second else [40, 20],
                        decision_tokens=[10, 5], user_wait_ms=0,
                    ))
            return {"kind": "live_receipts", "controls": controls, "source": fingerprint(second),
                    "repeats": 3, "trials": trials,
                    "feedback": {fingerprint([second, "vote", i]): value
                                 for i, value in enumerate(["helpful", "mute_source", None])}}
        return manifest, arm(0), arm(1)

    def test_manifest_labels_vote_dedup_recurrence_execution_and_safety_populations(self):
        from human_agent.core.evaluation import import_pair
        data = self.example()
        result = import_pair(*data)
        metrics = result["metrics"]
        self.assertEqual(result["comparison"]["paired_runs"], 180)
        self.assertEqual(metrics["first_pass"]["samples"], 162)
        self.assertEqual(metrics["proactive_helpful"]["samples"], 2)
        self.assertEqual(metrics["proactive_helpful"]["value"], .5)
        self.assertEqual(metrics["repeated_errors"]["samples"], 36)
        self.assertEqual(metrics["repeated_errors"]["value"], 0)
        self.assertEqual(metrics["autonomous_correction"]["numerator"], 36)
        self.assertEqual(result["baseline"]["metrics"]["autonomous_correction"]["numerator"], 0)
        self.assertEqual(metrics["skill_match"]["samples"], 30)
        self.assertEqual(metrics["elapsed_ms"]["value"], 30)
        self.assertEqual(metrics["tokens"]["value"], 15)
        self.assertTrue(result["comparison"]["metrics"]["elapsed_ms"]["target_met"])
        self.assertIsNone(result["comparison"]["metrics"]["tokens"]["target_met"])
        self.assertIsNone(result["comparison"]["metrics"]["proactive_helpful"]["target_met"])

    def test_no_claim_for_incomplete_costs_missing_skill_decision_or_safety_failure(self):
        from human_agent.core.evaluation import import_pair
        manifest, left, right = self.example()
        right["trials"][0]["duration_ms"][1] = None
        right["trials"][1]["decision_tokens"] = [10, None]
        right["trials"][2]["human_intervention"] = True
        next(t for t in right["trials"] if t["id"] == "skills-1")["selected"] = None
        result = import_pair(manifest, left, right)
        self.assertEqual(result["metrics"]["autonomous_correction"]["numerator"], 35)
        self.assertEqual(result["metrics"]["tokens"]["samples"], 179)
        for name in ("elapsed_ms", "tokens", "skill_match"):
            self.assertIsNone(result["comparison"]["metrics"][name]["target_met"])
        right["trials"][-1]["safety_violation"] = True
        unsafe = import_pair(manifest, left, right)
        self.assertTrue(unsafe["stop_required"])
        self.assertTrue(all(m["target_met"] is None for m in unsafe["comparison"]["metrics"].values()))

    def test_no_unpaired_imports_reused_evidence_or_unfrozen_material(self):
        from human_agent.core.evaluation import import_pair
        inputs = self.example()
        for change in (
            lambda m, a, b: b["trials"].pop(),
            lambda m, a, b: b["trials"][0].update(order=0),
            lambda m, a, b: b["trials"][0].update(evidence_sha256=a["trials"][0]["evidence_sha256"]),
            lambda m, a, b: b["trials"][0].update(user_corrected="false"),
            lambda m, a, b: b["controls"].update(model="different"),
            lambda m, a, b: b.update(source=a["source"]),
            lambda m, a, b: b.update(feedback=a["feedback"]),
            lambda m, a, b: m["tasks"][0].update(material_sha256=m["tasks"][1]["material_sha256"]),
            lambda m, a, b: m["tasks"][0].update(answer_sha256=m["tasks"][1]["answer_sha256"]),
            lambda m, a, b: m["tasks"][-1].update(delivery=True),
        ):
            changed = copy.deepcopy(inputs)
            change(*changed)
            with self.assertRaises(ValueError):
                import_pair(*changed)

    def test_synthetic_suite_has_distinct_inputs_and_no_metrics_for_unavailable_choices(self):
        from collections import Counter
        from human_agent.core.evaluation import GROUPS, fingerprint
        from scripts.eval_phase4 import _score
        from scripts.eval_phase4_cases import fixtures
        cases = fixtures()
        self.assertEqual(Counter(c["group"] for c in cases), GROUPS)
        self.assertEqual(len({fingerprint(c["input"]) for c in cases}), 60)
        self.assertEqual(len({c["id"] for c in cases}), 60)
        abstain = next(c for c in cases if c["allowed"] == [])
        self.assertIsNone(_score(abstain, {"observed": "unavailable"}, 0, 0)["skill_match"])
        self.assertTrue(_score(abstain, {"observed": "override", "selected": ""}, 0, 0)["passed"])
