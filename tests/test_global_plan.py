"""Exercise the real plan executor with isolated read/write receipts."""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from human_agent.adapters.acceptance import AcceptanceVerifier
from human_agent.adapters.storage.sqlite import SQLiteGraphStore
from human_agent.contracts import (
    DocumentReview,
    LimbPlan,
    LimbStepSpec,
    OrganResult,
    VerifiedFile,
)
from human_agent.core.orchestration import CerebellumOrchestrator


class PlanChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        db = SQLiteGraphStore(self.root / "brain.db")
        self.addCleanup(db.close)
        self.board = db.open_proprioception(self.root)
        self.paths = [
            "data/artifacts/" + x + ".md" for x in ("table", "report", "appendix")
        ]
        (self.root / "data/artifacts").mkdir(parents=True)
        self.calls = []

    async def run_plan(self, *, revise=False, unchanged=False):
        async def execute(t):
            self.calls.append(t)
            result = OrganResult(t.task_id, t.organ_id, True, "ok")
            if t.review_paths:
                result.document_review = DocumentReview("pass", "审核通过")
            else:
                path = t.scope_paths[0]
                initial = path == self.paths[0]
                text = path
                if revise and (initial or unchanged and "table" in path):
                    text = "```mermaid\nsequenceDiagram\nA->>B: one\n```\n共 18 条消息"
                (self.root / path).write_text(text)
                result.artifact_paths = [path]
                result.document_readbacks = (
                    lambda: VerifiedFile(
                        path, hashlib.sha256(text.encode()).hexdigest(), ()
                    ),
                )
            return result

        steps = [
            LimbStepSpec(
                "write" + str(i),
                "organ_search_eyes",
                "生成",
                scope_paths=[p],
                expected_result="file",
                source_needed=self.paths[0] if i == 1 else None,
                depends_on=["write0"] if i == 1 else [],
            )
            for i, p in enumerate(self.paths)
        ]
        runner = CerebellumOrchestrator(
            Mock(),
            self.board,
            execute_step=execute,
            authorize=Mock(),
            verify=Mock(),
            on_step=lambda r: None,
            organ_ids=["organ_search_eyes"],
            verifier=AcceptanceVerifier(self.root),
        )
        return await runner.execute_plan(LimbPlan("plan_deps", "生成资料", steps))

    async def test_B3_detect_false_pass_and_rebuild_dependent(self):
        result = await self.run_plan(revise=True)
        self.assertTrue(result.success, result.one_line_summary)
        self.assertCountEqual(
            result.artifact_paths,
            [
                "data/artifacts/table-v2.md",
                "data/artifacts/report-v2.md",
                self.paths[2],
            ],
        )
        self.assertIn(
            "table-v2.md",
            next(
                t.source_needed
                for t in self.calls
                if "report-v2.md" in str(t.scope_paths)
            ),
        )
        self.assertEqual(len([t for t in self.calls if t.review_paths]), 2)
        self.assertEqual(len(result.document_readbacks), 3)

    async def test_A6_second_bad_version_is_stopped(self):
        result = await self.run_plan(revise=True, unchanged=True)
        self.assertFalse(result.success)
        self.assertEqual(len([t for t in self.calls if t.review_paths]), 2)


class DiagramTests(unittest.TestCase):
    def test_offline_render(self):
        from human_agent.adapters.acceptance import render_diagrams

        with self.subTest("unsafe directive"):
            self.assertEqual(render_diagrams(["flowchart LR\nclick A foo"]), False)
        outcome = render_diagrams(
            ["flowchart LR\n A --> B", "sequenceDiagram\nA->>B: hi"]
        )
        if outcome is None:
            self.skipTest("Local browser or pinned Mermaid unavailable")
        self.assertTrue(outcome)
        self.assertFalse(render_diagrams(["flowchart LR\n A - > ]"]))
