"""Project habit evidence uses independent root tasks, live rules and explicit reviews."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
import unittest

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import (
    ActivatedNode, HabitContextItem, LearnedHabitSpec, Neuron, NeuronType, OrganResult, OrganTicket,
    TaskContextPack, VerifiedFile, utc_now_iso,
)
from human_agent.core.plasticity import SynapticPlasticity


class ExperienceLearningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "brain.db"
        self.db = self.open_db()
        self.scorer = SynapticPlasticity()
        self.spec = LearnedHabitSpec("blue", "首行", ["蓝杉"], "首行必须是蓝杉简讯")
        [self.hid] = self.scorer.insert_distilled_habits(self.db, [(self.spec, None)], "night")
        self.node = self.db.get_neuron(self.hid)
        [self.edge] = self.db.get_adjacent_synapses([self.hid], limit_per_direction=1)
        self.ticket = OrganTicket(
            "t", "writer", "生成简讯", [self.edge.edge_id], expected_result="file",
            context_pack=TaskContextPack(applied_habits=[
                HabitContextItem(self.node.title, self.node.core_summary, habit_id=self.hid),
            ]),
        )
        self.result = OrganResult(
            "t", "writer", True, "已写入", artifact_paths=["blue.md"],
            file_readback=lambda: VerifiedFile("blue.md", "abc123", ("蓝杉简讯",)),
        )

    def open_db(self):
        db = SQLiteGraphStore(self.path)
        self.addCleanup(db.close)
        return db

    def settle(self, root, project="a", **changes):
        return self.scorer.assess_delivery(
            self.db, replace(self.ticket, root_task_id=root), replace(self.result, **changes), project_key=project,
        )

    def review(self, root, outcome="accepted", project="a", db=None):
        return self.scorer.record_habit_outcome(
            db or self.db, project_key=project, root_task_id=root, habit_id=self.hid, outcome=outcome,
        )

    def read(self, root=None, project="a"):
        return self.scorer.habit_experience(self.db, project_key=project, root_task_id=root)

    def test_compliance_and_outcome_are_distinct_persistent_project_facts(self):
        for root in ("one", "two"):
            self.settle(root)
            self.assertFalse(self.settle(root))
        [trial] = self.read()
        self.assertEqual((trial["met"], trial["accepted"], trial["status"]), (2, 0, "trial"))
        self.assertFalse(self.review("one", project="b"))
        self.assertFalse(self.review("one", outcome="maybe"))
        self.assertTrue(self.review("one"))
        self.assertFalse(self.review("one", "corrected"))
        self.assertTrue(self.review("two"))
        self.settle("one", project="b")
        self.assertTrue(self.review("one", "corrected", project="b"))
        self.db.close()
        self.db = self.open_db()
        [active] = self.read("one")
        [other] = self.read(project="b")
        self.assertEqual((active["accepted"], active["last_outcome"], active["status"]), (2, "accepted", "active"))
        self.assertEqual((other["met"], other["corrected"], other["status"]), (1, 1, "demoted"))
        self.assertEqual(self.db.experienced_habit_ids(), {self.hid})
        self.assertFalse(self.review("missing"))
        self.assertFalse(self.review("two"))
        self.assertEqual(self.read("missing"), [])

    def test_inferred_rule_loses_rank_and_then_stops_only_in_its_project(self):
        other = replace(self.spec, topic_key="date", core_summary="第二行必须是日期")
        [hid] = self.scorer.insert_distilled_habits(self.db, [(other, None)], "night-2")
        neutral = ActivatedNode(self.db.get_neuron(hid), 0.85)
        candidate = ActivatedNode(self.node, 0.86)
        other_node = ActivatedNode(Neuron("c", NeuronType.CONCEPT, "概念", [], ""), 0.9)
        nodes = [candidate, other_node, neutral]

        def ranked(project):
            return self.scorer.rank_habits(self.db, nodes, project_key=project)

        self.settle("one")
        self.assertTrue(self.review("one", "corrected"))
        self.assertEqual(ranked("a"), [neutral, other_node, candidate])
        self.settle("two")
        self.assertTrue(self.review("two", "corrected"))
        self.assertEqual(self.read()[0]["status"], "disabled")
        self.assertNotIn(candidate, ranked("a"))
        self.assertEqual(ranked("b"), nodes)
        self.assertIsNone(self.db.get_neuron(self.hid).retired_at)
        self.assertFalse(self.settle("after"))
        self.assertFalse(self.review("after"))
        self.assertFalse(self.read("after"))
        self.assertEqual(self.db.get_synapses([self.edge.edge_id]), [self.edge])

    def test_insufficient_or_contradictory_evidence_never_promotes_an_inference(self):
        self.settle("no-file", file_readback=None, learning_outcome=True)
        self.settle("invalid", verification_passed=True, verification_exit_code=3)
        self.settle("failed", success=False, verification_passed=False, verification_exit_code=1)
        self.settle("caller-says-failed", success=False, learning_outcome=False)
        [summary] = self.read()
        self.assertEqual((summary["passed"], summary["failed"], summary["status"]), (0, 1, "trial"))
        self.assertFalse(self.read("caller-says-failed"))
        self.assertFalse(self.review("failed"))
        self.assertFalse(self.read("failed")[0]["reviewable"])
        self.assertFalse(self.read("invalid"))
        self.assertEqual(self.read("no-file")[0]["last_verdict"], "unknown")
        self.assertNotIn(self.hid, self.db.experienced_habit_ids())

    def test_verified_pass_and_user_review_do_not_double_count_a_root(self):
        for root in ("one", "two"):
            self.settle(root, verification_passed=True, verification_exit_code=0)
        self.assertEqual(self.read()[0]["status"], "active")
        self.assertTrue(self.review("one", "corrected"))
        [reviewed] = self.read("one")
        [unreviewed] = self.read("two")
        self.assertEqual((reviewed["last_outcome"], reviewed["last_verdict"]), ("corrected", "met"))
        self.assertEqual((unreviewed["last_outcome"], unreviewed["passed"]), ("", 2))
        self.assertEqual((unreviewed["status"], unreviewed["corrected"]), ("demoted", 1))
        self.assertTrue(unreviewed["reviewable"])
        self.assertFalse(reviewed["reviewable"])

    def test_explicit_and_legacy_rules_survive_corrections_but_retirement_blocks_stale_receipts(self):
        for origin in ("unknown", "explicit"):
            with self.subTest(origin=origin):
                hid = "rule-" + origin
                node = replace(self.node, neuron_id=hid, habit_origin=origin, topic_key=hid)
                self.db.upsert_neuron(node)
                edge = replace(self.edge, from_id=hid, to_id=hid, edge_id="edge-" + hid)
                self.db.upsert_synapse(edge)
                self.hid = hid
                self.ticket.used_edge_ids = [edge.edge_id]
                self.ticket.context_pack.applied_habits[0].habit_id = hid
                for i in range(3):
                    root = hid + str(i)
                    self.settle(root)
                    if i < 2:
                        self.assertTrue(self.review(root, "corrected"))
                self.assertEqual(self.read(root)[0]["status"], "protected")
                self.db.forget_habit(hid, utc_now_iso())
                self.assertFalse(self.review(root))
                self.assertEqual(self.read(root), [])
                self.assertFalse(self.settle("new-" + hid))

    def test_review_is_atomic_across_connections_and_rechecks_live_rule(self):
        self.settle("race")
        other = self.open_db()
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(lambda db: self.review("race", db=db), (self.db, other)))
        self.assertEqual(sum(results), 1)
        self.assertEqual(self.read()[0]["accepted"], 1)
        self.settle("stale")
        self.db.upsert_neuron(replace(self.node, core_summary="首行必须是新简讯"))
        self.assertFalse(self.review("stale"))
        self.assertFalse(self.read())
        self.assertFalse(self.settle("old-snapshot"))

    def test_duplicate_inferred_text_merges_cues_without_replacing_protected_rules(self):
        suggestion = replace(self.spec, topic_key="alias", trigger_cues=["蓝杉", "简报"])
        self.assertFalse(self.scorer.insert_distilled_habits(self.db, [(suggestion, None)], "later"))
        self.assertEqual(self.db.get_neuron(self.hid).trigger_cues, ["蓝杉", "简报"])
        self.assertIn(self.hid, self.db.search_dendrite_seeds("简报"))
        self.scorer.encode_new_habit(self.db, self.spec)
        self.scorer.insert_distilled_habits(self.db, [(suggestion, None)], "another")
        self.assertEqual(self.db.get_neuron(self.hid).trigger_cues, ["蓝杉"])

    def test_feedback_on_an_unknown_style_requires_a_user_and_survives_sleep(self):
        from human_agent.adapters.sleep.consolidator import SleepConsolidator

        rule = replace(self.spec, topic_key="style", core_summary="先给出例子，再解释")
        [self.hid] = self.scorer.insert_distilled_habits(self.db, [(rule, None)], "style")
        [edge] = self.db.get_adjacent_synapses([self.hid], limit_per_direction=1)
        self.ticket.used_edge_ids = [edge.edge_id]
        self.ticket.expected_result = "inspect"
        self.ticket.context_pack.applied_habits = [HabitContextItem("风格", rule.core_summary, habit_id=self.hid)]
        for root in ("style-1", "style-2"):
            self.settle(root, verification_passed=True, verification_exit_code=0)
            self.assertEqual(self.read(root)[0]["last_verdict"], "unknown")
            self.assertEqual(self.read(root)[0]["status"], "trial")
            self.assertTrue(self.review(root))
        worker = SleepConsolidator(self.db)
        for _ in range(4):
            worker.run_sleep_cycle()
        self.assertEqual(self.read()[0]["status"], "active")
        self.assertEqual(self.db.get_synapses([edge.edge_id]), [edge])

    def test_rank_drops_forget_and_replacement_between_activation_and_dispatch(self):
        stale = ActivatedNode(self.node, 1)
        self.settle("one")
        self.assertTrue(self.review("one"))
        self.db.forget_habit(self.hid, utc_now_iso())
        self.assertFalse(self.scorer.rank_habits(self.db, [stale], project_key="a"))

    def test_unknown_and_exempt_receipts_never_masquerade_as_verified_success(self):
        self.ticket.user_request = "这次改标题为别的内容"
        self.settle("override", verification_passed=True, verification_exit_code=0)
        self.assertFalse(self.review("override"))
        self.ticket.user_request = ""
        self.settle("no-evidence", file_readback=None, verification_passed=True, verification_exit_code=0)
        self.settle("missing-digest", file_readback=lambda: VerifiedFile("blue.md", "", ("蓝杉简讯",)))
        self.settle("wrong", file_readback=lambda: VerifiedFile("blue.md", "hash", ("别的内容",)),
                    verification_passed=True, verification_exit_code=0)
        [row] = self.read()
        self.assertEqual((row["met"], row["violated"], row["passed"], row["verified_met"]), (0, 1, 2, 0))
        self.assertEqual(row["score"], 0)

    def test_independent_project_acceptance_reorders_a_near_tie_without_inventing_nodes(self):
        [other_id] = self.scorer.insert_distilled_habits(
            self.db, [(replace(self.spec, topic_key="other", core_summary="另一个规则"), None)], "other",
        )
        nodes = [ActivatedNode(self.db.get_neuron(other_id), 0.84), ActivatedNode(self.node, 0.8)]
        self.settle("one")
        self.assertTrue(self.review("one"))
        self.assertEqual(self.scorer.rank_habits(self.db, nodes, project_key="a"), nodes[::-1])
        self.assertEqual(self.scorer.rank_habits(self.db, nodes, project_key="b"), nodes)
        self.assertEqual(self.scorer.rank_habits(self.db, nodes[:1], project_key="a"), nodes[:1])

    def test_legacy_receipts_are_preserved_without_assuming_a_project(self):
        self.db.close()
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("DROP TABLE habit_feedback")
            conn.execute("""CREATE TABLE habit_feedback(
                root_task_id TEXT, task_id TEXT, habit_id TEXT, verdict TEXT, evidence_kind TEXT,
                artifact_digest TEXT, created_at TEXT, PRIMARY KEY(root_task_id, habit_id))""")
            conn.execute("INSERT INTO habit_feedback VALUES ('old','t',?,'met','line-1:v1','x','2026-01-01')",
                         (self.hid,))
        self.db = self.open_db()
        self.assertFalse(self.read())
        self.assertFalse(self.review("old"))
        self.assertFalse(self.settle("old"))
        self.assertFalse(self.read("old"))
        with closing(sqlite3.connect(self.path)) as conn:
            self.assertEqual(conn.execute("SELECT artifact_digest FROM habit_feedback").fetchall(), [("x",)])

    def test_disabled_seed_cannot_activate_a_specialist_even_for_review_only(self):
        from human_agent.contracts import Synapse
        from human_agent.core.activation import SpreadingActivator

        self.db.upsert_neuron(Neuron("dyn_other", NeuronType.ORGAN, "其它专员", ["无关"], "独立工作"))
        self.db.upsert_synapse(Synapse("link_other", self.hid, "dyn_other", weight=.8))
        for root in ("first", "second"):
            self.settle(root)
            self.assertTrue(self.review(root, "corrected"))
        for key in ("a", "b"):
            trace = SpreadingActivator().activate(
                self.db, "蓝杉", top_k=0,
                rank_candidates=lambda nodes: self.scorer.rank_habits(self.db, nodes, project_key=key),
            )
            self.assertEqual(self.hid in trace.seed_ids, key == "b")
            self.assertEqual("dyn_other" in trace.organ_energies, key == "b")
