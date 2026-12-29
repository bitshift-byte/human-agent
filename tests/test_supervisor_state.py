"""Tests for SupervisorBrain explicit state containers and backward-compatible aliases."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import ApprovalMode, ContextWindowPolicy
from human_agent.core.bus import NerveBus
from human_agent.core.supervisor import SupervisorBrain
from human_agent.core.supervisor.state import (
    ApprovalPolicyState,
    MemorySessionState,
    OrganRegistryState,
    TaskRuntimeState,
)


class SupervisorStateTests(unittest.TestCase):
    def _make_brain(self, tmp: str) -> SupervisorBrain:
        store = SQLiteGraphStore(Path(tmp) / "brain.db")
        self.addCleanup(store.close)
        return SupervisorBrain(
            bus=NerveBus(),
            store=store,
            llm=SimpleNamespace(provider_name="test"),  # type: ignore[arg-type]
            context_epoch_mode="shadow",
            context_window_policy=ContextWindowPolicy(model_window=16000),
        )

    def test_state_containers_initialized(self) -> None:
        with TemporaryDirectory() as tmp:
            brain = self._make_brain(tmp)
            self.assertIsInstance(brain._task_state, TaskRuntimeState)
            self.assertIsInstance(brain._policy_state, ApprovalPolicyState)
            self.assertIsInstance(brain._organ_state, OrganRegistryState)
            self.assertIsInstance(brain._session_state, MemorySessionState)
            self.assertEqual(brain._session_state.context_epoch_mode, "shadow")
            self.assertEqual(brain._session_state.window_policy.model_window, 16000)

    def test_legacy_aliases_share_state_with_containers(self) -> None:
        with TemporaryDirectory() as tmp:
            brain = self._make_brain(tmp)
            # TaskRuntimeState
            self.assertIs(brain._active_tasks, brain._task_state.active_tasks)
            self.assertIs(brain._recent_tasks, brain._task_state.recent_tasks)
            brain._cancelled_tasks.add("t-1")
            self.assertIn("t-1", brain._task_state.cancelled_tasks)

            # ApprovalPolicyState
            brain.set_approval_mode(ApprovalMode.WORKSPACE_AUTO)
            self.assertEqual(brain._policy_state.approval_mode, ApprovalMode.WORKSPACE_AUTO)
            self.assertEqual(brain._approval_mode, ApprovalMode.WORKSPACE_AUTO)
            brain.set_fast_review_skip(True)
            self.assertTrue(brain._policy_state.fast_review_skip)
            brain.set_pre_dispatch_intuition_enabled(False)
            self.assertFalse(brain._policy_state.pre_dispatch_intuition_enabled)

            # OrganRegistryState
            self.assertIs(brain._organs, brain._organ_state.organs)
            self.assertIs(brain._dynamic_specs, brain._organ_state.dynamic_specs)

            # MemorySessionState
            self.assertIs(brain._contexts, brain._session_state.contexts)
            self.assertIs(brain._default_context, brain._session_state.default_context)
            self.assertIs(brain._latest_funnel, brain._session_state.latest_funnel)
            self.assertIs(brain._latest_memory_meta, brain._session_state.latest_memory_meta)
            self.assertIs(brain._memory_writes, brain._session_state.memory_writes)

    def test_context_coordinator_reads_and_discards_session_state(self) -> None:
        with TemporaryDirectory() as tmp:
            brain = self._make_brain(tmp)
            ctx = brain._context("s-1")
            self.assertIs(brain._session_state.contexts["s-1"], ctx)
            brain._session_state.latest_funnel["s-1"] = {"candidates": 7, "selected": 3}
            self.assertEqual(brain.get_latest_funnel("s-1"), {"candidates": 7, "selected": 3})
            brain._session_state.latest_memory_meta["s-1"] = ("s-1::topic", "hello")
            brain.discard_session("s-1")
            self.assertNotIn("s-1", brain._session_state.contexts)
            self.assertNotIn("s-1", brain._session_state.latest_funnel)
            self.assertNotIn("s-1", brain._session_state.latest_memory_meta)


if __name__ == "__main__":
    unittest.main()
