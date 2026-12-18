import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.core.cognition import analyze, calibrate, compare_actions, Decisions, DecisionError
from human_agent.core.goals import GoalManager


def observed(value=460):
    return dict(
        subject="orders",
        context="region A",
        metric="P95",
        unit="ms",
        start=10,
        end=20,
        value=value,
        source="monitor",
        line=2,
        ttl=300,
    )


def study():
    return dict(
        versions=["v1", "v2"],
        loads=[100, 200],
        controlled=True,
        matched=True,
        samples=[[179, 180, 181], [331, 330, 329], [250, 248, 252], [460, 460, 463]],
    )


class Reasoning(unittest.TestCase):
    def test_matched_trial_and_counterexample(self):
        trial = study()
        self.assertEqual(analyze(trial)["effects"], dict(version=[150, 210], load=[70, 130], interaction=60))
        for key in ["controlled", "matched"]:
            self.assertNotIn("effects", analyze({**trial, key: False}))
        self.assertNotIn("effects", analyze(None))
        self.assertNotIn("effects", analyze({**trial, "samples": [[3], [4], [8], [9]]}))

    def test_choice_and_uncertainty(self):
        for minutes, replay, choice in [
            (20, True, "replay"),
            (6, True, "inspect"),
            (20, False, "inspect"),
            (0, False, "wait"),
        ]:
            self.assertEqual(compare_actions(minutes, replay, True)["selected"], choice)
        self.assertAlmostEqual(
            calibrate([(0.8, 1), (0.7, 0), (0.4, 1), (0.1, 0), (0.5, None)])["brier"], 0.225
        )
        self.assertIsNone(calibrate([])["brier"])
        self.assertEqual(
            compare_actions(6, False, True, durations=[140, 320, 500, 900, 110])["selected"], "wait"
        )


class Journal(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = SQLiteGraphStore(Path(tmp.name) / "brain.db")
        self.addCleanup(db.close)
        self.h = db.open_conversations()
        self.h.create_session("s")
        self.h.create_session("t")
        self.gen = self.h.session_generation("s")
        self.manager = GoalManager(self.h, None, "p")
        self.now = 1000
        self.d = Decisions(self.manager, clock=lambda: self.now)
        self.index = 0

    def post(self, action, **kwargs):
        self.index += 1
        return self.d.handle("s", action, dict(generation=self.gen, request_id=f"op{self.index}", **kwargs))

    async def goal(self):
        self.g = await self.manager.change(
            "s",
            dict(
                action="create", title="调查", steps=[dict(instruction="查看现有导出", acceptance="核实请求")]
            ),
        )
        return self.g.goal_id

    async def test_default_disabled_replay_conflict_expiry_and_deletion(self):
        self.assertFalse(self.d.view("s")["enabled"])
        with self.assertRaises(DecisionError):
            self.post("observe", observation=observed())
        self.post("settings", enabled=True, training=False)
        first = self.post("observe", observation=observed(), study=study())
        self.assertEqual(first["analysis"]["effects"]["interaction"], 60)
        self.now += 1
        self.post("observe", observation={**observed(470), "source": "second"})
        self.assertTrue(all(item["state"] == "conflict" for item in self.d.view("s")["facts"]))
        self.assertEqual(len(self.d.view("s", as_of=1000)["facts"]), 1)
        self.assertFalse(self.d.view("t")["facts"])
        self.post("forget", fact_id=first["id"])
        self.assertEqual(self.d.view("s")["facts"][0]["state"], "active")
        self.assertEqual(len(self.d.view("s", as_of=1000)["facts"]), 0)
        self.now += 302
        self.assertEqual(self.d.view("s")["facts"][0]["state"], "expired")
        self.h.delete_session("s")
        self.h.create_session("s")
        self.assertEqual(self.d.view("s")["facts"], [])
        with self.assertRaises(DecisionError):
            self.post("settings", enabled=True, training=True)

    async def test_once_only_confirmation_and_observed_outcome(self):
        goal = await self.goal()
        self.post("settings", enabled=True, training=False)
        p = self.post("preview", goal_id=goal, plan_revision=1, minutes=6)
        self.assertFalse(self.manager.list("s")[0].inflight)
        data = dict(
            request_id="same",
            generation=self.gen,
            preview_id=p["id"],
            goal_id=goal,
            plan_revision=1,
            snapshot_id=p["snapshot_id"],
        )
        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(lambda _: self.d.handle("s", "confirm", data), range(2)))
        self.assertEqual(sum("dispatch" in row for row in outcomes), 1)
        self.assertEqual(outcomes[0]["run_id"], outcomes[1]["run_id"])
        self.assertTrue(self.d.handle("s", "confirm", data, busy=True)["replayed"])
        with self.assertRaises(DecisionError):
            self.d.handle("s", "confirm", {**data, "plan_revision": 2})
        running = self.manager.list("s")[0]
        self.manager.block(running, "缺少材料")
        self.assertEqual(self.d.view("s")["previews"][0]["status"], "blocked")
        self.assertEqual(self.d.view("s")["calibration"]["observed"], 1)

    async def test_stop_and_late_result_are_not_success(self):
        goal = await self.goal()
        self.post("settings", enabled=True, training=False)
        p = self.post("preview", goal_id=goal, plan_revision=1, minutes=6)
        data = dict(preview_id=p["id"], goal_id=goal, plan_revision=1, snapshot_id=p["snapshot_id"])
        run = self.post("confirm", **data)["dispatch"]
        stop = self.post("revoke", **data)
        self.assertEqual(stop["stop_requests"], [run.inflight])
        self.assertFalse(self.d.valid_run("s", run.inflight))
        run.current.audit = {"outcome": "passed", "root": "late", "artifact_digest": "0" * 64}
        self.manager._advance(run, run.current, "late")
        view = self.d.view("s")
        self.assertEqual(view["calibration"]["observed"], 0)
        self.assertEqual(view["previews"][0]["status"], "unobserved")

    async def test_verified_result_and_correction_retract_score(self):
        goal = await self.goal()
        self.post("settings", enabled=True, training=False)
        p = self.post("preview", goal_id=goal, plan_revision=1, minutes=6)
        run = self.post(
            "confirm", preview_id=p["id"], goal_id=goal, plan_revision=1, snapshot_id=p["snapshot_id"]
        )["dispatch"]
        run.current.audit = {"outcome": "passed", "root": "earlier", "artifact_digest": "a" * 64}
        self.manager._advance(run, run.current, "verified")
        item = self.d.view("s")["previews"][0]
        self.assertEqual(item["observed_version"], "a" * 64)
        self.assertEqual(item["status"], "passed")
        self.h.revoke_acceptance("p", "earlier")
        self.assertEqual(self.d.view("s")["calibration"]["observed"], 0)

    async def test_exhausted_model_budget_leaves_local_replay(self):
        goal = await self.manager.change(
            "s",
            dict(
                action="create",
                title="检查",
                budget={"calls": 0},
                steps=[dict(instruction="查看已有导出", acceptance="核对口径")],
            ),
        )
        self.post("settings", enabled=True, training=False)
        args = dict(goal_id=goal.goal_id, plan_revision=1, minutes=20)
        self.assertEqual(self.post("preview", **args)["selected"], "wait")
        self.post("observe", goal_id=goal.goal_id, observation=observed(), study=study())
        self.assertEqual(self.post("preview", **args, allow_replay=True)["selected"], "replay")

    async def test_invalidations(self):
        goal = await self.goal()
        self.post("settings", enabled=True, training=False)
        for action in ("revoke", "changed", "expired"):
            p = self.post("preview", goal_id=goal, plan_revision=1, minutes=6)
            data = dict(preview_id=p["id"], goal_id=goal, plan_revision=1, snapshot_id=p["snapshot_id"])
            if action == "revoke":
                self.post("revoke", **data)
            elif action == "changed":
                self.post("observe", observation=observed())
            else:
                self.now += 901
            with self.assertRaises(DecisionError):
                self.post("confirm", **data)
        self.assertFalse(self.manager.list("s")[0].inflight)

    async def test_training_requires_independent_failures_and_revokes(self):
        from human_agent.contracts import OrganTicket

        self.post("settings", enabled=True, training=True)

        def add(k, version=None):
            report = dict(outcome="failed", checks=[dict(key="mom", status="failed")], lesson=version)
            self.h.settle_acceptance(
                "p", self.gen, OrganTicket(k, "eyes", "verify", session_id="s"), "file", report
            )

        add("one")
        self.assertFalse(self.post("train")["items"])
        add("two")
        add("three")
        self.d.consolidate("2026-12-17")
        self.d.consolidate("2026-12-17")
        view = self.d.view("s")
        self.assertEqual(len(view["nights"]), 1)
        c = view["candidates"][0]
        self.assertEqual(c["status"], "pending")
        self.assertGreater(c["passed"], c["baseline"])
        self.post("approve", candidate_id=c["id"])
        self.assertFalse(self.d.lesson("s", ["tests"]))
        self.assertEqual(self.d.lesson("s", ["mom"])["id"], c["id"])
        add("four", c["id"])
        add("five", c["id"])
        self.assertFalse(self.d.lesson("s", ["mom"]))
        self.assertEqual(self.d.view("s")["candidates"][0]["status"], "disabled")

    async def test_no_training_without_consent(self):
        self.post("settings", enabled=True, training=False)
        with self.assertRaises(DecisionError):
            self.post("train")
        self.d.consolidate("2026-12-17")
        self.assertEqual(self.d.view("s")["nights"], [])

    async def test_controlled_replay_never_dispatches_goal(self):
        goal = await self.goal()
        self.post("settings", enabled=True, training=False)
        self.post("observe", goal_id=goal, observation=observed(), study=study())
        p = self.post("preview", goal_id=goal, plan_revision=1, minutes=20, allow_replay=True)
        self.assertEqual(p["selected"], "replay")
        out = self.post(
            "confirm", goal_id=goal, plan_revision=1, preview_id=p["id"], snapshot_id=p["snapshot_id"]
        )
        self.assertNotIn("dispatch", out)
        self.assertEqual(out["result"]["effects"]["interaction"], 60)
        self.assertFalse(self.manager.list("s")[0].inflight)

    async def test_explicit_corrections_are_bound_to_delivered_task(self):
        from human_agent.contracts import OrganTicket

        self.h.settle_acceptance(
            "p",
            self.gen,
            OrganTicket("root", "eyes", "verify", session_id="s"),
            "file",
            dict(
                root="root",
                outcome="passed",
                checklist="文档引文",
                checks=[dict(key="citation", status="passed")],
            ),
        )
        self.post("correct", root="root", round_id="round", category="citation")
        self.post("correct", root="root", round_id="round", category="citation")
        with self.assertRaises(DecisionError):
            self.post("correct", root="outside", round_id="round", category="citation")
        with self.h.decision_scope("p", "s", self.gen):
            self.assertEqual(len(self.h.decision_events("correction")), 1)
