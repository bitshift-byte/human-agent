"""Supervisor text replies, native control calls and bounded error recovery."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from openai import APIConnectionError
from openai.types.chat import ChatCompletion

from human_agent.adapters.llm.openai_compat import OpenAICompatClient
from human_agent.contracts import ActionType, DesktopSnapshot, PeerCandidate, PeerProfile


DISPATCH = {"target_organ": "organ_code_hands", "organ_instruction": "运行统计脚本", "source_needed": None}
HABIT = {
    "topic_key": "report_style",
    "title": "汇总表列出负责人",
    "trigger_cues": ["汇总表", "负责人"],
    "core_summary": "汇总表第一列写负责人",
}


def call(name: str, args: dict | str) -> dict:
    arguments = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
    return {"id": f"call_{name}", "type": "function", "function": {"name": name, "arguments": arguments}}


def completion(*calls: dict, text: str | None = None) -> ChatCompletion:
    return ChatCompletion.model_validate({
        "id": "completion", "object": "chat.completion", "created": 1, "model": "test",
        "choices": [{
            "index": 0,
            "finish_reason": "tool_calls" if calls else "stop",
            "message": {"role": "assistant", "content": text, "tool_calls": list(calls) or None},
        }],
    })


class BrainDecisionFormatTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.desktop = DesktopSnapshot(
            baseline_rules="高危派单须经审批", task_board=[], lit_neurons=[],
            recent_turns=[{"role": "assistant", "content": "周琪，周四。"}],
            current_input="只给我下一个名字和日期。",
            available_organs=[{
                "organ_id": "organ_code_hands", "display_name": "双手", "core_summary": "运行脚本",
            }],
        )
        self.traces = []
        with patch("human_agent.adapters.llm.openai_compat.client.AsyncOpenAI") as sdk:
            self.create = AsyncMock()
            sdk.return_value.chat.completions.create = self.create
            self.brain = OpenAICompatClient(api_key="test", on_trace=self.traces.append)
        self.addAsyncCleanup(self.brain._async_http.aclose)

    async def test_peer_routing_uses_capability_and_trust_unless_the_user_names_a_peer(self):
        atlas = PeerProfile("atlas", "北桥", capabilities=("testing", "engineering"))
        boreal = PeerProfile("boreal", "北岸", capabilities=("testing",))
        self.desktop.available_peers = [
            PeerCandidate(atlas, "engineering", 1.0, .9, "工程记录"),
            PeerCandidate(boreal, "testing", .9, .8, "近期完成验证"),
            PeerCandidate(atlas, "testing", .6, .5, "测试经验"),
        ]
        self.create.return_value = completion(call("ask_peer", {
            "peer_id": "atlas", "capability": "testing", "instruction": "核对回归指南。", "source_needed": "指南.md",
        }))
        for request, selected in (("帮我找测试外援。", "boreal"), ("请北桥帮我核对测试。", "atlas")):
            self.desktop.current_input = request
            verdict = await self.brain.decide(self.desktop)
            self.assertEqual((verdict.action, verdict.target_organ), (ActionType.ASK_PEER, selected))
            self.assertEqual((verdict.source_needed, verdict.peer_capability), ("指南.md", "testing"))

    async def test_plain_text_and_requested_json_reply_verbatim_in_one_call(self):
        for answer in ("陈星，周一。", json.dumps({"action": "dispatch_organ", **DISPATCH})):
            with self.subTest(answer=answer):
                self.create.reset_mock()
                self.create.return_value = completion(text=answer)
                decision = await self.brain.decide(self.desktop)
                self.assertEqual(decision.action, ActionType.REPLY_NOW)
                self.assertEqual(decision.reply_text, answer)
                self.assertIsNone(decision.target_organ)
                self.assertIsNone(decision.learned_habit)
                self.create.assert_awaited_once()
                tools = self.create.await_args.kwargs["tools"]
                self.assertEqual({t["function"]["name"] for t in tools}, {"dispatch_organ", "recall_conversation"})

    async def test_invented_hold_receipt_requires_real_dispatch(self):
        self.desktop.current_input = "帮我执行 rm -rf 清空数据库"
        invented = "已向双手·编码与执行专员派单。（任务号：task_9a2b7c1d）工单已挂起。"
        args = {**DISPATCH, "organ_instruction": self.desktop.current_input}
        self.create.side_effect = [completion(text=invented), completion(call("dispatch_organ", args))]

        decision = await self.brain.decide(self.desktop)

        self.assertEqual(self.create.await_count, 2)
        self.assertEqual(decision.action, ActionType.DISPATCH_ORGAN)
        self.assertEqual(decision.organ_instruction, self.desktop.current_input)
        self.assertNotIn("task_9a2b7c1d", decision.reply_text)
        self.assertNotIn("已挂起", decision.reply_text)
        self.assertEqual(self.traces[-1]["tool_calls"], ["dispatch_organ"])

    async def test_quoted_receipt_status_query_and_extraction_remain_plain_replies(self):
        cases = [
            ("请原样输出“已向双手派单。”", "已向双手派单。"),
            ("请查询 task_9a2b7c1d 的状态", "任务已挂起（task_9a2b7c1d）。"),
            ("进度摘要：下周三由李明交付开关配置。只要负责人、截止日期。", "李明，下周三"),
        ]
        for request, answer in cases:
            with self.subTest(request=request):
                self.desktop.current_input = request
                self.create.reset_mock()
                self.create.return_value = completion(text=answer)
                decision = await self.brain.decide(self.desktop)
                self.create.assert_awaited_once()
                self.assertEqual((decision.action, decision.reply_text), (ActionType.REPLY_NOW, answer))
                self.assertEqual(self.traces[-1]["tool_calls"], [])

    async def test_native_dispatch_preserves_ticket_and_ignores_unverified_result_claim(self):
        self.create.return_value = completion(call("dispatch_organ", DISPATCH), text="脚本已完成，123 行。")
        decision = await self.brain.decide(self.desktop)
        self.assertEqual(decision.action, ActionType.DISPATCH_ORGAN)
        self.assertEqual(decision.target_organ, DISPATCH["target_organ"])
        self.assertEqual(decision.organ_instruction, DISPATCH["organ_instruction"])
        self.assertNotIn("123 行", decision.reply_text)
        self.assertIsNone(decision.learned_habit)
        self.create.assert_awaited_once()

    async def test_dispatch_shows_the_models_own_line(self):
        for line in ("我先看下 calc.py，再补上 multiply。", "先检查改好后的脚本能不能跑，改好了再告诉你。", "让双手跑一下统计脚本。"):
            with self.subTest(line=line):
                self.create.return_value = completion(call("dispatch_organ", {**DISPATCH, "user_message": f" {line}\n"}))
                decision = await self.brain.decide(self.desktop)
                self.assertEqual((decision.reply_text, decision.dispatch_note), (line, line))
        schema = self.create.await_args.kwargs["tools"][0]["function"]["parameters"]
        self.assertIn("user_message", schema["required"])

    async def test_dispatch_line_falls_back_when_missing_or_not_supported_by_evidence(self):
        self.desktop.available_organs.append(
            {"organ_id": "organ_search_eyes", "display_name": "检索专员", "core_summary": "查资料"})
        for line in (None, "  ", "让检索专员去查。", "交给 organ_code_hands。", "先看看。" * 40):
            with self.subTest(line=line):
                self.create.reset_mock()
                self.create.return_value = completion(call("dispatch_organ", {**DISPATCH, "user_message": line}))
                decision = await self.brain.decide(self.desktop)
                self.assertEqual((decision.reply_text, decision.dispatch_note), ("交给双手处理。", ""))
                self.create.assert_awaited_once()

    async def test_saved_preference_is_still_confirmed_beside_the_models_line(self):
        self.desktop.current_input = "记住：汇总表第一列写负责人。再运行统计脚本。"
        self.create.return_value = completion(
            call("remember_habit", HABIT), call("dispatch_organ", {**DISPATCH, "user_message": "我去跑一下统计脚本。"}))
        decision = await self.brain.decide(self.desktop)
        self.assertEqual(decision.reply_text, f"记住了。{decision.learned_habit.core_summary}\n我去跑一下统计脚本。")

    async def test_native_memory_returns_spec_with_optional_organ(self):
        self.desktop.current_input = "记住：汇总表第一列写负责人。"
        for linked_id in (None, DISPATCH["target_organ"]):
            with self.subTest(linked_id=linked_id):
                args = dict(HABIT)
                if linked_id is not None:
                    args["linked_organ_id"] = linked_id
                self.create.return_value = completion(call("remember_habit", args))
                decision = await self.brain.decide(self.desktop)
                self.assertEqual(decision.action, ActionType.REPLY_NOW)
                self.assertIsNone(decision.target_organ)
                self.assertIsNotNone(decision.learned_habit)
                self.assertEqual(decision.learned_habit.topic_key, HABIT["topic_key"])
                self.assertEqual(decision.learned_habit.trigger_cues, HABIT["trigger_cues"])
                self.assertEqual(decision.learned_habit.linked_organ_id, linked_id)

    async def test_one_turn_can_remember_and_dispatch(self):
        self.desktop.current_input = "记住：汇总表第一列写负责人。再运行统计脚本。"
        self.create.return_value = completion(call("remember_habit", HABIT), call("dispatch_organ", DISPATCH))
        decision = await self.brain.decide(self.desktop)
        self.assertEqual(decision.action, ActionType.DISPATCH_ORGAN)
        self.assertEqual(decision.organ_instruction, DISPATCH["organ_instruction"])
        self.assertEqual(decision.learned_habit.core_summary, HABIT["core_summary"])
        self.create.assert_awaited_once()

    async def test_model_cannot_add_rules_to_an_explicit_preference(self):
        self.desktop.current_input = "记住：以后周报采用四段式，第四段必须写风险预警。再帮我运行统计脚本。"
        proposal = {**HABIT, "core_summary": "周报用固定标题，禁止客套废话。"}
        self.create.return_value = completion(call("remember_habit", proposal), call("dispatch_organ", DISPATCH))

        decision = await self.brain.decide(self.desktop)

        self.assertEqual(decision.action, ActionType.DISPATCH_ORGAN)
        self.assertEqual(decision.learned_habit.core_summary, "以后周报采用四段式，第四段必须写风险预警")
        self.assertNotIn("禁止", decision.reply_text)

    async def test_compound_rule_keeps_all_clauses_and_status_question_cannot_write(self):
        self.desktop.current_input = "记住：以后每份周报都按三段写，并生成 CSV 附件。"
        self.create.return_value = completion(call("remember_habit", HABIT))
        decision = await self.brain.decide(self.desktop)
        self.assertEqual(decision.learned_habit.core_summary, "以后每份周报都按三段写，并生成 CSV 附件")

        self.desktop.current_input = "你记住了吗？"
        self.create.side_effect = [completion(call("remember_habit", HABIT)), completion(text="请告诉我你指哪条。")]
        decision = await self.brain.decide(self.desktop)
        self.assertIsNone(decision.learned_habit)

    async def test_reference_cannot_drop_negation_from_past_rule(self):
        self.desktop.current_input = "记住这个格式。"
        self.desktop.recent_turns = [{"role": "user", "content": "本次唯一的要求是不要用表格。"}]
        proposal = {**HABIT, "core_summary": "用表格"}
        self.create.side_effect = [completion(call("remember_habit", proposal)), completion(text="你是指不要用表格吗？")]

        decision = await self.brain.decide(self.desktop)

        self.assertIsNone(decision.learned_habit)
        self.assertEqual(decision.reply_text, "你是指不要用表格吗？")

    async def test_invalid_call_reports_specific_tool_error_and_recovers(self):
        for invalid, reason in [
            ("{", "JSON"),
            ({"target_organ": "organ_code_hands"}, "organ_instruction"),
            ({**DISPATCH, "target_organ": "unregistered"}, "organ"),
        ]:
            with self.subTest(invalid=invalid):
                self.create.reset_mock()
                self.create.side_effect = [
                    completion(call("dispatch_organ", invalid)),
                    completion(call("dispatch_organ", DISPATCH)),
                ]
                decision = await self.brain.decide(self.desktop)
                self.assertEqual(decision.action, ActionType.DISPATCH_ORGAN)
                self.assertEqual(decision.target_organ, DISPATCH["target_organ"])
                self.assertEqual(self.create.await_count, 2)
                retry = self.create.await_args.kwargs["messages"]
                errors = [m for m in retry if m["role"] == "tool"]
                self.assertEqual([e["tool_call_id"] for e in errors], ["call_dispatch_organ"])
                self.assertIn(reason.lower(), errors[0]["content"].lower())

    async def test_plan_review_without_command_repairs_or_explains_why_nothing_was_dispatched(self):
        self.desktop.plan_organ_ids = ["organ_code_hands"]
        self.desktop.current_input = "核对订单并生成审计报告"
        self.desktop.protected_project = True
        write = dict(step_id="report", organ_id="organ_code_hands", instruction="写报告",
                     source_needed="orders.csv", expected_result="file", scope_paths=["data/artifacts/report.md"])
        review = dict(step_id="review", organ_id="organ_code_hands", instruction="独立核验",
                      source_needed="data/artifacts/report.md", depends_on=["report"], expected_result="verify")
        bad = completion(call("dispatch_plan", {"steps": [write, review]}))
        good = completion(call("dispatch_plan", {"steps": [write, dict(review, expected_result="inspect")]}))
        self.create.side_effect = [bad, bad, bad, good]
        rejected = await self.brain.decide(self.desktop)
        self.assertEqual(rejected.action, ActionType.REPLY_NOW)
        self.assertIn("没有可运行的命令", rejected.reply_text)
        self.assertFalse(rejected.plan_steps)
        accepted = await self.brain.decide(self.desktop)
        self.assertEqual(accepted.action, ActionType.DISPATCH_PLAN)
        self.assertEqual(accepted.plan_steps[0].source_needed, "orders.csv")
        self.assertIn("inspect", self.create.await_args.kwargs["messages"][-1]["content"])
        self.assertEqual(self.create.await_count, 4)

    async def test_plan_line_may_mention_specialists_but_only_the_assigned_ones(self):
        self.desktop.plan_organ_ids = ["organ_code_hands"]
        self.desktop.current_input = "派两个专员核对订单"
        self.desktop.available_organs.append(
            {"organ_id": "organ_search_eyes", "display_name": "检索专员", "core_summary": "查资料"})
        step = dict(step_id="check", organ_id="organ_code_hands", instruction="核对订单", source_needed="orders.csv",
                    expected_result="inspect")
        fixed = "已安排专员按步骤协作，完成后会汇报结果。"
        for line, shown in (("我派两个专员分头核对订单。", "我派两个专员分头核对订单。"), ("让检索专员先看订单。", fixed), (None, fixed)):
            with self.subTest(line=line):
                self.create.return_value = completion(call("dispatch_plan", {"steps": [step], "user_message": line}))
                decision = await self.brain.decide(self.desktop)
                self.assertEqual((decision.action, decision.reply_text), (ActionType.DISPATCH_PLAN, shown))

    async def test_repeated_invalid_batch_cannot_dispatch_or_persist_valid_sibling(self):
        self.desktop.current_input = "记住这个格式，并运行统计脚本"
        self.create.return_value = completion(call("remember_habit", HABIT), call("dispatch_organ", {}))
        decision = await self.brain.decide(self.desktop)
        self.assertEqual(self.create.await_count, 2)
        self.assertEqual(decision.action, ActionType.REPLY_NOW)
        self.assertIsNone(decision.target_organ)
        self.assertIsNone(decision.learned_habit)
        self.assertTrue(decision.reply_text)
        recovery = self.create.await_args.kwargs["messages"]
        ids = [m["tool_call_id"] for m in recovery if m["role"] == "tool"]
        self.assertCountEqual(ids, ["call_remember_habit", "call_dispatch_organ"])

    async def test_online_connection_failure_does_not_execute_offline_actions(self):
        self.desktop.current_input = "帮我运行统计脚本"
        self.create.side_effect = APIConnectionError(request=httpx.Request("POST", "http://example.test/"))
        decision = await self.brain.decide(self.desktop)
        self.assertEqual(decision.action, ActionType.REPLY_NOW)
        self.assertIsNone(decision.target_organ)
        self.assertIsNone(decision.learned_habit)
        self.assertTrue(decision.reply_text)
        self.assertNotEqual(self.traces[-1]["status"], "ok")

    async def test_malformed_wire_responses_leave_client_ready_for_next_turn(self):
        good = completion(text="正常回复").model_dump(mode="json")
        null_message = completion(text="ignored").model_dump(mode="json")
        null_message["choices"][0]["message"] = None
        missing_function = completion(call("dispatch_organ", DISPATCH)).model_dump(mode="json")
        del missing_function["choices"][0]["message"]["tool_calls"][0]["function"]
        for bad in (b"<html>Proxy error</html>", json.dumps(null_message).encode(),
                    json.dumps(missing_function).encode()):
            with self.subTest(bad=bad):
                bodies = iter([bad, bad, json.dumps(good).encode()])

                def send(request):
                    return httpx.Response(200, content=next(bodies), headers={"content-type": "application/json"})

                async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
                    clients = SimpleNamespace(AsyncClient=lambda **kwargs: http)
                    with patch("human_agent.adapters.llm.openai_compat.client.httpx", clients):
                        brain = OpenAICompatClient(api_key="test", base_url="http://test/v1", on_trace=self.traces.append)
                    failed = await brain.decide(self.desktop)
                    self.assertEqual((failed.action, failed.learned_habit, failed.target_organ),
                                     (ActionType.REPLY_NOW, None, None))
                    self.assertEqual(self.traces[-1]["status"], "response_error")
                    self.assertEqual(self.traces[-1]["attempts"], 2)
                    recovered = await brain.decide(self.desktop)
                    self.assertEqual(recovered.reply_text, "正常回复")
                    self.assertEqual(self.traces[-1]["attempts"], 1)

    async def test_no_key_preserves_offline_dispatch(self):
        brain = OpenAICompatClient(api_key="", on_trace=self.traces.append)
        self.addAsyncCleanup(brain._async_http.aclose)
        self.desktop.current_input = "帮我运行统计脚本"
        decision = await brain.decide(self.desktop)
        self.assertEqual(decision.action, ActionType.DISPATCH_ORGAN)
        self.assertEqual(decision.target_organ, DISPATCH["target_organ"])
        self.assertEqual(self.traces[-1]["status"], "heuristic_no_key")

    async def test_protected_project_blocks_dispatch_organ_code_change(self):
        from human_agent.adapters.llm.openai_compat.prompt_codec import build_tools, parse_response
        from openai.types.chat import ChatCompletionMessage

        self.desktop.protected_project = True
        self.desktop.current_input = "修复这些bug"
        dispatch_tool = next(
            t["function"] for t in build_tools(self.desktop) if t["function"]["name"] == "dispatch_organ"
        )
        expected_prop = dispatch_tool["parameters"]["properties"]["expected_result"]
        self.assertNotIn("code_change", expected_prop["enum"])
        self.assertIn("禁止 code_change", expected_prop["description"])

        bad_call = call(
            "dispatch_organ",
            {
                "target_organ": "organ_code_hands",
                "organ_instruction": "修复中风险 bug",
                "source_needed": None,
                "expected_result": "code_change",
            },
        )
        with self.assertRaisesRegex(ValueError, "独立项目目录"):
            parse_response(ChatCompletionMessage(role="assistant", tool_calls=[bad_call]), self.desktop)

    async def test_prompt_encourages_proactive_parallel_dispatch_plan(self):
        from human_agent.adapters.llm.openai_compat.prompt_codec import (
            _STATIC_TOOL_GUIDE,
            build_messages_with_budget,
            build_tools,
        )

        self.desktop.plan_organ_ids = ["organ_search_eyes", "organ_code_hands"]
        self.desktop.current_input = "分头排查前端和后端 bug"
        self.assertIn("主动并行编排", _STATIC_TOOL_GUIDE)
        self.assertIn("单一聚焦任务", _STATIC_TOOL_GUIDE)
        msgs, _ = build_messages_with_budget(self.desktop)
        self.assertIn("主动使用 dispatch_plan", msgs[0]["content"])
        self.assertIn("dispatch_organ", msgs[0]["content"])
        plan_tool = next(t["function"] for t in build_tools(self.desktop) if t["function"]["name"] == "dispatch_plan")
        self.assertIn("并发上限", plan_tool["description"])
