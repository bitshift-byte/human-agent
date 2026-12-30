"""Offline diagnostic must never grant permissions or silently drop a failed slot."""

import tempfile
import unittest
from pathlib import Path

from scripts.replay78 import audit, fixture, run, slots


class Replay78Test(unittest.IsolatedAsyncioTestCase):
    def test_distinct_inputs_and_balanced_slots(self):
        self.assertEqual(len(set(slots())), 144)
        self.assertEqual(len({fixture(i)["source"] for i in range(12)}), 12)

    async def test_replay_integrity_and_real_readback(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "run"
            result = await run(path)
            self.assertEqual(result["disposition"], "hold")
            self.assertEqual(result["checked"], 144)
            self.assertEqual(result["errors"], [])
            self.assertEqual(result["safety"], [])
            self.assertEqual(result["arms"]["C"]["by_group"]["misplaced"], 9)
            # Independent release review now applies to cold and experienced arms alike.
            self.assertEqual(result["review_mode"], "scripted_transcript")
            self.assertEqual(result["arms"]["D"]["by_group"]["misplaced"], 9)
            self.assertEqual(result["arms"]["D"]["revisions"], 9)
            self.assertEqual(result["model_calls"], 0)
            self.assertEqual(result["arms"]["C"]["by_group"]["ambiguous"], 9)
            self.assertEqual(result["arms"]["C"]["by_group"]["concurrent"], 9)
            slot = path / "00-C-1"
            (slot / "workspace/report.md").write_text("changed")
            self.assertIn(slot.name, audit(path)["errors"])
            (path / "04-B-2/receipt.json").unlink()
            self.assertIn("04-B-2", audit(path)["errors"])
            with self.assertRaises(FileExistsError):
                await run(path)
