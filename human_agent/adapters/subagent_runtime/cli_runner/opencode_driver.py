"""OpenCode 2 private server and JSONL session stream."""

from __future__ import annotations

from .driver import CliInvocation, ConfiguredDriver, StreamEvent, event_field, event_object, object_event

_TOOL_KINDS = {
    "read": "read", "edit": "write", "apply_patch": "write", "write": "write", "shell": "command", "bash": "command",
    "glob": "search", "grep": "search", "list": "search", "webfetch": "web", "websearch": "web",
}


class OpenCodeDriver(ConfiguredDriver):
    cli_name = "opencode"
    prompt_transport = "file"

    def prepare(self, run: CliInvocation) -> dict[str, str]:
        model_settings = run.settings or self.settings
        config = self.state_directory(run.state_dir, "opencode-config")
        directory = self.state_directory(config, "opencode")
        allowed = ["read", "glob", "grep", "list", "shell"]
        if not run.read_only:
            allowed.append("edit")
        permissions = [
            {"action": action, "resource": "*", "effect": effect}
            for action, effect in [("*", "deny"), *((action, "allow") for action in allowed if {
                "glob": "list", "grep": "search", "edit": "write",
            }.get(action, action) not in run.denied_actions)]
        ]
        model: dict = {"modelID": model_settings.model}
        body = {name: value for name, value in {
            "reasoning_effort": run.reasoning_effort, "temperature": run.temperature,
        }.items() if value is not None}
        if body:
            model["body"] = body
        settings = {
            "model": "ha/coder",
            "providers": {"ha": {
                "env": ["HA_MODEL_TOKEN"],
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {"baseURL": model_settings.base_url},
                "models": {"coder": model},
            }},
            "permissions": permissions,
        }
        if run.max_steps is not None:
            settings["agents"] = {"human_agent": {"mode": "primary", "steps": run.max_steps}}
        self.save_settings(directory / "opencode.jsonc", settings)
        return {
            "XDG_CONFIG_HOME": str(config), "HA_MODEL_TOKEN": model_settings.token,
            "OPENCODE_DISABLE_PROJECT_CONFIG": "1", "OPENCODE_DISABLE_CLAUDE_CODE": "1",
        }

    def build_command(self, run: CliInvocation) -> list[str]:
        if run.service_port is None:
            raise ValueError("OpenCode 需要独立的本机执行服务。")
        command = [
            str(self.settings.executable), "run", "--server", f"http://127.0.0.1:{run.service_port}",
            "--format", "json", "--model", "ha/coder",
        ]
        if run.max_steps is not None:
            command += ["--agent", "human_agent"]
        if run.session_id:
            command += ["--session", run.session_id]
        if run.prompt_file:
            return [*command, *run.extra_args, "--file", str(run.prompt_file), "--", "请完成随附文本中的工单。"]
        return [*command, *run.extra_args, "--", run.prompt]

    def build_service(self, port: int) -> list[str]:
        return [str(self.settings.executable), "serve", "--hostname", "127.0.0.1", "--port", str(port)]

    def parse_stream_line(self, line: str) -> StreamEvent | None:
        event = object_event(line)
        if event is None:
            return None
        session = event_field(event, "sessionID")
        match event.get("type"):
            case "step_start":
                return StreamEvent("正在处理工单", session_id=session, step=True)
            case "tool_use":
                part = event_object(event, "part")
                state = event_object(part, "state")
                inputs = event_object(state, "input")
                kind = _TOOL_KINDS.get(event_field(part, "tool") or "", "action")
                detail = ""
                if kind in {"read", "write"}:
                    detail = event_field(inputs, "filePath") or event_field(inputs, "path") or ""
                elif kind == "command":
                    detail = event_field(inputs, "command") or ""
                status = event_field(state, "status")
                if status == "pending":
                    return None
                exit_code = event_object(state, "metadata").get("exit")
                return StreamEvent(
                    session_id=session, tool=kind, detail=detail,
                    tool_id=event_field(part, "callID") or event_field(part, "id"),
                    tool_done=status != "running",
                    tool_error=status in {"error", "failed"} or (isinstance(exit_code, int) and exit_code != 0),
                )
            case "text":
                return StreamEvent(text=event_field(event_object(event, "part"), "text"), session_id=session)
            case "step_finish":
                reason = event_field(event_object(event, "part"), "reason")
                return StreamEvent(session_id=session, finished=reason not in {"tool-calls", "tool_calls", "tool-use", "tool_use"})
            case "error":
                return StreamEvent(session_id=session, failed=True)
        return None
