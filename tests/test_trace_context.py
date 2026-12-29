"""Unit and integration tests for lightweight Trace/Span context, propagation, stats, and API routes."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from human_agent.adapters.telemetry.file_logger import TelemetryLogger
from human_agent.contracts import (
    ActiveTaskItem,
    ChatTurn,
    EventKind,
    NeuralEvent,
    OrganTicket,
    SignalLamp,
    bind_trace,
    current_trace,
    format_trace_tag,
    new_span_id,
    new_trace_id,
    trace_span,
)
from human_agent.core.bus import NerveBus
from human_agent.core.evaluation import build_trace_tree, group_events_into_traces, summarize_traces
from human_agent.core.supervisor.approval_helpers import stamp_ticket_trace, ticket_trace_context
from human_agent.dashboard.api.traces import handle_trace_routes, read_tail_events


class _FakeWriter:
    def __init__(self) -> None:
        self.buffer = bytearray()

    def write(self, data: bytes) -> None:
        self.buffer.extend(data)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        return None

    def response(self) -> tuple[int, dict]:
        head, _, body = self.buffer.partition(b"\r\n\r\n")
        status_line = head.decode("utf-8").splitlines()[0]
        code = int(status_line.split()[1])
        return code, json.loads(body.decode("utf-8"))


class TestTraceContext(unittest.TestCase):
    def test_span_nesting_and_exception_reset(self) -> None:
        self.assertIsNone(current_trace())
        with trace_span() as root:
            self.assertEqual(len(root.trace_id), 32)
            self.assertEqual(len(root.span_id), 16)
            self.assertEqual(root.parent_span_id, "")
            with trace_span() as child:
                self.assertEqual(child.trace_id, root.trace_id)
                self.assertEqual(child.parent_span_id, root.span_id)
                self.assertNotEqual(child.span_id, root.span_id)
                with self.assertRaises(RuntimeError):
                    with trace_span() as grandchild:
                        self.assertEqual(grandchild.parent_span_id, child.span_id)
                        raise RuntimeError("boom")
                self.assertEqual(current_trace(), child)
            self.assertEqual(current_trace(), root)
        self.assertIsNone(current_trace())

    def test_neural_event_auto_stamp_and_stream_reuse(self) -> None:
        root_ev = NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "web", {"text": "hi"})
        self.assertEqual(len(root_ev.trace_id), 32)
        self.assertEqual(len(root_ev.span_id), 16)
        self.assertEqual(root_ev.parent_span_id, "")
        as_dict = root_ev.to_dict()
        self.assertEqual(as_dict["trace_id"], root_ev.trace_id)
        self.assertEqual(as_dict["span_id"], root_ev.span_id)
        self.assertEqual(as_dict["parent_span_id"], "")

        with bind_trace(root_ev.trace_id, root_ev.span_id):
            delta1 = NeuralEvent(EventKind.BRAIN_REPLY_DELTA, SignalLamp.GREEN, "llm", {"text": "a"})
            delta2 = NeuralEvent(EventKind.ORGAN_STREAM, SignalLamp.GREEN, "organ", {"delta": "b"})
            self.assertEqual(delta1.trace_id, root_ev.trace_id)
            self.assertEqual(delta1.span_id, root_ev.span_id)
            self.assertEqual(delta2.trace_id, root_ev.trace_id)
            self.assertEqual(delta2.span_id, root_ev.span_id)

        tag = format_trace_tag(root_ev.trace_id, "1122334455667788", "aabbccddeeff0011")
        self.assertEqual(tag, f"[t:{root_ev.trace_id[:8]} s:11223344<-aabbccdd]")
        self.assertEqual(format_trace_tag("", ""), "")

    def test_legacy_chat_turn_without_trace_loads_cleanly(self) -> None:
        raw = {
            "session_id": "s1",
            "request_id": "r1",
            "user_text": "hello",
            "created_at": "2026-12-01T00:00:00+00:00",
            "sequence": 1,
            "status": "replied",
            "replies": [{"event_id": "e1", "text": "hi", "created_at": "2026-12-01T00:00:01+00:00", "lamp": "yellow"}],
            "tasks": [{"task_id": "t1", "organ_id": "o1", "organ_name": "专员", "one_line_status": "done"}],
            "approvals": [{
                "task_id": "a1", "organ_name": "专员", "user_request": "hello",
                "instruction": "ls", "reason": "check", "created_at": "2026-12-01T00:00:01+00:00",
            }],
        }
        turn = ChatTurn.from_dict(raw)
        self.assertEqual(turn.trace_id, "")
        self.assertEqual(turn.root_span_id, "")
        self.assertEqual(turn.replies[0].trace_id, "")
        self.assertEqual(turn.tasks[0].trace_id, "")
        self.assertEqual(turn.approvals[0].trace_id, "")

    def test_ticket_trace_helpers(self) -> None:
        with trace_span() as parent:
            t0 = OrganTicket("t1", "organ_code_hands", "do work")
            t1 = stamp_ticket_trace(t0, new_span=True)
            self.assertEqual(t1.trace_id, parent.trace_id)
            self.assertEqual(t1.parent_span_id, parent.span_id)
            self.assertNotEqual(t1.span_id, parent.span_id)
        self.assertIsNone(current_trace())
        with ticket_trace_context(t1):
            ctx = current_trace()
            self.assertIsNotNone(ctx)
            self.assertEqual(ctx.trace_id, t1.trace_id)
            self.assertEqual(ctx.span_id, t1.span_id)
            self.assertEqual(ctx.parent_span_id, t1.parent_span_id)

    def test_telemetry_logger_writes_trace_fields_and_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logger = TelemetryLogger(Path(tmp), echo_console=False)
            tid, sid = new_trace_id(), new_span_id()
            ev = NeuralEvent(
                EventKind.USER_MESSAGE, SignalLamp.YELLOW, "web", {"text": "检查日志"},
                trace_id=tid, span_id=sid,
            )
            logger._on_event(ev)
            jsonl_line = json.loads(logger.jsonl_path.read_text(encoding="utf-8").strip())
            self.assertEqual(jsonl_line["trace_id"], tid)
            self.assertEqual(jsonl_line["span_id"], sid)
            text_log = logger.text_log_path.read_text(encoding="utf-8")
            self.assertIn(f"[t:{tid[:8]} s:{sid[:8]}]", text_log)


class TestConcurrentNerveBusTrace(unittest.IsolatedAsyncioTestCase):
    async def test_interleaved_sessions_never_cross_trace_ids(self) -> None:
        bus = NerveBus()
        seen: dict[str, list[tuple[str, str, str]]] = {}

        async def handle_user(event: NeuralEvent) -> None:
            sid = event.payload["session_id"]
            with trace_span() as child:
                await asyncio.sleep(0.01 if sid == "s1" else 0.002)
                follow = NeuralEvent(EventKind.BRAIN_REPLY, SignalLamp.YELLOW, "supervisor", {"session_id": sid, "text": "ok"})
                seen.setdefault(sid, []).append((event.trace_id, follow.trace_id, follow.parent_span_id))
                self.assertEqual(follow.span_id, child.span_id)

        bus.subscribe(EventKind.USER_MESSAGE, handle_user, conversation=True)
        bus.start()
        try:
            t1, t2 = new_trace_id(), new_trace_id()
            e1 = NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "web", {"session_id": "s1", "request_id": "r1"}, trace_id=t1)
            e2 = NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "web", {"session_id": "s2", "request_id": "r2"}, trace_id=t2)
            await bus.publish(e1)
            await bus.publish(e2)
            await bus.drain_until_idle(timeout=2.0)
        finally:
            await bus.stop()

        self.assertEqual(seen["s1"], [(t1, t1, e1.span_id)])
        self.assertEqual(seen["s2"], [(t2, t2, e2.span_id)])


class TestTraceStatsAndRoutes(unittest.IsolatedAsyncioTestCase):
    def _sample_events(self, trace_id: str) -> list[dict]:
        return [
            {
                "event_id": "e1", "kind": "user_message", "lamp": "yellow", "source": "web",
                "trace_id": trace_id, "span_id": "root0001", "parent_span_id": "",
                "created_at": "2026-12-28T10:00:00+00:00",
                "payload": {"session_id": "s1", "request_id": "r1", "text": "帮我跑测试"},
            },
            {
                "event_id": "e2", "kind": "neuron_activated", "lamp": "green", "source": "activator",
                "trace_id": trace_id, "span_id": "act00001", "parent_span_id": "root0001",
                "created_at": "2026-12-28T10:00:00.050+00:00",
                "payload": {"session_id": "s1", "request_id": "r1", "elapsed_ms": 18.5, "seed_ids": ["n1"]},
            },
            {
                "event_id": "e3", "kind": "llm_trace", "lamp": "green", "source": "llm_adapter",
                "trace_id": trace_id, "span_id": "llm00001", "parent_span_id": "root0001",
                "created_at": "2026-12-28T10:00:00.500+00:00",
                "payload": {
                    "session_id": "s1", "request_id": "r1", "model": "test-model", "latency_ms": 420.0,
                    "parsed_action": "dispatch_organ", "target_organ": "organ_code_hands",
                    "usage": {"input_tokens": 1000, "output_tokens": 200, "cached_tokens": 400, "total_tokens": 1200},
                },
            },
            {
                "event_id": "e4", "kind": "spinal_hold", "lamp": "red", "source": "spinal_guard",
                "trace_id": trace_id, "span_id": "hold0001", "parent_span_id": "llm00001",
                "created_at": "2026-12-28T10:00:01+00:00",
                "payload": {"session_id": "s1", "request_id": "r1", "task_id": "t1", "matched_rule": "tool_shell"},
            },
            {
                "event_id": "e5", "kind": "spinal_released", "lamp": "green", "source": "spinal_guard",
                "trace_id": trace_id, "span_id": "rel00001", "parent_span_id": "hold0001",
                "created_at": "2026-12-28T10:00:03+00:00",
                "payload": {"session_id": "s1", "request_id": "r1", "task_id": "t1", "approved": True},
            },
            {
                "event_id": "e6", "kind": "organ_result", "lamp": "yellow", "source": "organ_code_hands",
                "trace_id": trace_id, "span_id": "org00001", "parent_span_id": "rel00001",
                "created_at": "2026-12-28T10:00:05+00:00",
                "payload": {
                    "session_id": "s1", "request_id": "r1", "task_id": "t1", "organ_id": "organ_code_hands",
                    "success": True,
                    "task": {
                        "task_id": "t1", "organ_id": "organ_code_hands", "organ_name": "代码专员", "status": "completed",
                        "feed": [{
                            "id": "f1", "kind": "tool", "tool": "command", "title": "执行命令",
                            "detail": "pytest", "status": "done", "duration_ms": 800, "ts": "2026-12-28T10:00:04+00:00",
                        }],
                    },
                },
            },
            {
                "event_id": "e7", "kind": "event", "lamp": "green", "source": "orphan_src",
                "trace_id": trace_id, "span_id": "orp00001", "parent_span_id": "missing_parent",
                "created_at": "2026-12-28T10:00:05.100+00:00",
                "payload": {"session_id": "s1", "request_id": "r1"},
            },
            {
                "event_id": "e8", "kind": "brain_reply", "lamp": "yellow", "source": "supervisor",
                "trace_id": trace_id, "span_id": "rep00001", "parent_span_id": "root0001",
                "created_at": "2026-12-28T10:00:05.200+00:00",
                "payload": {"session_id": "s1", "request_id": "r1", "text": "测试全部通过"},
            },
        ]

    def test_build_tree_and_summarize_stats(self) -> None:
        tid = "a" * 32
        tree = build_trace_tree(self._sample_events(tid))
        self.assertEqual(tree["trace_id"], tid)
        self.assertEqual(tree["summary"]["approval_count"], 2)
        self.assertEqual(tree["summary"]["tool_calls"], 1)
        self.assertEqual(tree["summary"]["tokens"]["total_tokens"], 1200)
        self.assertGreater(tree["summary"]["total_duration_ms"], 5000.0)
        # Orphan span must be reattached to root instead of dropped.
        root_child_ids = {c["span_id"] for c in tree["root"]["children"]}
        self.assertIn("orp00001", root_child_ids)

        # Tool feed item mounted under organ span.
        def find_span(node: dict, sid: str) -> dict | None:
            if node["span_id"] == sid:
                return node
            for child in node["children"]:
                if (hit := find_span(child, sid)) is not None:
                    return hit
            return None

        organ_node = find_span(tree["root"], "org00001")
        self.assertIsNotNone(organ_node)
        self.assertEqual(organ_node["children"][0]["kind"], "tool")

        # Legacy fallback from turn dict without JSONL events.
        legacy = build_trace_tree([], turn={
            "session_id": "s-old", "request_id": "r-old", "user_text": "老对话",
            "created_at": "2026-12-01T00:00:00+00:00", "status": "replied",
            "metrics": {"model": "m1", "elapsed_ms": 120, "total_tokens": 50},
            "tasks": [], "approvals": [], "replies": [],
        })
        self.assertTrue(legacy["trace_id"].startswith("legacy:"))

        stats = summarize_traces([tree["summary"], legacy["summary"]])
        self.assertEqual(stats["trace_count"], 2)
        self.assertEqual(stats["tokens"]["total_tokens"], 1250)
        self.assertEqual(stats["tokens"]["cache_hit_ratio"], 0.4)
        self.assertGreater(stats["latency_ms"]["p95"], 0)
        self.assertEqual(stats["organs"][0]["organ_id"], "organ_code_hands")

    async def test_trace_routes_handle_corrupt_lines_and_boundaries(self) -> None:
        tid = "b" * 32
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp)
            jsonl = logs_dir / "neural_events.jsonl"
            lines = [json.dumps(ev, ensure_ascii=False) for ev in self._sample_events(tid)]
            lines.insert(1, "{corrupt json line")
            jsonl.write_text("\n".join(lines) + "\n", encoding="utf-8")

            loaded = read_tail_events(jsonl)
            self.assertEqual(len(loaded), 8)

            fake_server = SimpleNamespace(
                _logs_dir=logs_dir,
                _history=None,
                _display_turn=lambda t: t.to_dict(),
            )

            w = _FakeWriter()
            handled = await handle_trace_routes(fake_server, w, "GET", "/api/traces", {"session_id": ["s1"]})
            self.assertTrue(handled)
            code, payload = w.response()
            self.assertEqual(code, 200)
            self.assertEqual(len(payload["traces"]), 1)
            self.assertEqual(payload["stats"]["trace_count"], 1)

            w2 = _FakeWriter()
            await handle_trace_routes(fake_server, w2, "GET", f"/api/traces/{tid}", {})
            code2, payload2 = w2.response()
            self.assertEqual(code2, 200)
            self.assertEqual(payload2["trace_id"], tid)

            w3 = _FakeWriter()
            await handle_trace_routes(fake_server, w3, "GET", "/api/traces/not-exist", {})
            code3, _ = w3.response()
            self.assertEqual(code3, 404)

            w4 = _FakeWriter()
            await handle_trace_routes(fake_server, w4, "GET", "/api/traces/bad$id!", {})
            code4, _ = w4.response()
            self.assertEqual(code4, 400)

            w5 = _FakeWriter()
            await handle_trace_routes(fake_server, w5, "GET", "/api/traces/by-turn", {"session_id": ["s1"], "request_id": ["r1"]})
            code5, payload5 = w5.response()
            self.assertEqual(code5, 200)
            self.assertEqual(payload5["trace_id"], tid)

    def test_root_span_reconciles_running_dispatch_when_child_fails(self) -> None:
        tid = "c" * 32
        events = [
            {
                "event_id": "e1", "kind": "user_message", "lamp": "yellow", "source": "web_dashboard",
                "payload": {"text": "修复这些bug", "session_id": "s1", "request_id": "r1"},
                "created_at": "2026-12-28T13:00:19+00:00", "trace_id": tid, "span_id": "root0001", "parent_span_id": "",
            },
            {
                "event_id": "e2", "kind": "organ_dispatch", "lamp": "green", "source": "supervisor",
                "payload": {
                    "task_id": "t1", "organ_id": "organ_code_hands", "organ_name": "代码专员",
                    "status": "running", "session_id": "s1", "request_id": "r1",
                },
                "created_at": "2026-12-28T13:01:18+00:00", "trace_id": tid, "span_id": "root0001", "parent_span_id": "",
            },
            {
                "event_id": "e2b", "kind": "brain_reply", "lamp": "yellow", "source": "supervisor",
                "payload": {"text": "先处理。", "session_id": "s1", "request_id": "r1"},
                "created_at": "2026-12-28T13:01:18+00:00", "trace_id": tid, "span_id": "root0001", "parent_span_id": "",
            },
            {
                "event_id": "e3", "kind": "organ_result", "lamp": "red", "source": "organ_code_hands",
                "payload": {
                    "task_id": "t1", "organ_id": "organ_code_hands", "success": False,
                    "task": {"task_id": "t1", "organ_id": "organ_code_hands", "organ_name": "代码专员", "status": "running"},
                    "session_id": "s1", "request_id": "r1",
                },
                "created_at": "2026-12-28T13:01:18+00:00", "trace_id": tid, "span_id": "child001", "parent_span_id": "root0001",
            },
            {
                "event_id": "e4", "kind": "organ_progress", "lamp": "green", "source": "organ_code_hands",
                "payload": {
                    "task": {"task_id": "t1", "organ_id": "organ_code_hands", "organ_name": "代码专员", "status": "failed"},
                    "session_id": "s1", "request_id": "r1",
                },
                "created_at": "2026-12-28T13:01:26+00:00", "trace_id": tid, "span_id": "grand001", "parent_span_id": "child001",
            },
        ]
        tree = build_trace_tree(events)
        root = tree["root"]
        self.assertEqual(root["status"], "error")
        self.assertEqual(root["attributes"]["status"], "failed")
        self.assertEqual(root["children"][0]["status"], "error")
        self.assertEqual(tree["summary"]["status"], "error")
