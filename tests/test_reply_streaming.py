"""Streamed supervisor replies: display-only drafts, resets and authoritative final decisions."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from human_agent.adapters.llm.openai_compat import OpenAICompatClient
from human_agent.contracts import ActionType, DesktopSnapshot

DISPATCH = {"target_organ": "organ_code_hands", "organ_instruction": "运行统计脚本", "source_needed": None}


def text_chunk(text: str | None, finish: str | None = None) -> NS:
    return NS(choices=[NS(delta=NS(content=text, tool_calls=None, refusal=None), finish_reason=finish)])


def call_chunk(index: int, *, call_id: str | None = None, name: str | None = None, args: str | None = None,
               finish: str | None = None) -> NS:
    part = NS(index=index, id=call_id, function=NS(name=name, arguments=args))
    return NS(choices=[NS(delta=NS(content=None, tool_calls=[part], refusal=None), finish_reason=finish)])


async def stream_of(*chunks: NS):
    for chunk in chunks:
        yield chunk


class ReplyStreamingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.desktop = DesktopSnapshot(
            baseline_rules="", task_board=[], lit_neurons=[], recent_turns=[],
            current_input="只给我下一个名字和日期。",
            available_organs=[{"organ_id": "organ_code_hands", "display_name": "双手", "core_summary": "运行脚本"}],
        )
        self.deltas: list[dict] = []
        with patch("human_agent.adapters.llm.openai_compat.client.AsyncOpenAI") as sdk:
            self.create = AsyncMock()
            sdk.return_value.chat.completions.create = self.create
            self.brain = OpenAICompatClient(api_key="test", on_delta=self.deltas.append)
        self.addAsyncCleanup(self.brain._async_http.aclose)

    def streamed_text(self) -> str:
        text = ""
        for delta in self.deltas:
            text = "" if delta.get("reset") else text + delta["text"]
        return text

    async def test_plain_reply_streams_slices_that_match_the_final_text(self) -> None:
        pieces = ["陈", "星，", "周一。", "下周三", "我会", "再确认一次。"]
        self.create.return_value = stream_of(*[text_chunk(p) for p in pieces], text_chunk(None, "stop"))
        self.desktop.session_id = "my-session"
        self.desktop.request_id = "my-request"

        decision = await self.brain.decide(self.desktop)

        self.assertTrue(self.create.await_args.kwargs["stream"])
        self.assertEqual((decision.action, decision.reply_text), (ActionType.REPLY_NOW, "".join(pieces)))
        self.assertEqual(self.streamed_text(), decision.reply_text)
        self.assertTrue(all((delta["session_id"], delta["request_id"]) == ("my-session", "my-request") for delta in self.deltas))
        self.assertFalse(any(d.get("reset") for d in self.deltas))
        self.assertLess(len(self.deltas), len(pieces))  # slices are coalesced, not one event per token

    async def test_text_beside_a_tool_call_is_discarded_and_dispatch_is_unchanged(self) -> None:
        self.create.return_value = stream_of(
            text_chunk("脚本已完成，123 行。" * 3),
            call_chunk(0, call_id="call_1", name="dispatch_organ", args=json.dumps(DISPATCH, ensure_ascii=False)[:30]),
            call_chunk(0, args=json.dumps(DISPATCH, ensure_ascii=False)[30:], finish="tool_calls"),
        )

        decision = await self.brain.decide(self.desktop)

        self.assertEqual(decision.action, ActionType.DISPATCH_ORGAN)
        self.assertEqual(decision.organ_instruction, DISPATCH["organ_instruction"])
        self.assertNotIn("123", decision.reply_text)
        self.assertEqual(self.streamed_text(), "")
        self.assertTrue(self.deltas[-1].get("reset"))

    async def test_rejected_receipt_draft_is_reset_before_the_retry(self) -> None:
        self.desktop.current_input = "帮我执行 rm -rf 清空数据库"
        invented = "已向双手·编码与执行专员派单。（任务号：task_9a2b7c1d）工单已挂起。"
        args = {**DISPATCH, "organ_instruction": self.desktop.current_input}
        self.create.side_effect = [
            stream_of(text_chunk(invented), text_chunk(None, "stop")),
            stream_of(call_chunk(0, call_id="call_1", name="dispatch_organ", args=json.dumps(args, ensure_ascii=False),
                                 finish="tool_calls")),
        ]

        decision = await self.brain.decide(self.desktop)

        self.assertEqual(self.create.await_count, 2)
        self.assertEqual(decision.action, ActionType.DISPATCH_ORGAN)
        self.assertEqual(self.streamed_text(), "")
        self.assertIn({"reset": True}, self.deltas)

    async def test_failing_display_sink_cannot_break_the_decision(self) -> None:
        def broken(_: dict) -> None:
            raise RuntimeError("sink down")

        self.brain._on_delta = broken
        self.create.return_value = stream_of(text_chunk("陈星，周一。" * 4), text_chunk(None, "stop"))
        decision = await self.brain.decide(self.desktop)
        self.assertEqual(decision.action, ActionType.REPLY_NOW)


if __name__ == "__main__":
    unittest.main()
