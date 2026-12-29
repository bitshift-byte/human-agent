"""Tests for Phase A+B+C: ExecutionScope, MountSpec, WorktreeRegistry, sandbox upgrades, Agent Home, and session workspace."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from langchain_core.messages import AIMessage

from human_agent.adapters.acceptance.judge_adapter import _approve_readonly_verify_command
from human_agent.adapters.storage.sqlite import SQLiteConversationStore
from human_agent.adapters.subagent_runtime import WorktreeRegistry
from human_agent.adapters.subagent_runtime.builtin_tools import build_workspace_tools
from human_agent.adapters.subagent_runtime.cli_runner import CliSettings, CliSubAgentRuntime
from human_agent.adapters.subagent_runtime.command_sandbox import (
    SandboxRouter,
    WorkspaceBoundaryError,
    WorkspaceFiles,
    WorkspaceScopeResolver,
    resolve_external_read_target,
)
from human_agent.adapters.subagent_runtime.command_sandbox.native_os import _mac_profile, _resolve_sandbox_python
from human_agent.adapters.subagent_runtime.langgraph_runner import BuiltinCodeRuntime, LangGraphSubAgentRuntime
from human_agent.bootstrap.paths import resolve_agent_home
from human_agent.contracts import ApprovalMode, ExecutionScope, MountSpec, OrganTicket
from human_agent.core.spinal_guard import SpinalGuard
from human_agent.core.supervisor.state import ApprovalPolicyState
from human_agent.core.supervisor.workspace_scope import grant_session_path, has_session_path_grant


class _ScriptedChatModel:
    def __init__(self, responses: list[AIMessage]) -> None:
        self._responses = list(responses)
        self._idx = 0
        self.bound_tools: list[str] = []

    def bind_tools(self, tools, **kwargs):
        self.bound_tools = [getattr(t, "name", str(t)) for t in tools]
        return self

    async def ainvoke(self, messages, config=None, **kwargs):
        msg = self._responses[min(self._idx, len(self._responses) - 1)]
        self._idx += 1
        return msg


class ExternalReadTargetResolverTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.workspace = self.base / "human-agent"
        self.external_dir = self.base / "cea-code-graph"
        self.spaced_dir = self.base / "my project"
        self.other_dir = self.base / "other-repo"
        for d in (self.workspace, self.external_dir, self.spaced_dir, self.other_dir):
            d.mkdir(parents=True)
        (self.external_dir / "README.md").write_text("# cea-code-graph\n", encoding="utf-8")
        (self.external_dir / "main.py").write_text("print('hi')\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_extracts_external_dir_adjacent_to_chinese_punctuation(self) -> None:
        target = resolve_external_read_target(
            workspace=self.workspace,
            user_request=f"看一下这个项目：{self.external_dir},看看有没有bug",
        )
        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target.status, "ok")
        self.assertEqual(target.root, self.external_dir)
        self.assertIsNone(target.allowed_files)

    def test_extracts_quoted_path_with_spaces(self) -> None:
        target = resolve_external_read_target(
            workspace=self.workspace,
            user_request=f"请帮我检查 `{self.spaced_dir}` 是否有异常",
        )
        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target.status, "ok")
        self.assertEqual(target.root, self.spaced_dir)

    def test_extracts_tilde_home_path_when_allowed(self) -> None:
        fake_home = self.base / "fake_home"
        proj = fake_home / "code" / "demo"
        proj.mkdir(parents=True)
        with patch.dict(os.environ, {"HOME": str(fake_home)}), patch.object(Path, "home", return_value=fake_home):
            target = resolve_external_read_target(
                workspace=self.workspace,
                user_request="看看 ~/code/demo 的结构",
            )
        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target.status, "ok")
        self.assertEqual(target.root, proj.resolve())

    def test_extracts_single_external_file_with_allowlist(self) -> None:
        file_path = self.external_dir / "main.py"
        target = resolve_external_read_target(
            workspace=self.workspace,
            user_request=f"只读查看 {file_path}",
        )
        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target.status, "ok")
        self.assertEqual(target.root, self.external_dir)
        self.assertEqual(target.allowed_files, (Path("main.py"),))

    def test_collapses_nested_dir_and_child_file(self) -> None:
        child = self.external_dir / "main.py"
        target = resolve_external_read_target(
            workspace=self.workspace,
            user_request=f"排查 {self.external_dir}",
            source_needed=str(child),
        )
        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target.status, "ok")
        self.assertEqual(target.root, self.external_dir)
        self.assertIsNone(target.allowed_files)

    def test_multiple_disjoint_external_paths_return_ambiguous(self) -> None:
        target = resolve_external_read_target(
            workspace=self.workspace,
            user_request=f"对比 {self.external_dir} 和 {self.other_dir}",
        )
        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target.status, "ambiguous")

    def test_ignores_urls_api_routes_shorthand_and_in_workspace_paths(self) -> None:
        inside = self.workspace / "docs" / "note.md"
        inside.parent.mkdir(parents=True)
        inside.write_text("ok", encoding="utf-8")
        for text in (
            "打开 https://example.com/Users/alice/repo 查看",
            "检查接口 /api/chat 和 /v1/models 返回",
            '生成文件 "/周报.md"',
            f"查看工作区内文件 {inside}",
        ):
            self.assertIsNone(resolve_external_read_target(workspace=self.workspace, user_request=text), text)

    def test_missing_path_returns_missing(self) -> None:
        missing = self.base / "does-not-exist-repo"
        target = resolve_external_read_target(
            workspace=self.workspace,
            user_request=f"看一下 {missing}",
        )
        self.assertIsNotNone(target)
        assert target is not None
        self.assertEqual(target.status, "missing")

    def test_forbidden_paths_are_rejected(self) -> None:
        protected = self.base / "protected-data"
        protected.mkdir()
        home = Path.home().resolve()
        cases = [
            '"/"',
            str(home),
            "/etc",
            str(home / ".ssh"),
            str(home / "Library" / "Keychains"),
            str(self.external_dir / ".env"),
            str(self.base),
            str(protected),
            str(protected / "secret.txt"),
        ]
        link = self.base / "evil-link"
        os.symlink("/etc", link)
        cases.append(str(link))
        for raw in cases:
            target = resolve_external_read_target(
                workspace=self.workspace,
                protected_paths=(protected,),
                user_request=f"读取 {raw}",
            )
            self.assertIsNotNone(target, raw)
            assert target is not None
            self.assertEqual(target.status, "forbidden", f"expected forbidden for {raw}, got {target}")


class WorkspaceScopeResolverPhaseATests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name).resolve()
        self.app_ws = self.base / "human-agent"
        self.ext_a = self.base / "cea-code-graph"
        self.ext_b = self.base / "other-repo"
        self.artifacts = self.base / "artifacts"
        for d in (self.app_ws, self.ext_a, self.ext_b, self.artifacts):
            d.mkdir(parents=True)
        self.resolver = WorkspaceScopeResolver(
            self.app_ws, app_root=self.app_ws, artifacts_root=self.artifacts,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_external_write_scope_requests_external_directory_write_approval(self) -> None:
        res = self.resolver.resolve_ticket_scope(
            session_workspace="",
            user_request=f"修复 {self.ext_a} 的 parser bug",
            source_needed=None,
            expected_result="code_change",
            read_only=False,
            require_isolated_write=True,
            has_artifact_outputs=False,
        )
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.approval_rule, "external_directory_write")
        self.assertEqual(res.approval_key, f"rw:{self.ext_a}")
        assert res.scope is not None
        self.assertTrue(res.scope.allow_workspace_writes)
        self.assertTrue(res.scope.is_external_workspace)

    def test_dual_repo_comparison_mounts_both_read_only(self) -> None:
        res = self.resolver.resolve_ticket_scope(
            session_workspace="",
            user_request=f"对比 {self.ext_a} 和 {self.ext_b}",
            source_needed=None,
            expected_result="inspect",
            read_only=True,
            require_isolated_write=False,
            has_artifact_outputs=True,
        )
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.approval_rule, "external_directory_read")
        assert res.scope is not None
        self.assertEqual(res.scope.workspace_root, str(self.app_ws))
        aliases = {m.alias: m.mode for m in res.scope.mounts}
        self.assertEqual(aliases.get("cea-code-graph"), "ro")
        self.assertEqual(aliases.get("other-repo"), "ro")
        self.assertEqual(aliases.get("artifacts"), "rw")

    def test_session_bound_workspace_skips_repeat_approval(self) -> None:
        validated, err = self.resolver.validate_session_workspace(str(self.ext_a))
        self.assertEqual(err, "")
        self.assertEqual(validated, str(self.ext_a))
        res = self.resolver.resolve_ticket_scope(
            session_workspace=str(self.ext_a),
            user_request="看看 parser.py 有没有 bug",
            source_needed=None,
            expected_result="code_change",
            read_only=False,
            require_isolated_write=True,
            has_artifact_outputs=False,
        )
        self.assertEqual(res.status, "ok")
        self.assertEqual(res.approval_key, "")
        assert res.scope is not None
        self.assertEqual(res.scope.workspace_root, str(self.ext_a))
        self.assertTrue(res.scope.allow_workspace_writes)

    def test_rw_grant_implies_ro_grant_only_for_same_session_and_path(self) -> None:
        state = ApprovalPolicyState()
        scope = ExecutionScope(workspace_root=str(self.ext_a), allow_workspace_writes=True, is_external_workspace=True)
        grant_session_path(state, "s1", f"rw:{self.ext_a}", scope)
        self.assertTrue(has_session_path_grant(state, "s1", f"ro:{self.ext_a}"))
        self.assertTrue(has_session_path_grant(state, "s1", f"rw:{self.ext_a}"))
        self.assertFalse(has_session_path_grant(state, "s2", f"ro:{self.ext_a}"))
        self.assertFalse(has_session_path_grant(state, "s1", f"ro:{self.ext_b}"))


class WorkspaceFilesAndMountsTests(unittest.TestCase):
    def test_single_file_allowlist_and_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / "target.py").write_text("x = 1\n", encoding="utf-8")
            (root / "secret.py").write_text("y = 2\n", encoding="utf-8")
            sub = root / "sub"
            sub.mkdir()
            (sub / "allowed.txt").write_text("ok", encoding="utf-8")
            (sub / "hidden.txt").write_text("no", encoding="utf-8")

            wf = WorkspaceFiles(root, allowed_files=(Path("target.py"), Path("sub/allowed.txt")))
            self.assertEqual([p.as_posix() for p, _ in wf.entries(Path("."))], ["sub", "target.py"])
            self.assertEqual([p.as_posix() for p, _ in wf.entries(Path("sub"))], ["sub/allowed.txt"])
            with self.assertRaises(WorkspaceBoundaryError):
                with wf.open_file(Path("secret.py")):
                    pass
            with wf.snapshot() as snap:
                files = sorted(str(p.relative_to(snap)) for p in snap.rglob("*") if p.is_file())
                self.assertEqual(files, ["sub/allowed.txt", "target.py"])

    def test_toolset_supports_mount_alias_ro_and_rw(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            ws = base / "ws"
            ext_ro = base / "ext-ro"
            art_rw = base / "artifacts"
            for d in (ws, ext_ro, art_rw):
                d.mkdir()
            (ext_ro / "info.txt").write_text("from external repo\n", encoding="utf-8")
            tools = {
                t.name: t for t in build_workspace_tools(
                    ws, toolset_kind="engineering",
                    extra_mounts=(
                        MountSpec(path=str(ext_ro), mode="ro", alias="ext-ro"),
                        MountSpec(path=str(art_rw), mode="rw", alias="artifacts"),
                    ),
                )
            }
            listing = tools["list_workspace_dir"].invoke({"rel_path": "."})
            self.assertIn("@mount/ext-ro", listing)
            content = tools["read_file_slice"].invoke({"rel_path": "@mount/ext-ro/info.txt"})
            self.assertIn("from external repo", content)
            # Writing into ro mount fails cleanly
            err = tools["write_workspace_file"].invoke({"rel_path": "@mount/ext-ro/nope.txt", "content": "bad"})
            self.assertIn("超出当前可写范围", err)
            # Writing into rw artifacts mount succeeds
            ok = tools["write_workspace_file"].invoke({"rel_path": "@mount/artifacts/report.md", "content": "# ok\n"})
            self.assertIn("已成功写入", ok)
            self.assertTrue((art_rw / "report.md").is_file())


class SandboxUpgradesTests(unittest.TestCase):
    def test_mac_profile_allows_fork_and_blocks_memory_and_shadow_dbs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            snap = base / "snap"
            scratch = base / "scratch"
            extra = base / "ext"
            for d in (snap, scratch, extra):
                d.mkdir()
            profile = _mac_profile(snap, scratch, allow_write=False, mounts=(MountSpec(str(extra), "ro", "ext"),))
            self.assertIn("(allow process-fork)", profile)
            self.assertIn("(deny network*)", profile)
            self.assertIn("memory\\.db", profile)
            self.assertIn("shadow\\.db", profile)
            self.assertIn(str(extra), profile)

    def test_resolve_sandbox_python_detects_target_venv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp).resolve()
            py = proj / ".venv" / "bin" / "python3"
            py.parent.mkdir(parents=True)
            py.write_text("#!/bin/sh\n", encoding="utf-8")
            py.chmod(0o755)
            with patch.dict(os.environ, {"HUMAN_AGENT_SANDBOX_PYTHON": ""}):
                chosen, extra_reads = _resolve_sandbox_python(proj)
            self.assertEqual(chosen, py)
            self.assertIn((proj / ".venv").resolve(), extra_reads)

    def test_auto_router_falls_back_to_docker_when_nested_seatbelt_fails(self) -> None:
        router = SandboxRouter("auto")
        fake_docker = MagicMock()
        fake_docker.is_available.return_value = (True, "Docker ok")
        fake_docker.execute.return_value = ("[exit_code=0]\ndocker ok", {"executed": True, "exit_code": 0, "command": "ls"})
        router._docker = fake_docker
        router._native = MagicMock()
        router._native.is_available.return_value = (True, "macOS Seatbelt")
        router._native.execute.return_value = (
            "原生命令隔离启动失败。sandbox-exec: sandbox_apply: Operation not permitted",
            {"executed": False, "exit_code": None, "command": "ls"},
        )
        with tempfile.TemporaryDirectory() as tmp:
            out, receipt = router.execute(WorkspaceFiles(Path(tmp)), "ls")
        self.assertTrue(receipt["executed"])
        self.assertIn("docker ok", out)
        fake_docker.execute.assert_called_once()


class SpinalGuardAndJudgeTests(unittest.IsolatedAsyncioTestCase):
    def test_external_rules_always_hold_and_are_not_auto_approved(self) -> None:
        for rule in ("external_directory_read", "external_directory_write"):
            for mode in (ApprovalMode.ON_REQUEST, ApprovalMode.WORKSPACE_AUTO):
                guard = SpinalGuard(approval_mode=mode)
                ticket = OrganTicket(
                    task_id="t1", organ_id="organ_code_hands",
                    instruction="访问工作区外路径 /tmp/ext",
                )
                verdict = guard.check_or_hold(ticket, rule=rule)
                self.assertFalse(verdict.allowed)
                self.assertEqual(verdict.matched_rule, rule)
                self.assertNotIn("命令", verdict.reason)
                self.assertFalse(SpinalGuard.should_auto_approve(rule, mode))

    async def test_judge_adapter_fails_closed_for_external_rules(self) -> None:
        for rule in ("external_directory_read", "external_directory_write"):
            self.assertFalse(await _approve_readonly_verify_command("v1", "verifier_judge", "ext", rule=rule))


class LangGraphExternalReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_approved_external_dir_reads_external_files_and_hides_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            workspace = base / "workspace"
            ext = base / "cea-code-graph"
            workspace.mkdir()
            ext.mkdir()
            (workspace / "README.md").write_text("# WRONG WORKSPACE\n", encoding="utf-8")
            (ext / "README.md").write_text("# REAL EXTERNAL PROJECT\n", encoding="utf-8")

            approvals: list[tuple[str, str | None]] = []

            async def approve(task_id: str, organ_id: str, action: str, *, rule: str | None = None) -> bool:
                approvals.append((action, rule))
                return True

            model = _ScriptedChatModel([
                AIMessage("", tool_calls=[
                    {"id": "r1", "name": "read_file_slice", "args": {"rel_path": "README.md"}},
                ]),
                AIMessage("已排查完毕，这是一个外部项目。"),
            ])

            runtime = LangGraphSubAgentRuntime(
                workspace_dir=workspace,
                api_key="test-key",
                base_url="http://127.0.0.1:9/v1",
                model="test-model",
                on_tool_action=approve,
            )
            with patch("human_agent.adapters.subagent_runtime.langgraph_runner.runner.ChatOpenAI", return_value=model):
                out = await runtime.run_task(
                    task_id="task_ext_ok",
                    organ_id="organ_code_hands",
                    system_skill_md="# skill",
                    instruction=f"检查 {ext}",
                    toolset_kind="engineering",
                    source_needed=str(ext),
                    expected_result="inspect",
                    user_request=f"看一下这个项目：{ext},看看有没有bug",
                )
            self.assertTrue(out.success, out.one_line_summary)
            self.assertEqual(approvals[0][1], "external_directory_read")
            self.assertNotIn("write_workspace_file", model.bound_tools)
            self.assertIn("run_workspace_command", model.bound_tools)


class BuiltinCodeWorktreeRegistryAndCliTests(unittest.IsolatedAsyncioTestCase):
    async def test_builtin_code_runtime_uses_worktree_registry_for_external_code_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            app_ws = base / "human-agent"
            ext = base / "cea-code-graph"
            app_ws.mkdir()
            ext.mkdir()
            default_trees = MagicMock()
            ext_trees = MagicMock()
            ext_trees.has_baseline.return_value = True
            ext_trees.create_worktree.return_value = SimpleNamespace(
                worktree_id="wt1", worktree_path=str(ext), branch_name="ha/t1/task",
                base_ref="HEAD", target_ref="refs/heads/main", target_commit="abc", read_only=False,
            )
            ext_trees.inspect_changes.return_value = ("def", ["parser.py"], "1 file changed")
            ext_trees.summarize.return_value = ("def", ["parser.py"], "1 file changed")
            ext_trees.diff.return_value = "--- a/parser.py\n+++ b/parser.py\n"
            ext_trees.merge_to_main.return_value = True

            registry = WorktreeRegistry(app_ws, default_trees)
            registry._cache[ext.resolve()] = ext_trees

            sub_runtime = AsyncMock()
            sub_runtime.run_task.return_value = SimpleNamespace(
                success=True, one_line_summary="fixed", trace_file_path=None, steps_taken=1,
                command_digest="", needs_input=False, artifact_paths=[], learning_outcome=None,
                file_readback=None, document_readbacks=(), regression_readback=None,
                structured_findings="", command_summary="", spinal_violation=False, approval_denied=False,
                branch_name=None, commit_sha=None, changed_files=[], exit_code=0, runtime_failure="",
                verification_passed=None, merge_approved=None, worktree=None, verification_exit_code=None,
                verification_message="", baseline_approved=None, deliverable_text="fixed",
                document_review=None, verified_command="",
            )
            code = BuiltinCodeRuntime(
                sub_runtime, default_trees, app_ws, app_ws / "logs",
                authorize=AsyncMock(return_value=True), on_artifacts=lambda *_: None,
                allow_project_writes=False, worktree_registry=registry, app_root=app_ws,
            )
            scope = ExecutionScope(
                workspace_root=str(ext), allow_workspace_writes=True, is_external_workspace=True,
                source_display_path=str(ext),
            )
            ticket = OrganTicket(
                task_id="t_code_ext_rw", organ_id="organ_code_hands",
                instruction="修复 parser.py", user_request="修复 parser.py",
                expected_result="code_change", execution_scope=scope,
            )
            out = await code.run_ticket(ticket, "")
            self.assertTrue(out.success, out.one_line_summary)
            default_trees.create_worktree.assert_not_called()
            ext_trees.create_worktree.assert_called_once()
            ext_trees.merge_to_main.assert_called_once()

    async def test_cli_runtime_external_read_approval_denied_and_approved(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            workspace = base / "workspace"
            ext = base / "ext"
            logs = workspace / "data" / "logs"
            workspace.mkdir()
            ext.mkdir()
            (ext / "hello.py").write_text("print('ext')\n", encoding="utf-8")

            worktrees = MagicMock()
            worktrees.has_baseline.return_value = True
            driver = SimpleNamespace(
                cli_name="codex",
                settings=CliSettings(executable="codex", base_url="http://127.0.0.1:9/v1", model="m", token="t"),
                is_available=lambda: (True, ""),
                build_command=lambda inv: ["echo", "ok"],
                prompt_transport=None,
            )
            sandbox = SimpleNamespace(
                is_available=lambda: True,
                build_launch=lambda cmd, inv, settings, env: (cmd, env),
            )
            seen_prompts: list[str] = []

            async def fake_run_in_checkout(ticket, skill, spec, cwd, state, log, result, read_only, policy, *, external_display_path=None):
                seen_prompts.append(CliSubAgentRuntime._prompt(
                    ticket, skill, read_only, external_display_path=external_display_path,
                ))
                result.success = True
                result.one_line_summary = "ok" if (cwd / "hello.py").is_file() else "missing"

            ticket = OrganTicket(
                task_id="t_cli_ext", organ_id="organ_codex",
                instruction=f"检查 {ext}", user_request=f"看看 {ext}",
                expected_result="inspect", read_only=True,
            )
            denied_runtime = CliSubAgentRuntime(
                workspace, logs, driver, worktrees, sandbox=sandbox,
                on_tool_action=AsyncMock(return_value=False),
            )
            out_denied = await denied_runtime.run_ticket(ticket, "")
            self.assertFalse(out_denied.success)
            self.assertTrue(out_denied.approval_denied)

            approve_ok = AsyncMock(return_value=True)
            approved_runtime = CliSubAgentRuntime(
                workspace, logs, driver, worktrees, sandbox=sandbox,
                on_tool_action=approve_ok,
            )
            with patch.object(approved_runtime, "_run_in_checkout", side_effect=fake_run_in_checkout):
                out_ok = await approved_runtime.run_ticket(ticket, "")
            self.assertTrue(out_ok.success)
            self.assertEqual(out_ok.one_line_summary, "ok")
            self.assertIn("已获批只读挂载的外部路径快照", seen_prompts[0])


class AgentHomeAndSessionWorkspaceTests(unittest.TestCase):
    def test_resolve_agent_home_creates_private_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve() / "ha-home"
            resolved = resolve_agent_home({"HUMAN_AGENT_HOME": str(home)})
            self.assertEqual(resolved, home)
            self.assertTrue(home.is_dir())
            with self.assertRaises(ValueError):
                resolve_agent_home({"HUMAN_AGENT_HOME": "/"})

    def test_sqlite_session_workspace_migration_and_persistence(self) -> None:
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "brain.db"
            conn = sqlite3.connect(db)
            conn.row_factory = sqlite3.Row
            # Simulate an older workspace_sessions table without workspace_root column.
            conn.executescript("""
                CREATE TABLE workspace_sessions (
                    session_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_sequence INTEGER NOT NULL DEFAULT 0
                );
                INSERT INTO workspace_sessions (session_id, title, created_at, updated_at)
                VALUES ('s_old', '旧会话', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
            """)
            store = SQLiteConversationStore(conn, threading.RLock())
            old = store.get_session("s_old")
            self.assertIsNotNone(old)
            assert old is not None
            self.assertEqual(old.workspace_root, "")
            updated = store.update_session("s_old", workspace_root="/tmp/demo-proj")
            self.assertIsNotNone(updated)
            assert updated is not None
            self.assertEqual(updated.workspace_root, "/tmp/demo-proj")
            conn.close()


if __name__ == "__main__":
    unittest.main()
