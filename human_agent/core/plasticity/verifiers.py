"""Pluggable deterministic verifiers for adopted habit rules."""

from __future__ import annotations

import json
from collections.abc import Callable

from human_agent.contracts import HabitContextItem, OrganTicket, VerifiedFile

HabitRuleVerifier = Callable[[OrganTicket, HabitContextItem, VerifiedFile | None], tuple[str, str] | None]

_ONE_OFF_PREFIXES = ("这次", "此次", "本次", "临时", "仅这份")
_ONE_OFF_STOPS = frozenset("，。！？；,\n")
_ONE_OFF_ACTION_CUES = ("改", "换", "不用", "不要", "例外", "忽略", "不按", "取消", "改为", "写", "用", "设为")
_HEADER_CUES = ("第一行", "首行", "标题")
_DATE_CUES = ("第二行", "日期")
_MULTI_CLAUSE_CUES = ("并且", "同时", "以及", "然后", "还要", "不得", "必须")

_LINE_LABELS = ("第一行", "第二行", "首行", "标题")
_LINE_MODIFIERS = ("必须固定", "务必固定", "固定", "必须", "务必")
_LINE_VERBS = ("写成", "写为", "写", "是", "为", "用", "：", ":")
_UNQUOTED_FORBIDDEN = frozenset("，。；、！？,;!?\n「」“”《》")
_QUOTE_PAIRS: tuple[tuple[str, str], ...] = (("「", "」"), ("“", "”"), ("《", "》"))

_LINE_SCOPE_NOUNS = ("备忘录", "简报", "周报", "报告", "纪要", "简讯", "日报", "文件")
_RULE_SCOPE_NOUNS = ("备忘录", "简报", "周报", "报告", "纪要", "简讯", "日报", "文件", "输出", "内容")
_LINE_SCOPE_ANCHORS = ("首行", "第一行", "第二行", "标题")
_RULE_SCOPE_ANCHORS = (
    "必须包含", "务必包含", "包含",
    "不要包含", "不要出现", "不要使用",
    "不得包含", "不得出现", "不得使用",
    "禁止包含", "禁止出现", "禁止使用",
    "严禁包含", "严禁出现", "严禁使用",
    "输出", "内容", "文件", "必须是", "必须为", "务必是", "务必为",
)
_PLAIN_MARKDOWN_VERBS = ("不要加", "不加", "不用")
_PLAIN_MARKDOWN_NOUNS = ("符号", "标记", "格式")
_FORBIDDEN_VERBS = (
    "不要包含", "不要出现", "不要使用",
    "不得包含", "不得出现", "不得使用",
    "禁止包含", "禁止出现", "禁止使用",
    "严禁包含", "严禁出现", "严禁使用",
)
_JSON_PREFIXES = ("输出", "内容", "文件")
_JSON_VERBS = ("必须是", "必须为", "务必是", "务必为")
_JSON_ADJS = ("合法", "有效", "标准")
_SECTION_TAILS = ("章节", "小节", "部分", "标题")


def _strip_optional_prefix(text: str, prefixes: tuple[str, ...]) -> tuple[str, str]:
    for prefix in prefixes:
        if text.startswith(prefix):
            return prefix, text[len(prefix) :]
    return "", text


def _is_scope_prefix_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_ -"


def _matches_rule_anchor(text: str, anchors: tuple[str, ...], *, check_json_prefix: bool = False) -> bool:
    for anchor in anchors:
        if text.startswith(anchor):
            if check_json_prefix and anchor in _JSON_PREFIXES:
                rest = text[len(anchor) :].lstrip()
                if any(rest.startswith(v) for v in _JSON_VERBS):
                    return True
                continue
            return True
    return False


def _strip_scope_prefix(
    summary: str,
    *,
    nouns: tuple[str, ...],
    anchors: tuple[str, ...],
    check_json_prefix: bool = False,
) -> str:
    raw = summary.strip()
    s = raw
    # Optional "(这个)?(长期)?偏好[:：]\s*"
    probe = s
    if probe.startswith("这个"):
        probe = probe[2:]
    if probe.startswith("长期"):
        probe = probe[2:]
    if probe.startswith("偏好") and len(probe) > 2 and probe[2] in ":：":
        s = probe[3:].lstrip()
    _, s = _strip_optional_prefix(s, ("以后", "今后", "每次"))
    # Match "[\w -]{0,28}<noun>的?[,，]?\s*" immediately before an anchor.
    best_rest: str | None = None
    for noun in nouns:
        pos = 0
        while True:
            idx = s.find(noun, pos)
            if idx == -1 or idx > 28:
                break
            if all(_is_scope_prefix_char(ch) for ch in s[:idx]):
                after = s[idx + len(noun) :]
                if after.startswith("的"):
                    after = after[1:]
                if after.startswith(("，", ",")):
                    after = after[1:]
                after = after.lstrip()
                if _matches_rule_anchor(after, anchors, check_json_prefix=check_json_prefix):
                    if best_rest is None or len(after) < len(best_rest):
                        best_rest = after
            pos = idx + 1
    return best_rest if best_rest is not None else raw


def _strip_plain_markdown_suffix(text: str) -> str:
    for comma in ("，", ","):
        idx = text.rfind(comma)
        if idx <= 0 or text[idx - 1] not in "」”》":
            continue
        tail = text[idx + 1 :].lstrip()
        if tail.endswith("。"):
            tail = tail[:-1]
        verb, rest = _strip_optional_prefix(tail, _PLAIN_MARKDOWN_VERBS)
        if not verb:
            continue
        rest = rest.lstrip()
        if not rest.casefold().startswith("markdown"):
            continue
        rest = rest[len("markdown") :].lstrip()
        if rest in _PLAIN_MARKDOWN_NOUNS:
            return text[:idx]
    return text


def _extract_quoted(text: str, *, max_len: int | None = None) -> str | None:
    if len(text) < 2:
        return None
    for opener, closer in _QUOTE_PAIRS:
        if text[0] == opener and text[-1] == closer:
            inner = text[1:-1]
            if not inner or "\n" in inner or opener in inner or closer in inner:
                return None
            if max_len is not None and len(inner) > max_len:
                return None
            return inner
    return None


def is_rule_overridden(request: str, *, position: int | None = None) -> bool:
    for prefix in _ONE_OFF_PREFIXES:
        pos = 0
        plen = len(prefix)
        while True:
            idx = request.find(prefix, pos)
            if idx == -1:
                break
            start = idx + plen
            end = start
            limit = min(len(request), start + 48)
            while end < limit and request[end] not in _ONE_OFF_STOPS:
                end += 1
            clause = request[start:end]
            if any(cue in clause for cue in _ONE_OFF_ACTION_CUES):
                if position is None:
                    return True
                header = any(cue in clause for cue in _HEADER_CUES)
                date = any(cue in clause for cue in _DATE_CUES)
                if not (header or date) or (date if position else header):
                    return True
            pos = idx + 1
    return False


def strip_rule_scope(summary: str) -> str:
    return _strip_scope_prefix(
        summary,
        nouns=_RULE_SCOPE_NOUNS,
        anchors=_RULE_SCOPE_ANCHORS,
        check_json_prefix=True,
    )


def parse_line_literal_rule(summary: str) -> tuple[str, int, str, bool] | None:
    """Parse a single unambiguous line/heading literal rule.

    Returns (label, line_position, expected_literal, is_unquoted) or None.
    """
    scoped = _strip_scope_prefix(
        summary,
        nouns=_LINE_SCOPE_NOUNS,
        anchors=_LINE_SCOPE_ANCHORS,
    )
    if scoped.startswith(("首行", "第一行", "第二行")):
        # An exact literal line also verifies that no Markdown prefix was added.
        scoped = _strip_plain_markdown_suffix(scoped)
    label, rest = _strip_optional_prefix(scoped, _LINE_LABELS)
    if not label:
        return None
    rest = rest.lstrip()
    _, rest = _strip_optional_prefix(rest, _LINE_MODIFIERS)
    verb, rest = _strip_optional_prefix(rest, _LINE_VERBS)
    if not verb:
        return None
    rest = rest.lstrip()
    if rest.endswith("。"):
        rest = rest[:-1]
    if not rest:
        return None
    quoted = _extract_quoted(rest)
    if quoted is not None:
        expected = quoted.strip()
        is_unquoted = False
    else:
        if not (1 <= len(rest) <= 120) or any(ch in _UNQUOTED_FORBIDDEN for ch in rest):
            return None
        expected = rest.strip()
        is_unquoted = True
    if not expected or (is_unquoted and any(cue in expected for cue in _MULTI_CLAUSE_CUES)):
        return None
    position = 1 if label == "第二行" else 0
    return label, position, expected, is_unquoted


def verify_line_literal(
    ticket: OrganTicket, item: HabitContextItem, file: VerifiedFile | None,
) -> tuple[str, str] | None:
    parsed = parse_line_literal_rule(item.summary)
    if parsed is None:
        return None
    label, position, expected, _ = parsed
    if ticket.expected_result != "file" or is_rule_overridden(ticket.user_request, position=position):
        return "not_applicable", "scope"
    if not file:
        return "unknown", "unverified"
    actual = file.lines[position] if position < len(file.lines) else None
    if label == "标题" and actual is not None and actual.startswith("#") and len(actual) > 1 and actual[1].isspace():
        actual = actual[1:].lstrip()
    verdict = "met" if actual == expected else "violated"
    kind = "heading:v1" if label == "标题" else f"line-{position + 1}:v1"
    return verdict, kind


def verify_required_section(
    ticket: OrganTicket, item: HabitContextItem, file: VerifiedFile | None,
) -> tuple[str, str] | None:
    scoped = strip_rule_scope(item.summary)
    _, rest = _strip_optional_prefix(scoped, ("必须", "务必"))
    if not rest.startswith("包含"):
        return None
    rest = rest[2:].lstrip()
    if rest.endswith("。"):
        rest = rest[:-1]
    for tail in _SECTION_TAILS:
        if rest.endswith(tail):
            rest = rest[: -len(tail)].rstrip()
            break
    quoted = _extract_quoted(rest, max_len=60)
    if quoted is None:
        return None
    expected = quoted.strip()
    if not expected or any(cue in expected for cue in _MULTI_CLAUSE_CUES):
        return None
    if ticket.expected_result != "file" or is_rule_overridden(ticket.user_request):
        return "not_applicable", "scope"
    if not file:
        return "unknown", "unverified"
    found = any(expected in line for line in file.lines)
    return ("met" if found else "violated"), "section:v1"


def verify_forbidden_literal(
    ticket: OrganTicket, item: HabitContextItem, file: VerifiedFile | None,
) -> tuple[str, str] | None:
    scoped = strip_rule_scope(item.summary)
    verb, rest = _strip_optional_prefix(scoped, _FORBIDDEN_VERBS)
    if not verb:
        return None
    rest = rest.lstrip()
    if rest.endswith("。"):
        rest = rest[:-1]
    quoted = _extract_quoted(rest, max_len=60)
    if quoted is not None:
        forbidden = quoted.strip()
    elif 2 <= len(rest) <= 32 and all(ch.isascii() and (ch.isalnum() or ch in "_#-") for ch in rest):
        forbidden = rest
    else:
        return None
    if not forbidden or any(cue in forbidden for cue in _MULTI_CLAUSE_CUES):
        return None
    if ticket.expected_result != "file" or is_rule_overridden(ticket.user_request):
        return "not_applicable", "scope"
    if not file:
        return "unknown", "unverified"
    clean = all(forbidden not in line for line in file.lines)
    return ("met" if clean else "violated"), "forbid:v1"


def verify_json_format(
    ticket: OrganTicket, item: HabitContextItem, file: VerifiedFile | None,
) -> tuple[str, str] | None:
    scoped = strip_rule_scope(item.summary)
    _, rest = _strip_optional_prefix(scoped, _JSON_PREFIXES)
    rest = rest.lstrip()
    verb, rest = _strip_optional_prefix(rest, _JSON_VERBS)
    if not verb:
        return None
    _, rest = _strip_optional_prefix(rest, _JSON_ADJS)
    rest = rest.lstrip()
    if rest.endswith("。"):
        rest = rest[:-1]
    if not rest.casefold().startswith("json"):
        return None
    tail = rest[4:].lstrip()
    if tail not in ("", "格式"):
        return None
    if ticket.expected_result != "file" or is_rule_overridden(ticket.user_request):
        return "not_applicable", "scope"
    if not file:
        return "unknown", "unverified"
    try:
        json.loads("\n".join(file.lines))
    except (ValueError, TypeError):
        return "violated", "json:v1"
    return "met", "json:v1"


def default_habit_verifiers() -> tuple[HabitRuleVerifier, ...]:
    return (
        verify_line_literal,
        verify_required_section,
        verify_forbidden_literal,
        verify_json_format,
    )
