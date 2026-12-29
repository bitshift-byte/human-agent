"""Safe display projections for specialist activity and visible model text."""

from __future__ import annotations

import shlex
from pathlib import Path, PurePath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .decision_models import ActiveTaskItem

_DISPLAY_PATH_EXTRA = frozenset(" .+()/,[]（）【】-_")
_COMMANDS = frozenset({
    "awk", "bash", "bun", "cargo", "cat", "cd", "cmake", "cp", "curl", "cut", "diff", "docker", "echo", "env",
    "false", "fd", "find", "fish", "git", "go", "gradle", "grep", "head", "jq", "ls", "make", "mkdir", "mv", "mvn",
    "ninja", "node", "npm", "npx", "perl", "pip", "pip3", "pnpm", "printf", "pwd", "pytest", "python", "python3", "rg",
    "rm", "ruff", "sed", "sh", "sort", "tail", "test", "touch", "tree", "true", "uniq", "uv", "wc", "which", "xargs",
    "yarn", "zsh",
})
_SHELLS = frozenset({"bash", "fish", "sh", "zsh"})
LEGACY_PLAN_FEEDBACK_LIMIT = 360
DELIVERABLE_TEXT_LIMIT = 3600
_LOG_FENCE_TYPES = {"console", "shell-session", "shellsession", "terminal", "log", "output", "stdout", "stderr"}
_MAYBE_LOG_FENCE_TYPES = {"", "text", "plaintext", "txt", "sh", "bash", "shell", "zsh", "powershell"}

_NOTE_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_*-")
_NOTE_LEFT_BLOCK = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./\\-")
_NOTE_RIGHT_BLOCK = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
_UNQUOTED_COLLAB_RIGHT_STOP = frozenset("`'\"()[]】>，。；、！？")
_UNQUOTED_COLLAB_LEFT_STOP = frozenset("/\\`'\"()[]，。；、")
_COLLAB_LEADIN_STARTS = ("接下来", "最后", "下面")
_COLLAB_LEADIN_CUES = ("交接笔记", "协作看板", "交接备忘", "备忘")

_ABOVE_PHRASES = frozenset({
    f"{p}see above{s}"
    for p in ("", "please ")
    for s in ("", " for report", " for the report", " for full report", " for the full report")
} | {
    f"{t}{f}report is above"
    for t in ("", "the ")
    for f in ("", "full ")
})
_HANDOFF_CLAUSE_EXACT = frozenset(
    {
        f"{a}{b}{c}{d}{e}"
        for a in ("", "完整")
        for b in ("", "报告", "结论", "结果")
        for c in ("", "请")
        for d in ("详见", "参见", "见", "如")
        for e in ("上文", "前文")
    }
    | {
        f"{subj}已{opt1}{opt2}{verb}{dest}"
        for subj in ("", "交接备忘", "协作备忘", "交接笔记", "统计结果", "备忘", "结果", "报告")
        for opt1 in ("", "经")
        for opt2 in ("", "成功")
        for verb in ("发布", "写入", "写好", "追加", "记录")
        for dest in (
            "",
            *(
                f"{prep}{place}"
                for prep in ("", "到", "至", "在")
                for place in ("协作看板", "看板", "交接备忘", "交接笔记", "备忘")
            ),
        )
    }
    | {
        f"{subj}{opt}{done}"
        for subj in ("", "任务", "报告汇总", "汇总报告", "报告", "汇总", "统计", "统计结果")
        for opt in ("", "已")
        for done in ("完成", "交付")
    }
    | {"结论", "全程只读", "未修改任何文件", "note saved", "handoff note saved"}
    | _ABOVE_PHRASES
)
_HANDOFF_PUBLISHED_VERBS = tuple(
    f"已{opt1}{opt2}{verb}"
    for opt1 in ("经", "")
    for opt2 in ("成功", "")
    for verb in ("发布", "写入", "写好", "追加", "记录")
)
_HANDOFF_INTRO_STARTS = ("接下来我", "我现在", "让我先", "下面我", "我先", "正在")
_HANDOFF_INTRO_VERBS = ("查看", "读取", "检查", "统计", "记录", "写")
_CLAUSE_SEPS = frozenset("。.!！？?，,；;\n（）()：:")

_REDACTED = "[已脱敏]"
_OUTSIDE_PATH = "[工作区外路径已隐藏]"
_QUERY_SECRET_KEYS = (
    "access_token", "access-token", "accesstoken",
    "auth_token", "auth-token", "authtoken",
    "api_key", "api-key", "apikey",
    "signature", "password", "passwd", "secret", "token", "auth", "key", "sig",
)
_QUERY_VAL_STOP = frozenset("&#\"'<>")
_BEARER_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._~+/=-")
_SK_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
_FLAG_SECRET_KEYS = ("api-key", "api_key", "apikey", "password", "secret", "token", "auth")
_KV_SECRET_KEYS = (
    "openai_api_key", "client_secret", "access_token", "auth_token",
    "secret_key", "password", "api_key", "token",
)
_PATH_ARG_KEYS = frozenset({"rel_path", "path", "source", "target_path"})
_BODY_ARG_KEYS = frozenset({"content", "new_block", "old_block", "patch", "body", "note", "excerpt"})


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _is_display_path(display: str) -> bool:
    return 1 <= len(display) <= 120 and all(ch.isalnum() or ch in _DISPLAY_PATH_EXTRA for ch in display)


def _is_python3_minor(executable: str) -> bool:
    if not executable.startswith("python3."):
        return False
    minor = executable[8:]
    return 1 <= len(minor) <= 2 and minor.isascii() and minor.isdecimal()


def _find_tag_ci(text: str, tag_lower: str) -> int:
    tag_len = len(tag_lower)
    start = 0
    while True:
        idx = text.find("<", start)
        if idx < 0 or idx + tag_len > len(text):
            return -1
        if text[idx : idx + tag_len].lower() == tag_lower:
            return idx
        start = idx + 1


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
    return display if _is_display_path(display) else ""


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
        if executable in _COMMANDS or _is_python3_minor(executable):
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
                end = _find_tag_ci(self._buf, "</think>")
                if end < 0:
                    # Keep the last 7 chars in case </think> is split across chunks.
                    if len(self._buf) > 7:
                        thinking.append(self._buf[:-7])
                        self._buf = self._buf[-7:]
                    break
                thinking.append(self._buf[:end])
                self._buf = self._buf[end + 8 :]
                self._in_think = False
                continue
            start = _find_tag_ci(self._buf, "<think>")
            if start >= 0:
                visible.append(self._buf[:start])
                self._buf = self._buf[start + 7 :]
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


def _strip_markdown_links(text: str) -> str:
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "[":
            close_br = text.find("]", i + 1)
            if close_br > i + 1 and "\n" not in text[i + 1 : close_br]:
                if close_br + 1 < n and text[close_br + 1] == "(":
                    close_paren = text.find(")", close_br + 2)
                    if close_paren > close_br + 2 and "\n" not in text[close_br + 2 : close_paren]:
                        out.append(text[i + 1 : close_br])
                        i = close_paren + 1
                        continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _strip_markdown_headings(text: str) -> str:
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "#" and (i == 0 or text[i - 1].isspace()):
            j = i
            while j < n and j - i < 6 and text[j] == "#":
                j += 1
            if j < n and text[j].isspace():
                while j < n and text[j].isspace():
                    j += 1
                i = j
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def compact_task_feedback(value: str, limit: int) -> str:
    """Extract a bounded plain-text excerpt for the supervisor's completion feedback."""
    value = _strip_markdown_links(visible_task_text(value))
    value = _strip_markdown_headings(value)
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


def _has_plan_feedback_heading(text: str) -> bool:
    if not text.startswith("已完成 "):
        return False
    idx = text.find(" 个协作步骤。\n- ", 4)
    return idx > 4 and text[4:idx].isdecimal()


def restore_legacy_plan_feedback(task: ActiveTaskItem, text: str) -> str | None:
    if (task.status != "completed" or len(text) != LEGACY_PLAN_FEEDBACK_LIMIT or text != task.one_line_status
            or _has_plan_feedback_heading(text)):
        return None
    steps = [
        (step.get("organ_name") or "专员", task.step_outputs.get(step.get("step_id", "")) or step.get("detail", ""))
        for step in task.step_details if step.get("status") == "completed"
    ]
    return plan_completion_feedback(steps) if steps else None


def _parse_quote_prefix(line: str) -> tuple[str, int]:
    pos = 0
    n = len(line)
    while True:
        spaces = 0
        while pos + spaces < n and spaces < 3 and line[pos + spaces] == " ":
            spaces += 1
        if pos + spaces < n and line[pos + spaces] == ">":
            pos += spaces + 1
            while pos < n and line[pos] in " \t":
                pos += 1
        else:
            break
    return line[:pos], pos


def _iter_markdown_fences(text: str) -> list[tuple[int, int, str, str]]:
    lines = text.splitlines(keepends=True)
    fences: list[tuple[int, int, str, str]] = []
    offsets: list[int] = []
    cursor = 0
    for line in lines:
        offsets.append(cursor)
        cursor += len(line)

    i = 0
    total = len(lines)
    while i < total:
        line = lines[i]
        if not line.endswith("\n"):
            i += 1
            continue
        raw = line[:-1]
        quote, pos = _parse_quote_prefix(raw)
        spaces = 0
        while pos + spaces < len(raw) and spaces < 3 and raw[pos + spaces] == " ":
            spaces += 1
        pos += spaces
        if pos < len(raw) and raw[pos] in ("`", "~"):
            fence_char = raw[pos]
            f_end = pos
            while f_end < len(raw) and raw[f_end] == fence_char:
                f_end += 1
            fence_str = raw[pos:f_end]
            if len(fence_str) >= 3:
                info = raw[f_end:].lstrip(" \t")
                open_start = offsets[i]
                body_start = offsets[i] + len(line)
                j = i + 1
                close_end: int | None = None
                body_end = len(text)
                while j < total:
                    cand = lines[j][:-1] if lines[j].endswith("\n") else lines[j]
                    if cand.startswith(quote):
                        cpos = len(quote)
                        cspaces = 0
                        while cpos + cspaces < len(cand) and cspaces < 3 and cand[cpos + cspaces] == " ":
                            cspaces += 1
                        cpos += cspaces
                        if cand.startswith(fence_str, cpos):
                            rest = cand[cpos + len(fence_str) :].lstrip("`~").strip(" \t")
                            if not rest:
                                body_end = offsets[j]
                                close_end = offsets[j] + len(cand)
                                j += 1
                                break
                    j += 1
                end_offset = close_end if close_end is not None else len(text)
                fences.append((open_start, end_offset, info, text[body_start:body_end]))
                i = j
                continue
        i += 1
    return fences


def _is_log_line(line: str) -> bool:
    s = line.lstrip(" \t")
    while s.startswith(">"):
        s = s[1:].lstrip(" \t")
    if not s:
        return False
    if s[0] == "$" and len(s) > 1 and s[1].isspace() and s[1:].strip():
        return True
    low = s.lower()
    if low.startswith("ps "):
        gt = s.find(">", 3)
        if gt > 3 and gt + 1 < len(s) and s[gt + 1].isspace() and s[gt + 1 :].strip():
            return True
    at = s.find("@")
    if at > 0 and all(_is_word_char(ch) or ch in ".-" for ch in s[:at]):
        colon = s.find(":", at + 1)
        if colon > at + 1 and all(_is_word_char(ch) or ch in ".-" for ch in s[at + 1 : colon]):
            for prompt_char in ("$", "#"):
                pidx = s.find(prompt_char, colon + 2)
                if pidx > colon + 1 and pidx + 1 < len(s) and s[pidx + 1].isspace() and s[pidx + 1 :].strip():
                    return True
    if low.startswith("traceback (most recent call last):"):
        return True
    if low.startswith("ran "):
        pos = 4
        while pos < len(low) and low[pos].isdecimal():
            pos += 1
        if pos > 4:
            for suffix in (" tests", " test"):
                if low.startswith(suffix, pos):
                    end = pos + len(suffix)
                    if end == len(low) or not _is_word_char(low[end]):
                        return True
    exit_s = low[8:] if low.startswith("process ") else low
    for ep in ("exited with code", "exit code"):
        if exit_s.startswith(ep):
            pos = len(ep)
            sep_start = pos
            while pos < len(exit_s) and exit_s[pos] in ": ":
                pos += 1
            if pos > sep_start:
                d_start = pos
                while pos < len(exit_s) and exit_s[pos].isdecimal():
                    pos += 1
                if pos > d_start and (pos == len(exit_s) or not _is_word_char(exit_s[pos])):
                    return True
    if low.startswith("on branch ") and len(low) > 10 and not low[10].isspace():
        return True
    if low.startswith("nothing to commit"):
        end = len("nothing to commit")
        if end == len(low) or not _is_word_char(low[end]):
            return True
    for prefix in ("fatal:", "error:", "stdout:", "stderr:"):
        if low.startswith(prefix):
            rest = low[len(prefix) :]
            if rest and rest[0].isspace() and rest.strip():
                return True
    pos = 0
    while pos < len(low) and low[pos].isdecimal():
        pos += 1
    if pos > 0 and pos < len(low) and low[pos] == " ":
        for status in ("passed", "failed", "skipped", "errors", "error"):
            if low.startswith(status, pos + 1):
                end = pos + 1 + len(status)
                if end == len(low) or not _is_word_char(low[end]):
                    search_pos = end
                    while True:
                        in_idx = low.find("in ", search_pos)
                        if in_idx < 0:
                            break
                        if in_idx == 0 or not _is_word_char(low[in_idx - 1]):
                            tpos = in_idx + 3
                            d0 = tpos
                            while tpos < len(low) and low[tpos].isdecimal():
                                tpos += 1
                            if tpos > d0:
                                if tpos < len(low) and low[tpos] == ".":
                                    fpos = tpos + 1
                                    while fpos < len(low) and low[fpos].isdecimal():
                                        fpos += 1
                                    if fpos > tpos + 1:
                                        tpos = fpos
                                if tpos < len(low) and low[tpos] == "s":
                                    if tpos + 1 == len(low) or not _is_word_char(low[tpos + 1]):
                                        return True
                        search_pos = in_idx + 1
                    break
    return False


def _is_log_body(body: str) -> bool:
    return any(_is_log_line(line) for line in body.splitlines())


def _find_collab_dir_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "." and i + 20 <= n and text[i : i + 12].lower() == ".human-agent":
            if text[i + 12] in "/\\" and text[i + 13 : i + 19].lower() == "collab" and text[i + 19] in "/\\":
                marker_end = i + 20
                line_start = text.rfind("\n", 0, i) + 1
                line_end = text.find("\n", marker_end)
                if line_end < 0:
                    line_end = n

                # Try quoted form first.
                quoted_span: tuple[int, int] | None = None
                for qpos in range(i - 1, line_start - 1, -1):
                    if text[qpos] in "`\"'":
                        q = text[qpos]
                        before_marker = text[qpos + 1 : i]
                        if before_marker == "" or before_marker.endswith(("/", "\\")):
                            if not any(ch in "`\"'" for ch in before_marker):
                                close_q = text.find(q, marker_end, line_end)
                                if close_q > marker_end and not any(ch in "`\"'" for ch in text[marker_end:close_q]):
                                    quoted_span = (qpos, close_q + 1)
                        break
                if quoted_span is not None:
                    spans.append(quoted_span)
                    i = quoted_span[1]
                    continue

                # Unquoted form.
                r = marker_end
                while r < line_end and not text[r].isspace() and text[r] not in _UNQUOTED_COLLAB_RIGHT_STOP:
                    r += 1
                if r > marker_end:
                    left = i
                    if left > line_start and text[left - 1] in "/\\":
                        cur = left - 1
                        while cur > line_start:
                            seg_end = cur
                            while cur > line_start and not text[cur - 1].isspace() and text[cur - 1] not in _UNQUOTED_COLLAB_LEFT_STOP:
                                cur -= 1
                            if cur > line_start and text[cur - 1] in "/\\":
                                left = cur - 1
                                cur -= 1
                            elif cur == seg_end:
                                left = cur
                                break
                            else:
                                # Check optional Windows drive letter like C:
                                if seg_end - cur == 2 and text[cur].isascii() and text[cur].isalpha() and text[cur + 1] == ":":
                                    left = cur
                                break
                        else:
                            left = cur
                        if left >= line_start + 2 and text[left - 1] == ":" and text[left - 2].isascii() and text[left - 2].isalpha():
                            left -= 2
                    spans.append((left, r))
                    i = r
                    continue
        i += 1
    return spans


def _find_notes_rel_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] in ("n", "N") and i + 6 <= n and text[i : i + 5].lower() == "notes" and text[i + 5] in "/\\":
            span_start = i - 1 if i > 0 and text[i - 1] == "`" else i
            if span_start > 0 and text[span_start - 1] in _NOTE_LEFT_BLOCK:
                i += 1
                continue
            pos = i + 6
            while pos < n and text[pos] in _NOTE_NAME_CHARS:
                pos += 1
            if pos > i + 6 and pos + 4 <= n and text[pos : pos + 4].lower() == ".txt":
                span_end = pos + 4
                if span_end < n and text[span_end] == "`":
                    span_end += 1
                if span_end == n or text[span_end] not in _NOTE_RIGHT_BLOCK:
                    spans.append((span_start, span_end))
                    i = span_end
                    continue
        i += 1
    return spans


def _remove_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    out: list[str] = []
    cursor = 0
    for start, end in spans:
        if start >= cursor:
            out.append(text[cursor:start])
            cursor = end
    out.append(text[cursor:])
    return "".join(out)


def _strip_collab_note_clauses(text: str) -> str:
    lines = text.splitlines(keepends=True)
    out_lines: list[str] = []
    for line in lines:
        nl = "\n" if line.endswith("\n") else ""
        body = line[:-1] if nl else line
        note_spans = _find_notes_rel_spans(body)
        if not note_spans:
            out_lines.append(line)
            continue
        remove: list[tuple[int, int]] = []
        n = len(body)
        for nstart, nend in note_spans:
            sent_start = body.rfind("。", 0, nstart) + 1
            sent_end = body.find("。", nend)
            clause_end = (sent_end + 1) if sent_end >= 0 else n
            if sent_end < 0 and clause_end > nend and body[clause_end - 1] == ".":
                pass
            # Form 1: [，,;；]?\s*(?:同时|并|最后)?(?:已将)?(?:交接备忘|协作备忘|交接笔记)[^。\n]*?<note>[^。\n]*[。.]?
            matched_start: int | None = None
            for cue in ("交接备忘", "协作备忘", "交接笔记"):
                cpos = body.rfind(cue, sent_start, nstart)
                if cpos >= 0:
                    left = cpos
                    if left >= 2 and body[left - 2 : left] == "已将":
                        left -= 2
                    for lead in ("同时", "最后", "并"):
                        if left >= len(lead) and body[left - len(lead) : left] == lead:
                            left -= len(lead)
                            break
                    while left > sent_start and body[left - 1].isspace():
                        left -= 1
                    if left > sent_start and body[left - 1] in "，,;；":
                        left -= 1
                    matched_start = left if matched_start is None else min(matched_start, left)
            # Form 2: [，,;；]?\s*(?:如需[^，,\n]*，)?可查阅\s*<note>[^。\n]*[。.]?
            kpos = body.rfind("可查阅", sent_start, nstart)
            if kpos >= 0 and body[kpos + 3 : nstart].strip() == "":
                left = kpos
                if left > sent_start and body[left - 1] == "，":
                    rx = body.rfind("如需", sent_start, left - 1)
                    if rx >= 0 and "," not in body[rx : left - 1] and "，" not in body[rx : left - 1]:
                        left = rx
                while left > sent_start and body[left - 1].isspace():
                    left -= 1
                if left > sent_start and body[left - 1] in "，,;；":
                    left -= 1
                matched_start = left if matched_start is None else min(matched_start, left)
            if matched_start is not None:
                remove.append((matched_start, clause_end))
        if remove:
            remove.sort()
            merged: list[tuple[int, int]] = []
            for s, e in remove:
                if merged and s <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], e))
                else:
                    merged.append((s, e))
            body = _remove_spans(body, merged)
        out_lines.append(body + nl)
    return "".join(out_lines)


def _strip_collab_leadin(text: str) -> str:
    stripped = text.rstrip()
    if not stripped:
        return text
    last_nl = stripped.rfind("\n")
    last_line = stripped[last_nl + 1 :]
    for start in _COLLAB_LEADIN_STARTS:
        if last_line.startswith(start):
            after = last_line[len(start) :]
            if any(0 <= after.find(cue) <= 40 for cue in _COLLAB_LEADIN_CUES):
                prefix = stripped[:last_nl] if last_nl >= 0 else ""
                prefix = prefix.rstrip("\n")
                # Also drop an optional preceding "---" divider line.
                div_nl = prefix.rfind("\n")
                if div_nl >= 0 and prefix[div_nl + 1 :].strip() == "---":
                    prefix = prefix[:div_nl].rstrip("\n")
                return prefix
    return text


def has_internal_collaboration_path(text: str) -> bool:
    return bool(_find_collab_dir_spans(text) or _find_notes_rel_spans(text))


def _has_handoff_cue(receipt: str) -> bool:
    if any(cue in receipt for cue in ("见上文", "见前文", "如上文", "如前文")):
        return True
    if any(verb in receipt for verb in _HANDOFF_PUBLISHED_VERBS):
        return True
    low = receipt.lower()
    for phrase in ("note saved", *_ABOVE_PHRASES):
        pos = 0
        while True:
            idx = low.find(phrase, pos)
            if idx < 0:
                break
            if phrase == "note saved":
                left_ok = idx == 0 or not _is_word_char(low[idx - 1])
                end = idx + len(phrase)
                right_ok = end == len(low) or not _is_word_char(low[end])
                if left_ok and right_ok:
                    return True
            else:
                return True
            pos = idx + 1
    return False


def _is_handoff_clause(part: str) -> bool:
    if part.lower() in _HANDOFF_CLAUSE_EXACT:
        return True
    if part.startswith("供") and part.endswith("步骤引用"):
        middle = part[1:-4].strip()
        return middle == "" or all(_is_word_char(ch) or ch == "-" for ch in middle)
    return False


def _split_handoff_clauses(text: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    for ch in text:
        if ch in _CLAUSE_SEPS:
            if buf:
                clause = "".join(buf).strip()
                if clause:
                    parts.append(clause)
                buf.clear()
        else:
            buf.append(ch)
    if buf:
        clause = "".join(buf).strip()
        if clause:
            parts.append(clause)
    return parts


def _only_handoff_receipt(text: str) -> bool:
    cleaned = _remove_spans(text, _find_collab_dir_spans(text))
    cleaned = _remove_spans(cleaned, _find_notes_rel_spans(cleaned))
    receipt = cleaned.replace("**", "").strip()
    if len(receipt) > 120 or not _has_handoff_cue(receipt):
        return False
    clauses = _split_handoff_clauses(receipt)
    return bool(clauses) and all(_is_handoff_clause(part) for part in clauses)


def _is_handoff_intro(text: str) -> bool:
    for start in _HANDOFF_INTRO_STARTS:
        if text.startswith(start):
            rest = text[len(start) :]
            if rest.startswith(("去", "来")):
                rest = rest[1:]
            return rest.startswith(_HANDOFF_INTRO_VERBS)
    return False


def select_specialist_prose(final_text: str, *, before_handoff: str = "") -> str:
    """Use prior prose only when a confirmed handoff is followed by a receipt without new content."""
    last = visible_task_text(final_text)
    if not before_handoff or not _only_handoff_receipt(last):
        return last
    candidate = _strip_collab_leadin(visible_task_text(before_handoff)).strip()
    if not candidate or _only_handoff_receipt(candidate) or (len(candidate) < 120 and _is_handoff_intro(candidate)):
        return last
    return candidate


def _collapse_blank_lines(text: str) -> str:
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text


def sanitize_deliverable_text(value: str, limit: int | None = DELIVERABLE_TEXT_LIMIT) -> str:
    """Keep report Markdown, removing command transcripts and internal collaboration paths."""
    text = visible_task_text(value)
    if not text:
        return ""

    drop_fences: list[tuple[int, int]] = []
    for start, end, info, body in _iter_markdown_fences(text):
        tokens = info.strip().casefold().split(maxsplit=1)
        language = tokens[0] if tokens else ""
        if language in _LOG_FENCE_TYPES or (language in _MAYBE_LOG_FENCE_TYPES and _is_log_body(body)):
            drop_fences.append((start, end))
    if drop_fences:
        text = _remove_spans(text, drop_fences)

    text = _strip_collab_leadin(text)
    text = _remove_spans(text, _find_collab_dir_spans(text))
    text = _strip_collab_note_clauses(text)
    text = _remove_spans(text, _find_notes_rel_spans(text))
    text = _collapse_blank_lines(text).strip()
    if limit is None or len(text) <= limit:
        return text
    boundary = max(text.rfind("\n", 0, limit), *(text.rfind(mark, 0, limit) for mark in "。！？"))
    end = boundary + 1 if boundary >= limit // 2 else limit - 1
    for f_start, f_end, _, _ in _iter_markdown_fences(text):
        if f_start < end < f_end:
            end = f_start
            break
    return text[:end].rstrip() + ("…" if end < limit else "")


def _consume_quoted_or_token(text: str, pos: int) -> int:
    n = len(text)
    if pos >= n:
        return pos
    if text[pos] in "\"'":
        quote = text[pos]
        end = pos + 1
        while end < n and text[end] != quote:
            end += 1
        if end < n and text[end] == quote:
            return end + 1
    end = pos
    while end < n and not text[end].isspace():
        end += 1
    return end


def _mask_query_secrets(text: str) -> str:
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] in "?&":
            matched = False
            for key in _QUERY_SECRET_KEYS:
                klen = len(key)
                if i + 1 + klen < n and text[i + 1 : i + 1 + klen].lower() == key and text[i + 1 + klen] == "=":
                    val_start = i + 2 + klen
                    val_end = val_start
                    while val_end < n and not text[val_end].isspace() and text[val_end] not in _QUERY_VAL_STOP:
                        val_end += 1
                    if val_end > val_start:
                        out.append(text[i:val_start])
                        out.append(_REDACTED)
                        i = val_end
                        matched = True
                    break
            if matched:
                continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _mask_bearer_and_sk(text: str) -> str:
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        at_word_start = i == 0 or not _is_word_char(text[i - 1])
        if at_word_start:
            if i + 7 < n and text[i : i + 6].lower() == "bearer" and text[i + 6].isspace():
                pos = i + 6
                while pos < n and text[pos].isspace():
                    pos += 1
                end = pos
                while end < n and text[end] in _BEARER_CHARS:
                    end += 1
                if end - pos >= 8:
                    out.append(text[i:pos])
                    out.append(_REDACTED)
                    i = end
                    continue
            if i + 15 <= n and text[i : i + 3] == "sk-":
                end = i + 3
                while end < n and text[end] in _SK_CHARS:
                    end += 1
                if end - (i + 3) >= 12:
                    out.append(_REDACTED)
                    i = end
                    continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _mask_flag_and_kv_secrets(text: str) -> str:
    out: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i : i + 2] == "--":
            matched_flag = False
            for key in _FLAG_SECRET_KEYS:
                klen = len(key)
                if i + 2 + klen < n and text[i + 2 : i + 2 + klen].lower() == key:
                    pos = i + 2 + klen
                    if text[pos] == "=":
                        val_start = pos + 1
                    elif text[pos].isspace():
                        val_start = pos
                        while val_start < n and text[val_start].isspace():
                            val_start += 1
                    else:
                        continue
                    val_end = _consume_quoted_or_token(text, val_start)
                    if val_end > val_start:
                        out.append(text[i:val_start])
                        out.append(_REDACTED)
                        i = val_end
                        matched_flag = True
                        break
            if matched_flag:
                continue

        if i == 0 or not _is_word_char(text[i - 1]):
            matched_kv = False
            for key in _KV_SECRET_KEYS:
                klen = len(key)
                if i + klen < n and text[i : i + klen].lower() == key:
                    pos = i + klen
                    while pos < n and text[pos].isspace():
                        pos += 1
                    if pos < n and text[pos] in "=:":
                        pos += 1
                        while pos < n and text[pos].isspace():
                            pos += 1
                        val_end = _consume_quoted_or_token(text, pos)
                        if val_end > pos:
                            out.append(text[i:pos])
                            out.append(_REDACTED)
                            i = val_end
                            matched_kv = True
                    break
            if matched_kv:
                continue

        out.append(text[i])
        i += 1
    return "".join(out)


def sanitize_tool_preview(text: str, *, limit: int = 3000) -> str:
    """Mask common credentials and bound a tool input/output preview for UI display."""
    if not text:
        return ""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _mask_query_secrets(cleaned)
    cleaned = _mask_bearer_and_sk(cleaned)
    cleaned = _mask_flag_and_kv_secrets(cleaned)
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
