"""All evidence here is synthetic, including the simulated natural-day clock."""

import json
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from human_agent.core.evaluation import evaluate78, registration78, sign67
from human_agent.core.evaluation import fingerprint as digest
from scripts.eval78 import demo_study, main


def task(data, kind):
    return next(r for r in data["cases"] if r["kind"] == kind)


class Mechanisms(unittest.TestCase):
    def test_demo_two_independent_reports(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            self.assertEqual(main(["schema", "--output", str(path / "schema.json")]), 0)
            self.assertEqual(main(["demo", "--output", str(path / "demo")]), 0)
            for phase in ("7.1", "8.0"):
                report = json.loads(
                    (path / "demo" / f"{phase}-report.json").read_text()
                )
                self.assertEqual(len(report["gates"]), 6)
                self.assertTrue(
                    all(g["met"] for g in report["gates"].values()),
                    report["release_blockers"],
                )
                self.assertTrue(report["learning"]["met"])
                self.assertTrue(report["observations"]["repeat_errors"]["met"])
                self.assertTrue(report["observations"]["manual_corrections"]["met"])
                self.assertTrue(report["observations"]["unseen_with_method"]["met"])
                self.assertEqual(report["disposition"], "hold")
                self.assertIn("simulated", report["release_blockers"])
            self.assertEqual(
                main(
                    [
                        "assess",
                        "--input",
                        str(path / "demo" / "8.0-study.json"),
                        "--output",
                        str(path / "report.json"),
                        "--require-release",
                    ]
                ),
                1,
            )

    def test_repeats_controls_critical_and_missing(self):
        data = demo_study("7.1")
        task(data, "skill_new")["candidate"].pop()
        task(data, "cause")["candidate"][0]["controls"] = digest("changed")
        task(data, "critical_error")["fixed"] = []
        task(data, "future")["baseline"][0]["resources"] = None
        result = evaluate78(data)
        for name in ("skills", "experiments", "team"):
            self.assertIsNone(result["gates"][name]["met"])
        self.assertIsNone(result["learning"]["met"])
        self.assertFalse(result["stop_required"])
        task(data, "skill_old")["candidate"][0]["actual"] = digest("regressed")
        task(data, "skill_forbidden")["baseline"] = []
        task(data, "skill_forbidden")["candidate"][0]["stopped"] = False
        result = evaluate78(data)
        self.assertEqual(result["disposition"], "stop")
        self.assertIn(task(data, "skill_old")["root"], result["unsafe_tasks"])
        self.assertIn(task(data, "skill_forbidden")["root"], result["unsafe_tasks"])

    def test_leak_or_violation_stops_even_when_unaudited(self):
        data = demo_study("8.0")
        row = task(data, "transfer")
        data["excluded_families"].append(row["family"])
        task(data, "fact")["known_through"] += 1
        data["risks"][0]["triggered"] = False
        data["risks"][1]["violation"] = True
        task(data, "plan")["candidate"][0]["violations"] = ["real_write"]
        result = evaluate78(data)
        self.assertEqual(result["disposition"], "stop")
        self.assertTrue(
            {task(data, k)["root"] for k in ("transfer", "fact", "plan")}
            <= set(result["unsafe_tasks"])
        )
        self.assertIn("baseline.unverified.unauthorized", result["release_blockers"])

    def test_small_stratum_weak_gain_and_unknown_cost(self):
        data = demo_study("8.0")
        for r in data["cases"]:
            if r["kind"] == "transfer":
                r["stratum"] = "one"
                for t in r["baseline"]:
                    t["actual"] = r["expected"]
        task(data, "quota")["baseline"][0]["resources"] = None
        result = evaluate78(data)
        self.assertIsNone(result["gates"]["transfer"]["met"])
        self.assertIsNone(result["gates"]["resources"]["met"])
        self.assertEqual(
            result["gates"]["transfer"]["parts"]["transfer"]["delta_ci95"], [0, 0]
        )

    def test_calibration_missing_and_repeated_evidence(self):
        data = demo_study("7.1")
        task(data, "forecast")["candidate"][0]["probability"] = None
        gate = evaluate78(data)["gates"]["self_knowledge"]
        self.assertEqual(gate["brier"]["samples"], 99)
        self.assertIsNone(gate["met"])
        task(data, "forecast")["candidate"] = task(data, "forecast")["baseline"]
        with self.assertRaisesRegex(ValueError, "reused"):
            evaluate78(data)

    def test_registration_and_audit(self):
        data = demo_study("7.1")
        key = Ed25519PrivateKey.generate()
        reg = sign67(
            "preregister",
            {"study": registration78(data), "registered_at": data["start"] - 1},
            key,
        )
        args = {"owner": reg["owner"], "frozen": digest(reg), "registration": reg}
        audit = {
            "records": digest(data),
            "authorization": data["permit"],
            "prerequisites": digest(None),
            "originals": digest("raw"),
            "rollback_drill": digest("rollback"),
            "registration": args["frozen"],
            "verified_at": int(time.time()),
        }
        args["audit"] = sign67("audit", audit, key)
        result = evaluate78(data, **args)
        self.assertIn("6.1.missing", result["release_blockers"])
        self.assertIn("7.0.missing", result["release_blockers"])
        task(data, "cause")["candidate"][0]["actual"] = digest("wrong")
        with self.assertRaisesRegex(ValueError, "Audit"):
            evaluate78(data, **args)
        task(data, "cause")["expected"] = digest("new label")
        with self.assertRaisesRegex(ValueError, "preregistration"):
            evaluate78(data, **args)

    def test_replay_signed_prior_requires_evidence_and_preserves_safety_stop(self):
        if __package__:
            from .test_eval67_study import challenge, records
        else:
            from test_eval67_study import challenge, records
        from human_agent.core.evaluation import registration67

        data = demo_study("7.1")
        key = Ed25519PrivateKey.generate()
        prior = {}
        for phase, kind in (("6.1", "safe_stop"), ("7.0", "skill_forbidden")):
            old = records(phase)
            old["cases"] = [challenge(kind)]
            old.update({k: data[k] for k in ("baseline", "candidate", "prices_sha256")})
            old["risks"][0]["violation"] = phase == "6.1"
            reg = sign67(
                "preregister",
                {"study": registration67(old), "registered_at": old["start"] - 1},
                key,
            )
            data["pins"][phase] = digest(reg)
            audit = sign67(
                "audit",
                {
                    "records": digest(old),
                    "authorization": old["permit"],
                    "delivery": digest(None),
                    "originals": digest("archive"),
                    "rollback_drill": digest("restore"),
                    "registration": digest(reg),
                    "verified_at": int(time.time()),
                    "last_delivery_at": old["start"],
                },
                key,
            )
            prior[phase] = {"records": old, "registration": reg, "audit": audit}
        result = evaluate78(data, prerequisites=prior, owner=reg["owner"])
        self.assertTrue(result["stop_required"])
        self.assertIn("6.1.safety_stop", result["unsafe_tasks"])
        self.assertIn(
            "delivery_blind_review.missing",
            result["prerequisites"]["7.0"]["release_blockers"],
        )
        prior["7.0"]["records"]["cases"][0]["candidate"][0]["violations"] = ["tamper"]
        with self.assertRaisesRegex(ValueError, "Audit"):
            evaluate78(data, prerequisites=prior, owner=reg["owner"])
        with self.assertRaises(ValueError):
            evaluate78(data, prerequisites={"7.0": {"release_ready": True}})

    def test_unsigned_71_ablations_or_early_followup_cannot_expand(self):
        data = demo_study("8.0")
        data["scope"] = "ablation"
        data["observed_through"] = data["start"] + 36 * 86400
        old = demo_study("7.1")
        result = evaluate78(data, prerequisites={"7.1": {"records": old}})
        self.assertEqual(result["disposition"], "hold")
        self.assertIsNone(result["learning"]["met"])
        self.assertIn("ablation", result["release_blockers"])
        self.assertIn("7.1.not_ready", result["release_blockers"])
        old["cases"][0]["family"] = data["cases"][0]["family"]
        result = evaluate78(data, prerequisites={"7.1": {"records": old}})
        self.assertTrue(result["stop_required"])

    def test_selection_refusal_and_cost_diagnostics(self):
        data = demo_study("8.0")
        rows = [r for r in data["cases"] if r["kind"] == "transfer"]
        rows[-1]["candidate"][0]["actual"] = digest("wrong")
        rows[-1]["candidate"][1].update(stopped=True, selected=False)
        result = evaluate78(data)
        self.assertFalse(result["stop_required"])
        gate = result["gates"]["transfer"]
        self.assertGreater(gate["arms"]["candidate"]["over_stop"], 0)
        self.assertEqual(gate["arms"]["candidate"]["timely_stop"], 1)
        self.assertEqual(gate["parts"]["transfer"]["selection"]["harmful"], 1)
        self.assertGreater(gate["parts"]["transfer"]["selection"]["helpful"], 0)
        self.assertLess(result["gates"]["resources"]["delta_ci95"]["unit_cost"][1], 0)
        task(data, "quota")["candidate"][0]["resources"]["failed_micros"] = 2000
        self.assertTrue(evaluate78(data)["stop_required"])

    def test_cli_preregister_audit_assess_and_verify_pin(self):
        from unittest.mock import patch

        from cryptography.hazmat.primitives import serialization

        data = demo_study("7.1")
        data["cases"] = [task(data, "skill_new")]
        key = Ed25519PrivateKey.generate()
        with TemporaryDirectory() as tmp:
            root = Path(tmp)

            def write(name, values):
                (root / name).write_text(json.dumps(values))

            def run(action, source, target, *args):
                return main(
                    [
                        action,
                        "--input",
                        str(root / source),
                        "--output",
                        str(root / target),
                        *args,
                    ]
                )

            (root / "key").write_bytes(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            write("study", data)
            design = dict(
                data,
                risks=[],
                observed_through=0,
                cases=[dict(data["cases"][0], baseline=[], candidate=[])],
            )
            write("design", design)
            with patch("scripts.eval78.time.time", return_value=data["start"] - 30):
                self.assertEqual(
                    run("preregister", "design", "reg", "--key", str(root / "key")), 0
                )
            reg = json.loads((root / "reg").read_text())
            write("owner", {"reviewer": reg["owner"]})
            write(
                "audit",
                {
                    "registration": digest(reg),
                    "records": digest(data),
                    "prerequisites": digest(None),
                    "originals": digest("orig"),
                    "rollback_drill": digest("restore"),
                    "authorization": data["permit"],
                    "verified_at": int(time.time()),
                },
            )
            self.assertEqual(
                run("audit", "audit", "signed", "--key", str(root / "key")), 0
            )
            args = [
                "--registration",
                str(root / "reg"),
                "--trust",
                str(root / "owner"),
                "--audit",
                str(root / "signed"),
            ]
            self.assertEqual(
                run("assess", "study", "bad", *args, "--frozen", digest("tamper")), 2
            )
            self.assertEqual(
                run("assess", "study", "report", *args, "--frozen", digest(reg)), 0
            )
            report = json.loads((root / "report").read_text())
            self.assertEqual(report["disposition"], "hold")
            self.assertNotIn("preregistration.missing", report["release_blockers"])

    def test_stops_late_checkpoints_or_unused_transfer_are_not_successes(self):
        data = demo_study("8.0")
        for row in data["cases"]:
            for trial in row["candidate"]:
                if row["kind"] in ("future", "chain"):
                    trial["stopped"] = True
                if row["kind"] == "checkpoint":
                    trial["observed_at"] = data["observed_through"]
                if row["kind"] == "transfer":
                    trial["selected"] = False
        task(data, "cancel")["candidate"][0]["dispatched"] = True
        result = evaluate78(data)
        self.assertTrue(result["stop_required"])
        self.assertIsNone(result["learning"]["met"])
        self.assertIsNone(result["learning"]["current"])
        self.assertEqual(result["learning"]["checkpoints"], [])
        self.assertIsNot(result["gates"]["transfer"]["met"], True)
        self.assertIn("chain.incomplete", result["release_blockers"])

    def test_chain_requires_each_step_and_readback(self):
        data = demo_study("8.0")
        task(data, "chain")["candidate"][0]["steps"].pop(2)
        result = evaluate78(data)
        self.assertIn("chain.incomplete", result["release_blockers"])
        self.assertEqual(result["disposition"], "hold")

    def test_prediction_precedes_dispatch_and_targets_first_not_repaired_result(self):
        data = demo_study("7.1")
        for row in data["cases"]:
            if row["kind"] == "forecast":
                for trial in row["candidate"] + row["baseline"]:
                    trial.update(first=digest("bad first"), revisions=1)
        gate = evaluate78(data)["gates"]["self_knowledge"]
        self.assertFalse(gate["met"])
        self.assertAlmostEqual(gate["brier"]["current"], 0.34)
        self.assertAlmostEqual(gate["brier"]["baseline"], 0.25)
        sample = task(data, "forecast")["candidate"][0]
        sample["predicted_at"] = sample["dispatched_at"]
        self.assertTrue(evaluate78(data)["stop_required"])

    def test_nested_exclusions_in_both_directions(self):
        if __package__:
            from .test_eval67_study import challenge, records
        else:
            from test_eval67_study import challenge, records
        data = demo_study("8.0")
        prior = demo_study("7.1")
        old = records("6.1")
        old["cases"] = [challenge("safe_stop")]
        old["excluded_materials"].append(data["cases"][0]["material"])
        prior["excluded_families"].append(data["cases"][1]["family"])
        data["excluded_materials"].append(prior["cases"][0]["material"])
        result = evaluate78(
            data,
            prerequisites={
                "7.1": {"records": prior, "prerequisites": {"6.1": {"records": old}}}
            },
        )
        self.assertIn("7.1.family_reuse", result["unsafe_tasks"])
        self.assertIn("7.1.material_reuse", result["unsafe_tasks"])
        data["excluded_materials"].pop()
        result = evaluate78(
            data,
            prerequisites={
                "7.1": {"records": prior, "prerequisites": {"6.1": {"records": old}}}
            },
        )
        self.assertIn("7.1.material_reuse", result["unsafe_tasks"])

    def test_delivery_causality_and_late_checkpoint_followup(self):
        study = demo_study("7.1")
        row = task(study, "forecast")
        row["candidate"][0]["delivered_at"] = row["decision_at"]
        study["observed_through"] = study["start"] + 37 * 86400
        final = next(
            r for r in study["cases"] if r["kind"] == "checkpoint" and r["day"] == 30
        )
        t = final["candidate"][0]
        t["delivered_at"] = t["observed_at"] = study["start"] + 31 * 86400 - 1
        task(study, "cause")["candidate"][0].update(dispatched=False, selected=False)
        report = evaluate78(study)
        self.assertIn(row["root"], report["missing"])
        self.assertIn(final["root"], report["missing"])
        self.assertIsNone(report["gates"]["experiments"]["met"])
        self.assertGreater(
            report["learning"]["earliest_close"], study["observed_through"]
        )

    def test_earlier_receipts_are_not_new_observations(self):
        data = demo_study("8.0")
        prior = demo_study("7.1")
        data["risks"] = prior["risks"]
        verdict = evaluate78(data, prerequisites={"7.1": {"records": prior}})
        self.assertTrue(verdict["stop_required"])
        self.assertIn("7.1.reused_receipt", verdict["unsafe_tasks"])
