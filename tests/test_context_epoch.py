"""Tests for Sawtooth Epoch Context (no-LLM-compression, 20%->70% GC reset, KV-Cache stability)."""

from __future__ import annotations

import asyncio
import hashlib
import tempfile
import unittest
from pathlib import Path

from human_agent.adapters.llm.openai_compat.prompt_codec import build_epoch_messages_with_budget
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, SQLiteMemoryStore
from human_agent.contracts import (
    ActionType,
    ActiveTaskItem,
    BrainDecision,
    ContextWindowPolicy,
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
    ContextEpochManager,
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


class TestContextWindowPolicyAndFolding(unittest.TestCase):
    def test_policy_clamps_across_model_windows(self) -> None:
        p16 = ContextWindowPolicy(model_window=16000)
        self.assertEqual(p16.base_budget, 4000)
        self.assertGreaterEqual(p16.high_water, p16.base_budget * 2)
        self.assertEqual(p16.pinned_quota, 800)

        p32 = ContextWindowPolicy(model_window=32000)
        self.assertEqual(p32.base_budget, 6400)
        self.assertEqual(p32.high_water, 22400)
        self.assertEqual(p32.pinned_quota + p32.tail_quota + p32.ranked_quota, p32.base_budget)

        p128 = ContextWindowPolicy(model_window=128000)
        self.assertEqual(p128.base_budget, 20000)
        self.assertEqual(p128.high_water, 64000)

        p200 = ContextWindowPolicy(model_window=200000)
        self.assertEqual(p200.base_budget, 20000)
        self.assertEqual(p200.high_water, 64000)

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
        header = "【已回查挂载的背景上下文】"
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


class TestMemoryEngineEpochSelection(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SQLiteMemoryStore(Path(self.tmp.name) / "memory.db")
        self.addCleanup(self.store.close)
        self.engine = HippocampalMemoryEngine(self.store, project_key="demo")

    def test_three_slots_folding_chronological_order_and_omitted_index(self) -> None:
        # Turn 1: hard constraints + long payload
        self.engine.ingest_episode(
            session_id="s1",
            topic_id="s1::t1",
            user_text="记住必须统一使用万元单位，不要使用VendorX。请排查导出接口。",
            assistant_text="根因定位：ShardPool-B 存在 timeout_ms=4250 超时。" + (" 堆栈详情记录" * 160),
            artifact_paths=["docs/billing.md"],
            episode_id="ep_001",
            skip_milestone_compaction=True,
        )
        # Turns 2..20: noisy long exchanges
        for i in range(2, 21):
            self.engine.ingest_episode(
                session_id="s1",
                topic_id="s1::t1",
                user_text=f"第{i}轮讨论模块{i}的配置与监控指标",
                assistant_text=f"第{i}轮排查结论摘要。" + (f" 详细日志条目{i}" * 120),
                episode_id=f"ep_{i:03d}",
                skip_milestone_compaction=True,
            )

        policy = ContextWindowPolicy(model_window=16000)
        bundle = self.engine.select_epoch_context(
            session_id="s1",
            topic_id="s1::t1",
            query="整理本阶段汇报并核对费用单位",
            policy=policy,
        )

        # Slot 1: Turn 1 hard constraints survive all 20 turns
        constraints_joined = " ".join(bundle.working_state.constraints)
        self.assertIn("万元", constraints_joined)
        self.assertIn("VendorX", constraints_joined)
        # No destructive regex 40-char milestone compaction ran
        self.assertEqual(bundle.working_state.compacted_milestones, [])

        # Recent 2 turns (ep_019, ep_020) are verbatim (not folded)
        tail_texts = [t["content"] for t in bundle.hot_turns[-4:]]
        self.assertTrue(any("第20轮排查结论摘要" in txt and "已折叠约" not in txt for txt in tail_texts))
        self.assertTrue(any("第19轮排查结论摘要" in txt and "已折叠约" not in txt for txt in tail_texts))

        # Older long payloads were folded preserving mem://ep/ pointer
        self.assertTrue(bundle.folded_episode_ids)
        self.assertTrue(any("已折叠约" in t["content"] and "mem://ep/" in t["content"] for t in bundle.hot_turns))

        # Omitted index is bounded (<= 8 items and <= 240 tokens)
        self.assertLessEqual(len(bundle.omitted_index), policy.omitted_index_max_items)
        stub_tokens = sum(
            estimate_text_tokens(f"- mem://ep/{it.episode_id} | {it.age_hours:.0f}h | {it.label}")
            for it in bundle.omitted_index
        )
        self.assertLessEqual(stub_tokens, policy.omitted_index_max_tokens)
        self.assertTrue(all(it.episode_id != "ep_020" for it in bundle.omitted_index))

        # Chronological ordering: turn 20 must appear after turn 19
        idx19 = next(i for i, t in enumerate(bundle.hot_turns) if "第19轮讨论" in t["content"])
        idx20 = next(i for i, t in enumerate(bundle.hot_turns) if "第20轮讨论" in t["content"])
        self.assertLess(idx19, idx20)

    def test_cross_session_episodes_never_leak_into_native_hot_turns(self) -> None:
        self.engine.ingest_episode(
            session_id="s1",
            topic_id="s1::t1",
            user_text="周报关键字 Atlas 项目进度",
            assistant_text="收到 周报关键字 Atlas 已记录",
            episode_id="ep_s1_atlas",
            skip_milestone_compaction=True,
        )
        bundle = self.engine.select_epoch_context(
            session_id="s2",
            topic_id="s2::t_fresh",
            query="周报关键字 Boreal 项目进度",
            policy=ContextWindowPolicy(model_window=16000),
            recent_turns_fallback=[],
        )
        # Native hot_turns MUST stay empty for the fresh session
        self.assertEqual(bundle.hot_turns, [])
        # Cross-session episode is still available via background recent_episodes (with pointer)
        self.assertIn("ep_s1_atlas", [item.episode_id for item in bundle.recent_episodes])
        # And not duplicated inside omitted_index
        self.assertNotIn("ep_s1_atlas", [item.episode_id for item in bundle.omitted_index])


class TestEpochManagerAndPromptCodec(unittest.TestCase):
    def test_frozen_system_prefix_hash_and_native_roles(self) -> None:
        base_kwargs = dict(
            baseline_rules="保持简洁。",
            task_board=[ActiveTaskItem("t1", "organ_code_hands", "代码", "running")],
            lit_neurons=[],
            recent_turns=[
                {"role": "user", "content": "第一轮问题"},
                {"role": "assistant", "content": "第一轮答复"},
            ],
            current_input="请继续补充说明",
            context_epoch={"epoch_id": "epc_1", "epoch_event": "append"},
            omitted_index=[
                {"episode_id": "ep_old_1", "age_hours": 5.0, "label": "数据库选型", "artifact_paths": ["db.py"]},
            ],
        )
        snap_a = DesktopSnapshot(**base_kwargs, memory_fetch_available=False, recall_available=False)
        snap_b = DesktopSnapshot(
            **base_kwargs,
            memory_fetch_available=True,
            recall_available=True,
            available_peers=[
                PeerCandidate(
                    PeerProfile("peer_1", "法务助手", "审核合同"),
                    "legal",
                    0.9,
                    0.95,
                    "历史稳定",
                )
            ],
            recalled_notes=[RecalledContextItem(None, "笔记1", "已挂载摘录")],
        )
        msgs_a, _, _ = build_epoch_messages_with_budget(snap_a)
        msgs_b, _, _ = build_epoch_messages_with_budget(snap_b)

        hash_a = hashlib.sha256(msgs_a[0]["content"].encode("utf-8")).hexdigest()
        hash_b = hashlib.sha256(msgs_b[0]["content"].encode("utf-8")).hexdigest()
        self.assertEqual(hash_a, hash_b)

        # Native roles: system, user, assistant, tail user
        self.assertEqual([m["role"] for m in msgs_b], ["system", "user", "assistant", "user"])
        self.assertEqual(msgs_b[1]["content"], "第一轮问题")
        self.assertEqual(msgs_b[2]["content"], "第一轮答复")
        # Omitted index and recalled notes live in the tail user message
        self.assertIn("mem://ep/ep_old_1", msgs_b[-1]["content"])
        self.assertIn("数据库选型", msgs_b[-1]["content"])
        self.assertIn("已挂载摘录", msgs_b[-1]["content"])

    def test_epoch_manager_lifecycle_and_legacy_restore(self) -> None:
        policy = ContextWindowPolicy(model_window=16000)
        mgr = ContextEpochManager(policy)
        self.assertEqual(mgr.decide_action("t1"), "cold_start")
        mgr.begin_epoch("t1", event="cold_start", anchor_turns=[{"role": "user", "content": "hi"}], pinned_tokens=100)
        self.assertEqual(mgr.decide_action("t1"), "append")
        self.assertEqual(mgr.decide_action("t2"), "topic_switch")
        self.assertEqual(mgr.decide_action("t1", route_relation="revise_goal"), "revise_goal")
        # Push past high_water
        self.assertEqual(mgr.decide_action("t1", incoming_tokens=policy.high_water), "high_water_reset")

        # Export / restore roundtrip and empty/None compatibility
        exported = mgr.export_state()
        mgr2 = ContextEpochManager(policy)
        mgr2.restore_state(None)
        mgr2.restore_state({})
        mgr2.restore_state(exported)
        self.assertEqual(mgr2.active_turns("t1")[0]["content"], "hi")


class TestSupervisorEpochIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_append_only_prefix_and_high_water_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem_store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            graph_store = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(mem_store.close)
            self.addCleanup(graph_store.close)
            engine = HippocampalMemoryEngine(mem_store, project_key="proj")
            bus = NerveBus()
            llm = _RecordingLLM()
            policy = ContextWindowPolicy(
                model_window=8000,
                min_base_tokens=600,
                max_base_tokens=1000,
                min_high_water_tokens=1600,
                max_high_water_tokens=2000,
                payload_fold_tokens=200,
            )
            brain = SupervisorBrain(
                bus=bus,
                store=graph_store,
                llm=llm,
                memory_engine=engine,
                project_key="proj",
                context_epoch_mode="on",
                context_window_policy=policy,
            )

            events: list[dict] = []
            bus.tap(lambda e: events.append(e.payload) if e.kind == EventKind.DESKTOP_ASSEMBLED else None)

            async def send(req_id: str, text: str) -> None:
                await brain._process_user_message(NeuralEvent(
                    EventKind.USER_MESSAGE,
                    SignalLamp.GREEN,
                    "test",
                    {"text": text, "session_id": "s_epoch", "request_id": req_id},
                ))
                await brain.wait_for_memory_writes("s_epoch")

            # Turn 1: cold_start
            await send("r1", "请记住必须统一使用万元单位，不要使用旧接口。")
            self.assertEqual(llm.snapshots[-1].context_epoch["epoch_event"], "cold_start")
            msgs1, _, _ = build_epoch_messages_with_budget(llm.snapshots[-1], policy=policy)

            # Turn 2: append (system + prior history prefix unchanged)
            await send("r2", "继续说明刚才万元单位和导出模块的目录位置。")
            self.assertEqual(llm.snapshots[-1].context_epoch["epoch_event"], "append")
            msgs2, _, _ = build_epoch_messages_with_budget(llm.snapshots[-1], policy=policy)
            self.assertEqual(msgs1[0]["content"], msgs2[0]["content"])
            self.assertEqual(msgs2[1]["content"], "请记住必须统一使用万元单位，不要使用旧接口。")

            # Turn 3: huge reply pushes estimated_tokens >= high_water -> high_water_reset on turn 4
            llm.reply = "详细日志内容分析 " * 320
            await send("r3", "继续输出刚才导出模块的完整排查日志分析报告")
            llm.reply = "简短总结。"
            await send("r4", "继续核对一下刚才万元单位的要求是什么？")
            self.assertEqual(llm.snapshots[-1].context_epoch["epoch_event"], "high_water_reset")
            ws = llm.snapshots[-1].memory_context["working_state"]
            self.assertTrue(any("万元" in c for c in ws["constraints"]))
            self.assertEqual(events[-1]["context_epoch"]["epoch_event"], "high_water_reset")

    async def test_shadow_and_off_modes_preserve_legacy_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem_store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            graph_store = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(mem_store.close)
            self.addCleanup(graph_store.close)
            engine = HippocampalMemoryEngine(mem_store, project_key="proj")
            for mode in ("off", "shadow"):
                bus = NerveBus()
                llm = _RecordingLLM()
                brain = SupervisorBrain(
                    bus=bus, store=graph_store, llm=llm, memory_engine=engine,
                    project_key="proj", context_epoch_mode=mode,
                )
                await brain._process_user_message(NeuralEvent(
                    EventKind.USER_MESSAGE, SignalLamp.GREEN, "test",
                    {"text": "帮我看看当前状态", "session_id": f"s_{mode}", "request_id": f"r_{mode}"},
                ))
                await brain.wait_for_memory_writes(f"s_{mode}")
                snap = llm.snapshots[-1]
                self.assertIsNone(snap.context_epoch)
                if mode == "shadow":
                    self.assertIn("shadow_epoch_tokens", snap.memory_context["funnel"])
                else:
                    self.assertNotIn("shadow_epoch_tokens", snap.memory_context["funnel"])

    async def test_get_latest_memory_context_exposes_epoch_and_omitted_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mem_store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            graph_store = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(mem_store.close)
            self.addCleanup(graph_store.close)
            engine = HippocampalMemoryEngine(mem_store, project_key="proj")
            for i in range(1, 16):
                engine.ingest_episode(
                    session_id="s_api",
                    topic_id="s_api::t1",
                    user_text=f"第{i}轮任务讨论与约束说明",
                    assistant_text=f"第{i}轮结果。" + (" 详细日志数据记录" * 110),
                    artifact_paths=[f"docs/part_{i}.md"],
                    episode_id=f"ep_api_{i:02d}",
                    skip_milestone_compaction=True,
                )
            brain = SupervisorBrain(
                bus=NerveBus(),
                store=graph_store,
                llm=_RecordingLLM(),
                memory_engine=engine,
                project_key="proj",
                context_epoch_mode="on",
                context_window_policy=ContextWindowPolicy(model_window=16000),
            )
            brain._latest_memory_meta["s_api"] = ("s_api::t1", "总结当前进度")
            payload = brain.get_latest_memory_context("s_api")
            self.assertIsNotNone(payload)
            assert payload is not None
            self.assertEqual(payload["context_epoch_mode"], "on")
            self.assertIn("context_epoch", payload)
            self.assertEqual(payload["context_epoch"]["base_budget"], 4000)
            self.assertGreater(payload["context_epoch"]["high_water"], 4000)
            self.assertIsInstance(payload["omitted_index"], list)
            self.assertGreater(len(payload["folded_episode_ids"]), 0)
            if payload["omitted_index"]:
                self.assertIn("label", payload["omitted_index"][0])


if __name__ == "__main__":
    unittest.main()
