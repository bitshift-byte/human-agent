from __future__ import annotations

import time
import unittest
from datetime import datetime, timedelta, timezone

from human_agent.adapters.sleep.consolidator import SleepConsolidator
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import (
    AppraisalDecision, AppraisalLevel, FeedbackVerdict, ObservationEvent, ObservationSourceKind, ProactiveMode,
)
from human_agent.core.proactive import ProspectiveTracker, SalienceGate


class ProactiveFeedbackTests(unittest.TestCase):
    def setUp(self):
        self.graph = SQLiteGraphStore()
        self.addCleanup(self.graph.close)
        self.store = self.graph.open_proactive()
        self.store.set_mode(ProactiveMode.ACTIVE)
        self.gate = SalienceGate()
        self.now = time.time()

    def observe(self, label, now, *, source="ci"):
        event = ObservationEvent.create(
            ObservationSourceKind.WEBHOOK, source, label, "需要查看测试回执", severity_hint=.95,
        )
        reserved = self.store.record_observation(event, now, lambda state: self.gate.evaluate(
            state, severity=.95, source_kind=event.source_kind,
        ))
        if reserved:
            self.store.finish_observation(event.observation_id, "notified_l2", AppraisalDecision(
                AppraisalLevel.NOTIFY_YELLOW, True, .9, .7, "已确认", "测试无法通过。",
            ))
            self.store.mark_delivered(event.observation_id)
        return event, reserved

    def test_feedback_is_immediate_and_retry_safe(self):
        alarm, _ = self.observe("先前告警", self.now)
        for _ in range(2):
            self.store.apply_feedback(alarm.observation_id, FeedbackVerdict.DISMISSED, self.now + 1)
        self.assertEqual(self.store.attention(alarm.source_kind, "ci").threshold, .63)
        self.assertEqual(self.store.attention(alarm.source_kind, "ci").cooldown_sec, 3600)
        _, allowed = self.observe("不同问题", self.now + 1801)
        self.assertFalse(allowed)
        self.assertEqual(self.store.journal()[0]["drop_reason"], "cooldown")
        _, allowed = self.observe("不同问题", self.now + 3610)
        self.assertFalse(allowed)
        self.assertEqual(self.store.journal()[0]["drop_reason"], "below_threshold")

        helpful, _ = self.observe("有效告警", self.now + 3700, source="useful")
        self.store.apply_feedback(helpful.observation_id, FeedbackVerdict.HELPFUL, self.now + 3700)
        self.assertEqual(self.store.attention(helpful.source_kind, "useful").threshold, .51)
        handled, _ = self.observe("另一条有效告警", self.now + 3701, source="useful")
        self.store.apply_feedback(handled.observation_id, FeedbackVerdict.HANDLED, self.now + 3701)
        self.assertEqual(self.store.attention(handled.source_kind, "useful").threshold, .47)
        muted, _ = self.observe("要屏蔽的告警", self.now + 3701, source="silent")
        self.store.apply_feedback(muted.observation_id, FeedbackVerdict.MUTE_SOURCE, self.now + 3701)
        _, allowed = self.observe("再次出现", self.now + 3702, source="silent")
        self.assertFalse(allowed)
        self.assertEqual(self.store.journal()[0]["drop_reason"], "muted")
        self.assertTrue(self.store.unmute(muted.source_kind, "silent"))
        self.assertTrue(self.observe("屏蔽已解除", self.now + 3703, source="silent")[1])

    def test_night_expires_old_observations_and_distills_verified_source_once(self):
        past = datetime.now(timezone.utc) - timedelta(days=15)
        old, _ = self.observe("旧观察", past.timestamp())
        expiry = ProspectiveTracker().create("旧事项", ["过期"], "超过时限", now=past, hours=1)
        self.store.add_intention(expiry, past.isoformat())
        for index in range(3):
            event, _ = self.observe(f"确认有效 {index}", self.now - 400 + index, source="ci:build")
            self.store.apply_feedback(event.observation_id, FeedbackVerdict.HELPFUL, self.now - 400 + index)
        worker = SleepConsolidator(self.graph, proactive_store=self.store, api_key="")
        self.assertTrue(worker.run_sleep_cycle().success)
        self.assertTrue(worker.run_sleep_cycle().success)
        self.assertIsNone(self.store.observation(old.observation_id))
        self.assertEqual(self.store.list_intentions(None)[0].status, "expired")
        habits = [n for n in self.graph.list_neurons() if (n.topic_key or "").startswith("proactive_attention_")]
        self.assertEqual(len(habits), 1)
