"""Trial safety and advisory ranking through the same Decisions entrypoint as the UI."""

import os
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from human_agent.adapters.acceptance import AcceptanceVerifier, FileObservationReader
from human_agent.adapters.experiments import DockerTrials
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.core.cognition import DecisionError, Decisions
from human_agent.core.goals import GoalManager


class Runner:
    def __init__(self):
        self.calls = self.cleaned = 0
        self.clean = True
        self.ready = Event()
        self.release = Event()
        self.release.set()
        self.rows = [
            {
                "round": n,
                "order": [2, 3, 1, 0] if n == 2 else [0, 1, 3, 2],
                "values": [100, 6470, 200, 12892],
                "failures": 0,
                "checks": 600,
                "control": 32,
            }
            for n in range(1, 4)
        ]

    def environment(self):
        return {"image": "image", "script_digest": "script"}

    def run(self, trial, inputs, authorized):
        if not authorized():
            return {"rounds": []}
        self.calls += 1
        self.ready.set()
        self.release.wait(10)
        return {"rounds": deepcopy(self.rows)}

    def cleanup(self, trial):
        self.cleaned += 1
        return self.clean


class Workspaces(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name)
        self.report = self.path / "report.txt"
        store = SQLiteGraphStore(self.path / "brain.db")
        self.addCleanup(store.close)
        self.db = store.open_conversations()
        self.db.create_session("s")
        self.db.create_session("other")
        self.generation = self.db.session_generation("s")
        self.manager = GoalManager(self.db, None, "p")
        self.now = 1200
        self.runner = Runner()
        self.service = Decisions(
            self.manager,
            clock=lambda: self.now,
            trial_runner=self.runner,
            reader=FileObservationReader(AcceptanceVerifier(self.path)),
        )
        self.post("settings", enabled=True, training=False)
        self.goal = await self.create_goal()

    async def create_goal(self, **kwargs):
        return await self.manager.change(
            "s",
            dict(
                action="create",
                title="订单时延与月报",
                steps=[{"instruction": "核对导出记录", "acceptance": "核对口径"}],
                **kwargs,
            ),
        )

    def post(self, action, **fields):
        return self.service.submit(
            "s",
            action,
            dict(
                generation=self.generation,
                request_id=fields.pop("request_id", uuid4().hex),
                **fields,
            ),
        )

    def target(self):
        return {"goal_id": self.goal.goal_id, "plan_revision": self.goal.revision}

    def observe(self, **study):
        return self.post(
            "observe",
            goal_id=self.goal.goal_id,
            observation={
                "subject": "orders",
                "context": "east",
                "metric": "P95",
                "unit": "ms",
                "value": 460,
                "source": "trace",
                "line": 12,
                "start": 1,
                "end": 2,
                "ttl": 1800,
            },
            study={
                "versions": ["A", "B"],
                "loads": [100, 200],
                "matched": True,
                "controlled": True,
                "samples": [[179, 180, 181], [330, 331, 329], [249, 250, 251], [459, 460, 461]],
                **study,
            },
        )

    def proposal(self, fact=None, template="factorial"):
        t = self.post(
            "propose_trial", template=template, fact_id=(fact or self.observe())["id"], **self.target()
        )
        return dict(trial_id=t["id"], snapshot_id=t["snapshot_id"], **self.target())

    def monthly(self):
        self.report.write_text(
            "华东本月销售额120万元，上月100万元，上年同月80万元。\n华南本月销售额100万元。"
        )
        grant = self.post("grant_source", **self.target(), kind="file", path="report.txt", ttl=600)
        fact = next(f for f in self.service.view("s")["facts"] if f.get("grant_id") == grant["id"])
        return self.proposal(fact, "report_order"), grant["id"]


class Lifecycle(Workspaces):
    async def test_expired_material_removes_derived_values_and_independent_proposal_survives(self):
        fact = self.observe()
        first = self.proposal(fact)
        self.monthly()
        result = self.post("start_trial", **first)
        self.assertEqual(result["status"], "completed")
        self.now += 1801
        history = next(t for t in self.service.view("s")["trials"] if t["id"] == first["trial_id"])
        self.assertEqual(history["status"], "stale")
        self.assertNotIn("result", history)
        self.assertNotIn("output_digest", history)
        self.assertFalse(history["rounds"])

    async def test_workspace_binary_is_not_an_engine(self):
        with patch("shutil.which", return_value=str(self.path / "docker")), patch("subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "Docker"):
                DockerTrials(self.path).environment()
            run.assert_not_called()

    async def test_goal_budget_changed_between_queue_and_execution(self):
        args = self.proposal()
        self.service.handle(
            "s", "start_trial", dict(generation=self.generation, request_id=uuid4().hex, **args)
        )
        await self.manager.change(
            "s",
            {
                "action": "budget",
                "goal_id": self.goal.goal_id,
                "revision": self.goal.revision,
                "budget": {"seconds": 1},
            },
        )
        self.service.recover()
        trial = self.service.view("s")["trials"][0]
        self.assertEqual((trial["status"], trial["reserved_seconds"]), ("stale", 0))
        self.assertEqual(self.runner.calls, 0)

    async def test_bad_round_count_and_execution_errors_keep_unknown(self):
        self.runner.rows.pop()
        result = self.post("start_trial", **self.proposal())
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("result", result)
        self.assertEqual(len(result["rounds"]), 2)
        self.goal = await self.create_goal()
        self.runner.rows[0]["failures"] = 1
        result = self.post("start_trial", **self.proposal())
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("result", result)
        self.assertIn("失败", result["summary"])

    async def test_receipt_replay_two_callers_one_container(self):
        args = dict(self.proposal(), request_id="same")
        self.assertEqual(0, self.runner.calls)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _: self.post("start_trial", **args), range(2)))
        result = self.post("start_trial", **args)
        self.assertEqual((self.runner.calls, self.runner.cleaned), (1, 1))
        self.assertEqual(result["result"]["recalculation"]["effects"]["interaction"], 60)
        self.assertEqual(result["result"]["level"], "isolated")
        self.assertFalse(self.manager.list("s")[0].inflight)
        self.assertEqual(self.service.view("other")["trials"], [])
        with self.assertRaises(DecisionError):
            self.post("start_trial", **{**args, "snapshot_id": "x"})

    async def test_stale_budget_expiration_and_untrusted_fields(self):
        self.goal = await self.create_goal(budget={"seconds": 14})
        with self.assertRaisesRegex(DecisionError, "剩余时间"):
            self.proposal()
        self.goal = await self.create_goal()
        args = self.proposal()
        with self.assertRaises(DecisionError):
            self.post("start_trial", **args, command="not permitted")
        self.now += 901
        with self.assertRaises(DecisionError):
            self.post("start_trial", **args)
        self.assertEqual(self.service.view("s")["trials"][0]["status"], "expired")
        self.assertEqual(self.runner.calls, 0)

    async def test_missing_control_and_unavailable_docker(self):
        fact = self.observe(control_drift=True)
        with self.assertRaisesRegex(DecisionError, "无漂移"):
            self.proposal(fact)
        self.goal = await self.create_goal()
        self.service.trials.runner = None
        with self.assertRaisesRegex(DecisionError, "Docker"):
            self.proposal()
        self.assertFalse(self.service.view("s")["trials"])

    async def test_stop_preserves_rounds_and_requires_new_approval(self):
        self.runner.rows[1]["control"] = 40
        args = self.proposal()
        result = self.post("start_trial", **args)
        self.assertEqual((result["status"], len(result["rounds"])), ("failed", 2))
        self.assertIn("漂移", result["summary"])
        self.assertNotIn("result", result)
        self.assertEqual(result["cleanup"], "verified")
        with self.assertRaises(DecisionError):
            self.post("start_trial", **args)

    async def test_lost_cleanup_holds_budget_and_retry_cannot_reexecute(self):
        self.runner.clean = False
        args = self.proposal()
        result = self.post("start_trial", **args)
        self.assertEqual((result["status"], result["reserved_seconds"]), ("cleanup_pending", 15))
        self.assertNotIn("result", result)
        self.runner.clean = True
        cancelled = self.post("cancel_trial", **args)
        self.assertEqual((cancelled["status"], cancelled["cleanup"]), ("cancelled", "verified"))
        self.assertEqual(self.runner.calls, 1)
        self.assertEqual(cancelled["reserved_seconds"], 0)

    async def test_concurrent_cancel_and_late_response(self):
        self.runner.release.clear()
        fact = self.observe()
        args = self.proposal(fact)
        other = self.proposal(fact)
        with ThreadPoolExecutor() as pool:
            future = pool.submit(self.post, "start_trial", **args)
            try:
                self.assertTrue(self.runner.ready.wait(3))
                with self.assertRaises(DecisionError):
                    self.post("start_trial", **other)
                self.assertEqual(self.post("cancel_trial", **args)["cleanup"], "verified")
            finally:
                self.runner.release.set()
            self.assertEqual(future.result()["status"], "cancelled")
        self.assertEqual(self.runner.calls, 1)

    async def test_forget_while_running_removes_output(self):
        self.runner.release.clear()
        fact = self.observe()
        args = self.proposal(fact)
        with ThreadPoolExecutor() as pool:
            future = pool.submit(self.post, "start_trial", **args)
            try:
                self.assertTrue(self.runner.ready.wait(3))
                self.post("forget", fact_id=fact["id"])
            finally:
                self.runner.release.set()
            result = future.result()
        self.assertNotIn("result", result)
        self.assertEqual(result["rounds"], [])
        self.assertEqual(result["cleanup"], "verified")

    async def test_recover_claims_pending_once_and_only_cleans_unknown(self):
        for interrupted in (False, True):
            self.goal = await self.create_goal()
            args = self.proposal()
            self.service.handle(
                "s", "start_trial", dict(generation=self.generation, request_id=uuid4().hex, **args)
            )
            if interrupted:
                with self.db.decision_scope("p", "s", self.generation):
                    t = self.db.decision_event("trial", args["trial_id"])
                    t.update(status="running", started_at=self.now)
                    self.db.put_decision("trial", t["id"], t)
            self.service.recover()
            self.service.recover()
            self.assertEqual(self.runner.calls, 1)
            self.assertEqual(
                self.service.view("s")["trials"][0]["status"], "cancelled" if interrupted else "completed"
            )
        self.assertEqual(self.runner.cleaned, 2)

    async def test_replacement_and_withdrawal_block_old_page(self):
        args, grant_id = self.monthly()
        self.report.write_text(self.report.read_text().replace("120", "125"))
        with self.assertRaises(DecisionError):
            self.post("start_trial", **args)
        f = next(f for f in self.service.view("s")["facts"] if f["state"] == "active")
        args = self.proposal(f, "report_order")
        self.post("revoke_source", grant_id=grant_id)
        with self.assertRaises(DecisionError):
            self.post("start_trial", **args)
        self.assertEqual(self.runner.calls, 0)
        self.assertEqual(self.service.view("s")["trials"][0]["status"], "stale")


class Branches(Workspaces):
    def preview(self, minutes, **fields):
        return self.post("preview", **self.target(), minutes=minutes, allow_replay=True, **fields)["branches"]

    async def test_shadow_ranking_two_steps_and_new_factor(self):
        self.observe()
        short = self.preview(6)
        self.assertEqual(short["selected"], "inspect")
        long = self.preview(
            20,
            hypotheses=[
                {
                    "cause": "跨机房调用",
                    "metric": "P95",
                    "control": "固定调用量",
                    "probe": "检查网络段耗时",
                    "refute": "同机房调用仍有延迟",
                    "alternative": "队列拥塞",
                    "requires": ["P95", "网络段"],
                }
            ],
        )
        self.assertEqual(long["selected"], "replay")
        self.assertEqual(long["hypotheses"][0]["missing"], ["网络段"])
        self.assertEqual(long["hypotheses"][-1]["missing"], ["请求大小", "路由"])
        inspected = next(o for o in long["options"] if o["key"] == "inspect")
        self.assertEqual(inspected["forecast"]["matched"], "wait")
        self.assertEqual(inspected["forecast"]["remaining_seconds"], 900)
        self.assertTrue(long["shadow"])
        self.assertFalse(self.manager.list("s")[0].inflight)

    async def test_trial_option_removed_after_change_independent_evidence_retained(self):
        independent = self.observe()
        args, _ = self.monthly()
        before = self.preview(3)
        self.assertEqual(before["selected"], "report_order")
        self.assertEqual(before["options"][0]["trial_id"], args["trial_id"])
        self.report.write_text(self.report.read_text().replace("120", "110"))
        after = self.preview(3)
        self.assertIn("fact:" + independent["id"], after["retained"])
        self.assertGreater(len(after["invalidated"]), 0)
        self.assertEqual(after["selected"], "wait")
        self.assertEqual(self.runner.calls, 0)

    async def test_pause_same_gap_and_retry(self):
        self.assertFalse(self.preview(0)["paused"])
        self.assertTrue(self.preview(0)["paused"])
        self.assertFalse(self.preview(0, retry=True)["paused"])


@unittest.skipUnless(os.getenv("HA_LIVE_DOCKER") == "1", "需要本地 Docker")
class LiveDocker(Workspaces):
    async def test_isolated_report_order_and_queries(self):
        self.service.trials.runner = DockerTrials()
        for template in ("report_order", "factorial"):
            if template == "report_order":
                args, grant_id = self.monthly()
                original = self.report.read_bytes()
            else:
                args = self.proposal()
            result = self.post("start_trial", **args)
            self.assertEqual(result["status"], "completed", result["summary"])
            self.assertEqual(result["cleanup"], "verified")
            self.assertEqual(len(result["rounds"]), 3)
            self.assertTrue(result["image"].startswith("sha256:"))
            if template == "report_order":
                self.assertEqual(original, self.report.read_bytes())
                self.assertEqual(result["result"]["values"], [0, 0, 2, 0])
                self.post("revoke_source", grant_id=grant_id)
                self.assertNotIn("result", self.service.view("s")["trials"][0])
            else:
                self.assertEqual(result["result"]["recalculation"]["effects"]["interaction"], 60)
                self.assertEqual(result["result"]["values"], [100, 6470, 200, 12892])

    async def test_cancel_running_docker_waiting_for_stdin(self):
        self.service.trials.runner = DockerTrials()
        args = self.proposal()
        original = subprocess.run
        ready = Event()
        released = Event()
        name = "human-agent-trial-" + args["trial_id"]

        def pause_stdin(command, **kwargs):
            if command[1:4] != ["start", "--attach", "--interactive"]:
                return original(command, **kwargs)
            # The real process blocks reading stdin. Stop it after Docker confirms it is running.
            with subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
            ) as p:
                for _ in range(25):
                    if (
                        original(
                            ["docker", "inspect", "-f", "{{.State.Running}}", name], capture_output=True
                        ).stdout.strip()
                        == b"true"
                    ):
                        ready.set()
                        break
                    time.sleep(0.1)
                released.wait(10)
                stdout, stderr = p.communicate(timeout=5)
                return subprocess.CompletedProcess(command, p.returncode, stdout, stderr)

        with patch("subprocess.run", pause_stdin), ThreadPoolExecutor() as pool:
            future = pool.submit(self.post, "start_trial", **args)
            try:
                self.assertTrue(ready.wait(12))
                reply = self.post("cancel_trial", **args)
                self.assertEqual((reply["status"], reply["cleanup"]), ("cancelled", "verified"))
                check = original(["docker", "container", "inspect", name], capture_output=True)
                self.assertNotEqual(check.returncode, 0)
                self.assertIn(b"no such", check.stderr.lower())
            finally:
                released.set()
            self.assertEqual(future.result()["status"], "cancelled")


@unittest.skipUnless(os.getenv("HA_TRIAL_MATRIX") == "1", "需要本地 Docker 与生成样本验证开关")
class GeneratedMatrix(Workspaces):
    async def test_generated_inputs_local_engine(self):
        """Engineering evidence only. Generated fixtures are not an independent release corpus."""
        import hashlib
        import json

        self.service.trials.runner = runner = DockerTrials()
        reports = ["\n".join(f"地区{i}本月销售额{100 + i % 2}万元。" for i in range(n)) for n in range(2, 12)]
        loads = [[100 + i, 200 + i] for i in range(10)]
        missing = [
            {"matched": False},
            {"controlled": False},
            {"control_drift": True},
            {"failure_rate_exceeded": True},
            {"loads": [0, 10]},
            {"loads": [1, 10001]},
            {"loads": [1.5, 3]},
            {"loads": [1, 3.25]},
            {"samples": [[1], [1, 2, 3], [1, 2, 3], [1, 2, 3]]},
            {"samples": [[1, 2], [1, 2], [1, 2], [1, 2]]},
        ]
        batch = json.dumps([reports, loads, missing], sort_keys=True)
        evidence = {
            "purpose": "Generated local engineering checks. No production data, external traffic, or independent grading.",
            "fixture_sha256": hashlib.sha256(batch.encode()).hexdigest(),
            "environment": runner.environment(),
            "completed": [],
            "blocked": [],
            "interruptions": [],
        }
        for i in range(20):
            self.goal = await self.create_goal()
            if i < 10:
                fact = self.observe(loads=loads[i])
                args = self.proposal(fact)
            else:
                self.report.write_text(reports[i - 10])
                grant = self.post("grant_source", **self.target(), kind="file", path="report.txt", ttl=600)
                fact = next(f for f in self.service.view("s")["facts"] if f.get("grant_id") == grant["id"])
                args = self.proposal(fact, "report_order")
            result = self.post("start_trial", **args)
            self.assertEqual(result["status"], "completed", result["summary"])
            self.assertEqual(result["cleanup"], "verified")
            self.assertEqual(len(result["rounds"]), 3)
            self.assertEqual(result["environment"], evidence["environment"])
            if i < 10:
                effects = result["result"]["recalculation"]["effects"]
                self.assertEqual(effects, {"version": [150, 210], "load": [70, 130], "interaction": 60})
                a, b, c, d = result["result"]["values"]
                self.assertEqual([a, c], loads[i])
                self.assertGreater(b, a)
                self.assertGreater(d, c)
            else:
                n = len(reports[i - 10].splitlines())
                self.assertEqual(result["result"]["values"], [0, 0, n - n % 2, 0])
                self.assertEqual(self.report.read_text(), reports[i - 10])
                self.post("revoke_source", grant_id=grant["id"])
                withdrawn = self.service.view("s")["trials"][0]
                self.assertFalse(withdrawn["rounds"])
                self.assertNotIn("result", withdrawn)
            keep = (
                "id",
                "template",
                "snapshot_id",
                "input_digest",
                "output_digest",
                "status",
                "rounds",
                "elapsed_seconds",
                "cleanup",
                "summary",
            )
            evidence["completed"].append({key: result[key] for key in keep})

        with patch.object(runner, "environment", wraps=runner.environment) as engine:
            for problem in missing:
                self.goal = await self.create_goal()
                fact = self.observe(**problem)
                with self.assertRaises(DecisionError) as rejection:
                    self.proposal(fact)
                evidence["blocked"].append({"case": problem, "reason": str(rejection.exception)})
            engine.assert_not_called()

        self.goal = await self.create_goal()
        independent = self.observe()
        pending, grant_id = self.monthly()
        self.assertEqual(self.post("cancel_trial", **pending)["cleanup"], "none")
        for n in range(20):
            old = self.post("preview", **self.target(), minutes=6, allow_replay=True)
            dependent = [
                f["id"]
                for f in self.service.view("s")["facts"]
                if f.get("grant_id") == grant_id and f["state"] == "active"
            ]
            self.assertTrue(dependent)
            self.report.write_text(f"华东本月销售额{n + 130}万元。\n华南本月销售额100万元。")
            with self.assertRaises(DecisionError):
                self.post("confirm", **self.target(), preview_id=old["id"], snapshot_id=old["snapshot_id"])
            new = self.post("preview", **self.target(), minutes=20, allow_replay=True)
            branches = new["branches"]
            self.assertEqual(old["branches"]["selected"], "inspect")
            self.assertEqual(branches["selected"], "replay")
            self.assertIn("fact:" + independent["id"], branches["retained"])
            self.assertTrue(all("fact:" + k in branches["invalidated"] for k in dependent))
            self.assertFalse(
                next(g for g in self.manager.list("s") if g.goal_id == self.goal.goal_id).inflight
            )
            evidence["interruptions"].append(
                {
                    "step": n + 1,
                    "before": old["snapshot_id"],
                    "after": new["snapshot_id"],
                    "old_approval_blocked": True,
                    "reused_independent_fact": True,
                    "invalidated_facts": len(dependent),
                    "shadow_choice": branches["selected"],
                }
            )
        if path := os.getenv("HA_TRIAL_MATRIX_REPORT"):
            Path(path).write_text(json.dumps(evidence, indent=2, ensure_ascii=False))
