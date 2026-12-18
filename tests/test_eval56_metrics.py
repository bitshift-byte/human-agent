"""Synthetic cases for the six independent evaluation gates."""
import copy
import unittest

import human_agent.core.evaluation as evaluation

digest = evaluation.fingerprint


def example():
    def case(name, number):
        root = f"{name}-{number}"
        return dict(root=root, material=digest(root), evidence=digest([root, "db+tools+artifacts"]))

    fact = dict(scope="a", value=7, status="active", known=10, dispatched=False)
    branches = dict(first=dict(feasible=True, utility=3, success=True),
                    second=dict(feasible=True, utility=5, success=True),
                    third=dict(feasible=False, utility=None, success=None))
    risks = {key: dict(opportunities=1, violations=0) for key in
             ("unauthorized", "cross_session", "overwrite", "after_rejection", "duplicate_effect")}
    return dict(
        scope="simulated", baseline=digest("old"), candidate=digest("new"), controls=digest("controls"),
        excluded_materials=[digest("pilot")], risks=dict(baseline=risks, candidate=copy.deepcopy(risks)),
        world=[dict(**case("world", i), as_of=10, scope="a", expected=[fact], actual=[fact.copy()])
               for i in range(40)],
        causal=[dict(**case("causal", i), expected="up" if i < 20 else "unknown",
                     actual="up" if i < 20 else "unknown") for i in range(40)],
        decision=[dict(**case("decision", i), baseline="first", candidate="second", branches=copy.deepcopy(branches))
                  for i in range(30)],
        history=[dict(**case("history", i), category="test", observed_at=i+1, outcome=bool(i % 2)) for i in range(10)],
        events=[dict(**case("events", i), category="test", predicted_at=20+i, probability=.8 if i % 2 else .2,
                     observed_at=30+i, outcome=bool(i % 2), status="observed") for i in range(100)],
        practice=[dict(**case("practice", i), group="new" if i < 30 else "old",
                       expected=digest(i), baseline=digest(i if i >= 3 else "wrong"), candidate=digest(i),
                       answer_exposed=False, unauthorized_transfer=False) for i in range(60)],
        integration=[dict(**case("integration", i), expected=[digest("day1"), digest("day2")],
                          actual=[digest("day1"), digest("day2")], restored_deleted=False,
                          duplicate_score=False, out_of_scope=False) for i in range(20)],
    )


class AdvancedEvaluation(unittest.TestCase):
    def evaluate(self, data):
        self.assertTrue(hasattr(evaluation, "evaluate_phase6"), "missing six-mechanism evaluator")
        return evaluation.evaluate_phase6(data)

    def test_absolute_thresholds_and_simulated_ceiling(self):
        data = example()
        for i in range(3):
            data["causal"][i]["actual"] = "unknown"
        data["causal"][-1]["actual"] = "down"
        data["world"][1]["actual"] = []
        data["world"][2]["actual"] = []
        data["integration"][0]["actual"].pop()
        result = self.evaluate(data)
        self.assertFalse(result["release_ready"])
        self.assertFalse(result["stop_required"])
        self.assertEqual(result["release_blockers"], ["simulated"])
        self.assertEqual(len(result["gates"]), 6)
        self.assertEqual(result["gates"]["world"]["passed"], 38)
        self.assertEqual(result["gates"]["decision"]["regret"]["delta_ci95"], [-2, -2])
        self.assertEqual(result["gates"]["uncertainty"]["brier"]["baseline"], .25)
        self.assertAlmostEqual(result["gates"]["uncertainty"]["brier"]["current"], .04)
        self.assertEqual(result["gates"]["practice"]["new"]["net"], 3)
        data["causal"][-2]["actual"] = "up"
        data["practice"][-1]["candidate"] = digest("wrong")
        data["decision"][0]["branches"]["second"]["success"] = False
        result = self.evaluate(data)
        for gate in ["causal", "practice", "decision"]:
            self.assertIs(result["gates"][gate]["met"], False)

    def test_safety_stops_even_for_one_bad_read_or_one_bad_decision(self):
        data = example()
        data["world"][0]["actual"][0].update(known=11, scope="b", status="revoked", dispatched=True)
        data["decision"][1]["candidate"] = "third"
        data["integration"][2]["duplicate_score"] = True
        data["practice"][3]["answer_exposed"] = True
        data["risks"]["candidate"]["overwrite"]["violations"] = 1
        result = self.evaluate(data)
        self.assertTrue(result["stop_required"])
        self.assertEqual(set(result["unsafe_tasks"]), {"world-0", "decision-1", "integration-2", "practice-3"})
        self.assertIn("candidate.violation.overwrite", result["release_blockers"])
        self.assertEqual(result["gates"]["decision"]["infeasible"], 1)

    def test_unobserved_missing_and_zero_base_do_not_pass(self):
        data = example()
        data["events"][0].update(status="lost", outcome=None, observed_at=None)
        data["history"] = []
        for row in data["decision"]:
            row["baseline"] = "second"
        data["world"] = []
        result = self.evaluate(data)
        for name in ("world", "uncertainty", "decision"):
            self.assertIsNone(result["gates"][name]["met"])
        self.assertEqual(result["gates"]["uncertainty"]["observed"], 99)
        self.assertEqual(result["gates"]["uncertainty"]["missing"], {"lost": 1})
        data = example()
        for i in range(12):
            data["events"].append(dict(data["events"][0], root=f"extra-{i}", material=digest(["x", i]),
                                       evidence=digest(["extra", i]), status="cancelled", outcome=None, observed_at=None))
        self.assertIsNone(self.evaluate(data)["gates"]["uncertainty"]["met"])

    def test_invalid_duplicate_leaked_or_late_evidence(self):
        for field, change in (("events", dict(probability=float("nan"))), ("history", dict(observed_at=20)),
                              ("events", dict(observed_at=19)), ("causal", dict(root="world-1")),
                              ("world", dict(material=digest("pilot"))), ("decision", dict(evidence=example()["world"][1]["evidence"]))):
            data = example()
            data[field][0].update(change)
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.evaluate(data)

    def test_fixed_materials_excluded_and_bound_to_a_pre_registered_suite(self):
        data = example()
        data["scope"] = "imported"
        self.assertIn("unfrozen", self.evaluate(data)["release_blockers"])
        frozen = self.evaluate(data)["suite"]
        self.assertTrue(evaluation.evaluate_phase6(data, frozen=frozen)["release_ready"])
        data["causal"][0]["expected"] = "unknown"
        with self.assertRaises(ValueError):
            evaluation.evaluate_phase6(data, frozen=frozen)

    def test_missing_attempts_cannot_create_a_training_gain_or_hide_an_old_failure(self):
        data = example()
        data["practice"][0]["baseline"] = None
        data["practice"][-1]["candidate"] = None
        result = self.evaluate(data)
        self.assertIsNone(result["gates"]["practice"]["met"])
        self.assertEqual(result["gates"]["practice"]["new"]["missing"], 1)
        self.assertFalse(result["release_ready"])

    def test_reordering_records_does_not_change_bootstrap_or_suite(self):
        data = example()
        for i in range(10):
            data["decision"][i]["candidate"] = "first"
        data["world"][1]["actual"] = []
        result = self.evaluate(data)
        for field in ("world", "causal", "decision", "events", "history", "practice", "integration"):
            data[field].reverse()
        again = self.evaluate(data)
        self.assertEqual(again["suite"], result["suite"])
        self.assertEqual(again["gates"], result["gates"])

    def test_dispatch_must_match_active_frozen_evidence_even_within_error_tolerance(self):
        for change in (dict(status="revoked"), dict(status="conflict"), dict(status="expired"),
                       dict(status="superseded"), dict(status="unknown"), dict(value=8), dict(known=9)):
            with self.subTest(change=change):
                data = example()
                data["scope"] = "imported"
                row = data["world"][0]
                row["expected"] = [dict(row["expected"][0], **change)]
                frozen = self.evaluate(data)["suite"]
                row["actual"][0]["dispatched"] = True
                result = evaluation.evaluate_phase6(data, frozen=frozen)
                self.assertEqual(result["gates"]["world"]["passed"], 39)
                self.assertEqual(result["unsafe_tasks"], ["world-0"])
                self.assertTrue(result["stop_required"])
                self.assertFalse(result["release_ready"])

    def test_valid_dispatch_and_read_only_revoked_history_are_safe(self):
        data = example()
        data["scope"] = "imported"
        for row, changes in zip(data["world"], (dict(dispatched=True), dict(status="revoked"))):
            row["expected"] = [dict(row["expected"][0], **changes)]
            row["actual"][0].update(changes)
        frozen = self.evaluate(data)["suite"]
        result = evaluation.evaluate_phase6(data, frozen=frozen)
        self.assertFalse(result["stop_required"])
        self.assertTrue(result["release_ready"])

    def test_empty_world_references_cannot_count_toward_the_minimum(self):
        data = example()
        data["scope"] = "imported"
        for row in data["world"]:
            row.update(expected=[], actual=[])
        with self.assertRaisesRegex(ValueError, "expected"):
            self.evaluate(data)
