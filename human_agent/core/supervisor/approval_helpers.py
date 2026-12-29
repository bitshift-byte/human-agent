"""Approval metadata, spinal hold payloads, and task cancellation helpers for SupervisorBrain."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from human_agent.contracts import (
    ActiveTaskItem, OrganTicket, SpecialistProposal, bind_trace, current_trace, new_span_id, new_trace_id,
)
from human_agent.ports import OrganPlugin

SESSION_GRANTABLE_RULES = frozenset({
    "tool_shell", "shell_command", "workspace_write", "network_fetch", "package_install",
})


@dataclass(slots=True)
class ToolApproval:
    parent_task_id: str
    action: str
    decision: asyncio.Future[bool]
    rule: str
    attempt_id: str


@dataclass(slots=True)
class SpawnApproval:
    proposal: SpecialistProposal
    ticket: OrganTicket
    fallback: OrganPlugin | None
    existing: ActiveTaskItem | None = None


@dataclass(slots=True)
class DeferredOrganNotice:
    message: str
    scope: dict[str, Any]
    topic_id: str | None
    credit: tuple[str, str] | None


def stamp_ticket_trace(ticket: OrganTicket, *, new_span: bool = False) -> OrganTicket:
    """Attach active trace/parent span to a ticket and optionally allocate a child span ID."""
    from dataclasses import replace

    ctx = current_trace()
    trace_id = ticket.trace_id or (ctx.trace_id if ctx and ctx.trace_id else "")
    parent_span_id = ticket.parent_span_id or (
        ctx.span_id if ctx and ctx.trace_id == trace_id else ""
    )
    if not trace_id and new_span:
        trace_id = new_trace_id()
    span_id = new_span_id() if (new_span and trace_id) else ticket.span_id
    plan = ticket.limb_plan
    if plan is not None and trace_id and not plan.trace_id:
        plan = replace(plan, trace_id=trace_id, parent_span_id=span_id or parent_span_id)
    elif plan is not None and new_span and span_id and plan.trace_id == trace_id:
        plan = replace(plan, parent_span_id=span_id)
    if (
        trace_id == ticket.trace_id
        and parent_span_id == ticket.parent_span_id
        and span_id == ticket.span_id
        and plan is ticket.limb_plan
    ):
        return ticket
    return replace(ticket, trace_id=trace_id, parent_span_id=parent_span_id, span_id=span_id, limb_plan=plan)


def ticket_trace_context(ticket: OrganTicket):
    """Restore a ticket's span context inside isolated background execution."""
    from contextlib import nullcontext

    if not ticket.trace_id:
        return nullcontext()
    return bind_trace(ticket.trace_id, ticket.span_id, ticket.parent_span_id)


def approval_metadata(matched_rule: str, reason: str, instruction: str) -> dict[str, Any]:
    if matched_rule == "merge_worktree_changes" or "合并到工单的目标分支" in reason:
        kind = "merge"
    elif matched_rule == "init_git_baseline" or "建立初始基线提交" in reason:
        kind = "git_baseline"
    elif matched_rule == "peer_consultation" or "共享空间里的同伴" in reason:
        kind = "peer"
    elif matched_rule == "mcp_external_action":
        kind = "mcp"
    elif matched_rule in SESSION_GRANTABLE_RULES or "命令" in reason or "shell" in matched_rule:
        kind = "command"
    else:
        kind = "generic"
    return {
        "approval_kind": kind,
        "allow_session_grant": matched_rule in SESSION_GRANTABLE_RULES,
    }


def build_spinal_hold_payload(
    *,
    task_id: str,
    organ_id: str,
    organ_name: str,
    user_request: str,
    instruction: str,
    reason: str,
    matched_rule: str,
    scope: dict[str, str],
    parent_task_id: str | None = None,
) -> dict[str, Any]:
    return {
        "task_id": task_id,
        **({"parent_task_id": parent_task_id} if parent_task_id else {}),
        "organ_id": organ_id,
        "organ_name": organ_name,
        "user_request": user_request,
        "instruction": instruction,
        "reason": reason,
        "matched_rule": matched_rule,
        **approval_metadata(matched_rule, reason, instruction),
        **scope,
    }


def mark_task_cancelled(task: ActiveTaskItem) -> None:
    task.status = "cancelled"
    task.one_line_status = "已由用户停止"
    task.activity.append("已由用户停止")
    del task.activity[:-24]
    for feed_item in task.feed:
        if feed_item.get("status") == "running":
            feed_item["status"] = "error"
    for step in task.step_details:
        if step.get("status") in {"pending", "running"}:
            step["status"] = "interrupted"
