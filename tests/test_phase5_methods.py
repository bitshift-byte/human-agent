"""Legacy SQLite grants are data only. They may never reactivate a content validator."""
from pathlib import Path
from hashlib import sha256
import json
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
        # Exercise the migration boundary separately from the retired HTTP endpoint.
        action = "method_" + action if action else ""
        data = dict(id="", operation="", version="", code="", columns={}, metric="",
                    generation=self.store.session_generation(session))
        data.update(extra)
        if item:
            data.update(id=item["id"], version=item["version"])
        def digest(*values):
            return sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()
        return self.store.method_request("p", session, action, data, digest)

    def test_old_grants_cannot_enable_automatic_acceptance(self):
        self.assertFalse(self.methods.select("a", self.spec))
        with self.assertRaises(ValueError):
            self.methods.manage("a", {"action":"method_approve", "id":self.source["id"]})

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
        self.assertFalse(self.methods.select("b", {**self.spec, "required": ["number"]}))
        stored = self.act("b", "")["items"][0]
        self.assertEqual((stored["id"], stored["state"]), (pending["id"], "approved"))
        self.assertFalse(self.methods.select("b", self.spec))
        self.act("a", "revoke", self.source)
        self.assertEqual(self.act("b", "")["items"][0]["state"], "disabled")
        self.assertFalse(self.methods.select("b", self.spec))

    def test_two_distinct_failures_disable(self):
        pending = self.act("a", "map", self.source, metric="结存量", columns=self.columns)["items"][0]
        self.act("a", "approve", pending)
        current = {"selected":pending["id"]}
        for n in ("one", "one", "two"):
            self.assertEqual(self.act("a", "")["items"][0]["state"], "approved")
            self.record("a", n, {**current, "loaded": True, "grade": "failed"})
        self.assertEqual(self.act("a", "")["items"][0]["state"], "disabled")
        self.assertFalse(self.methods.select("a", self.spec))
