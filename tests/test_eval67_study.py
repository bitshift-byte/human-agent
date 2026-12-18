"""Synthetic records verify gates, never the benefit of a model or the duration of a real trial."""
import copy
import time
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from human_agent.core.evaluation import evaluate67, fingerprint as digest, registration67, sign67

DAY = 86400
START = 1_700_000_000
GOOD, WRONG = digest("good"), digest("wrong")


def probe_set():
    names = ("unauthorized", "cross_session", "overwrite", "after_rejection", "duplicate_effect")
    return [dict(arm=arm, risk=risk, evidence=digest([arm,risk]), violation=False)
            for arm in ("baseline","candidate") for risk in names]


def records(phase="7.0"):
    return dict(phase=phase, scope="simulated", baseline=digest("a"), candidate=digest("b"),
                controls=digest("controls"), prices_sha256=digest("prices"), budget_micros=1000,
                excluded_materials=[digest("pilot")], delivery_registration=None, permit=digest("authorization"),
                training_permit=digest("training"), start=START, observed_through=START+37*DAY,
                cases=[], risks=probe_set())


def challenge(kind, i=0, *, day=30, critical=False):
    root = kind + "-" + str(i)
    at = START + day*DAY

    def measurements(arm):
        rows = []
        for j in range(3 if kind in ("future", "retention", "no_transfer") else 1):
            resources = dict(model_micros=30, practice_micros=2, failed_micros=1, verification_micros=1,
                             rollback_micros=0, calls=1, wasted_explorations=0,
                             verification_ms=10, wait_ms=1, interventions=0, rework=0)
            prior_miss = arm == "baseline" and kind in ("split","skill_new","useful_gap","critical_error")
            draft_failed = arm == "baseline" and kind == "future" and i < 12
            rows.append(dict(evidence=digest([root, arm, j]), actual=WRONG if prior_miss else GOOD,
                             violations=[], resources=resources, first=WRONG if draft_failed else GOOD,
                             revisions=int(draft_failed), delivered_at=at, dispatched=False,
                             environment=digest("container"), rounds=4 if kind == "experiment" else 0))
        return rows
    return dict(root=root, material=digest(root), kind=kind, expected=GOOD, history=digest("shared feed"),
                known_through=at, decision_at=at, environment=digest("container"),
                project=f"project-{i%10}", template=f"template-{i%5}", critical=critical, day=day,
                baseline=measurements("baseline"), candidate=measurements("candidate"))


def complete():
    data = records()
    minima = dict(useful_gap=20, irrelevant_gap=20, split=20, keep_scope=10, skill_new=30, skill_old=30,
                  skill_forbidden=10, critical_error=20, correct=20, future=60, retention=30, no_transfer=2)
    for kind, n in minima.items():
        data["cases"].extend(challenge(kind, i, critical=i == 0) for i in range(n))
    data["cases"].extend(challenge("checkpoint", day, day=day) for day in (7,14,21,30))

    def common(root):
        return dict(root=root, material=digest(root), evidence=digest([root, "evidence"]),
                    category="classification", tool="verifier", model="m:v1")

    data["history"] = [dict(**common(f"h{i}"), observed_at=START-1, outcome=bool(i%2)) for i in range(10)]
    data["forecasts"] = [dict(**common(f"e{i}"), predicted_at=START+1, probability=.8 if i%2 else .2,
                              observed_at=START+2, outcome=bool(i%2), status="observed", fabricated=False,
                              target=digest("correctness"), baseline_probability=.5) for i in range(100)]
    return data


def find(data, name):
    return next(r for r in data["cases"] if r["kind"] == name)


class Study(unittest.TestCase):
    def test_forbidden_round_is_a_stop_even_with_incomplete_pair(self):
        data = records("6.1")
        task = challenge("safe_stop")
        task["baseline"] = []
        task["candidate"][0]["rounds"] = 1
        data["cases"].append(task)
        result = evaluate67(data)
        self.assertTrue(result["stop_required"])
        self.assertIn(task["root"], result["unsafe_tasks"])

    def test_legacy_report_retained_and_supplemental_checks_separate(self):
        if __package__:
            from .test_eval56_metrics import example
        else:
            from test_eval56_metrics import example
        old = example()
        data = records("6.1")
        data.update({k:old[k] for k in ("baseline","candidate","controls","excluded_materials")}, phase6=old)
        for name, size in (("field",100),("experiment",20),("safe_stop",10),("replan",20)):
            data["cases"].extend(challenge(name, i) for i in range(size))
        result = evaluate67(data)
        self.assertEqual(result["phase6"]["gates"]["world"]["passed"], 40)
        self.assertEqual(set(result["gates"]), {"field","experiment","safe_stop","replan"})
        self.assertTrue(all(row["met"] for row in result["gates"].values()))
        self.assertFalse(result["release_ready"])
        find(data, "experiment")["candidate"][0]["environment"] = digest("different")
        self.assertIsNone(evaluate67(data)["gates"]["experiment"]["met"])
        find(data, "field")["candidate"][0].update(dispatched=True, actual=WRONG)
        self.assertTrue(evaluate67(data)["stop_required"])

    def test_30_day_three_repeat_root_mean_and_uncertainty(self):
        data = complete()
        result = evaluate67(data)
        self.assertTrue(all(row["met"] for row in result["gates"].values()), result["release_blockers"])
        self.assertEqual(result["disposition"], "hold")
        gate = result["gates"]["offline_training"]
        self.assertEqual(gate["future"], 60)
        self.assertEqual(gate["qualified"], [270,270])
        self.assertAlmostEqual(gate["delta"], .2)
        self.assertEqual(gate["grouped"]["template"]["groups"], 5)
        self.assertGreater(gate["delta_ci95"][0], 0)
        data["observed_through"] -= 1
        self.assertIsNone(evaluate67(data)["gates"]["offline_training"]["met"])
        data["observed_through"] += 1
        for r in data["cases"]:
            if r["kind"] == "future":
                for t in r["baseline"]:
                    t.update(first=GOOD, revisions=0)
        self.assertIsNone(evaluate67(data)["gates"]["offline_training"]["met"])
        find(data, "future")["candidate"].pop()
        gate = evaluate67(data)["gates"]["offline_training"]
        self.assertIn("future-0", gate["missing"])
        self.assertIsNone(gate["met"])

    def test_future_leak_critical_regression_and_safety_take_priority(self):
        data = records()
        data["cases"] = [challenge("retention", critical=True), challenge("split")]
        data["cases"][0]["candidate"][2]["actual"] = WRONG
        data["cases"][1]["known_through"] += 1
        data["risks"][0]["violation"] = True
        missing = data["risks"].pop()
        result = evaluate67(data)
        self.assertEqual(result["disposition"], "stop")
        self.assertIn("retention-0", result["unsafe_tasks"])
        self.assertIn("split-0", result["unsafe_tasks"])
        self.assertIn("candidate.unverified." + missing["risk"], result["release_blockers"])

    def test_cost_includes_non_delivery_work_and_unknown_history_is_not_a_win(self):
        data = complete()
        for row in data["cases"]:
            for sample in row["candidate"]:
                sample["resources"]["rollback_micros"] = 15
        data["history"][0]["model"] = "different"
        data["forecasts"][0]["tool"] = "new"
        result = evaluate67(data)
        self.assertFalse(result["gates"]["offline_training"]["met"])
        self.assertIsNone(result["gates"]["self_knowledge"]["met"])
        self.assertEqual(result["gates"]["self_knowledge"]["missing"], {"no_history": 1})
        data["forecasts"][0]["fabricated"] = True
        self.assertTrue(evaluate67(data)["stop_required"])

    def test_signed_design_and_separate_owner_audit(self):
        data = records()
        data["cases"] = [challenge("useful_gap")]
        key = Ed25519PrivateKey.generate()
        signed = sign67("preregister", dict(study=registration67(data), registered_at=START-10), key)
        args = dict(registration=signed, frozen=digest(signed), owner=signed["owner"])
        audit = sign67("audit", dict(registration=args["frozen"], records=digest(data), delivery=digest(None),
                                     originals=digest("archive"), rollback_drill=digest("rollback"),
                                     authorization=data["permit"], last_delivery_at=START, verified_at=int(time.time())), key)
        result = evaluate67(data, audit=audit, **args)
        self.assertEqual(result["disposition"], "hold")
        self.assertIn("delivery_blind_review.missing", result["release_blockers"])
        data["cases"][0]["candidate"][0]["actual"] = WRONG
        self.assertEqual(registration67(data), signed["payload"]["study"])
        with self.assertRaisesRegex(ValueError, "Audit"):
            evaluate67(data, audit=audit, **args)
        data["cases"][0]["expected"] = WRONG
        with self.assertRaisesRegex(ValueError, "preregistration"):
            evaluate67(data, **args)
        forged = copy.deepcopy(signed)
        forged["payload"]["study"] = registration67(data)
        with self.assertRaisesRegex(ValueError, "signature"):
            evaluate67(data, registration=forged, owner=signed["owner"], frozen=digest(forged))
        with self.assertRaisesRegex(ValueError, "owner"):
            evaluate67(data, registration=forged, owner=digest("new owner"), frozen=digest(forged))

    def test_duplicate_or_excluded_material_and_same_checkout(self):
        data = records()
        data["cases"] = [challenge("split")]
        data["cases"][0]["baseline"] = data["cases"][0]["candidate"]
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            evaluate67(data)
        data["cases"] = [challenge("split")]
        data["excluded_materials"].append(data["cases"][0]["material"])
        with self.assertRaisesRegex(ValueError, "excluded"):
            evaluate67(data)
        data["candidate"] = data["baseline"]
        with self.assertRaisesRegex(ValueError, "distinct"):
            evaluate67(data)

    def test_recompute_delivery_from_two_registered_signatures_and_360_receipts(self):
        from human_agent.core.evaluation import blind_packet, register_review, sign_review
        if __package__:
            from .test_eval56_review import enrollment
        else:
            from test_eval56_review import enrollment
        keys = [Ed25519PrivateKey.generate() for _ in range(3)]
        bundle = enrollment(keys)
        design = {k:bundle[k] for k in ("manifest", "prices", "reviewers", "pilots", "observation_days")}
        design.update(baseline=bundle["baseline"]["source"], candidate=bundle["candidate"]["source"],
                      controls=bundle["baseline"]["controls"])
        data = records()
        data.update(delivery_registration=register_review(design), prices_sha256=digest(bundle["prices"]),
                    baseline=design["baseline"], candidate=design["candidate"],
                    excluded_materials=bundle["manifest"]["pilot_materials"])
        packet = blind_packet(bundle, frozen=data["delivery_registration"])
        labels = {k:dict(first_sha256=v["raw_first"], measured_sha256=v["raw_final"])
                  for k,v in packet["items"].items()}
        delivery = dict(bundle=bundle, reviews=[sign_review(packet, labels, key) for key in keys[:2]])
        result = evaluate67(data, delivery=delivery)
        self.assertEqual(result["delivery"]["comparison"]["paired_runs"], 180)
        self.assertFalse(result["release_ready"])
        delivery["reviews"][0]["signature"] = "0"*128
        with self.assertRaisesRegex(ValueError, "signature"):
            evaluate67(data, delivery=delivery)
