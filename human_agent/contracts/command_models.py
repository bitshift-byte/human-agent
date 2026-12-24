"""A command receipt from a sandbox, independent of execution backend."""

import re
import shlex
from typing import NotRequired, TypedDict


class CommandArtifact(TypedDict):
    executed: bool
    exit_code: int | None
    command: str
    backend: NotRequired[str]
    image: NotRequired[str]
    timed_out: NotRequired[bool]


_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=[^\s;&|`$<>]*$")


def strip_env_prefix(parts: list[str]) -> list[str]:
    """Drop optional leading `env` and safe `VAR=VALUE` assignments."""
    idx = 0
    if idx < len(parts) and parts[idx] == "env":
        idx += 1
    while idx < len(parts) and _ENV_ASSIGN_RE.fullmatch(parts[idx]):
        idx += 1
    return parts[idx:]


def is_test_command(command: str) -> bool:
    if re.search(r"[;&|<>\n`]|\$\(", command):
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
        or (re.fullmatch(r"python(?:3(?:\.\d+)?)?", parts[0]) is not None
            and parts[1:3] in (["-m", "unittest"], ["-m", "pytest"]))
        or parts[:2] in (["npm", "test"], ["pnpm", "test"], ["yarn", "test"], ["go", "test"], ["cargo", "test"])
    )
