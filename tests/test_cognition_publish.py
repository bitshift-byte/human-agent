import unittest
from unittest.mock import patch
from human_agent.contracts import VerifiedFile
import test_advanced_acceptance as fixtures


class Boundaries(unittest.IsolatedAsyncioTestCase):
    async def test_stop_signal(self):
        for attr in ("approval_denied", "needs_input", "spinal_violation", "success"):
            await fixtures.Publication.prepare(self)
            setattr(self.result, attr, attr != "success")
            with self.assertRaises(ValueError):
                self.goals.assess(self.ticket, self.result)
            self.assertFalse((self.root / "report.md").exists())

    async def test_changed_readback(self):
        await fixtures.Publication.prepare(self)
        publisher = self.goals.review.publisher
        original = publisher.publish

        def changed(*args):
            reader = original(*args)
            moments = iter([reader(), VerifiedFile("report.md", "0" * 64, ())])
            return lambda: next(moments)

        with patch.object(publisher, "publish", changed):
            report = self.goals.assess(self.ticket, self.result)
        self.assertEqual(report["outcome"], "unknown")
