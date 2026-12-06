"""Regression coverage for indexed recall and durable habit retirement."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from human_agent.adapters.storage.sqlite import SQLiteGraphStore, seed_starter_brain
from human_agent.contracts import LearnedHabitSpec, Neuron, NeuronType, Synapse, SynapseStatus
from human_agent.core.activation import SpreadingActivator
from human_agent.core.plasticity import SynapticPlasticity


NOW = "2026-12-05T12:00:00+00:00"


class CountingEmbedder:
    dimension = 1

    def __init__(self) -> None:
        self.compared_counts: list[int] = []

    def embed_one(self, text: str) -> bytes:
        return b"test-vector"

    def similarity_scores(self, query_blob: bytes, candidate_blobs: list[bytes]) -> list[float]:
        self.compared_counts.append(len(candidate_blobs))
        return [0.4] * len(candidate_blobs)


class IndexedOnlyStore(SQLiteGraphStore):
    def list_neurons(self) -> list[Neuron]:
        raise AssertionError("activation must fetch only candidate and adjacent neurons")

    def list_synapses(self, include_expired: bool = False) -> list[Synapse]:
        raise AssertionError("activation must fetch only edges adjacent to the current frontier")


class TestIndexedMemory(unittest.TestCase):
    def test_replaced_habit_cannot_seed_even_on_exact_old_cue(self) -> None:
        store = SQLiteGraphStore()
        self.addCleanup(store.close)
        seed_starter_brain(store)

        new_habit, _, expired_edges = SynapticPlasticity().encode_new_habit(
            store,
            LearnedHabitSpec("weekly_format", "四段式周报", ["周报格式", "四段式"], "周报附上风险"),
            anchor_concept_id="concept_weekly",
        )

        trace = SpreadingActivator().activate(store, "周报格式：之前的三段式")
        old_id = "habit_weekly_style"
        self.assertNotIn(old_id, trace.seed_ids)
        self.assertNotIn(old_id, [node.neuron.neuron_id for node in trace.top_nodes])
        self.assertIn(new_habit.neuron_id, [node.neuron.neuron_id for node in trace.top_nodes])
        self.assertEqual([edge.edge_id for edge in expired_edges], ["syn_weekly_to_style"])
        self.assertIsNotNone(store.get_neuron(old_id).retired_at)

    def test_forget_is_durable_even_when_a_habit_had_no_edges(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "brain.db"
            store = SQLiteGraphStore(db_path)
            habit = Neuron("habit_1", NeuronType.HABIT, "统一日期格式", ["日期格式"], "日期用 ISO 格式")
            store.upsert_neuron(habit)
            store.close()

            store = SQLiteGraphStore(db_path)
            try:
                forgotten, edges = store.forget_habit(habit.neuron_id, NOW)
                self.assertEqual(forgotten.retired_at, NOW)
                self.assertEqual(edges, [])
            finally:
                store.close()

            store = SQLiteGraphStore(db_path)
            try:
                store.upsert_neuron(habit)  # A stale snapshot cannot restore the archived habit.
                self.assertEqual(store.get_neuron(habit.neuron_id).retired_at, NOW)
                self.assertEqual(store.forget_habit(habit.neuron_id, NOW), (None, []))
                self.assertEqual(store.search_dendrite_seeds("日期格式"), {})
            finally:
                store.close()

    def test_retrying_an_old_replacement_cannot_retire_the_newer_habit(self) -> None:
        store = SQLiteGraphStore()
        self.addCleanup(store.close)
        original = Neuron("old", NeuronType.HABIT, "木箱包装", ["木箱"], "统一用木箱", topic_key="packing")
        latest = Neuron("new", NeuronType.HABIT, "麻袋包装", ["麻袋"], "统一用麻袋", topic_key="packing")
        store.replace_habit(original, [], NOW)
        store.replace_habit(latest, [], NOW)

        existing, added, expired = store.replace_habit(original, [], NOW)
        self.assertEqual((existing.neuron_id, added, expired), (original.neuron_id, [], []))

        self.assertIsNone(store.get_neuron("new").retired_at)
        self.assertEqual(store.get_neuron("old").retired_at, NOW)

    def test_reteaching_an_unchanged_rule_preserves_its_verified_connection(self) -> None:
        store = SQLiteGraphStore()
        self.addCleanup(store.close)
        seed_starter_brain(store)
        plasticity = SynapticPlasticity()
        spec = LearnedHabitSpec("packing", "木箱包装", ["木箱"], "统一用木箱")
        original, [link], _ = plasticity.encode_new_habit(store, spec, "concept_weekly")
        plasticity.apply_outcome(store, [link.edge_id], True)
        [verified] = plasticity.apply_outcome(store, [link.edge_id], True)
        self.assertEqual(verified.status, SynapseStatus.ACTIVE)

        existing, added, expired = plasticity.encode_new_habit(store, spec, "concept_weekly")

        self.assertEqual((existing.neuron_id, added, expired), (original.neuron_id, [], []))
        self.assertEqual(store.get_synapses([link.edge_id]), [verified])

    def test_reteaching_rule_with_alias_updates_lookup_and_preserves_credit(self) -> None:
        store = SQLiteGraphStore()
        self.addCleanup(store.close)
        seed_starter_brain(store)
        store.upsert_neuron(Neuron("shipping_organ", NeuronType.ORGAN, "装箱", [], "打包装箱"))
        plasticity = SynapticPlasticity()
        original, [link], _ = plasticity.encode_new_habit(
            store, LearnedHabitSpec("packing", "木箱包装", ["木箱"], "统一用纸垫"), "concept_weekly",
        )
        [verified] = plasticity.apply_outcome(store, [link.edge_id], True)

        updated, [added], expired = plasticity.encode_new_habit(
            store,
            LearnedHabitSpec("packing", "轻装规则", ["木箱", "轻装"], "统一用纸垫", "shipping_organ"),
            "concept_weekly",
        )
        self.assertEqual(updated.neuron_id, original.neuron_id)
        self.assertEqual((added.from_id, added.to_id, expired), (original.neuron_id, "shipping_organ", []))
        self.assertEqual(store.get_synapses([link.edge_id]), [verified])
        self.assertIn(original.neuron_id, store.search_dendrite_seeds("请轻装发运"))

    def test_single_character_cue_remains_searchable_inside_a_sentence(self) -> None:
        store = SQLiteGraphStore()
        self.addCleanup(store.close)
        store.upsert_neuron(Neuron("tea", NeuronType.HABIT, "品茗", ["茶"], "单独用白瓷杯"))

        trace = SpreadingActivator().activate(store, "想喝杯茶解乏")

        self.assertEqual(trace.seed_ids, ["tea"])

    def test_exact_cue_inside_a_larger_token_reaches_activation(self) -> None:
        store = SQLiteGraphStore()
        self.addCleanup(store.close)
        store.upsert_neuron(Neuron("release", NeuronType.HABIT, "发版习惯", ["PR", "lint"], "附上构建凭证"))

        for text in ("查看 PR1234", "Check linting before release"):
            with self.subTest(text=text):
                trace = SpreadingActivator().activate(store, text)
                self.assertEqual(trace.seed_ids, ["release"])
        self.assertNotIn("release", store.search_dendrite_seeds("Please review the preview"))

    def test_exact_phrase_survives_a_crowded_fts_shortlist(self) -> None:
        store = SQLiteGraphStore()
        self.addCleanup(store.close)
        habit = Neuron("packing", NeuronType.HABIT, "货运习惯", ["北山快递"], "备注装箱信息及打包人姓名")
        store.upsert_neuron(habit)
        for index in range(64):
            store.upsert_neuron(Neuron(
                f"decoy_{index}", NeuronType.CONCEPT, "发货", [], "发货 " * 5 + "北山 山快 快递",
            ))

        trace = SpreadingActivator().activate(store, "安排北山快递发货")

        self.assertEqual(trace.top_nodes[0].neuron.neuron_id, habit.neuron_id)

    def test_weekly_synonym_outweighs_an_incidental_word_overlap(self) -> None:
        store = SQLiteGraphStore()
        self.addCleanup(store.close)
        seed_starter_brain(store)

        trace = SpreadingActivator().activate(store, "弄一份礼拜五的工作复盘")

        self.assertEqual(trace.top_nodes[0].neuron.neuron_id, "concept_weekly")

    def test_last_failed_edge_removes_trial_habit_from_direct_recall(self) -> None:
        store = SQLiteGraphStore()
        self.addCleanup(store.close)
        seed_starter_brain(store)
        self.assertIn("habit_trial_verbose", store.search_dendrite_seeds("加表情"))

        SynapticPlasticity().apply_outcome(store, ["syn_weekly_to_trial"], success=False)

        self.assertNotIn("habit_trial_verbose", store.search_dendrite_seeds("加表情"))
        self.assertIsNotNone(store.get_neuron("habit_trial_verbose").retired_at)
        self.assertIsNone(store.get_neuron("concept_weekly").retired_at)

    def test_activation_reads_only_neighboring_edges_through_two_hops(self) -> None:
        store = IndexedOnlyStore()
        self.addCleanup(store.close)
        store.upsert_neuron(Neuron("seed", NeuronType.CONCEPT, "回旋装置", ["回旋装置"], "入口"))
        for node_id in ("first", "second", "third"):
            store.upsert_neuron(Neuron(node_id, NeuronType.CONCEPT, node_id, [], ""))
        for source, target in (("seed", "first"), ("first", "second"), ("second", "third")):
            store.upsert_synapse(Synapse(f"{source}-{target}", source, target, weight=0.96))

        trace = SpreadingActivator(max_hops=9).activate(store, "回旋装置", top_k=9)

        self.assertEqual([node.neuron.neuron_id for node in trace.top_nodes], ["seed", "first", "second"])
        self.assertEqual(trace.traversed_edges, ["first-second", "seed-first"])

    def test_vector_reranking_is_limited_to_indexed_candidates(self) -> None:
        embedder = CountingEmbedder()
        store = SQLiteGraphStore(embedder=embedder)
        self.addCleanup(store.close)
        for index in range(160):
            store.upsert_neuron(Neuron(f"node_{index}", NeuronType.CONCEPT, f"quasar {index}", ["quasar"], ""))

        self.assertEqual(len(store.search_dendrite_seeds("quasar", limit=5)), 5)
        self.assertEqual(len(embedder.compared_counts), 1)
        self.assertLessEqual(embedder.compared_counts[0], 64)

    def test_legacy_migration_preserves_history_and_live_or_standalone_habits(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "legacy.db"
            with closing(sqlite3.connect(db_path)) as conn, conn:
                conn.executescript(
                    """
                    CREATE TABLE neurons (
                        neuron_id TEXT PRIMARY KEY, neuron_type TEXT NOT NULL, title TEXT NOT NULL,
                        trigger_cues_json TEXT NOT NULL, core_summary TEXT NOT NULL, doc_path TEXT,
                        topic_key TEXT, activation_count INTEGER NOT NULL DEFAULT 0, last_activated_at TEXT
                    );
                    CREATE VIRTUAL TABLE neurons_fts USING fts5(neuron_id UNINDEXED, search_tokens);
                    CREATE TABLE synapses (
                        edge_id TEXT PRIMARY KEY, from_id TEXT NOT NULL, to_id TEXT NOT NULL,
                        weight REAL NOT NULL, status TEXT NOT NULL, success_streak INTEGER NOT NULL,
                        valid_from TEXT NOT NULL, valid_until TEXT, last_fired_at TEXT
                    );
                    """
                )
                for node_id, node_type, cue in (
                    ("entry", "concept", "发货"),
                    ("old", "habit", "木箱包装"),
                    ("current", "habit", "气泡包装"),
                    ("standalone", "habit", "麻布包装"),
                ):
                    conn.execute(
                        "INSERT INTO neurons (neuron_id, neuron_type, title, trigger_cues_json, core_summary)"
                        " VALUES (?, ?, ?, ?, ?)",
                        (node_id, node_type, cue, json.dumps([cue]), cue),
                    )
                conn.executemany(
                    "INSERT INTO synapses VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        ("edge_old", "entry", "old", 0.8, "expired", 0, NOW, NOW, None),
                        ("edge_current", "entry", "current", 0.8, "active", 2, NOW, None, None),
                        ("other_current", "current", "entry", 0.7, "expired", 1, NOW, NOW, None),
                    ],
                )

            for _ in range(2):
                store = SQLiteGraphStore(db_path)
                try:
                    self.assertNotIn("old", store.search_dendrite_seeds("木箱包装"))
                    self.assertEqual(store.get_neuron("old").retired_at, NOW)
                    self.assertIsNone(store.get_neuron("current").retired_at)
                    self.assertIsNone(store.get_neuron("standalone").retired_at)
                    self.assertIn("standalone", store.search_dendrite_seeds("麻布包装"))
                    edges = {edge.edge_id: edge for edge in store.list_synapses(include_expired=True)}
                    self.assertEqual(edges["edge_old"].status, SynapseStatus.EXPIRED)
                    self.assertEqual(edges["edge_old"].valid_until, NOW)
                finally:
                    store.close()
