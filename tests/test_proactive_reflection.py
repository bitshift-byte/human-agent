from __future__ import annotations

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import (
    AppraisalLevel, FeedbackVerdict, ObservationSourceKind, ProactiveBudgetPolicy, ProactiveMode,
    ReflectionEvidence, ReflectionKind,
)
from human_agent.core.proactive import ReflectionEngine


class ProactiveReflectionTests(unittest.TestCase):
    now = 1_800_000_000.0

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "brain.db"
        self.open_store()
        self.engine = ReflectionEngine()

    def open_store(self):
        self.graph = SQLiteGraphStore(self.database)
        self.addCleanup(self.graph.close)
        self.store = self.graph.open_proactive()

    def evidence(self, kind, ident, subject="构建超时", detail="", **kwargs):
        return ReflectionEvidence(kind, "project", "chat", ident, subject, detail, **kwargs)

    def discover(self, *items, session="chat", project="project"):
        return self.engine.discover(items, project_key=project, session_id=session, now=self.now)

    def problem(self, subject="构建超时", *, count=2, session="chat", project="project"):
        items = [ReflectionEvidence(ReflectionKind.RECURRING_PROBLEM, project, session, str(i), subject)
                 for i in range(count)]
        return self.discover(*items, session=session, project=project)[0]

    def record(self, event, offset=0, policy=None):
        return self.engine.record(self.store, event, now=self.now + offset,
                                  policy=policy or ProactiveBudgetPolicy())

    def deliver(self, event, offset=0):
        decision = self.record(event, offset)
        self.assertIsNotNone(decision)
        self.assertEqual(decision.level, AppraisalLevel.NOTIFY_YELLOW)
        self.assertTrue(decision.rationale)
        self.assertFalse(decision.proposed_action_kind or decision.proposed_command or decision.proposed_action_instruction)
        self.store.finish_observation(event.observation_id, "notified_l2", decision)
        self.assertTrue(self.store.mark_delivered(event.observation_id))

    def test_unanswered_goal_requires_known_age_and_a_current_request(self):
        goal = self.evidence(ReflectionKind.OPEN_GOAL, "goal", "整理周报", "还缺本周数据",
                             occurred_at=self.now - 900)
        for age in (899, -1, 15 * 86400, self.now):
            self.assertEqual(self.discover(replace(goal, occurred_at=self.now - age)), [])
        self.assertEqual(self.discover(replace(goal, active=False)), [])
        self.assertEqual(self.discover(goal, replace(goal, occurred_at=self.now - 1)), [])
        event, = self.discover(goal)
        self.assertEqual(event.source_kind, ObservationSourceKind.REFLECTION)
        self.assertIn("本周数据", event.summary)
        self.assertIn("整理周报", event.summary)

    def test_decision_conflict_requires_distinct_active_values_in_exact_scope(self):
        a = self.evidence(ReflectionKind.DECISION_CONFLICT, "a", "数据库", "SQLite")
        b = replace(a, evidence_id="b", detail="PostgreSQL")
        for other in (replace(b, session_id="other"), replace(b, project_key="other"), replace(b, active=False),
                      replace(b, detail=" sqlite "), replace(b, subject="演示数据库"), replace(b, detail=""),
                      replace(b, evidence_id="a")):
            self.assertEqual(self.discover(a, other), [])
        event, = self.discover(a, b)
        self.assertIn("SQLite", event.summary)
        self.assertIn("PostgreSQL", event.summary)
        self.assertEqual(event.fingerprint, self.discover(b, a)[0].fingerprint)
        self.assertEqual(self.discover(replace(a, session_id=""), replace(b, session_id=""), session=""), [])

    def test_recovery_resets_repeated_problem_and_retries_do_not_inflate_count(self):
        first = self.evidence(ReflectionKind.RECURRING_PROBLEM, "a", occurred_at=self.now - 400)
        second = replace(first, evidence_id="b", occurred_at=self.now - 300)
        recovered = replace(first, evidence_id="c", occurred_at=self.now - 200, active=False)
        third = replace(first, evidence_id="d", occurred_at=self.now - 100)
        fourth = replace(first, evidence_id="e", occurred_at=self.now - 50)
        self.assertEqual(self.discover(first, first), [])
        self.assertEqual(self.discover(first, replace(second, session_id="other")), [])
        self.assertEqual(self.discover(first, replace(second, project_key="other")), [])
        self.assertEqual(self.discover(third, first, recovered, second, second), [])
        event, = self.discover(third, fourth, first, recovered, second)
        self.assertEqual(set(event.metadata["evidence_ids"]), {"d", "e"})
        self.assertNotEqual(event.fingerprint, self.discover(first, second)[0].fingerprint)

    def test_skill_opportunity_requires_three_independent_verified_tasks(self):
        first = self.evidence(ReflectionKind.SKILL_OPPORTUNITY, "a", "打包报告", verified=True)
        second, third = replace(first, evidence_id="b"), replace(first, evidence_id="c")
        self.assertEqual(self.discover(first, second, second, replace(third, verified=False)), [])
        self.assertEqual(self.discover(first, second, replace(third, verified="false")), [])
        self.assertEqual(self.discover(first, second, replace(third, active=False)), [])
        event, = self.discover(first, second, third)
        self.assertIn("打包报告", event.summary)
        self.assertIn("3", event.summary)
        self.assertEqual(event.metadata["reflection_kind"], "skill_opportunity")

    def test_private_group_key_separates_similarly_named_workflows_without_being_displayed(self):
        task = self.evidence(ReflectionKind.RECURRING_PROBLEM, "a", "预览失败", group_key="secret/flow-a")
        other = replace(task, evidence_id="b", group_key="secret/flow-b")
        self.assertEqual(self.discover(task, other), [])
        first, = self.discover(task, replace(task, evidence_id="b"))
        second, = self.discover(other, replace(other, evidence_id="a"))
        self.assertNotEqual(first.fingerprint, second.fingerprint)
        self.assertEqual(first.source_id, second.source_id)
        self.assertNotIn("secret/flow", str(first))
        self.assertIsNone(self.record(first))
        self.assertNotIn("secret/flow", str(self.store.journal()))

    def test_only_active_mode_can_notify_and_audit_is_masked_and_persistent(self):
        event = self.problem("发布失败 password=opaque-credential")
        self.store.set_mode(ProactiveMode.OFF)
        self.assertIsNone(self.record(event))
        self.assertFalse(self.store.journal())
        self.store.set_mode(ProactiveMode.OBSERVE_ONLY)
        self.assertIsNone(self.record(event))
        self.assertEqual(self.store.budget(self.now).daily, 0)
        row, = self.store.workspace_observations("chat")
        self.assertEqual(row["stage"], "observed")
        self.assertEqual(row["gate"]["reflection_kind"], "recurring_problem")
        self.assertEqual(row["gate"]["evidence_count"], 2)
        self.assertNotIn("opaque-credential", str(row))
        self.assertFalse(self.store.workspace_observations("other"))
        self.assertFalse(self.store.workspace_observations("chat", notices=True))
        self.store.set_mode(ProactiveMode.ACTIVE)
        self.assertFalse(self.store.mark_delivered(event.observation_id))
        self.deliver(self.problem("发布失败 password=opaque-credential"), 1)
        self.graph.close()
        self.open_store()
        self.assertEqual(len(self.store.workspace_observations("chat", notices=True)), 1)
        self.assertIsNone(self.record(self.problem("发布失败 password=opaque-credential"), 86400))
        self.assertFalse(self.store.proposal_receipts())

    def test_misrouted_event_cannot_consume_budget_or_record_a_suggestion(self):
        self.store.set_mode(ProactiveMode.ACTIVE)
        event = self.problem()
        self.assertIsNone(self.record(replace(event, session_id="other")))
        self.assertIsNone(self.record(replace(event, metadata={})))
        self.assertIsNone(self.record(replace(event, source_kind=ObservationSourceKind.WEBHOOK)))
        self.assertFalse(self.store.journal())

    def test_concurrent_snapshot_replay_reserves_once_and_does_not_flood_the_journal(self):
        self.store.set_mode(ProactiveMode.ACTIVE)
        second_graph = SQLiteGraphStore(self.database)
        self.addCleanup(second_graph.close)
        stores = self.store, second_graph.open_proactive()

        def record(index):
            return self.engine.record(stores[index % 2], self.problem(), now=self.now,
                                      policy=ProactiveBudgetPolicy())

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(record, range(30)))
        self.assertEqual(sum(result is not None for result in results), 1)
        self.assertEqual(self.store.budget(self.now).hourly, 1)
        self.assertLessEqual(len(self.store.journal()), 2)

    def test_feedback_adjusts_only_this_class_in_this_session_and_project(self):
        self.store.set_mode(ProactiveMode.ACTIVE)
        event = self.problem()
        self.deliver(event)
        for _ in range(2):
            state = self.store.apply_feedback(event.observation_id, FeedbackVerdict.DISMISSED, self.now)
        self.assertEqual((state.threshold, state.cooldown_sec, state.dismissed_count), (.63, 3600, 1))
        self.assertIsNone(self.record(self.problem("读取失败"), 1801))
        self.assertEqual(self.store.journal()[0]["drop_reason"], "cooldown")
        self.assertIsNone(self.record(self.problem("读取失败"), 3601))
        self.assertEqual(self.store.journal()[0]["drop_reason"], "below_threshold")
        self.deliver(self.problem("读取失败", count=3), 3620)
        self.deliver(self.problem(session="chat2"), 3621)
        self.deliver(self.problem(project="project2"), 3622)
        goal, = self.discover(self.evidence(ReflectionKind.OPEN_GOAL, "a", occurred_at=self.now - 901))
        self.deliver(goal, 3623)
        self.assertEqual(self.store.attention(goal.source_kind, goal.source_id).threshold, .55)

    def test_mute_is_local_persists_after_prune_and_never_becomes_a_global_habit(self):
        self.store.set_mode(ProactiveMode.ACTIVE)
        event = self.problem()
        self.deliver(event)
        self.store.apply_feedback(event.observation_id, FeedbackVerdict.MUTE_SOURCE, self.now)
        self.assertIsNone(self.record(self.problem("读取失败"), 3601))
        self.assertEqual(self.store.journal()[0]["drop_reason"], "muted")
        self.store.prune(self.now + 15 * 86400)
        self.assertFalse(self.store.attention_overrides("chat2"))
        self.assertFalse(self.store.attention_overrides(None))
        self.assertEqual(self.store.attention_overrides("chat")[0]["source_id"], event.source_id)
        self.assertFalse(self.store.unmute(event.source_kind, event.source_id, session_id="chat2"))
        self.assertTrue(self.store.unmute(event.source_kind, event.source_id, session_id="chat"))
        for i in range(3):
            helpful = self.problem(f"服务 {i}")
            self.deliver(helpful, 16 * 86400 + 3600 * i)
            state = self.store.apply_feedback(helpful.observation_id, FeedbackVerdict.HELPFUL,
                                              self.now + 16 * 86400 + 3600 * i)
        self.assertEqual(state.helpful_count, 3)
        self.assertEqual(self.store.prune(self.now + 17 * 86400)[2], [])
        self.store.close_session("chat")
        self.assertFalse(self.store.attention_overrides("chat"))
        self.assertFalse(self.store.workspace_observations("chat"))

    def test_default_class_cooldown_and_global_budget_survive_reopen(self):
        self.store.set_mode(ProactiveMode.ACTIVE)
        self.deliver(self.problem())
        self.graph.close()
        self.open_store()
        self.assertIsNone(self.record(self.problem("读取失败"), 120))
        self.assertEqual(self.store.journal()[0]["drop_reason"], "cooldown")
        self.assertIsNone(self.record(self.problem("读取失败"), 1801, ProactiveBudgetPolicy(1, 2)))
        self.assertEqual(self.store.journal()[0]["drop_reason"], "budget_exhausted")
        self.assertEqual(self.store.budget(self.now + 1802).daily, 1)

    def test_reconcile_cancels_only_stale_deferred_notices_in_this_scope(self):
        self.store.set_mode(ProactiveMode.ACTIVE)
        first, other = self.problem(), self.problem(project="other")
        for event in (first, other):
            decision = self.record(event)
            self.store.finish_observation(event.observation_id, "notified_l2", decision)
        self.engine.reconcile(self.store, [self.problem(count=3)], project_key="project", session_id="chat")
        self.assertTrue(self.store.can_deliver(first.observation_id))
        self.engine.reconcile(self.store, [], project_key="project", session_id="chat")
        self.assertFalse(self.store.can_deliver(first.observation_id))
        self.assertFalse(self.store.mark_delivered(first.observation_id))
        self.assertTrue(self.store.can_deliver(other.observation_id))
        self.assertEqual(len(self.store.deferred_notices()), 1)
