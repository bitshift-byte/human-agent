"""Objective learning, retrieval-first spawning, and quota contention."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import (
    ActionType, BrainDecision, EventKind, OrganCapabilityProfile, OrganLifecycleStatus,
    OrganOutcome, OrganResult, OrganTicket, SpecialistProposal, SignalLamp, SynapseStatus,
)
from human_agent.core.activation import SpreadingActivator
from human_agent.core.bus import NerveBus
from human_agent.core.dynamic_organs import DynamicOrganManager, OrganPlasticityEngine, SpawnRejected, has_specialist_gap
from human_agent.core.supervisor import SupervisorBrain
from human_agent.contracts import NeuralEvent


def proposed(topic="manifest_review", profile=OrganCapabilityProfile.WORKSPACE_INSPECT):
    return SpecialistProposal(
        topic, "Manifest consistency specialist", profile,
        ["manifest consistency", "manifest schema", "fixture protocol", "schema version", "revision audit"],
        "Compare manifest versions with fixtures.", "Inspect the manifest and cross-check its fixture keys.",
    )


class PlasticityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workspace = Path(directory.name)
        self.db = SQLiteGraphStore(self.workspace / "brain.db")
        self.addCleanup(self.db.close)
        self.store = self.db.open_dynamic_organs(self.workspace)
        self.manager = DynamicOrganManager(self.store)

    def test_success_credit_and_promotion_are_once_per_root(self):
        spec = self.manager.create_trial(proposed(), expected_result="inspect")
        self.assertEqual((spec.status.value, spec.weight), ("trial", 0.62))
        root = OrganOutcome("task1", spec.organ_id, True, 1)
        self.manager.record_outcome(root)
        self.manager.record_outcome(root)
        self.assertEqual(self.store.get_spec(spec.organ_id).weight, 0.66)
        self.manager.record_outcome(OrganOutcome("task2", spec.organ_id, True))
        promoted = self.store.get_spec(spec.organ_id)
        self.assertEqual((promoted.status.value, promoted.weight, promoted.total_runs), ("active", 0.74, 2))
        self.assertEqual(next(e for e in self.db.list_synapses() if e.to_id == spec.organ_id).status, SynapseStatus.ACTIVE)

    def test_first_error_second_error_severe_and_pinned_protection(self):
        spec = self.manager.create_trial(proposed(), expected_result="inspect")
        self.manager.record_outcome(OrganOutcome("task1", spec.organ_id, False))
        after_one = self.store.get_spec(spec.organ_id)
        self.assertEqual((after_one.status.value, after_one.weight), ("trial", 0.37))
        self.manager.record_outcome(OrganOutcome("task2", spec.organ_id, False))
        archived = self.store.get_spec(spec.organ_id)
        self.assertEqual((archived.status.value, archived.weight), ("retired", 0.12))
        self.assertIsNotNone(self.db.get_neuron(spec.organ_id).retired_at)
        self.assertTrue(all(edge.valid_until for edge in self.db.list_synapses(True) if edge.to_id == spec.organ_id))
        with self.assertRaises(SpawnRejected):
            self.manager.create_trial(proposed(), expected_result="inspect")
        severe = self.manager.create_trial(proposed("another"), expected_result="inspect")
        self.manager.record_outcome(OrganOutcome("severe", severe.organ_id, False, spinal_violation=True))
        self.assertEqual(self.store.get_spec(severe.organ_id).status.value, "retired")
        for protected in (replace(spec, pinned=True), replace(spec, origin="builtin")):
            engine = OrganPlasticityEngine()
            protected = engine.apply_organ_outcome(replace(protected, weight=0.26), False, spinal_violation=True)
            self.assertEqual((protected.status.value, protected.weight), ("trial", 0.25))

    def test_user_correction_replaces_previously_credited_receipt(self):
        spec = self.manager.create_trial(proposed(), expected_result="inspect")
        self.manager.record_outcome(OrganOutcome("task1", spec.organ_id, True))
        self.manager.correct_outcome(spec.organ_id, "task1")
        self.manager.correct_outcome(spec.organ_id, "task1")
        current = self.store.get_spec(spec.organ_id)
        self.assertEqual((current.total_passed, current.total_failed, current.weight), (0, 1, 0.37))

    def test_objective_evidence_is_independent_of_model_claim(self):
        engine = OrganPlasticityEngine()
        ticket = OrganTicket("task", "org", "Write", expected_result="code_change", verify_command="some-test")
        result = OrganResult("task", "org", True, "Claims success", changed_files=["a"], commit_sha="sha")
        self.assertFalse(engine.is_success(ticket, result))
        result.verification_passed, result.merge_approved = True, True
        self.assertTrue(engine.is_success(ticket, result))
        finishing_step_failed = OrganResult("plan", "brain", False, "Other step failed", verification_passed=False)
        self.assertIsNone(engine.is_success(ticket, result, plan_outcome=finishing_step_failed))
        result.merge_approved = False
        self.assertFalse(engine.is_success(ticket, result))
        self.assertIsNone(engine.is_success(OrganTicket("task", "org", "Check"), replace(
            result, success=False, merge_approved=None, needs_input=True,
        )))

    def test_gap_and_exploration_only_apply_to_relevant_specialists(self):
        spec = self.manager.create_trial(proposed(), expected_result="inspect")
        activate = SpreadingActivator()
        query = "Inspect manifest consistency, compare the fixtures, then report differences."
        base = activate.activate(self.db, query)
        trial = activate.activate(self.db, query, organ_specs={spec.organ_id: spec})
        energy = base.organ_energies[spec.organ_id]
        self.assertEqual(trial.organ_energies[spec.organ_id], min(1.25, energy + 0.15))
        warm = activate.activate(self.db, query, organ_specs={spec.organ_id: replace(spec, total_passed=3)})
        self.assertEqual(warm.organ_energies[spec.organ_id], min(1.25, energy + 0.0375))
        unrelated = activate.activate(self.db, "weather", organ_specs={spec.organ_id: spec})
        self.assertNotIn(spec.organ_id, unrelated.organ_energies)
        self.assertFalse(has_specialist_gap("你好", {}, {spec.organ_id}))
        self.assertFalse(has_specialist_gap(query, trial.organ_energies, {spec.organ_id}))
        self.assertTrue(has_specialist_gap(query, {}, {spec.organ_id}))

    def test_concurrent_creators_share_the_trial_quota_and_same_topic(self):
        def create(number):
            db = SQLiteGraphStore(self.workspace / "brain.db")
            try:
                manager = DynamicOrganManager(db.open_dynamic_organs(self.workspace))
                return manager.create_trial(proposed(f"fixture_{number}"), expected_result="inspect")
            except SpawnRejected:
                return None
            finally:
                db.close()
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(create, range(8)))
        self.assertEqual(sum(item is not None for item in results), 5)
        self.assertEqual(len(self.store.list_specs(statuses={OrganLifecycleStatus.TRIAL})), 5)
        with self.assertRaises(SpawnRejected):
            self.manager.create_trial(proposed("cli", OrganCapabilityProfile.CLI_DELEGATE), expected_result="inspect")


class SpawnFlowTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, mode):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = SQLiteGraphStore()
        self.addCleanup(db.close)
        bus = NerveBus()
        self.addAsyncCleanup(bus.stop)

        class Brain:
            provider_name = "fixture"

            async def decide(self, desktop):
                return BrainDecision(
                    ActionType.DISPATCH_ORGAN, "派单", "organ_search_eyes", "check fixtures",
                    spawn_specialist=proposed(),
                )

        class Runtime:
            skill_doc_path = None
            trigger_cues = []
            core_summary = "review file"

            def __init__(self, organ_id):
                self.organ_id = self.display_name = organ_id

            async def execute(self, ticket):
                return OrganResult(ticket.task_id, self.organ_id, True, "checked")

        brain = SupervisorBrain(bus, db, Brain())
        self.addAsyncCleanup(brain.stop)
        manager = DynamicOrganManager(db.open_dynamic_organs(Path(tmp.name)), auto_spawn=mode,
                                      on_change=brain.refresh_dynamic_organs)
        brain.register_organ(Runtime("organ_search_eyes"))
        brain.set_dynamic_organs(manager, lambda spec: Runtime(spec.organ_id))
        observed = asyncio.Queue()
        bus.tap(lambda event: observed.put_nowait(event) if event.kind in {
            EventKind.SPINAL_HOLD, EventKind.ORGAN_DISPATCH, EventKind.BRAIN_REPLY,
        } else None)
        bus.start()
        return bus, brain, manager, observed

    async def publish(self, bus, observed, kind, text="Inspect manifest consistency, compare fixtures, then summarize."):
        await bus.publish(NeuralEvent(EventKind.USER_MESSAGE, SignalLamp.YELLOW, "fixture", {"text": text}))
        async with asyncio.timeout(3):
            while (event := await observed.get()).kind != kind:
                pass
        return event

    async def test_auto_spawns_trial_and_reuses_existing_topic(self):
        bus, brain, manager, observed = await self.start("auto")
        first = await self.publish(bus, observed, EventKind.ORGAN_DISPATCH)
        self.assertEqual(first.payload["organ_status"], "trial")
        self.assertEqual(len(manager.store.list_specs()), 1)
        await bus.drain_until_idle()
        await self.publish(bus, observed, EventKind.ORGAN_DISPATCH)
        self.assertEqual(len(manager.store.list_specs()), 1)

    async def test_confirm_denial_never_creates_or_dispatches(self):
        bus, _, manager, observed = await self.start("confirm")
        event = await self.publish(bus, observed, EventKind.SPINAL_HOLD)
        self.assertEqual(manager.store.list_specs(), [])
        await bus.publish(NeuralEvent(EventKind.APPROVAL_RESOLVED, SignalLamp.RED, "fixture",
                                     {"task_id": event.payload["task_id"], "approved": False}))
        await bus.drain_until_idle()
        self.assertEqual(manager.store.list_specs(), [])
        self.assertNotIn(EventKind.ORGAN_DISPATCH, [item.kind for item in observed._queue])

    async def test_confirm_approval_creates_and_dispatches_once(self):
        bus, _, manager, observed = await self.start("confirm")
        event = await self.publish(bus, observed, EventKind.SPINAL_HOLD)
        approval = NeuralEvent(EventKind.APPROVAL_RESOLVED, SignalLamp.RED, "fixture",
                               {"task_id": event.payload["task_id"], "approved": True})
        await bus.publish(approval)
        await bus.publish(approval)
        async with asyncio.timeout(3):
            while (dispatched := await observed.get()).kind != EventKind.ORGAN_DISPATCH:
                pass
        await bus.drain_until_idle()
        self.assertEqual(len(manager.store.list_specs()), 1)
        self.assertEqual(dispatched.payload["organ_origin"], "brain_generated")

    async def test_disabled_spawning_preserves_builtin_fallback(self):
        bus, _, manager, observed = await self.start("off")
        event = await self.publish(bus, observed, EventKind.ORGAN_DISPATCH)
        self.assertEqual(event.payload["organ_id"], "organ_search_eyes")
        self.assertEqual(manager.store.list_specs(), [])
