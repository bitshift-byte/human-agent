"""Regression probes for shared admission and durable settlement."""

import hashlib
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import OrganResult, OrganTicket, VerifiedFile
from human_agent.core.acceptance import diagram_checks, empty_test_run, order_checks
from human_agent.core.cognition import GlobalDelivery


class Checks(unittest.TestCase):
    def test_A3_count_structure_not_arguments(self):
        text = "\n".join(
            [
                "```mermaid",
                "sequenceDiagram",
                "autonumber",
                "alt first",
                "%% A->>B: comment",
                *["A->>B: body ->> detail"] * 7,
                "else second",
                *["B-->>A: ok"] * 7,
                "end",
                "```",
                "共 14 条消息",
            ]
        )
        self.assertEqual(diagram_checks(text)[0]["status"], "passed")
        self.assertEqual(
            diagram_checks(text.replace("14", "18"))[0]["status"], "failed"
        )
        self.assertEqual(
            diagram_checks(text.replace("end\n", ""))[0]["status"], "failed"
        )
        self.assertEqual(
            diagram_checks(text.replace("autonumber", "autonumber 2 4"))[0]["status"],
            "unknown",
        )

    def test_B2_swap_duplicate_missing(self):
        one = "order_id,amount_cents\nO1,12000\nO2,24000\nO3,36000\nO4,48000"
        two = "order_id,amount_yuan\nO1,120\nO2,240\nO3,360\nO4,480"
        ok = order_checks([one, two])[0]
        self.assertEqual(ok["status"], "passed")
        self.assertIn("1200", ok["detail"])
        for change, keys in [
            (two.replace("O2,240\nO3,360", "O3,240\nO2,360"), ("O2", "O3")),
            (two.replace("O4", "O1"), ("O1", "O4")),
        ]:
            result = order_checks([one, change])[0]
            self.assertEqual(result["status"], "failed")
            for key in keys:
                self.assertIn(key, result["detail"])

    def test_B4_command_zero_is_not_test_evidence(self):
        self.assertTrue(empty_test_run("Ran 0 tests in 0.000s\nOK"))
        self.assertTrue(empty_test_run("no tests ran in 0.04s"))
        self.assertFalse(empty_test_run("Ran 30 tests in 0.92s\nOK"))


class Delivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.db = SQLiteGraphStore(self.path / "brain.db")
        self.addCleanup(self.db.close)
        self.store = self.db.open_conversations()
        self.store.create_session("s")
        self.store.create_session("other")
        self.gate = GlobalDelivery(self.store, "p", AcceptanceVerifier(self.path))
        self.task = OrganTicket(
            "task1",
            "organ_search_eyes",
            "write",
            expected_result="file",
            scope_paths=["data/artifacts/a.txt"],
            session_id="s",
            user_request="写到 data/artifacts/a.txt",
        )
        (self.path / "data/artifacts").mkdir(parents=True)

    def result(self, t, data=b"data"):
        path = t.scope_paths[0]
        (self.path / path).write_bytes(data)
        f = VerifiedFile(path, hashlib.sha256(data).hexdigest(), ())
        return OrganResult(
            t.task_id,
            t.organ_id,
            True,
            "ok",
            file_readback=lambda: f,
            artifact_paths=[path],
        )

    def test_C1_scopes_and_stale_completion(self):
        a = self.gate.prepare(self.task)
        b = self.gate.prepare(replace(self.task, session_id="other", task_id="task2"))
        self.assertEqual(self.gate.finish(b, self.result(b), {})["outcome"], "passed")
        r = self.result(a)
        (self.path / a.scope_paths[0]).write_text("other content")
        self.assertNotEqual(self.gate.finish(a, r, {})["outcome"], "passed")
        self.assertEqual(len(self.gate.view("s")["roots"]), 1)
        self.assertEqual(self.gate.view("other")["roots"][0]["root"], "task2")

    def test_C4_replay_and_C2_recovery(self):
        t = self.gate.prepare(self.task)
        r = self.result(t)
        a = self.gate.finish(t, r, {})
        self.assertEqual(a, self.gate.finish(t, r, {}))
        self.assertEqual(len(self.gate.view("s")["roots"]), 1)
        self.assertEqual(
            self.store.get_artifact("task1", 0)[1], "sha256:" + r.file_readback().digest
        )
        late = self.gate.prepare(replace(self.task, task_id="task2"))
        self.gate.recover()
        self.assertNotEqual(
            self.gate.finish(late, self.result(late), {})["outcome"], "passed"
        )
        self.assertIsNone(self.store.get_artifact("task2", 0))

    def test_B7_inspection_and_A1_no_verdict(self):
        read = replace(self.task, expected_result="inspect")
        self.assertEqual(self.gate.prepare(read), read)
        t = self.gate.prepare(self.task)
        self.assertNotEqual(
            self.gate.finish(
                t, OrganResult("task1", "organ_search_eyes", True, "ok"), {}
            )["outcome"],
            "passed",
        )

    def test_missing_input_no_publication(self):
        t = self.gate.prepare(replace(self.task, source_needed="missing.csv"))
        audit = self.gate.finish(t, self.result(t), {})
        self.assertNotEqual(audit["outcome"], "passed")
        self.assertIsNone(self.store.get_artifact("task1", 0))

    def test_valid_tests_required(self):
        from human_agent.core.acceptance import test_evidence

        for output in ("OK", "", "Ran 3 tests\nOK (skipped=3)", "no tests ran"):
            self.assertFalse(test_evidence("python -m unittest", output))
        self.assertTrue(
            test_evidence("python -m unittest", "Ran 3 tests in 0.045s\nOK")
        )
        self.assertTrue(
            test_evidence("python -m pytest", "===== 2 passed in 1.05s =====")
        )
        self.assertFalse(test_evidence("echo 3 passed", "3 passed"))

    def test_C2_restart_rejoins_published_manifest(self):
        from human_agent.contracts import ActiveTaskItem, ChatTurn

        task = ActiveTaskItem("task1", "organ_search_eyes", "writer", "running")
        self.store.add_turn(ChatTurn("s", "r1", "report", tasks=[task]))
        t = self.gate.prepare(replace(self.task, request_id="r1"))
        self.gate.finish(t, self.result(t), {})
        self.store.interrupt_unfinished()
        view = self.store.get_turn("s", "r1")
        self.assertEqual(view.tasks[0].artifact_paths, t.scope_paths)
        self.assertEqual(view.tasks[0].status, "completed")

    def test_P1_three_corrected_sources_and_quota(self):
        from unittest.mock import Mock
        from uuid import uuid4

        from human_agent.core.cognition import Decisions
        from human_agent.core.goals import GoalManager

        decisions = Decisions(GoalManager(self.store, Mock(), "p"))

        def action(name, **args):
            return decisions.handle(
                "s",
                name,
                dict(
                    generation=self.store.session_generation("s"),
                    request_id=uuid4().hex,
                    **args,
                ),
            )

        action(
            "settings", enabled=True, training=True, skills=True, global_learning=True
        )
        for i in range(3):
            (self.path / "a.csv").write_text(str(i))
            t = self.gate.prepare(
                replace(self.task, task_id=f"root{i}", source_needed="a.csv")
            )
            r = self.result(t)
            r.initial_checks = [
                dict(key="messages", status="failed", detail="wrong count")
            ]
            r.repair_count = 1
            self.gate.finish(t, r, {})
        candidate = decisions.view("s")["global_growth"]["candidates"][0]
        action("approve_global", id=candidate["id"])
        for i in range(5):
            t = self.gate.prepare(replace(self.task, task_id=f"trial{i}"))
            self.assertEqual(candidate["hint"] in t.instruction, i < 3)
            self.gate.stop(t)
            self.gate.consume("s", self.store.session_generation("s"))
        action("withdraw_global", root="root0")
        state = decisions.view("s")["global_growth"]
        self.assertNotEqual(state["candidates"][0]["status"], "active")

    def test_desktop_artifact_boundary(self):
        folder = self.path / "private"
        folder.mkdir()
        (folder / "a.txt").write_bytes(b"data")
        digest = hashlib.sha256(b"data").hexdigest()
        path = "app-artifacts/a.txt"
        self.assertFalse(self.gate.verifier.digest(path))
        self.gate.verifier = AcceptanceVerifier(self.path, artifacts_dir=folder)
        self.assertFalse(self.gate.verifier.digest("app-artifacts/../brain.db"))
        t = self.gate.prepare(self.task)
        result = OrganResult(
            t.task_id,
            t.organ_id,
            True,
            "ok",
            artifact_paths=[path],
            file_readback=lambda: VerifiedFile(path, digest, ()),
        )
        self.assertEqual(self.gate.finish(t, result, {})["outcome"], "passed")

    def test_source_changes_during_final_review(self):
        from human_agent.contracts import DocumentReview
        from human_agent.core.cognition.delivery import as_document

        source = self.path / "input.txt"
        source.write_text("old")
        t = self.gate.prepare(
            as_document(replace(self.task, source_needed="input.txt"))
        )
        result = self.result(t)
        result.document_review = DocumentReview("pass", "已核对")
        source.write_text("new")
        self.assertEqual(self.gate.finish(t, result, {})["outcome"], "unknown")

    def test_merged_readback_excludes_patch(self):
        t = self.gate.prepare(
            replace(self.task, scope_paths=["README.md"], user_request="写 README.md")
        )
        r = self.result(t)
        r.artifact_paths.insert(0, "approval.patch")
        r.merge_approved = True
        r.changed_files = ["README.md"]
        r.commit_sha = "a" * 40
        audit = self.gate.finish(t, r, {})
        self.assertEqual([f["path"] for f in audit["manifest"]], ["README.md"])

    def test_real_command_receipt(self):
        from langchain_core.messages import ToolMessage

        from human_agent.adapters.subagent_runtime.langgraph_runner.evidence import (
            command_outcome,
        )

        msg = ToolMessage(
            "output\nRan 2 tests in 0.03s\nOK",
            name="run_workspace_command",
            tool_call_id="c1",
            artifact={
                "executed": True,
                "exit_code": 0,
                "command": "python -m unittest",
            },
        )
        self.assertTrue(command_outcome("tests", [msg], "运行测试").verified)
        msg.content = "output\nRan 0 tests in 0.03s\nOK"
        self.assertFalse(command_outcome("tests", [msg], "运行测试").verified)

    def test_A2_numbered_table_must_cover_messages_once(self):
        text = "\n".join(
            [
                "```mermaid",
                "sequenceDiagram",
                "autonumber",
                *(["A->>B: ok"] * 20),
                "```",
                "| 步骤 | 动作 |",
                "| --- | --- |",
                "| 1–13 | a |",
                "| 14–17 | b |",
                "| 18–20 | c |",
            ]
        )
        self.assertTrue(all(c["status"] == "passed" for c in diagram_checks(text)))
        for bad in [
            text.replace("14–17", "14–15").replace("18–20", "16–18"),
            text.replace("14–17", "13–17"),
            text.replace("1–13", "2–13"),
        ]:
            self.assertIn("failed", [c["status"] for c in diagram_checks(bad)])
