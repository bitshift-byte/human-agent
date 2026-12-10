"""Approval metadata, spinal hold payloads, and task cancellation helpers for SupervisorBrain."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from human_agent.contracts import ActiveTaskItem, OrganTicket, SpecialistProposal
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
