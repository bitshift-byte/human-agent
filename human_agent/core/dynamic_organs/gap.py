"""Distinguish multistep execution from greetings and ordinary questions."""

from __future__ import annotations

from collections.abc import Collection, Mapping

_CN_ACTIONS = (
    "检查", "读取", "核对", "比对", "对照", "审查", "分析", "验证", "审计",
    "调研", "生成", "整理", "修改", "修正", "修复", "测试", "实现",
)
_EN_ACTIONS = frozenset({
    "inspect", "review", "compare", "audit", "check", "verify", "read", "validate",
    "research", "analyze", "analyse", "summarize", "summarise", "test", "implement",
    "fix", "update", "generate", "report",
})
_CN_STAGE_MARKERS = ("完成后", "分两步", "分三步", "分二步", "分3步", "分4步", "逐项", "验收命令")
_EN_STAGE_WORDS = frozenset({"then", "afterwards", "workflow"})
_CN_QUESTION_PREFIXES = (
    "请问", "请解释", "什么是", "何谓", "如何理解", "为什么", "请介绍", "介绍一下", "帮我解释",
)


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _extract_ascii_words(text: str) -> set[str]:
    words: set[str] = set()
    start = -1
    for i, ch in enumerate(text):
        if _is_word_char(ch):
            if start == -1:
                start = i
        else:
            if start != -1:
                token = text[start:i]
                if token.isascii():
                    words.add(token.casefold())
                start = -1
    if start != -1:
        token = text[start:]
        if token.isascii():
            words.add(token.casefold())
    return words


def _is_single_question(request: str) -> bool:
    if request.startswith(_CN_QUESTION_PREFIXES):
        return True
    lower = request.casefold()
    if lower.startswith("what"):
        rest = lower[4:]
        stripped = rest.lstrip()
        if len(stripped) < len(rest) and stripped.startswith(("is", "are", "does")):
            return True
    if lower.startswith("why") and len(lower) > 3 and lower[3].isspace():
        return True
    for word in ("explain", "define"):
        if lower.startswith(word) and (len(lower) == len(word) or not _is_word_char(lower[len(word)])):
            return True
    return False


def _has_stage_cue(request: str, words: set[str]) -> bool:
    if any(marker in request for marker in _CN_STAGE_MARKERS):
        return True
    if words & _EN_STAGE_WORDS:
        return True
    start = 0
    while True:
        idx = request.find("先", start)
        if idx == -1:
            return False
        after = idx + 1
        nl = request.find("\n", after)
        line_end = len(request) if nl == -1 else nl
        window_end = min(line_end, after + 80 + 2)
        segment = request[after:window_end]
        for cue in ("再", "然后"):
            pos = segment.find(cue, 2)
            if 2 <= pos <= 80:
                return True
        start = after


def has_specialist_gap(
    request: str, organ_energies: Mapping[str, float], vertical_ids: Collection[str],
) -> bool:
    request = request.strip()
    if len(request) < 16 or _is_single_question(request):
        return False
    words = _extract_ascii_words(request)
    actions = {cue for cue in _CN_ACTIONS if cue in request} | (words & _EN_ACTIONS)
    if not (len(actions) >= 2 or (actions and _has_stage_cue(request, words))):
        return False
    return all(organ_energies.get(organ_id, 0.0) < 0.45 for organ_id in vertical_ids)
