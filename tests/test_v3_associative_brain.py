"""Comprehensive V3.0 Full Associative Neural Network Brain test suite."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from human_agent.adapters.collaboration import UnifiedPeerCollaboration
from human_agent.adapters.embedding import HybridEmbeddingProvider
from human_agent.adapters.sleep.consolidator import SleepConsolidator
from human_agent.adapters.storage.sqlite import SQLiteGraphStore, SQLiteMemoryStore
from human_agent.contracts import (
    ActionType,
    BrainDecision,
    ConsciousnessFramePolicy,
    DesktopSnapshot,
    EncodedEpisodePayload,
    EncodedFactChange,
    EventKind,
    NeuralEvent,
    Neuron,
    NeuronType,
    PeerObservation,
    SignalLamp,
    Synapse,
    SynapseStatus,
    UnifiedMemoryEdge,
    UnifiedMemoryNode,
    estimate_text_tokens,
)
from human_agent.core.bus import NerveBus
from human_agent.core.memory import AsyncMemoryEncoder, HippocampalMemoryEngine
from human_agent.core.supervisor import SupervisorBrain


class _StubLLM:
    provider_name = "stub-v3-llm"
    review_enabled = False

    def __init__(self) -> None:
        self.snapshots: list[DesktopSnapshot] = []
        self.reply = "好的，已按当前约束处理。"

    async def decide(self, desktop: DesktopSnapshot) -> BrainDecision:
        self.snapshots.append(desktop)
        return BrainDecision(ActionType.REPLY_NOW, self.reply)


class _StubMemoryEncoderPort:
    def __init__(self, payload: EncodedEpisodePayload) -> None:
        self.payload = payload
        self.calls = 0

    async def encode_episode(self, **kwargs) -> EncodedEpisodePayload | None:
        self.calls += 1
        return self.payload


class TestV3UnifiedMemoryGraphMigration(unittest.TestCase):
    """1. Lossless automatic migration from legacy brain.db + sibling memory.db into single unified brain.db."""

    def test_auto_migrates_legacy_brain_and_memory_db_losslessly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            brain_path = root / "brain.db"
            legacy_mem_path = root / "memory.db"

            # Populate a legacy sibling memory.db before unified open
            legacy_mem = SQLiteMemoryStore(legacy_mem_path)
            legacy_engine = HippocampalMemoryEngine(legacy_mem, project_key="alpha")
            ep = legacy_engine.ingest_episode(
                session_id="old_sess",
                topic_id="old_sess::t1",
                project_key="alpha",
                user_text="数据库统一使用 PostgreSQL，禁止在主链路直接写全局缓存。",
                assistant_text="已确认：主数据库选用 PostgreSQL。",
                episode_id="ep_legacy_01",
            )
            legacy_mem.close()

            # Populate legacy brain.db neurons, synapses, and peer outcomes
            g_old = SQLiteGraphStore(brain_path)
            g_old.upsert_neuron(Neuron(
                neuron_id="habit_legacy_concise",
                neuron_type=NeuronType.HABIT,
                title="结论先行",
                trigger_cues=["汇报", "周报", "总结"],
                core_summary="所有技术汇报必须结论先行，先列 3 条关键指标。",
                topic_key="report_style",
                habit_origin="explicit",
            ))
            g_old.upsert_neuron(Neuron(
                neuron_id="peer_legal_old",
                neuron_type=NeuronType.PEER,
                title="法务专家",
                trigger_cues=["合同", "法务", "合规"],
                core_summary="擅长合同条款审查与合规风险识别。",
            ))
            g_old.upsert_synapse(Synapse(
                edge_id="syn_legacy_1",
                from_id="habit_legacy_concise",
                to_id="peer_legal_old",
                weight=0.84,
                status=SynapseStatus.ACTIVE,
            ))
            g_old.record_peer_outcomes([
                (PeerObservation("peer_legal_old", "obs_1", "legal", "2026-12-01T10:00:00+00:00"), True),
            ])
            g_old.close()

            # Re-open via V3.0 unified SQLiteGraphStore -> open_memory() merges everything into brain.db
            unified_graph = SQLiteGraphStore(brain_path)
            self.addCleanup(unified_graph.close)
            self.assertEqual(Path(unified_graph.memory_db_path), brain_path)
            unified_mem = unified_graph.open_memory()

            # Verify episode, bi-temporal fact, habit, and peer actor all exist in unified brain.db
            migrated_ep = unified_mem.get_episode(ep.episode_id)
            self.assertIsNotNone(migrated_ep)
            assert migrated_ep is not None
            self.assertIn("PostgreSQL", migrated_ep.user_text)

            ep_node = unified_mem.get_unified_node(f"ep:{ep.episode_id}")
            habit_node = unified_mem.get_unified_node("habit_legacy_concise")
            peer_node = unified_mem.get_unified_node("peer_legal_old")
            self.assertIsNotNone(ep_node)
            self.assertIsNotNone(habit_node)
            self.assertIsNotNone(peer_node)
            assert ep_node and habit_node and peer_node
            self.assertEqual(ep_node.node_kind, "episode")
            self.assertEqual(ep_node.pointer_uri, f"mem://ep/{ep.episode_id}")
            self.assertEqual(habit_node.node_kind, "habit")
            self.assertEqual(peer_node.node_kind, "actor")

            stats = unified_mem.unified_graph_stats(project_key="alpha")
            self.assertGreaterEqual(stats["nodes_by_kind"].get("episode", 0), 1)
            self.assertGreaterEqual(stats["nodes_by_kind"].get("fact", 0), 1)
            self.assertGreaterEqual(stats["nodes_by_kind"].get("habit", 0), 1)
            self.assertGreaterEqual(stats["nodes_by_kind"].get("actor", 0), 1)
            self.assertTrue(any("legacy_memory_db" in m["key"] for m in stats["migrations"]))

            # Legacy memory.db file stays untouched as backup; re-opening is idempotent
            self.assertTrue(legacy_mem_path.is_file())


class TestV3CrossSessionAssociativeRecallAndEchoicBuffer(unittest.IsolatedAsyncioTestCase):
    """2. Cross-session / cross-day wall-free associative recall (<= 3K tokens) & 3. 1-2 turn echoic coreference."""

    async def test_cross_session_recall_without_session_wall_and_frame_under_3k(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(graph.close)
            mem = graph.open_memory()
            embedder = HybridEmbeddingProvider(embedding_model="", api_key="")
            # Explicit degraded state must be observable when no real semantic backend is configured
            status = embedder.status()
            self.assertEqual(status["backend"], "hash_fallback")
            self.assertEqual(status["provider_kind"], "degraded_hash")
            self.assertTrue(status["degraded"])
            self.assertFalse(status["is_semantic"])

            engine = HippocampalMemoryEngine(mem, embedder=embedder, project_key="atlas")

            # Session A (3 days ago): establish constraints & architecture decisions
            three_days_ago = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
            engine.ingest_episode(
                session_id="sess_A",
                topic_id="sess_A::arch",
                project_key="atlas",
                user_text="数据库统一使用 PostgreSQL 存储 Atlas 计费网关账单，并且必须保留审计日志 180 天。",
                assistant_text="已记录：Atlas 计费网关数据库选型为 PostgreSQL，审计日志保留 180 天。",
                created_at=three_days_ago,
                episode_id="ep_day1_arch",
            )
            # Add 20 unrelated episodes across other sessions to ensure frame stays ~2K and never bloats
            for i in range(20):
                engine.ingest_episode(
                    session_id=f"sess_noise_{i}",
                    topic_id=f"sess_noise_{i}::t",
                    project_key="atlas",
                    user_text=f"日常巡检记录 #{i}：检查静态资源压缩率与 CDN 缓存命中率。",
                    assistant_text=f"第 {i} 次静态资源巡检正常。",
                    episode_id=f"ep_noise_{i}",
                )

            # Brand new Session B asks implicitly about Atlas billing database
            bundle = engine.assemble_consciousness_frame(
                session_id="sess_B",
                topic_id="sess_B::fresh",
                project_key="atlas",
                query="Atlas 计费网关的数据库存储和审计保留周期当时是怎么定的？",
                policy=ConsciousnessFramePolicy(),
            )
            frame = bundle.consciousness_frame
            self.assertIsNotNone(frame)
            assert frame is not None
            # Constant ~1.5K-2.5K token frame (strictly <= 3K)
            self.assertLessEqual(frame.budget.used_total, 3000)
            # Cross-session episode from Session A automatically surfaces in Layer 2
            assoc_ids = [n.node_id for n in frame.associative_nodes]
            self.assertIn("ep:ep_day1_arch", assoc_ids)
            # Active bi-temporal fact automatically pinned in Layer 3
            inv_texts = [inv.fact_text for inv in frame.active_invariants]
            self.assertTrue(any("postgres" in txt.casefold() for txt in inv_texts))
            self.assertTrue(frame.pointers_available)

    async def test_echoic_buffer_preserves_1_to_2_turns_for_omitted_subject_followup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(graph.close)
            mem = graph.open_memory()
            engine = HippocampalMemoryEngine(mem, project_key="atlas")
            bus = NerveBus()
            llm = _StubLLM()
            brain = SupervisorBrain(bus=bus, store=graph, llm=llm, memory_engine=engine, project_key="atlas")

            # Turn 1
            llm.reply = "1. 红色主按钮；2. 蓝色次按钮；3. 绿色确认条。"
            await brain._process_user_message(NeuralEvent(
                EventKind.USER_MESSAGE, SignalLamp.GREEN, "test",
                {"text": "帮我列出三个配色方案。", "session_id": "s_echo", "request_id": "r1"},
            ))
            await brain.wait_for_memory_writes("s_echo")

            # Turn 2: omitted-subject followup
            llm.reply = "第 2 条蓝色次按钮的色号建议 #2563EB。"
            await brain._process_user_message(NeuralEvent(
                EventKind.USER_MESSAGE, SignalLamp.GREEN, "test",
                {"text": "第 2 条展开说说", "session_id": "s_echo", "request_id": "r2"},
            ))
            await brain.wait_for_memory_writes("s_echo")

            snap2 = llm.snapshots[-1]
            self.assertEqual(len(snap2.recent_turns), 2)
            self.assertIn("三个配色方案", snap2.recent_turns[0]["content"])
            self.assertIn("蓝色次按钮", snap2.recent_turns[1]["content"])

            # Turns 3 and 4: echoic buffer stays capped at <= 2 exchanges (4 messages)
            for idx in (3, 4):
                llm.reply = f"第 {idx} 轮答复。"
                await brain._process_user_message(NeuralEvent(
                    EventKind.USER_MESSAGE, SignalLamp.GREEN, "test",
                    {"text": f"把它改成更简洁的版本 #{idx}", "session_id": "s_echo", "request_id": f"r{idx}"},
                ))
                await brain.wait_for_memory_writes("s_echo")

            snap4 = llm.snapshots[-1]
            self.assertLessEqual(len(snap4.recent_turns), 4)
            self.assertIn("更简洁的版本 #3", snap4.recent_turns[-2]["content"])


class TestV3BiTemporalSupersedesAndLosslessFetch(unittest.IsolatedAsyncioTestCase):
    """4. Bi-temporal SUPERSEDES conflict replacement + lossless memory_fetch原文 restoration."""

    async def test_supersedes_edge_and_lossless_memory_fetch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(graph.close)
            mem = graph.open_memory()
            engine = HippocampalMemoryEngine(mem, project_key="nova")

            t1 = "2026-12-20T09:00:00+00:00"
            t2 = "2026-12-25T10:00:00+00:00"
            raw_detail = "精确合同条款：违约金比例为 3.75%，结算币种为 CNY，违约宽限期 7 个工作日。"
            ep1 = engine.ingest_episode(
                session_id="s1", topic_id="s1::db", project_key="nova",
                user_text=f"决定数据库采用 MySQL。{raw_detail}",
                assistant_text="已确认采用 MySQL 并记录违约金条款。",
                created_at=t1, episode_id="ep_mysql",
            )
            engine.ingest_episode(
                session_id="s2", topic_id="s2::db", project_key="nova",
                user_text="数据库改用 SQLite，不再使用 MySQL。",
                assistant_text="已切换为 SQLite。",
                created_at=t2, episode_id="ep_sqlite",
            )

            # Verify SUPERSEDES edge exists in unified_edges
            sup_edges = mem.list_unified_edges(project_key="nova", edge_kinds=("SUPERSEDES",))
            self.assertGreaterEqual(len(sup_edges), 1)

            # Active invariants in new session ONLY carry SQLite (MySQL is soft-invalidated, not deleted)
            bundle = engine.assemble_consciousness_frame(
                session_id="s3", topic_id="s3::q", project_key="nova",
                query="我们现在数据库用什么？以前用过什么？",
            )
            frame = bundle.consciousness_frame
            assert frame is not None
            active_texts = " ".join(inv.fact_text for inv in frame.active_invariants).casefold()
            hist_texts = " ".join(f.fact_text for f in frame.historical_facts).casefold()
            self.assertIn("sqlite", active_texts)
            self.assertNotIn("mysql", active_texts)
            self.assertIn("mysql", hist_texts)

            # System 2 lossless fetch via mem://ep/<id>
            fetched = engine.fetch_episode(f"mem://ep/{ep1.episode_id}")
            self.assertIsNotNone(fetched)
            assert fetched is not None
            self.assertIn("违约金比例为 3.75%", fetched.user_text)


class TestV3AsyncEncoderAndNightlySleep(unittest.IsolatedAsyncioTestCase):
    """5. Zero-regex Async Memory Encoder + Nightly Deep Sleep distillation, cross-day bridges, and pruning."""

    async def test_async_encoder_and_sleep_consolidation_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            graph = SQLiteGraphStore(Path(tmp) / "brain.db")
            self.addCleanup(graph.close)
            mem = graph.open_memory()
            engine = HippocampalMemoryEngine(mem, project_key="orbit")

            # Register an Actor node in trial/active state
            engine.register_actor_node(
                actor_id="organ_code_hands",
                actor_role="organ",
                title="代码专员",
                summary="沙箱执行与单测修复",
                capabilities=["code_change", "tests"],
                credit_weight=0.70,
            )

            stub_port = _StubMemoryEncoderPort(
                EncodedEpisodePayload(
                    episode_summary="修复订单幂等锁死锁并切换 Redis 分布式锁为 SQLite WAL 事务",
                    entities=["订单幂等锁", "SQLite WAL"],
                    fact_changes=[
                        EncodedFactChange(
                            subject="order_lock",
                            attribute="mechanism",
                            value="sqlite_wal",
                            fact_text="订单幂等锁当前采用 SQLite WAL 事务实现",
                            supersedes_previous=True,
                            confidence=0.92,
                        )
                    ],
                    solved_by_actor_id="organ_code_hands",
                    solved_by_label="deadlock_fix",
                    co_activated_ids=["ent:订单幂等锁"],
                    importance=0.85,
                )
            )
            encoder = AsyncMemoryEncoder(engine, encoder_port=stub_port)
            ep = await encoder.encode_exchange(
                session_id="s_enc",
                topic_id="s_enc::t1",
                project_key="orbit",
                user_text="排查并修复订单幂等锁死锁问题",
                assistant_text="已改用 SQLite WAL 事务并通过单测。",
                episode_id="ep_enc_1",
                source_kind="organ_result",
                actor_id="organ_code_hands",
                objective_success=True,
            )
            self.assertEqual(stub_port.calls, 1)

            # Verify structured fact, SOLVED_BY, CO_ACTIVATED, and objective credit increase
            solved_edges = mem.list_unified_edges(project_key="orbit", edge_kinds=("SOLVED_BY",))
            self.assertTrue(any(e.src_id == f"ep:{ep.episode_id}" and e.dst_id == "organ_code_hands" for e in solved_edges))
            coact_edges = mem.list_unified_edges(project_key="orbit", edge_kinds=("CO_ACTIVATED",))
            self.assertGreaterEqual(len(coact_edges), 1)
            actor_after = mem.get_unified_node("organ_code_hands")
            assert actor_after is not None
            self.assertGreater(actor_after.credit_weight, 0.70)

            # Seed 3 episodes across 3 different days sharing entity "部署脚本" + 1 weak idle trial edge
            base_day = datetime(2026, 12, 10, 10, 0, tzinfo=timezone.utc)
            for idx in range(3):
                ts = (base_day + timedelta(days=idx)).isoformat()
                engine.ingest_episode(
                    session_id=f"s_day_{idx}",
                    topic_id=f"s_day_{idx}::ops",
                    project_key="orbit",
                    user_text=f"第 {idx + 1} 次执行 部署脚本 校验环境依赖，注意先激活 venv。",
                    assistant_text="部署脚本校验通过。",
                    created_at=ts,
                    episode_id=f"ep_ops_{idx}",
                )
            weak_edge = UnifiedMemoryEdge(
                edge_id="weak_trial_edge",
                src_id="ep:ep_ops_0",
                edge_kind="CO_ACTIVATED",
                dst_id="ep:ep_ops_2",
                label="weak_noise",
                weight=0.26,
                status="trial",
                valid_from="2026-12-01T00:00:00+00:00",
                recorded_at="2026-12-01T00:00:00+00:00",
                project_key="orbit",
            )
            mem.upsert_unified_edge(weak_edge)

            # Run Nightly Deep Sleep Consolidation
            consolidator = SleepConsolidator(store=graph, memory_engine=engine)
            report = consolidator.run_sleep_cycle()
            self.assertTrue(report.success)
            self.assertGreaterEqual(report.distilled_count, 1)
            self.assertGreaterEqual(report.pruned_count, 1)

            # Cross-day bridge edge & distilled trial Habit node must exist
            bridges = [
                e for e in mem.list_unified_edges(project_key="orbit", edge_kinds=("RELATES_TO",))
                if e.edge_id.startswith("bridge:")
            ]
            self.assertGreaterEqual(len(bridges), 1)
            sleep_habits = [
                n for n in mem.list_unified_nodes(project_key="orbit", node_kinds=("habit",))
                if n.metadata.get("origin") == "sleep_distilled"
            ]
            self.assertGreaterEqual(len(sleep_habits), 1)
            self.assertEqual(sleep_habits[0].status, "trial")

            # Weak trial edge must have been pruned (soft-expired)
            live_coact = mem.list_unified_edges(project_key="orbit", edge_kinds=("CO_ACTIVATED",), include_expired=False)
            self.assertFalse(any(e.edge_id == "weak_trial_edge" for e in live_coact))


class TestV3FederatedA2APeerAsUnifiedActor(unittest.IsolatedAsyncioTestCase):
    """6. Federated A2A peer as Actor node with capabilities, shared files, and reputation ranking in graph diffusion."""

    async def test_a2a_peer_actor_surfaces_in_associative_frame_ranked_by_reputation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            graph = SQLiteGraphStore(root / "brain.db")
            self.addCleanup(graph.close)
            mem = graph.open_memory()
            engine = HippocampalMemoryEngine(mem, project_key="team")
            bus = NerveBus()

            peers = UnifiedPeerCollaboration(
                workspace=root,
                graph=graph,
                bus=bus,
                on_progress=lambda *_: None,
                a2a_mdns_enabled=False,
                memory_engine=engine,
            )

            # Register two paired A2A peers with legal capability & shared files
            peers._a2a_store.upsert_agent({
                "agent_id": "peer_legal_gold",
                "display_name": "金牌法务同伴",
                "url": "http://127.0.0.1:9901",
                "enabled": True,
                "auth_type": "none",
            })
            peers._a2a_store.save_sync_result(
                "peer_legal_gold",
                cached_card={
                    "name": "金牌法务同伴",
                    "description": "合同审查与合规法务专家",
                    "url": "http://127.0.0.1:9901/a2a",
                    "skills": [{"id": "legal", "name": "合同审查", "tags": ["合同", "违约条款", "SLA"]}],
                    "sharedFiles": ["供应商采购合规手册.md", "标准SLA违约条款模板.md"],
                },
                display_name="金牌法务同伴",
                error="",
            )
            peers._a2a_store.upsert_agent({
                "agent_id": "peer_legal_flaky",
                "display_name": "不稳定法务同伴",
                "url": "http://127.0.0.1:9902",
                "enabled": True,
                "auth_type": "none",
            })
            peers._a2a_store.save_sync_result(
                "peer_legal_flaky",
                cached_card={
                    "name": "不稳定法务同伴",
                    "description": "合同法务",
                    "url": "http://127.0.0.1:9902/a2a",
                    "skills": [{"id": "legal", "name": "合同审查", "tags": ["合同"]}],
                    "sharedFiles": ["旧版草稿.md"],
                },
                display_name="不稳定法务同伴",
                error="",
            )

            # Give peer_legal_gold 3 verified successes and peer_legal_flaky 2 objective failures
            for i in range(3):
                peers._a2a_directory.record_outcome("peer_legal_gold", "legal", True, outcome_id=f"ok_{i}")
            for i in range(2):
                peers._a2a_directory.record_outcome("peer_legal_flaky", "legal", False, outcome_id=f"fail_{i}")

            synced = peers.sync_peers_to_unified_graph()
            self.assertEqual(synced, 2)

            # Query touching peer's shared file & legal capability -> associative diffusion surfaces gold peer ahead of flaky peer
            bundle = engine.assemble_consciousness_frame(
                session_id="s_peer",
                topic_id="s_peer::legal",
                project_key="team",
                query="帮我核对一下供应商采购合规手册里的标准 SLA 违约条款怎么写？",
            )
            frame = bundle.consciousness_frame
            assert frame is not None
            peer_actors = [n for n in frame.associative_nodes if n.node_kind == "actor" and n.actor_meta.get("actor_role") == "peer"]
            self.assertGreaterEqual(len(peer_actors), 1)
            self.assertEqual(peer_actors[0].actor_meta.get("peer_id"), "peer_legal_gold")
            self.assertIn("供应商采购合规手册.md", peer_actors[0].actor_meta.get("shared_files", []))
            if len(peer_actors) >= 2:
                self.assertGreater(peer_actors[0].credit_weight, peer_actors[1].credit_weight)
                self.assertGreater(peer_actors[0].score, peer_actors[1].score)


if __name__ == "__main__":
    unittest.main()
