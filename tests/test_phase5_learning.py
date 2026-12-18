import tempfile
from pathlib import Path
import unittest
from uuid import uuid4
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import OrganTicket


class LearningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = SQLiteGraphStore(Path(tmp.name) / "test.db")
        self.addCleanup(self.db.close)
        self.store = self.db.open_conversations()
        for session in ("a", "b"):
            self.store.create_session(session)
        self.gen = self.store.session_generation("a")
        ticket = OrganTicket("r", "eyes", "report", session_id="a")
        self.store.settle_acceptance(
            "p",
            self.gen,
            ticket,
            "file",
            dict(outcome="passed", root="r", checks=[], metric="销售额", artifact_digest="a" * 64),
        )

    def test_versions_idempotence_scope_and_deletion(self):
        action = dict(
            action="remember",
            operation=uuid4().hex,
            unit="万元",
            scope="session",
            digest="a" * 64,
            prior="",
            generation=self.gen,
        )
        history = self.store
        history.learn_report("p", "a", "r", action)
        history.learn_report("p", "a", "r", action)
        rule = history.report_rule("p", "a")
        self.assertEqual(rule["unit"], "万元")
        self.assertFalse(history.report_rule("p", "b"))
        self.assertFalse(history.report_rule("other", "a"))
        with self.assertRaises(ValueError):
            history.learn_report("p", "a", "r", {**action, "unit": "元"})
        history.learn_report(
            "p", "a", "r", {**action, "action": "revoke", "prior": rule["id"], "operation": uuid4().hex}
        )
        self.assertFalse(history.report_rule("p", "a"))
        history.learn_report("p", "a", "r", {**action, "scope": "project", "operation": uuid4().hex})
        self.assertEqual(history.report_rule("p", "b")["unit"], "万元")
        history.delete_session("a")
        history.create_session("a")
        self.assertFalse(history.report_rule("p", "b"))
        with self.assertRaises(ValueError):
            history.learn_report("p", "a", "r", action)

    def test_comparison_requires_independent_roots_and_loses_corrected_sample(self):
        for n in ("r", "r", "r2", "r3"):
            self.store.settle_acceptance(
                "p",
                self.gen,
                OrganTicket(n, "eyes", "r", session_id="a"),
                "file",
                dict(root=n, checks=[], metric="销售额", artifact_digest="a" * 64, outcome="passed"),
            )
            self.store.learn_report(
                "p",
                "a",
                n,
                dict(action="compare", unit="万元", generation=self.gen, digest="a" * 64, operation=uuid4().hex),
            )
            self.assertEqual(self.store.report_experience("p", "a")["suggestion"], "万元" if n == "r3" else "")
        self.assertFalse(self.store.report_rule("p", "a"))
        self.store.learn_report(
            "p", "a", "r", dict(action="region", generation=self.gen, digest="a" * 64, operation=uuid4().hex)
        )
        self.assertFalse(self.store.report_experience("p", "a")["suggestion"])

    def test_operation_replay_and_recreated_session(self):
        change = dict(generation=self.gen, operation=uuid4().hex, action="create", title="x")
        self.assertIsNone(self.store.claim_goal_change("p", "a", change))
        with self.assertRaises(ValueError):
            self.store.claim_goal_change("p", "a", change)
        self.store.record_goal_change("p", "a", change["operation"], dict(revision=1))
        self.assertEqual(self.store.claim_goal_change("p", "a", change), dict(revision=1))
        with self.assertRaises(ValueError):
            self.store.claim_goal_change("p", "a", {**change, "title": "y"})
        self.store.delete_session("a")
        self.store.create_session("a")
        with self.assertRaises(ValueError):
            self.store.claim_goal_change("p", "a", change)
