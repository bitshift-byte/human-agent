"""Task activity must reach the dashboard before the specialist finishes."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, ToolMessage

from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.bootstrap import assemble_system
from human_agent.contracts import ActionType, BrainDecision, EventKind, NeuralEvent, SignalLamp, SubAgentRunOutput


class ScriptedSpecialist(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class TestTaskActivity(unittest.IsolatedAsyncioTestCase):
    async def test_progress_and_missing_material_survive_on_the_task_board(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            bundle = assemble_system(Path(temp), port=0)
            entered = asyncio.Event()
            finish = asyncio.Event()
            events = []
            bundle.bus.tap(events.append)
            bundle.bus.start()
            with (
                patch.object(bundle.brain._llm, "decide", return_value=BrainDecision(
                    ActionType.DISPATCH_ORGAN, "我请检索专员看看。",
                    target_organ="organ_search_eyes", organ_instruction="查找采购合同。",
                )),
                patch.object(LangGraphSubAgentRuntime, "run_task", autospec=True) as run,
            ):
                async def work(runtime, *, task_id, organ_id, **kwargs):
                    runtime._on_progress(task_id, organ_id, "正在搜索文件")
                    entered.set()
                    await finish.wait()
                    return SubAgentRunOutput(False, "请贴出合同的违约条款。", needs_input=True)

                run.side_effect = work
                try:
                    await bundle.bus.publish(NeuralEvent(
                        EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test",
                        {"text": "查一下采购合同", "request_id": "message-1"},
                    ))
                    await asyncio.wait_for(entered.wait(), 2)
                    [active] = bundle.dashboard.build_full_state()["status"]["active_tasks"]
                    self.assertEqual(active["one_line_status"], "正在搜索文件")
                    self.assertEqual(active["request"], "查一下采购合同")
                    self.assertEqual(active["status"], "running")
                    self.assertTrue(any(event.kind == EventKind.ORGAN_PROGRESS for event in events))
                    self.assertTrue(any(event.payload.get("reply_to") == "message-1" for event in events))

                    done = asyncio.Event()
                    bundle.bus.tap(lambda event: done.set() if event.kind == EventKind.ORGAN_RESULT else None)
                    finish.set()
                    await asyncio.wait_for(done.wait(), 2)
                    await bundle.bus.drain_until_idle()
                    state = bundle.dashboard.build_full_state()["status"]
                    self.assertFalse(state["active_tasks"])
                    [recent] = state["recent_tasks"]
                    self.assertEqual(recent["task_id"], active["task_id"])
                    self.assertEqual(recent["status"], "needs_input")
                    self.assertIn("正在搜索文件", recent["activity"])
                    replies = [event.payload["text"] for event in events if event.kind == EventKind.BRAIN_REPLY]
                    self.assertEqual(replies[-1], "请贴出合同的违约条款。")
                finally:
                    finish.set()
                    await bundle.dashboard.stop()
                    bundle.telemetry.close()
                    await bundle.bus.stop()
                    await bundle.brain.stop()
                    bundle.store.close()

    async def test_snapshot_and_origin_through_dashboard_http(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            bundle = assemble_system(Path(temp), port=0)
            url = await bundle.dashboard.start()
            try:
                async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=3) as client:
                    home = await client.get("/")
                    self.assertIn("专员任务", home.text)
                    self.assertIn("text/html", home.headers["content-type"])
                    async with client.stream("GET", "/api/events") as response:
                        lines = response.aiter_lines()
                        self.assertEqual(await anext(lines), "event: snapshot")
                        snapshot = json.loads((await anext(lines)).removeprefix("data: "))
                        self.assertEqual(snapshot["status"]["active_tasks"], [])
                        self.assertEqual(snapshot["conversation"], [])
                    response = await client.post("/api/approve", json={"task_id": "any", "approved": False})
                    self.assertEqual(response.status_code, 409)
                    response = await client.post(
                        "/api/approve", headers={"Origin": "http://example.test"},
                        json={"task_id": "any", "approved": False},
                    )
                    self.assertEqual(response.status_code, 403)
            finally:
                await bundle.dashboard.stop()
                bundle.telemetry.close()
                bundle.store.close()

    async def test_model_can_request_specific_missing_input_without_claiming_success(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            runtime = LangGraphSubAgentRuntime(Path(temp), api_key="test")
            final_messages = [
                ToolMessage("请提供采购合同原文。", tool_call_id="missing", name="request_missing_input"),
                AIMessage("已完成合同分析。"),
            ]
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.create_agent") as graph:
                graph.return_value.ainvoke = AsyncMock(return_value={"messages": final_messages})
                output = await runtime.run_task(
                    task_id="test-task", organ_id="organ_search_eyes",
                    system_skill_md="", instruction="查找合同。",
                )
            self.assertFalse(output.success)
            self.assertTrue(output.needs_input)
            self.assertEqual(output.one_line_summary, "请提供采购合同原文。")

    async def test_source_required_cannot_turn_a_failed_read_into_a_report(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            activity = []
            runtime = LangGraphSubAgentRuntime(
                workspace, api_key="test", on_progress=lambda _, __, text: activity.append(text),
            )
            model = ScriptedSpecialist(responses=[
                AIMessage("", tool_calls=[
                    {"id": "read", "name": "read_file_slice", "args": {"rel_path": "采购合同.md"}},
                    {"id": "write", "name": "write_workspace_file",
                     "args": {"rel_path": "报告.md", "content": "检查完成"}},
                ]),
                AIMessage("已完成合同分析并写入报告。"),
            ])
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                result = await runtime.run_task(
                    task_id="test-task", organ_id="organ_search_eyes", system_skill_md="",
                    instruction="检查采购合同", source_needed="采购合同原文",
                )
            self.assertIn("正在读取文件 · 采购合同.md", activity)
            self.assertTrue(result.needs_input)
            self.assertFalse(result.success)
            self.assertIn("我没读到采购合同原文", result.one_line_summary)
            self.assertFalse((workspace / "报告.md").exists())

    async def test_only_a_confirmed_excerpt_allows_a_source_dependent_report(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            workspace = Path(temp)
            source = "本周完成了代码组织调整和回归验证"
            (workspace / "工作记录.md").write_text(source, encoding="utf-8")
            runtime = LangGraphSubAgentRuntime(workspace, api_key="test")
            for excerpt in ("这句话没有出现在材料中", "共 1 行，当前显示 1~1 行", source):
                with self.subTest(excerpt=excerpt):
                    model = ScriptedSpecialist(responses=[
                        AIMessage("", tool_calls=[
                            {"id": "read", "name": "read_file_slice", "args": {"rel_path": "工作记录.md"}},
                        ]),
                        AIMessage("", tool_calls=[
                            {"id": "confirm", "name": "confirm_task_source",
                             "args": {"source": "工作记录.md", "excerpt": excerpt}},
                        ]),
                        AIMessage("", tool_calls=[
                            {"id": "write", "name": "write_workspace_file",
                             "args": {"rel_path": "/周报.md", "content": source}},
                        ]),
                        AIMessage("周报已保存。"),
                    ])
                    with patch(
                        "human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI",
                        return_value=model,
                    ):
                        result = await runtime.run_task(
                            task_id="weekly", organ_id="organ_search_eyes", system_skill_md="",
                            instruction="根据工作记录整理周报", source_needed="工作记录",
                            expected_result="file",
                        )
                    self.assertEqual(result.success, excerpt == source)
                    self.assertEqual((workspace / "周报.md").exists(), excerpt == source)
                    self.assertEqual(result.artifact_paths, ["周报.md"] if excerpt == source else [])
