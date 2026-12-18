"""Decision lifecycle against a real SQLite journal and grant-backed local files."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from human_agent.adapters.acceptance import AcceptanceVerifier, FileObservationReader
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.core.cognition import DecisionError, Decisions
from human_agent.core.goals import GoalManager


class DevelopmentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = 1700000000
        self.connect()
        self.addCleanup(lambda: self.graph.close())
        self.db.create_session("a")
        self.db.create_session("b")
        self.gen = self.db.session_generation("a")
        self.post(
            "settings", enabled=True, training=True, skills=True, exploration=True
        )
        self.post("development", learning=True, planning=True, team=True, adaptive=True)
        await self.goal()

    def connect(self):
        self.graph = SQLiteGraphStore(self.root / "brain.db")
        self.db = self.graph.open_conversations()
        self.gm = GoalManager(self.db, None, "p")
        self.d = Decisions(
            self.gm,
            reader=FileObservationReader(AcceptanceVerifier(self.root)),
            clock=lambda: self.now,
        )
        self.gm.decisions = self.d

    async def goal(self, **options):
        self.g = await self.gm.change(
            "a",
            dict(
                action="create",
                title="金额审查",
                steps=[
                    dict(
                        instruction="核对 amount 的版本与单位",
                        acceptance="检查金额一致",
                    ),
                    dict(instruction="核查订单件数", acceptance="检查件数"),
                ],
                **options,
            ),
        )
        self.params = dict(goal_id=self.g.goal_id, plan_revision=self.g.revision)

    def post(self, action, **kw):
        return self.d.handle(
            "a", action, {"generation": self.gen, "request_id": uuid4().hex, **kw}
        )

    def view(self):
        return self.d.view("a")["development"]

    def source(self, n, *, learn=True, metric="amount", extra=""):
        path = f"s{n}.csv"
        text = (
            f"O{n},v1,{metric},分,{12000 * n},1,10\n"
            f"O{n},v2,{metric},元,{120 * n},1,10\n" + extra
        )
        (self.root / path).write_text(text)
        grant = self.post(
            "grant_source", **self.params, kind="file", path=path, ttl=2592000
        )
        if learn:
            self.post(
                "allow_source_use",
                grant_id=grant["id"],
                digest=grant["digest"],
                purpose="learning",
            )
        return grant

    def preview(self):
        p = self.post("preview", **self.params, minutes=10)
        self.bind = dict(
            **self.params, preview_id=p["id"], snapshot_id=p["snapshot_id"]
        )
        return p

    async def trained(self):
        for i in range(1, 4):
            if i > 1:
                await self.goal()
            grant = self.source(i)
        self.post("develop_methods")
        (method,) = self.view()["methods"]
        self.assertEqual(method["scores"]["refused"], 10)
        self.assertEqual(method["status"], "shadow")
        await self.goal()
        self.source(4, learn=False)
        self.preview()
        return method, grant

    async def test_trial_is_pinned_and_survives_restart_without_privilege_growth(self):
        method, grant = await self.trained()
        request = dict(
            **self.bind,
            method_version=method["id"],
            purpose="trial",
            valid_days=7,
            max_uses=2,
        )
        with self.assertRaises(DecisionError):
            self.post("propose_method_trial", **{**request, "max_uses": 6})
        item = self.post("propose_method_trial", **request, request_id="first")
        self.assertTrue(
            self.post("propose_method_trial", **request, request_id="first")["replayed"]
        )
        self.assertEqual(item["status"], "pending")
        approval = dict(
            **self.bind, trial_id=item["id"], digest=item["digest"], approved=True
        )
        with self.assertRaises(DecisionError):
            self.post("approve_method_trial", **{**approval, "digest": "bad"})
        self.post("approve_method_trial", **approval)
        with self.assertRaises(DecisionError):
            self.post("approve_method_trial", **approval)
        self.graph.close()
        self.connect()
        p = self.preview()
        self.assertEqual(p["method_check"]["status"], "verified")
        self.assertEqual(self.view()["method_trials"][0]["remaining"], 1)
        self.assertFalse(self.d.view("b").get("development", {}).get("methods"))
        stopped = self.post(
            "revoke_source_use", grant_id=grant["id"], purpose="learning"
        )
        self.assertEqual(stopped["status"], "revoked")
        self.assertEqual(len(self.d.view("a")["facts"]), 8)
        self.assertFalse(self.view()["methods"])
        self.assertNotIn("method_check", self.preview())
        self.post("develop_methods")
        self.assertFalse(self.view()["methods"])

    async def test_double_clock_replacement_and_scope(self):
        grant = self.source(1, learn=False)
        at = self.now
        self.now += 1
        (self.root / "s1.csv").write_text("O1,v2,amount,元,150,1,10\n")
        self.assertEqual(len(self.d.view("a", as_of=at, valid_at=7)["facts"]), 2)
        self.assertFalse(self.d.view("a", valid_at=10)["facts"])
        self.assertEqual(self.d.view("a", valid_at=7)["facts"][0]["value"], 150)
        self.assertEqual(self.view()["world"]["changes"][0]["affected_steps"], [1])
        self.post("revoke_source_use", grant_id=grant["id"], purpose="all")
        self.assertFalse(self.d.view("a", as_of=at, valid_at=7)["facts"])

    async def test_limited_simulation_is_only_forecast(self):
        self.source(2)
        p = self.preview()
        self.assertIsNone(p["forecast"]["first_pass"]["probability"])
        self.assertTrue(p["hierarchy"]["execution"]["step_key"])
        r = self.post("simulate_plan", **self.bind)
        self.assertTrue(r["prediction_only"])
        self.assertLessEqual(len(r["paths"]), 3)
        self.assertFalse(self.gm.list("a")[0].inflight)
        self.assertEqual(len(self.d.view("a")["facts"]), 2)
        (self.root / "s2.csv").write_text("O1,v2,amount,元,150,1,10\n")
        with self.assertRaises(DecisionError):
            self.post("simulate_plan", **self.bind)
        self.post("revoke_source", grant_id=self.d.view("a")["sources"][0]["id"])
        self.assertFalse(self.view()["simulations"])

    async def test_learning_refuses_copies_and_expired_authorization(self):
        self.source(1)
        self.source(2)
        self.source(3)
        self.post("develop_methods")
        self.assertFalse(self.view()["methods"])
        await self.goal()
        self.source(4, extra="O4,v2,amount,元,120,1,10\n")
        self.post("develop_methods")
        self.assertFalse(self.view()["methods"])
        await self.goal()
        grant = self.source(5)
        (self.root / "s5.csv").write_text("O5,v2,amount,元,200,1,10\n")
        self.post("develop_methods")
        self.assertFalse(self.view()["methods"])
        with self.assertRaises(DecisionError):
            self.post(
                "allow_source_use",
                grant_id=grant["id"],
                digest=grant["digest"],
                purpose="learning",
            )

    async def test_curriculum_and_policy_rollback(self):
        await self.trained()
        self.now += 86400
        self.assertTrue(self.d.consolidate("2023-11-15"))
        (lesson,) = self.view()["lessons"]
        self.assertEqual(lesson["evaluated"], 70)
        self.d.consolidate("2023-11-15")
        self.assertEqual(len(self.view()["lessons"]), 1)
        self.post(
            "development", learning=False, planning=False, team=False, adaptive=False
        )
        self.assertFalse(self.view()["methods"])
        self.assertNotIn("hierarchy", self.preview())

    async def test_budget_reserve(self):
        await self.goal(budget={"calls": 1, "tokens": 120, "cents": 20})
        self.source(6)
        p = self.preview()
        self.assertEqual(p["resources"]["optional_calls"], 0)
        self.assertEqual(p["selected"], "wait")
        with self.assertRaises(DecisionError):
            self.post("confirm", **self.bind)

    async def test_stop_and_stale_trial(self):
        method, _ = await self.trained()
        t = self.post(
            "propose_method_trial",
            **self.bind,
            method_version=method["id"],
            purpose="trial",
            valid_days=1,
            max_uses=1,
        )
        self.post("stop_method_trial", trial_id=t["id"])
        with self.assertRaises(DecisionError):
            self.post(
                "approve_method_trial",
                **self.bind,
                trial_id=t["id"],
                digest=t["digest"],
                approved=True,
            )
        self.assertNotIn("method_check", self.preview())

    async def test_automatic_experiment_requires_unique_identity(self):
        from human_agent.adapters.experiments import DockerTrials

        self.d.trials.runner = DockerTrials()
        self.source(7, extra="O7,v2,amount,元,840,1,10\n")
        fact = self.d.view("a")["facts"][0]
        with self.assertRaisesRegex(DecisionError, "无法区分"):
            self.post(
                "propose_trial", **self.params, template="auto", fact_id=fact["id"]
            )

    @unittest.skipUnless(
        __import__("os").getenv("HA_LIVE_DOCKER") == "1", "需要本地 Docker"
    )
    async def test_real_amount_trial(self):
        from human_agent.adapters.experiments import DockerTrials

        self.d.trials.runner = DockerTrials(self.root)
        g = self.source(7, learn=False)
        fact = self.d.view("a")["facts"][0]
        t = self.post(
            "propose_trial", **self.params, template="auto", fact_id=fact["id"]
        )
        self.assertEqual(t["template"], "amount_unit")
        self.assertFalse(t["rounds"])
        run = self.d.submit(
            "a",
            "start_trial",
            dict(
                **self.params,
                generation=self.gen,
                request_id="start",
                trial_id=t["id"],
                snapshot_id=t["snapshot_id"],
            ),
        )
        self.assertEqual(run["status"], "completed", run)
        self.assertEqual(run["cleanup"], "verified")
        self.assertEqual(len(run["rounds"]), 3)
        self.assertEqual(run["result"]["values"], [120, 12000, 240, 24000])
        self.post("revoke_source_use", grant_id=g["id"], purpose="all")
        self.assertEqual(self.d.view("a")["trials"][0]["rounds"], [])

    async def test_conflicting_units_permit_no_dispatch_or_training(self):
        self.source(1)
        (self.root / "other.csv").write_text("O1,v2,amount,分,120,1,10\n")
        self.post(
            "grant_source", **self.params, kind="file", path="other.csv", ttl=80000
        )
        self.assertEqual(self.view()["world"]["conflicts"], 1)
        self.assertEqual(self.preview()["selected"], "wait")
        for n in [2, 3]:
            await self.goal()
            self.source(n)
        self.assertEqual(self.post("develop_methods")["created"], 0)

    async def test_expired_manual_row_invalidates_simulation(self):
        self.post(
            "observe",
            **self.params,
            observation=dict(
                subject="a",
                context="v2",
                metric="amount",
                unit="元",
                source="x",
                line=1,
                start=1,
                end=10,
                ttl=1,
                value=10.0,
            ),
        )
        self.preview()
        self.post("simulate_plan", **self.bind)
        self.now += 2
        self.assertEqual(self.view()["simulations"][0]["status"], "stale")
        with self.assertRaises(DecisionError):
            self.post("simulate_plan", **self.bind)

    async def test_heldout_trial_rejects_reused_source_and_same_business_key(self):
        m, _ = await self.trained()
        for path in ("s1.csv", "same.csv"):
            await self.goal()
            (self.root / "same.csv").write_text(
                "O1,v1,amount,分,900,1,10\nO1,v2,amount,元,9,1,10\n"
            )
            self.post("grant_source", **self.params, kind="file", path=path, ttl=7000)
            self.preview()
            with self.assertRaises(DecisionError):
                self.post(
                    "propose_method_trial",
                    **self.bind,
                    method_version=m["id"],
                    max_uses=1,
                    valid_days=1,
                    purpose="trial",
                )

    async def test_adaptive_alone_prevents_optional_call(self):
        await self.goal(budget={"calls": 1})
        self.source(2)
        self.post(
            "development", learning=True, team=False, planning=True, adaptive=True
        )
        self.assertEqual(self.preview()["roles"], [])
        with self.assertRaises(DecisionError):
            self.post("consult", **self.bind, send_facts=True)
        self.assertFalse(self.d.view("a")["panels"])

    async def test_trial_preserves_mandatory_time(self):
        from unittest.mock import Mock

        self.d.trials.runner = Mock()
        self.d.trials.runner.environment.return_value = {
            "image": "isolated",
            "script_digest": "digest",
        }
        for seconds in (15, 17):
            await self.goal(budget={"seconds": seconds})
            source = self.source(seconds)
            fact = next(
                r for r in self.d.view("a")["facts"] if r["grant_id"] == source["id"]
            )
            if seconds == 15:
                with self.assertRaisesRegex(DecisionError, "时间不足"):
                    self.post(
                        "propose_trial",
                        **self.params,
                        template="auto",
                        fact_id=fact["id"],
                    )
            else:
                t = self.post(
                    "propose_trial", **self.params, template="auto", fact_id=fact["id"]
                )
                queued = self.post(
                    "start_trial",
                    **self.params,
                    trial_id=t["id"],
                    snapshot_id=t["snapshot_id"],
                )
                self.assertEqual(queued["reserved_seconds"], 15)

    async def test_lossy_observation_rejected(self):
        (self.root / "lossy.csv").write_text(
            "O1,v1,amount,分,12000,1,10\nO1,v2,amount,元,120.0000000000000001,1,10"
        )
        with self.assertRaises(DecisionError):
            self.post(
                "grant_source", **self.params, kind="file", path="lossy.csv", ttl=8000
            )

    async def test_failed_retest_disarms_pending_approval(self):
        from datetime import datetime, timedelta
        from unittest.mock import patch

        self.now = int(
            (datetime.now() + timedelta(days=1))
            .replace(hour=23, minute=59, second=30)
            .timestamp()
        )
        m, _ = await self.trained()
        t = self.post(
            "propose_method_trial",
            **self.bind,
            method_version=m["id"],
            max_uses=1,
            valid_days=1,
            purpose="trial",
        )
        self.now += 40
        with patch(
            "human_agent.core.cognition.development.results",
            return_value={"valid": False},
        ):
            self.assertTrue(self.d.consolidate("retest"))
        self.assertTrue(self.d.consolidate("following-night"))
        self.assertEqual([m["status"] for m in self.view()["methods"]], ["paused"])
        self.assertEqual(self.view()["method_trials"][0]["status"], "stopped")
        with self.assertRaises(DecisionError):
            self.post(
                "approve_method_trial",
                **self.bind,
                trial_id=t["id"],
                digest=t["digest"],
                approved=True,
            )


class TransferChain(unittest.IsolatedAsyncioTestCase):
    async def test_cross_domain_rebind_and_withdraw_after_restart(self):
        from scripts.replay78 import seed

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            await seed(root)
            ws = root / "workspace"

            def connect():
                store = SQLiteGraphStore(root / "brain.db")
                from human_agent.adapters.verified_delivery import StagedDelivery
                from human_agent.core.goals import DeliveryReview

                verifier = AcceptanceVerifier(ws, enhanced=True)
                db = store.open_conversations()
                manager = GoalManager(
                    db,
                    None,
                    "p",
                    DeliveryReview(
                        db, "p", verifier, StagedDelivery(ws), repairs_enabled=True
                    ),
                )
                manager.decisions = Decisions(
                    manager, reader=FileObservationReader(verifier)
                )
                return store, manager, manager.decisions

            graph, g, d = connect()
            self.addCleanup(lambda: graph.close())

            def post(action, **kw):
                return d.handle(
                    "a",
                    action,
                    dict(
                        request_id=uuid4().hex,
                        generation=d.db.session_generation("a"),
                        **kw,
                    ),
                )

            post(
                "development", learning=True, planning=True, team=False, adaptive=False
            )
            src = d.view("a")["skill_versions"][0]
            for n in range(1, 5):
                goal = await g.change(
                    "a",
                    dict(
                        action="create",
                        title=f"接口 {n}",
                        steps=[dict(instruction="复查 amount", acceptance="相同")],
                    ),
                )
                params = dict(goal_id=goal.goal_id, plan_revision=goal.revision)
                path = f"api{n}.csv"
                rows = (
                    f"O{n},v1,amount,分,{n}00,1,2\nO{n},v2,amount,元,{n},1,2\n"
                    if n < 4
                    else "O17/P1,v1,amount,分,7000,1,2\nO17/P1,v2,amount,元,70,1,2\n"
                    "O17/P2,v1,amount,分,5000,1,2\nO17/P2,v2,amount,元,50,1,2\n"
                )
                (ws / path).write_text(rows)
                grant = post("grant_source", **params, path=path, kind="file", ttl=1000)
                if n < 4:
                    post(
                        "allow_source_use",
                        grant_id=grant["id"],
                        digest=grant["digest"],
                        purpose="learning",
                    )
            post("develop_methods")
            self.assertEqual(
                post("transfer_method", skill_id=src["id"], metric="amount")["created"],
                1,
            )
            methods = d.view("a")["development"]["methods"]
            self.assertEqual(len(methods), 2)
            m = next(m for m in methods if m["transfer_from"])
            self.assertGreater(m["scores"]["passed"], m["scores"]["local"])
            p = post("preview", **params, minutes=10)
            bind = dict(**params, preview_id=p["id"], snapshot_id=p["snapshot_id"])
            t = post(
                "propose_method_trial",
                **bind,
                method_version=m["id"],
                max_uses=3,
                valid_days=1,
                purpose="trial",
            )
            post(
                "approve_method_trial",
                **bind,
                trial_id=t["id"],
                digest=t["digest"],
                approved=True,
            )
            check = post("preview", **params, minutes=10)["method_check"]
            self.assertEqual((check["identities"], check["status"]), (2, "verified"))
            post(
                "retire_skill",
                skill_id=src["id"],
                scope="session",
                task_type="monthly_sales",
            )
            graph.close()
            graph, g, d = connect()
            self.assertEqual(len(d.view("a")["development"]["methods"]), 1)
            self.assertNotIn("method_check", post("preview", **params, minutes=10))

    def test_three_domains_and_forbidden_packets(self):
        from human_agent.core.cognition.recipes import (
            DOMAINS,
            exam_unit,
            execute,
            remap,
            results,
        )

        with self.assertRaises(ValueError):
            remap({"steps": ["amount", "unique_key"]}, "amount")
        for domain in DOMAINS:
            recipe = remap(
                {"steps": ["parse", "unique_key", "amount", "recheck"]}, domain
            )
            scores = results([exam_unit(recipe, domain, i, 418) for i in range(12)])
            self.assertEqual(
                (scores["retained"], scores["refused"], scores["regressions"]),
                (30, 10, 0),
            )
            self.assertTrue(scores["valid"])
            self.assertIsNone(execute(recipe + [dict(operation="write")], domain, []))


class IntegrityTests(unittest.IsolatedAsyncioTestCase):
    async def test_shared_order_is_one_support(self):
        lab = DevelopmentTests()
        await lab.asyncSetUp()
        self.addCleanup(lab.doCleanups)
        for i in range(3):
            if i:
                await lab.goal()
            path = f"part{i}.csv"
            (lab.root / path).write_text(
                f"O17/P{i},v1,amount,分,7000,1,10\nO17/P{i},v2,amount,元,70,1,10"
            )
            src = lab.post(
                "grant_source", **lab.params, kind="file", path=path, ttl=2000
            )
            lab.post(
                "allow_source_use",
                grant_id=src["id"],
                purpose="learning",
                digest=src["digest"],
            )
        self.assertEqual(lab.post("develop_methods")["created"], 0)

    async def test_replacement_or_switch_stops_before_next_use(self):
        for change in ("replace", "disabled"):
            lab = DevelopmentTests()
            await lab.asyncSetUp()
            self.addCleanup(lab.doCleanups)
            m, _ = await lab.trained()
            t = lab.post(
                "propose_method_trial",
                **lab.bind,
                method_version=m["id"],
                max_uses=3,
                valid_days=1,
                purpose="trial",
            )
            lab.post(
                "approve_method_trial",
                **lab.bind,
                trial_id=t["id"],
                digest=t["digest"],
                approved=True,
            )
            if change == "replace":
                (lab.root / "s4.csv").write_text("O4,v2,amount,元,470,1,10")
            else:
                lab.post(
                    "development",
                    learning=True,
                    team=True,
                    planning=True,
                    adaptive=True,
                    disabled=["skills"],
                )
            self.assertEqual(lab.view()["method_trials"][0]["status"], "stopped")
            self.assertNotIn("method_check", lab.preview())
