"""A command receipt from a sandbox, independent of execution backend."""

import shlex
from typing import NotRequired, TypedDict


class CommandArtifact(TypedDict):
    executed: bool
    exit_code: int | None
    command: str
    backend: NotRequired[str]
    image: NotRequired[str]
    timed_out: NotRequired[bool]


_ENV_KEY_FIRST = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
_ENV_KEY_REST = _ENV_KEY_FIRST | frozenset("0123456789")
_ENV_VAL_FORBIDDEN = frozenset(";&|`$<>")
_SHELL_META = frozenset(";&|<>\n`")


def _is_env_assign(token: str) -> bool:
    key, sep, value = token.partition("=")
    if not sep or not key or key[0] not in _ENV_KEY_FIRST:
        return False
    if any(ch not in _ENV_KEY_REST for ch in key[1:]):
        return False
    return not any(ch.isspace() or ch in _ENV_VAL_FORBIDDEN for ch in value)


def _is_python_executable(name: str) -> bool:
    if name in ("python", "python3"):
        return True
    if name.startswith("python3."):
        minor = name[8:]
        return bool(minor) and minor.isascii() and minor.isdecimal()
    return False


def strip_env_prefix(parts: list[str]) -> list[str]:
    """Drop optional leading `env` and safe `VAR=VALUE` assignments."""
    idx = 0
    if idx < len(parts) and parts[idx] == "env":
        idx += 1
    while idx < len(parts) and _is_env_assign(parts[idx]):
        idx += 1
    return parts[idx:]


def is_test_command(command: str) -> bool:
    if any(ch in _SHELL_META for ch in command) or "$(" in command:
        return False
    try:
        parts = shlex.split(command)
    except ValueError:
        return False
    parts = strip_env_prefix(parts)
    if parts[:2] == ["uv", "run"]:
        parts = parts[2:]
    if not parts or any(p in {"-h", "--help", "--version", "--collect-only", "--co", "--list", "--listTests"}
                        for p in parts):
        return False
    return (
        parts[0] == "pytest"
        or (_is_python_executable(parts[0])
            and parts[1:3] in (["-m", "unittest"], ["-m", "pytest"]))
        or parts[:2] in (["npm", "test"], ["pnpm", "test"], ["yarn", "test"], ["go", "test"], ["cargo", "test"])
    )
