"""Deterministic result-review bounds and safe continuation envelopes."""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace

from human_agent.contracts import (
    BrainReviewAction, BrainReviewDecision, HandoffPacket, OrganReportPacket, OrganResult, OrganTicket, TaskContextPack,
    compact_task_feedback, has_internal_collaboration_path, sanitize_deliverable_text, visible_task_text,
)

MAX_FOLLOWUP_ROUNDS = 2
Action = BrainReviewAction
_FINAL_ACTIONS = frozenset({Action.DELIVER, Action.ASK_USER})
_ALL_ACTIONS = frozenset(Action)
_LOG_FENCE = re.compile(r"```[^\n]*\n[\s\S]*?(?:```|$)")
_EPHEMERAL = re.compile(r"\b(?:task_|plan_|approval_)[a-z0-9_-]+\b|\b0x[0-9a-f]+\b", re.I)
_WORKFLOW_TERM = re.compile(r"小脑|编排器官|CerebellumOrchestrator|交接备忘|协作备忘|协作看板|交接笔记", re.I)
_TABLE_DIVIDER = re.compile(r"[\s|:-]+")
_LIST_PREFIX = re.compile(r"^(?:[-+*]|\d+[.)])\s+")
_NUMBER = re.compile(r"[+\-−]?\d+(?:[.,]\d+)*(?:[ \t]*[%％])?")
_ADVICE = re.compile(r"建议|推荐|请|应当|应该|需要|\b(?:should|recommend|consider|please)\b", re.I)
_NEGATIVE_ADVICE = re.compile(r"无需|不必|不用|不需要|不建议|不推荐|不要|没有必要|\b(?:no need|should not|not recommended)\b", re.I)


def approval_rejected(result: OrganResult) -> bool:
    return result.approval_denied or False in (result.merge_approved, result.baseline_approved)


def _finding(value: str, limit: int) -> str:
    text = _LOG_FENCE.sub("", visible_task_text(value))
    return compact_task_feedback(sanitize_deliverable_text(text, limit=None), limit)


def _user_facing_terms(text: str, request: str) -> str:
    request = request.casefold()
    return _WORKFLOW_TERM.sub(lambda match: match[0] if match[0].casefold() in request else "任务调度", text)


def failure_fingerprint(result: OrganResult) -> str:
    code = result.verification_exit_code if result.verification_passed is False and result.verification_exit_code is not None else result.exit_code
    if code in (None, 0):
        return ""
    detail = result.verification_message or result.structured_findings or result.one_line_summary
    normalized = _EPHEMERAL.sub("", " ".join(detail.casefold().split()))
    return hashlib.sha256(f"{code}:{normalized[:1200]}".encode()).hexdigest()


def allowed_review_actions(ticket: OrganTicket, result: OrganResult) -> tuple[frozenset[Action], str]:
    if approval_rejected(result):
        return frozenset({Action.DELIVER}), "审批未批准"
    if result.spinal_violation:
        return frozenset({Action.DELIVER}), "安全规则已拦截"
    if result.needs_input:
        return frozenset({Action.ASK_USER}), ""
    if ticket.limb_plan is not None and ticket.limb_plan.document_plan:
        # A generic engineering handoff loses the step's approved file and input scopes.
        return _FINAL_ACTIONS, "文档协作必须保留每一步的材料与交付范围"
    fingerprint = failure_fingerprint(result)
    if fingerprint and fingerprint == ticket.previous_failure_fingerprint:
        return _FINAL_ACTIONS, "连续两轮出现同一错误"
    if ticket.followup_round >= min(ticket.max_followup_rounds, MAX_FOLLOWUP_ROUNDS):
        return _FINAL_ACTIONS, "已达到自动续做上限"
    if ticket.limb_plan is not None or ticket.peer_capability is not None:
        return _ALL_ACTIONS - {Action.FOLLOWUP_SAME_ORGAN}, ""
    return _ALL_ACTIONS, ""


def build_report(
    ticket: OrganTicket, result: OrganResult, name: str, reason: str, *, user_style_hint: str = "",
) -> OrganReportPacket:
    summary = _finding(result.one_line_summary, 240)
    findings = _finding(result.structured_findings, 800)
    if (result.command_summary or ticket.expected_result in {"command", "tests"}) and not result.needs_input:
        summary = result.command_summary or f"执行{'成功' if result.success else '未成功'}，退出码 {result.exit_code}。"
        findings = ""
    elif result.verification_passed is False and not approval_rejected(result) and not result.needs_input:
        summary = "验收未通过。"
    merged = result.success and result.merge_approved is True and not approval_rejected(result)
    if merged:
        # The runner's prose precedes approval and merge. Current state comes from the worktree receipt.
        findings = "人工审批已通过，改动已合并到目标工作区。"
        if result.verification_passed is True:
            findings += f"隔离验收通过，退出码 {result.verification_exit_code if result.verification_exit_code is not None else result.exit_code}。"
    deliverable = ""
    if (
        result.success and not result.needs_input and not approval_rejected(result)
        and not result.spinal_violation and result.verification_passed is not False
        and (not merged or (ticket.limb_plan is not None and result.deliverable_text))
        and not (result.command_summary or ticket.expected_result in {"command", "tests"})
    ):
        raw = result.deliverable_text or (result.one_line_summary if len(result.one_line_summary) > 240 else "")
        deliverable = sanitize_deliverable_text(_user_facing_terms(raw, ticket.user_request))
    # Approval diffs remain available in the UI, outside the specialist's file sandbox.
    artifacts = [path for path in result.artifact_paths
                 if path.rsplit("/", 1)[-1] != f"{result.task_id}_changes.patch"]
    return OrganReportPacket(
        user_request=ticket.user_request[:2400],
        current_goal=(ticket.context_pack.topic_goal if ticket.context_pack else "")[:300],
        organ_id=result.organ_id, organ_name=name, followup_round=ticket.followup_round,
        one_line_summary=summary, structured_findings=findings, success=result.success,
        exit_code=result.exit_code, verification_passed=result.verification_passed,
        merge_approved=result.merge_approved, needs_input=result.needs_input,
        changed_files=tuple(path[:240] for path in result.changed_files[:8]),
        artifact_paths=tuple(path[:240] for path in artifacts[:8]),
        baseline_approved=result.baseline_approved, stop_reason=reason, expected_result=ticket.expected_result,
        followup_instruction=ticket.instruction[:800] if ticket.followup_round else "",
        merge_completed=merged, verification_exit_code=result.verification_exit_code,
        deliverable_text=deliverable, user_style_hint=user_style_hint.strip()[:400],
    )


def ensure_valuable_delivery(reply: str, packet: OrganReportPacket) -> str:
    """Require evidence of report coverage before using a rewritten reply."""
    report = packet.deliverable_text
    if not report:
        return reply
    if packet.merge_completed:
        return f"{packet.structured_findings}\n\n{report}".strip()
    if has_internal_collaboration_path(reply) or _user_facing_terms(reply, packet.user_request) != reply:
        return report
    reply = sanitize_deliverable_text(reply, 4000)
    added_negation = set(_NEGATIVE_ADVICE.findall(reply.casefold())) - set(_NEGATIVE_ADVICE.findall(report.casefold()))
    return reply if not added_negation and _covers_report(reply, report) else report


def _coverage_terms(text: str) -> set[str]:
    words = re.findall(r"[a-z][a-z0-9_]*", text.casefold())
    pairs = re.findall(r"(?=([\u3400-\u9fff]{2}))", text)
    return set(words + pairs)


def _covers_report(reply: str, report: str) -> bool:
    def normalized(text: str) -> str:
        return re.sub(r"[^\w+%.−\-]+", "", text.casefold()).replace("−", "-")

    def numbers_in(text: str) -> set[str]:
        return {
            re.sub(r"[ \t]", "", number).replace("−", "-").replace("％", "%")
            for number in _NUMBER.findall(text)
        }

    def row(line: str) -> tuple[str, ...]:
        return tuple(normalized(cell) for cell in line.strip().strip("|").split("|"))

    if report in reply:
        return True
    terms = _coverage_terms(reply)
    numbers = numbers_in(reply)
    advice_terms = [_coverage_terms(line) for line in re.split(r"[。！？!?\n]+", reply) if _ADVICE.search(line)]
    lines = [
        line for raw in report.splitlines()
        if (line := raw.strip()) and not line.startswith(("#", "```", "~~~"))
        and not _TABLE_DIVIDER.fullmatch(line) and not line.endswith((":", "："))
    ]
    if not lines:
        return bool(reply) and normalized(report) in normalized(reply)
    reply_rows = {row(line) for line in reply.splitlines() if "|" in line}
    compact_reply = normalized(reply)
    for line in lines:
        if "|" in line:
            if row(line) not in reply_rows:
                return False
            continue
        line = _LIST_PREFIX.sub("", line)
        values = numbers_in(line)
        if normalized(line) in compact_reply and not values - numbers:
            continue
        # Keep numeric statements together with their labels, as with a table row.
        if values:
            return False
        expected = _coverage_terms(line)
        if not expected or len(terms & expected) * 3 < len(expected):
            return False
        if advice := _ADVICE.search(line):
            expected_advice = _coverage_terms(line[advice.start():])
            if not any(len(candidate & expected_advice) * 3 >= len(expected_advice) for candidate in advice_terms):
                return False
    return True


def can_fast_deliver(ticket: OrganTicket, result: OrganResult, packet: OrganReportPacket) -> bool:
    """Return True only when deterministic program receipts already suffice for direct delivery."""
    if (
        ticket.goal_step
        or not result.success
        or result.needs_input
        or result.spinal_violation
        or approval_rejected(result)
        or result.verification_passed is False
    ):
        return False
    if ticket.expected_result in {"command", "tests"} and bool(result.command_summary) and not packet.deliverable_text:
        return True
    if packet.merge_completed and result.verification_passed is True and (
        ticket.expected_result == "code_change" or not packet.deliverable_text
    ):
        return True
    if (
        ticket.expected_result == "file"
        and not ticket.limb_plan
        and bool(packet.artifact_paths)
        and result.exit_code == 0
    ):
        return True
    return False


def fast_delivery_decision(packet: OrganReportPacket) -> BrainReviewDecision:
    parts = [part.strip() for part in (packet.structured_findings, packet.deliverable_text) if part and part.strip()]
    reply = "\n\n".join(parts) if parts else packet.one_line_summary.strip()
    return BrainReviewDecision(BrainReviewAction.DELIVER, user_reply=reply[:4000], review_tokens=0)


def continuation_ticket(
    ticket: OrganTicket, result: OrganResult, packet: OrganReportPacket,
    *, task_id: str, target_organ: str, skill_doc_path: str | None, instruction: str, handoff: bool = False,
) -> OrganTicket:
    same = target_organ == ticket.organ_id and not handoff
    # A successfully merged checkout no longer exists. Further edits start at the new main revision.
    worktree = (result.worktree or ticket.worktree) if same and not (result.success and result.merge_approved) else None
    summary = packet.one_line_summary
    if packet.artifact_paths:
        summary += "。产物 " + "、".join(packet.artifact_paths[:3])
    previous = _finding(f"{summary}。补查要求 {instruction[:240]}", 450)
    context_pack = ticket.context_pack or TaskContextPack(user_request=ticket.user_request)
    context_pack = replace(
        context_pack, recent_context=previous,
        recent_artifacts=list(dict.fromkeys([*packet.artifact_paths, *context_pack.recent_artifacts]))[:5],
    )
    handoff = [] if same else [HandoffPacket(
        f"round_{ticket.followup_round}", ticket.organ_id, None, None, packet.one_line_summary,
        list(packet.changed_files), list(packet.artifact_paths), packet.verification_passed,
    )]
    return replace(
        ticket, task_id=task_id, organ_id=target_organ, skill_doc_path=skill_doc_path,
        instruction=instruction, previous_attempt_summary=previous, context_pack=context_pack,
        root_task_id=ticket.root_task_id or ticket.task_id, followup_round=ticket.followup_round + 1,
        max_followup_rounds=min(ticket.max_followup_rounds, MAX_FOLLOWUP_ROUNDS),
        cli_session_id=result.cli_session_id if same else None, worktree=worktree,
        worktree_key=(ticket.worktree_key or (worktree.worktree_id if worktree else ticket.task_id)) if same else None,
        worktree_base_ref=ticket.worktree_base_ref if worktree else None, worktree_branch=None,
        handoff_packets=handoff, limb_plan=None, peer_capability=None, peer_id=None,
        previous_failure_fingerprint=failure_fingerprint(result),
    )
