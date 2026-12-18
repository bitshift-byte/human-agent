"""Deterministic selection of reviewed local methods. Never replay old requests or tool arguments."""
from __future__ import annotations

from dataclasses import replace
import re
from typing import Any

from human_agent.contracts import (
    HabitContextItem, OrganTicket, SkillDraftProposal, TaskContextPack, VerifiedFile,
)
from human_agent.core.plasticity import SynapticPlasticity

from .verified import DATE_CARD_RULE, growth_digest

_REPEAT = re.compile(
    r"(?:按|沿用|照|套用|延续|复用|继续用|跟|和)(?:照|着)?(?:上次|上回|之前|原来|原有|原先|以前|前面|刚才|同样|相同|老|旧)"
    r"(?:的)?(?:样式|风格|格式|模板|方式|方法|流程|做法|一样|整理|做|来|写)|照旧|依旧按|还是老样子|same (?:style|format|template)", re.I,
)
_TRANSFER = re.compile(
    r"(?:另一个|其他|其它|别的|跨|新)(?:的)?(?:项目|工程|会话|对话|工作区).{0,16}(?:也这样|也按|迁移|复用|沿用|照做|一样|同样|套用)"
    r"|(?:迁移|复用|沿用|跨用|套用).{0,16}(?:项目|工程|会话|对话|工作区)",
)
_OVERRIDE = re.compile(
    r"(?:拒绝|不允许|不同意|不再|禁止|不想|不用|不使用|不要|别用|禁用|忽略|跳过|取消|去掉|不带|省略|不加|无需|不按|别按|不沿用|不需要|不复用|移除)"
    r".{0,12}(?:标题|首行|第一行|第二行|模板|技能|方法|格式|样式|上次|之前|原来|迁移|复用|learned_)"
    r"|(?:只|仅)(?:要|保留|给|输出|写|提供|留)(?:出)?(?:一行|日期|时间|正文|内容|结果|数字)"
    r"|(?:改用|换用|改成|换成|改为|改写为|换个|换一种|改下|另用|全新|新的).{0,16}(?:标题|格式|样式|模板|json|csv|表格|列表)"
    r"|(?:标题|首行|第一行|第二行|格式|模板|样式).{0,6}(?:改|换|取消|不要|不写|去掉)"
    r"|(?:no|without|omit|skip|ignore) (?:the )?(?:title|heading|template|skill|previous)|date only", re.I,
)
_EXPLICIT_LINE = re.compile(
    r"(首行|第一行|第二行|标题)(?:必须|务必|固定)?(?:写成|写为|写|是|为|用|[：:])\s*[「“]?([^，。！？,;；\n」”]{1,80})"
)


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
    return [(int(place), value) for place, value in re.findall(
        r"第([12])行应逐字写入「([^「」\n]{1,80})」。", draft.skill_markdown,
    )]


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
        if re.search(r"(?:不要|拒绝|不再|不用|不需要|去掉|别再|别|取消|不)(?:继续|再)?(?:使用|沿用|复用|采用|用|写)?\s*[「“]?" + re.escape(value), request):
            return True
        if re.search(r"\d{4}[-年]\d{1,2}[-月]\d{1,2}", value) and value not in request:
            return True
    for key, value in _EXPLICIT_LINE.findall(request):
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
    if _OVERRIDE.search(request):
        return {**match, "decision": "override"}
    if _TRANSFER.search(request):
        return {**match, "decision": "transfer_required",
                "question": "请先在原对话的「技能成长」中授权迁移，再在目标对话导入并确认方法。"}
    if not project_key or not ticket.session_id or not request:
        return match
    named = set(re.findall(r"learned_[a-z0-9_]+", request))
    repeat = bool(_REPEAT.search(request))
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
                key == "第二行" and not re.fullmatch(r"(?:本次|当前)?(?:材料|原文|来源)?(?:中|里)?的?(?:活动)?日期", value.strip())
                for key, value in _EXPLICIT_LINE.findall(request)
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
