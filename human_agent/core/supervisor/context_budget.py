"""Unified token budget arbitration across multi-channel supervisor context sections."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from human_agent.contracts import estimate_text_tokens


@dataclass(frozen=True, slots=True)
class ContextSection:
    """One labeled context block competing for prompt history budget."""

    name: str
    priority: int
    content: str
    required: bool = False
    items: tuple[str, ...] | list[str] | None = None
    header: str = ""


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
            if sec.items and remaining >= 40:
                header_text = sec.header.rstrip()
                kept_items: list[str] = []
                used_sec = (estimate_text_tokens(header_text) + 4) if header_text else 4
                for item in sec.items:
                    item_tok = estimate_text_tokens(item) + 1
                    if used_sec + item_tok > remaining:
                        break
                    kept_items.append(item)
                    used_sec += item_tok
                if kept_items:
                    omitted_count = len(sec.items) - len(kept_items)
                    parts = ([header_text] if header_text else []) + kept_items
                    if omitted_count > 0:
                        tail_note = f"（其余 {omitted_count} 项已按预算省略）"
                        note_tok = estimate_text_tokens(tail_note) + 1
                        if used_sec + note_tok <= remaining:
                            parts.append(tail_note)
                            used_sec += note_tok
                    trimmed = ContextSection(
                        name=sec.name,
                        priority=sec.priority,
                        content="\n".join(parts),
                        required=sec.required,
                        items=tuple(kept_items),
                        header=sec.header,
                    )
                    admitted[idx] = trimmed
                    truncated.append(sec.name)
                    used += used_sec
                    continue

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


def _fold_text_to_budget(text: str, target_tokens: int, *, notice: str) -> str:
    if target_tokens <= 20:
        return notice
    chars = max(80, int(target_tokens * 2.0))
    head_len = max(40, int(chars * 0.6))
    tail_len = max(24, chars - head_len)
    if len(text) <= head_len + tail_len + len(notice):
        return text
    return f"{text[:head_len].rstrip()}\n{notice}\n{text[-tail_len:].lstrip()}"


def enforce_total_window_budget(
    messages: list[dict[str, str]],
    *,
    model_window: int,
    output_reserve: int,
    tools_tokens: int = 0,
) -> tuple[list[dict[str, str]], dict[str, Any]]:
    """Final safety gate ensuring system + tools + history + tail fits within model_window - output_reserve."""
    max_input = max(800, int(model_window) - max(0, int(output_reserve)))

    def _measure(msgs: list[dict[str, str]]) -> int:
        return sum(estimate_text_tokens(str(m.get("content", ""))) + 6 for m in msgs) + max(0, int(tools_tokens))

    total = _measure(messages)
    if total <= max_input or len(messages) < 2:
        return messages, {
            "total_tokens": total,
            "max_input": max_input,
            "degraded": False,
            "dropped_history_turns": 0,
            "truncated_current": False,
        }

    working = [dict(m) for m in messages]
    dropped_history = 0
    truncated_current = False

    # Step 1: Fold verbose middle history messages (> 300 tokens)
    for idx in range(1, len(working) - 1):
        content = str(working[idx].get("content", ""))
        tok = estimate_text_tokens(content)
        if tok > 300:
            omitted = max(1, tok - 180)
            working[idx]["content"] = _fold_text_to_budget(
                content, 180, notice=f"... [已按总窗口上限折叠约 {omitted} tokens] ...",
            )
    total = _measure(working)

    # Step 2: Drop oldest middle history messages (in pairs when possible)
    while total > max_input and len(working) > 2:
        if len(working) >= 4 and working[1].get("role") == "user" and working[2].get("role") == "assistant":
            del working[1:3]
            dropped_history += 2
        else:
            del working[1]
            dropped_history += 1
        total = _measure(working)

    # Step 3: If still exceeding max_input, truncate the middle of the final user message
    if total > max_input and working:
        last_content = str(working[-1].get("content", ""))
        last_tok = estimate_text_tokens(last_content)
        allowed_last = max(120, last_tok - (total - max_input) - 32)
        omitted = max(1, last_tok - allowed_last)
        working[-1]["content"] = _fold_text_to_budget(
            last_content,
            allowed_last,
            notice=f"... [已按模型窗口上限截断约 {omitted} tokens，请提供更具体片段或文件路径] ...",
        )
        truncated_current = True
        total = _measure(working)

    return working, {
        "total_tokens": total,
        "max_input": max_input,
        "degraded": True,
        "dropped_history_turns": dropped_history,
        "truncated_current": truncated_current,
    }
