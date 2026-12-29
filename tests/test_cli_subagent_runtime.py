import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

from human_agent.adapters.subagent_runtime import WorktreeManager
from human_agent.adapters.subagent_runtime.cli_runner import (
    ClaudeDriver, CliInvocation, CliSettings, CliSubAgentRuntime, CodexDriver, NativeCliSandbox,
    OpenCodeDriver, StreamEvent,
)
from human_agent.contracts import OrganTicket
from test_worktree_manager import git


class FakeDriver:
    cli_name = "fixture"
    settings = CliSettings(sys.executable, "test", "http://127.0.0.1:3/v1", "test")
    available = True
    script = """
import json
from pathlib import Path
print(json.dumps({'progress': 'step', 'session_id': 'test-session-1'}), flush=True)
print('raw terminal trace', flush=True)
Path('hello.txt').write_text('isolated edit')
print(json.dumps({'finished': True, 'text': 'the model says it passed'}), flush=True)
"""

    def is_available(self):
        return self.available, "fixture CLI missing"

    def build_command(self, run):
        return [sys.executable, "-c", self.script]

    def prepare(self, run):
        return {}

    def parse_stream_line(self, line):
        if line.startswith("{"):
            return StreamEvent(**json.loads(line))
        return None


class FixtureSandbox:
    def is_available(self):
        return True

    def build_launch(self, command, run, settings, extra_env):
        return command, {**os.environ, **extra_env}


class CliRuntimeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "main")
        (self.repo / "hello.txt").write_text("original")
        git(self.repo, "add", "hello.txt")
        git(self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "initial")
        self.driver = FakeDriver()
        self.progress = []
        self.stream = []
        self.approvals = []
        self.approve = False

        async def approve(*args, **kwargs):
            if "rule" not in kwargs:
                return True
            self.approvals.append((args, kwargs, (self.repo / "hello.txt").read_text()))
            return self.approve

        self.runtime = CliSubAgentRuntime(
            self.repo, self.root / "logs", self.driver, WorktreeManager(self.repo),
            sandbox=FixtureSandbox(), timeout=2, on_tool_action=approve,
            on_progress=lambda *update: self.progress.append(update),
            on_stream=lambda *update: self.stream.append(update),
            verify=lambda workspace, cmd: ("failure details", {"executed": True, "exit_code": 12, "command": cmd}),
        )

    def ticket(self, task="task_one", **kwargs):
        return OrganTicket(task, "fixture", "Update hello", expected_result="code_change", **kwargs)

    async def test_stream_logs_approval_and_git_diff_are_independent_of_model_claim(self):
        no = await self.runtime.run_ticket(self.ticket())
        self.assertFalse(no.success)
        self.assertFalse(no.merge_approved)
        self.assertEqual(no.changed_files, ["hello.txt"])
        self.assertEqual(no.cli_session_id, "test-session-1")
        self.assertIn("raw terminal trace", Path(no.trace_file_path).read_text())
        self.assertNotIn("raw terminal trace", no.one_line_summary)
        self.assertIn(("task_one", "fixture", "step"), self.progress)
        self.assertEqual(self.approvals[0][1]["rule"], "merge_worktree_changes")
        self.assertEqual(self.approvals[0][2], "original")
        self.assertEqual((self.repo / "hello.txt").read_text(), "original")

        self.approve = True
        yes = await self.runtime.run_ticket(self.ticket("task_two"))
        self.assertTrue(yes.success)
        self.assertTrue(yes.merge_approved)
        self.assertEqual((self.repo / "hello.txt").read_text(), "isolated edit")
        self.assertFalse(Path(yes.worktree.worktree_path).exists())

    async def test_verify_exit_code_or_out_of_scope_edit_prevents_any_merge_request(self):
        failed = await self.runtime.run_ticket(self.ticket(verify_command="false"))
        self.assertFalse(failed.success)
        self.assertFalse(failed.verification_passed)
        self.assertEqual(failed.verification_exit_code, 12)
        outside = await self.runtime.run_ticket(self.ticket("task_two", scope_paths=["other/"]))
        self.assertFalse(outside.success)
        self.assertIn("范围", outside.one_line_summary)
        self.assertEqual(self.approvals, [])

    async def test_watchdog_terminates_a_process_that_ignores_sigterm(self):
        self.driver.script = "import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(60)"
        self.runtime.timeout = 0.25
        result = await asyncio.wait_for(self.runtime.run_ticket(self.ticket()), timeout=3)
        self.assertFalse(result.success)
        self.assertIn("超时", result.one_line_summary)
        self.assertEqual(result.runtime_failure, "runtime_error")
        self.assertEqual(self.approvals, [])

    async def test_claude_streams_visible_deltas_and_pairs_parallel_tool_receipts(self):
        driver = ClaudeDriver(self.driver.settings)
        self.assertIn("--include-partial-messages", driver.build_command(CliInvocation(self.repo, self.root, "test", True)))
        self.driver.parse_stream_line = driver.parse_stream_line
        self.driver.script = '''
import json
from pathlib import Path

def emit(event):
    print(json.dumps(event), flush=True)

def delta(kind, **fields):
    emit({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": kind, **fields}}})

emit({"type": "stream_event", "event": {"type": "message_start"}})
delta("thinking_delta", thinking="private thinking")
delta("input_json_delta", partial_json="private argument JSON")
delta("text_delta", text="Check")
delta("text_delta", text="ing <thi")
delta("text_delta", text="nk>private tag</think> files")
emit({"type": "assistant", "message": {"content": [
    {"type": "text", "text": "Checking files"},
    {"type": "tool_use", "id": "toolu_read", "name": "Read", "input": {"file_path": str(Path.cwd() / "hello.txt")}},
    {"type": "tool_use", "id": "toolu_bash", "name": "Bash", "input": {"command": "echo raw-password", "description": "private description"}},
    {"type": "tool_use", "id": "toolu_search", "name": "Grep", "input": {"pattern": "private query"}},
]}})
emit({"type": "user", "message": {"content": [
    {"type": "tool_result", "tool_use_id": "toolu_bash", "content": "private output", "is_error": True},
    {"type": "tool_result", "tool_use_id": "toolu_read", "content": "private file contents"},
    {"type": "tool_result", "tool_use_id": "toolu_search", "content": "private search results"},
]}})
emit({"type": "stream_event", "event": {"type": "message_start"}})
delta("text_delta", text="Done.")
emit({"type": "assistant", "message": {"content": [{"type": "text", "text": "Done."}]}})
emit({"type": "result", "is_error": False, "result": "Done."})
'''
        result = await self.runtime.run_ticket(OrganTicket("claude_task", "fixture", "inspect"))
        self.assertTrue(result.success)
        self.assertEqual(result.one_line_summary, "Done.")
        entries = [entry for task, organ, entry in self.stream if (task, organ) == ("claude_task", "fixture")]
        drafts = [entry for entry in entries if entry["kind"] == "text_delta"]
        self.assertEqual("".join(entry["delta"] for entry in drafts if not entry.get("reset")), "Checking  filesDone.")
        self.assertIn({"kind": "text_delta", "delta": "", "reset": True}, drafts)
        self.assertEqual([entry["text"] for entry in entries if entry["kind"] == "message"], ["Done."])
        starts = {entry["tool"]: entry for entry in entries if entry["kind"] == "tool_start"}
        ends = [entry for entry in entries if entry["kind"] == "tool_end"]
        self.assertEqual([entry["tool"] for entry in ends], ["command", "read", "search"])
        self.assertEqual([entry["id"] for entry in ends], [starts[tool]["id"] for tool in ("command", "read", "search")])
        self.assertEqual([entry["status"] for entry in ends], ["error", "done", "done"])
        self.assertEqual([starts[tool]["detail"] for tool in ("command", "read", "search")], ["echo", "hello.txt", ""])
        self.assertNotIn("private", str((entries, self.progress)))
        self.assertNotIn("raw-password", str((entries, self.progress)))
        self.assertNotIn(str(result.worktree.worktree_path), str((entries, self.progress)))
        self.assertIn("private argument JSON", Path(result.trace_file_path).read_text())

    async def test_codex_status_and_ids_survive_interleaved_tool_events(self):
        self.driver.parse_stream_line = CodexDriver(self.driver.settings).parse_stream_line
        self.driver.script = '''
import json
from pathlib import Path

def item(action, **data):
    print(json.dumps({"type": "item." + action, "item": data}), flush=True)

command = {"id": "item_1", "type": "command_execution", "command": "/bin/sh -lc 'rg token-value https://example.invalid'"}
files = {"id": "item_2", "type": "file_change", "changes": [{"path": str(Path.cwd() / "hello.txt")}, {"path": "/outside/token-value"}]}
item("started", **command)
item("started", **files)
item("completed", **command, status="completed", exit_code=2)
item("completed", **files, status="completed")
item("completed", id="item_3", type="reasoning", text="private reasoning")
print('{"type": "error", "message": "Reconnecting; private remote details"}', flush=True)
item("completed", id="item_4", type="agent_message", text="Visible conclusion")
print('{"type": "turn.completed"}', flush=True)
'''
        result = await self.runtime.run_ticket(OrganTicket("codex_task", "fixture", "inspect"))
        self.assertTrue(result.success)
        entries = [entry for _, _, entry in self.stream]
        starts = [entry for entry in entries if entry["kind"] == "tool_start"]
        ends = [entry for entry in entries if entry["kind"] == "tool_end"]
        self.assertEqual([entry["tool"] for entry in starts], ["command", "write"])
        self.assertEqual([entry["id"] for entry in starts], [entry["id"] for entry in ends])
        self.assertEqual([entry["status"] for entry in ends], ["error", "done"])
        self.assertEqual([entry["detail"] for entry in ends], ["rg", "hello.txt"])
        self.assertEqual(entries[-1], {"kind": "message", "text": "Visible conclusion"})
        self.assertNotIn("token-value", str((entries, self.progress)))
        self.assertNotIn("example.invalid", str((entries, self.progress)))
        self.assertIn("token-value", Path(result.trace_file_path).read_text())

    async def test_opencode_reports_real_completed_tools_and_accounts_for_errors(self):
        self.driver.parse_stream_line = OpenCodeDriver(self.driver.settings).parse_stream_line
        self.driver.script = '''
import json

def emit(event_type, **fields):
    print(json.dumps({"type": event_type, "sessionID": "test-session-1", "part": fields}), flush=True)

emit("step_start")
emit("tool_use", tool="shell", callID="call_failed", state={"status": "error", "input": {"command": "cat /private/value"}})
emit("tool_use", tool="read", callID="call_ok", state={"status": "completed", "input": {"filePath": "hello.txt"}})
emit("step_finish", reason="tool-calls")
emit("text", text="Visible conclusion")
emit("step_finish", reason="stop")
'''
        output = await self.runtime.run_ticket(OrganTicket("opencode_task", "fixture", "inspect"))
        self.assertTrue(output.success)
        self.assertEqual(output.cli_session_id, "test-session-1")
        tools = [entry for _, _, entry in self.stream if entry["kind"].startswith("tool_")]
        self.assertEqual([(entry["kind"], entry["tool"], entry["status"], entry["detail"]) for entry in tools], [
            ("tool_end", "command", "error", "cat"), ("tool_end", "read", "done", "hello.txt"),
        ])
        self.assertNotIn("/private/value", str((self.stream, self.progress)))

    async def test_terminal_message_keeps_the_full_prose_for_replay(self):
        self.driver.script = 'import json; print(json.dumps({"finished": True, "text": "A"*3500 + " done"}))'
        output = await self.runtime.run_ticket(OrganTicket("long_task", "fixture", "inspect"))
        self.assertTrue(output.success)
        self.assertEqual(output.one_line_summary, "A" * 280)
        self.assertEqual([entry["text"] for _, _, entry in self.stream if entry["kind"] == "message"], ["A" * 3500 + " done"])

    async def test_missing_cli_returns_actionable_error_without_creating_a_worktree(self):
        self.driver.available = False
        result = await self.runtime.run_ticket(self.ticket())
        self.assertFalse(result.success)
        self.assertIn("fixture CLI missing", result.one_line_summary)
        self.assertFalse((self.repo / ".human-agent-worktrees").exists())

    async def test_pre_tool_guard_signal_prevents_merge_even_when_cli_returns_zero(self):
        self.driver.prepare = lambda run: {"HA_CLI_HOOK_LOG": str(run.state_dir / "hook_denials.jsonl")}
        self.driver.script += """
import os
Path(os.environ['HA_CLI_HOOK_LOG']).write_text('{"rule":"destructive_delete"}')
"""
        result = await self.runtime.run_ticket(self.ticket())
        self.assertFalse(result.success)
        self.assertIn("拦截", result.one_line_summary)
        self.assertEqual(self.approvals, [])

    async def test_resuming_uses_the_same_worktree_and_cli_session(self):
        script = self.driver.script
        self.driver.script = script.replace("the model says it passed", "HA_NEEDS_INPUT: 请提供测试样例。")
        waiting = await self.runtime.run_ticket(self.ticket())
        self.assertTrue(waiting.needs_input)
        self.assertEqual(waiting.one_line_summary, "请提供测试样例。")
        self.assertEqual(self.approvals, [])

        def resume_command(run):
            self.assertEqual(run.session_id, waiting.cli_session_id)
            self.assertEqual(str(run.cwd), waiting.worktree.worktree_path)
            self.assertEqual((run.cwd / "hello.txt").read_text(), "isolated edit")
            return [sys.executable, "-c", script.replace("isolated edit", "resumed")]

        self.driver.build_command = resume_command
        self.approve = True
        completed = await self.runtime.run_ticket(self.ticket(
            "task_resumed", worktree=waiting.worktree, worktree_key="task_one", cli_session_id=waiting.cli_session_id,
        ))
        self.assertTrue(completed.success)
        self.assertEqual((self.repo / "hello.txt").read_text(), "resumed")

    async def test_non_git_and_unborn_cli_tasks_bootstrap_with_approval_or_run_read_only(self):
        plain = self.root / "plain_cli"
        plain.mkdir()
        (plain / "hello.txt").write_text("before")
        (plain / ".env").write_text("TOKEN=secret")
        rules: list[str] = []
        allow_init = False

        async def gate(*_args, **kwargs):
            rule = kwargs.get("rule")
            if rule:
                rules.append(rule)
            if rule == "init_git_baseline":
                return allow_init
            return True

        runtime = CliSubAgentRuntime(
            plain, self.root / "plain_logs", self.driver, WorktreeManager(plain),
            sandbox=FixtureSandbox(), timeout=2, on_tool_action=gate,
        )
        declined = await runtime.run_ticket(self.ticket("plain_1"))
        self.assertFalse(declined.success)
        self.assertIs(declined.baseline_approved, False)
        self.assertFalse((plain / ".git").exists())

        allow_init = True
        approved = await runtime.run_ticket(self.ticket("plain_2"))
        self.assertTrue(approved.success, approved.one_line_summary)
        self.assertEqual(rules, ["init_git_baseline", "init_git_baseline", "merge_worktree_changes"])
        self.assertEqual((plain / "hello.txt").read_text(), "isolated edit")
        self.assertEqual(git(plain, "ls-files"), "hello.txt")

        unborn = self.root / "unborn_cli"
        unborn.mkdir()
        git(unborn, "init", "-b", "main")
        (unborn / "hello.txt").write_text("unborn")
        ro_runtime = CliSubAgentRuntime(
            unborn, self.root / "unborn_logs", self.driver, WorktreeManager(unborn),
            sandbox=FixtureSandbox(), timeout=2, on_tool_action=gate,
        )
        rules.clear()
        ro_out = await ro_runtime.run_ticket(OrganTicket("ro_1", "fixture", "Read", expected_result="inspect", read_only=True))
        self.assertTrue(ro_out.success, ro_out.one_line_summary)
        self.assertEqual(rules, [])

    async def test_claude_handoff_ack_after_report_preserves_full_report_and_scrubs_note_path(self):
        collab = self.root / "temporary workspace" / ".human-agent" / "collab" / "plan_survey"
        note = collab / "notes" / "survey.txt"
        note.parent.mkdir(parents=True)
        board = collab / "board.md"
        board.write_text("# 协作看板\n", encoding="utf-8")
        note.write_text("", encoding="utf-8")
        self.driver.parse_stream_line = ClaudeDriver(self.driver.settings).parse_stream_line
        self.driver.prepare = lambda run: {"HA_TEST_NOTE_PATH": str(run.notes_path)}
        self.driver.script = '''
import json
import os
import shlex
import subprocess

def emit(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)

report = (
    "# Human Agent 项目勘察汇总报告\\n\\n"
    "## 一、项目概况\\n"
    "Human Agent 采用微内核与事件总线架构，实现大脑与躯体零耦合。\\n\\n"
    "| 目录 | 文件数 | 说明 |\\n| --- | --- | --- |\\n"
    "| `human_agent/` | 179 | 核心 Python 包 |\\n"
    "| `tests/` | 48 | 单元测试 |\\n\\n"
    "## 二、后续建议\\n"
    "1. 补充专员接入指南。\\n2. 核查核心模块测试覆盖率。\\n\\n"
    "---\\n\\n最后在交接笔记中留一行备忘："
)
path = os.environ["HA_TEST_NOTE_PATH"]
ack = f"完整报告见上文，交接备忘已成功写入 `{path}`。"
command = "printf '%s\\\\n' " + shlex.quote("Human Agent 核心包有 179 个文件") + " >> " + shlex.quote(path)
emit({"type": "system", "subtype": "init", "session_id": "11111111-1111-4111-8111-111111111111"})
emit({"type": "assistant", "message": {"content": [{"type": "text", "text": report}]}})
emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "toolu_bash", "name": "Bash", "input": {"command": command}}]}})
subprocess.run(["/bin/sh", "-c", command], check=True)
emit({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_bash", "content": "ok"}]}})
emit({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "toolu_read", "name": "Read", "input": {"file_path": path}}]}})
emit({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_read", "content": "note verified"}]}})
emit({"type": "assistant", "message": {"content": [{"type": "text", "text": ack}]}})
emit({"type": "result", "is_error": False, "result": ack})
'''
        result = await self.runtime.run_ticket(OrganTicket(
            "claude_handoff", "fixture", "汇总勘察报告", expected_result="inspect", read_only=True,
            collab_board_path=str(board), notes_path=str(note),
        ))
        self.assertTrue(result.success, result.one_line_summary)
        self.assertEqual(note.read_text(encoding="utf-8"), "Human Agent 核心包有 179 个文件\n")
        self.assertIn("# Human Agent 项目勘察汇总报告", result.deliverable_text)
        self.assertIn("| `human_agent/` | 179 | 核心 Python 包 |", result.deliverable_text)
        self.assertNotIn("notes/survey.txt", result.deliverable_text)
        self.assertNotIn(str(collab), result.deliverable_text)
        self.assertNotIn("最后在交接笔记中留一行备忘", result.deliverable_text)
        self.assertLessEqual(len(result.one_line_summary), 280)
        messages = [entry["text"] for _, _, entry in self.stream if entry["kind"] == "message"]
        self.assertEqual(len(messages), 1)
        self.assertIn("# Human Agent 项目勘察汇总报告", messages[0])
        self.assertNotIn("最后在交接笔记中留一行备忘", messages[0])

    async def test_cli_does_not_use_an_old_note_as_evidence_of_a_write(self):
        note = self.root / "previous-note.txt"
        note.write_text("上次留下的备注\n", encoding="utf-8")
        self.driver.script = f'''
import json
draft = "# 初步结果\\n\\n| 文件数 |\\n| --- |\\n| 179 |\\n\\n" + "仍待复核。" * 60
print(json.dumps({{"text": draft}}), flush=True)
print(json.dumps({{"tool": "command", "detail": "cat " + {str(note)!r}, "tool_id": "check"}}), flush=True)
print(json.dumps({{"tool": "command", "tool_done": True, "tool_id": "check"}}), flush=True)
print(json.dumps({{"text": "报告见上文。", "finished": True}}), flush=True)
'''
        result = await self.runtime.run_ticket(OrganTicket(
            "cli_existing_note", "fixture", "核对报告", read_only=True, notes_path=str(note),
        ))
        self.assertTrue(result.success, result.one_line_summary)
        self.assertEqual(result.deliverable_text, "报告见上文。")
        self.assertEqual(note.read_text(encoding="utf-8"), "上次留下的备注\n")


@unittest.skipUnless(sys.platform == "darwin", "native sandbox runs on macOS")
class NativeSandboxTest(unittest.IsolatedAsyncioTestCase):
    async def test_cli_cannot_read_or_change_main_checkout_or_use_other_ports(self):
        from human_agent.adapters.subagent_runtime.cli_runner import CliInvocation

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            cwd, state = root / "work", root / "state"
            cwd.mkdir()
            state.mkdir()
            secret = root / "secret.txt"
            secret.write_text("source")
            server = await asyncio.start_server(lambda _reader, writer: writer.close(), "127.0.0.1", 0)
            self.addAsyncCleanup(server.wait_closed)
            self.addCleanup(server.close)
            port = server.sockets[0].getsockname()[1]
            config = CliSettings(sys.executable, "test", f"http://127.0.0.1:{port}/v1", "test")
            code = """
import socket,sys
from pathlib import Path
p=Path(sys.argv[1])
for action in (lambda: p.read_text(), lambda: p.write_text('changed'), lambda: socket.create_connection(('127.0.0.1',int(sys.argv[2])),1)):
    try:
        action()
    except PermissionError:
        continue
    raise AssertionError('unexpected access')
socket.create_connection(('127.0.0.1',int(sys.argv[3])),1).close()
Path('written.txt').write_text('ok')
"""
            sandbox = NativeCliSandbox()
            blocked = await asyncio.start_server(lambda _reader, writer: writer.close(), "127.0.0.1", 0)
            try:
                command = [os.path.realpath(sys.executable), "-S", "-c", code, str(secret),
                           str(blocked.sockets[0].getsockname()[1]), str(port)]
                args, env = sandbox.build_launch(command, CliInvocation(cwd, state, "", False), config, {})
                proc = await asyncio.create_subprocess_exec(*args, env=env, cwd=cwd, stderr=asyncio.subprocess.PIPE)
                _, error = await proc.communicate()
                self.assertEqual(proc.returncode, 0, error.decode())
                self.assertEqual(secret.read_text(), "source")
                self.assertEqual((cwd / "written.txt").read_text(), "ok")
            finally:
                blocked.close()
                await blocked.wait_closed()
                server.close()
                await server.wait_closed()
