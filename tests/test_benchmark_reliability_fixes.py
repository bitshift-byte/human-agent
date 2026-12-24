"""Regression tests for sandbox, code_change verification, soft-landing, fast tools, and GlobalDelivery fixes."""

from __future__ import annotations

import asyncio
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.adapters.subagent_runtime.command_sandbox.native_os import _process_budget
from human_agent.adapters.subagent_runtime.langgraph_runner import BuiltinCodeRuntime, LangGraphSubAgentRuntime
from human_agent.adapters.subagent_runtime.langgraph_runner.code_runtime import _discover_test_command
from human_agent.adapters.subagent_runtime.langgraph_runner.evidence import code_change_verification
from human_agent.adapters.subagent_runtime.langgraph_runner.runner import _is_transient_llm_error
from human_agent.contracts import (
    ExecutionPolicyConfig,
    OrganReportPacket,
    OrganResult,
    OrganRuntimeConfig,
    OrganTicket,
    SignalLamp,
    SubAgentRunOutput,
    WorktreeSpec,
)
from human_agent.core.cognition.delivery import DOCUMENT, PLAIN_DOCUMENT
from human_agent.core.supervisor.organ_review import can_fast_deliver, fast_delivery_decision


class _ScriptedModel(BaseChatModel):
    responses: list[BaseMessage | Exception]
    idx: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-bench-test"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(
        self, messages: list[BaseMessage], stop=None, run_manager: CallbackManagerForLLMRun | None = None, **kwargs
    ) -> ChatResult:
        item = self.responses[min(self.idx, len(self.responses) - 1)]
        self.idx += 1
        if isinstance(item, Exception):
            raise item
        return ChatResult(generations=[ChatGeneration(message=item)])


class TestBenchmarkReliabilityFixes(unittest.IsolatedAsyncioTestCase):
    def test_linux_process_budget_counts_threads(self) -> None:
        fake_stdout = b"\n".join([b"1000"] * 420 + [b"0"] * 20)
        fake_proc = subprocess.CompletedProcess(args=[], returncode=0, stdout=fake_stdout, stderr=b"")
        with patch("sys.platform", "linux"), patch("os.getuid", return_value=1000), patch(
            "subprocess.run", return_value=fake_proc
        ) as mock_run:
            budget = _process_budget()
        self.assertEqual(mock_run.call_args.args[0], ["/bin/ps", "-eLo", "ruid="])
        self.assertEqual(budget, 420 + 64)

    def test_code_change_verification_requires_pass_after_last_write(self) -> None:
        # Passing test BEFORE edit must NOT count as verification.
        stale_msgs = [
            ToolMessage(
                "[退出码 0]\nRan 5 tests in 0.01s\n\nOK",
                tool_call_id="c1", name="run_workspace_command", status="success",
                artifact={"executed": True, "exit_code": 0, "command": "python3 -m unittest proverb_test"},
            ),
            ToolMessage("已更新 proverb.py", tool_call_id="w1", name="apply_patch", status="success"),
        ]
        self.assertEqual(code_change_verification(stale_msgs), ("", None))

        # Passing test AFTER edit MUST count.
        fresh_msgs = [
            ToolMessage("已更新 proverb.py", tool_call_id="w1", name="apply_patch", status="success"),
            ToolMessage(
                "[退出码 0]\nRan 8 tests in 0.01s\n\nOK",
                tool_call_id="c2", name="run_workspace_command", status="success",
                artifact={"executed": True, "exit_code": 0, "command": "python3 -m unittest proverb_test"},
            ),
        ]
        cmd, outcome = code_change_verification(fresh_msgs)
        self.assertEqual(cmd, "python3 -m unittest proverb_test")
        self.assertIsNotNone(outcome)
        self.assertTrue(outcome.verified)
        self.assertEqual(outcome.exit_code, 0)

        # Earlier pass followed by later failure must NOT count.
        regressed_msgs = [
            ToolMessage("已更新 proverb.py", tool_call_id="w1", name="apply_patch", status="success"),
            ToolMessage(
                "[退出码 0]\nRan 8 tests in 0.01s\n\nOK",
                tool_call_id="c2", name="run_workspace_command", status="success",
                artifact={"executed": True, "exit_code": 0, "command": "python3 -m unittest proverb_test"},
            ),
            ToolMessage(
                "[退出码 1]\nFAILED (failures=2)",
                tool_call_id="c3", name="run_workspace_command", status="success",
                artifact={"executed": True, "exit_code": 1, "command": "python3 -m unittest proverb_test"},
            ),
        ]
        self.assertEqual(code_change_verification(regressed_msgs), ("", None))

    def test_discover_test_command_finds_polyglot_and_standard_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pig_latin.py").write_text("def translate(text): pass\n")
            (root / "pig_latin_test.py").write_text("import unittest\n")
            self.assertEqual(
                _discover_test_command(str(root), ["pig_latin.py"]),
                "python3 -m unittest pig_latin_test",
            )
            (root / "pkg").mkdir()
            (root / "pkg" / "calc.py").write_text("def f(): pass\n")
            (root / "tests").mkdir()
            (root / "tests" / "test_calc.py").write_text("import unittest\n")
            self.assertEqual(
                _discover_test_command(str(root), ["pkg/calc.py"]),
                "python3 -m unittest tests.test_calc",
            )

    async def test_code_runtime_auto_discovers_retries_once_and_saves_patch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wt = root / "wt"
            wt.mkdir()
            (wt / "proverb.py").write_text("def recite(): pass\n")
            (wt / "proverb_test.py").write_text("import unittest\n")
            logs = root / "logs"
            spec = WorktreeSpec(
                worktree_id="wt1", branch_name="ha/wt1/task", worktree_path=str(wt),
                base_ref="base", read_only=False, target_ref="refs/heads/main", target_commit="base",
            )

            verify_calls = 0

            def fake_verify(ws, cmd, timeout_s=15):
                nonlocal verify_calls
                verify_calls += 1
                if verify_calls == 1:
                    return "[exit_code=1]\nRan 8 tests in 0.01s\nFAILED (failures=1)", {
                        "executed": True, "exit_code": 1, "command": cmd,
                    }
                return "[exit_code=0]\nRan 8 tests in 0.01s\nOK", {
                    "executed": True, "exit_code": 0, "command": cmd,
                }

            runtime = MagicMock()
            runtime.run_task = AsyncMock(side_effect=[
                SubAgentRunOutput(True, "first attempt"),
                SubAgentRunOutput(True, "fixed attempt"),
            ])
            worktrees = MagicMock()
            worktrees.inspect_changes.side_effect = [
                ("commit1", ["proverb.py"], ""),
                ("commit2", ["proverb.py"], ""),
            ]
            worktrees.summarize.return_value = ("commit2", ["proverb.py"], "1 file changed")
            worktrees.merge_to_main.return_value = True
            from contextlib import contextmanager

            @contextmanager
            def snap(commit):
                yield wt

            worktrees.snapshot_commit.side_effect = snap
            worktrees.diff.return_value = "diff --git a/proverb.py b/proverb.py\n"

            code = BuiltinCodeRuntime(
                runtime, worktrees, root, logs,
                authorize=AsyncMock(return_value=True), on_artifacts=lambda *_: None,
                verify=fake_verify,
            )
            ticket = OrganTicket(
                "t_retry", "organ_code_hands", "Implement proverb.py",
                expected_result="code_change",
                routing={"delivery": {"contract": {"mode": "enforce"}}},
            )
            result = await code._run_in_checkout(ticket, "", spec, writes=True)
            self.assertTrue(result.success, result.one_line_summary)
            self.assertEqual(verify_calls, 2)
            self.assertEqual(runtime.run_task.await_count, 2)
            self.assertIn("未通过", runtime.run_task.await_args_list[1].kwargs["instruction"])
            self.assertTrue(result.verification_passed)
            self.assertTrue(result.merge_approved)

    async def test_exact_source_auto_confirms_without_extra_tool_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "grade_school_test.py").write_text("import unittest\nclass GradeSchoolTest(unittest.TestCase): pass\n")
            model = _ScriptedModel(responses=[
                AIMessage("", tool_calls=[
                    {"id": "r1", "name": "read_file_slice", "args": {"rel_path": "grade_school_test.py"}},
                ]),
                AIMessage("已完整阅读 grade_school_test.py 并完成分析。"),
            ])
            rt = LangGraphSubAgentRuntime(root, api_key="test")
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                res = await rt.run_task(
                    task_id="auto_src", organ_id="organ_search_eyes", system_skill_md="",
                    instruction="阅读 grade_school_test.py 并总结",
                    source_needed="grade_school_test.py",
                    user_request="阅读 grade_school_test.py 并总结",
                    expected_result="inspect",
                )
            self.assertTrue(res.success, res.one_line_summary)
            self.assertFalse(res.needs_input)

    async def test_soft_landing_and_trace_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_text("x = 1\n")
            responses = [
                AIMessage("", tool_calls=[
                    {"id": f"c{i}", "name": "read_file_slice", "args": {"rel_path": "a.py", "start_line": 1, "end_line": i + 1}},
                ])
                for i in range(6)
            ] + [AIMessage("基于已读取信息，a.py 定义了 x = 1。")]
            model = _ScriptedModel(responses=responses)
            rt = LangGraphSubAgentRuntime(root, api_key="test")
            cfg = OrganRuntimeConfig(execution=ExecutionPolicyConfig(max_steps=6))
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                res = await rt.run_task(
                    task_id="soft_land", organ_id="organ_search_eyes", system_skill_md="",
                    instruction="检查 a.py", expected_result="inspect", organ_config=cfg,
                )
            self.assertTrue(res.success, res.one_line_summary)
            self.assertIn("x = 1", res.deliverable_text)

    async def test_transient_llm_retry_recovers_from_eof(self) -> None:
        self.assertTrue(_is_transient_llm_error(httpx.RemoteProtocolError("unexpected EOF")))
        self.assertFalse(_is_transient_llm_error(ValueError("bad request")))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = _ScriptedModel(responses=[
                httpx.RemoteProtocolError("connection lost mid-reply (unexpected EOF)"),
                AIMessage("重试后成功返回。"),
            ])
            rt = LangGraphSubAgentRuntime(root, api_key="test")
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model), patch(
                "human_agent.adapters.subagent_runtime.langgraph_runner.runner.asyncio.sleep", new=AsyncMock()
            ):
                res = await rt.run_task(
                    task_id="retry_eof", organ_id="organ_search_eyes", system_skill_md="",
                    instruction="说明当前目录", expected_result="inspect",
                )
            self.assertEqual(model.idx, 2)
            # No tools used, so success=False with normal message, NOT crash APIError.
            self.assertNotIn("APIError", res.one_line_summary)

    def test_recursive_list_dir_and_zero_copy_search(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src" / "sub").mkdir(parents=True)
            (root / "src" / "sub" / "mod.py").write_text("VALUE = 42\n")
            (root / "node_modules").mkdir()
            (root / "node_modules" / "skip.js").write_text("VALUE = 99\n")
            (root / ".env").write_text("SECRET=123\n")
            tools = {t.name: t for t in build_workspace_tools(root, "engineering")}
            tree = tools["list_workspace_dir"].invoke({"rel_path": ".", "max_depth": 3})
            self.assertIn("src/sub/mod.py", tree)
            self.assertNotIn("skip.js", tree)
            self.assertNotIn(".env", tree)
            found = tools["rg_search"].invoke({"pattern": "VALUE", "context": 0})
            self.assertIn("src/sub/mod.py:1: VALUE = 42", found)
            self.assertNotIn("skip.js", found)
            self.assertNotIn("SECRET", found)

    def test_delivery_regex_and_fast_review_for_file_and_code_change(self) -> None:
        self.assertEqual(
            DOCUMENT.findall("生成 data/artifacts/81d2f753/项目概览.md 和 data/artifacts/81d2f753/项目结构图.html"),
            ["data/artifacts/81d2f753/项目概览.md", "data/artifacts/81d2f753/项目结构图.html"],
        )
        # PLAIN_DOCUMENT excludes .html so it doesn't force the 2-step document audit plan.
        self.assertEqual(PLAIN_DOCUMENT.findall("生成 data/artifacts/81d2f753/项目结构图.html"), [])

        code_ticket = OrganTicket("c1", "organ_code_hands", "fix bug", expected_result="code_change")
        code_res = OrganResult(
            "c1", "organ_code_hands", True, "已合并", lamp=SignalLamp.YELLOW,
            exit_code=0, verification_passed=True, merge_approved=True, deliverable_text="已修复 proverb.py",
        )
        code_pkt = OrganReportPacket(
            user_request="fix bug", current_goal="", organ_id="organ_code_hands", organ_name="代码专员",
            followup_round=0, one_line_summary="已合并", structured_findings="隔离验收通过",
            success=True, exit_code=0, verification_passed=True, merge_approved=True, needs_input=False,
            changed_files=("proverb.py",), artifact_paths=(), merge_completed=True, deliverable_text="已修复 proverb.py",
        )
        self.assertTrue(can_fast_deliver(code_ticket, code_res, code_pkt))
        self.assertIn("已修复 proverb.py", fast_delivery_decision(code_pkt).user_reply)

        file_ticket = OrganTicket("f1", "organ_search_eyes", "写周报", expected_result="file")
        file_res = OrganResult("f1", "organ_search_eyes", True, "已写入", exit_code=0, artifact_paths=["data/artifacts/w.md"])
        file_pkt = OrganReportPacket(
            user_request="写周报", current_goal="", organ_id="organ_search_eyes", organ_name="检索专员",
            followup_round=0, one_line_summary="已写入", structured_findings="",
            success=True, exit_code=0, verification_passed=None, merge_approved=None, needs_input=False,
            changed_files=(), artifact_paths=("data/artifacts/w.md",), deliverable_text="周报内容",
        )
        self.assertTrue(can_fast_deliver(file_ticket, file_res, file_pkt))
        self.assertEqual(fast_delivery_decision(file_pkt).user_reply, "周报内容")

    def test_assembled_git_workspace_excludes_all_sqlite_sidecars_and_merges(self) -> None:
        from human_agent.bootstrap import assemble_system

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp).resolve()
            (ws / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
            subprocess.run(["git", "-C", str(ws), "init", "-b", "main"], check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["git", "-C", str(ws), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(ws), "config", "user.email", "t@localhost"], check=True)
            subprocess.run(["git", "-C", str(ws), "add", "-A"], check=True)
            subprocess.run(["git", "-C", str(ws), "commit", "-m", "baseline"], check=True, stdout=subprocess.DEVNULL)

            bundle = assemble_system(ws, enable_dashboard=True, port=0, include_user_skills=False)
            self.addCleanup(bundle.telemetry.close)
            self.addCleanup(bundle.store.close)
            wt = bundle.brain._organs["organ_code_hands"]._runtime._worktrees
            spec = wt.create_worktree("sidecar_check", "ha/sidecar_check/task")
            self.addCleanup(lambda: wt.cleanup_worktree(spec, delete_branch=True) if Path(spec.worktree_path).exists() else None)

            status = subprocess.run(
                ["git", "-C", str(ws), "status", "--porcelain=v1", "--untracked-files=all"],
                check=True, capture_output=True, text=True,
            )
            self.assertEqual(status.stdout.strip(), "", f"Untracked managed files: {status.stdout}")

            (Path(spec.worktree_path) / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
            tip, changed, _ = wt.inspect_changes(spec)
            self.assertEqual(changed, ["app.py"])
            merged = wt.merge_to_main(
                spec.branch_name, "merge test", expected_commit=tip, expected_target=(spec.target_ref, spec.target_commit),
            )
            self.assertTrue(merged)
            self.assertEqual((ws / "app.py").read_text(encoding="utf-8"), "VALUE = 2\n")


if __name__ == "__main__":
    unittest.main()
