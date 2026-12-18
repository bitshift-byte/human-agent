import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from human_agent.bootstrap import assemble_system
from human_agent.contracts import OrganTicket, SubAgentRunOutput
from human_agent.core.acceptance import regression_checks
from human_agent.core.supervisor import SupervisorBrain
from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime


class IsolatedRegression(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.project = root / "work"
        self.project.mkdir()
        (self.project / "number.py").write_text("def delta(a,b): return a-b\n")
        self.suite = root / "held.json"
        self.suite.write_text(
            json.dumps(
                dict(
                    file="number.py",
                    function="delta",
                    target=[[[100, 120], 20]],
                    regression=[[[100, 100], 0]],
                    hidden=[[[100, 80], -20]],
                )
            )
        )
        self.ticket = OrganTicket(
            "fixit",
            "organ_code_hands",
            "修复差值，只修改 number.py，运行测试",
            expected_result="code_change",
            scope_paths=["number.py"],
            requirements=dict(scope=["number.py"], kind="code", enhanced=True, regression_required=True),
        )

    async def execute(self, allowed):
        cases = []

        async def authorize(brain, task, organ, instruction, rule=None):
            cases.append(rule)
            return allowed and rule != "merge_worktree_changes"

        async def edit(runtime, **fields):
            (Path(fields["workspace_override"]) / "number.py").write_text("def delta(a,b): return b-a\n")
            return SubAgentRunOutput(True, "edited")

        with (
            patch.dict(
                os.environ,
                dict(
                    HUMAN_AGENT_DESKTOP="1",
                    HUMAN_AGENT_WORKTREE_BACKEND="snapshot",
                    HUMAN_AGENT_SANDBOX="docker",
                    HUMAN_AGENT_REGRESSION_SUITE=str(self.suite),
                ),
            ),
            patch.object(SupervisorBrain, "authorize_tool_action", authorize),
            patch.object(LangGraphSubAgentRuntime, "run_task", edit),
        ):
            bundle = assemble_system(self.project, enable_dashboard=False)
            self.addCleanup(bundle.store.close)
            self.addCleanup(bundle.telemetry.close)
            if bundle.peers:
                self.addAsyncCleanup(bundle.peers.stop)
            result = await bundle.brain._organs["organ_code_hands"].execute(self.ticket)
        self.assertIn("return a-b", (self.project / "number.py").read_text())
        return result, cases

    def test_restricted_regression_does_not_expose_skills(self):
        from types import SimpleNamespace
        from human_agent.adapters.subagent_runtime.langgraph_runner import BuiltinCodeRuntime

        runtime = BuiltinCodeRuntime(
            None,
            None,
            self.project,
            self.project,
            authorize=None,
            on_artifacts=None,
            skill_roots=[self.project / "private"],
        )
        self.ticket.organ_config = SimpleNamespace(skills=SimpleNamespace(mode="none"))
        self.assertIn(Path("private"), runtime.protected_snapshot_paths(self.ticket))
        self.assertIn(Path(".agents/skills"), runtime.protected_snapshot_paths(self.ticket))

    async def test_denial_before_execution(self):
        result, approvals = await self.execute(False)
        self.assertFalse(result.success)
        self.assertTrue(result.approval_denied)
        self.assertNotIn("merge_worktree_changes", approvals)

    @unittest.skipUnless(os.getenv("HA_LIVE_DOCKER") == "1", "需要本地 Docker")
    async def test_snapshot_real_sandbox_reject_merge(self):
        result, approvals = await self.execute(True)
        self.assertIn("merge_worktree_changes", approvals, result.one_line_summary)
        self.assertFalse(result.merge_approved)
        self.assertTrue(result.verification_passed)
        self.assertRegex(result.regression_readback()["image"], r"^sha256:[a-f0-9]{64}$")
        self.assertEqual(result.regression_readback()["hidden"]["count"], 1)
        self.assertEqual(result.regression_readback()["before"][1]["exit_code"], 1)
