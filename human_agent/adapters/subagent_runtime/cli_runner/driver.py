"""Launch configuration and the small event vocabulary shared by the CLI drivers."""

from __future__ import annotations

import json
import os
import shutil
import string
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

_SESSION_FIRST = frozenset(string.ascii_letters + string.digits)
_SESSION_REST = _SESSION_FIRST | frozenset("_:-")


def is_valid_session_id(value: str) -> bool:
    return (
        isinstance(value, str)
        and 8 <= len(value) <= 128
        and value[0] in _SESSION_FIRST
        and all(ch in _SESSION_REST for ch in value[1:])
    )


class _SessionIdValidator:
    @staticmethod
    def fullmatch(value: str) -> bool:
        return is_valid_session_id(value)


SESSION_ID = _SessionIdValidator()


@dataclass(frozen=True, slots=True)
class CliSettings:
    executable: str | None
    model: str
    base_url: str
    token: str = field(repr=False)

    @property
    def gateway_port(self) -> int:
        try:
            url = urlsplit(self.base_url)
            if (url.scheme in {"http", "https"} and url.hostname == "127.0.0.1" and url.port
                    and url.username is None and url.password is None and not url.query and not url.fragment):
                return url.port
        except ValueError:
            pass
        raise ValueError("请配置带端口的本机模型网关地址，例如 http://127.0.0.1:3425/v1。")


@dataclass(frozen=True, slots=True)
class CliInvocation:
    cwd: Path
    state_dir: Path
    prompt: str
    read_only: bool
    session_id: str | None = None
    board_path: Path | None = None
    service_port: int | None = None
    notes_path: Path | None = None
    settings: CliSettings | None = None
    max_steps: int | None = None
    reasoning_effort: str | None = None
    temperature: float | None = None
    extra_args: tuple[str, ...] = ()
    denied_actions: frozenset[str] = frozenset()
    scope_paths: tuple[str, ...] = ()
    protected_paths: tuple[Path, ...] = ()
    prompt_on_stdin: bool = False
    prompt_file: Path | None = None


@dataclass(slots=True)
class StreamEvent:
    progress: str = ""
    session_id: str | None = None
    text: str | None = None
    finished: bool = False
    failed: bool = False
    tool: str = ""
    detail: str | tuple[str, ...] = ""
    tool_done: bool = False
    tool_id: str | None = None
    tool_error: bool = False
    text_delta: str = ""
    text_reset: bool = False
    step: bool = False
    step_limit_reached: bool = False


class CliDriver(Protocol):
    cli_name: str
    settings: CliSettings

    def is_available(self) -> tuple[bool, str]: ...

    def build_command(self, run: CliInvocation) -> list[str]: ...

    def prepare(self, run: CliInvocation) -> dict[str, str]: ...

    def parse_stream_line(self, line: str) -> StreamEvent | list[StreamEvent] | None: ...


def _version_sort(path: Path) -> tuple[int, ...]:
    parts = path.name.split(".")
    if parts and all(part.isascii() and part.isdigit() for part in parts):
        return tuple(int(part) for part in parts)
    return ()


def _installed_candidates(name: str) -> list[Path]:
    home = Path.home()
    match name:
        case "codex":
            return [Path(f"/Applications/{name}.app/Contents/Resources/codex-cli/bin/codex")
                    for name in ("ChatGPT", "Codex")]
        case "claude":
            managed = home / "Library/Application Support/orca/agent-runtimes/claude"
            local = home / ".local/share/claude/versions"
            return [*(p / "claude" for p in sorted(managed.glob("*"), key=_version_sort, reverse=True)),
                    home / ".local/bin/claude", *sorted(local.glob("*"), key=_version_sort, reverse=True)]
        case "opencode":
            return [Path("/Applications/OpenCode.app/Contents/Resources/opencode-cli"), home / ".opencode/bin/opencode"]
        case _:
            return []


@lru_cache(maxsize=24)
def _version(executable: str) -> str:
    try:
        result = subprocess.run(
            [executable, "--version"], capture_output=True, text=True, errors="replace",
            timeout=4, stdin=subprocess.DEVNULL, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip().splitlines()[0][:120] if result.returncode == 0 and result.stdout.strip() else ""


def _parse_leading_semver(text: str) -> tuple[int, int, int] | None:
    pos = 0
    n = len(text)
    nums: list[int] = []
    for part_idx in range(3):
        if part_idx > 0:
            if pos >= n or text[pos] != ".":
                return None
            pos += 1
        start = pos
        while pos < n and text[pos].isascii() and text[pos].isdigit():
            pos += 1
        if pos == start:
            return None
        nums.append(int(text[start:pos]))
    return nums[0], nums[1], nums[2]


def _supported_version(name: str, version: str) -> bool:
    if name == "opencode":
        rest = version
        if rest.lower().startswith("opencode") and len(rest) > 8 and rest[8].isspace():
            rest = rest[8:].lstrip()
            if rest.startswith(("v", "V")):
                rest = rest[1:]
        semver = _parse_leading_semver(rest)
        return semver is not None and semver[0] == 2
    if name == "claude":
        semver = _parse_leading_semver(version)
        return semver is not None and semver >= (2, 1, 295)
    return bool(version)


def cli_settings(name: str) -> CliSettings:
    prefix = f"HUMAN_AGENT_{name.upper()}_"
    configured = os.getenv(prefix + "BIN")
    from_path = shutil.which(name)
    candidates = [Path(configured).expanduser()] if configured else [
        *([Path(from_path)] if from_path else []), *_installed_candidates(name),
    ]
    binary = next((
        str(path.resolve()) for path in candidates
        if path.is_absolute() and path.is_file() and os.access(path, os.X_OK)
        and _supported_version(name, _version(str(path.resolve())))
    ), None)
    return CliSettings(
        binary, os.getenv(prefix + "MODEL") or os.getenv("OPENAI_MODEL", ""),
        (os.getenv(prefix + "BASE_URL") or os.getenv("OPENAI_BASE_URL", "")).rstrip("/"),
        os.getenv(prefix + "API_KEY") or os.getenv("OPENAI_API_KEY", ""),
    )


def object_event(line: str) -> dict | None:
    try:
        value = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def event_field(value: dict, key: str) -> str | None:
    field = value.get(key)
    return field if isinstance(field, str) else None


def event_object(value: dict, key: str) -> dict:
    field = value.get(key)
    return field if isinstance(field, dict) else {}


class ConfiguredDriver:
    cli_name: str
    prompt_transport = "stdin"

    def __init__(self, settings: CliSettings | None = None) -> None:
        self.settings = settings if settings is not None else cli_settings(self.cli_name)

    @staticmethod
    def state_directory(parent: Path, name: str) -> Path:
        path = parent / name
        if path.is_symlink():
            raise ValueError("CLI 会话目录包含无效的符号链接。")
        path.mkdir(mode=0o700, exist_ok=True)
        return path

    @staticmethod
    def save_settings(path: Path, settings: dict) -> None:
        ConfiguredDriver.save_private_file(path, json.dumps(settings))

    @staticmethod
    def save_private_file(path: Path, content: str) -> None:
        path.unlink(missing_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            target.write(content)

    def can_launch(self) -> bool:
        executable = self.settings.executable
        return bool(executable and Path(executable).is_file() and os.access(executable, os.X_OK))

    def is_available(self, settings: CliSettings | None = None) -> tuple[bool, str]:
        settings = settings or self.settings
        name = self.cli_name
        prefix = f"HUMAN_AGENT_{name.upper()}_"
        if not self.can_launch():
            version = {"opencode": " 2.x", "claude": " 2.1.295 或更新版本"}.get(name, "")
            return False, f"{name}{version} 无法启动。请安装可用的 CLI，或设置 {prefix}BIN 为可执行文件的绝对路径。"
        if not settings.model or not settings.token:
            return False, f"请为 {name} 配置模型和网关凭证（{prefix}MODEL / {prefix}API_KEY）。"
        try:
            settings.gateway_port
        except ValueError:
            return False, f"{name} 缺少隔离运行所需的本机模型网关。请设置 {prefix}BASE_URL。"
        return True, _version(str(settings.executable))
