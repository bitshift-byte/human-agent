"""Pluggable deterministic verifiers for adopted habit rules."""

from __future__ import annotations

import json
import re
from collections.abc import Callable

from human_agent.contracts import HabitContextItem, OrganTicket, VerifiedFile

HabitRuleVerifier = Callable[[OrganTicket, HabitContextItem, VerifiedFile | None], tuple[str, str] | None]

_LINE_RULE = re.compile(
    r"(首行|第一行|第二行|标题)\s*(?:(?:必须|务必)?固定|必须|务必)?(?:写成|写为|写|是|为|用|[：:])\s*"
    r"(?:「([^「」\n]+)」|“([^“”\n]+)”|《([^《》\n]+)》|"
    r"([^，。；、！？,;!?\n「」“”《》]{1,120}))。?"
)
_LINE_RULE_SCOPE = re.compile(
    r"^(?:(?:这个)?(?:长期)?偏好[：:]\s*)?(?:以后|今后|每次)?"
    r"(?:[\w -]{0,28}(?:备忘录|简报|周报|报告|纪要|简讯|日报|文件))的?[，,]?\s*(?=首行|第一行|第二行|标题)"
)
_RULE_SCOPE = re.compile(
    r"^(?:(?:这个)?(?:长期)?偏好[：:]\s*)?(?:以后|今后|每次)?"
    r"(?:[\w -]{0,28}(?:备忘录|简报|周报|报告|纪要|简讯|日报|文件|输出|内容))的?[，,]?\s*"
    r"(?=(?:必须|务必)?包含|(?:不要|不得|禁止|严禁)(?:包含|出现|使用)|(?:输出|内容|文件)?\s*(?:必须|务必)(?:是|为))"
)
_PLAIN_SUFFIX = re.compile(r"(?<=[」”》])[,，]\s*(?:不要加|不加|不用)\s*Markdown\s*(?:符号|标记|格式)。?$", re.I)
_ONE_OFF = re.compile(r"(?:这次|此次|本次|临时|仅这份)([^，。！？；,\n]{0,48})")
_MULTI_CLAUSE = re.compile(r"并且|同时|以及|然后|还要|不得|必须")

_REQUIRED_SECTION_RULE = re.compile(
    r"(?:必须|务必)?包含\s*(?:「([^「」\n]{1,60})」|“([^“”\n]{1,60})”|《([^《》\n]{1,60})》)"
    r"\s*(?:章节|小节|部分|标题)?。?"
)
_FORBIDDEN_LITERAL_RULE = re.compile(
    r"(?:不要|不得|禁止|严禁)(?:包含|出现|使用)\s*"
    r"(?:「([^「」\n]{1,60})」|“([^“”\n]{1,60})”|《([^《》\n]{1,60})》|([A-Za-z0-9_#-]{2,32}))。?"
)
_JSON_FORMAT_RULE = re.compile(
    r"(?:输出|内容|文件)?\s*(?:必须|务必)(?:是|为)(?:合法|有效|标准)?\s*JSON(?:\s*格式)?。?",
    re.I,
)


def is_rule_overridden(request: str, *, position: int | None = None) -> bool:
    for clause in _ONE_OFF.findall(request):
        if not re.search(r"改|换|不用|不要|例外|忽略|不按|取消|改为|写|用|设为", clause):
            continue
        if position is None:
            return True
        header = bool(re.search(r"第一行|首行|标题", clause))
        date = bool(re.search(r"第二行|日期", clause))
        if not (header or date) or (date if position else header):
            return True
    return False


def strip_rule_scope(summary: str) -> str:
    return _RULE_SCOPE.sub("", summary.strip())


def parse_line_literal_rule(summary: str) -> tuple[str, int, str, bool] | None:
    """Parse a single unambiguous line/heading literal rule.

    Returns (label, line_position, expected_literal, is_unquoted) or None.
    """
    scoped = _LINE_RULE_SCOPE.sub("", summary.strip())
    if scoped.startswith(("首行", "第一行", "第二行")):
        # An exact literal line also verifies that no Markdown prefix was added.
        scoped = _PLAIN_SUFFIX.sub("", scoped)
    match = _LINE_RULE.fullmatch(scoped)
    if not match:
        return None
    label = match[1]
    position = 1 if label == "第二行" else 0
    expected = next(part for part in match.groups()[1:] if part is not None).strip()
    is_unquoted = bool(match[5])
    if not expected or (is_unquoted and _MULTI_CLAUSE.search(expected)):
        return None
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
    if label == "标题" and actual is not None:
        actual = re.sub(r"^#\s+", "", actual)
    verdict = "met" if actual == expected else "violated"
    kind = "heading:v1" if label == "标题" else f"line-{position + 1}:v1"
    return verdict, kind


def verify_required_section(
    ticket: OrganTicket, item: HabitContextItem, file: VerifiedFile | None,
) -> tuple[str, str] | None:
    scoped = strip_rule_scope(item.summary)
    match = _REQUIRED_SECTION_RULE.fullmatch(scoped)
    if not match:
        return None
    expected = next(part for part in match.groups() if part is not None).strip()
    if not expected or _MULTI_CLAUSE.search(expected):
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
    match = _FORBIDDEN_LITERAL_RULE.fullmatch(scoped)
    if not match:
        return None
    forbidden = next(part for part in match.groups() if part is not None).strip()
    if not forbidden or _MULTI_CLAUSE.search(forbidden):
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
    if not _JSON_FORMAT_RULE.fullmatch(scoped):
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
