"""File completion and compliance with each adopted rule are separate facts."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from unittest.mock import patch

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.contracts import (
    HabitContextItem, LearnedHabitSpec, OrganResult, OrganTicket, SignalLamp, TaskContextPack,
)
from human_agent.core.plasticity import SynapticPlasticity


class HabitEvidenceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.db = SQLiteGraphStore(self.root / "brain.db")
        self.addCleanup(self.db.close)
        self.scorer = SynapticPlasticity()
        self.habits, self.edges = [], []
        for key, rule in (("header", "首行必须是蓝杉简讯"), ("date", "第二行必须是2026-12-17"), ("tone", "语气亲切")):
            habit, [edge], _ = self.scorer.encode_new_habit(self.db, LearnedHabitSpec(key, key, ["蓝杉"], rule))
            self.habits.append(HabitContextItem(key, rule, habit_id=habit.neuron_id))
            self.edges.append(edge.edge_id)
        pack = TaskContextPack(applied_habits=self.habits)
        self.ticket = OrganTicket("t", "eyes", "生成蓝杉简讯", self.edges, expected_result="file",
                                  root_task_id="root", context_pack=TaskContextPack.from_dict(
                                      asdict(pack)))
        self.writes = writes = {}
        tools = build_workspace_tools(self.root, write_receipts=writes)
        self.write = next(tool for tool in tools if tool.name == "write_workspace_file")
        self.write.invoke({"rel_path": "memo.md", "content": "蓝杉简讯\n2026-12-16"})
        self.result = OrganResult("t", "eyes", True, "已生成", lamp=SignalLamp.GREEN, learning_outcome=True,
                                  artifact_paths=["memo.md"], file_readback=writes["memo.md"])

    def verdicts(self):
        with closing(sqlite3.connect(self.root / "brain.db")) as conn:
            rows = conn.execute("SELECT habit_id, verdict FROM habit_feedback").fetchall()
        return {key: value for key, value in rows}

    def test_quoted_first_line_with_explicit_plain_text_constraint(self):
        rule = "这个长期偏好：以后所有蓝杉备忘录文件，第一行必须固定为「蓝杉简讯」，不要加 Markdown 符号"
        def matched(summary):
            item = replace(self.habits[0], summary=summary)
            ticket = replace(self.ticket, context_pack=TaskContextPack(applied_habits=[item]))
            return self.scorer.matches_template(ticket, self.result.file_readback())

        self.assertTrue(matched(rule))
        self.assertFalse(matched(rule + "，同时必须翻译正文"))
        self.assertFalse(matched(rule.replace("蓝杉简讯", "另一项")))
        self.assertFalse(matched(rule.replace("必须固定为", "不再使用")))

    def test_only_verified_item_gains_credit_and_retries_are_idempotent(self):
        updated = self.scorer.assess_delivery(self.db, self.ticket, self.result)
        self.assertEqual([edge.edge_id for edge in updated], self.edges[:1])
        self.assertEqual(self.verdicts(), dict(zip(
            (h.habit_id for h in self.habits), ("met", "violated", "unknown"), strict=True,
        )))
        other = SQLiteGraphStore(self.root / "brain.db")
        self.addCleanup(other.close)
        self.assertFalse(self.scorer.assess_delivery(other, replace(self.ticket, task_id="retry"),
                                                     replace(self.result, task_id="retry")))
        self.assertEqual([self.db.get_synapses([eid])[0].success_streak for eid in self.edges], [1, 0, 0])
        self.assertTrue(all(self.db.get_neuron(h.habit_id).retired_at is None for h in self.habits))

    def test_refused_missing_failed_and_unrelated_results_cannot_credit(self):
        for change in ({"approval_denied": True}, {"needs_input": True}, {"success": False},
                       {"verification_passed": False}, {"task_id": "old"}, {"organ_id": "other"},
                       {"spinal_violation": True}, {"merge_approved": False}, {"baseline_approved": False}):
            self.assertFalse(self.scorer.assess_delivery(self.db, self.ticket, replace(self.result, **change)))
        self.assertEqual(self.verdicts(), {})

    def test_content_replaced_after_write_or_missing_receipt_is_unknown(self):
        (self.root / "memo.md").write_text("蓝杉简讯\n2026-12-17", encoding="utf-8")
        self.assertFalse(self.scorer.assess_delivery(self.db, self.ticket, self.result))
        self.assertEqual(set(self.verdicts().values()), {"unknown"})
        self.assertFalse(self.scorer.assess_delivery(self.db, replace(self.ticket, root_task_id="next"),
                                                     replace(self.result, file_readback=None)))

    def test_replacement_and_unselected_edges_are_not_credited(self):
        self.scorer.encode_new_habit(self.db, LearnedHabitSpec("header", "新要求", ["蓝杉"], "首行必须是新标题"))
        self.assertFalse(self.scorer.assess_delivery(self.db, replace(self.ticket, used_edge_ids=self.edges[:1]),
                                                     self.result))
        self.assertEqual(self.verdicts(), {})

    def test_exception_and_unverifiable_rule_never_create_a_penalty(self):
        ticket = replace(self.ticket, user_request="这次临时改标题为蓝杉特报")
        self.assertFalse(self.scorer.assess_delivery(self.db, ticket, self.result))
        self.assertEqual(self.verdicts()[self.habits[0].habit_id], "not_applicable")

    def test_rollback_and_concurrent_replay(self):
        with patch.object(self.db, "_write_synapse", side_effect=sqlite3.OperationalError("busy")):
            with self.assertRaises(sqlite3.OperationalError):
                self.scorer.assess_delivery(self.db, self.ticket, self.result)
        self.assertEqual(self.verdicts(), {})
        other = SQLiteGraphStore(self.root / "brain.db")
        self.addCleanup(other.close)
        with ThreadPoolExecutor(max_workers=2) as workers:
            updates = list(workers.map(lambda db: self.scorer.assess_delivery(db, self.ticket, self.result),
                                       (self.db, other)))
        self.assertEqual(sum(map(len, updates)), 1)

    def test_explicit_miss_interrupts_a_streak_without_erasing_the_preference(self):
        first = self.scorer.assess_delivery(self.db, self.ticket, self.result)[0]
        self.write.invoke({"rel_path": "memo.md", "content": "错误标题\n2026-12-16"})
        wrong = replace(self.result, file_readback=self.writes["memo.md"])
        self.scorer.assess_delivery(self.db, replace(self.ticket, root_task_id="miss"), wrong)
        [after] = self.db.get_synapses(self.edges[:1])
        self.assertEqual((after.weight, after.success_streak), (first.weight, 0))
        self.write.invoke({"rel_path": "memo.md", "content": "蓝杉简讯\n2026-12-16"})
        self.scorer.assess_delivery(self.db, replace(self.ticket, root_task_id="next"), self.result)
        [last] = self.db.get_synapses(self.edges[:1])
        self.assertEqual((last.status.value, last.success_streak), ("trial", 1))

    def test_only_overridden_item_is_exempt(self):
        ticket = replace(self.ticket, user_request="这次改一下日期，标题照常")
        self.scorer.assess_delivery(self.db, ticket, self.result)
        self.assertEqual(self.verdicts()[self.habits[0].habit_id], "met")
        self.assertEqual(self.verdicts()[self.habits[1].habit_id], "not_applicable")
        ticket = replace(ticket, user_request="这次标题用蓝杉特报，第二行不变", root_task_id="once")
        self.assertFalse(self.scorer.assess_delivery(self.db, ticket, self.result))
        with closing(sqlite3.connect(self.root / "brain.db")) as conn:
            self.assertEqual(dict(conn.execute(
                "SELECT habit_id, verdict FROM habit_feedback WHERE root_task_id = 'once'"
            ))[self.habits[0].habit_id], "not_applicable")

    def test_review_of_superseded_followup_does_not_write_back(self):
        from unittest.mock import Mock
        from human_agent.contracts import ActiveTaskItem, BrainReviewAction, BrainReviewDecision
        from human_agent.core.bus import NerveBus
        from human_agent.core.supervisor import SupervisorBrain

        brain = SupervisorBrain(bus=NerveBus(), store=self.db, llm=Mock())
        brain._context(None).superseded_tasks.add("root")
        task = ActiveTaskItem("root", "eyes", "核对员", "复核中")
        with patch.object(brain, "_deliver_organ_result") as deliver:
            brain._finish_review(replace(self.ticket, followup_round=1), self.result, task,
                                 BrainReviewDecision(BrainReviewAction.DELIVER), Mock())
        deliver.assert_not_called()
        self.assertEqual(self.verdicts(), {})
