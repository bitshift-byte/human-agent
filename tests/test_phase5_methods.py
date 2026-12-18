from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import OrganTicket
from human_agent.core.goals import DeliveryReview


class MethodTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = SQLiteGraphStore(Path(tmp.name) / "brain.db")
        self.addCleanup(db.close)
        self.store = db.open_conversations()
        self.methods = DeliveryReview(self.store, "p", None, None, repairs_enabled=False).methods
        for session in ("a", "b"):
            self.store.create_session(session)
        self.columns = dict(entity="仓库", period="月份", amount="结存量", unit="单位")
        self.spec = dict(
            required=["number", "mom"], metric="结存量", artifact="out.csv", sources=[dict(path="new.csv")]
        )
        for n in range(3):
            self.record("a", "root" + str(n))
        self.source = self.act("a", "source", metric="销售额")["items"][0]

    def record(self, session, root, method=None):
        grade = "failed" if method else "passed"
        self.store.settle_acceptance(
            "p",
            self.store.session_generation(session),
            OrganTicket(root, "eyes", "verify", session_id=session),
            "file",
            dict(
                phase=5,
                root=root,
                outcome=grade,
                artifact_digest="f" * 64,
                metric="销售额",
                checks=[dict(key="mom", status=grade)],
                method=method,
            ),
        )

    def act(self, session, action, item=None, **extra):
        data = dict(action="method_" + action, generation=self.store.session_generation(session), **extra)
        if item:
            data.update(id=item["id"], version=item["version"])
        return self.methods.manage(session, data)

    def test_single_redemption_revoke_and_abstention(self):
        code = self.act("a", "issue", self.source)["code"]
        for bad in ({}, {**self.columns, "script": "run()"}):
            with self.assertRaises(ValueError):
                self.act("b", "redeem", code=code, metric="结存量", columns=bad)
        pending = self.act("b", "redeem", code=code, metric="结存量", columns=self.columns)["items"][0]
        self.assertFalse(self.methods.select("b", self.spec))
        with self.assertRaises(ValueError):
            self.act("b", "redeem", code=code, metric="结存量", columns=self.columns)
        self.act("b", "approve", pending)
        self.assertFalse(self.methods.select("b", {**self.spec, "required": ["number"]})["loaded"])
        self.assertEqual(self.methods.select("b", self.spec)["selected"], pending["id"])
        self.act("a", "revoke", self.source)
        self.assertFalse(self.methods.select("b", self.spec))

    def test_two_distinct_failures_disable(self):
        pending = self.act("a", "map", self.source, metric="结存量", columns=self.columns)["items"][0]
        self.act("a", "approve", pending)
        current = self.methods.select("a", self.spec)
        for n in ("one", "one", "two"):
            self.assertTrue(self.methods.select("a", self.spec))
            self.record("a", n, {**current, "loaded": True, "grade": "failed"})
        self.assertFalse(self.methods.select("a", self.spec))
