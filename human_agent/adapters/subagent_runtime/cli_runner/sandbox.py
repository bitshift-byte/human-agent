"""Native macOS restriction for the entire CLI process tree."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Collection
from pathlib import Path

from .driver import CliInvocation, CliSettings

_EXEC = Path("/usr/bin/sandbox-exec")
_SYSTEM_READ = (
    "/System", "/usr/bin", "/usr/sbin", "/usr/lib", "/usr/libexec", "/bin", "/sbin",
    "/Library/Apple", "/Library/Developer/CommandLineTools", "/Library/Frameworks/Python.framework",
    "/private/etc/ssl", "/private/var/db/timezone", "/usr/share", "/opt/homebrew/Cellar", "/opt/homebrew/lib",
)
_CHECKOUT_PRIVATE = (Path(".human-agent"), Path("data/brain.db"), Path("data/memory.db"))
_ENGINE_CONFIG = ("claude/settings.json", "claude/ha_tool_guard.py", "opencode-config/opencode/opencode.jsonc")


def normalize_scope_paths(paths: Collection[str]) -> tuple[str, ...]:
    normalized: list[str] = []
    for scope in paths:
        if not isinstance(scope, str):
            raise ValueError("CLI 可写范围须为工作区相对路径。")
        scope = scope.removesuffix("/**")
        path = Path(scope)
        if (not scope or path.is_absolute() or ".." in path.parts
                or any(c in "\\:*?[]" or ord(c) < 32 for c in scope)):
            raise ValueError("CLI 可写范围须为工作区相对路径或目录的 /** 子树。")
        normalized.append(path.as_posix())
    return tuple(dict.fromkeys(normalized))


def checkout_protected_paths(workspace: Path, checkout: Path, configured: Collection[Path]) -> tuple[Path, ...]:
    relative = list(_CHECKOUT_PRIVATE)
    for path in configured:
        source = Path(os.path.abspath(workspace / path))
        relative.extend(candidate.relative_to(workspace) for candidate in (source, source.resolve())
                        if candidate.is_relative_to(workspace) and candidate != workspace)
    return tuple(dict.fromkeys(checkout / path for path in relative))


def _path_filters(paths: Collection[Path], operator: str) -> str:
    return " ".join(f"({operator} {json.dumps(str(path), ensure_ascii=False)})" for path in paths)


def _writable_roots(run: CliInvocation) -> tuple[Path, ...]:
    if run.read_only:
        return (run.state_dir,)
    roots = tuple(run.cwd / path for path in normalize_scope_paths(run.scope_paths)) or (run.cwd,)
    if any(root.resolve() != root for root in roots):
        raise ValueError("CLI 可写范围不能包含符号链接。")
    return run.state_dir, *roots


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
        readable = _path_filters((*map(Path, _SYSTEM_READ), run.cwd, state, runtime.parent), "subpath")
        readable += " " + _path_filters((
            Path(command[0]).resolve(), Path("/dev/null"), Path("/dev/urandom"), Path("/dev/random"),
            Path("/"), Path("/System/Volumes/Data"), Path("/private/etc/hosts"), Path("/private/etc/localtime"),
        ), "literal")
        writable = _path_filters(_writable_roots(run), "subpath")
        configs = _path_filters(tuple(state / file for file in _ENGINE_CONFIG), "literal")
        protected = set(run.protected_paths) | {run.cwd / path for path in _CHECKOUT_PRIVATE}
        protected = {
            candidate for path in protected for candidate in (path, path.resolve())
            if candidate != run.cwd and candidate.is_relative_to(run.cwd)
        }
        protected_filters = _path_filters(tuple(sorted(
            Path(f"{path}{suffix}") for path in protected for suffix in ("", "-wal", "-shm", "-journal")
        )), "subpath")
        handoff = tuple(path for path in (run.board_path, run.notes_path) if path is not None)
        read_exceptions = _path_filters((run.cwd / ".git", *(state / f for f in _ENGINE_CONFIG), *handoff), "literal")
        note_write = ""
        if run.notes_path:
            note_write = f"(allow file-write* {_path_filters((run.notes_path,), 'literal')})"
        service = ""
        if run.service_port is not None:
            address = f"localhost:{run.service_port}"
            service = f"""
                (allow network-bind network-inbound (local ip "{address}"))
                (allow network-outbound (remote ip "{address}"))
            """
        # The private OpenCode server and the configured model gateway are the only TCP endpoints.
        profile = rf"""
            (version 1)
            (allow default)
            (deny file-read-data)
            (deny file-write*)
            (deny network*)
            (deny appleevent-send)
            (deny signal (target others))
            (allow file-read-data {readable})
            (allow file-write* {writable} (literal "/dev/null"))
            (deny file-read-data file-write* (regex #"/[.](git|env[^/]*|ssh|aws|docker|netrc|npmrc|human-agent)(/|$)"))
            (deny file-read-data file-write* (regex #"/([.](claude|codex|opencode|mcp[.]json)|[.](agents|github)/skills|opencode[.]jsonc?)(/|$)"))
            (allow file-read-data {read_exceptions})
            {note_write}
            (deny file-read-data file-write* {protected_filters})
            (deny file-write* {configs})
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
