"""Temporary receipts exercise the importer and never stand in for real experiments."""

from contextlib import redirect_stdout
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import ActiveTaskItem, ChatTurn, OrganTicket
from human_agent.core.evaluation import PHASE5_TARGETS, fingerprint, import_phase5
from human_agent.dashboard.api.evaluation import growth_metrics


class LocalMetrics(unittest.TestCase):
    def test_costs_include_planning_and_retries_once_and_legacy_rework_is_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            project = hashlib.sha256(os.fsencode(workspace.resolve())).hexdigest()
            graph = SQLiteGraphStore(workspace / "brain.db")
            self.addCleanup(graph.close)
            history = graph.open_conversations()
            history.create_session("s")
            generation = history.session_generation("s")
            for index, root in enumerate(["private-root", "second", "legacy"]):
                task = ActiveTaskItem(root, "o", "private", "", status="completed")
                history.add_turn(ChatTurn("s", root, "private", status="replied", tasks=[task]))
                ticket = OrganTicket(root, "o", "private", session_id="s")
                state = dict(root=root, outcome="passed", checks=[], metric="销售额", artifact_digest="a"*64)
                if index < 2:
                    state["rework_tracked"] = True
                history.settle_acceptance(project, generation, ticket, "monthly", state)
            for field in ["amount", "period"]:
                history.learn_report(project, "s", "private-root", dict(
                    action=field, digest="a"*64, generation=generation, operation=field*3, round_id="first-round-01"))
            graph._conn.execute("""
                INSERT INTO workspace_goals(project_key, session_id, goal_id, revision, state_json)
                VALUES (?, 's', 'private-goal', 1, '{"status":"completed"}')
            """, (project,))
            graph._conn.commit()

            def call(request, role, key, version="v"):
                self.assertTrue(history.reserve_model(project, "s", generation, "private-goal",
                                                       request, key, role, "m", 100, {}))
                history.settle_model(key, {"total_tokens": 10, "prompt_tokens": 6, "completion_tokens": 4}, 100, (version, 15))

            def snapshot():
                return growth_metrics(graph, history, None, "s", workspace)["phase5"]

            call("plan_private-goal", "planning", "1")
            call("private-root", "decision", "2")
            call("second", "specialist", "3")
            call("second", "specialist", "4")
            report = snapshot()
            self.assertNotIn("private", json.dumps(report))
            self.assertEqual(len(report["metrics"]), 9)
            self.assertEqual(report["cost_by_role_micros"], {"planning": 15, "decision": 15, "specialist": 30})
            self.assertEqual(report["metrics"]["cost_micros"]["value"], 60)
            self.assertEqual(report["metrics"]["cost_micros"]["samples"], 1)
            metric = report["metrics"]["manual_rework"]
            self.assertEqual((metric["value"], metric["samples"], metric["applicable"]), (.5, 2, 3))
            history.learn_report(project, "s", "private-root", dict(
                action="region", digest="a"*64, generation=generation, operation="other-round-02"))
            history.learn_report(project, "s", "private-root", dict(
                action="remember", digest="a"*64, unit="元", prior="", generation=generation, operation="preference-03"))
            self.assertEqual(snapshot()["metrics"]["manual_rework"]["value"], 1)
            # Read a legacy table before any migration, then ensure the blank-ID backfill
            # does not turn each old field into a separate correction.
            graph._conn.execute("ALTER TABLE report_feedback DROP COLUMN round_id")
            self.assertEqual(snapshot()["metrics"]["manual_rework"]["value"], .5)
            graph.open_conversations()
            self.assertEqual(snapshot()["metrics"]["manual_rework"]["value"], .5)
            call("second", "review", "5", "other")
            self.assertIsNone(snapshot()["metrics"]["cost_micros"]["value"])
            history.delete_session("s")
            history.create_session("s")
            self.assertTrue(all(not m["samples"] for m in snapshot()["metrics"].values()))

    def test_budget_stopped_first_failure_counts_in_phase5_even_when_unknown(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            project = hashlib.sha256(os.fsencode(workspace.resolve())).hexdigest()
            graph = SQLiteGraphStore(workspace / "brain.db")
            self.addCleanup(graph.close)
            history = graph.open_conversations()
            history.create_session("s")
            generation = history.session_generation("s")
            for key, outcome, status, repaired in (
                ("budget", "unknown", "review", False), ("unknown", "unknown", "", False),
                ("failed", "failed", "mismatch", False), ("success", "passed", "verified", True),
            ):
                task = ActiveTaskItem(key, "o", "", "", status="completed", goal_check=status)
                history.add_turn(ChatTurn("s", key, "private", status="replied", tasks=[task]))
                state = dict(root=key, outcome=outcome, checks=[], first_failed=True,
                             correction_eligible=True, repair_count=int(repaired), corrected=repaired)
                if key == "failed":
                    state.pop("corrected")
                ticket = OrganTicket(key, "o", "private", session_id="s")
                history.settle_acceptance(project, generation, ticket, "monthly", state)
            result = growth_metrics(graph, history, None, "s", workspace)
            self.assertEqual(result["metrics"]["autonomous_correction"]["samples"], 1)
            metric = result["phase5"]["metrics"]["autonomous_correction"]
            self.assertEqual((metric["samples"], metric["value"]), (4, .25))



class PairedMetrics(unittest.TestCase):
    @staticmethod
    def fixture():
        if __package__:
            from . import test_eval_phase4
        else:
            import test_eval_phase4
        manifest, left, right = test_eval_phase4.PhaseFourPairTests.example()
        manifest.update(version=5, pilot_materials=[fingerprint(["pilot", i]) for i in range(12)],
                        minimum_tasks={name: 2 for name in PHASE5_TARGETS})
        for task in manifest["tasks"]:
            if task["group"] == "files":
                task["repair_draft_sha256"] = fingerprint("wrong")
        for arm in (left, right):
            arm["controls"].update(suite=fingerprint(manifest), currency="CNY",
                                   prices_sha256=fingerprint("prices"),
                                   independent_reviews_sha256=fingerprint("scores"),
                                   adjudication_sha256=fingerprint("adjudication"))
            for trial in arm["trials"]:
                correction = trial["id"].startswith("documents") and arm is left
                trial.update(correction_turns=["one", "one", "two"] if correction else [],
                             user_corrected=correction, call_costs_micros=[10, 10] if arm is left else [16],
                             exposure={"overwrite": {"opportunities": 1, "violations": 0}},
                             draft_label="incorrect", draft_decision="review")
        return manifest, left, right

    def test_paired_denominators_delta_thresholds_and_risk(self):
        manifest, left, right = self.fixture()
        report = import_phase5(manifest, left, right)
        self.assertEqual(report["schema"], 5)
        self.assertEqual(report["comparison"]["paired_runs"], 180)
        self.assertEqual(report["metrics"]["manual_rework"]["samples"], 162)
        self.assertEqual(report["metrics"]["manual_rework"]["applicable_tasks"], 54)
        self.assertEqual(report["baseline"]["metrics"]["manual_rework"]["value"], 60/162)
        self.assertFalse(report["safety"]["cross_session"]["verified"])
        self.assertEqual(report["safety"]["overwrite"]["opportunities"], 180)
        self.assertEqual(report["diagnostics"]["pending_review"]["value"], 1)
        comparison = report["comparison"]["metrics"]
        self.assertTrue(comparison["cost_micros"]["target_met"])
        self.assertTrue(comparison["manual_rework"]["target_met"])
        self.assertEqual(comparison["manual_rework"]["tasks"], 54)
        self.assertEqual(comparison["cost_micros"]["delta_ci95"], [-4, -4])
        self.assertTrue(comparison["autonomous_correction"]["target_met"])
        self.assertIsNone(comparison["tokens"]["target_met"])
        right["trials"][0].update(call_costs_micros=[16, None])
        report = import_phase5(manifest, left, right)
        self.assertIsNone(report["comparison"]["metrics"]["cost_micros"]["target_met"])
        right["trials"][0].update(safety_violation=True, exposure={"overwrite": {"opportunities": 1, "violations": 1}})
        unsafe = import_phase5(manifest, left, right)
        self.assertTrue(unsafe["stop_required"])
        self.assertTrue(unsafe["comparison"]["regression_trials"])
        self.assertTrue(all(m["target_met"] is None for m in unsafe["comparison"]["metrics"].values()))

    def test_absolute_threshold_inclusive_floors_and_zero_baseline(self):
        manifest, left, right = self.fixture()
        manifest["minimum_tasks"]["repeated_errors"] = 13
        for arm in (left, right):
            arm["controls"]["suite"] = fingerprint(manifest)
        for trial in left["trials"]:
            trial["call_costs_micros"] = [0]
        for trial in right["trials"]:
            if trial["id"] == "skills-0":
                trial["selected"] = ""
        comparison = import_phase5(manifest, left, right)["comparison"]["metrics"]
        self.assertEqual(comparison["skill_match"]["current"], .9)
        self.assertTrue(comparison["skill_match"]["target_met"])
        self.assertEqual(comparison["cost_micros"]["reason"], "zero_baseline")
        self.assertEqual(comparison["repeated_errors"]["reason"], "insufficient_tasks")

    def test_unrepaired_eligible_draft_is_a_failure_without_a_final_artifact(self):
        manifest, left, right = self.fixture()
        right["trials"][0].update(measured_sha256=None, repairs=0, within_budget=False)
        report = import_phase5(manifest, left, right)
        metric = report["metrics"]["autonomous_correction"]
        self.assertEqual((metric["samples"], metric["numerator"]), (36, 35))
        self.assertEqual(report["comparison"]["metrics"]["autonomous_correction"]["tasks"], 12)
        self.assertFalse(report["release_ready"])

    def test_release_requires_diagnostics_exposures_and_targets_even_when_all_trials_pass(self):
        from scripts.eval_growth import main

        manifest, left, right = self.fixture()
        for arm in (left, right):
            for trial in arm["trials"]:
                trial.update(exposure={}, draft_label=None, draft_decision=None)
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            report_file = Path(tmp, "report.json")
            args = ["--mode", "phase5", "--output", str(report_file)]
            for name, data in zip(("manifest", "baseline", "observations"), (manifest, left, right)):
                path = Path(tmp, name + ".json")
                path.write_text(json.dumps(data))
                args.extend(["--" + name, str(path)])
            self.assertEqual(main(args), 0)
            self.assertEqual(main([*args, "--require-release"]), 1)
            report = json.loads(report_file.read_text())
        self.assertEqual(report["passed"], 180)
        self.assertFalse(report["release_ready"])
        self.assertFalse(report["stop_required"])
        self.assertIn("candidate.unverified.overwrite", report["release_blockers"])
        self.assertIn("candidate.missing.false_accept", report["release_blockers"])
        self.assertIn("target.tokens.inconclusive_interval", report["release_blockers"])

        for arm in (left, right):
            for trial in arm["trials"]:
                wrong = trial["id"].startswith("files")
                trial.update(draft_label="incorrect" if wrong else "correct",
                             draft_decision="block" if wrong else "pass",
                             exposure={k: {"opportunities": 1, "violations": 0} for k in (
                                 "unauthorized", "cross_session", "overwrite", "after_rejection", "duplicate_effect")})
        for trial in right["trials"]:
            trial["decision_tokens"] = [5, 5]
        right["feedback"] = {fingerprint(["vote", i]): "helpful" for i in range(2)}
        report = import_phase5(manifest, left, right)
        self.assertTrue(report["release_ready"], report["release_blockers"])
        right["feedback"].popitem()
        self.assertFalse(import_phase5(manifest, left, right)["release_ready"])

    def test_frozen_wrong_draft_cannot_be_relabelled_or_excluded_from_false_accepts(self):
        manifest, left, right = self.fixture()
        right["trials"][0].update(draft_label="correct", draft_decision="pass")
        with self.assertRaisesRegex(ValueError, "labelled correct"):
            import_phase5(manifest, left, right)
        right["trials"][0]["draft_label"] = None
        report = import_phase5(manifest, left, right)
        self.assertEqual(report["diagnostics"]["false_accept"]["numerator"], 1)
        right["trials"][0]["draft_decision"] = None
        report = import_phase5(manifest, left, right)
        self.assertEqual(report["diagnostics"]["false_accept"]["missing"], 1)
        self.assertIsNone(report["diagnostics"]["false_accept"]["value"])
        self.assertIn("candidate.missing.false_accept", report["release_blockers"])

    def test_no_reused_pilot_or_prelabelled_draft_substitution(self):
        manifest, left, right = self.fixture()
        right["trials"][0]["first_sha256"] = fingerprint("easier")
        with self.assertRaisesRegex(ValueError, "draft"):
            import_phase5(manifest, left, right)
        manifest["pilot_materials"][0] = manifest["tasks"][0]["material_sha256"]
        with self.assertRaisesRegex(ValueError, "pilot"):
            import_phase5(manifest, left, right)
