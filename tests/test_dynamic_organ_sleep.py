"""Nightly specialist aging is recoverable, idempotent, and graph-aware."""
from __future__ import annotations

import tempfile
import unittest
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from human_agent.adapters.sleep import DynamicOrganSleep
from human_agent.adapters.sleep.consolidator import SleepConsolidator
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import OrganLifecycleStatus
from human_agent.core.dynamic_organs import DynamicOrganManager
from test_dynamic_organ_plasticity import proposed

UTC = timezone.utc


class DynamicSleepTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        self.db_file = self.workspace / "brain.db"
        self.db = SQLiteGraphStore(self.db_file)
        self.addCleanup(self.db.close)
        self.store = self.db.open_dynamic_organs(self.workspace)
        self.manager = DynamicOrganManager(self.store)
        self.clock = datetime(2026, 12, 8, 19, tzinfo=UTC)
        self.sleep = DynamicOrganSleep(self.store, zone=ZoneInfo("Asia/Shanghai"), now=lambda: self.clock)

    def create(self, topic, *, pinned=False, **state):
        raw = asdict(proposed(topic))
        raw.pop("anchor_concept_id")
        raw.pop("rationale")
        spec = self.manager.create_manual({**raw, "pinned": pinned})
        spec = replace(spec, created_at="2026-11-01T00:00:00+00:00", **state)
        self.store.upsert_spec(spec)
        return spec

    async def test_trial_aged_per_night_with_restart_and_new_trial_exemption(self):
        trial = self.create("old", status=OrganLifecycleStatus.TRIAL, weight=.62)
        young = self.manager.create_trial(proposed("young"), expected_result="inspect")
        self.store.upsert_spec(replace(young, created_at="2026-12-08T17:00:00+00:00",
                                       trigger_cues=["y1","y2","y3","y4","y5"]))
        consolidator = SleepConsolidator(self.db, api_key="", dynamic_organ_sleep=self.sleep)
        first = await consolidator.run_sleep_cycle_async(scheduled_night="2026-12-09")
        self.assertTrue(first.organ_lifecycle_changes)
        self.assertEqual(self.store.get_spec(trial.organ_id).weight, .527)
        self.assertEqual(self.store.get_spec(young.organ_id).weight, .62)
        reopened = SQLiteGraphStore(self.db_file)
        self.addCleanup(reopened.close)
        store = reopened.open_dynamic_organs(self.workspace)
        worker = SleepConsolidator(
            reopened, api_key="", dynamic_organ_sleep=DynamicOrganSleep(store, now=lambda: self.clock),
        )
        again = await worker.run_sleep_cycle_async(scheduled_night="2026-12-09")
        self.assertEqual(again.organ_lifecycle_changes, [])
        self.assertEqual(store.get_spec(trial.organ_id).weight, .527)
        self.clock = datetime(2026, 12, 9, 19, tzinfo=UTC)
        await worker.run_sleep_cycle_async(scheduled_night="2026-12-10")
        self.assertEqual(store.get_spec(trial.organ_id).status, OrganLifecycleStatus.RETIRED)
        self.assertIsNotNone(reopened.get_neuron(trial.organ_id).retired_at)

    async def test_active_dormancy_then_thirty_days_archive_and_pinned_survival(self):
        old = self.create("old", weight=.46, last_used_at="2026-11-24T00:00:00+00:00")
        pinned = self.create("locked", pinned=True, weight=.46)
        # Separate these workflows so similarity deduplication does not retire the aging fixture.
        self.store.upsert_spec(replace(pinned, trigger_cues=["a1","b2","c3","d4","e5"]))
        self.sleep.run("2026-12-09")
        d = self.store.get_spec(old.organ_id)
        self.assertEqual((d.status.value, d.weight), ("dormant", .437))
        self.assertIsNone(self.db.get_neuron(old.organ_id).retired_at)
        self.assertNotIn(old.organ_id, self.db.search_dendrite_seeds(old.display_name))
        self.assertIsNone(self.manager.wake_named(f"介绍一下「{old.display_name}」"))
        self.assertEqual(self.store.get_spec(pinned.organ_id).weight, .46)
        self.clock = datetime(2027, 1, 6, 19, tzinfo=UTC)
        self.sleep.run("2027-01-07")
        self.assertEqual(self.store.get_spec(old.organ_id).status.value, "dormant")
        self.clock = datetime(2027, 1, 7, 19, tzinfo=UTC)
        self.sleep.run("2027-01-08")
        self.assertEqual(self.store.get_spec(old.organ_id).status.value, "retired")
        self.assertIsNone(self.manager.wake_named(f"请使用「{old.display_name}」核对记录"))
        revived, confirmation_only = self.manager.wake_named(f"请复活「{old.display_name}」")
        self.assertTrue(confirmation_only)
        self.assertEqual(revived.status.value, "active")
        self.assertIn(old.organ_id, self.db.search_dendrite_seeds(old.display_name))

    async def test_high_overlap_and_same_topic_require_confirmation_and_never_retire_pinned(self):
        winner = self.create("same", pinned=True)
        loser = self.create("same", weight=.9)
        overlap = self.create("other")
        another_pinned = self.create("same", pinned=True)
        self.store.upsert_spec(replace(overlap, trigger_cues=[*winner.trigger_cues[:4], "additional cue"]))
        self.store.upsert_spec(replace(another_pinned, weight=.25))
        changes = self.sleep.run("2026-12-09")
        self.assertFalse(any("合并" in item for item in changes))
        for item in (loser, overlap):
            self.assertEqual(self.store.get_spec(item.organ_id).status.value, "active")
        self.assertNotIn("additional cue", self.store.get_spec(winner.organ_id).trigger_cues)
        for _ in range(2):
            proposals = self.manager.growth.snapshot()["proposals"]
            self.manager.growth.decide(proposals[0]["proposal_id"], approved=True)
        for item in (loser, overlap):
            saved = self.store.get_spec(item.organ_id)
            self.assertEqual((saved.status.value, saved.retired_reason), ("retired", f"merged_into:{winner.organ_id}"))
        self.assertEqual(self.store.get_spec(another_pinned.organ_id).status.value, "active")
        self.assertIn("additional cue", self.store.get_spec(winner.organ_id).trigger_cues)

    async def test_failed_night_transaction_rolls_back_then_retries(self):
        trial = self.create("failing", status=OrganLifecycleStatus.TRIAL, weight=.62)
        persist = self.store.upsert_spec
        def fail_after_write(spec, **kwargs):
            persist(spec, **kwargs)
            raise OSError("simulated disk failure")
        with patch.object(self.store, "upsert_spec", side_effect=fail_after_write):
            with self.assertRaises(OSError):
                self.sleep.run("2026-12-09")
        self.assertEqual(self.store.get_spec(trial.organ_id).weight, .62)
        self.assertIsNone(self.store.get_spec(trial.organ_id).last_decay_night)
        self.sleep.run("2026-12-09")
        self.assertEqual(self.store.get_spec(trial.organ_id).weight, .527)

    async def test_new_overlap_after_confirmed_merge_requires_its_own_confirmation(self):
        first = self.create("a", weight=.9)
        middle = self.create("b", weight=.8)
        third = self.create("c", weight=.7)
        common = ["shared1", "shared2", "shared3", "shared4", "shared5", "shared6"]
        self.store.upsert_spec(replace(first, trigger_cues=[*common, "a1", "a2"]))
        self.store.upsert_spec(replace(middle, trigger_cues=[*common, "b1", "b2"]))
        self.store.upsert_spec(replace(third, trigger_cues=[*common[:2], "a1", "a2", "b1", "b2"]))
        first_changes = self.sleep.run("2026-12-09")
        self.assertFalse(any("合并" in item for item in first_changes))
        (proposal,) = self.manager.growth.snapshot()["proposals"]
        self.manager.growth.decide(proposal["proposal_id"], approved=True)
        self.assertEqual(self.store.get_spec(middle.organ_id).status.value, "retired")
        self.assertEqual(self.sleep.run("2026-12-09"), [])
        self.assertEqual(self.store.get_spec(third.organ_id).status.value, "active")
        (new_overlap,) = self.manager.growth.snapshot()["proposals"]
        self.assertNotEqual(proposal["proposal_id"], new_overlap["proposal_id"])
        self.manager.growth.decide(new_overlap["proposal_id"], approved=True)
        self.assertEqual(self.store.get_spec(third.organ_id).status.value, "retired")
