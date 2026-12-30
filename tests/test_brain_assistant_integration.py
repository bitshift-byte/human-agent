"""Tests for native brain manage_schedule closure, KV-cache stable prefix, and usage telemetry."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from openai.types.chat import ChatCompletion

from human_agent.adapters.llm.openai_compat import OpenAICompatClient
from human_agent.adapters.llm.openai_compat.prompt_codec import build_messages, build_tools, parse_response
from human_agent.adapters.memory_markdown import WorkspaceMemoryMarkdownBridge
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, SQLiteMemoryStore
from human_agent.channels.scheduler import UserScheduleManager
from human_agent.contracts import (
    ActivatedNode,
    ActiveTaskItem,
    ActionType,
    DesktopSnapshot,
    EventKind,
    NeuralEvent,
    Neuron,
    NeuronType,
    SignalLamp,
)
from human_agent.core.bus import NerveBus
from human_agent.core.memory import HippocampalMemoryEngine
from human_agent.core.supervisor import SupervisorBrain


class BrainAssistantIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_native_manage_schedule_create_list_pause_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = SQLiteGraphStore(root / "brain.db")
            mem_store = SQLiteMemoryStore(root / "memory.db")
            convs = db.open_conversations()
            bus = NerveBus()
            mgr = UserScheduleManager(db_path=root / "brain.db", bus=bus, conversations=convs)
            bridge = WorkspaceMemoryMarkdownBridge(
                base_dir=root / ".human-agent",
                graph_store=db,
                memory_engine=HippocampalMemoryEngine(mem_store),
            )
            bridge.write_and_sync("user", "# USER.md\n\n## 我的规则\n- 回答简洁\n")

            decisions = [
                ChatCompletion.model_validate({
                    "id": "cmp_c1", "object": "chat.completion", "created": 1, "model": "t",
                    "choices": [{
                        "index": 0, "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant", "content": None,
                            "tool_calls": [{
                                "id": "tc_1", "type": "function",
                                "function": {
                                    "name": "manage_schedule",
                                    "arguments": json.dumps({
                                        "operation": "create",
                                        "schedule_id": "friday_audit",
                                        "name": "周五巡检",
                                        "cron_expr": "0 17 * * 5",
                                        "prompt": "运行测试并汇总状态",
                                        "deliver_to_im": True,
                                    }),
                                },
                            }],
                        },
                    }],
                }),
                ChatCompletion.model_validate({
                    "id": "cmp_c2", "object": "chat.completion", "created": 1, "model": "t",
                    "choices": [{
                        "index": 0, "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant", "content": None,
                            "tool_calls": [{
                                "id": "tc_2", "type": "function",
                                "function": {
                                    "name": "manage_schedule",
                                    "arguments": json.dumps({"operation": "pause", "schedule_id": "friday_audit"}),
                                },
                            }],
                        },
                    }],
                }),
            ]

            class _SeqLLM:
                def __init__(self) -> None:
                    self.snapshots: list[DesktopSnapshot] = []

                async def decide(self, desktop: DesktopSnapshot):
                    self.snapshots.append(desktop)
                    msg = decisions.pop(0).choices[0].message
                    return parse_response(msg, desktop)

                async def review_organ_result(self, snapshot, packet):
                    return {"action": "deliver", "user_reply": packet.one_line_summary}

            llm = _SeqLLM()
            replies: list[str] = []

            async def _on_reply(ev: NeuralEvent) -> None:
                replies.append(str(ev.payload.get("text") or ""))

            bus.subscribe(EventKind.BRAIN_REPLY, _on_reply)
            brain = SupervisorBrain(bus=bus, store=db, llm=llm, conversations=convs)
            brain.set_user_schedules(mgr)
            brain.set_memory_markdown(bridge)
            bus.start()
            try:
                await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {
                    "session_id": "s_nat", "request_id": "r1", "text": "每周五五点帮我巡检并推送飞书",
                }))
                await bus.drain_until_idle()
                await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {
                    "session_id": "s_nat", "request_id": "r2", "text": "先把 friday_audit 暂停",
                }))
                await bus.drain_until_idle()

                self.assertEqual(len(llm.snapshots), 2)
                self.assertTrue(llm.snapshots[0].schedules_available)
                self.assertIn("回答简洁", llm.snapshots[0].pinned_user_profile)
                self.assertIn("manage_schedule", [t["function"]["name"] for t in build_tools(llm.snapshots[0])])

                items = mgr.list_schedules()
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0].schedule_id, "friday_audit")
                self.assertFalse(items[0].enabled)
                self.assertTrue(items[0].deliver_to_im)
                self.assertTrue(any("已创建定时任务" in r for r in replies))
                self.assertTrue(any("已暂停定时任务" in r for r in replies))
            finally:
                await mgr.stop()
                await brain.stop()
                await bus.stop()
                mem_store.close()
                db.close()

    def test_prompt_cache_stable_prefix_and_pinned_user_md(self) -> None:
        base_kwargs = dict(
            baseline_rules="始终实事求是",
            recent_turns=[{"role": "user", "content": "继续"}],
            current_input="检查仓库",
            available_organs=[
                {"organ_id": "organ_search_eyes", "display_name": "侦察眼", "core_summary": "只读查找"},
                {"organ_id": "organ_code_hands", "display_name": "代码手", "core_summary": "改代码与测试"},
            ],
            pinned_user_profile="- 语言：简洁中文\n- 代码检查先跑单测",
            schedules_available=True,
            memory_fetch_available=True,
        )
        snap1 = DesktopSnapshot(
            task_board=[],
            lit_neurons=[],
            **base_kwargs,
        )
        snap2 = DesktopSnapshot(
            task_board=[ActiveTaskItem("task_1", "organ_code_hands", "代码手", "正在执行 pytest")],
            lit_neurons=[
                ActivatedNode(
                    Neuron("habit_1", NeuronType.HABIT, "风格", ["风格"], "先给结论"),
                    energy=0.9, via_edges=[],
                ),
            ],
            **base_kwargs,
        )
        m1 = build_messages(snap1)
        m2 = build_messages(snap2)

        # Static system prefix (including pinned USER.md and sorted organs) must be byte-identical across volatile task changes
        self.assertEqual(m1[0]["content"], m2[0]["content"])
        self.assertIn("【用户长期画像（USER.md）】", m1[0]["content"])
        self.assertIn("- 语言：简洁中文", m1[0]["content"])
        self.assertNotIn("正在执行 pytest", m2[0]["content"])
        # Organ order in stable prefix is deterministic (organ_code_hands before organ_search_eyes)
        self.assertLess(m1[0]["content"].index("organ_code_hands"), m1[0]["content"].index("organ_search_eyes"))
        # Dynamic board & lit neurons reside in dynamic user message block
        self.assertIn("正在执行 pytest", m2[-1]["content"])
        self.assertIn("先给结论", m2[-1]["content"])

    async def test_openai_client_trace_emits_prefix_hash_and_cached_tokens(self) -> None:
        traces: list[dict] = []
        client = OpenAICompatClient(api_key="test-key", base_url="http://localhost:9999/v1", model="glm-test", on_trace=traces.append)
        fake_resp = SimpleNamespace(
            choices=[{
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "已了解，按中文规则处理。"},
            }],
            usage=SimpleNamespace(
                prompt_tokens=1000,
                completion_tokens=40,
                total_tokens=1040,
                prompt_tokens_details=SimpleNamespace(cached_tokens=800),
            ),
        )
        snap = DesktopSnapshot(
            baseline_rules="保持简洁",
            task_board=[],
            lit_neurons=[],
            recent_turns=[],
            current_input="你好",
            pinned_user_profile="- 语言：简洁中文",
        )
        with patch.object(client._client.chat.completions, "create", AsyncMock(return_value=fake_resp)):
            decision = await client.decide(snap)
        await client._async_http.aclose()

        self.assertEqual(decision.action, ActionType.REPLY_NOW)
        self.assertEqual(len(traces), 1)
        tr = traces[0]
        self.assertIn("prefix_hash", tr)
        self.assertGreater(tr["prefix_chars"], 0)
        self.assertEqual(tr["usage"]["cached_tokens"], 800)
        self.assertEqual(tr["usage"]["cache_hit_ratio"], 0.8)


if __name__ == "__main__":
    unittest.main()
