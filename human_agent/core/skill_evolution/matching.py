"""Deterministic selection of reviewed local methods. Never replay old requests or tool arguments."""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from human_agent.contracts import (
    HabitContextItem, OrganTicket, SkillDraftProposal, TaskContextPack, VerifiedFile,
)
from human_agent.core.plasticity import SynapticPlasticity

from .verified import DATE_CARD_RULE, growth_digest

_REPEAT_DIRECT = ("照旧", "依旧按", "还是老样子", "same style", "same format", "same template")
_REPEAT_VERBS = ("继续用", "沿用", "套用", "延续", "复用", "按", "照", "跟", "和")
_REPEAT_REFS = ("上次", "上回", "之前", "原来", "原有", "原先", "以前", "前面", "刚才", "同样", "相同", "老", "旧")
_REPEAT_OBJECTS = ("样式", "风格", "格式", "模板", "方式", "方法", "流程", "做法", "一样", "整理", "做", "来", "写")

_TRANSFER_QUALIFIERS = ("另一个", "其他", "其它", "别的", "跨", "新")
_TRANSFER_SCOPES = ("项目", "工程", "会话", "对话", "工作区")
_TRANSFER_ACTIONS = ("也这样", "也按", "迁移", "复用", "沿用", "照做", "一样", "同样", "套用")
_TRANSFER_DIRECT_VERBS = ("迁移", "复用", "沿用", "跨用", "套用")

_OVERRIDE_NEG_VERBS = (
    "不允许", "不同意", "不使用", "不沿用", "不需要", "不复用",
    "拒绝", "不再", "禁止", "不想", "不用", "不要", "别用", "禁用", "忽略", "跳过",
    "取消", "去掉", "不带", "省略", "不加", "无需", "不按", "别按", "移除",
)
_OVERRIDE_NEG_TARGETS = (
    "第一行", "第二行", "标题", "首行", "模板", "技能", "方法", "格式", "样式",
    "上次", "之前", "原来", "迁移", "复用", "learned_",
)
_OVERRIDE_ONLY_VERBS = ("保留", "输出", "提供", "要", "给", "写", "留")
_OVERRIDE_ONLY_TARGETS = ("一行", "日期", "时间", "正文", "内容", "结果", "数字")
_OVERRIDE_SWITCH_VERBS = (
    "改写为", "换一种", "改用", "换用", "改成", "换成", "改为", "换个", "改下", "另用", "全新", "新的",
)
_OVERRIDE_SWITCH_TARGETS = ("标题", "格式", "样式", "模板", "json", "csv", "表格", "列表")
_OVERRIDE_FIELD_NOUNS = ("第一行", "第二行", "标题", "首行", "格式", "模板", "样式")
_OVERRIDE_FIELD_VERBS = ("取消", "不要", "不写", "去掉", "改", "换")
_OVERRIDE_EN_VERBS = ("no ", "without ", "omit ", "skip ", "ignore ")
_OVERRIDE_EN_TARGETS = ("title", "heading", "template", "skill", "previous")

_LINE_LABELS = ("第一行", "第二行", "首行", "标题")
_LINE_MODS = ("必须", "务必", "固定")
_LINE_CONNS = ("写成", "写为", "写", "是", "为", "用", "：", ":")
_LINE_STOPS = frozenset("，。！？,;；\n」”")
_CONFLICT_NEG_PREFIXES = ("不需要", "不要", "拒绝", "不再", "不用", "去掉", "别再", "取消", "别", "不")
_CONFLICT_VERBS = ("使用", "沿用", "复用", "采用", "用", "写")
_CONFLICT_ADV = ("继续", "再")


def _has_within(line: str, triggers: tuple[str, ...], targets: tuple[str, ...], max_gap: int) -> bool:
    for trig in triggers:
        pos = 0
        tlen = len(trig)
        while True:
            idx = line.find(trig, pos)
            if idx == -1:
                break
            after = idx + tlen
            for target in targets:
                t_idx = line.find(target, after, after + max_gap + len(target))
                if t_idx != -1 and t_idx - after <= max_gap:
                    return True
            pos = idx + 1
    return False


def _has_repeat_intent(text: str) -> bool:
    low = text.casefold()
    if any(cue in low for cue in _REPEAT_DIRECT):
        return True
    for verb in _REPEAT_VERBS:
        pos = 0
        vlen = len(verb)
        while True:
            idx = text.find(verb, pos)
            if idx == -1:
                break
            rest = text[idx + vlen :]
            if rest.startswith(("照", "着")):
                rest = rest[1:]
            for ref in _REPEAT_REFS:
                if rest.startswith(ref):
                    tail = rest[len(ref) :]
                    if tail.startswith("的"):
                        tail = tail[1:]
                    if any(tail.startswith(obj) for obj in _REPEAT_OBJECTS):
                        return True
            pos = idx + 1
    return False


def _has_transfer_intent(text: str) -> bool:
    for line in text.splitlines():
        for qual in _TRANSFER_QUALIFIERS:
            pos = 0
            qlen = len(qual)
            while True:
                idx = line.find(qual, pos)
                if idx == -1:
                    break
                after_q = idx + qlen
                if after_q < len(line) and line[after_q] == "的":
                    after_q += 1
                for scope in _TRANSFER_SCOPES:
                    if line.startswith(scope, after_q):
                        after_s = after_q + len(scope)
                        for act in _TRANSFER_ACTIONS:
                            a_idx = line.find(act, after_s, after_s + 16 + len(act))
                            if a_idx != -1 and a_idx - after_s <= 16:
                                return True
                pos = idx + 1
        if _has_within(line, _TRANSFER_DIRECT_VERBS, _TRANSFER_SCOPES, 16):
            return True
    return False


def _has_override_intent(text: str) -> bool:
    low = text.casefold()
    if "date only" in low:
        return True
    for verb in _OVERRIDE_EN_VERBS:
        pos = 0
        while True:
            idx = low.find(verb, pos)
            if idx == -1:
                break
            rest = low[idx + len(verb) :]
            if rest.startswith("the "):
                rest = rest[4:]
            if any(rest.startswith(t) for t in _OVERRIDE_EN_TARGETS):
                return True
            pos = idx + 1
    for line in low.splitlines():
        if _has_within(line, _OVERRIDE_NEG_VERBS, _OVERRIDE_NEG_TARGETS, 12):
            return True
        if _has_within(line, _OVERRIDE_SWITCH_VERBS, _OVERRIDE_SWITCH_TARGETS, 16):
            return True
        if _has_within(line, _OVERRIDE_FIELD_NOUNS, _OVERRIDE_FIELD_VERBS, 6):
            return True
        for only in ("只", "仅"):
            pos = 0
            while True:
                idx = line.find(only, pos)
                if idx == -1:
                    break
                rest = line[idx + 1 :]
                for verb in _OVERRIDE_ONLY_VERBS:
                    if rest.startswith(verb):
                        tail = rest[len(verb) :]
                        if tail.startswith("出"):
                            tail = tail[1:]
                        if any(tail.startswith(tgt) for tgt in _OVERRIDE_ONLY_TARGETS):
                            return True
                pos = idx + 1
    return False


def _extract_explicit_lines(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    n = len(text)
    i = 0
    while i < n:
        matched_label = ""
        for label in _LINE_LABELS:
            if text.startswith(label, i):
                matched_label = label
                break
        if not matched_label:
            i += 1
            continue
        k = i + len(matched_label)
        for mod in _LINE_MODS:
            if text.startswith(mod, k):
                k += len(mod)
                break
        conn = ""
        for candidate in _LINE_CONNS:
            if text.startswith(candidate, k):
                conn = candidate
                break
        if not conn:
            i += 1
            continue
        k += len(conn)
        while k < n and text[k].isspace():
            k += 1
        if k < n and text[k] in "「“":
            k += 1
        end = k
        limit = min(n, k + 80)
        while end < limit and text[end] not in _LINE_STOPS:
            end += 1
        if end > k:
            found.append((matched_label, text[k:end]))
            i = end
        else:
            i += 1
    return found


def _contains_date_literal(text: str) -> bool:
    n = len(text)
    for i in range(n - 7):
        if not all("0" <= ch <= "9" for ch in text[i : i + 4]):
            continue
        if text[i + 4] not in "-年":
            continue
        j = i + 5
        m_digits = 0
        while j < n and m_digits < 2 and "0" <= text[j] <= "9":
            j += 1
            m_digits += 1
        if m_digits == 0 or j >= n or text[j] not in "-月":
            continue
        j += 1
        d_digits = 0
        while j < n and d_digits < 2 and "0" <= text[j] <= "9":
            j += 1
            d_digits += 1
        if d_digits >= 1:
            return True
    return False


def _value_negated_in_request(value: str, request: str) -> bool:
    if not value:
        return False
    pos = 0
    while True:
        idx = request.find(value, pos)
        if idx == -1:
            return False
        prefix = request[:idx]
        if prefix.endswith(("「", "“")):
            prefix = prefix[:-1]
        prefix = prefix.rstrip()
        for verb in _CONFLICT_VERBS:
            if prefix.endswith(verb):
                prefix = prefix[: -len(verb)]
                break
        for adv in _CONFLICT_ADV:
            if prefix.endswith(adv):
                prefix = prefix[: -len(adv)]
                break
        if any(prefix.endswith(neg) for neg in _CONFLICT_NEG_PREFIXES):
            return True
        pos = idx + 1


def _extract_learned_ids(text: str) -> set[str]:
    found: set[str] = set()
    prefix = "learned_"
    plen = len(prefix)
    n = len(text)
    pos = 0
    while True:
        idx = text.find(prefix, pos)
        if idx == -1:
            break
        end = idx + plen
        while end < n and (
            ("a" <= text[end] <= "z") or ("0" <= text[end] <= "9") or text[end] == "_"
        ):
            end += 1
        if end > idx + plen:
            found.add(text[idx:end])
        pos = end
    return found


def _is_current_date_placeholder(value: str) -> bool:
    s = value.strip()
    for p in ("本次", "当前"):
        if s.startswith(p):
            s = s[len(p) :]
            break
    for p in ("材料", "原文", "来源"):
        if s.startswith(p):
            s = s[len(p) :]
            break
    if s.startswith(("中", "里")):
        s = s[1:]
    if s.startswith("的"):
        s = s[1:]
    if s.startswith("活动"):
        s = s[2:]
    return s == "日期"


def permitted_skill(ticket: OrganTicket, skill_id: str) -> bool:
    if (not ticket.session_id or ticket.proactive or ticket.peer_id or ticket.peer_capability
            or ticket.limb_plan or ticket.plan_id or ticket.read_only
            or ticket.restricted_tools is not None and "skill_load" not in ticket.restricted_tools):
        return False
    config = ticket.organ_config
    if not config:
        return True
    return ((config.skills.mode == "inherit_all"
             or config.skills.mode == "scoped" and skill_id in config.skills.allowed_skills)
            and "skill_load" not in config.execution.disallowed_tools
            and "skill_load" not in config.execution.extra_approval_tools)


def method_fields(draft: SkillDraftProposal) -> list[tuple[int, str]]:
    text = draft.skill_markdown
    found: list[tuple[int, str]] = []
    pos = 0
    marker_tail = "行应逐字写入「"
    n = len(text)
    while pos < n:
        idx = text.find("第", pos)
        if idx == -1 or idx + 2 + len(marker_tail) > n:
            break
        place_ch = text[idx + 1]
        if place_ch in ("1", "2") and text.startswith(marker_tail, idx + 2):
            val_start = idx + 2 + len(marker_tail)
            val_end = text.find("」。", val_start)
            if val_end != -1:
                value = text[val_start:val_end]
                if 1 <= len(value) <= 80 and "\n" not in value and "「" not in value and "」" not in value:
                    found.append((int(place_ch), value))
                    pos = val_end + 2
                    continue
        pos = idx + 1
    return found


def template_ticket(ticket: OrganTicket, fields: list[tuple[int, str]]) -> OrganTicket:
    """Ephemeral checks for approved lines. Never persist them as user preferences."""
    policy = [
        HabitContextItem("模板", f"{'第一行' if position == 1 else '第二行'}必须是「{value}」",
                         habit_id=f"template-line-{position}")
        for position, value in fields
    ]
    return replace(ticket, context_pack=TaskContextPack(applied_habits=policy))


def _conflict(ticket: OrganTicket, request: str, fields: list[tuple[int, str]]) -> bool:
    lines = dict(fields)
    spec = ticket.requirements
    count = spec.get("line_count", 0)
    if (spec.get("kind", "file") not in {"file", "card", "document"}
            or spec.get("date_line") in lines or count and max(lines) > count
            or spec.get("title") and 1 in lines and spec["title"] != lines[1]):
        return True
    for _, value in fields:
        if _value_negated_in_request(value, request):
            return True
        if _contains_date_literal(value) and value not in request:
            return True
    for key, value in _extract_explicit_lines(request):
        position = 2 if key == "第二行" else 1
        if position in lines and lines[position] != value.strip():
            return True
    check = VerifiedFile("", "", (lines.get(1, ""), lines.get(2, "")))
    return SynapticPlasticity.template_violated(ticket, check)


def match_skill(ticket: OrganTicket, drafts: list[SkillDraftProposal], project_key: str) -> dict[str, Any]:
    """Accept only an explicit choice, concrete matching policy, or a request to reuse a format."""
    match: dict[str, Any] = {
        "decision": "no_match", "candidates": [], "selected": "", "digest": "",
        "question": "", "loaded": [], "verdict": "unknown",
    }
    request = (ticket.user_request or ticket.instruction).strip()
    if _has_override_intent(request):
        return {**match, "decision": "override"}
    if _has_transfer_intent(request):
        return {**match, "decision": "transfer_required",
                "question": "请先在原对话的「技能成长」中授权迁移，再在目标对话导入并确认方法。"}
    if not project_key or not ticket.session_id or not request:
        return match
    named = _extract_learned_ids(request)
    repeat = _has_repeat_intent(request)
    scored = []
    for draft in drafts:
        if (draft.status != "approved" or draft.project_key != project_key or draft.session_id != ticket.session_id
                or draft.verification_status != "fixture_passed" or not draft.verification_receipt
                or not draft.content_digest or growth_digest(draft) != draft.content_digest):
            continue
        if named and draft.skill_id not in named:
            continue
        if not permitted_skill(ticket, draft.skill_id):
            match["decision"] = "forbidden"
            continue
        fields = method_fields(draft)
        score = 4 if draft.skill_id in named or draft.name in request else 0
        if fields:
            if ticket.expected_result != "file" or ticket.verify_command:
                continue
            card = DATE_CARD_RULE in draft.skill_markdown
            different_line = card and any(
                key == "第二行" and not _is_current_date_placeholder(value)
                for key, value in _extract_explicit_lines(request)
            )
            # A confirmed method in the target session outranks an unrelated project-wide habit.
            # Still compare every explicit field and frozen check against the current request.
            local = replace(ticket, context_pack=None) if draft.transfer_source and repeat else ticket
            if (different_line or _conflict(local, request, fields)
                    or card and (ticket.requirements.get("line_count") not in (None, 0, 2)
                                 or ticket.requirements.get("date_line") not in (None, 0, 2))):
                match["decision"] = "override"
                continue
            lines = dict(fields)
            check = VerifiedFile("", "", (lines.get(1, ""), lines.get(2, "")))
            if any(len(value) >= 2 and value in request for _, value in fields):
                score = max(score, 3)
            elif SynapticPlasticity.matches_template(ticket, check):
                score = max(score, 2)
        elif (draft.name, ticket.expected_result) not in {("核对测试结果", "tests"), ("核对执行结果", "command")}:
            continue
        if repeat or score:
            shape = (*fields, (2, "本次材料的日期")) if DATE_CARD_RULE in draft.skill_markdown else tuple(fields)
            scored.append((max(1, score), draft, shape))
    if not scored:
        return match
    scored.sort(key=lambda pair: (-pair[0], pair[1].skill_id))
    match["candidates"] = [d.skill_id for _, d, _ in scored]
    top, selected, _ = scored[0]
    formats = {fields for score, _, fields in scored if score == top}
    if len(formats) > 1:
        options = ["、".join(f"第{p}行写「{v[:32]}」" for p, v in fields) for fields in sorted(formats)[:3]]
        return {**match, "decision": "ambiguous", "question": "这次要用哪种格式？" + "，还是".join(options) + "？"}
    return {**match, "decision": "selected", "selected": selected.skill_id, "digest": selected.content_digest}
