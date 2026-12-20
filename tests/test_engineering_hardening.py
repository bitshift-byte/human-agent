"""Targeted tests for engineering hardening: decoupled embeddings, LLM factory, health status, IM gate, bilingual memory."""

from __future__ import annotations

import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from human_agent.adapters.embedding.hybrid_embedder import HybridEmbeddingProvider
from human_agent.adapters.llm import PROVIDER_DEFAULT_BASE_URLS, build_llm_client
from human_agent.adapters.storage.sqlite import SQLiteMemoryStore
from human_agent.bootstrap import assemble_system
from human_agent.core.memory import FactSlotRegistry, HippocampalMemoryEngine, extract_open_fact_proposals


class TestDecoupledEmbeddings(unittest.TestCase):
    def test_uses_dedicated_embedding_env_vars_and_reports_status(self) -> None:
        env = {
            "OPENAI_API_KEY": "chat-key",
            "OPENAI_BASE_URL": "https://chat-gateway.example/v1",
            "OPENAI_EMBEDDING_MODEL": "text-embedding-3-small",
            "OPENAI_EMBEDDING_BASE_URL": "https://embed-gateway.example/v1",
            "OPENAI_EMBEDDING_API_KEY": "embed-key",
        }
        with patch.dict(os.environ, env, clear=False), patch(
            "human_agent.adapters.embedding.hybrid_embedder.provider.OpenAI"
        ) as mock_openai:
            provider = HybridEmbeddingProvider()
            mock_openai.assert_called_once()
            _, kwargs = mock_openai.call_args
            self.assertEqual(kwargs["api_key"], "embed-key")
            self.assertEqual(kwargs["base_url"], "https://embed-gateway.example/v1")
            st = provider.status()
            self.assertEqual(st["backend"], "remote")
            self.assertEqual(st["model"], "text-embedding-3-small")
            self.assertEqual(st["base_url"], "https://embed-gateway.example/v1")
            self.assertEqual(st["fallback_count"], 0)

    def test_loopback_ollama_embedding_needs_no_api_key(self) -> None:
        env = {
            "OPENAI_EMBEDDING_MODEL": "nomic-embed-text",
            "OPENAI_EMBEDDING_BASE_URL": "http://127.0.0.1:11434/v1",
        }
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("OPENAI_API_KEY", None)
            os.environ.pop("OPENAI_EMBEDDING_API_KEY", None)
            with patch("human_agent.adapters.embedding.hybrid_embedder.provider.OpenAI") as mock_openai:
                provider = HybridEmbeddingProvider()
                mock_openai.assert_called_once()
                _, kwargs = mock_openai.call_args
                self.assertEqual(kwargs["api_key"], "local")
                self.assertEqual(kwargs["base_url"], "http://127.0.0.1:11434/v1")
                self.assertEqual(provider.status()["backend"], "remote")

    def test_remote_embedding_failure_logs_warning_and_counts_fallback(self) -> None:
        with patch("human_agent.adapters.embedding.hybrid_embedder.provider.OpenAI") as mock_openai:
            client = MagicMock()
            client.embeddings.create.side_effect = RuntimeError("gateway 503")
            mock_openai.return_value = client
            provider = HybridEmbeddingProvider(
                embedding_model="text-embedding-3-small",
                api_key="sk-secret",
                base_url="https://embed.example/v1",
            )
            with self.assertLogs("human_agent.adapters.embedding.hybrid_embedder.provider", level=logging.WARNING) as logs:
                blob = provider.embed_one("hello world")
            self.assertGreater(len(blob), 0)
            self.assertTrue(any("falling back" in msg for msg in logs.output))
            st = provider.status()
            self.assertEqual(st["fallback_count"], 1)
            self.assertEqual(st["last_error"], "RuntimeError")
            self.assertNotIn("sk-secret", str(st))


class TestLLMProviderFactory(unittest.TestCase):
    def test_presets_and_heuristic_mode(self) -> None:
        for preset, expected_url in PROVIDER_DEFAULT_BASE_URLS.items():
            with patch.dict(os.environ, {"HUMAN_AGENT_LLM_PROVIDER": preset}, clear=False):
                os.environ.pop("OPENAI_BASE_URL", None)
                os.environ.pop("OPENAI_MODEL", None)
                os.environ.pop("OPENAI_API_KEY", None)
                client = build_llm_client(api_key="test-key")
                self.assertEqual(client._base_url, expected_url)

        ollama = build_llm_client(provider="ollama", api_key="", base_url=None, model=None)
        self.assertEqual(ollama._api_key, "local")
        self.assertEqual(ollama._base_url, PROVIDER_DEFAULT_BASE_URLS["ollama"])

        offline = build_llm_client(provider="heuristic")
        self.assertIn("local-heuristic", offline.provider_name)

    def test_invalid_provider_raises(self) -> None:
        with self.assertRaises(ValueError):
            build_llm_client(provider="unknown_vendor")


class TestHealthSnapshotAndIMGate(unittest.TestCase):
    def test_im_gateway_opt_out_and_health_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            env = {
                "HUMAN_AGENT_ENABLE_IM_GATEWAY": "0",
                "HUMAN_AGENT_SPACE_MODE": "disabled",
                "HUMAN_AGENT_DECISIONS": "0",
            }
            with patch.dict(os.environ, env, clear=False):
                system = assemble_system(
                    workspace_dir=workspace,
                    db_path=workspace / "brain.db",
                    enable_dashboard=False,
                    include_user_skills=False,
                )
                try:
                    self.assertIsNone(system.im_gateway)
                    snap = system.brain.get_status_snapshot()
                    self.assertIn("health", snap)
                    health = snap["health"]
                    self.assertEqual(health["embedding_backend"], "hash_fallback")
                    self.assertEqual(health["embedding_fallback_count"], 0)
                    self.assertEqual(health["memory_degraded_errors"], 0)
                    self.assertEqual(
                        health["frozen_subsystems_enabled"],
                        {"peer_space": False, "im_gateway": False, "cognition_decisions": False},
                    )
                finally:
                    system.store.close()


class TestBilingualMemoryHeuristics(unittest.TestCase):
    def test_english_slot_extraction_and_bitemporal_supersede(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteMemoryStore(Path(tmp) / "memory.db")
            try:
                engine = HippocampalMemoryEngine(store=store, project_key="demo")
                engine.ingest_episode(
                    session_id="s1",
                    topic_id="s1::t1",
                    project_key="demo",
                    user_text="We use postgres for this service.",
                    assistant_text="Noted.",
                )
                active = {e.relation: e.dst_id for e in engine.query_facts()}
                self.assertEqual(active.get("uses_database"), "choice:postgres")

                engine.ingest_episode(
                    session_id="s1",
                    topic_id="s1::t1",
                    project_key="demo",
                    user_text="Actually, we switched to sqlite.",
                    assistant_text="Updated.",
                )
                active_after = {e.relation: e.dst_id for e in engine.query_facts()}
                self.assertEqual(active_after.get("uses_database"), "choice:sqlite")
            finally:
                store.close()

    def test_english_open_slots_and_strict_uncertainty_rejection(self) -> None:
        proposals = extract_open_fact_proposals("Our project ci_provider uses github_actions.")
        self.assertEqual(len(proposals), 1)
        self.assertEqual((proposals[0].slot_key, proposals[0].value), ("ci_provider", "github_actions"))

        for_proposals = extract_open_fact_proposals("We standardized on ruff for code_style.")
        self.assertEqual(len(for_proposals), 1)
        self.assertEqual((for_proposals[0].slot_key, for_proposals[0].value), ("code_style", "ruff"))

        # Questions, hypotheticals, quotes, and negations must be rejected.
        rejected = [
            "Should we use postgres?",
            "Maybe we use sqlite for this project.",
            "We do not use mongodb.",
            '"We use postgres" is just an example.',
            "如果数据库用 postgres 呢？",
        ]
        registry = FactSlotRegistry()
        for sample in rejected:
            self.assertEqual(extract_open_fact_proposals(sample), [], sample)
            from human_agent.core.memory.fact_slots import extract_assertions

            self.assertEqual(registry.technology_choices(extract_assertions(sample)), {}, sample)


if __name__ == "__main__":
    unittest.main()
