import unittest
import test_phase5_methods
from human_agent.contracts import OrganTicket


class ExtraMethods(unittest.TestCase):
    setUp = test_phase5_methods.MethodTests.setUp
    act = test_phase5_methods.MethodTests.act
    record = test_phase5_methods.MethodTests.record

    def test_transfer_complete_checklists_only(self):
        for k, key in (("文档引文", "citation"), ("代码回归", "regression")):
            for n in range(3):
                root = k + str(n)
                self.store.settle_acceptance(
                    "p",
                    self.store.session_generation("a"),
                    OrganTicket(root, "eyes", "verify", session_id="a"),
                    "file",
                    dict(outcome="passed", checklist=k, checks=[dict(key=key, status="passed")]),
                )
            item = next(m for m in self.act("a", "source", metric=k)["items"] if m["metric"] == k)
            code = self.act("a", "issue", item)["code"]
            with self.assertRaises(ValueError):
                self.act("b", "redeem", code=code, metric=k, columns=dict(script="import"))
            mapped = next(
                m
                for m in self.act("b", "redeem", code=code, metric=k, columns={})["items"]
                if m["metric"] == k
            )
            self.act("b", "approve", mapped)
            spec = dict(
                required=[key],
                enhanced=True,
                sources=[dict(path="new.txt", digest="d")],
                scope=["new.py"],
                profile="research" if key == "citation" else "",
                regression_required=key == "regression",
            )
            stored = next(m for m in self.act("b", "")["items"] if m["id"] == mapped["id"])
            self.assertEqual(stored["state"], "approved")
            self.assertFalse(self.methods.select("b", spec))
            self.assertFalse(self.methods.select("b", dict(spec, required=["path"])).get("selected"))
            self.act("a", "revoke", item)
            stored = next(m for m in self.act("b", "")["items"] if m["id"] == mapped["id"])
            self.assertEqual(stored["state"], "disabled")
            self.assertFalse(self.methods.select("b", spec))
