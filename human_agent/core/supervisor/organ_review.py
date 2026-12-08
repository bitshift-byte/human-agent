"""Deterministic result-review bounds and safe continuation envelopes."""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace

from human_agent.contracts import (
    BrainReviewAction, HandoffPacket, OrganReportPacket, OrganResult, OrganTicket, TaskContextPack,
    compact_task_feedback, visible_task_text,
)

MAX_FOLLOWUP_ROUNDS = 2
Action = BrainReviewAction
_FINAL_ACTIONS = frozenset({Action.DELIVER, Action.ASK_USER})
_ALL_ACTIONS = frozenset(Action)
_LOG_FENCE = re.compile(r"```[^\n]*\n[\s\S]*?(?:```|$)")
_EPHEMERAL = re.compile(r"\b(?:task_|plan_|approval_)[a-z0-9_-]+\b|\b0x[0-9a-f]+\b", re.I)


def approval_rejected(result: OrganResult) -> bool:
    return result.approval_denied or False in (result.merge_approved, result.baseline_approved)


def _finding(value: str, limit: int) -> str:
    return compact_task_feedback(_LOG_FENCE.sub("", visible_task_text(value)), limit)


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
    fingerprint = failure_fingerprint(result)
    if fingerprint and fingerprint == ticket.previous_failure_fingerprint:
        return _FINAL_ACTIONS, "连续两轮出现同一错误"
    if ticket.followup_round >= min(ticket.max_followup_rounds, MAX_FOLLOWUP_ROUNDS):
        return _FINAL_ACTIONS, "已达到自动续做上限"
    if ticket.limb_plan is not None or ticket.peer_capability is not None:
        return _ALL_ACTIONS - {Action.FOLLOWUP_SAME_ORGAN}, ""
    return _ALL_ACTIONS, ""


def build_report(ticket: OrganTicket, result: OrganResult, name: str, reason: str) -> OrganReportPacket:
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
    return OrganReportPacket(
        user_request=ticket.user_request[:2400],
        current_goal=(ticket.context_pack.topic_goal if ticket.context_pack else "")[:300],
        organ_id=result.organ_id, organ_name=name, followup_round=ticket.followup_round,
        one_line_summary=summary, structured_findings=findings, success=result.success,
        exit_code=result.exit_code, verification_passed=result.verification_passed,
        merge_approved=result.merge_approved, needs_input=result.needs_input,
        changed_files=tuple(path[:240] for path in result.changed_files[:8]),
        artifact_paths=tuple(path[:240] for path in result.artifact_paths[:8]),
        baseline_approved=result.baseline_approved, stop_reason=reason, expected_result=ticket.expected_result,
        followup_instruction=ticket.instruction[:800] if ticket.followup_round else "",
        merge_completed=merged, verification_exit_code=result.verification_exit_code,
    )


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
