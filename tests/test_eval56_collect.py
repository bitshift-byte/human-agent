"""Read-only collection from real, disposable workspace databases."""
import hashlib
from importlib.util import find_spec
import json
import os
from pathlib import Path
import tempfile
import unittest

from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import ActiveTaskItem, ChatTurn, OrganTicket
from human_agent.core.evaluation import fingerprint
from human_agent.core.goals import quote


class Collection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        self.project = hashlib.sha256(os.fsencode(self.workspace.resolve())).hexdigest()
        self.path = self.workspace / "brain.db"
        self.graph = SQLiteGraphStore(self.path)
        self.addCleanup(self.graph.close)
        self.db = self.graph.open_conversations()
        self.rates = {"private-model": {"input": 3, "cached": 1, "output": 5}}
        self.db.create_session("private-s")
        self.gen = self.db.session_generation("private-s")
        task = ActiveTaskItem("private-task", "o", "private", "", status="completed",
                              followup_timeline=[dict(duration_ms=4, summary="private")])
        self.db.add_turn(ChatTurn("private-s", "private-request", "private", status="replied", tasks=[task]))
        ticket = OrganTicket("private-task", "o", "private", session_id="private-s")
        state = dict(root="private-task", outcome="passed", checks=[], artifact_digest=fingerprint("draft"),
                     repair_count=0, rework_tracked=True, metric="销售额", sensitive="private")
        self.db.settle_acceptance(self.project, self.gen, ticket, "monthly", state)
        self.graph._conn.execute("""
            INSERT INTO workspace_goals(project_key, session_id, goal_id, revision, state_json)
            VALUES (?, 'private-s','private-goal',1,'{"status":"completed"}')
        """, (self.project,))
        self.graph._conn.commit()

    def call(self, key, role, request):
        self.assertTrue(self.db.reserve_model(self.project, "private-s", self.gen, "private-goal", request,
                                              key, role, "private-model", 100, {}))
        usage = dict(prompt_tokens=6, completion_tokens=4, total_tokens=10, cached_tokens=3)
        self.db.settle_model(key, usage, 10, quote("private-model", usage, self.rates))

    def collect(self):
        self.assertIsNotNone(find_spec("scripts.eval56_collect"), "missing SQLite collection")
        from scripts.eval56_collect import collect
        return collect(self.path, self.workspace, "private-s", "private-task", self.rates,
                       source=fingerprint("source"), material=fingerprint("material"))

    def test_scoped_rounds_charges_hashes_and_read_only(self):
        self.call("a", "planning", "planning")
        self.call("b", "decision", "private-request")
        self.call("c", "specialist", "retry")
        for field in ("amount", "period"):
            self.db.learn_report(self.project, "private-s", "private-task", dict(
                action=field, digest=fingerprint("draft"), generation=self.gen, operation=field*3,
                round_id="private-same-round"))
        with self.db.decision_scope(self.project, "private-s", self.gen):
            for i, root in enumerate(["private-task", "other"]):
                self.db.put_decision("correction", str(i), dict(root=root, round_id="private-different-round", category="code"))
        total = self.graph._conn.total_changes
        receipt = self.collect()
        self.assertNotIn("private", json.dumps(receipt))
        self.assertNotIn(str(self.workspace), json.dumps(receipt))
        self.assertEqual(receipt["call_costs_micros"], [32, 32, 32])
        self.assertEqual(receipt["decision_tokens"], [10])
        self.assertEqual(receipt["duration_ms"], [4])
        self.assertEqual(len(receipt["correction_turns"]), 2)
        self.assertEqual(receipt["raw_final"], fingerprint("draft"))
        self.assertEqual(self.graph._conn.total_changes, total)
        self.assertEqual(self.collect(), receipt)
        self.rates["private-model"]["input"] = 5
        with self.assertRaisesRegex(ValueError, "price"):
            self.collect()

    def test_missing_unpriced_receipts_and_recreated_session(self):
        receipt = self.collect()
        self.assertIsNone(receipt["decision_tokens"])
        self.assertIsNone(receipt["call_costs_micros"])
        self.assertTrue(self.db.reserve_model(self.project, "private-s", self.gen, "private-goal", "private-request",
                                              "private-call", "decision", "private-model", 10, {}))
        receipt = self.collect()
        self.assertEqual(receipt["call_costs_micros"], [None])
        self.assertEqual(receipt["decision_tokens"], [None])
        self.db.delete_session("private-s")
        self.db.create_session("private-s")
        with self.assertRaisesRegex(ValueError, "root"):
            self.collect()

    def test_cross_workspace_source_rejected_without_collecting_other_scope(self):
        from scripts.eval56_collect import collect
        other = self.workspace / "other-workspace"
        other.mkdir()
        self.call("a", "decision", "private-request")
        with self.assertRaisesRegex(ValueError, "project"):
            collect(self.path, other, "private-s", "private-task", self.rates,
                    source=fingerprint("source"), material=fingerprint("material"))
        alternate = SQLiteGraphStore(other / "brain.db")
        self.addCleanup(alternate.close)
        h = alternate.open_conversations()
        h.create_session("private-s")
        task = ActiveTaskItem("private-task", "o", "", "", status="completed")
        h.add_turn(ChatTurn("private-s", "private-request", "private", status="replied", tasks=[task]))
        ticket = OrganTicket("private-task", "o", "private", session_id="private-s")
        project = hashlib.sha256(os.fsencode(other.resolve())).hexdigest()
        h.settle_acceptance(project, h.session_generation("private-s"), ticket, "monthly",
                            dict(root="private-task", outcome="passed", checks=[], artifact_digest=fingerprint("other")))
        receipt = collect(other / "brain.db", other, "private-s", "private-task", self.rates,
                          source=fingerprint("source"), material=fingerprint("material"))
        self.assertNotEqual(receipt["root"], self.collect()["root"])
        self.assertIsNone(receipt["decision_tokens"])
        self.assertIsNone(receipt["correction_turns"])
        self.assertEqual(self.collect()["decision_tokens"], [10])

    def test_session_reuse_same_second_and_outside_observation_window_do_not_contribute_votes(self):
        import time
        from datetime import datetime, timezone
        from scripts.eval56_collect import collect

        def iso(t):
            return datetime.fromtimestamp(t, timezone.utc).isoformat(timespec="seconds")

        conn = self.graph._conn
        start = int(time.time()) - 100000
        with conn:
            conn.execute("UPDATE workspace_sessions SET created_at=?", (iso(start),))
            conn.execute("UPDATE workspace_turns SET state_json=json_set(state_json,'$.created_at',?)", (iso(start+2),))
            for key, ts in (("old",start-5), ("same-second",start+.99), ("before-turn", start+1),
                            ("ambiguous-turn",start+2.5), ("valid",start+3),
                            ("after-one-day",start+90000), ("future",start+120000)):
                conn.execute("""
                    INSERT INTO observation_journal(observation_id,source_kind,source_id,fingerprint,
                        title,summary,session_id,salience_score,threshold,stage,feedback,notice_delivered,created_at,recorded_at)
                    VALUES (?, 'event', 'source', 'fingerprint', '', '', 'private-s', 1, 1, 'notified_l2',
                        'helpful', 1, ?, ?)
                """, (key, iso(ts), ts))
        self.assertEqual(self.collect()["feedback"], {fingerprint(k):"helpful" for k in ("valid", "after-one-day")})
        def one_day():
            return collect(self.path, self.workspace, "private-s", "private-task", self.rates,
                           source=fingerprint("source"), material=fingerprint("material"), observation_days=1)
        self.assertEqual(one_day()["feedback"], {fingerprint("valid"):None})
        with conn:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(observation_journal)")}
            if "generation" not in cols:
                conn.execute("ALTER TABLE observation_journal ADD COLUMN generation TEXT")
            if "feedback_at" not in cols:
                conn.execute("ALTER TABLE observation_journal ADD COLUMN feedback_at REAL")
            conn.execute("UPDATE observation_journal SET generation=?,feedback_at=recorded_at+1", (self.gen,))
            conn.execute("UPDATE observation_journal SET generation='prior' WHERE observation_id='after-one-day'")
        self.assertEqual(self.collect()["feedback"], {fingerprint("valid"):"helpful"})
        self.assertEqual(one_day()["feedback"], {fingerprint("valid"):"helpful"})
        with conn:
            conn.execute("UPDATE observation_journal SET feedback_at=?", (start+90000,))
        self.assertEqual(one_day()["feedback"], {fingerprint("valid"):None})

    def test_retried_step_does_not_turn_the_new_final_artifact_into_the_first_draft(self):
        from scripts.eval56_collect import collect
        for root, failed in (("first-root", True), ("retry-root", False)):
            task = ActiveTaskItem(root, "o", "", "", status="failed" if failed else "completed")
            self.db.add_turn(ChatTurn("private-s", root, "private", status="replied", tasks=[task]))
            ticket = OrganTicket(root, "o", "private", session_id="private-s")
            state = dict(root=root, outcome="failed" if failed else "passed", repair_count=0, step_key="step",
                         first_failed=failed, checks=[dict(key="mom",status="failed" if failed else "passed")])
            if not failed:
                state["artifact_digest"] = fingerprint("retry")
            self.db.settle_acceptance(self.project, self.gen, ticket, "monthly", state)

        def retry(first=None):
            return collect(self.path, self.workspace, "private-s", "retry-root", self.rates,
                           source=fingerprint("source"), material=fingerprint("material"), first=first)
        self.assertIsNone(retry()["raw_first"])
        self.assertEqual(retry()["raw_final"], fingerprint("retry"))
        self.assertEqual(retry(fingerprint("original"))["raw_first"], fingerprint("original"))
