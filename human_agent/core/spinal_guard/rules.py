"""Hard-coded spinal reflex rules — deterministic safety interception without LLM guesswork."""

from __future__ import annotations

import shlex
from collections.abc import Callable, Sequence
from typing import Any

from human_agent.contracts import OrganTicket, SafetyVerdict

_SHELL_SEPARATORS = frozenset({";", "&&", "||", "|", "&"})
_DESTRUCTIVE_CN_PHRASES = ("删库", "删除数据", "清空数据库", "删除线上")
_DESTRUCTIVE_SQL_PHRASES = ("drop table", "truncate table")
_FINANCIAL_CN_PHRASES = ("转账", "打款", "付款", "扣款", "支付资金")
_FINANCIAL_EN_PHRASES = ("transfer funds",)
_BROADCAST_CN_PHRASES = ("群发外部邮件", "对外群发", "发送给客户", "修改线上生产", "覆盖线上")
_BROADCAST_EN_PHRASES = ("deploy prod",)
_CLI_IGNORE_CASE_FLAG = 2


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.casefold().split())


def _tokenize_command(text: str) -> list[str]:
    """Tokenize shell-like input preserving separators, with safe fallback for unbalanced quotes."""
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = False
        lexer.commenters = ""
        tokens = list(lexer)
        if tokens:
            return tokens
    except ValueError:
        pass
    normalized = text
    for sep in (";", "|", "&", "\n", "\r"):
        normalized = normalized.replace(sep, f" {sep} ")
    return normalized.split()


def _is_rm_command(token: str) -> bool:
    cleaned = token.strip("\"'`()[]{}，。！？；：").casefold()
    if not cleaned:
        return False
    if cleaned == "rm" or cleaned.endswith("/rm"):
        return True
    # Handle CJK prose directly prefixed to `rm`, e.g. "执行rm -rf /tmp".
    if cleaned.endswith("rm") and len(cleaned) > 2 and not cleaned[-3].isascii():
        return True
    return False


def _segment_has_rm_rf(segment: list[str], *, depth: int = 0) -> bool:
    for idx, token in enumerate(segment):
        # Inspect quoted subcommands such as `sh -c "rm -rf /tmp"`.
        if depth < 2 and any(ch.isspace() for ch in token):
            if _has_destructive_rm(token, depth=depth + 1):
                return True
        if not _is_rm_command(token):
            continue
        has_recursive = False
        has_force = False
        for arg in segment[idx + 1 :]:
            cleaned = arg.strip("\"'`()[]{}，。！？；：")
            if cleaned == "--":
                break
            if cleaned.startswith("--"):
                lower = cleaned.casefold()
                if lower == "--recursive":
                    has_recursive = True
                elif lower == "--force":
                    has_force = True
            elif cleaned.startswith("-") and len(cleaned) > 1:
                flags = cleaned[1:]
                if "r" in flags or "R" in flags:
                    has_recursive = True
                if "f" in flags:
                    has_force = True
        if has_recursive and has_force:
            return True
    return False


def _has_destructive_rm(text: str, *, depth: int = 0) -> bool:
    if not text:
        return False
    for line in text.splitlines():
        tokens = _tokenize_command(line)
        segment: list[str] = []
        for token in tokens:
            if token in _SHELL_SEPARATORS:
                if segment and _segment_has_rm_rf(segment, depth=depth):
                    return True
                segment = []
            else:
                segment.append(token)
        if segment and _segment_has_rm_rf(segment, depth=depth):
            return True
    return False


def _is_destructive_delete(text: str) -> bool:
    if any(phrase in text for phrase in _DESTRUCTIVE_CN_PHRASES):
        return True
    norm = _normalize_whitespace(text)
    if any(phrase in norm for phrase in _DESTRUCTIVE_SQL_PHRASES):
        return True
    return _has_destructive_rm(text)


def _is_financial_transfer(text: str) -> bool:
    if any(phrase in text for phrase in _FINANCIAL_CN_PHRASES):
        return True
    norm = _normalize_whitespace(text)
    return any(phrase in norm for phrase in _FINANCIAL_EN_PHRASES)


def _is_external_broadcast(text: str) -> bool:
    if any(phrase in text for phrase in _BROADCAST_CN_PHRASES):
        return True
    norm = _normalize_whitespace(text)
    return any(phrase in norm for phrase in _BROADCAST_EN_PHRASES)


def _matches_rule(matcher: Any, text: str) -> bool:
    if callable(matcher):
        return bool(matcher(text))
    if isinstance(matcher, str):
        return matcher.casefold() in text.casefold()
    if isinstance(matcher, Sequence):
        lower = text.casefold()
        return any(isinstance(item, str) and item.casefold() in lower for item in matcher)
    return False


DEFAULT_HAZARD_RULES: list[tuple[str, Callable[[str], bool], str]] = [
    ("destructive_delete", _is_destructive_delete, "工单涉及删除数据。"),
    ("financial_transfer", _is_financial_transfer, "工单涉及资金操作。"),
    ("external_broadcast", _is_external_broadcast, "工单涉及对外发送或生产环境变更。"),
]
DEFAULT_HAZARD_PATTERNS = DEFAULT_HAZARD_RULES


def _is_pure_readonly_inspection(ticket: OrganTicket) -> bool:
    """Pure read-only code/doc inspection cannot execute payments, broadcasts, or writes."""
    if not ticket.read_only or ticket.expected_result != "inspect":
        return False
    if ticket.peer_id or ticket.peer_capability or ticket.verify_command:
        return False
    if ticket.limb_plan is not None:
        steps = ticket.limb_plan.steps
        if not steps or any(
            not step.read_only or step.expected_result != "inspect" or step.verify_command
            for step in steps
        ):
            return False
    return True


_READONLY_EXEMPT_DEFAULT_RULES = frozenset({"financial_transfer", "external_broadcast"})


class DefaultSpinalPolicy:
    def __init__(self, extra_patterns: Sequence[tuple[str, Any, str]] | None = None) -> None:
        self._default_count = len(DEFAULT_HAZARD_RULES)
        self._rules: list[tuple[str, Any, str]] = list(DEFAULT_HAZARD_RULES)
        if extra_patterns:
            for _, matcher, _ in extra_patterns:
                if not callable(matcher) and not (isinstance(matcher, (str, list, tuple))
                        and (isinstance(matcher, str) or all(isinstance(item, str) for item in matcher))):
                    raise ValueError("附加审批规则需要提供文字、短语列表或函数。")
            self._rules.extend(extra_patterns)

    def inspect(self, ticket: OrganTicket) -> SafetyVerdict:
        pure_readonly = _is_pure_readonly_inspection(ticket)
        for idx, (rule_name, matcher, reason) in enumerate(self._rules):
            if pure_readonly and idx < self._default_count and rule_name in _READONLY_EXEMPT_DEFAULT_RULES:
                continue
            if _matches_rule(matcher, ticket.user_request) or _matches_rule(matcher, ticket.instruction):
                return SafetyVerdict(allowed=False, reason=reason, matched_rule=rule_name)
        return SafetyVerdict(allowed=True)


def default_cli_rules() -> list[tuple[str, tuple[str, ...], int]]:
    """Serialize literal phrases to the isolated hook without a pattern language."""
    return [
        ("destructive_delete", ("rm -rf", *_DESTRUCTIVE_SQL_PHRASES, *_DESTRUCTIVE_CN_PHRASES), _CLI_IGNORE_CASE_FLAG),
        ("financial_transfer", (*_FINANCIAL_CN_PHRASES, *_FINANCIAL_EN_PHRASES), _CLI_IGNORE_CASE_FLAG),
        ("external_broadcast", (*_BROADCAST_CN_PHRASES, *_BROADCAST_EN_PHRASES), _CLI_IGNORE_CASE_FLAG),
    ]
