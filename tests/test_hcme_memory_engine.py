"""5-Dimension Benchmark & Regression Suite for HCME v2 (Hippocampal-Cortical Memory Engine)."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from openai.types.chat import ChatCompletion

from human_agent.adapters.embedding.hybrid_embedder import HybridEmbeddingProvider
from human_agent.adapters.llm.openai_compat.prompt_codec import build_messages, build_tools, parse_response
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, SQLiteMemoryStore
from human_agent.contracts import (
    ActionType, BrainDecision, DesktopSnapshot, EventKind, NeuralEvent, SignalLamp,
)
from human_agent.core.bus import NerveBus
from human_agent.core.memory import HippocampalMemoryEngine
from human_agent.core.supervisor import SupervisorBrain


def _iso_hours_ago(hours: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


class HCMEv2BenchmarkTest(unittest.TestCase):
    def test_dimension_1_long_horizon_pointer_preserving_compaction(self) -> None:
        """30-turn single-topic fidelity: turn-1 constraints & exact file paths survive compaction with mem://ep pointers."""
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            engine = HippocampalMemoryEngine(
                store=store,
                embedder=HybridEmbeddingProvider(),
                project_key="human-agent",
            )

            # Turn 1 establishes critical constraints, decision, and exact file path
            ep1 = engine.ingest_episode(
                session_id="s1",
                topic_id="topic-refactor",
                sequence=1,
                user_text="必须保持单机 SQLite 存储，决定修改 `human_agent/core/memory/engine.py` 实现分页。",
                assistant_text="收到，已记录约束并开始围绕 `human_agent/core/memory/engine.py` 调整。",
                artifact_paths=["human_agent/core/memory/engine.py"],
            )

            # Interleave 29 debugging/implementation turns to force multiple compactions
            for seq in range(2, 31):
                engine.ingest_episode(
                    session_id="s1",
                    topic_id="topic-refactor",
                    sequence=seq,
                    user_text=f"第 {seq} 轮调试日志：检查第 {seq} 个测试用例的边界输入输出和缓存清理。",
                    assistant_text=f"第 {seq} 轮已完成校验并更新状态，确认无语法或类型错误。" * 3,
                )

            bundle = engine.assemble_context(
                session_id="s1",
                topic_id="topic-refactor",
                query="继续完成分页逻辑",
            )
            ws = bundle.working_state
            self.assertTrue(any("必须保持单机 SQLite 存储" in c for c in ws.constraints))
            self.assertTrue(any("human_agent/core/memory/engine.py" in a for a in ws.key_artifacts))
            self.assertTrue(any(d.get("episode_id") == ep1.episode_id for d in ws.decisions))
            # V3.0 replaces lossy milestone compaction with constant-budget Consciousness Frame
            self.assertIsNotNone(bundle.consciousness_frame)
            assert bundle.consciousness_frame is not None
            self.assertLessEqual(len(bundle.hot_turns), 4)
            self.assertLessEqual(bundle.consciousness_frame.budget.used_total, 2500)

            # Lossless pointer fetch restores exact turn-1 text
            fetched = engine.fetch_episode(f"mem://ep/{ep1.episode_id}")
            self.assertIsNotNone(fetched)
            assert fetched is not None
            self.assertIn("human_agent/core/memory/engine.py", fetched.user_text)

            # Echoic buffer stays strictly bounded well within budget
            self.assertLessEqual(bundle.budget.zone_e_tokens, 600)
            store.close()

    def test_dimension_2_72h_cross_session_auto_prerecall_and_recency_decay(self) -> None:
        """Cross-session 72h episodes auto-populate Zone C and outrank stale 20-day-old episodes."""
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            engine = HippocampalMemoryEngine(store=store, embedder=HybridEmbeddingProvider(), project_key="human-agent")

            # Stale episode from 20 days ago
            ep_old = engine.ingest_episode(
                session_id="sess-old",
                topic_id="topic-old",
                sequence=1,
                user_text="前端工作台架构评审：讨论了审批卡片和 Diff 展示方案。",
                assistant_text="20 天前的旧结论：暂定保持纯文本展示。",
                created_at=_iso_hours_ago(20 * 24),
            )
            # Recent episode from 24 hours ago (same project, different session)
            ep_recent = engine.ingest_episode(
                session_id="sess-yesterday",
                topic_id="topic-yesterday",
                sequence=1,
                user_text="前端工作台架构评审：必须升级 DiffViewer 并支持按文件折叠。",
                assistant_text="昨天已定下 DiffViewer 按文件折叠与双栏行号方案。",
                created_at=_iso_hours_ago(24),
            )

            # New session today without mentioning "昨天"
            bundle = engine.assemble_context(
                session_id="sess-today",
                topic_id="topic-today",
                query="前端工作台 DiffViewer 怎么继续优化？",
            )
            recalled_ids = [item.episode_id for item in bundle.recent_episodes]
            self.assertIn(ep_recent.episode_id, recalled_ids)
            if ep_old.episode_id in recalled_ids:
                recent_score = next(i.score for i in bundle.recent_episodes if i.episode_id == ep_recent.episode_id)
                old_score = next(i.score for i in bundle.recent_episodes if i.episode_id == ep_old.episode_id)
                self.assertGreater(recent_score, old_score)
            store.close()

    def test_dimension_3_bitemporal_invalidate_not_delete(self) -> None:
        """Bi-temporal facts soft-invalidate superseded choices instead of overwriting or mixing conflicts."""
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            engine = HippocampalMemoryEngine(store=store, embedder=HybridEmbeddingProvider(), project_key="human-agent")

            # Day 1: choose Docker
            engine.ingest_episode(
                session_id="s-day1",
                topic_id="t-sandbox",
                sequence=1,
                user_text="我们决定沙箱采用 Docker 容器执行命令。",
                assistant_text="已记录采用 Docker。",
                created_at=_iso_hours_ago(48),
            )
            # Day 2: switch to Native Seatbelt
            engine.ingest_episode(
                session_id="s-day2",
                topic_id="t-sandbox",
                sequence=2,
                user_text="改用原生 Seatbelt 沙箱，去Docker方案。",
                assistant_text="已切换为原生 Seatbelt。",
                created_at=_iso_hours_ago(12),
            )

            active_facts = engine.query_facts(include_historical=False)
            active_texts = [f.fact_text for f in active_facts if "uses_sandbox" == f.relation]
            self.assertEqual(len(active_texts), 1)
            self.assertIn("native", active_texts[0])

            all_facts = engine.query_facts(include_historical=True)
            superseded = [f for f in all_facts if f.relation == "uses_sandbox" and f.valid_until is not None]
            self.assertEqual(len(superseded), 1)
            self.assertIn("docker", superseded[0].fact_text)
            self.assertIsNotNone(superseded[0].superseded_by)
            store.close()

    def test_dimension_4_hipporag2_ppr_multihop_recall(self) -> None:
        """HippoRAG 2 PPR surfaces multi-hop linked episodes when surface keywords differ."""
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            engine = HippocampalMemoryEngine(store=store, embedder=HybridEmbeddingProvider(), project_key="human-agent")

            # Episode 1 mentions ArtifactGallery + _DESKTOP_CSP
            ep1 = engine.ingest_episode(
                session_id="s-csp",
                topic_id="t-csp",
                sequence=1,
                user_text="修改 `ArtifactGallery.tsx` 的 `_DESKTOP_CSP` 允许 blob 预览。",
                assistant_text="已更新 `ArtifactGallery.tsx` 中的 `_DESKTOP_CSP` 配置。",
                created_at=_iso_hours_ago(30),
            )
            # Bridge entity relationship: iframe白屏 -> _DESKTOP_CSP
            engine.record_fact(
                src_id="ent:iframe白屏",
                relation="caused_by",
                dst_id="ent:_desktop_csp",
                fact_text="桌面端 iframe白屏 通常由 _DESKTOP_CSP 策略引起",
            )

            # Query only mentions "iframe白屏", never "_DESKTOP_CSP" or "ArtifactGallery"
            bundle = engine.assemble_context(
                session_id="s-today",
                topic_id="t-today",
                query="今天排查一下 iframe白屏 问题",
            )
            recalled_ids = [item.episode_id for item in bundle.recent_episodes]
            self.assertIn(ep1.episode_id, recalled_ids)
            store.close()

    def test_dimension_5_latency_user_edit_and_exclusion(self) -> None:
        """Fast-path context assembly stays under 80ms and user edits / exclusions take immediate effect."""
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            engine = HippocampalMemoryEngine(store=store, embedder=HybridEmbeddingProvider(), project_key="human-agent")

            ep = engine.ingest_episode(
                session_id="s-other",
                topic_id="t-other",
                sequence=1,
                user_text="讨论性能优化缓存方案",
                assistant_text="建议使用内存 LRU 缓存。",
                created_at=_iso_hours_ago(10),
            )
            bundle = engine.assemble_context(
                session_id="s-main",
                topic_id="t-main",
                query="性能优化缓存怎么处理？",
            )
            self.assertLess(bundle.assembly_ms, 80.0)
            self.assertTrue(any(item.episode_id == ep.episode_id for item in bundle.recent_episodes))

            # User edits WorkingStateCard & excludes ep
            updated = engine.update_working_state(
                "t-main",
                goal="完成缓存与内存重构",
                constraints=["禁止阻塞主事件循环"],
            )
            self.assertIsNotNone(updated)
            assert updated is not None
            self.assertEqual(updated.goal, "完成缓存与内存重构")

            engine.exclude_episode("t-main", ep.episode_id)
            bundle_after = engine.assemble_context(
                session_id="s-main",
                topic_id="t-main",
                query="性能优化缓存怎么处理？",
            )
            self.assertEqual(bundle_after.working_state.goal, "完成缓存与内存重构")
            self.assertNotIn(ep.episode_id, [item.episode_id for item in bundle_after.recent_episodes])
            store.close()


class _ScriptedMemoryLLM:
    provider_name = "scripted-test"
    review_enabled = False

    def __init__(self, handler) -> None:
        self._handler = handler
        self.snapshots: list[DesktopSnapshot] = []

    async def decide(self, desktop: DesktopSnapshot) -> BrainDecision:
        self.snapshots.append(desktop)
        return self._handler(len(self.snapshots), desktop)


class MemoryFetchIntegrationTest(unittest.IsolatedAsyncioTestCase):
    def test_memory_fetch_tool_schema_and_codec_parsing(self) -> None:
        base = DesktopSnapshot(
            baseline_rules="规则",
            task_board=[],
            lit_neurons=[],
            recent_turns=[],
            current_input="展开刚才那个记忆指针的原文",
            memory_fetch_available=False,
        )
        self.assertNotIn("memory_fetch", [t["function"]["name"] for t in build_tools(base)])

        enabled = DesktopSnapshot(
            baseline_rules="规则",
            task_board=[],
            lit_neurons=[],
            recent_turns=[],
            current_input="展开刚才那个记忆指针的原文",
            memory_fetch_available=True,
            memory_context={
                "working_state": {
                    "decisions": [{"text": "采用 SQLite", "episode_id": "ep_demo_123"}],
                },
            },
        )
        tool_names = [t["function"]["name"] for t in build_tools(enabled)]
        self.assertIn("memory_fetch", tool_names)
        messages = build_messages(enabled)
        self.assertIn("memory_fetch", messages[0]["content"])

        completion = ChatCompletion.model_validate({
            "id": "cmp_1",
            "object": "chat.completion",
            "created": 1,
            "model": "test",
            "choices": [{
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{
                        "id": "call_mf_1",
                        "type": "function",
                        "function": {
                            "name": "memory_fetch",
                            "arguments": json.dumps({"uri": "mem://ep/ep_demo_123"}),
                        },
                    }],
                },
            }],
        })
        decision = parse_response(completion.choices[0].message, enabled)
        self.assertEqual(decision.action, ActionType.FETCH_MEMORY)
        self.assertEqual(decision.memory_uri, "mem://ep/ep_demo_123")

        bad_completion = ChatCompletion.model_validate({
            "id": "cmp_2",
            "object": "chat.completion",
            "created": 1,
            "model": "test",
            "choices": [{
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_mf_1",
                            "type": "function",
                            "function": {"name": "memory_fetch", "arguments": json.dumps({"uri": "mem://ep/ep_demo_123"})},
                        },
                        {
                            "id": "call_rc_1",
                            "type": "function",
                            "function": {"name": "recall_conversation", "arguments": "{}"},
                        },
                    ],
                },
            }],
        })
        with self.assertRaises(ValueError):
            parse_response(bad_completion.choices[0].message, enabled)

    async def test_supervisor_brain_memory_fetch_restores_compacted_episode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            graph = SQLiteGraphStore(root / "brain.db")
            mem_store = SQLiteMemoryStore(root / "memory.db")
            engine = HippocampalMemoryEngine(
                store=mem_store, embedder=HybridEmbeddingProvider(), project_key="human-agent",
            )
            bus = NerveBus()
            replies: list[str] = []

            async def _on_reply(ev: NeuralEvent) -> None:
                replies.append(str(ev.payload.get("text", "")))

            bus.subscribe(EventKind.BRAIN_REPLY, _on_reply)

            target_uri: list[str] = []

            def _decide(call_idx: int, desktop: DesktopSnapshot) -> BrainDecision:
                if call_idx == 1:
                    return BrainDecision(ActionType.REPLY_NOW, "收到，已确认围绕 engine.py 修改。")
                if call_idx == 2:
                    self.assertTrue(desktop.memory_fetch_available)
                    return BrainDecision(ActionType.FETCH_MEMORY, "", memory_uri=target_uri[0])
                return BrainDecision(ActionType.REPLY_NOW, "已调取第1轮原文，确认路径为 human_agent/core/memory/engine.py。")

            llm = _ScriptedMemoryLLM(_decide)
            brain = SupervisorBrain(
                bus=bus, store=graph, llm=llm, memory_engine=engine, project_key="human-agent",
            )
            bus.start()
            try:
                await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {
                    "session_id": "s1",
                    "request_id": "req_1",
                    "text": "必须保持单机 SQLite 存储，决定修改 `human_agent/core/memory/engine.py` 实现分页。",
                }))
                await bus.drain_until_idle()
                await asyncio.sleep(0.05)

                ctx = brain.get_latest_memory_context("s1")
                self.assertIsNotNone(ctx)
                assert ctx is not None
                scoped_topic = ctx["working_state"]["topic_id"]
                decisions = ctx["working_state"]["decisions"]
                self.assertTrue(decisions)
                ep1_id = decisions[0]["episode_id"]
                target_uri.append(f"mem://ep/{ep1_id}")

                # Ingest enough turns into the same topic to force compaction of turn 1
                for seq in range(2, 22):
                    engine.ingest_episode(
                        session_id="s1",
                        topic_id=scoped_topic,
                        project_key="human-agent",
                        sequence=seq,
                        user_text=f"第 {seq} 轮排查边界条件和事务隔离测试。",
                        assistant_text=f"第 {seq} 轮验证完成并更新状态。" * 3,
                    )

                await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {
                    "session_id": "s1",
                    "request_id": "req_2",
                    "text": "请复核第一轮定下的文件路径和存储约束原文。",
                }))
                await bus.drain_until_idle()

                # Call 2 triggered FETCH_MEMORY; Call 3 received the lossless episode in recalled_notes
                self.assertEqual(len(llm.snapshots), 3)
                third_snap = llm.snapshots[2]
                self.assertTrue(any("human_agent/core/memory/engine.py" in n.summary for n in third_snap.recalled_notes))
                self.assertTrue(any("必须保持单机 SQLite 存储" in n.summary for n in third_snap.recalled_notes))
                self.assertIn("human_agent/core/memory/engine.py", replies[-1])
            finally:
                await brain.stop()
                await bus.stop()
                mem_store.close()
                graph.close()

    async def test_supervisor_brain_memory_fetch_respects_excluded_episode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            graph = SQLiteGraphStore(root / "brain.db")
            mem_store = SQLiteMemoryStore(root / "memory.db")
            engine = HippocampalMemoryEngine(
                store=mem_store, embedder=HybridEmbeddingProvider(), project_key="human-agent",
            )
            bus = NerveBus()

            ep = engine.ingest_episode(
                session_id="s-other",
                topic_id="t-other",
                project_key="human-agent",
                sequence=1,
                user_text="机密内部测试口令是 ALPHA-999。",
                assistant_text="已记录测试口令 ALPHA-999。",
                created_at=_iso_hours_ago(2),
            )
            engine.ingest_episode(
                session_id="s-other-2",
                topic_id="t-other-2",
                project_key="human-agent",
                sequence=1,
                user_text="公开的测试口令配置流程说明。",
                assistant_text="测试口令配置流程需要经过评审。",
                created_at=_iso_hours_ago(1),
            )

            def _decide(call_idx: int, desktop: DesktopSnapshot) -> BrainDecision:
                if call_idx == 1:
                    return BrainDecision(ActionType.REPLY_NOW, "好的，了解。")
                if call_idx == 2:
                    return BrainDecision(ActionType.FETCH_MEMORY, "", memory_uri=f"mem://ep/{ep.episode_id}")
                return BrainDecision(ActionType.REPLY_NOW, "未找到可用记录。")

            llm = _ScriptedMemoryLLM(_decide)
            brain = SupervisorBrain(
                bus=bus, store=graph, llm=llm, memory_engine=engine, project_key="human-agent",
            )
            bus.start()
            try:
                await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {
                    "session_id": "s-cur",
                    "request_id": "req_init",
                    "text": "开始讨论测试口令配置。",
                }))
                await bus.drain_until_idle()
                await asyncio.sleep(0.05)

                ctx = brain.get_latest_memory_context("s-cur")
                assert ctx is not None
                scoped_topic = ctx["working_state"]["topic_id"]
                engine.exclude_episode(scoped_topic, ep.episode_id)

                await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "test", {
                    "session_id": "s-cur",
                    "request_id": "req_fetch",
                    "text": "把刚才那条口令记忆调出来看看。",
                }))
                await bus.drain_until_idle()

                self.assertEqual(len(llm.snapshots), 3)
                third_snap = llm.snapshots[2]
                self.assertFalse(third_snap.memory_fetch_available)
                self.assertIn("未找到记忆指针", third_snap.recall_notice)
                self.assertFalse(any("ALPHA-999" in n.summary for n in third_snap.recalled_notes))
            finally:
                await brain.stop()
                await bus.stop()
                mem_store.close()
                graph.close()


if __name__ == "__main__":
    unittest.main()
