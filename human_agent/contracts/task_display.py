"""Safe display projections for specialist activity and visible model text."""

from __future__ import annotations

import re
import shlex
from pathlib import Path, PurePath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .decision_models import ActiveTaskItem

_DISPLAY_PATH = re.compile(r"[\w .+()/,\[\]（）【】-]{1,120}")
_COMMANDS = frozenset({
    "awk", "bash", "bun", "cargo", "cat", "cd", "cmake", "cp", "curl", "cut", "diff", "docker", "echo", "env",
    "false", "fd", "find", "fish", "git", "go", "gradle", "grep", "head", "jq", "ls", "make", "mkdir", "mv", "mvn",
    "ninja", "node", "npm", "npx", "perl", "pip", "pip3", "pnpm", "printf", "pwd", "pytest", "python", "python3", "rg",
    "rm", "ruff", "sed", "sh", "sort", "tail", "test", "touch", "tree", "true", "uniq", "uv", "wc", "which", "xargs",
    "yarn", "zsh",
})
_SHELLS = frozenset({"bash", "fish", "sh", "zsh"})
_THINK_OPEN = re.compile(r"<think>", re.I)
_THINK_CLOSE = re.compile(r"</think>", re.I)
LEGACY_PLAN_FEEDBACK_LIMIT = 360
_PLAN_FEEDBACK_HEADING = re.compile(r"^已完成 \d+ 个协作步骤。\n- ")


def display_tool_path(value: str, workspace: PurePath | None = None) -> str:
    """Project a tool target as a short workspace-relative path, or suppress it."""
    if not value.strip() or len(value) > 4096 or not value.isprintable() or value.startswith(("~", "//")):
        return ""
    path = type(workspace)(value) if workspace is not None else PurePath(value)
    if ".." in path.parts or (workspace is None and path.anchor):
        return ""
    if workspace is not None:
        try:
            candidate = workspace / path
            root = workspace
            if isinstance(workspace, Path):
                candidate = candidate.resolve()
                root = workspace.resolve()
            path = candidate.relative_to(root)
        except (ValueError, OSError, RuntimeError):
            return ""
    display = path.as_posix()
    return display if _DISPLAY_PATH.fullmatch(display) else ""


def display_command_summary(value: str) -> str:
    """Display a recognized executable name while eliding its path and arguments."""
    for _ in range(3):
        if not value or len(value) > 16_384:
            return ""
        try:
            args = shlex.split(value)
        except ValueError:
            return ""
        if not args:
            return ""
        executable = PurePath(args[0]).name
        if executable in _SHELLS and len(args) == 3 and args[1] in {"-c", "-lc", "-ic", "-lic"}:
            value = args[2]
            continue
        if executable in _COMMANDS or re.fullmatch(r"python3\.\d{1,2}", executable):
            return executable
        return ""
    return ""


class TaskTextFilter:
    """Suppress thinking tags and their content across split streaming chunks."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._in_think = False
        self._buf = ""

    def feed(self, text: str) -> str:
        self._buf += text
        visible: list[str] = []
        while self._buf:
            if self._in_think:
                end = _THINK_CLOSE.search(self._buf)
                if end is None:
                    self._buf = self._buf[-7:]
                    break
                self._buf = self._buf[end.end():]
                self._in_think = False
                continue
            start = _THINK_OPEN.search(self._buf)
            if start is not None:
                visible.append(self._buf[:start.start()])
                self._buf = self._buf[start.end():]
                self._in_think = True
                continue
            lt = self._buf.rfind("<")
            if lt >= 0 and "<think>".startswith(self._buf[lt:].lower()):
                visible.append(self._buf[:lt])
                self._buf = self._buf[lt:]
                break
            visible.append(self._buf)
            self._buf = ""
        return "".join(visible)

    def finish(self) -> str:
        tail = "" if self._in_think else self._buf
        self.reset()
        return tail


def visible_task_text(value: str) -> str:
    """Read the visible prose from a complete specialist message."""
    filter_ = TaskTextFilter()
    return (filter_.feed(value) + filter_.finish()).strip()


def compact_task_feedback(value: str, limit: int) -> str:
    """Extract a bounded plain-text excerpt for the supervisor's completion feedback."""
    value = re.sub(r"\[([^\n\]]+)\]\([^\n)]+\)", r"\1", visible_task_text(value))
    value = re.sub(r"(?<!\S)#{1,6}\s+", "", value)
    text = " ".join(value.replace("**", "").replace("`", "").split())
    if len(text) <= limit:
        return text
    boundary = max(text.rfind(mark, 0, limit) for mark in "。！？")
    if boundary >= limit // 2:
        return text[:boundary + 1]
    return text[:limit - 1].rstrip() + "…"


def plan_completion_feedback(steps: list[tuple[str, str]]) -> str:
    limit = min(96, 420 // max(1, len(steps)))
    lines = [f"已完成 {len(steps)} 个协作步骤。"]
    for label, outcome in steps:
        summary = compact_task_feedback(outcome, limit) or "已完成。"
        lines.append(f"- {label} · {summary}")
    return "\n".join(lines)


def restore_legacy_plan_feedback(task: ActiveTaskItem, text: str) -> str | None:
    if (task.status != "completed" or len(text) != LEGACY_PLAN_FEEDBACK_LIMIT or text != task.one_line_status
            or _PLAN_FEEDBACK_HEADING.match(text)):
        return None
    steps = [
        (step.get("organ_name") or "专员", task.step_outputs.get(step.get("step_id", "")) or step.get("detail", ""))
        for step in task.step_details if step.get("status") == "completed"
    ]
    return plan_completion_feedback(steps) if steps else None
