"""Native macOS restriction for the entire CLI process tree."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .driver import CliInvocation, CliSettings

_EXEC = Path("/usr/bin/sandbox-exec")
_SYSTEM_READ = (
    "/System", "/usr/bin", "/usr/sbin", "/usr/lib", "/usr/libexec", "/bin", "/sbin",
    "/Library/Apple", "/Library/Developer/CommandLineTools", "/Library/Frameworks/Python.framework",
    "/private/etc/ssl", "/private/var/db/timezone", "/usr/share", "/opt/homebrew/Cellar", "/opt/homebrew/lib",
)


class NativeCliSandbox:
    def is_available(self) -> bool:
        return sys.platform == "darwin" and _EXEC.is_file()

    def build_launch(
        self, command: list[str], run: CliInvocation, settings: CliSettings, extra_env: dict[str, str],
    ) -> tuple[list[str], dict[str, str]]:
        state = run.state_dir
        tmp = state / "tmp"
        if tmp.is_symlink():
            raise ValueError("CLI 临时目录包含无效的符号链接。")
        tmp.mkdir(exist_ok=True)
        runtime = Path(sys.executable).resolve()
        readable = [
            *(f"(subpath {json.dumps(p)})" for p in _SYSTEM_READ),
            *(f"(subpath {json.dumps(str(path), ensure_ascii=False)})" for path in (
                run.cwd, state, runtime.parent,
            )),
            *(f"(literal {json.dumps(str(path), ensure_ascii=False)})" for path in (
                Path(command[0]).resolve(), Path("/dev/null"), Path("/dev/urandom"), Path("/dev/random"),
                Path("/"), Path("/System/Volumes/Data"),
                Path("/private/etc/hosts"), Path("/private/etc/localtime"),
                *((run.board_path,) if run.board_path else ()),
                *((run.notes_path,) if run.notes_path else ()),
            )),
        ]
        writable = [state] if run.read_only else [state, run.cwd]
        allowed = " ".join(f"(subpath {json.dumps(str(path), ensure_ascii=False)})" for path in writable)
        if run.notes_path:
            allowed += f" (literal {json.dumps(str(run.notes_path), ensure_ascii=False)})"
        git_pointer = json.dumps(str(run.cwd / ".git"), ensure_ascii=False)
        configs = " ".join(
            f"(literal {json.dumps(str(state / filename), ensure_ascii=False)})"
            for filename in ("claude/settings.json", "claude/ha_tool_guard.py", "opencode-config/opencode/opencode.jsonc")
        )
        service = ""
        if run.service_port is not None:
            address = f"localhost:{run.service_port}"
            service = f"""
                (allow network-bind network-inbound (local ip "{address}"))
                (allow network-outbound (remote ip "{address}"))
            """
        # The private OpenCode server and the configured model gateway are the only TCP endpoints.
        profile = f"""
            (version 1)
            (allow default)
            (deny file-read-data)
            (deny file-write*)
            (deny network*)
            (deny appleevent-send)
            (deny signal (target others))
            (allow file-read-data {' '.join(readable)})
            (allow file-write* {allowed} (literal "/dev/null"))
            (deny file-write* {configs})
            (deny file-read-data file-write* (regex #"/(\\.git|\\.env[^/]*|\\.ssh|\\.aws|\\.docker|\\.netrc|\\.npmrc)(/|$)"))
            (deny file-read-data file-write* (regex #"/[.]human-agent/organs(/|$)"))
            (allow file-read-data (literal {git_pointer}))
            (allow network-outbound (remote ip "localhost:{settings.gateway_port}"))
            {service}
        """
        env = {
            "PATH": f"{runtime.parent}:/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin",
            "SHELL": "/bin/sh", "HOME": str(state), "TMPDIR": str(tmp),
            "TMPPREFIX": str(tmp / "zsh"),
            "XDG_DATA_HOME": str(state / "data"), "XDG_CACHE_HOME": str(state / "cache"),
            "XDG_STATE_HOME": str(state / "local_state"),
            "NO_PROXY": "*", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0", "PYTHONDONTWRITEBYTECODE": "1",
            **extra_env,
        }
        return [str(_EXEC), "-p", profile, *command], env
