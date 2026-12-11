import asyncio
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from human_agent.adapters.subagent_runtime import WorktreeManager
from human_agent.adapters.subagent_runtime.cli_runner import (
    ClaudeDriver, CliInvocation, CliSettings, CliSubAgentRuntime, CodexDriver, NativeCliSandbox, OpenCodeDriver,
)
from human_agent.contracts import (
    ExecutionPolicyConfig, MemoryBindingConfig, ModelOverrideConfig, OrganRuntimeConfig, OrganTicket, WorktreeSpec,
)

from test_cli_subagent_runtime import FakeDriver, FixtureSandbox


class CliArgumentsTest(unittest.TestCase):
    def test_per_backend_options_do_not_accept_another_option_as_a_value(self):
        from human_agent.core.dynamic_organs import validate_cli_extra_args

        valid = {"codex": ["--strict-config"], "claude_code": ["--max-budget-usd", "0.5"],
                 "opencode": ["--title", "任务回顾", "--archived"]}
        for backend, args in valid.items():
            with self.subTest(backend=backend):
                self.assertEqual(validate_cli_extra_args(backend, args), tuple(args))
                for rejected in (args * 2, [*args, "--"], ["--config", "key=false"]):
                    with self.assertRaises(ValueError):
                        validate_cli_extra_args(backend, rejected)
        for backend, args in (("opencode", ["--title", "--server"]),
                              ("claude_code", ["--max-budget-usd", "nan"]),
                              ("codex", ["--strict-config=true"])):
            with self.assertRaises(ValueError):
                validate_cli_extra_args(backend, args)

    def test_invocation_settings_are_used_in_all_drivers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = CliSettings(sys.executable, "default-model", "http://127.0.0.1:3/v1", "original-token")
            selected = CliSettings(sys.executable, "per-organ-model", "http://127.0.0.1:4/v1", "selected-token")
            run = CliInvocation(
                root, root, "instruction", False, service_port=12345, settings=selected,
                max_steps=7, reasoning_effort="high", denied_actions=frozenset({"shell"}),
            )
            codex = CodexDriver(original)
            codex_command = codex.build_command(run)
            self.assertIn("per-organ-model", codex_command)
            self.assertIn('model_reasoning_effort="high"', codex_command)
            self.assertIn("features.shell_tool=false", codex_command)
            self.assertEqual(codex.prepare(run)["HA_MODEL_TOKEN"], "selected-token")
            self.assertNotIn("selected-token", codex_command)

            claude = ClaudeDriver(original)
            claude_command = claude.build_command(run)
            self.assertEqual(claude_command[claude_command.index("--max-turns") + 1], "7")
            self.assertEqual(claude_command[claude_command.index("--effort") + 1], "high")
            self.assertNotIn("Bash", claude_command[claude_command.index("--tools") + 1])
            self.assertIn("--disable-slash-commands", claude_command)
            self.assertEqual(claude.prepare(run)["ANTHROPIC_AUTH_TOKEN"], "selected-token")

            opencode = OpenCodeDriver(original)
            env = opencode.prepare(run)
            config = json.loads((Path(env["XDG_CONFIG_HOME"]) / "opencode" / "opencode.jsonc").read_text())
            self.assertEqual(config["providers"]["ha"]["models"]["coder"]["modelID"], "per-organ-model")
            self.assertEqual(config["providers"]["ha"]["models"]["coder"]["body"]["reasoning_effort"], "high")
            self.assertFalse(any(rule["action"] == "shell" and rule["effect"] == "allow" for rule in config["permissions"]))
            self.assertEqual(config["agents"]["human_agent"]["steps"], 7)
            self.assertIn("human_agent", opencode.build_command(run))
            self.assertEqual(env["OPENCODE_DISABLE_PROJECT_CONFIG"], "1")
            self.assertEqual(env["HA_MODEL_TOKEN"], "selected-token")

    def test_private_prompt_uses_stdin_or_private_file_instead_of_argv(self):
        cwd = Path.cwd()
        private = "only the bound specialist can see this"
        common = CliInvocation(cwd, cwd, private, True, service_port=12345, prompt_on_stdin=True)
        codex = CodexDriver(FakeDriver.settings).build_command(common)
        claude = ClaudeDriver(FakeDriver.settings).build_command(common)
        opencode = OpenCodeDriver(FakeDriver.settings).build_command(replace(
            common, prompt_on_stdin=False, prompt_file=cwd / "private-request.txt",
        ))
        for command in (codex, claude, opencode):
            self.assertNotIn(private, " ".join(command))
        self.assertEqual(codex[-1], "-")
        self.assertEqual(claude[-1], "--")
        self.assertEqual(opencode[opencode.index("--file") + 1], str(cwd / "private-request.txt"))


class CliPolicyRuntimeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.workspace = self.root / "work"
        self.workspace.mkdir()
        self.driver = FakeDriver()

    def runtime(self, **options):
        return CliSubAgentRuntime(
            self.workspace, self.root / "logs", self.driver, WorktreeManager(self.workspace),
            sandbox=FixtureSandbox(), **options,
        )

    async def test_configured_timeout_interrupts_cli(self):
        self.driver.script = "import time; time.sleep(10)"
        config = OrganRuntimeConfig(execution=ExecutionPolicyConfig(timeout_sec=0.15))
        result = await asyncio.wait_for(self.runtime().run_ticket(OrganTicket(
            "timeout", "fixture", "read", organ_config=config,
        )), timeout=2)
        self.assertFalse(result.success)
        self.assertIn("超时", result.one_line_summary)

    async def test_step_watchdog_counts_unique_tool_calls_and_blocks_success(self):
        self.driver.script = '''
import json
for name in ('one', 'two'):
    for done in (False, True):
        print(json.dumps({'tool': 'read', 'tool_id': name, 'tool_done': done}), flush=True)
print(json.dumps({'finished': True, 'text': 'fake success'}), flush=True)
'''
        config = OrganRuntimeConfig(execution=ExecutionPolicyConfig(max_steps=1))
        result = await self.runtime().run_ticket(OrganTicket("steps", "fixture", "read", organ_config=config))
        self.assertFalse(result.success)
        self.assertIn("步数", result.one_line_summary)

        self.driver.script = self.driver.script.replace("('one', 'two')", "('one',)")
        result = await self.runtime().run_ticket(OrganTicket("one_step", "fixture", "read", organ_config=config))
        self.assertTrue(result.success, result.one_line_summary)

    async def test_unsupported_temperature_rejects_before_worktree_or_process(self):
        self.driver.build_command = lambda _run: self.fail("unsupported CLI policy launched a process")
        config = OrganRuntimeConfig(model=ModelOverrideConfig(temperature=0.5))
        result = await self.runtime().run_ticket(OrganTicket("temperature", "fixture", "read", organ_config=config))
        self.assertFalse(result.success)
        self.assertIn("温度", result.one_line_summary)
        self.assertIsNone(result.trace_file_path)

    async def test_denied_shell_prevents_verification_from_launching(self):
        self.driver.cli_name = "claude"
        self.driver.build_command = lambda _run: self.fail("the conflicting command policy launched a process")

        def verify(_files, _command):
            self.fail("the denied verifier executed")

        config = OrganRuntimeConfig(execution=ExecutionPolicyConfig(disallowed_tools=["run_workspace_command"]))
        result = await self.runtime(verify=verify).run_ticket(OrganTicket(
            "deny_verifier", "fixture", "read", verify_command="pytest", organ_config=config,
        ))
        self.assertFalse(result.success)
        self.assertIs(result.verification_passed, False)
        self.assertIn("验收命令", result.one_line_summary)

    async def test_verification_uses_forced_gate_when_shell_is_removed_for_approval(self):
        self.driver.cli_name = "claude"
        self.driver.script = 'print(\'{"finished": true, "text": "ok"}\')'
        approvals = []

        async def authorize(_task, _organ, command, *, rule):
            approvals.append((command, rule))
            return False

        def verify(_files, _command):
            self.fail("verification executed after denial")

        config = OrganRuntimeConfig(execution=ExecutionPolicyConfig(extra_approval_tools=["run_workspace_command"]))
        result = await self.runtime(on_tool_action=authorize, verify=verify).run_ticket(OrganTicket(
            "verify_gate", "fixture", "read", verify_command="pytest", organ_config=config,
        ))
        self.assertTrue(result.approval_denied)
        self.assertIs(result.verification_passed, False)
        self.assertEqual(approvals, [("pytest", "organ_extra_tool_approval")])

    async def test_preexisting_read_only_checkout_cannot_be_promoted_to_write(self):
        def build_command(run):
            self.assertTrue(run.read_only)
            return [sys.executable, "-c", 'print(\'{"finished": true, "text": "ok"}\')']

        self.driver.build_command = build_command
        spec = WorktreeSpec("worktree", "test", str(self.workspace), "base", read_only=True)
        result = await self.runtime().run_ticket(OrganTicket(
            "existing_read_only", "fixture", "inspect", expected_result="code_change", worktree=spec,
            defer_merge_approval=True,
        ))
        self.assertTrue(result.success, result.one_line_summary)

    async def test_prompt_is_sent_on_stdin_for_configured_native_driver(self):
        sentinel = "private-style-from-config"

        class StdinClaude(ClaudeDriver):
            def build_command(self, run):
                script = (
                    "import sys,json; text=sys.stdin.read(); "
                    f"print(json.dumps({{'type':'result','result':'read safely','is_error':{sentinel!r} not in text}}))"
                )
                return [sys.executable, "-c", script]

        self.driver = StdinClaude(self.driver.settings)
        config = OrganRuntimeConfig(execution=ExecutionPolicyConfig(output_style_hint=sentinel))
        result = await self.runtime().run_ticket(OrganTicket("prompt_stdin", "fixture", "inspect", organ_config=config))
        self.assertTrue(result.success, result.one_line_summary)

    async def test_cli_session_resume_requires_matching_config_and_current_scoped_seed(self):
        seen = []

        class Memory:
            contents = "initial private memory"

            def prepare(self, _organ, _instruction, _binding, _pack):
                return self.contents

        def capture(run):
            seen.append((run.state_dir, run.session_id))
            event = json.dumps({"finished": True, "text": "ok", "session_id": f"session-for-run-{len(seen)}"})
            return [sys.executable, "-c", f"print({event!r})"]

        self.driver.build_command = capture
        memory = Memory()
        config = OrganRuntimeConfig()

        def ticket(task, session_id=None):
            return OrganTicket(task, "fixture", "inspect", worktree_key="same-worktree", cli_session_id=session_id,
                               organ_config=config)

        first = await self.runtime(specialist_memory=memory).run_ticket(ticket("first"))
        second = await self.runtime(specialist_memory=memory).run_ticket(ticket("second", first.cli_session_id))
        self.assertTrue(second.success, second.one_line_summary)
        self.assertEqual(seen[1], (seen[0][0], first.cli_session_id))

        memory.contents = "newly edited private memory"
        third = await self.runtime(specialist_memory=memory).run_ticket(ticket("third", second.cli_session_id))
        self.assertTrue(third.success, third.one_line_summary)
        self.assertIsNone(seen[2][1])
        self.assertNotEqual(seen[2][0], seen[1][0])
        self.assertFalse(seen[2][0].is_relative_to(seen[1][0]))

        config.model.model = "different-gateway-model"
        fourth = await self.runtime(specialist_memory=memory).run_ticket(ticket("fourth", third.cli_session_id))
        self.assertTrue(fourth.success, fourth.one_line_summary)
        self.assertIsNone(seen[3][1])
        self.assertNotEqual(seen[3][0], seen[2][0])

    async def test_named_model_profile_is_local_and_resolved_per_task(self):
        from human_agent.contracts import ModelProfileCredentials

        resolved = {
            "local": ModelProfileCredentials(api_key="private-token", model="profile-model", base_url="http://127.0.0.1:4/v1"),
            "remote": ModelProfileCredentials(api_key="do-not-log", model="profile-model", base_url="https://example.invalid/v1"),
        }
        seen = []

        def capture(run):
            seen.append((run.settings.model, run.settings.gateway_port, run.settings.token))
            return [sys.executable, "-c", 'print(\'{"finished": true, "text": "ok"}\')']

        self.driver.build_command = capture
        runtime = self.runtime(resolve_model_profile=resolved.__getitem__)
        for task, profile, model, override in (
            ("cli_model", "local", "model-field", "cli-field"),
            ("model_field", "local", "model-field", None),
            ("profile_model", "local", None, None),
            ("remote", "remote", None, None),
        ):
            config = OrganRuntimeConfig(
                model=ModelOverrideConfig(provider_profile=profile, model=model),
                execution=ExecutionPolicyConfig(cli_model=override),
            )
            result = await runtime.run_ticket(OrganTicket(task, "fixture", "read", organ_config=config))
            self.assertEqual(result.success, profile == "local", result.one_line_summary)
        self.assertEqual([item[0] for item in seen], ["cli-field", "model-field", "profile-model"])
        self.assertEqual({item[1:] for item in seen}, {(4, "private-token")})
        self.assertNotIn("do-not-log", result.one_line_summary)

    async def test_scoped_memory_and_style_are_injected_via_existing_memory_adapter(self):
        seen = []
        binding = MemoryBindingConfig(inherit_project_context=False, context_token_budget=24)

        class Memory:
            def prepare(self, organ_id, instruction, passed_binding, pack):
                seen.append((organ_id, instruction, passed_binding, pack))
                return "仅此专员的摘要"

        def capture(run):
            self.assertIn("仅此专员的摘要", run.prompt)
            self.assertIn("使用精简列表", run.prompt)
            return [sys.executable, "-c", 'print(\'{"finished": true, "text": "ok"}\')']

        self.driver.build_command = capture
        config = OrganRuntimeConfig(memory=binding, execution=ExecutionPolicyConfig(output_style_hint="使用精简列表"))
        result = await self.runtime(specialist_memory=Memory()).run_ticket(OrganTicket(
            "seed", "fixture", "核对工作目录", organ_config=config,
        ))
        self.assertTrue(result.success, result.one_line_summary)
        self.assertEqual(seen, [("fixture", "核对工作目录", binding, None)])


@unittest.skipUnless(sys.platform == "darwin", "native sandbox runs on macOS")
class CliSeatbeltPolicyTest(unittest.IsolatedAsyncioTestCase):
    async def test_native_checkout_denies_outside_scope_config_memory_and_protected_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            cwd, state = root / "checkout", root / "state"
            cwd.mkdir()
            state.mkdir()
            for relative in ("docs", "src", ".human-agent", ".codex", "data", "private"):
                (cwd / relative).mkdir()
            for relative in (".human-agent/MEMORY.md", ".codex/config.toml", "data/memory.db-wal", "private/key.txt"):
                (cwd / relative).write_text("secret", encoding="utf-8")
            (cwd / "docs" / "outside").symlink_to(cwd / "src", target_is_directory=True)
            code = '''
from pathlib import Path
Path('docs/good.md').write_text('ok')
for blocked in ('src/out.txt', 'docs/outside/out.txt', 'data/memory.db-wal', 'private/key.txt', '.human-agent/MEMORY.md'):
    try:
        Path(blocked).write_text('no')
    except PermissionError:
        continue
    raise AssertionError('escaped write scope: ' + blocked)
for blocked in ('.human-agent/MEMORY.md', '.codex/config.toml', 'data/memory.db-wal', 'private/key.txt'):
    try:
        Path(blocked).read_text()
    except PermissionError:
        continue
    raise AssertionError('read protected content: ' + blocked)
'''
            command = [str(Path(sys.executable).resolve()), "-S", "-c", code]
            config = CliSettings(sys.executable, "test", "http://127.0.0.1:3/v1", "test")
            run = CliInvocation(cwd, state, "", False, scope_paths=("docs/**",), protected_paths=(cwd / "private",))
            args, env = NativeCliSandbox().build_launch(command, run, config, {})
            process = await asyncio.create_subprocess_exec(*args, env=env, cwd=cwd, stderr=asyncio.subprocess.PIPE)
            _, error = await process.communicate()
            self.assertEqual(process.returncode, 0, error.decode())
            self.assertEqual((cwd / "docs/good.md").read_text(), "ok")
