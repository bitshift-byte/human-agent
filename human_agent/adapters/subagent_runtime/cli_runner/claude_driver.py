"""Claude Code's print stream and PreToolUse guard."""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

from human_agent.core.spinal_guard import default_cli_rules

from .driver import CliInvocation, ConfiguredDriver, StreamEvent, event_field, event_object, object_event

_TOOL_KINDS = {"Read": "read", "Edit": "write", "Write": "write", "Bash": "command", "Grep": "search", "Glob": "search"}
_TOOL_ACTIONS = {"Read": "read", "Glob": "list", "Grep": "search", "Bash": "shell", "Edit": "write", "Write": "write"}


class ClaudeDriver(ConfiguredDriver):
    cli_name = "claude"

    def prepare(self, run: CliInvocation) -> dict[str, str]:
        model_settings = run.settings or self.settings
        config = self.state_directory(run.state_dir, "claude")
        entrypoint = config / "ha_tool_guard.py"
        self.save_private_file(entrypoint, Path(__file__).with_name("hook.py").read_text(encoding="utf-8"))
        hook = shlex.join([
            str(Path(sys.executable).resolve()), "-I", "-S", str(entrypoint), json.dumps(default_cli_rules()),
        ])
        settings = {
            "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [
                {"type": "command", "command": hook, "timeout": 5, "onFailure": "block"},
            ]}]},
        }
        self.save_settings(config / "settings.json", settings)
        return {
            "CLAUDE_CONFIG_DIR": str(config),
            "CLAUDE_CODE_TMPDIR": str(run.state_dir / "tmp"),
            "ANTHROPIC_BASE_URL": model_settings.base_url.removesuffix("/v1"),
            "ANTHROPIC_AUTH_TOKEN": model_settings.token,
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "HA_CLI_HOOK_LOG": str(run.state_dir / "hook_denials.jsonl"),
        }

    def build_command(self, run: CliInvocation) -> list[str]:
        settings = run.settings or self.settings
        tools = ",".join(
            tool for tool, action in _TOOL_ACTIONS.items()
            if action not in run.denied_actions and not (run.read_only and action == "write")
        )
        command = [
            str(settings.executable), "-p", "--output-format", "stream-json", "--verbose",
            "--setting-sources", "user", "--strict-mcp-config", "--permission-mode", "dontAsk",
            "--mcp-config", '{"mcpServers":{}}', "--disable-slash-commands", "--no-chrome",
            "--include-hook-events", "--include-partial-messages", "--tools", tools, "--allowedTools", tools,
            "--model", settings.model,
        ]
        if run.max_steps is not None:
            command += ["--max-turns", str(run.max_steps)]
        if run.reasoning_effort:
            command += ["--effort", run.reasoning_effort]
        if run.session_id:
            command += ["--resume", run.session_id]
        return [*command, *run.extra_args, "--", *([] if run.prompt_on_stdin else [run.prompt])]

    def parse_stream_line(self, line: str) -> StreamEvent | list[StreamEvent] | None:
        event = object_event(line)
        if event is None or event.get("parent_tool_use_id") is not None:
            return None
        session = event_field(event, "session_id")
        match event.get("type"), event.get("subtype"):
            case "system", "init":
                return StreamEvent("已建立会话", session_id=session)
            case "system", "hook_response" if event.get("hook_event") == "PreToolUse" and event.get("exit_code") not in (0, None):
                return StreamEvent("终端操作未通过脊髓校验", failed=True)
            case "stream_event", _:
                return self._partial_text(event_object(event, "event"), session)
            case "assistant", _:
                return self._assistant_events(event_object(event, "message"), session)
            case "user", _:
                content = event_object(event, "message").get("content")
                return [
                    StreamEvent(session_id=session, tool="action", tool_done=True, tool_id=tool_id,
                                tool_error=block.get("is_error") is True)
                    for block in (content if isinstance(content, list) else ())
                    if isinstance(block, dict) and block.get("type") == "tool_result"
                    and (tool_id := event_field(block, "tool_use_id"))
                ]
            case "result", _:
                failed = bool(event.get("is_error"))
                return StreamEvent(text=None if failed else event_field(event, "result"), session_id=session,
                                   finished=not failed, failed=failed, step_limit_reached=event.get("subtype") == "error_max_turns")
        return None

    @staticmethod
    def _partial_text(event: dict, session: str | None) -> StreamEvent | None:
        match event.get("type"):
            case "message_start":
                return StreamEvent(session_id=session, text_reset=True, step=True)
            case "content_block_start":
                content = event_object(event, "content_block")
                if content.get("type") == "text":
                    return StreamEvent(session_id=session, text_delta=event_field(content, "text") or "")
            case "content_block_delta":
                delta = event_object(event, "delta")
                if delta.get("type") == "text_delta":
                    return StreamEvent(session_id=session, text_delta=event_field(delta, "text") or "")
        return None

    @staticmethod
    def _assistant_events(message: dict, session: str | None) -> list[StreamEvent]:
        content = message.get("content")
        if not isinstance(content, list):
            return []
        events: list[StreamEvent] = []
        text: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            match block.get("type"):
                case "text":
                    if prose := event_field(block, "text"):
                        text.append(prose)
                case "tool_use":
                    kind = _TOOL_KINDS.get(event_field(block, "name") or "", "action")
                    inputs = event_object(block, "input")
                    target_key = {"read": "file_path", "write": "file_path", "command": "command"}.get(kind)
                    detail = (event_field(inputs, target_key) or "") if target_key else ""
                    events.append(StreamEvent(
                        session_id=session, tool=kind, detail=detail, tool_id=event_field(block, "id"),
                    ))
        if text:
            events.insert(0, StreamEvent(text="\n".join(text), session_id=session))
        return events
