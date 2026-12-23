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
DELIVERABLE_TEXT_LIMIT = 3600
_PLAN_FEEDBACK_HEADING = re.compile(r"^已完成 \d+ 个协作步骤。\n- ")
_MARKDOWN_FENCE = re.compile(
    r"^(?P<quote>(?: {0,3}>[ \t]*)*) {0,3}(?P<fence>`{3,}|~{3,})[ \t]*(?P<info>[^\n]*)\n"
    r"(?P<body>.*?)(?:^(?P=quote) {0,3}(?P=fence)[`~]*[ \t]*$|\Z)", re.M | re.S
)
_LOG_FENCE_TYPES = {"console", "shell-session", "shellsession", "terminal", "log", "output", "stdout", "stderr"}
_LOG_LINE = re.compile(
    r"^[ \t]*(?:>[ \t]*)*(?:\$\s+\S|PS [^\n]+>\s+\S|[\w.-]+@[\w.-]+:[^\n]+[$#]\s+\S"
    r"|Traceback \(most recent call last\):|Ran \d+ tests?\b|(?:Process )?Exit(?:ed with)? code[: ]+\d+\b"
    r"|On branch \S+|nothing to commit\b|(?:fatal|error|stdout|stderr):\s+\S"
    r"|\d+ (?:passed|failed|skipped|errors?)\b[^\n]*\bin \d+(?:\.\d+)?s\b)",
    re.M | re.I,
)
_COLLAB_DIR = r"\.human-agent[/\\]collab[/\\]"
_COLLAB_DIR_PATH = re.compile(
    r"""(?P<quote>[`"'])(?:[^`"'\n]+?[/\\])?""" + _COLLAB_DIR + r"""[^`"'\n]+(?P=quote)"""
    r"""|(?:(?:[A-Za-z]:)?[/\\](?:[^/\\\s`'"()\[\]，。；、]+[/\\])*)?"""
    + _COLLAB_DIR + r"""[^\s`'")\]】>，。；、！？]+""",
    re.I,
)
_NOTE_PATH = r"(?<![A-Za-z0-9_./\\-])`?notes[/\\][A-Za-z0-9_*-]+\.txt`?(?![A-Za-z0-9_.-])"
_COLLAB_NOTE_CLAUSE = re.compile(
    r"[，,;；]?\s*(?:同时|并|最后)?(?:已将)?(?:交接备忘|协作备忘|交接笔记)[^。\n]*?"
    + _NOTE_PATH + r"[^。\n]*[。.]?"
    r"|[，,;；]?\s*(?:如需[^，,\n]*，)?可查阅\s*" + _NOTE_PATH + r"[^。\n]*[。.]?",
    re.I,
)
_NOTES_REL_PATH = re.compile(_NOTE_PATH, re.I)
_COLLAB_LEADIN = re.compile(
    r"(?:\n+---\s*)?\n*(?:最后|下面|接下来)[^\n]{0,40}(?:交接笔记|协作看板|交接备忘|备忘)[^\n]*[:：]?\s*$"
)
_ABOVE = r"(?:please )?see above(?: for (?:the )?(?:full )?report)?|(?:the )?(?:full )?report is above"
_HANDOFF_CUE = re.compile(
    r"(?:见|如)(?:上文|前文)|已(?:经)?(?:成功)?(?:发布|写入|写好|追加|记录)|\bnote saved\b|" + _ABOVE, re.I,
)
_HANDOFF_CLAUSE = re.compile(
    r"(?:(?:完整)?(?:报告|结论|结果))?(?:请)?(?:详见|参见|见|如)(?:上文|前文)"
    r"|(?:交接备忘|协作备忘|交接笔记|统计结果|备忘|结果|报告)?"
    r"已(?:经)?(?:成功)?(?:发布|写入|写好|追加|记录)(?:(?:到|至|在)?(?:协作看板|看板|交接备忘|交接笔记|备忘))?"
    r"|(?:任务|报告汇总|汇总报告|报告|汇总|统计|统计结果)?(?:已)?(?:完成|交付)"
    r"|供\s*(?:[\w-]+\s*)?步骤引用|结论|全程只读|未修改任何文件"
    r"|(?:handoff )?note saved|" + _ABOVE,
    re.I,
)
_HANDOFF_INTRO = re.compile(r"^(?:我先|我现在|让我先|接下来我|下面我|正在)(?:去|来)?(?:查看|读取|检查|统计|记录|写)")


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
        visible, _ = self.feed_parts(text)
        return visible

    def feed_parts(self, text: str) -> tuple[str, str]:
        self._buf += text
        visible: list[str] = []
        thinking: list[str] = []
        while self._buf:
            if self._in_think:
                end = _THINK_CLOSE.search(self._buf)
                if end is None:
                    # Keep the last 7 chars in case </think> is split across chunks.
                    if len(self._buf) > 7:
                        thinking.append(self._buf[:-7])
                        self._buf = self._buf[-7:]
                    break
                thinking.append(self._buf[:end.start()])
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
        return "".join(visible), "".join(thinking)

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


def has_internal_collaboration_path(text: str) -> bool:
    return bool(_COLLAB_DIR_PATH.search(text) or _NOTES_REL_PATH.search(text))


def _only_handoff_receipt(text: str) -> bool:
    receipt = _NOTES_REL_PATH.sub("", _COLLAB_DIR_PATH.sub("", text)).replace("**", "").strip()
    if len(receipt) > 120 or not _HANDOFF_CUE.search(receipt):
        return False
    clauses = [part.strip() for part in re.split(r"[。.!！？?，,；;\n（）()：:]+", receipt) if part.strip()]
    return bool(clauses) and all(_HANDOFF_CLAUSE.fullmatch(part) for part in clauses)


def select_specialist_prose(final_text: str, *, before_handoff: str = "") -> str:
    """Use prior prose only when a confirmed handoff is followed by a receipt without new content."""
    last = visible_task_text(final_text)
    if not before_handoff or not _only_handoff_receipt(last):
        return last
    candidate = _COLLAB_LEADIN.sub("", visible_task_text(before_handoff)).strip()
    if not candidate or _only_handoff_receipt(candidate) or (len(candidate) < 120 and _HANDOFF_INTRO.match(candidate)):
        return last
    return candidate


def sanitize_deliverable_text(value: str, limit: int | None = DELIVERABLE_TEXT_LIMIT) -> str:
    """Keep report Markdown, removing command transcripts and internal collaboration paths."""
    text = visible_task_text(value)
    if not text:
        return ""

    def keep_fence(match: re.Match[str]) -> str:
        info = match["info"].strip().casefold().split(maxsplit=1)
        language = info[0] if info else ""
        if language in _LOG_FENCE_TYPES:
            return ""
        if language in {"", "text", "plaintext", "txt", "sh", "bash", "shell", "zsh", "powershell"} and _LOG_LINE.search(match["body"]):
            return ""
        return match[0]

    text = _MARKDOWN_FENCE.sub(keep_fence, text)
    text = _COLLAB_LEADIN.sub("", text)
    text = _COLLAB_DIR_PATH.sub("", text)
    text = _COLLAB_NOTE_CLAUSE.sub("", text)
    text = _NOTES_REL_PATH.sub("", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if limit is None or len(text) <= limit:
        return text
    boundary = max(text.rfind("\n", 0, limit), *(text.rfind(mark, 0, limit) for mark in "。！？"))
    end = boundary + 1 if boundary >= limit // 2 else limit - 1
    for match in _MARKDOWN_FENCE.finditer(text):
        if match.start() < end < match.end():
            end = match.start()
            break
    return text[:end].rstrip() + ("…" if end < limit else "")


_REDACTED = "[已脱敏]"
_OUTSIDE_PATH = "[工作区外路径已隐藏]"
_SECRET_QUERY_RE = re.compile(
    r"([?&](?:api[_-]?key|access[_-]?token|auth[_-]?token|key|token|secret|password|passwd|auth|sig|signature)=)[^&\s#\"'<>]+",
    re.I,
)
_SECRET_BEARER_RE = re.compile(r"\b(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.I)
_SECRET_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{12,}")
_SECRET_FLAG_RE = re.compile(r"(--(?:api[-_]?key|token|secret|password|auth)(?:=|\s+))(\"[^\"]*\"|'[^']*'|\S+)", re.I)
_SECRET_KV_RE = re.compile(
    r"\b((?:OPENAI_API_KEY|API_KEY|ACCESS_TOKEN|AUTH_TOKEN|SECRET_KEY|CLIENT_SECRET|PASSWORD|TOKEN)\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|\S+)",
    re.I,
)
_PATH_ARG_KEYS = frozenset({"rel_path", "path", "source", "target_path"})
_BODY_ARG_KEYS = frozenset({"content", "new_block", "old_block", "patch", "body", "note", "excerpt"})


def sanitize_tool_preview(text: str, *, limit: int = 3000) -> str:
    """Mask common credentials and bound a tool input/output preview for UI display."""
    if not text:
        return ""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _SECRET_QUERY_RE.sub(lambda m: m.group(1) + _REDACTED, cleaned)
    cleaned = _SECRET_BEARER_RE.sub(lambda m: m.group(1) + _REDACTED, cleaned)
    cleaned = _SECRET_SK_RE.sub(_REDACTED, cleaned)
    cleaned = _SECRET_FLAG_RE.sub(lambda m: m.group(1) + _REDACTED, cleaned)
    cleaned = _SECRET_KV_RE.sub(lambda m: m.group(1) + _REDACTED, cleaned)
    cleaned = cleaned.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= limit:
        return cleaned
    total = len(cleaned)
    return f"{cleaned[:limit].rstrip()}\n…（已截断，共 {total} 字符）"


def format_tool_input(
    tool_name: str, args: dict[str, object], workspace: PurePath | None = None, *, limit: int = 1500,
) -> str:
    """Format tool arguments into a readable, redacted preview safe for UI display."""
    if not args:
        return ""
    lines: list[str] = []
    for key, raw_value in args.items():
        if raw_value is None or raw_value == "":
            continue
        if isinstance(raw_value, str):
            value = raw_value
            if key in _PATH_ARG_KEYS and not value.startswith(("http://", "https://")):
                scoped = display_tool_path(value, workspace if PurePath(value).is_absolute() else None)
                if scoped:
                    value = scoped
                elif PurePath(value).is_absolute() or ".." in PurePath(value).parts or value.startswith("~"):
                    value = _OUTSIDE_PATH
            elif key in _BODY_ARG_KEYS and len(value) > 600:
                value = f"{value[:600].rstrip()}\n…（已截断，共 {len(value)} 字符）"
        else:
            value = str(raw_value)
            if len(value) > 400:
                value = f"{value[:400].rstrip()}…"
        lines.append(f"{key}: {value}")
    return sanitize_tool_preview("\n".join(lines), limit=limit)
