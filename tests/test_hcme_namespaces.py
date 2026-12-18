"""Regression coverage for scoped HCME storage, retrieval, and fact history."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

from human_agent.adapters.embedding.hybrid_embedder import HybridEmbeddingProvider
from human_agent.adapters.storage.sqlite import SQLiteMemoryStore
from human_agent.contracts import BiTemporalEdge, MemoryEpisode, MemoryNode
from human_agent.core.memory import HippocampalMemoryEngine


class HCMENamespaceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SQLiteMemoryStore(":memory:")
        self.addCleanup(self.store.close)
        self.engine = HippocampalMemoryEngine(self.store)

    def _fact(self, text: str, *, dst: str, **options: Any) -> BiTemporalEdge:
        return self.engine.record_fact(
            src_id="pref:deployment", relation="release_process", dst_id=dst, fact_text=text, **options,
        )

    def _episode(self, namespace: str, text: str = "release procedure") -> MemoryEpisode:
        return self.engine.ingest_episode(
            session_id="session", topic_id="releases", sequence=1, user_text="发布操作",
            assistant_text=text, episode_id="same-episode", namespace=namespace,
        )

    def test_old_rows_open_as_global_and_keep_their_fts_index(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "memory.db"
            original = SQLiteMemoryStore(db_path)
            old_engine = HippocampalMemoryEngine(original)
            old_episode = old_engine.ingest_episode(
                session_id="old", topic_id="releases", sequence=1, user_text="release notes",
                assistant_text="historical material",
            )
            old_fact = old_engine.record_fact(
                src_id="config:deployment", relation="location", dst_id="legacy", fact_text="release archive",
            )
            original.close()
            # Re-create the old schema by removing only the newly added columns
            # and their indexes, keeping the original rows and FTS5 index.
            with closing(sqlite3.connect(db_path)) as conn, conn:
                for table in ("memory_topics", "memory_episodes", "memory_nodes", "memory_edges"):
                    columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
                    self.assertIn("namespace", columns)
                    for row in conn.execute(f"PRAGMA index_list({table})").fetchall():
                        name = row[1]
                        if any(column[2] == "namespace" for column in conn.execute(f"PRAGMA index_info({name})")):
                            conn.execute(f"DROP INDEX {name}")
                    conn.execute(f"ALTER TABLE {table} DROP COLUMN namespace")

            for _ in range(2):
                migrated = SQLiteMemoryStore(db_path)
                try:
                    self.assertEqual(migrated.get_episode(old_episode.episode_id).namespace, "global")
                    self.assertEqual(migrated.get_node("config:deployment").namespace, "global")
                    self.assertEqual(migrated.search_episodes_fts("historical")[0].episode_id, old_episode.episode_id)
                    self.assertEqual(migrated.list_edges()[0].edge_id, old_fact.edge_id)
                    self.assertIsNone(migrated.get_topic_state("releases", namespace="organ:a"))
                    self.assertEqual(migrated.list_edges(namespace="organ:a"), [])
                finally:
                    migrated.close()

    def test_scoped_recall_only_uses_allowlisted_facts_and_episodes(self) -> None:
        self._fact("发布步骤全局默认", dst="global")
        self._fact("发布步骤私有检查", dst="private-a", namespace="organ:a")
        self._fact("发布步骤另一专员隐藏", dst="private-b", namespace="organ:b")
        self._fact("发布步骤小组约定", dst="shared", namespace="shared:team")
        self._episode("organ:a", "发布步骤验收已完成")
        self._episode("organ:b", "发布步骤隐藏报告")
        result = self.engine.recall_namespaces("发布步骤", {"organ:a", "shared:team"})
        self.assertIn("发布步骤私有检查", result)
        self.assertIn("发布步骤小组约定", result)
        self.assertTrue(any("发布步骤验收已完成" in part for part in result))
        self.assertFalse(any("隐藏" in part or "全局" in part for part in result))
        self.assertEqual(self.engine.recall_namespaces("发布步骤", set()), [])
        self.assertEqual(self.engine.recall_namespaces("无关标记", {"organ:a"}), [])
        self.assertEqual(self.engine.recall_namespaces(" ", {"organ:a", "shared:team"}, limit=1), ["发布步骤小组约定"])

    def test_old_relevant_items_win_before_scope_and_relevance_limits(self) -> None:
        self._fact("kubernetes ingress procedure", dst="old", namespace="organ:a", valid_from="2021-01-01T00:00:00+00:00")
        self._episode("organ:a", "kubernetes ingress validation")
        for idx in range(40):
            self.engine.record_fact(
                src_id=f"noise:{idx}", relation="test_noise", dst_id="choice:noise",
                fact_text="cache deletion", namespace="organ:a",
            )
            self.store.save_episode(
                MemoryEpisode(
                    episode_id=f"noise-{idx}", session_id="s", topic_id="t", project_key="default", sequence=1,
                    user_text="kubernetes ingress procedure", assistant_text="kubernetes ingress procedure",
                    namespace="organ:b",
                ),
            )
        result = self.engine.recall_namespaces("kubernetes ingress", ["organ:a"], limit=2)
        self.assertEqual(len(result), 2)
        self.assertIn("kubernetes ingress procedure", result)
        self.assertTrue(any("kubernetes ingress validation" in part for part in result))
        self.assertEqual([ep.episode_id for ep in self.store.search_episodes_fts(
            "kubernetes ingress", limit=1, namespace="organ:a",
        )], ["same-episode"])

    def test_semantic_recall_preserves_lexical_and_embedding_boundaries(self) -> None:
        self.engine = HippocampalMemoryEngine(self.store, embedder=HybridEmbeddingProvider(embedding_model="", api_key=""))
        self._episode("organ:a", "合同条款")
        self._episode("organ:b", "法务风险绝密")

        self.assertEqual(self.store.search_episodes_fts("法务风险", namespace="organ:a"), [])
        self.assertEqual(self.engine.recall_namespaces("法务风险", {"organ:a"}), ["发布操作 -> 合同条款"])
        self.assertEqual(self.engine.recall_namespaces("法务风险", {"global"}), [])

    def test_scoped_fact_recall_supports_paraphrases(self) -> None:
        self.engine = HippocampalMemoryEngine(self.store, embedder=HybridEmbeddingProvider(embedding_model="", api_key=""))
        self._fact("合同条款", dst="legal", namespace="organ:a")
        self._fact("法务风险绝密", dst="legal", namespace="organ:b")

        self.assertEqual(self.store.search_facts("法务风险", namespace="organ:a"), [])
        self.assertEqual(self.engine.recall_namespaces("法务风险", {"organ:a"}), ["合同条款"])

    def test_duplicate_logical_ids_and_touch_updates_are_scoped(self) -> None:
        episode = MemoryEpisode("duplicate", "s", "t", "default", 1, "global text", "global answer")
        self.store.save_episode(episode, embedding=b"global")
        private_episode = replace(episode, user_text="private occurrence", assistant_text="secret", namespace="organ:a")
        self.store.save_episode(private_episode, embedding=b"private")
        self.store.save_episode(replace(private_episode, assistant_text="private correction"), embedding=b"new")
        self.store.touch_episodes(["duplicate"], namespace="organ:a")
        self.assertEqual(self.store.get_episode("duplicate").assistant_text, "global answer")
        self.assertEqual(self.store.get_episode("duplicate").access_count, 0)
        self.assertEqual(self.store.get_episode("mem://ep/duplicate", namespace="organ:a").access_count, 1)
        self.assertEqual(self.store.list_episode_embeddings(["duplicate"]), {"duplicate": b"global"})
        self.assertEqual(self.store.list_episode_embeddings(limit=1, namespace="organ:a"), {"duplicate": b"new"})
        self.assertEqual(self.store.search_episodes_fts("correction"), [])
        self.assertEqual(self.store.search_episodes_fts("global", namespace="organ:a"), [])

        node = MemoryNode("ent:duplicate", "entity", "default", "title", "global summary")
        self.store.upsert_node(node, embedding=b"global")
        self.store.upsert_node(replace(node, summary="private summary", namespace="shared:team"), embedding=b"private")
        self.store.touch_nodes([node.node_id], namespace="shared:team")
        self.assertEqual(self.store.get_node(node.node_id).summary, "global summary")
        self.assertEqual(self.store.get_node(node.node_id).access_count, 0)
        self.assertEqual(self.store.list_nodes(namespace="shared:team")[0].access_count, 1)
        self.assertEqual(self.store.list_node_embeddings(), {node.node_id: b"global"})

    def test_physical_id_collision_leaves_other_scope_and_fts_intact(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "memory.db"
            store = SQLiteMemoryStore(db_path)
            try:
                episode = MemoryEpisode("ep", "s", "t", "p", 1, "original", "private body", namespace="organ:a")
                store.save_episode(episode)
                conn = sqlite3.connect(db_path)
                try:
                    foreign_id = conn.execute("SELECT episode_id FROM memory_episodes").fetchone()[0]
                finally:
                    conn.close()
                with self.assertRaises(ValueError):
                    store.save_episode(replace(episode, episode_id=foreign_id, user_text="collision", namespace="global"))
                self.assertEqual(store.get_episode("ep", namespace="organ:a").assistant_text, "private body")
                self.assertEqual(store.search_episodes_fts("original", namespace="organ:a"), [episode])
                self.assertEqual(store.search_episodes_fts("collision", namespace="organ:a"), [])
            finally:
                store.close()

    def test_fact_retries_preserve_id_and_only_supersede_the_same_namespace(self) -> None:
        global_fact = self._fact("global deployment", dst="one")
        first = self._fact("private deployment", dst="one", namespace="organ:a")
        with ThreadPoolExecutor(max_workers=4) as workers:
            retries = list(workers.map(
                lambda _: self._fact("private deployment", dst="one", namespace="organ:a"), range(8),
            ))
        self.assertEqual({edge.edge_id for edge in retries}, {first.edge_id})
        self.assertNotEqual(global_fact.edge_id, first.edge_id)
        revised = self._fact("private alternative deployment", dst="two", namespace="organ:a")
        self.store.invalidate_edge(revised.edge_id, valid_until="tomorrow", superseded_by="forged")

        self.assertEqual(self.engine.query_facts(), [global_fact])
        self.assertEqual(self.engine.query_facts(namespace="organ:a"), [revised])
        initial = next(edge for edge in self.engine.query_facts(
            namespace="organ:a", include_historical=True,
        ) if edge.edge_id == first.edge_id)
        self.assertEqual(initial.superseded_by, revised.edge_id)
        self.assertIsNotNone(initial.valid_until)
        self.assertEqual(self.engine.consolidate()["superseded_facts"], 0)
        self.assertEqual(self.engine.consolidate(namespace="organ:a")["superseded_facts"], 1)

    def test_global_context_and_private_topic_state_do_not_mix(self) -> None:
        self._episode("global", "决定保留全局发布方式。")
        self._episode("organ:a", "决定使用私有发布方式。")
        self._fact("全局发布方式", dst="global")
        self._fact("私有发布方式", dst="private", namespace="organ:a")

        global_context = self.engine.assemble_context(session_id="session", topic_id="releases", query="发布方式")
        private_context = self.engine.assemble_context(
            session_id="session", topic_id="releases", query="发布方式", namespace="organ:a",
        )
        self.assertIn("全局发布方式", str(global_context.to_dict()))
        self.assertIn("私有发布方式", str(private_context.to_dict()))
        self.assertNotIn("私有发布方式", str(global_context.to_dict()))
        self.assertNotIn("全局发布方式", str(private_context.to_dict()))
        self.assertIsNone(self.engine.fetch_episode("private-id"))
        self.assertEqual(self.engine.fetch_episode("same-episode", namespace="organ:a").namespace, "organ:a")

    def test_reconciling_managed_notes_preserves_unmanaged_and_foreign_facts(self) -> None:
        for namespace, texts in (("organ:a", ("keep", "remove")), ("organ:b", ("remove",)), ("global", ("remove",))):
            for item in texts:
                self.engine.record_fact(
                    src_id=f"note:{item}", relation="organ_private_note", dst_id=item, fact_text=item,
                    namespace=namespace,
                )
        unmanaged = self._fact("unmanaged", dst="keep", namespace="organ:a")
        self.engine.reconcile_organ_notes("organ:a", ["keep"])
        self.assertEqual({edge.fact_text for edge in self.engine.query_facts(namespace="organ:a")}, {"keep", "unmanaged"})
        historical = self.engine.query_facts(namespace="organ:a", include_historical=True)
        self.assertIsNotNone(next(edge for edge in historical if edge.fact_text == "remove").valid_until)
        self.assertIn(unmanaged, historical)
        self.assertEqual([edge.fact_text for edge in self.engine.query_facts(namespace="organ:b")], ["remove"])
        self.assertEqual([edge.fact_text for edge in self.engine.query_facts()], ["remove"])
        self.engine.reconcile_organ_notes("organ:a", [])
        self.assertEqual(self.engine.query_facts(namespace="organ:a"), [unmanaged])
