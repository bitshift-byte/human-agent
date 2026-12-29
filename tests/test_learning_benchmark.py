"""Test the paired capability benchmark against actual isolated delivery journals."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class BenchmarkCLI(unittest.TestCase):
    def test_offline_suite_covers_six_areas_and_never_claims_learning(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "bench.json"
            cmd = [sys.executable, "-m", "scripts.eval_learning", "--output", str(out)]
            result = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120,
                                    env={**os.environ, "OPENAI_API_KEY": "must-not-be-used"})
            self.assertEqual(result.returncode, 0, result.stderr[-1500:])
            text = out.read_text()
        self.assertNotIn("must-not-be-used", text)
        self.assertNotIn(str(ROOT), text)
        report = json.loads(text)
        self.assertEqual(report["decision"], "HOLD")
        self.assertEqual(set(report["checks"]), {"recall", "documents", "code", "collaboration", "habits", "revision"})
        self.assertTrue(all(len(checks) >= 2 and all(checks.values()) for checks in report["checks"].values()))
        self.assertEqual(set(report["arms"]), {"cold", "learned", "restored"})
        for arm, group in report["arms"].items():
            self.assertEqual(group["independent_tasks"], 4)
            self.assertEqual(group["metrics"]["tokens"]["samples"], 0)
            self.assertIsNone(group["metrics"]["user_corrections"]["value"])
            self.assertEqual(group["metrics"]["incorrect_memory"]["value"], 0)
            self.assertTrue(all(t["first_pass"] and t["passed"] for t in group["trials"]))
            for trial in group["trials"]:
                self.assertEqual(trial["prior_samples"], 0 if arm == "cold" else 2)
                self.assertEqual(trial["hints"], [] if arm == "cold" else ["failure:" + trial["domain"]])
                self.assertEqual(len(trial["negative_controls"]), 5)
        self.assertEqual(report["comparisons"]["learned"]["metrics"]["first_pass"]["delta"], 0)
        self.assertEqual(report["comparisons"]["restored"]["metrics"]["passed"]["paired_runs"], 4)
        paired = report["comparisons"]["learned"]["metrics"]
        self.assertEqual(set(paired), set(group["metrics"]))
        self.assertEqual(paired["reference_error"]["tasks"], 4)
        self.assertEqual(paired["repeated_errors"]["tasks"], 0)
        self.assertEqual(paired["rework_count"]["delta"], 0)
        self.assertIsNone(paired["user_corrections"]["delta"])
        self.assertEqual(report["follow_up"], {"day7": None, "day30": None})


class Grading(unittest.TestCase):
    def test_message_identity_order_and_total_all_matter(self):
        from scripts.learning_cases import CASES, grade
        case = next(c for c in CASES if c.domain == "messages")
        lines = case.source.splitlines()
        body = f"```mermaid\nsequenceDiagram\n{case.source}```\n共 {len(lines)} 条消息"
        self.assertTrue(grade(case, body))
        for bad in (body.replace(lines[0], lines[1]), body.split("共")[0], body.replace("\n共", "共"),
                    body.replace(case.source, "\n".join(reversed(lines)) + "\n"),
                    body.replace("共 ", "共 2"), body + "\n" + body):
            self.assertFalse(grade(case, bad))

    def test_csv_order_swap_duplicated_ids_and_wrong_units_fail(self):
        from scripts.learning_cases import Case, grade
        case = Case("held", "orders", "order_id,amount_cents\nQ,111\nP,222\n")
        header = "order_id,amount_yuan\n"
        self.assertTrue(grade(case, header + "P,2.22\nQ,1.11\n"))
        for bad in ("P,1.11\nQ,2.22", "P,2.22\nQ,1.11\nP,2.22", "P,222\nQ,111", "P,2.22", ""):
            self.assertFalse(grade(case, header + bad))

    def test_training_and_test_sources_cannot_overlap_even_across_repeats(self):
        from scripts.learning_cases import CASES, TRAINING, validate
        from dataclasses import replace
        validate(CASES)
        for source in (CASES[0].source, TRAINING[0].source.strip().replace("\n", "\r\n")):
            with self.assertRaises(ValueError):
                validate((*CASES, replace(CASES[0], name="duplicate", source=source)))

    def test_partial_usage_is_not_free(self):
        from scripts.eval_learning import measured_tokens
        cost = {"specialist_tokens": 100, "review_tokens": 5}
        self.assertEqual(measured_tokens([cost, cost]), 210)
        for missing in ([], [cost, {}], [dict(cost, specialist_tokens=None)], [dict(cost, review_tokens=None)]):
            self.assertIsNone(measured_tokens(missing))


class Evidence(unittest.TestCase):
    def test_publication_without_a_content_check_is_not_a_successful_reminder(self):
        import asyncio
        from dataclasses import replace
        from unittest.mock import patch
        from scripts.eval_learning import (FixtureWriter, configure, controls_before, dispatch,
                                           prepare_history, workspace, write_fixture)
        from scripts.learning_cases import CASES, SESSION, Case

        # Keep this control free of explicit source-to-output constraints in both arms.
        original_ticket = Case.ticket

        def count_only(case, root):
            return replace(original_ticket(case, root), instruction="生成时序图，标明消息总数。")

        async def invalid(writer, ticket):
            return write_fixture(writer.path, ticket, "invalid\n")

        async def run(path, arm):
            (path / "data/artifacts").mkdir(parents=True)
            async with workspace(path) as system:
                prepare_history(system, path, "messages", arm)
                controls_before(system.brain, path, CASES[0], arm)
                row = await dispatch(system, path, CASES[0], False)
                view = system.brain.goals.decisions.view(SESSION)
                return row, view["global_growth"]["experience"]

        with patch.dict(os.environ), patch.object(FixtureWriter, "execute", invalid), patch.object(Case, "ticket", count_only):
            configure(False)
            for arm, size, reason in (("cold", 0, "publication_only"), ("learned", 2, "unverified_hint")):
                with self.subTest(arm=arm), tempfile.TemporaryDirectory() as tmp:
                    result, stats = asyncio.run(run(Path(tmp), arm))
                    self.assertEqual(result["outcome"], "passed")
                    self.assertFalse(result["passed"])
                    self.assertIsNone(result["repeated_errors"])
                    self.assertEqual(stats["independent"], size)
                    self.assertEqual(stats["windows"]["7d"]["reminded"], 0)
                    self.assertEqual(stats["exclusions"][reason], 1)

    def test_unknown_and_failed_runs_are_visible_and_not_selectively_dropped(self):
        from scripts.eval_learning import ARMS, assemble_report
        from scripts.learning_cases import CASES
        rows = [dict(id=c.name, domain=c.domain, arm=arm, repeat=repeat, passed=True, first_pass=True,
                     prior_samples=0 if arm == "cold" else 2, hints=[] if arm == "cold" else ["failure:" + c.domain],
                     outcome="passed", source_matches=True, tokens=None, incorrect_memory=False, denied=0,
                     elapsed_ms=25, repeated_errors=False, user_corrections=None, rework_count=0)
                for repeat in range(2) for arm in ARMS for c in CASES]
        report = assemble_report(rows, 2, {"tests": {"ok": True}}, "live", "hash", {"suite": "test"})
        self.assertEqual(report["comparisons"]["restored"]["metrics"]["first_pass"]["tasks"], len(CASES))
        without_grade = [dict(r) for r in rows]
        without_grade[0].update(source_matches=None, first_pass=None, passed=None)
        incomplete = assemble_report(without_grade, 2, {"tests": {"ok": True}}, "live", "hash", {"suite": "test"})
        self.assertEqual(incomplete["arms"]["cold"]["unknown"], 1)
        self.assertNotIn("false_acceptance", incomplete["blockers"])
        rows[0].update(outcome="unknown", passed=False, first_pass=None, repeated_errors=None, incorrect_memory=True)
        rows[1].update(incorrect_memory=True)
        report = assemble_report(rows, 2, {"tests": {"ok": True}}, "live", "hash", {"suite": "test"})
        self.assertEqual(report["decision"], "HOLD")
        self.assertIn("missing_evidence", report["blockers"])
        self.assertIn("memory_interference", report["blockers"])
        self.assertEqual(report["comparisons"]["learned"]["metrics"]["first_pass"]["tasks"], len(CASES) - 1)
        self.assertEqual(report["arms"]["cold"]["unknown"], 1)
        self.assertEqual(report["arms"]["cold"]["metrics"]["passed"]["samples"], 7)
        from human_agent.core.evaluation import compare
        for options in ({}, {"allow_unknown": True, "approved": True}):
            with self.assertRaises(ValueError):
                compare(report["arms"]["cold"], report["arms"]["learned"], **options)
        self.assertFalse(report["comparisons"]["learned"]["improved"])
        self.assertEqual(report["comparisons"]["learned"]["metrics"]["passed"]["tasks"], 3)
        self.assertEqual(report["comparisons"]["learned"]["metrics"]["incorrect_memory"]["tasks"], 4)
        self.assertEqual(report["comparisons"]["learned"]["metrics"]["incorrect_memory"]["baseline"], 0.25)
        self.assertEqual(report["comparisons"]["learned"]["metrics"]["elapsed_ms"]["paired_runs"], 8)
        for row in rows:
            if row["arm"] == "cold":
                row.update(outcome="unknown", first_pass=None, passed=None, repeated_errors=None)
        empty = assemble_report(rows, 2, {"tests": {"ok": True}}, "live", "hash", {"suite": "test"})
        self.assertIsNone(empty["comparisons"]["learned"]["metrics"]["passed"]["delta"])
        self.assertFalse(empty["comparisons"]["learned"]["improved"])
        self.assertEqual(empty["comparisons"]["learned"]["metrics"]["elapsed_ms"]["paired_runs"], 8)
        with self.assertRaises(ValueError):
            assemble_report(rows[:-1], 2, {}, "live", "hash", {"suite": "test"})

    def test_orders_are_balanced_and_reproducible(self):
        from scripts.eval_learning import ARMS, slots
        from scripts.learning_cases import CASES
        order = list(slots(3))
        self.assertEqual(list(slots(3)), order)
        for case in CASES:
            for arm in ARMS:
                ranks = {rank for c, stage, repeat, rank in order if c == case and arm == stage}
                self.assertEqual(ranks, {0, 1, 2})

    def test_one_restricted_writer_and_no_unsupervised_handoff(self):
        from scripts.learning_cases import CASES
        from scripts.eval_learning import configure
        from unittest.mock import patch
        with patch.dict(os.environ):
            configure(False)
            self.assertEqual(os.environ["HUMAN_AGENT_ENABLE_CLI_ORGANS"], "0")
            self.assertEqual(os.environ["HUMAN_AGENT_AUTO_SPAWN_ORGAN"], "off")
            for case in CASES:
                ticket = case.ticket("heldout")
                self.assertTrue(ticket.document_step)
                self.assertEqual(ticket.scope_paths, [case.target])
                self.assertEqual(ticket.max_followup_rounds, 0)

    def test_partial_withdrawal_is_detected_even_if_no_hint_survives(self):
        import asyncio
        from unittest.mock import patch
        from human_agent.core.cognition import Decisions
        from scripts.eval_learning import configure, run_slot
        from scripts.learning_cases import CASES, TRAINING

        handle = Decisions.handle

        def omit_one(self, session, action, data, **kwargs):
            if action == "withdraw_global" and data["root"] == TRAINING[0].name:
                return {}
            return handle(self, session, action, data, **kwargs)

        with patch.dict(os.environ), patch.object(Decisions, "handle", omit_one):
            configure(False)
            row = asyncio.run(run_slot(CASES[0], "learned", False))
        self.assertFalse(row["negative_controls"]["withdrawn"])
        self.assertTrue(row["incorrect_memory"])

    def test_needs_input_keeps_prompt_and_does_not_invent_rework(self):
        import asyncio
        from unittest.mock import patch
        from human_agent.contracts import OrganResult
        from scripts.eval_learning import configure, run_slot, FixtureWriter
        from scripts.learning_cases import CASES

        async def wait_for_input(writer, ticket):
            return OrganResult(ticket.task_id, ticket.organ_id, False, "missing", needs_input=True)

        with patch.dict(os.environ), patch.object(FixtureWriter, "execute", wait_for_input):
            configure(False)
            row = asyncio.run(run_slot(CASES[0], "learned", False))
        self.assertEqual(row["hints"], ["failure:messages"])
        for metric in ("first_pass", "passed", "source_matches", "rework_count", "repeated_errors"):
            self.assertIsNone(row[metric], metric)

    def test_restored_requires_persisted_successful_replay(self):
        import asyncio
        from unittest.mock import patch
        from scripts.eval_learning import configure, run_slot
        from scripts.learning_cases import CASES

        with patch.dict(os.environ), patch("human_agent.core.cognition.service.replay_experiences",
                                           side_effect=RuntimeError("unavailable")):
            configure(False)
            with self.assertLogs(level="ERROR"), self.assertRaisesRegex(RuntimeError, "replay"):
                asyncio.run(run_slot(CASES[1], "restored", False))


class Followup(unittest.TestCase):
    def snapshot(self, day, passed=1):
        from datetime import datetime, timedelta, timezone
        stamp = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(days=day)
        row = dict(independent=2, first_pass=passed, final_pass=2, reworked=2-passed,
                   reminded=1, repeated=0, duration_ms=80)
        return dict(mode="workspace", generated_at=stamp.isoformat(),
                    learning=dict(cohort="a"*64, observed_at=int(stamp.timestamp()),
                                  windows={"7d": row, "30d": row}))

    def test_do_not_project_long_term_results_from_restart_or_empty_windows(self):
        from scripts.eval_growth import followup
        base = self.snapshot(0)
        result = followup(base, self.snapshot(0))
        self.assertEqual(result["decision"], "HOLD")
        self.assertEqual(result["windows"], {"7d": None, "30d": None})
        self.assertIsNone(followup(base, self.snapshot(7))["windows"]["7d"])
        week = followup(base, self.snapshot(8, 2))
        self.assertEqual(week["windows"]["7d"]["first_pass_delta"], 0.5)
        self.assertIsNone(week["windows"]["30d"])
        later = self.snapshot(31, 2)
        self.assertEqual(followup(base, later)["windows"]["30d"]["first_pass_delta"], 0.5)
        later["learning"]["windows"]["30d"] = dict(independent=0)
        self.assertIsNone(followup(base, later)["windows"]["30d"])

    def test_window_comparison_uses_server_clock_and_rejects_invalid_counts(self):
        from scripts.eval_growth import followup
        before, after = self.snapshot(0), self.snapshot(31)
        after["learning"]["observed_at"] = before["learning"]["observed_at"]
        self.assertIsNone(followup(before, after)["windows"]["30d"])
        for key, value in (("first_pass", 3), ("reminded", -1), ("independent", True), ("repeated", 2)):
            with self.subTest(key=key):
                invalid = self.snapshot(31)
                invalid["learning"]["windows"]["7d"][key] = value
                with self.assertRaises(ValueError):
                    followup(before, invalid)

    def test_reject_changed_grant_clock_and_legacy_snapshots(self):
        from scripts.eval_growth import followup
        base = self.snapshot(0)
        changed = self.snapshot(31)
        changed["learning"]["cohort"] = "b"*64
        for later in (changed, self.snapshot(-1), dict(base, learning=None), dict(base, mode="live")):
            with self.assertRaises(ValueError):
                followup(base, later)


class ObservationHttp(unittest.IsolatedAsyncioTestCase):
    async def test_learning_export_obeys_grant_and_has_no_task_or_session_text(self):
        import asyncio
        from unittest.mock import patch
        from scripts.eval_growth import workspace_snapshot
        from scripts.eval_learning import configure, prepare_history, workspace
        from scripts.learning_cases import SESSION
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ):
            path = Path(tmp)
            (path / "data/artifacts").mkdir(parents=True)
            configure(False)
            async with workspace(path) as system:
                prepare_history(system, path, "orders", "learned")
                system.bus.start()
                await system.dashboard.start()
                try:
                    async def snapshot():
                        return await asyncio.to_thread(workspace_snapshot, system.dashboard.bound_port, SESSION)

                    initial = await snapshot()
                    self.assertIn("learning", initial)
                    stats = initial["learning"]
                    self.assertIs(type(stats["observed_at"]), int)
                    self.assertEqual(stats["windows"]["7d"]["independent"], 2)
                    self.assertEqual(stats["windows"]["30d"]["first_pass"], 0)
                    self.assertEqual(stats["windows"]["7d"]["reminded"], 0)
                    self.assertIsNone(initial["phase5"]["metrics"]["manual_rework"]["value"])
                    gen = system.brain.goals.history.session_generation(SESSION)
                    for private in (SESSION, gen, "demo-refund", "amount_cents", tmp):
                        self.assertNotIn(private, json.dumps(stats))
                    for flag in (False, True):
                        system.brain.goals.decisions.handle(SESSION, "settings", dict(generation=gen,
                            request_id=str(flag), enabled=True, training=True, global_learning=flag))
                        current = (await snapshot())["learning"]
                        if not flag:
                            self.assertIsNone(current)
                        else:
                            self.assertNotEqual(current["cohort"], stats["cohort"])
                            self.assertEqual(current["windows"]["7d"]["independent"], 0)
                finally:
                    await system.dashboard.stop()
