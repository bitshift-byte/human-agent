"""Tests for V3.0 「1+1+1」 Consciousness Frame policy, payload folding, budget arbitration, and prompt stability."""

from __future__ import annotations

import asyncio
import hashlib
import tempfile
import unittest
from pathlib import Path

from human_agent.adapters.llm.openai_compat.prompt_codec import build_consciousness_messages
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, SQLiteMemoryStore
from human_agent.contracts import (
    ActionType,
    ActiveTaskItem,
    BrainDecision,
    ConsciousnessFramePolicy,
    DesktopSnapshot,
    EventKind,
    NeuralEvent,
    PeerCandidate,
    PeerProfile,
    RecalledContextItem,
    SignalLamp,
    estimate_text_tokens,
)
from human_agent.core.bus import NerveBus
from human_agent.core.memory import HippocampalMemoryEngine, mask_large_payload
from human_agent.core.supervisor import (
    ContextBudgetArbiter,
    ContextSection,
    SupervisorBrain,
    enforce_total_window_budget,
)


class _RecordingLLM:
    provider_name = "recording-test"
    review_enabled = False

    def __init__(self) -> None:
        self.snapshots: list[DesktopSnapshot] = []
        self.reply = "好的，已收到并记下。"

    async def decide(self, desktop: DesktopSnapshot) -> BrainDecision:
        self.snapshots.append(desktop)
        return BrainDecision(ActionType.REPLY_NOW, self.reply)


class TestConsciousnessFramePolicyAndFolding(unittest.TestCase):
    def test_policy_targets_constant_2k_frame(self) -> None:
        p = ConsciousnessFramePolicy(model_window=32000)
        self.assertEqual(p.target_frame_tokens, 2000)
        self.assertEqual(p.echoic_max_turns, 2)
        self.assertLessEqual(p.echoic_cap_tokens, 500)
        self.assertGreaterEqual(p.associative_cap_tokens, 1000)
        self.assertGreaterEqual(p.invariants_cap_tokens, 300)

    def test_mask_large_payload_preserves_head_tail_artifacts_and_pointer(self) -> None:
        short, folded_short = mask_large_payload("这是一段短文本", "ep_short", threshold_tokens=500)
        self.assertFalse(folded_short)
        self.assertEqual(short, "这是一段短文本")

        head_marker = "HEADER-START-报告摘要开头"
        tail_marker = "CONCLUSION-END-最终结论timeout_ms=4250"
        body = head_marker + (" 中间详细排查日志内容" * 180) + tail_marker
        folded_text, did_fold = mask_large_payload(
            body, "ep_long_01", ["data/report.md", "logs/shard.log"], threshold_tokens=500,
        )
        self.assertTrue(did_fold)
        self.assertLess(estimate_text_tokens(folded_text), estimate_text_tokens(body))
        self.assertIn(head_marker, folded_text)
        self.assertIn(tail_marker, folded_text)
        self.assertIn("data/report.md", folded_text)
        self.assertIn('memory_fetch("mem://ep/ep_long_01")', folded_text)


class TestItemLevelBudgetAndTotalWindowGate(unittest.TestCase):
    def test_item_level_partial_admission_for_recalled_notes(self) -> None:
        items = tuple(f"- [笔记{i}] " + ("重要细节" * 22) for i in range(4))
        header = "【慢通道已展开原文/回查上下文】"
        sections = [
            ContextSection("task_board", 100, "【任务】\n- t1", required=True),
            ContextSection("recalled_notes", 75, "\n".join((header, *items)), items=items, header=header),
        ]
        result = ContextBudgetArbiter(max_tokens=190).arbitrate(sections)
        self.assertIn("recalled_notes", result.truncated_names)
        self.assertNotIn("recalled_notes", result.dropped_names)
        kept = next(s.content for s in result.sections if s.name == "recalled_notes")
        self.assertIn("笔记0", kept)
        self.assertIn("已按预算省略", kept)

    def test_total_window_gate_degrades_gracefully_for_small_window(self) -> None:
        huge = "用户粘贴的长日志 " + ("ERROR line detail 1234567890 " * 900)
        messages = [
            {"role": "system", "content": "系统规则"},
            {"role": "user", "content": "旧提问 " + ("x" * 2000)},
            {"role": "assistant", "content": "旧回答 " + ("y" * 2000)},
            {"role": "user", "content": huge},
        ]
        gated, info = enforce_total_window_budget(
            messages, model_window=4000, output_reserve=800, tools_tokens=200,
        )
        self.assertTrue(info["degraded"])
        self.assertLessEqual(info["total_tokens"], info["max_input"])
        self.assertTrue(info["truncated_current"])
        self.assertIn("用户粘贴的长日志", gated[-1]["content"])
        self.assertIn("已按模型窗口上限截断", gated[-1]["content"])


class TestConsciousnessPromptStability(unittest.TestCase):
    def test_system_prefix_is_stable_across_dynamic_turn_flags(self) -> None:
        snap_a = DesktopSnapshot(
            baseline_rules="底线规矩",
            task_board=[],
            lit_neurons=[],
            recent_turns=[{"role": "user", "content": "你好"}, {"role": "assistant", "content": "你好！"}],
            current_input="请总结当前项目进展",
            available_organs=[{"organ_id": "organ_search_eyes", "display_name": "检索专员", "core_summary": "只读检索"}],
            available_peers=[],
            recalled_notes=[],
        )
        snap_b = DesktopSnapshot(
            baseline_rules="底线规矩",
            task_board=[ActiveTaskItem("t1", "organ_search_eyes", "检索专员", "运行中")],
            lit_neurons=[],
            recent_turns=[
                {"role": "user", "content": "你好"},
                {"role": "assistant", "content": "你好！"},
                {"role": "user", "content": "请总结当前项目进展"},
                {"role": "assistant", "content": "已完成。"},
            ],
            current_input="把它改短一点",
            available_organs=[{"organ_id": "organ_search_eyes", "display_name": "检索专员", "core_summary": "只读检索"}],
            available_peers=[PeerCandidate(PeerProfile("p1", "法务同伴", "合规"), "legal", 0.9, 0.9, "高口碑", 1.0)],
            recalled_notes=[RecalledContextItem(None, "历史摘录", "核心结论")],
        )
        msgs_a, _, _ = build_consciousness_messages(snap_a)
        msgs_b, _, _ = build_consciousness_messages(snap_b)
        hash_a = hashlib.sha256(msgs_a[0]["content"].encode("utf-8")).hexdigest()
        hash_b = hashlib.sha256(msgs_b[0]["content"].encode("utf-8")).hexdigest()
        self.assertEqual(hash_a, hash_b)


class TestSupervisorConsciousnessFrameLoop(unittest.IsolatedAsyncioTestCase):
    async def test_supervisor_keeps_echoic_buffer_bounded_and_exposes_frame_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph_store = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(graph_store.close)
            mem_store = graph_store.open_memory()
            engine = HippocampalMemoryEngine(mem_store, project_key="proj")
            bus = NerveBus()
            llm = _RecordingLLM()
            policy = ConsciousnessFramePolicy(model_window=16000)
            brain = SupervisorBrain(
                bus=bus, store=graph_store, llm=llm, memory_engine=engine,
                project_key="proj", frame_policy=policy,
            )
            events: list[dict] = []
            bus.subscribe(EventKind.DESKTOP_ASSEMBLED, lambda ev: events.append(ev.payload))

            for idx in range(5):
                await brain._process_user_message(NeuralEvent(
                    EventKind.USER_MESSAGE, SignalLamp.GREEN, "test",
                    {"text": f"第 {idx + 1} 轮讨论：围绕结算模块优化缓存策略。", "session_id": "s1", "request_id": f"req_{idx}"},
                ))
                await brain.wait_for_memory_writes("s1")

            latest_snap = llm.snapshots[-1]
            self.assertIsNotNone(latest_snap.consciousness_frame)
            # Echoic buffer never snowballs beyond 2 exchanges (4 messages)
            self.assertLessEqual(len(latest_snap.recent_turns), 4)
            frame_budget = latest_snap.consciousness_frame["budget"]
            self.assertLessEqual(frame_budget["used_total"], 2500)

            payload = brain.get_latest_memory_context("s1")
            self.assertIsNotNone(payload)
            assert payload is not None
            self.assertEqual(payload["brain_mode"], "associative_v3")
            self.assertIn("consciousness_frame", payload)
            self.assertIn("unified_graph", payload)


if __name__ == "__main__":
    unittest.main()
