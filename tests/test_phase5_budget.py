from concurrent.futures import ThreadPoolExecutor
import tempfile
from pathlib import Path
import unittest
from human_agent.adapters.storage.sqlite import SQLiteGraphStore


class BudgetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = SQLiteGraphStore(Path(tmp.name) / "brain.db")
        self.addCleanup(db.close)
        self.history = db.open_conversations()
        self.history.create_session("s")
        self.gen = self.history.session_generation("s")

    def test_only_one_reservation_unknown_usage_and_restart_accounting(self):
        def claim(k):
            return self.history.reserve_model(
                "p", "s", self.gen, "g", "r", k, "specialist", "m", 100, {"tokens": 100}
            )

        with ThreadPoolExecutor(2) as pool:
            ids = list(pool.map(claim, ("a", "b")))
        self.assertEqual(ids.count(True), 1)
        self.assertFalse(claim("z"))
        k = "ab"[ids.index(True)]
        self.history.settle_model(k, {}, 100, None)
        self.assertFalse(claim("z"))
        state = self.history.model_usage("p", "s", "g")
        self.assertEqual(state["held"], 100)
        self.assertIsNone(state["cost_micros"])
        self.history.settle_model(
            k, dict(prompt_tokens=10, completion_tokens=20, total_tokens=30), 200, ("v", 100)
        )
        self.history.settle_model(
            k, dict(prompt_tokens=10, completion_tokens=20, total_tokens=30), 500, ("v", 100)
        )
        self.assertEqual(self.history.model_usage("p", "s", "g")["tokens"], 30)
        self.assertEqual(self.history.model_usage("p", "s", "g")["cost_micros"], 100)
        self.history.delete_session("s")
        self.history.create_session("s")
        self.assertFalse(claim("c"))

    def test_explicit_zero_and_inconsistent_totals(self):
        def claim(k, budget):
            return self.history.reserve_model("p", "s", self.gen, "g", "r", k, "decision", "m", 100, budget)

        for key in ("seconds", "calls", "tokens"):
            self.assertFalse(claim(key, {key: 0}))
        self.assertTrue(claim("a", {"tokens": 101}))
        self.history.settle_model("a", dict(prompt_tokens=100, completion_tokens=10, total_tokens=1), 5, None)
        self.assertFalse(claim("b", {"tokens": 101}))
        self.assertEqual(self.history.model_usage("p", "s", "g")["held"], 100)
