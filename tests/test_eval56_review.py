"""Synthetic, fully paired records and ephemeral keys test the blind protocol."""
import copy
import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import human_agent.core.evaluation as evaluation

digest = evaluation.fingerprint


def enrollment(keys):
    if __package__:
        from .test_eval_phase5 import PairedMetrics
    else:
        from test_eval_phase5 import PairedMetrics
    manifest, base, new = PairedMetrics.fixture()
    manifest["minimum_tasks"].update(first_pass=54, manual_rework=54, repeated_errors=12,
                                     autonomous_correction=12, skill_match=10, cost_micros=60,
                                     elapsed_ms=54, tokens=60, proactive_helpful=30)
    prices = {"m": {"input": 3, "output": 5}}
    receipts = []
    for arm in (base, new):
        arm["controls"].update(suite=digest(manifest), prices_sha256=digest(prices))
        for i, t in enumerate(arm["trials"]):
            tag = [i, arm["source"]]
            t["draft_label"] = None
            if arm is new:
                t["call_costs_micros"] = [8, 8]
            t["correction_turns"] = list(dict.fromkeys(map(digest, t["correction_turns"])))
            receipt = dict(root=digest(tag), observation_days=7, source=arm["source"], prices_sha256=digest(prices),
                           material=digest(t["id"]), state_sha256=digest(["raw", tag]),
                           goal=digest(["goal", tag]), workspace=digest(["workspace", tag]),
                           raw_first=t["first_sha256"], raw_final=t["measured_sha256"],
                           call_ids=[digest([tag,j]) for j in range(len(t["call_costs_micros"]))],
                           feedback=arm["feedback"] if i == 0 else {},
                           **{k:t[k] for k in ("correction_turns", "call_costs_micros", "decision_tokens",
                                               "repairs", "eligible_before_repair", "duration_ms")})
            t["evidence_sha256"] = digest(receipt)
            receipts.append(receipt)
    pilots = [dict(number=i+1, material=m, variants=[], unresolved=[],
                   **{key:digest([key,i]) for key in ("task", "permit", "expected", "actual", "receipt", "signoff")})
              for i, m in enumerate(manifest["pilot_materials"])]
    return dict(manifest=manifest, prices=prices, baseline=base, candidate=new, receipts=receipts, pilots=pilots,
                reviewers=[k.public_key().public_bytes_raw().hex() for k in keys], observation_days=7)


class BlindTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(hasattr(evaluation, "blind_packet"), "missing blind reconciliation")
        self.keys = [Ed25519PrivateKey.generate() for _ in range(3)]
        self.data = enrollment(self.keys)

    def test_only_hashes_exposed_then_arbitration_and_phase5_reimport(self):
        packet = evaluation.blind_packet(self.data)
        self.assertEqual(len(packet["items"]), 360)
        for item in packet["items"].values():
            self.assertEqual(set(item), {"material", "raw_first", "raw_final"})
        self.assertNotIn(self.data["candidate"]["source"], str(packet))
        labels = {k:dict(first_sha256=v["raw_first"], measured_sha256=v["raw_final"])
                  for k,v in packet["items"].items()}
        review = evaluation.sign_review(packet, labels, self.keys[0])
        with self.assertRaisesRegex(ValueError, "reviewer"):
            evaluation.score_reviews(self.data, [review, review])
        other = copy.deepcopy(labels)
        disputed = next(k for k in other if other[k]["first_sha256"] != digest("wrong"))
        other[disputed]["measured_sha256"] = digest("other")
        reviews = [review, evaluation.sign_review(packet, other, self.keys[1])]
        conflicts = evaluation.disputes(self.data, reviews)
        self.assertEqual(list(conflicts["items"]), [disputed])
        with self.assertRaisesRegex(ValueError, "adjudication"):
            evaluation.score_reviews(self.data, reviews)
        ruling = evaluation.sign_review(conflicts, {disputed: labels[disputed]}, self.keys[2])
        result = evaluation.score_reviews(self.data, reviews, ruling)
        self.assertEqual(result["comparison"]["paired_runs"], 180)
        self.assertEqual(result["audit"]["disputes"], 1)
        self.assertEqual(result["audit"]["candidate"]["natural_first_pass"]["samples"], 126)
        self.assertEqual(result["audit"]["candidate"]["decision_calls"], 360)
        self.assertFalse(result["release_ready"])
        self.assertEqual(result["controls"]["adjudication_sha256"], digest(ruling))
        reviews[1]["labels"][disputed]["measured_sha256"] = digest("patched")
        with self.assertRaisesRegex(ValueError, "signature"):
            evaluation.score_reviews(self.data, reviews, ruling)

    def test_disallow_incomplete_review_changed_prices_reused_calls_and_pilot_variants(self):
        packet = evaluation.blind_packet(self.data)
        with self.assertRaisesRegex(ValueError, "coverage"):
            evaluation.sign_review(packet, {}, self.keys[1])
        for change in ("calls", "price", "pilot", "tokens", "vote", "floor"):
            data = copy.deepcopy(self.data)
            receipt = data["receipts"][1]
            if change == "calls":
                receipt["call_ids"] = data["receipts"][0]["call_ids"]
            elif change == "price":
                data["prices"]["m"]["input"] = 6
            elif change == "pilot":
                data["pilots"][2]["variants"] = [receipt["material"]]
            elif change == "tokens":
                receipt["decision_tokens"] = [2]
            elif change == "vote":
                receipt["feedback"] = data["receipts"][0]["feedback"]
            else:
                data["manifest"]["minimum_tasks"]["manual_rework"] = 1
            data["baseline"]["trials"][1]["evidence_sha256"] = digest(receipt)
            with self.subTest(change=change), self.assertRaises(ValueError):
                evaluation.blind_packet(data)

    def test_registration_precedes_observations_and_binds_reviewers_and_prices(self):
        self.assertTrue(hasattr(evaluation, "register_review"), "needs pre-run registration")
        prereg = {key:self.data[key] for key in ("manifest", "prices", "reviewers", "pilots", "observation_days")}
        prereg.update(baseline=self.data["baseline"]["source"], candidate=self.data["candidate"]["source"],
                      controls=self.data["baseline"]["controls"])
        frozen = evaluation.register_review(prereg)
        packet = evaluation.blind_packet(self.data, frozen=frozen)
        labels = {key:dict(first_sha256=r["raw_first"], measured_sha256=r["raw_final"])
                  for key, r in packet["items"].items()}
        votes = [evaluation.sign_review(packet, labels, key) for key in self.keys[:2]]
        unregistered = evaluation.score_reviews(self.data, votes)
        self.assertIn("unregistered", unregistered["release_blockers"])
        registered = evaluation.score_reviews(self.data, votes, frozen=frozen)
        self.assertNotIn("unregistered", registered["release_blockers"])
        self.data["observation_days"] = 1
        with self.assertRaisesRegex(ValueError, "registration"):
            evaluation.blind_packet(self.data, frozen=frozen)

    def test_prelabelled_repairs_require_complete_unmodified_receipts(self):
        for field, value in (("repairs", None), ("eligible_before_repair", None),
                             ("repairs", 0), ("eligible_before_repair", False)):
            data = copy.deepcopy(self.data)
            receipt = data["receipts"][0]
            receipt[field] = value
            data["baseline"]["trials"][0]["evidence_sha256"] = digest(receipt)
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                evaluation.blind_packet(data)

    def test_more_decisions_than_settled_or_pending_model_calls_rejected(self):
        receipt = self.data["receipts"][180]
        trial = self.data["candidate"]["trials"][0]
        receipt["decision_tokens"] = trial["decision_tokens"] = [10, 5, None]
        trial["evidence_sha256"] = digest(receipt)
        with self.assertRaisesRegex(ValueError, "decision"):
            evaluation.blind_packet(self.data)

    def test_unchanged_prelabelled_draft_cannot_be_scored_as_repaired(self):
        receipt = self.data["receipts"][180]
        trial = self.data["candidate"]["trials"][0]
        answer = receipt["raw_final"]
        receipt["raw_final"] = trial["measured_sha256"] = receipt["raw_first"]
        trial["evidence_sha256"] = digest(receipt)
        packet = evaluation.blind_packet(self.data)
        labels = {key:dict(first_sha256=r["raw_first"], measured_sha256=r["raw_final"])
                  for key, r in packet["items"].items()}
        disputed = next(key for key, r in packet["items"].items() if r["raw_first"] == r["raw_final"] == digest("wrong"))
        labels[disputed]["measured_sha256"] = answer
        votes = [evaluation.sign_review(packet, labels, key) for key in self.keys[:2]]
        with self.assertRaisesRegex(ValueError, "unchanged"):
            evaluation.score_reviews(self.data, votes)

    def test_observation_window_must_match_the_registered_duration(self):
        receipt = self.data["receipts"][0]
        receipt["observation_days"] = 1
        self.data["baseline"]["trials"][0]["evidence_sha256"] = digest(receipt)
        with self.assertRaisesRegex(ValueError, "observation window"):
            evaluation.blind_packet(self.data)
