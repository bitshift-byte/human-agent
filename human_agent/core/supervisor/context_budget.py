"""Unified token budget arbitration across multi-channel supervisor context sections."""

from __future__ import annotations

from dataclasses import dataclass

from human_agent.contracts import estimate_text_tokens


@dataclass(frozen=True, slots=True)
class ContextSection:
    """One labeled context block competing for prompt history budget."""

    name: str
    priority: int
    content: str
    required: bool = False


@dataclass(slots=True)
class ContextBudgetResult:
    """Outcome of arbitraging multi-channel context sections."""

    sections: list[ContextSection]
    used_tokens: int
    max_tokens: int
    included_names: list[str]
    dropped_names: list[str]
    truncated_names: list[str]


class ContextBudgetArbiter:
    """Admits context sections by priority under a fixed token ceiling while preserving display order."""

    def __init__(self, max_tokens: int = 4800) -> None:
        self._max_tokens = max(0, int(max_tokens))

    def arbitrate(self, sections: list[ContextSection]) -> ContextBudgetResult:
        non_empty = [(idx, sec) for idx, sec in enumerate(sections) if sec.content.strip()]
        ordered = sorted(
            non_empty,
            key=lambda pair: (not pair[1].required, -pair[1].priority, pair[0]),
        )

        admitted: dict[int, ContextSection] = {}
        included: list[str] = []
        dropped: list[str] = []
        truncated: list[str] = []
        used = 0

        for idx, sec in ordered:
            cost = estimate_text_tokens(sec.content) + 4
            if sec.required or used + cost <= self._max_tokens:
                admitted[idx] = sec
                included.append(sec.name)
                used += cost
                continue

            remaining = self._max_tokens - used
            lines = sec.content.splitlines()
            if remaining >= 80 and len(lines) > 1:
                kept = [lines[0]]
                kept_tokens = estimate_text_tokens(lines[0]) + 4
                for line in lines[1:]:
                    line_tok = estimate_text_tokens(line) + 1
                    if kept_tokens + line_tok > remaining:
                        break
                    kept.append(line)
                    kept_tokens += line_tok
                if len(kept) > 1:
                    trimmed = ContextSection(
                        name=sec.name,
                        priority=sec.priority,
                        content="\n".join(kept),
                        required=sec.required,
                    )
                    admitted[idx] = trimmed
                    truncated.append(sec.name)
                    used += kept_tokens
                    continue

            dropped.append(sec.name)

        final_sections = [admitted[idx] for idx in sorted(admitted)]
        return ContextBudgetResult(
            sections=final_sections,
            used_tokens=used,
            max_tokens=self._max_tokens,
            included_names=included,
            dropped_names=dropped,
            truncated_names=truncated,
        )
