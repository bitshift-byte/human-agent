"""Distinguish multistep execution from greetings and ordinary questions."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping

_ACTIONS = re.compile(
    r"检查|读取|核对|比对|对照|审查|分析|验证|审计|调研|生成|整理|修改|修正|修复|测试|实现|"
    r"\b(?:inspect|review|compare|audit|check|verify|read|validate|research|analy[sz]e|"
    r"summari[sz]e|test|implement|fix|update|generate|report)\b", re.I,
)
_STAGES = re.compile(r"先.{2,80}(?:再|然后)|完成后|分[两三二34]步|逐项|验收命令|\b(?:then|afterwards|workflow)\b", re.I)
_SINGLE_QUESTION = re.compile(
    r"^(?:请问|请解释|什么是|何谓|如何理解|为什么|请介绍|介绍一下|帮我解释|"
    r"what\s+(?:is|are|does)|why\s+|explain\b|define\b)", re.I,
)


def has_specialist_gap(
    request: str, organ_energies: Mapping[str, float], vertical_ids: Collection[str],
) -> bool:
    request = request.strip()
    if len(request) < 16 or _SINGLE_QUESTION.match(request):
        return False
    actions = {match.group().casefold() for match in _ACTIONS.finditer(request)}
    if not (len(actions) >= 2 or (actions and _STAGES.search(request))):
        return False
    return all(organ_energies.get(organ_id, 0.0) < 0.45 for organ_id in vertical_ids)
