"""Exercise learning through the same review, HTTP and patrol paths as the workbench."""

import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx

from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.bootstrap import assemble_system
from human_agent.contracts import (
    ActiveTaskItem, ChatTurn, HabitContextItem, LearnedHabitSpec, OrganResult, OrganTicket, ProactiveMode,
    TaskContextPack,
)


class LearningWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.workspace = Path(folder.name)
        self.bundle = assemble_system(self.workspace, port=0)
        self.brain = self.bundle.brain
        self.history = self.bundle.store.open_conversations()
        self.store = self.bundle.store.open_proactive()
        self.store.set_mode(ProactiveMode.ACTIVE)
        for session in ("alpha", "beta"):
            self.history.create_session(session)
        self.bundle.bus.start()
        self.client = httpx.AsyncClient(base_url=await self.bundle.dashboard.start(), trust_env=False)
        self.ticket = OrganTicket("task_a", "organ_search_eyes", "读取备忘录", session_id="alpha",
                                  topic_id="topic_a", request_id="turn_a", expected_result="file")

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.bundle.dashboard.stop()
        await self.brain.stop()
        await self.bundle.bus.stop()
        self.bundle.telemetry.close()
        self.bundle.store.close()

    def deliver(self):
        habit, edges, _ = self.brain._plasticity.encode_new_habit(
            self.bundle.store, LearnedHabitSpec("test_first", "标题", ["备忘录"], "首行必须是蓝杉简讯"),
        )
        pack = TaskContextPack(applied_habits=[HabitContextItem("标题", habit.core_summary, habit_id=habit.neuron_id)])
        receipts = {}
        tools = build_workspace_tools(self.workspace, write_receipts=receipts)
        next(tool for tool in tools if tool.name == "write_workspace_file").invoke(
            {"rel_path": "test.md", "content": "蓝杉简讯\n2026-12-17"},
        )
        ticket = replace(self.ticket, used_edge_ids=[edge.edge_id for edge in edges], context_pack=pack)
        result = OrganResult(ticket.task_id, ticket.organ_id, True, "已写入", artifact_paths=["test.md"],
                             learning_outcome=True, file_readback=receipts["test.md"])
        self.brain._learn_organ_result(ticket, result)
        task = ActiveTaskItem(ticket.task_id, ticket.organ_id, "检索", "已写入", session_id="alpha",
                              request_id="turn_a", status="completed", topic_id=ticket.topic_id)
        self.history.add_turn(ChatTurn("alpha", "turn_a", "整理备忘录", tasks=[task]))
        return habit.neuron_id, ticket, result

    async def test_root_bound_feedback_and_refresh(self):
        hid, _, _ = self.deliver()
        url = "/api/learning?session_id=alpha&request_id=turn_a&task_id=task_a"
        response = await self.client.get(url)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["habits"][0]["last_verdict"], "met")
        body = {"habit_id": hid, "outcome": "corrected"}
        for invalid in (url.replace("alpha", "beta"), url.replace("task_a", "task_b")):
            self.assertEqual((await self.client.post(invalid, json=body)).status_code, 404)
        self.assertEqual((await self.client.post(url, json={**body, "outcome": "unknown"})).status_code, 400)
        self.assertEqual((await self.client.post(url, json=body)).status_code, 200)
        self.assertEqual((await self.client.post(url, json=body)).status_code, 409)
        [entry] = (await self.client.get(url)).json()["habits"]
        self.assertEqual((entry["corrected"], entry["reviewable"]), (1, False))
        self.assertNotIn("artifact_digest", entry)
        self.assertIsNone(self.bundle.store.get_neuron(hid).retired_at)

    async def test_conflicts_detected_without_overwriting_choices_or_executing(self):
        self.brain._reflect_choices("alpha", "topic_a", "turn_a", "数据库采用 SQLite。数据库采用 PostgreSQL。")
        notices = self.store.workspace_observations("alpha", notices=True)
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]["gate"]["reflection_kind"], "decision_conflict")
        self.assertFalse(self.store.workspace_observations("beta", notices=True))
        self.assertFalse(self.brain.proactive_approvals("alpha"))
        self.brain._reflect_choices("alpha", "topic_a", "turn_b", "数据库改用 PostgreSQL。")
        self.brain._reflect_choices("beta", "topic_a", "turn_c", "如果数据库采用 SQLite，采用 PostgreSQL 呢？")
        self.assertFalse(self.store.workspace_observations("beta", notices=True))

    async def test_repeated_failures_need_independent_roots_and_recovery_cancels_deferred(self):
        self.brain.set_focus_dnd_mode(True)
        result = OrganResult("task_a", self.ticket.organ_id, False, "校验失败", exit_code=2)
        self.brain._reflect_result(self.ticket, result, ask=False)
        self.brain._reflect_result(self.ticket, result, ask=False)
        self.assertFalse(self.store.journal())
        self.brain._reflect_result(replace(self.ticket, task_id="t2"), replace(result, task_id="t2"), ask=False)
        self.assertEqual(self.store.journal()[0]["gate"]["reflection_kind"], "recurring_problem")
        self.brain._reflect_result(replace(self.ticket, task_id="t3"),
                                   replace(result, task_id="t3", success=True, exit_code=0, verification_passed=True),
                                   ask=False)
        self.brain.set_focus_dnd_mode(False)
        self.assertFalse(self.store.workspace_observations("alpha", notices=True))

    async def test_pending_material_recovers_across_restart_and_waits_for_patrol(self):
        ask = OrganResult("task_a", self.ticket.organ_id, False, "缺少对照文件", needs_input=True)
        self.brain._reflect_result(self.ticket, ask, ask=True)
        self.assertFalse(self.store.journal())
        self.brain._contexts.clear()
        self.brain.recover_proactive()
        with patch("human_agent.core.supervisor.brain_loop.time.time", return_value=time.time() + 1000):
            await self.bundle.scheduler.collect(self.brain.observations_enabled)
            await self.bundle.bus.drain_until_idle()
        self.assertEqual(self.store.journal()[0]["gate"]["reflection_kind"], "open_goal")

    async def test_three_distinct_verified_runs_suggest_skill_once_without_install(self):
        _, ticket, result = self.deliver()
        for root in ("one", "one", "two"):
            self.brain._reflect_result(replace(ticket, task_id=root), replace(result, task_id=root), ask=False)
        self.assertFalse(self.store.journal())
        self.brain._reflect_result(replace(ticket, task_id="three"), replace(result, task_id="three"), ask=False)
        self.assertEqual(self.store.journal()[0]["gate"]["reflection_kind"], "skill_opportunity")
        self.assertFalse(self.brain.proactive_approvals("alpha"))
        self.assertFalse(self.brain.proactive_tasks())

    async def test_real_dispatch_uses_historical_competitor_before_guard_and_keeps_named_task(self):
        from unittest.mock import AsyncMock
        from human_agent.contracts import ActionType, BrainDecision, EventKind, NeuralEvent, SignalLamp

        manager = self.brain.dynamic_organs
        other = manager.create_manual({
            "topic_key": "frontend_checks", "display_name": "界面质量专员",
            "core_summary": "在隔离环境中核验界面与单元测试结果。",
            "trigger_cues": ["运行前端单测", "界面测试", "前端测试", "组件回归", "组件测试"],
            "capability_profile": "engineering_sandbox", "skill_markdown": "# 核验\n运行已授权的测试，汇报退出码。",
        })
        for oid in ("organ_code_hands", other.organ_id):
            ok = oid == other.organ_id
            for i in range(3):
                task = OrganTicket(f"{oid}_{i}", oid, "运行前端单测", user_request="运行前端单测", expected_result="tests")
                manager.routing.record(task, OrganResult(task.task_id, oid, ok, "测试", exit_code=0 if ok else 1,
                                                        learning_outcome=ok), duration_ms=1200, steps=2)
        for text, expected in (("运行前端单测", other.organ_id), ("请交给代码专员运行前端单测", "organ_code_hands")):
            decision = BrainDecision(ActionType.DISPATCH_ORGAN, "接单", "organ_code_hands", text, expected_result="tests")
            with (patch.object(self.brain._llm, "decide", AsyncMock(return_value=decision)),
                  patch.object(self.brain, "_dispatch_or_hold") as dispatch):
                await self.brain._process_user_message(NeuralEvent(
                    EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test",
                    {"text": text, "session_id": "alpha", "request_id": f"turn_{expected}"},
                ))
                organ, issued = dispatch.call_args.args[:2]
                self.assertEqual(organ.organ_id, expected)
                self.assertEqual(issued.organ_id, expected)
                self.assertEqual(issued.skill_doc_path, organ.skill_doc_path)
                self.assertEqual(issued.routing["organ_id"], expected)
                await self.brain.wait_for_memory_writes()
        for note, shown in (("我先跑一遍前端单测。", "我先跑一遍前端单测。"), ("", "交给界面质量专员处理。"),
                            ("让代码专员先跑一遍。", "交给界面质量专员处理。")):
            decision = BrainDecision(ActionType.DISPATCH_ORGAN, note or "交给代码专员处理。", "organ_code_hands", "运行前端单测",
                                     expected_result="tests", dispatch_note=note)
            with (patch.object(self.brain._llm, "decide", AsyncMock(return_value=decision)),
                  patch.object(self.brain, "_dispatch_or_hold") as dispatch):
                await self.brain._process_user_message(NeuralEvent(
                    EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test",
                    {"text": "运行前端单测", "session_id": "alpha", "request_id": f"note_{note}"},
                ))
                self.assertEqual((dispatch.call_args.args[0].organ_id, dispatch.call_args.args[2]), (other.organ_id, shown))
                await self.brain.wait_for_memory_writes()

    async def test_infrastructure_failure_and_unrelated_workflows_are_neutral(self):
        unavailable = OrganResult("task_a", self.ticket.organ_id, False, "隔离不可用", exit_code=-1,
                                  verification_passed=False)
        self.assertFalse(self.brain.dynamic_organs.routing.record(self.ticket, unavailable))
        for i in range(3):
            command = f"python {i}.py"
            ticket = replace(self.ticket, task_id=str(i), expected_result="command", user_request=command)
            result = OrganResult(str(i), self.ticket.organ_id, True, "完成", learning_outcome=True)
            self.brain._reflect_result(ticket, result, ask=False)
        self.assertFalse(self.store.journal())

    async def test_material_replacement_and_completion_remove_outdated_questions(self):
        question = OrganResult("task_a", self.ticket.organ_id, False, "需要路径", needs_input=True)
        self.brain._reflect_result(self.ticket, question, ask=True)
        second = replace(self.ticket, task_id="b")
        self.brain._reflect_result(second, replace(question, task_id="b"), ask=True)
        state = self.brain._context("alpha").reflections
        self.assertEqual([f.evidence_id for f in state.facts], ["b"])
        self.brain._reflect_result(second, OrganResult("b", second.organ_id, True, "已提供"), ask=False)
        self.assertFalse(state.pending)

    async def test_same_named_workspaces_do_not_share_reviews_routes_or_queued_advice(self):
        self.deliver()
        self.brain.set_focus_dnd_mode(True)
        self.brain._reflect_choices("alpha", "topic_a", "x", "数据库采用 SQLite。数据库采用 MongoDB。")
        self.assertEqual(len(self.store.deferred_notices()), 1)
        self.brain.dynamic_organs.routing.record(self.ticket, OrganResult(
            self.ticket.task_id, self.ticket.organ_id, True, "已写入", artifact_paths=["out.md"], learning_outcome=True,
        ))
        other = self.workspace / "nested" / self.workspace.name
        bundle = assemble_system(other, db_path=self.workspace / "data/brain.db", enable_dashboard=False)
        try:
            bundle.brain.recover_proactive()
            self.assertEqual(bundle.brain.task_experience("task_a"), [])
            self.assertFalse(bundle.brain.dynamic_organs.routing.stats())
            self.assertEqual(len(self.store.deferred_notices()), 1)
            self.assertFalse(bundle.brain._proactive.workspace_observations("alpha"))
        finally:
            await bundle.brain.stop()
            bundle.telemetry.close()
            bundle.store.close()

    async def test_template_reuse_ignores_output_filename_but_rejects_incorrect_content(self):
        from human_agent.contracts import VerifiedFile

        _, ticket, result = self.deliver()
        for index in range(4):
            path = f"weekly/note{index}.md"
            lines = ("标题写错了",) if index == 0 else ("蓝杉简讯",)
            self.brain._reflect_result(
                replace(ticket, task_id=str(index), scope_paths=[f"weekly/in{index}.txt", path]),
                replace(result, task_id=str(index), artifact_paths=[path],
                        file_readback=lambda: VerifiedFile(path, "digest", lines)), ask=False,
            )
            if index < 3:
                self.assertFalse(self.store.journal())
        [notice] = self.store.workspace_observations("alpha", notices=True)
        self.assertEqual(notice["gate"]["evidence_count"], 3)
