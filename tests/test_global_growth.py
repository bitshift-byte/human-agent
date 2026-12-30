"""Generation-scoped checklist rehearsal, trial rollback and specialist evidence."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from uuid import uuid4

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.core.cognition import Decisions
from human_agent.core.cognition.global_growth import guidance, reconcile_global
from human_agent.core.goals import GoalManager


class GlobalGrowthTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = SQLiteGraphStore(Path(tmp.name) / "brain.db")
        self.addCleanup(store.close)
        self.h = store.open_conversations()
        self.h.create_session("s")
        self.gen = self.h.session_generation("s")
        self.now = 100
        self.service = Decisions(
            GoalManager(self.h, Mock(), "p"), clock=lambda: self.now
        )
        self.post(
            "settings", enabled=True, training=True, skills=True, global_learning=True
        )

    def post(self, action, **kwargs):
        data = {"generation": self.gen, "request_id": uuid4().hex, **kwargs}
        return self.service.handle("s", action, data)

    def scope(self):
        return self.h.decision_scope("p", "s", self.gen)

    def view(self):
        return self.service.view("s")["global_growth"]

    def fact(self, root, **changes):
        row = dict(
            root=str(root),
            kind="file",
            writer="organ_search_eyes",
            duration_ms=100,
            group=str(root),
            outcome="passed",
            corrected=True,
            failed=["messages"],
            ended=self.now,
            eligible=True,
            detail="private text",
            grant_id="private grant",
        )
        with self.scope():
            self.h.put_decision("delivery_fact", str(root), {**row, **changes})
            reconcile_global(self.h, self.now)

    def advice(self, kind="file"):
        with self.scope():
            return guidance(self.h, kind, self.now)

    def trial(self):
        for i in range(3):
            self.fact(i)
        item = self.view()["candidates"][0]
        self.post("approve_global", id=item["id"])
        return item["id"]

    def test_verified_distinct_roots_same_cause_only_and_no_content(self):
        self.fact(1)
        self.fact(1)
        self.fact(2)
        self.fact(3, group="2")
        self.fact(4, outcome="unknown")
        self.fact(5, eligible=False)
        self.fact(6, failed=["orders"])
        self.fact(7, corrected=False)
        self.fact(8, failed=["private text"])
        self.assertFalse(self.view()["candidates"])
        self.fact(9)
        (item,) = self.view()["candidates"]
        self.assertNotIn("private", str(self.view()))
        self.assertEqual(
            (item["status"], item["samples"], item["cause"]), ("pending", 3, "messages")
        )
        score = item["sandbox"]
        self.assertGreater(score["passed"], score["baseline"])
        self.assertEqual(score["total"], score["passed"])
        self.assertFalse(self.advice()["id"])
        with self.assertRaises(ValueError):
            self.post("approve_global", id=item["id"], generation="old")
        self.post("approve_global", id=item["id"])
        self.assertIn(item["hint"], self.advice()["hint"])
        self.assertFalse(self.advice("code").get("id"))
        self.post("withdraw_global", root="1")
        self.assertFalse(self.advice().get("id"))
        self.assertEqual(self.view()["candidates"][0]["status"], "invalid")

    def test_limited_trial_includes_outstanding_reservations_and_observation_windows(
        self,
    ):
        key = self.trial()
        self.fact(5, skill_id=key, corrected=False, failed=[])
        self.now += 8 * 86400
        self.fact(6, skill_id=key, corrected=False, failed=[])
        with self.scope():
            self.h.put_decision("delivery_pending", "7", dict(root="7", skill_id=key))
        self.assertFalse(self.advice().get("id"))
        windows = self.view()["candidates"][0]["followup"]
        self.assertEqual(windows["7"]["total"], 1)
        self.assertTrue(windows["7"]["complete"])
        self.assertFalse(windows["30"]["complete"])
        self.assertEqual(windows["30"]["passed"], 2)
        self.now += 22 * 86400
        self.assertEqual(self.view()["candidates"][0]["status"], "expired")

    def test_disabled_and_reenabled_no_reactivation(self):
        key = self.trial()
        self.post(
            "settings", enabled=True, training=True, skills=False, global_learning=False
        )
        self.assertFalse(self.advice())
        self.post(
            "settings", enabled=True, training=True, skills=True, global_learning=True
        )
        self.assertFalse(self.advice().get("id"))
        with self.assertRaises(ValueError):
            self.post("approve_global", id=key)

    def test_user_counterexample_and_replacement(self):
        key = self.trial()
        self.post("correct_global", id=key)
        self.assertFalse(self.advice().get("id"))
        for i in range(3, 6):
            self.fact(i)
        replacement = next(
            c for c in self.view()["candidates"] if c["status"] == "pending"
        )
        self.assertEqual(replacement["version"], 2)
        self.post("revoke_global", id=replacement["id"])
        self.assertFalse(self.advice().get("id"))

    def test_failed_trial_stops_and_never_trains_on_itself(self):
        key = self.trial()
        self.fact(4, skill_id=key)
        self.assertFalse(self.advice().get("id"))
        self.assertEqual(self.view()["candidates"][0]["status"], "counterexample")

    def test_profile_requires_comparable_writers_and_penalizes_latency(self):
        for i in range(3):
            self.fact(i, failed=[], corrected=False, duration_ms=200)
        self.assertFalse(self.advice()["recommended"])
        for i in range(4, 7):
            self.fact(i, failed=[], corrected=False, writer="organ_code_hands")
        self.assertEqual(self.advice()["recommended"], "organ_code_hands")
        self.assertEqual(self.advice()["risk"], "normal")
        self.post("withdraw_global", root="4")
        self.assertFalse(self.advice()["recommended"])

    def test_withdraw_trial_receipt_invalidates_instead_of_refilling(self):
        key = self.trial()
        self.fact(4, skill_id=key, corrected=False, failed=[])
        self.post("withdraw_global", root="4")
        self.assertFalse(self.advice().get("id"))
        self.assertEqual(self.view()["candidates"][0]["status"], "invalid")

    def test_code_uses_held_out_empty_runs_and_remains_kind_scoped(self):
        for i in range(3):
            self.fact(i, kind="code", failed=["tests"], writer="organ_code_hands")
        (item,) = self.view()["candidates"]
        self.post("approve_global", id=item["id"])
        self.assertEqual(self.advice("code")["id"], item["id"])
        self.assertFalse(self.advice("file").get("id"))
        with self.scope():
            changed = self.h.decision_event("delivery_fact", "0")
            self.h.put_decision("delivery_fact", "0", dict(changed, outcome="unknown"))
        self.assertFalse(self.advice("code").get("id"))

    def test_versioned_rehearsal_rejects_changed_hint_and_concurrent_install(self):
        for i in range(3):
            self.fact(i, failed=["orders", "diagram"])
        first, second = self.view()["candidates"]
        self.post("approve_global", id=first["id"])
        with self.assertRaises(ValueError):
            self.post("approve_global", id=second["id"])
        with self.scope():
            row = self.h.decision_event("global_checklist", first["id"])
            self.h.put_decision(
                "global_checklist", first["id"], dict(row, hint="untrusted")
            )
        self.assertFalse(self.advice().get("id"))
        self.assertNotIn("untrusted", str(self.view()))

    def test_heldout_monthly_checks_must_detect_each_defect(self):
        from unittest.mock import patch

        for i in range(2):
            self.fact(i, failed=["number", "citation", "mom", "yoy"])
        # This now tests held-out warning selection, not a retired monthly text checker.
        with patch("human_agent.core.cognition.global_growth._fixtures",
                   return_value=[([dict(key="scope", status="passed")], True)]):
            self.fact(2, failed=["number", "citation", "mom", "yoy"])
            self.assertFalse(self.view()["candidates"])
        self.assertEqual(
            {c["cause"] for c in self.view()["candidates"]},
            {"number", "citation", "mom", "yoy"},
        )

    def test_old_settings_do_not_authorize_document_learning(self):
        with self.h.decision_scope("p", "s", self.gen):
            self.h.put_decision(
                "settings", "current", dict(enabled=True, training=True, skills=True)
            )
        self.assertFalse(self.view()["enabled"])
        self.post("settings", enabled=True, training=False, global_learning=True)
        self.assertTrue(self.view()["enabled"])
