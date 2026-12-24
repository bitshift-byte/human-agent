"""Regression tests for fixes discovered during full end-to-end live verification."""

from __future__ import annotations

import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from human_agent.adapters.subagent_runtime.langgraph_runner import BuiltinCodeRuntime
from human_agent.adapters.subagent_runtime.langgraph_runner.runner import (
    _REPEAT_GUARD_TOOLS,
    _TaskProgress,
    _is_bare_cd_command,
)
from human_agent.adapters.subagent_runtime.langgraph_runner.targets import has_source_identity
from human_agent.channels.scheduler import HeartbeatScheduler
from human_agent.contracts import (
    ActiveTaskItem,
    ChatTurn,
    EventKind,
    NeuralEvent,
    OrganTicket,
    SignalLamp,
    SubAgentRunOutput,
    format_tool_input,
    sanitize_tool_preview,
)
from human_agent.core.acceptance import records as records_mod
from human_agent.core.bus import NerveBus
from human_agent.dashboard.api import DashboardServer
from human_agent.dashboard.api.workspace import display_tool_step


def _sales_spec() -> dict:
    return {
        "metric": "销售额",
        "metric_names": ("销售额", "金额"),
        "period": "本月",
        "enhanced": False,
    }


class TestE2ERegressionFixes(unittest.TestCase):
    def test_source_identity_matches_document_title_and_blocks_boilerplate(self) -> None:
        expense_excerpt = (
            "# 差旅报销规范\n"
            "- 一线城市住宿上限：800 元/晚\n"
            "- 餐饮补贴：150 元/天\n"
        )
        # English filename with matching Markdown heading passes.
        self.assertTrue(
            has_source_identity(
                "expense_policy.md",
                "向同伴查询共享资料里的《差旅报销规范》",
                (expense_excerpt,),
            )
        )
        # Original stem match still works without excerpts.
        self.assertTrue(has_source_identity("差旅报销规范_2026.md", "差旅报销规范原文"))
        # Boilerplate filenames are rejected even if heading mentions the title.
        self.assertFalse(
            has_source_identity(
                "README.md",
                "《差旅报销规范》",
                (expense_excerpt,),
            )
        )
        # Unrelated file whose heading does not match is rejected.
        self.assertFalse(
            has_source_identity(
                "random_notes.md",
                "《差旅报销规范》",
                ("# 周会纪要\n讨论了下周排期。\n",),
            )
        )

    def test_records_parses_markdown_pipes_lead_period_and_preserves_offsets(self) -> None:
        spec = _sales_spec()
        cases = [
            "本月华东销售额 120 万元，环比 +20%，同比 +50% [east.txt:L1]",
            "**华东**本月销售额：**120 万元**，环比：**+20%**，同比：**+50%** [east.txt:L1]",
            "华东本月销售额 120 万元 | 环比 +20% | 同比 +50% [east.txt:L1]",
            "华东本月：销售额 120 万元；环比：增长 20%；同比：上涨 50% [east.txt:L1]",
        ]
        expected_texts = ["120", "+20", "+50"]
        for idx, line in enumerate(cases):
            with self.subTest(line=line):
                parsed = list(records_mod.records(spec, "report.md", line, source=False))
                self.assertEqual([r.field for r in parsed], ["number", "mom", "yoy"])
                self.assertEqual([r.entity for r in parsed], ["华东", "华东", "华东"])
                self.assertEqual([r.period for r in parsed], ["本月", "本月", "本月"])
                actual_spans = [line[r.start : r.end] for r in parsed]
                if idx == 3:
                    self.assertEqual(actual_spans, ["120", "20", "50"])
                else:
                    self.assertEqual(actual_spans, expected_texts)

    def test_records_still_rejects_conflicting_periods_and_units(self) -> None:
        spec = _sales_spec()
        with self.assertRaises(ValueError):
            list(records_mod.records(spec, "report.md", "本月华东上月销售额 120 万元", source=False))
        with self.assertRaises(ValueError):
            list(records_mod.records(spec, "report.md", "华东本月销售额 120%", source=False))
        with self.assertRaises(ValueError):
            list(records_mod.records(spec, "report.md", "华东本月环比下降 -10%", source=False))

    def test_bare_cd_and_collab_repeat_guards(self) -> None:
        self.assertTrue(_is_bare_cd_command("cd"))
        self.assertTrue(_is_bare_cd_command("  cd data/artifacts  "))
        self.assertFalse(_is_bare_cd_command("cd data/artifacts && python3 -m unittest"))
        self.assertFalse(_is_bare_cd_command("python3 -m unittest"))
        self.assertFalse(_is_bare_cd_command("cd sub; ls"))
        self.assertIn("read_collab_board", _REPEAT_GUARD_TOOLS)
        self.assertIn("post_collab_note", _REPEAT_GUARD_TOOLS)

    def test_heartbeat_collect_swallows_cancelled_error(self) -> None:
        bus = NerveBus()
        scheduler = HeartbeatScheduler(bus)

        class _CancellingSource:
            async def collect(self):
                raise asyncio.CancelledError

        scheduler.register(_CancellingSource())
        # Should return cleanly without propagating CancelledError or logging an error.
        asyncio.run(scheduler.collect(lambda: True))

    def test_chat_turn_thinking_text_roundtrip_and_legacy_compat(self) -> None:
        legacy_raw = {
            "session_id": "s1",
            "request_id": "r1",
            "user_text": "你好",
            "replies": [],
            "tasks": [],
            "approvals": [],
        }
        loaded_legacy = ChatTurn.from_dict(legacy_raw)
        self.assertEqual(loaded_legacy.thinking_text, "")

        loaded_legacy.thinking_text = "先思考结构再作答"
        dumped = json.loads(json.dumps(loaded_legacy.to_dict(), ensure_ascii=False))
        reloaded = ChatTurn.from_dict(dumped)
        self.assertEqual(reloaded.thinking_text, "先思考结构再作答")

    def test_dashboard_persists_streaming_thinking_into_turn(self) -> None:
        bus = NerveBus()
        store = MagicMock()
        brain = MagicMock()
        brain.goals = None
        consolidator = MagicMock()
        scheduler = MagicMock()
        history = MagicMock()
        turn = ChatTurn(session_id="s1", request_id="r1", user_text="问题")
        history.get_turn.return_value = turn
        server = DashboardServer(
            bus=bus,
            store=store,
            brain=brain,
            consolidator=consolidator,
            scheduler=scheduler,
            conversations=history,
        )
        server._project_workspace(
            NeuralEvent(
                kind=EventKind.BRAIN_REPLY_DELTA,
                lamp=SignalLamp.YELLOW,
                source="brain",
                payload={"session_id": "s1", "request_id": "r1", "thinking": "第一段思考；"},
            ),
            {"payload": {"session_id": "s1", "request_id": "r1", "thinking": "第一段思考；"}},
        )
        server._project_workspace(
            NeuralEvent(
                kind=EventKind.BRAIN_REPLY_DELTA,
                lamp=SignalLamp.YELLOW,
                source="brain",
                payload={"session_id": "s1", "request_id": "r1", "thinking": "第二段思考。"},
            ),
            {"payload": {"session_id": "s1", "request_id": "r1", "thinking": "第二段思考。"}},
        )
        server._project_workspace(
            NeuralEvent(
                kind=EventKind.BRAIN_REPLY,
                lamp=SignalLamp.YELLOW,
                source="brain",
                payload={"session_id": "s1", "request_id": "r1", "text": "最终答复", "reply_to": "r1"},
            ),
            {"payload": {"session_id": "s1", "request_id": "r1", "text": "最终答复", "reply_to": "r1"}},
        )
        self.assertEqual(turn.thinking_text, "第一段思考；第二段思考。")
        self.assertNotIn(("s1", "r1"), server._reply_thinking)
        displayed = server._display_turn(turn)
        self.assertEqual(displayed["thinking_text"], "第一段思考；第二段思考。")

    def test_records_parses_trailing_parenthetical_baseline_clauses(self) -> None:
        spec = _sales_spec()
        line = "华东本月销售额 120 万元，环比 +20%（上月 100 万元），同比 +50%（上年同月 80 万元）。[east.txt:L1]"
        parsed = list(records_mod.records(spec, "goal_report.md", line, source=False))
        self.assertEqual(
            [(r.entity, r.period, r.field, str(r.value)) for r in parsed],
            [
                ("华东", "本月", "number", "120"),
                ("华东", "本月", "mom", "20"),
                ("华东", "上月", "number", "100"),
                ("华东", "本月", "yoy", "50"),
                ("华东", "上年同月", "number", "80"),
            ],
        )
        self.assertEqual([line[r.start : r.end] for r in parsed], ["120", "+20", "100", "+50", "80"])

        wrong = "华东本月销售额 120 万元，环比 +20%（上月 99 万元）。[east.txt:L1]"
        wrong_parsed = list(records_mod.records(spec, "goal_report.md", wrong, source=False))
        self.assertEqual(wrong_parsed[2].period, "上月")
        self.assertEqual(str(wrong_parsed[2].value), "99")

    def test_peer_review_confirm_source_allows_guessed_filename_title_match(self) -> None:
        policy_text = "# 差旅报销规范\n- 一线城市住宿上限：800 元/晚\n"
        peer = _TaskProgress(
            Path("."), lambda _: None, "差旅报销规范.md", "查《差旅报销规范》", peer_review=True,
        )
        peer._read_excerpts["expense_policy.md"] = [policy_text]
        self.assertIn("已核对", peer.confirm_source("expense_policy.md", "一线城市住宿上限：800 元/晚"))
        self.assertTrue(peer.has_source)

        strict = _TaskProgress(
            Path("."), lambda _: None, "east.txt", "读 east.txt", peer_review=True,
        )
        strict._read_excerpts["other.txt"] = ["# east\n华东本月销售额 120 万元。\n"]
        with self.assertRaises(Exception):
            strict.confirm_source("other.txt", "华东本月销售额 120 万元。")

    def test_builtin_code_runtime_artifact_code_change_skips_worktree(self) -> None:
        runtime = MagicMock()
        runtime.run_task = AsyncMock(return_value=SubAgentRunOutput(True, "ok", exit_code=0))
        worktrees = MagicMock()
        worktrees.has_baseline.return_value = True
        code = BuiltinCodeRuntime(
            runtime, worktrees, Path("/tmp/ha-mock-ws"), Path("/tmp/ha-mock-ws/data/logs"),
            authorize=AsyncMock(return_value=True), on_artifacts=lambda *_: None,
        )
        ticket_artifact = OrganTicket(
            "t1", "organ_code_hands",
            "在 data/artifacts/calc.py 实现 fibonacci(n) 函数并运行验证",
            user_request="在 data/artifacts/calc.py 实现 fibonacci(n) 函数并运行验证",
            expected_result="code_change",
        )
        res1 = asyncio.run(code.run_ticket(ticket_artifact, ""))
        self.assertTrue(res1.success)
        worktrees.create_worktree.assert_not_called()
        self.assertIsNone(runtime.run_task.await_args.kwargs["workspace_override"])

        ticket_src = OrganTicket(
            "t2", "organ_code_hands",
            "修改 src/app.py 的启动逻辑",
            user_request="修改 src/app.py 的启动逻辑",
            expected_result="code_change",
        )
        asyncio.run(code.run_ticket(ticket_src, ""))
        worktrees.create_worktree.assert_called_once()

    def test_tool_preview_sanitization_and_feed_merge(self) -> None:
        raw = (
            "GET https://example.com/a?api_key=supersecret123&ok=1\n"
            "Authorization: Bearer abcdef1234567890\n"
            "OPENAI_API_KEY=sk-1234567890abcdef1234\n"
            "line=" + ("x" * 120)
        )
        cleaned = sanitize_tool_preview(raw, limit=180)
        self.assertNotIn("supersecret123", cleaned)
        self.assertNotIn("abcdef1234567890", cleaned)
        self.assertNotIn("sk-1234567890abcdef1234", cleaned)
        self.assertIn("[已脱敏]", cleaned)
        self.assertIn("已截断", cleaned)

        formatted = format_tool_input(
            "read_file_slice",
            {"rel_path": "/etc/passwd", "start_line": 1, "end_line": 10},
            Path("/tmp/ws"),
        )
        self.assertIn("[工作区外路径已隐藏]", formatted)
        self.assertIn("start_line: 1", formatted)

        item = ActiveTaskItem(task_id="t1", organ_id="o1", organ_name="检索专员", one_line_status="运行中")
        item.upsert_tool_step({
            "id": "call-1", "kind": "tool", "tool": "search", "title": "查看目录",
            "detail": "human_agent/core/bus", "status": "running", "ts": "2026-01-01T00:00:00Z",
            "input": "rel_path: human_agent/core/bus",
        })
        merged = item.upsert_tool_step({
            "id": "call-1", "kind": "tool", "tool": "search", "title": "查看目录",
            "detail": "", "status": "done", "ts": "2026-01-01T00:00:01Z",
            "output": "__init__.py\nnerve_bus.py", "duration_ms": 42,
        })
        self.assertEqual(merged["input"], "rel_path: human_agent/core/bus")
        self.assertEqual(merged["output"], "__init__.py\nnerve_bus.py")
        self.assertEqual(merged["duration_ms"], 42)
        projected = display_tool_step(merged, Path("/tmp/ws"))
        self.assertEqual(projected["input"], "rel_path: human_agent/core/bus")
        self.assertEqual(projected["output"], "__init__.py\nnerve_bus.py")
        self.assertEqual(projected["duration_ms"], 42)


if __name__ == "__main__":
    unittest.main()
