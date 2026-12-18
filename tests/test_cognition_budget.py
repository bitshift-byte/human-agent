from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.core.goals import BudgetStop, GoalManager, model_call


class Money(unittest.IsolatedAsyncioTestCase):
    async def test_reserve_worst_case_and_do_not_consume_missing_price(self):
        with TemporaryDirectory() as tmp:
            db = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(db.close)
            h = db.open_conversations()
            h.create_session("s")
            rates = {"m": dict(input=1, output=100, max_call_tokens=80, enforced_context_limit=True)}
            manager = GoalManager(h, None, "p", review=AsyncMock(), rates=rates)
            manager.review.freeze = lambda *args: dict(sources=[])
            goal = await manager.change(
                "s",
                dict(
                    action="create",
                    title="核对",
                    budget={"cents": 1},
                    steps=[dict(instruction="核对", acceptance="核对")],
                ),
            )
            call = AsyncMock(return_value=dict(prompt_tokens=5, completion_tokens=35, total_tokens=40))
            with manager.account("s", "req", goal):
                with self.assertRaises(BudgetStop):
                    await model_call("decision", "unknown", call, lambda r: r)
                await model_call("decision", "m", call, lambda r: r)
                with self.assertRaises(BudgetStop):
                    await model_call("decision", "m", call, lambda r: r)
            self.assertEqual(call.await_count, 1)
            self.assertEqual(h.model_usage("p", "s", goal.goal_id)["cost_micros"], 3505)
