import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from human_agent.bootstrap import assemble_system
from human_agent.contracts import OrganTicket, SubAgentRunOutput


class BuiltinCodeRuntimeTest(unittest.IsolatedAsyncioTestCase):
    async def test_desktop_enables_builtin_plans_and_merges_only_after_approval(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {
            "HUMAN_AGENT_DESKTOP": "1", "HUMAN_AGENT_WORKTREE_BACKEND": "auto",
        }):
            root = Path(directory)
            project = root / "number.py"
            project.write_text("value = 1\n")
            decisions = [False, True]
            receipts = []
            from human_agent.core.supervisor import SupervisorBrain

            async def authorize(brain, task, organ, instruction, rule=None):
                self.assertEqual(project.read_text(), "value = 1\n")
                self.assertFalse((root / ".git").exists())
                self.assertEqual(rule, "merge_worktree_changes")
                self.assertIn("number.py", instruction)
                patch_path = root / f"data/logs/{task}_changes.patch"
                self.assertIn("+value = 4", patch_path.read_text())
                receipts.append(task)
                return decisions.pop(0)

            async def run_task(runtime, **fields):
                copy = Path(fields["workspace_override"]) / project.name
                self.assertNotEqual(copy.resolve(), project.resolve())
                self.assertEqual(copy.read_text(), "value = 1\n")
                copy.write_text("value = 4\n")
                return SubAgentRunOutput(True, "edited", artifact_paths=[project.name])

            with patch.object(SupervisorBrain, "authorize_tool_action", authorize), patch(
                "human_agent.adapters.subagent_runtime.langgraph_runner.LangGraphSubAgentRuntime.run_task", run_task,
            ):
                bundle = assemble_system(root, enable_dashboard=False)
                self.addCleanup(bundle.telemetry.close)
                self.addCleanup(bundle.store.close)
                if bundle.peers is not None:
                    self.addAsyncCleanup(bundle.peers.stop)
                self.assertIn("organ_code_hands", bundle.brain._organs)
                self.assertIn("organ_search_eyes", bundle.brain._organs)
                self.assertEqual(bundle.brain._plan_organ.cerebellum.organ_ids, {"organ_code_hands", "organ_search_eyes"})
                self.assertFalse({"organ_codex", "organ_claude_code", "organ_opencode"} & bundle.brain._organs.keys())
                organ = bundle.brain._organs["organ_code_hands"]

                def ticket(name):
                    return OrganTicket(name, organ.organ_id, "Update number.py from 1 to 4",
                                       expected_result="code_change", scope_paths=[project.name])

                rejected = await organ.execute(ticket("reject"))
                self.assertFalse(rejected.success)
                self.assertFalse(rejected.merge_approved)
                self.assertFalse(Path(rejected.worktree.worktree_path).exists())
                self.assertEqual(project.read_text(), "value = 1\n")
                approved = await organ.execute(ticket("approve"))
                self.assertTrue(approved.success, approved.one_line_summary)
                self.assertTrue(approved.merge_approved)
                self.assertEqual(receipts, ["reject", "approve"])
                self.assertEqual(project.read_text(), "value = 4\n")

    async def test_verified_file_survives_approved_checkout_cleanup_only(self):
        from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
        from human_agent.core.supervisor import SupervisorBrain
        from human_agent.adapters.subagent_runtime.langgraph_runner import LangGraphSubAgentRuntime

        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {
            "HUMAN_AGENT_DESKTOP": "1", "HUMAN_AGENT_WORKTREE_BACKEND": "auto",
        }):
            root = Path(directory)
            (root / "readme.md").write_text("初始基线")
            async def write(runtime, **fields):
                receipts = {}
                tools = build_workspace_tools(Path(fields["workspace_override"]), write_receipts=receipts)
                writer = next(t for t in tools if t.name == "write_workspace_file")
                writer.invoke({"rel_path": "memo.md", "content": "蓝杉简讯"})
                return SubAgentRunOutput(True, "已写入", artifact_paths=["memo.md"], file_readback=receipts["memo.md"])

            with patch.object(SupervisorBrain, "authorize_tool_action", side_effect=[False, True]), patch.object(
                LangGraphSubAgentRuntime, "run_task", write,
            ):
                bundle = assemble_system(root, enable_dashboard=False)
                self.addCleanup(bundle.telemetry.close)
                self.addCleanup(bundle.store.close)
                if bundle.peers is not None:
                    self.addAsyncCleanup(bundle.peers.stop)
                organ = bundle.brain._organs["organ_code_hands"]
                for allowed in (False, True):
                    result = await organ.execute(OrganTicket(
                        f"write{int(allowed)}", organ.organ_id, "生成 memo.md", expected_result="file",
                    ))
                    self.assertEqual(result.success, allowed, result.one_line_summary)
                    self.assertEqual((root / "memo.md").exists(), allowed)
                    self.assertFalse(Path(result.worktree.worktree_path).exists())
                    if allowed:
                        self.assertIn("memo.md", result.artifact_paths)
                        self.assertEqual(result.file_readback().lines[0], "蓝杉简讯")
                        (root / "memo.md").write_text("被替换")
                        self.assertIsNone(result.file_readback())
