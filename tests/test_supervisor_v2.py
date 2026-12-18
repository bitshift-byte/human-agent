from __future__ import annotations

import asyncio
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from openai.types.chat import ChatCompletion

from human_agent.adapters.llm.openai_compat import OpenAICompatClient
from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime
from human_agent.bootstrap import assemble_system
from human_agent.contracts import (
    ActivatedNode, ActionType, AppraisalDecision, AppraisalLevel, BrainDecision, EventKind, NeuralEvent, Neuron, NeuronType,
    OrganResult, ProactiveMode, SignalLamp, TopicRouteDecision, TopicSummary,
)
from human_agent.core.supervisor import DesktopBuilder
from human_agent.core.spinal_guard import DefaultSpinalPolicy, SpinalGuard


class SpecialistModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


class SupervisorV2Tests(unittest.IsolatedAsyncioTestCase):
    def test_topic_switch_and_missing_input_keep_only_the_relevant_history(self):
        desk = DesktopBuilder()
        weekly = ActivatedNode(Neuron("weekly", NeuronType.CONCEPT, "周报", ["周报"], "周报"), 1.0)
        original = desk.build("看一下这周的周报", [], [weekly], {})
        desk.append_turn("user", original.current_input)
        self.assertEqual(desk.build("火星的土壤为什么是红色？", [], [], {}).recent_turns, [])
        branch = desk.build("换个话题，化学实验周报怎么写？", [], [weekly], {})
        self.assertEqual(branch.recent_turns, [])
        desk.append_turn("assistant", "请给我工作记录的路径。")
        desk.note_missing_input(branch.topic_id)
        followup = desk.build("在 archive/notes.md", [], [], {})
        self.assertEqual(followup.topic_id, branch.topic_id)
        self.assertEqual(followup.recent_turns[0]["content"], "请给我工作记录的路径。")

    async def test_red_notice_does_not_wait_for_chat_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = assemble_system(Path(tmp), enable_dashboard=False)
            bundle.store.open_proactive().set_mode(ProactiveMode.ACTIVE)
            waiting, release, red_reply = asyncio.Event(), asyncio.Event(), asyncio.Event()

            async def decide(_):
                waiting.set()
                await release.wait()
                return BrainDecision(ActionType.REPLY_NOW, "对话完成。")

            bundle.bus.tap(lambda event: red_reply.set()
                           if event.kind == EventKind.BRAIN_REPLY and event.lamp == SignalLamp.RED else None)
            bundle.bus.start()
            try:
                with (
                    patch.object(bundle.brain._llm, "decide", side_effect=decide),
                    patch.object(bundle.brain._llm, "appraise_observation", AsyncMock(return_value=AppraisalDecision(
                        AppraisalLevel.PROPOSE_RED, True, .95, .95, "确认异常", "接口暂时不可用。",
                    ))),
                ):
                    await bundle.bus.publish(NeuralEvent(
                        EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "你好"},
                    ))
                    await asyncio.wait_for(waiting.wait(), 1)
                    bundle.scheduler.trigger_webhook_alarm("测试告警", "需要处理")
                    await asyncio.wait_for(red_reply.wait(), .5)
                    release.set()
                    await bundle.bus.drain_until_idle()
            finally:
                release.set()
                await bundle.bus.stop()
                await bundle.brain.stop()
                bundle.telemetry.close()
                bundle.store.close()

    async def test_listing_a_directory_cannot_pass_a_test_execution_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = SpecialistModel(responses=[
                AIMessage("", tool_calls=[
                    {"id": "1", "name": "list_workspace_dir", "args": {"rel_path": "."}},
                ]),
                AIMessage("测试已全部通过。"),
            ])
            runtime = LangGraphSubAgentRuntime(Path(tmp), api_key="test")
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                result = await runtime.run_task(
                    task_id="evidence", organ_id="organ_code_hands", system_skill_md="",
                    instruction="运行项目单元测试。", toolset_kind="engineering", expected_result="tests",
                )
            self.assertFalse(result.success)
            self.assertNotIn("测试已全部通过", result.one_line_summary)
            self.assertIsNone(result.learning_outcome)

    async def test_normal_completion_waits_for_the_current_reply(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = assemble_system(Path(tmp), enable_dashboard=False)
            answering, release, result_processed = asyncio.Event(), asyncio.Event(), asyncio.Event()
            replies = []

            async def decide(_):
                answering.set()
                await release.wait()
                return BrainDecision(ActionType.REPLY_NOW, "本轮回复")

            async def confirm_processed(_):
                result_processed.set()

            bundle.bus.subscribe(EventKind.ORGAN_RESULT, confirm_processed)
            bundle.bus.tap(lambda event: replies.append(event.payload["text"]) if event.kind == EventKind.BRAIN_REPLY else None)
            bundle.bus.start()
            try:
                with patch.object(bundle.brain._llm, "decide", side_effect=decide):
                    await bundle.bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "你好"}))
                    await asyncio.wait_for(answering.wait(), 1)
                    await bundle.bus.publish(NeuralEvent(
                        EventKind.ORGAN_RESULT, SignalLamp.YELLOW, "test",
                        {"result": OrganResult("pending", "code", True, "任务已完成")},
                    ))
                    await asyncio.wait_for(result_processed.wait(), 1)
                    self.assertEqual(replies, [])
                    release.set()
                    await bundle.bus.drain_until_idle()
                    self.assertEqual(replies, ["本轮回复", "任务已完成"])
            finally:
                release.set()
                await bundle.bus.stop()
                await bundle.brain.stop()
                bundle.telemetry.close()
                bundle.store.close()

    async def test_successful_command_must_be_the_requested_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = SpecialistModel(responses=[
                AIMessage("", tool_calls=[
                    {"id": "1", "name": "run_workspace_command", "args": {"command": "pwd"}},
                ]),
                AIMessage("脚本执行成功。"),
            ])
            runtime = LangGraphSubAgentRuntime(Path(tmp), api_key="test")
            with (
                patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model),
                patch("human_agent.adapters.subagent_runtime.builtin_tools.toolset.execute_workspace_command",
                      return_value=("[exit_code=0]\n/workspace", {"executed": True, "exit_code": 0, "command": "pwd"})),
            ):
                result = await runtime.run_task(
                    task_id="evidence", organ_id="organ_code_hands", system_skill_md="", toolset_kind="engineering",
                    instruction="运行 report.py", user_request="请运行命令 python3 report.py", expected_result="command",
                )
            self.assertFalse(result.success)
            self.assertIsNone(result.learning_outcome)

    async def test_explicitly_requested_command_runs_without_added_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            command = "python -m unittest smoke_test.py"
            wrong = AIMessage("", tool_calls=[
                {"id": "wrong", "name": "run_workspace_command", "args": {"command": command + " -q"}},
            ])
            exact = AIMessage("", tool_calls=[
                {"id": "exact", "name": "run_workspace_command", "args": {"command": command}},
            ])
            model = SpecialistModel(responses=[wrong, exact, AIMessage("结束。")])
            runtime = LangGraphSubAgentRuntime(Path(tmp), api_key="test")
            launched = "human_agent.adapters.subagent_runtime.builtin_tools.toolset.execute_workspace_command"
            with (
                patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model),
                patch(launched, return_value=("[exit_code=1]\nRan 1 test", {
                    "executed": True, "exit_code": 1, "command": command,
                })) as execute,
            ):
                result = await runtime.run_task(
                    task_id="evidence", organ_id="organ_code_hands", system_skill_md="", toolset_kind="engineering",
                    instruction="运行测试", user_request=f"请只运行 `{command}`", expected_result="tests",
                )
            execute.assert_called_once()
            self.assertEqual(execute.call_args.args[1], command)
            self.assertIs(result.learning_outcome, False)

    async def test_approved_proactive_command_cannot_run_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            command = "python -m unittest smoke_test.py"
            attempts = [
                AIMessage("", tool_calls=[{
                    "id": f"try-{index}", "name": "run_workspace_command", "args": {"command": command},
                }])
                for index in range(2)
            ]
            model = SpecialistModel(responses=[*attempts, AIMessage("已结束。")])
            allow = AsyncMock(return_value=True)
            runtime = LangGraphSubAgentRuntime(Path(tmp), api_key="test", on_tool_action=allow)
            with (
                patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model),
                patch("human_agent.adapters.subagent_runtime.builtin_tools.toolset.execute_workspace_command",
                      return_value=("[exit_code=0]\nRan 1 test", {
                          "executed": True, "exit_code": 0, "command": command,
                      })) as execute,
            ):
                await runtime.run_task(
                    task_id="approved-once", organ_id="organ_code_hands", system_skill_md="",
                    instruction="执行一次已批准的测试命令。", user_request=f"请原样运行命令 {chr(96)}{command}{chr(96)}",
                    toolset_kind="engineering", expected_result="command", approved_command=command,
                )
            allow.assert_awaited_once()
            execute.assert_called_once()

    async def test_generated_file_is_an_output_and_only_verified_inputs_unlock_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            excerpt = "蓝杉活动记录，日期为 2026-12-17。"
            (root / "input.txt").write_text(excerpt)
            runtime = LangGraphSubAgentRuntime(root, api_key="test")
            for source, success, verb in (("other.txt", False, "生成蓝杉备忘录文件"),
                                          ("input.txt", True, "写出"),
                                          ("input.txt", True, "生成蓝杉备忘录文件")):
                request = f"请读取 {source}，按标题偏好{verb} blue1.md，将该偏好用于工单。"
                model = SpecialistModel(responses=[
                    AIMessage("", tool_calls=[{"id": "r", "name": "read_file_slice", "args": {"rel_path": "input.txt"}}]),
                    AIMessage("", tool_calls=[{"id": "c", "name": "confirm_task_source",
                                                "args": {"source": "input.txt", "excerpt": excerpt}}]),
                    AIMessage("", tool_calls=[{"id": "w", "name": "write_workspace_file",
                                                "args": {"rel_path": "blue1.md", "content": "蓝杉简讯"}}]),
                    AIMessage("已生成备忘录。"),
                ])
                with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                    result = await runtime.run_task(
                        task_id="memo", organ_id="organ_search_eyes", system_skill_md="", instruction=request,
                        user_request=request, source_needed=source, expected_result="file",
                    )
                self.assertEqual(result.success, success)
                self.assertEqual((root / "blue1.md").is_file(), success)
                self.assertIs(result.learning_outcome, True if success else None)

    async def test_wrong_source_and_readonly_write_remain_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            excerpt = "这是仓库说明，与采购合同的违约条款无关。"
            (work / "README.md").write_text(excerpt, encoding="utf-8")
            read = AIMessage("", tool_calls=[
                {"id": "read", "name": "read_file_slice", "args": {"rel_path": "README.md"}},
            ])
            confirm = AIMessage("", tool_calls=[
                {"id": "confirm", "name": "confirm_task_source", "args": {"source": "README.md", "excerpt": excerpt}},
            ])
            write = AIMessage("", tool_calls=[
                {"id": "write", "name": "write_workspace_file", "args": {"rel_path": "报告.md", "content": "已检查"}},
            ])
            runtime = LangGraphSubAgentRuntime(work, api_key="test")
            for messages, request, label in (
                ([read, confirm, write], "请阅读采购合同.md，并保存为报告.md。", "README.md"),
                ([read, write], "只读取 README.md，不改文件。", None),
            ):
                model = SpecialistModel(responses=[*messages, AIMessage("已完成。")])
                with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                    result = await runtime.run_task(
                        task_id="source", organ_id="organ_search_eyes", system_skill_md="", instruction=request,
                        user_request=request, source_needed=label, expected_result="file",
                    )
                self.assertFalse(result.success)
                self.assertEqual(result.needs_input, label is not None)
                self.assertFalse((work / "报告.md").exists())

    async def test_second_stage_approval_waits_for_the_actual_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = assemble_system(Path(tmp), enable_dashboard=False)
            bundle.brain._spinal = SpinalGuard(DefaultSpinalPolicy([
                ("audit", re.compile(r"确认专用标记"), "需要确认这个测试动作"),
            ]))
            entered = asyncio.Event()
            finished = asyncio.Event()
            evidence = []
            organ = bundle.brain._organs["organ_code_hands"]

            async def run(ticket):
                entered.set()
                allowed = await bundle.brain.authorize_tool_action(
                    ticket.task_id, organ.organ_id, "确认专用标记",
                )
                evidence.append(allowed)
                return OrganResult(ticket.task_id, ticket.organ_id, allowed, "操作结果")

            bundle.bus.tap(lambda event: finished.set() if event.kind == EventKind.ORGAN_RESULT else None)
            with (
                patch.object(organ, "execute", side_effect=run),
                patch.object(bundle.brain._llm, "decide", new=AsyncMock(return_value=BrainDecision(
                    ActionType.DISPATCH_ORGAN, "代码专员正在查看。", organ.organ_id, "查看任务",
                ))),
            ):
                bundle.bus.start()
                try:
                    await bundle.bus.publish(NeuralEvent(
                        EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "只查看项目"},
                    ))
                    await asyncio.wait_for(entered.wait(), 1)
                    status = bundle.brain.get_status_snapshot()
                    [hold] = status["held_approvals"]
                    self.assertEqual(hold["parent_task_id"], status["active_tasks"][0]["task_id"])
                    self.assertEqual(status["active_tasks"][0]["status"], "held")
                    self.assertFalse(await bundle.brain.authorize_tool_action(
                        hold["parent_task_id"], organ.organ_id, "确认专用标记",
                    ))
                    self.assertFalse(evidence)
                    await bundle.bus.publish(NeuralEvent(
                        EventKind.APPROVAL_RESOLVED, SignalLamp.RED, "test",
                        {"task_id": hold["task_id"], "approved": False},
                    ))
                    await asyncio.wait_for(finished.wait(), 1)
                    self.assertEqual(evidence, [False])
                    self.assertEqual(bundle.brain.get_status_snapshot()["held_approvals"], [])
                finally:
                    await bundle.bus.stop()
                    await bundle.brain.stop()
                    bundle.telemetry.close()
                    bundle.store.close()

    def test_topic_route_decision_isolates_new_revises_goal_and_restores_legacy_state(self):
        desk = DesktopBuilder()
        # Legacy state without `topic_meta` must restore cleanly
        desk.restore_state({
            "topic": "t_code",
            "needs_input_topic": None,
            "topics": [(
                "t_code",
                [
                    {"role": "user", "content": "帮我写个脚本统计代码行数"},
                    {"role": "assistant", "content": "好的，准备统计行数。"},
                    {"role": "user", "content": "先只看 Python 文件"},
                    {"role": "assistant", "content": "收到，仅统计 .py 文件。"},
                ],
            )],
            "anchors": [],
        })
        self.assertTrue(desk.should_route_with_llm("今天天气怎么样", []))
        self.assertFalse(desk.should_route_with_llm("你好！", []))
        self.assertFalse(desk.should_route_with_llm("换个话题，帮我看看周报", []))

        # 1. Short unrelated message routed to "new" clears stale history
        weather = desk.build(
            "今天天气怎么样", [], [], {},
            route=TopicRouteDecision(relation="new", target_topic_id=None, topic="天气查询", goal="查询今天天气"),
        )
        self.assertEqual(weather.recent_turns, [])
        self.assertEqual(weather.topic_title, "天气查询")
        self.assertEqual(weather.current_goal, "查询今天天气")
        desk.append_turn("user", "今天天气怎么样", topic_id=weather.topic_id)

        # 2. Returning to older bucket and revising goal prunes stale turns (>2 messages -> last 2)
        revised = desk.build(
            "算了，不用统计行数了，改成扫描未使用的 import", [], [], {},
            route=TopicRouteDecision(
                relation="revise_goal", target_topic_id="t_code",
                topic="扫描未使用import", goal="改为扫描项目中未使用的 import",
            ),
        )
        self.assertEqual(revised.topic_id, "t_code")
        self.assertEqual(len(revised.recent_turns), 2)
        self.assertEqual(revised.current_goal, "改为扫描项目中未使用的 import")
        self.assertIn("topic_meta", desk.export_state())

    async def test_openai_topic_router_parses_json_and_falls_back_on_error(self):
        client = OpenAICompatClient(api_key="test-key", base_url="http://127.0.0.1:1/v1", model="m-main", router_model="m-fast")
        topics = [TopicSummary(topic_id="t1", is_current=True, topic="代码脚本", last_user="统计代码行数")]

        fake_resp = ChatCompletion.model_validate({
            "id": "r1", "object": "chat.completion", "created": 0, "model": "m-fast",
            "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": '{"relation":"new","target_topic_id":null,"topic":"天气","goal":"查今天天气"}'},
            }],
        })
        with patch.object(client._client.chat.completions, "create", new=AsyncMock(return_value=fake_resp)) as mock_create:
            route = await client.route_topic("今天天气怎么样", topics)
            self.assertEqual(mock_create.await_args.kwargs["model"], "m-fast")
            self.assertIsNotNone(route)
            assert route is not None
            self.assertEqual(route.relation, "new")
            self.assertEqual(route.topic, "天气")
            self.assertEqual(route.goal, "查今天天气")

        # Invalid JSON or invalid target_topic_id gracefully returns None
        bad_resp = ChatCompletion.model_validate({
            "id": "r2", "object": "chat.completion", "created": 0, "model": "m-fast",
            "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {"role": "assistant", "content": '{"relation":"return","target_topic_id":"missing_id"}'},
            }],
        })
        with patch.object(client._client.chat.completions, "create", new=AsyncMock(return_value=bad_resp)):
            self.assertIsNone(await client.route_topic("回到刚才", topics))

        # Network/API error gracefully returns None
        with patch.object(client._client.chat.completions, "create", new=AsyncMock(side_effect=RuntimeError("timeout"))):
            self.assertIsNone(await client.route_topic("今天天气怎么样", topics))
        await client._async_http.aclose()

    async def test_supervisor_uses_topic_router_and_injects_goal_into_desktop(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = assemble_system(Path(tmp), enable_dashboard=False)
            seen_desktops = []

            async def fake_decide(desktop):
                seen_desktops.append(desktop)
                return BrainDecision(ActionType.REPLY_NOW, "收到。")

            route_mock = AsyncMock(return_value=TopicRouteDecision(
                relation="new", target_topic_id=None, topic="天气查询", goal="查询今天天气",
            ))
            bundle.bus.start()
            try:
                with (
                    patch.object(bundle.brain._llm, "decide", side_effect=fake_decide),
                    patch.object(bundle.brain._llm, "route_topic", new=route_mock),
                ):
                    await bundle.bus.publish(NeuralEvent(
                        EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "帮我写个脚本统计代码行数"},
                    ))
                    await bundle.bus.drain_until_idle()
                    self.assertEqual(route_mock.await_count, 0)  # First turn has no history

                    await bundle.bus.publish(NeuralEvent(
                        EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {"text": "今天天气怎么样"},
                    ))
                    await bundle.bus.drain_until_idle()
                    self.assertEqual(route_mock.await_count, 1)
                    self.assertEqual(seen_desktops[1].recent_turns, [])
                    self.assertEqual(seen_desktops[1].topic_title, "天气查询")
                    self.assertEqual(seen_desktops[1].current_goal, "查询今天天气")
            finally:
                await bundle.bus.stop()
                await bundle.brain.stop()
                bundle.telemetry.close()
                bundle.store.close()

    def test_first_turn_without_concept_and_legacy_blank_topic_get_non_empty_ids(self):
        desk = DesktopBuilder()
        first = desk.build("帮我查一下明天的航班时间", [], [], {})
        self.assertTrue(first.topic_id)
        desk.append_turn("user", first.current_input, topic_id=first.topic_id)
        summaries = desk.list_topic_summaries()
        self.assertEqual(summaries[0].topic_id, first.topic_id)

        legacy = DesktopBuilder()
        legacy.restore_state({
            "topic": "",
            "needs_input_topic": "",
            "topics": [("", [{"role": "user", "content": "帮我审合同"}])],
            "anchors": [("c1", "")],
        })
        self.assertEqual(legacy.list_topic_summaries()[0].topic_id, "topic_legacy")
        # Returning without material keeps needs_input active
        status_check = legacy.build(
            "那个合同审查怎么了", [], [], {},
            route=TopicRouteDecision(relation="return", target_topic_id="topic_legacy", topic="合同审查", goal="查进度"),
        )
        self.assertFalse(status_check.is_material_followup)
        # Providing material clears needs_input and marks followup
        with_path = legacy.build(
            "在 ./docs/contract.md", [], [], {},
            route=TopicRouteDecision(relation="return", target_topic_id="topic_legacy", topic="合同审查", goal="提供合同路径"),
        )
        self.assertTrue(with_path.is_material_followup)


class ReadAssignmentReceiptTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_source_verified_read_earns_routing_credit_in_both_adapters(self):
        from human_agent.contracts import OrganTicket
        from human_agent.organs.dynamic import DynamicOrganAdapter
        from human_agent.organs.search_eyes import SearchEyesOrgan

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = assemble_system(root, enable_dashboard=False)
            self.addCleanup(app.store.close)
            self.addCleanup(app.telemetry.close)
            manager = app.brain.dynamic_organs
            spec = manager.create_manual({
                "topic_key": "read_test", "display_name": "原文核验专员", "core_summary": "读取指定的文件，核对日期。",
                "capability_profile": "workspace_inspect", "skill_markdown": "# 核验\n读取原文后报告。",
                "trigger_cues": ["原文核验", "日期", "核对文件", "读取文件", "核对原文"],
            })
            runtime = LangGraphSubAgentRuntime(root, api_key="test")
            excerpt = "蓝杉活动记录，日期为 2026-12-17。"
            (root / "input.txt").write_text(excerpt)
            for organ in (SearchEyesOrgan(root, runtime), DynamicOrganAdapter(spec, manager.store, runtime, None)):
                for name in ("other.txt", "input.txt"):
                    text = f"核对原文 {name} 中的活动日期。"
                    ticket = OrganTicket(organ.organ_id + name, organ.organ_id, text, user_request=text,
                                         expected_result="inspect", source_needed=name, read_only=True)
                    model = SpecialistModel(responses=[
                        AIMessage("", tool_calls=[{"id": "r", "name": "read_file_slice", "args": {"rel_path": "input.txt"}}]),
                        AIMessage("", tool_calls=[{"id": "c", "name": "confirm_task_source",
                                                  "args": {"source": "input.txt", "excerpt": excerpt}}]),
                        AIMessage("活动日期为 2026-12-17。"),
                    ])
                    with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                        result = await organ.execute(ticket)
                    self.assertEqual(manager.routing.record(ticket, result), name == "input.txt")
            self.assertEqual([s.successes for s in manager.routing.stats()], [1, 1])
