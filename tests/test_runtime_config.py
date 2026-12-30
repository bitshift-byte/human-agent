"""Unit tests for typed bootstrap RuntimeConfig and FrozenSubsystemSwitches."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from human_agent.bootstrap import RuntimeConfig, assemble_system


class TestRuntimeConfig(unittest.TestCase):
    def test_defaults_separate_mainline_and_frozen_switches(self) -> None:
        cfg = RuntimeConfig.from_env({}, is_desktop=False)
        self.assertEqual(cfg.frame_policy.model_window, 32000)
        self.assertEqual(cfg.frame_policy.target_frame_tokens, 2000)
        self.assertTrue(cfg.fast_review_skip)
        self.assertTrue(cfg.auto_repair)
        self.assertEqual(cfg.max_parallel_steps, 3)
        self.assertEqual(cfg.sandbox_backend, "auto")
        self.assertEqual(cfg.worktree_backend, "auto")
        self.assertTrue(cfg.enable_cli_organs)
        self.assertEqual(cfg.proactive_interval_sec, 60)
        self.assertTrue(cfg.frozen.im_gateway_enabled)
        self.assertTrue(cfg.frozen.cognition_decisions_enabled)
        self.assertTrue(cfg.frozen.skills_learning_enabled)
        self.assertEqual(cfg.frozen.global_delivery_mode, "enforce")

    def test_desktop_defaults_and_clamps(self) -> None:
        cfg = RuntimeConfig.from_env(
            {
                "HUMAN_AGENT_MODEL_CONTEXT_WINDOW": "1000",
                "HUMAN_AGENT_PROACTIVE_INTERVAL_SEC": "2",
                "HUMAN_AGENT_ENABLE_IM_GATEWAY": "0",
                "HUMAN_AGENT_DECISIONS": "0",
                "HUMAN_AGENT_GLOBAL_DELIVERY": "shadow",
                "HUMAN_AGENT_SANDBOX": "docker",
                "HUMAN_AGENT_REGRESSION_SUITE": "tests/smoke.py",
            },
            is_desktop=True,
        )
        self.assertFalse(cfg.enable_cli_organs)
        self.assertEqual(cfg.worktree_backend, "snapshot")
        self.assertEqual(cfg.frame_policy.model_window, 4000)
        self.assertEqual(cfg.proactive_interval_sec, 5)
        self.assertFalse(cfg.frozen.im_gateway_enabled)
        self.assertFalse(cfg.frozen.cognition_decisions_enabled)
        self.assertFalse(cfg.frozen.skills_learning_enabled)
        self.assertEqual(cfg.frozen.global_delivery_mode, "shadow")
        self.assertEqual(cfg.regression_suite, "tests/smoke.py")

    def test_invalid_rates_or_delivery_mode_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            RuntimeConfig.from_env({"HUMAN_AGENT_MODEL_RATES": "[]"})
        with self.assertRaises(ValueError):
            RuntimeConfig.from_env({"HUMAN_AGENT_GLOBAL_DELIVERY": "invalid"})

    def test_max_parallel_steps_clamps_and_handles_invalid_values(self) -> None:
        self.assertEqual(RuntimeConfig.from_env({"HUMAN_AGENT_MAX_PARALLEL_STEPS": "0"}).max_parallel_steps, 1)
        self.assertEqual(RuntimeConfig.from_env({"HUMAN_AGENT_MAX_PARALLEL_STEPS": "99"}).max_parallel_steps, 6)
        self.assertEqual(RuntimeConfig.from_env({"HUMAN_AGENT_MAX_PARALLEL_STEPS": "4"}).max_parallel_steps, 4)
        self.assertEqual(RuntimeConfig.from_env({"HUMAN_AGENT_MAX_PARALLEL_STEPS": "abc"}).max_parallel_steps, 3)

    def test_assemble_system_attaches_runtime_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            system = assemble_system(
                root,
                db_path=root / "brain.db",
                enable_dashboard=False,
                include_user_skills=False,
            )
            try:
                self.assertIsNotNone(system.config)
                assert system.config is not None
                self.assertEqual(system.config.frame_policy.target_frame_tokens, 2000)
            finally:
                system.telemetry.close()
                if system.shadow_store is not None:
                    system.shadow_store.close()
                system.store.close()


if __name__ == "__main__":
    unittest.main()
