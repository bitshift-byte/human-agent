"""Isolated retrieval experiment. These tests never require downloaded weights."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from scripts import eval_semantic_retrieval as experiment


class SemanticRetrievalTests(unittest.TestCase):
    def test_default_is_offline_reproducible_and_repeats_do_not_multiply_cases(self):
        env = {"OPENAI_API_KEY": "unused-test-key", "OPENAI_EMBEDDING_MODEL": "must-not-call"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env), \
                patch("httpx.Client.__init__", side_effect=AssertionError("network client")):
            output = Path(tmp) / "results.json"
            self.assertEqual(experiment.main(["--output", str(output), "--repeats", "2"]), 0)
            report = json.loads(output.read_text(encoding="utf-8"))
            single = experiment.evaluate(repeats=1)

        self.assertEqual(set(report["runs"]), {"lexical", "lexical_hash"})
        self.assertNotIn("unused-test-key", json.dumps(report))
        self.assertGreater(report["documents"], report["candidate_limit"])
        self.assertEqual(report["queries"], len(experiment.QUERIES))
        for name, run in report["runs"].items():
            self.assertEqual(run["cases"], single["runs"][name]["cases"])
            self.assertEqual(len(run["cases"]), report["queries"])
            self.assertEqual(run["latency_samples"], report["queries"] * 2)
            self.assertGreaterEqual(run["p95_ms"], run["p50_ms"])
            self.assertGreater(run["p50_ms"], 0)
            self.assertEqual(run["candidate_hits"] + run["candidate_misses"], report["queries"])
            self.assertEqual(run["top4_hits"] + run["ranking_misses"], run["candidate_hits"])
            for case_id, case in run["cases"].items():
                self.assertLessEqual(len(case["candidates"]), report["candidate_limit"])
                self.assertEqual(len(set(case["candidates"])), len(case["candidates"]))
                self.assertEqual(case["top4"], case["candidates"][:4])
                self.assertEqual(case["outcome"] == "hit", case_id in case["top4"])
        self.assertGreater(report["runs"]["lexical"]["candidate_misses"], 0)
        self.assertGreater(report["runs"]["lexical_hash"]["top4_hits"], 0)

    def test_reranking_is_confined_to_candidates_and_reports_both_failure_stages(self):
        pool = list(experiment.DOCUMENTS)[:6]
        outside = list(experiment.DOCUMENTS)[6]
        calls = []

        def scores(query, texts):
            calls.append((query, texts))
            return [0, 1, 2, 3, 4, 5]

        result = experiment.rank_case(pool[-1], "测试", pool, scores)
        self.assertEqual(calls, [("测试", [experiment.DOCUMENTS[key] for key in pool])])
        self.assertEqual(result["top4"], pool[::-1][:4])
        self.assertEqual(result["outcome"], "hit")
        self.assertEqual(experiment.rank_case(pool[0], "测试", pool, scores)["outcome"], "ranking_miss")
        self.assertEqual(experiment.rank_case(outside, "测试", pool, scores)["outcome"], "candidate_miss")
        self.assertEqual(experiment.rank_case(outside, "测试", [], scores)["top4"], [])
        self.assertEqual(len(calls), 3)

    def test_requested_models_and_invalid_scores_never_silently_fall_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            for option in ("encoder", "reranker"):
                with self.subTest(option=option), self.assertRaises(FileNotFoundError):
                    experiment.evaluate(**{option: Path(tmp) / "absent.onnx"})
        pool = list(experiment.DOCUMENTS)[:2]
        for scores in ([1], [1, float("nan")], [1, 2, 3], [[0, 1], [1, 0]]):
            with self.subTest(scores=scores), self.assertRaises(ValueError):
                experiment.rank_case(pool[0], "测试", pool, lambda *_: scores)

    def test_pooling_ignores_padding_and_rejects_invalid_vectors(self):
        tokens = np.array([[[3, 0], [0, 4], [99, 99]]], dtype=np.float32)
        mask = np.array([[1, 1, 0]])
        vector = experiment.pool_embedding(tokens, mask)
        self.assertEqual(vector.dtype, np.float32)
        np.testing.assert_allclose(vector, [0.6, 0.8])
        for invalid in (tokens * 0, tokens * np.nan, tokens[0]):
            with self.assertRaises(ValueError):
                experiment.pool_embedding(invalid, mask)

    def test_paired_change_retains_regressions_even_when_net_change_is_zero(self):
        before = {"a": {"outcome": "hit"}, "b": {"outcome": "ranking_miss"}}
        after = {"a": {"outcome": "candidate_miss"}, "b": {"outcome": "hit"}}
        self.assertEqual(experiment.paired_change(before, after),
                         {"gained": ["b"], "lost": ["a"], "top4_delta_pp": 0.0})


class SemanticMemoryTest(unittest.TestCase):
    def test_runtime_comparison_uses_the_same_synthetic_queries_with_four_slots(self):
        report = experiment.measure_engine(None)
        self.assertEqual(set(report["top4"]), set(experiment.QUERIES))
        self.assertLessEqual(max(len(rows) for rows in report["top4"].values()), 4)
        self.assertEqual(sum(key in hits for key, hits in report["top4"].items()), report["top4_hits"])

    def test_bounded_local_recall_does_not_replace_vectors_or_cross_boundaries(self):
        from human_agent.adapters.storage.sqlite import SQLiteMemoryStore
        from human_agent.core.memory import HippocampalMemoryEngine

        class Encoder:
            seen = []
            def embed_one(self, text):
                self.seen.append(text)
                return b"synthetic" if "VAT" in text or "跨境" in text else b"other"

            def similarity_scores(self, query, blobs):
                return [float(blob == query) for blob in blobs]

        provider = Encoder()
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            self.addCleanup(store.close)
            engine = HippocampalMemoryEngine(store, project_key="A")
            for text, project, ns in (("VAT receipt", "A", "global"), ("VAT PRIVATE", "A", "organ:other"),
                                      ("VAT HIDDEN", "B", "global"), ("VAT EXCLUDED", "A", "global")):
                old = engine.ingest_episode(session_id="old", topic_id=text, user_text=text, assistant_text="ok",
                                            created_at="2020-01-01T00:00:00+00:00", project_key=project, namespace=ns)
                if "EXCLUDED" in text:
                    engine.exclude_episode(text, old.episode_id)
            args = dict(session_id="s", topic_id="now", query="跨境税单")
            self.assertFalse(engine.assemble_context(**args).recent_episodes)
            enhanced = HippocampalMemoryEngine(store, project_key="A", semantic_embedder=provider)
            hits = enhanced.assemble_context(**args).recent_episodes
            self.assertEqual([h.title for h in hits], ["VAT receipt"])
            self.assertFalse(any(key in str(provider.seen) for key in ("HIDDEN", "PRIVATE", "EXCLUDED")))
            self.assertFalse(store.list_episode_embeddings())
            with patch.object(provider, "embed_one", side_effect=RuntimeError("offline")):
                self.assertFalse(enhanced.assemble_context(**args).recent_episodes)
                self.assertTrue(enhanced.assemble_context(**{**args, "query": "VAT receipt"}).recent_episodes)
            store.forget_session("old")
            self.assertFalse(enhanced.assemble_context(**args).recent_episodes)
