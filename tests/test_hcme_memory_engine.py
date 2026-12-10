"""5-Dimension Benchmark & Regression Suite for HCME v2 (Hippocampal-Cortical Memory Engine)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from human_agent.adapters.embedding.hybrid_embedder import HybridEmbeddingProvider
from human_agent.adapters.storage.sqlite import SQLiteMemoryStore
from human_agent.core.memory import HippocampalMemoryEngine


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
                zone_e_budget=600,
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
            self.assertGreater(len(ws.compacted_milestones), 0)
            self.assertTrue(any(ep1.episode_id in m.get("episode_ids", []) for m in ws.compacted_milestones))

            # Lossless pointer fetch restores exact turn-1 text
            fetched = engine.fetch_episode(f"mem://ep/{ep1.episode_id}")
            self.assertIsNotNone(fetched)
            assert fetched is not None
            self.assertIn("human_agent/core/memory/engine.py", fetched.user_text)

            # Zone E stays bounded well within budget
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


if __name__ == "__main__":
    unittest.main()
