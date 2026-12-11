"""Codex exec JSONL and explicit-thread resume."""

from __future__ import annotations

import json

from .driver import CliInvocation, ConfiguredDriver, StreamEvent, event_field, event_object, object_event


class CodexDriver(ConfiguredDriver):
    cli_name = "codex"

    def prepare(self, run: CliInvocation) -> dict[str, str]:
        home = self.state_directory(run.state_dir, "codex")
        return {"HA_MODEL_TOKEN": (run.settings or self.settings).token, "CODEX_HOME": str(home)}

    def build_command(self, run: CliInvocation) -> list[str]:
        settings = run.settings or self.settings
        # The outer NativeCliSandbox enforces the worktree policy. The installed Codex
        # workspace-write helper fails to apply its nested profile under this policy.
        command = [str(settings.executable), "exec"]
        if run.session_id:
            command += ["resume"]
        else:
            command += ["--sandbox", "danger-full-access"]
        command += [
            "--json", "--ignore-user-config", "--ignore-rules", "--skip-git-repo-check",
            "-c", 'sandbox_mode="danger-full-access"', "-c", 'approval_policy="never"', "-c", 'web_search="disabled"',
            "-c", 'mcp_servers={}', "-c", "features.apps=false", "-c", "features.plugins=false",
            "-c", "features.multi_agent=false", "-c", "features.multi_agent_v2=false",
            "-c", 'shell_environment_policy.exclude=["HA_MODEL_TOKEN"]',
            "-c", 'model_provider="human_agent"',
            "-c", f"model_providers.human_agent.base_url={json.dumps(settings.base_url)}",
            "-c", 'model_providers.human_agent.name="Human Agent"',
            "-c", 'model_providers.human_agent.env_key="HA_MODEL_TOKEN"',
            "-m", settings.model,
        ]
        if run.reasoning_effort:
            command += ["-c", f"model_reasoning_effort={json.dumps(run.reasoning_effort)}"]
        if "shell" in run.denied_actions:
            command += ["-c", "features.shell_tool=false", "-c", "features.unified_exec=false"]
        return [*command, *run.extra_args, "--", *([run.session_id] if run.session_id else []),
                "-" if run.prompt_on_stdin else run.prompt]

    def parse_stream_line(self, line: str) -> StreamEvent | None:
        event = object_event(line)
        if event is None:
            return None
        match event.get("type"):
            case "thread.started":
                return StreamEvent("已建立会话", session_id=event_field(event, "thread_id"))
            case "turn.started":
                return StreamEvent("正在处理工单")
            case "item.started" | "item.completed":
                item = event_object(event, "item")
                done = event["type"] == "item.completed"
                tool_id = event_field(item, "id")
                status = event_field(item, "status")
                error = status in {"failed", "declined"}
                match item.get("type"):
                    case "command_execution":
                        exit_code = item.get("exit_code")
                        return StreamEvent(
                            tool="command", detail=event_field(item, "command") or "", tool_id=tool_id,
                            tool_done=done, tool_error=error or (isinstance(exit_code, int) and exit_code != 0),
                        )
                    case "file_change":
                        changes = item.get("changes")
                        files = tuple(
                            path for change in (changes if isinstance(changes, list) else ())
                            if isinstance(change, dict) and (path := event_field(change, "path"))
                        )
                        return StreamEvent(tool="write", detail=files, tool_id=tool_id, tool_done=done, tool_error=error)
                    case "agent_message" if done:
                        return StreamEvent("已收到任务摘要", text=event_field(item, "text"))
                    case "reasoning" if done:
                        return StreamEvent(step=True)
                    case "web_search":
                        return StreamEvent(tool="web", tool_id=tool_id, tool_done=done, tool_error=error)
                    case "mcp_tool_call" | "collab_tool_call" | "dynamic_tool_call" | "todo_list":
                        return StreamEvent(tool="action", tool_id=tool_id, tool_done=done, tool_error=error)
            case "turn.completed":
                return StreamEvent(finished=True)
            case "turn.failed":
                return StreamEvent(failed=True)
        # A top-level error can be a reconnect advisory. The turn receipt and
        # process exit code determine whether the CLI recovered.
        return None
