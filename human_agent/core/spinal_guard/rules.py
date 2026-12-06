"""Hard-coded spinal reflex rules — deterministic safety interception without LLM guesswork."""

from __future__ import annotations

import re

from human_agent.contracts import OrganTicket, SafetyVerdict

DEFAULT_HAZARD_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "destructive_delete",
        re.compile(r"(rm\s+-rf|drop\s+table|truncate\s+table|删库|删除数据|清空数据库|删除线上)", re.IGNORECASE),
        "工单涉及删除数据。",
    ),
    (
        "financial_transfer",
        re.compile(r"(转账|打款|付款|扣款|支付资金|transfer\s+funds)", re.IGNORECASE),
        "工单涉及资金操作。",
    ),
    (
        "external_broadcast",
        re.compile(r"(群发外部邮件|对外群发|发送给客户|修改线上生产|deploy\s+prod|覆盖线上)", re.IGNORECASE),
        "工单涉及对外发送或生产环境变更。",
    ),
]


class DefaultSpinalPolicy:
    def __init__(self, extra_patterns: list[tuple[str, re.Pattern[str], str]] | None = None) -> None:
        self._patterns = list(DEFAULT_HAZARD_PATTERNS)
        if extra_patterns:
            self._patterns.extend(extra_patterns)

    def inspect(self, ticket: OrganTicket) -> SafetyVerdict:
        for rule_name, pattern, reason in self._patterns:
            if pattern.search(ticket.user_request) or pattern.search(ticket.instruction):
                return SafetyVerdict(allowed=False, reason=reason, matched_rule=rule_name)
        return SafetyVerdict(allowed=True)


def default_cli_rules() -> list[tuple[str, str, int]]:
    return [(name, pattern.pattern, int(pattern.flags)) for name, pattern, _ in DEFAULT_HAZARD_PATTERNS]
