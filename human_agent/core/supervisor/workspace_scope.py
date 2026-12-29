"""Session-scoped path authorization and ExecutionScope preparation for SupervisorBrain."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from human_agent.contracts import (
    EventKind,
    ExecutionScope,
    NeuralEvent,
    OrganTicket,
    SignalLamp,
    utc_now_iso,
)
from human_agent.ports import OrganPlugin, ScopeResolution

from .approval_helpers import build_spinal_hold_payload, stamp_ticket_trace
from .state import ApprovalPolicyState

if TYPE_CHECKING:
    from .brain_loop import SupervisorBrain


def has_session_path_grant(policy_state: ApprovalPolicyState, session_id: str | None, approval_key: str) -> bool:
    if not session_id or not approval_key:
        return False
    grants = policy_state.session_path_grants.get(session_id, set())
    if approval_key in grants:
        return True
    if approval_key.startswith("ro:"):
        return ("rw:" + approval_key[3:]) in grants
    return False


def grant_session_path(
    policy_state: ApprovalPolicyState,
    session_id: str | None,
    approval_key: str,
    scope: ExecutionScope,
) -> None:
    if not session_id:
        return
    if approval_key:
        policy_state.session_path_grants.setdefault(session_id, set()).add(approval_key)
    if scope.is_external_workspace or scope.mounts:
        policy_state.session_last_external_scope[session_id] = scope


def session_workspace_for(brain: SupervisorBrain, session_id: str | None) -> str:
    if not session_id or brain._conversations is None:
        return ""
    session = brain._conversations.get_session(session_id)
    return (session.workspace_root if session is not None else "") or ""


def prepare_ticket_scope(
    brain: SupervisorBrain,
    organ: OrganPlugin,
    ticket: OrganTicket,
    *,
    saved_habit_summary: str,
    reply_to: str | None,
    existing,
) -> tuple[OrganTicket, bool]:
    """Attach a validated ExecutionScope to `ticket`, or hold/reply if approval or input is needed.

    Returns `(updated_ticket, should_continue_dispatch)`.
    """
    resolver = brain._organ_state.scope_resolver
    if (
        resolver is None
        or ticket.execution_scope is not None
        or ticket.peer_capability is not None
        or ticket.document_step
        or ticket.proactive
    ):
        return ticket, True

    session_ws = session_workspace_for(brain, ticket.session_id)
    has_artifacts = ticket.expected_result == "file" or bool(
        ticket.scope_paths and all(p.startswith(("data/artifacts/", "data/logs/")) for p in ticket.scope_paths)
    )
    resolution: ScopeResolution = resolver.resolve_ticket_scope(
        session_workspace=session_ws,
        user_request=ticket.user_request,
        source_needed=ticket.source_needed,
        expected_result=ticket.expected_result,
        read_only=ticket.read_only,
        require_isolated_write=ticket.require_isolated_write,
        has_artifact_outputs=has_artifacts,
    )

    # Inherit the most recent approved external scope in the same session for follow-up turns
    # (e.g., "再看看它的 parser.py" or "帮我修一下刚才那个 bug").
    if resolution.status == "default" and ticket.session_id:
        last_scope = brain._policy_state.session_last_external_scope.get(ticket.session_id)
        context = brain._context(ticket.session_id)
        if last_scope is not None and ticket.topic_id and ticket.topic_id == context.last_topic:
            wants_write = (ticket.expected_result == "code_change" or ticket.require_isolated_write) and not ticket.read_only
            if wants_write and last_scope.is_external_workspace and not last_scope.allowed_files:
                if resolver.is_protected_app_workspace(last_scope.workspace_root):
                    resolution = ScopeResolution(
                        status="forbidden",
                        reason=f"安全策略禁止跨工作区修改正在运行的 Human Agent 自身源码：{last_scope.workspace_root}。",
                    )
                else:
                    upgraded = replace(last_scope, allow_workspace_writes=True, mounts=())
                    resolution = ScopeResolution(
                        status="ok",
                        scope=upgraded,
                        approval_key=f"rw:{last_scope.workspace_root}",
                        approval_rule="external_directory_write",
                        approval_text=f"在隔离工作树中修改工作区外项目 {last_scope.workspace_root}（合并前仍需审批 Diff）",
                    )
            else:
                resolution = ScopeResolution(status="ok", scope=last_scope)

    if resolution.status == "default":
        return ticket, True

    if resolution.status in {"forbidden", "missing", "ambiguous"}:
        msg = resolution.reason or "无法访问指定的外部路径。"
        brain._loop.advance(ticket, "needs_input", missing="materials")
        if existing is not None:
            existing.status, existing.one_line_status = "needs_input", msg
            brain._dispatch.emit_task_progress(existing)
        scope = {"session_id": ticket.session_id, "request_id": ticket.request_id} if ticket.session_id and ticket.request_id else {}
        brain._context(ticket.session_id).desktop.append_turn(
            "assistant", msg, topic_id=ticket.topic_id, request_id=ticket.request_id,
        )
        brain._emit_reply(msg, SignalLamp.YELLOW, extra={"reply_to": reply_to or ticket.request_id, **scope})
        return ticket, False

    assert resolution.scope is not None
    updated = replace(ticket, execution_scope=resolution.scope)
    if resolution.approval_key and resolution.approval_rule:
        if has_session_path_grant(brain._policy_state, ticket.session_id, resolution.approval_key):
            brain._policy_state.session_last_external_scope[ticket.session_id] = resolution.scope  # type: ignore[index]
            return updated, True
        hold_ticket = stamp_ticket_trace(
            replace(updated, instruction=resolution.approval_text or updated.instruction),
            new_span=True,
        )
        verdict = brain._spinal.check_or_hold(hold_ticket, rule=resolution.approval_rule)
        brain._policy_state.pending_scope_approvals[hold_ticket.task_id] = (resolution.approval_key, resolution.scope)
        brain._task_state.held_organs[hold_ticket.task_id] = organ
        brain._task_state.running_tickets[hold_ticket.task_id] = updated
        if existing is not None:
            brain._task_state.held_followups[hold_ticket.task_id] = existing
            existing.status, existing.one_line_status = "held", "等待外部路径审批"
            brain._dispatch.emit_task_progress(existing)
        hold_msg = f"这项操作需要你的批准。{verdict.reason}"
        if saved_habit_summary:
            hold_msg += f"\n记住了。{saved_habit_summary}"
        scope = {"session_id": ticket.session_id, "request_id": ticket.request_id} if ticket.session_id and ticket.request_id else {}
        brain._context(ticket.session_id).desktop.append_turn(
            "assistant", hold_msg, topic_id=ticket.topic_id, request_id=ticket.request_id,
        )
        brain._bus.emit_nowait(NeuralEvent(
            kind=EventKind.SPINAL_HOLD,
            lamp=SignalLamp.RED,
            source="spinal_guard",
            payload=build_spinal_hold_payload(
                task_id=hold_ticket.task_id,
                parent_task_id=existing.task_id if existing else None,
                organ_id=organ.organ_id,
                organ_name=organ.display_name,
                user_request=ticket.user_request,
                instruction=resolution.approval_text or ticket.approval_instruction,
                reason=verdict.reason,
                matched_rule=verdict.matched_rule,
                scope=scope,
            ),
            created_at=utc_now_iso(),
        ))
        brain._emit_reply(hold_msg, SignalLamp.RED, extra={
            "held_task_id": hold_ticket.task_id, "reply_to": reply_to, **scope,
        })
        return updated, False

    if ticket.session_id and resolution.scope.is_external_workspace:
        brain._policy_state.session_last_external_scope[ticket.session_id] = resolution.scope
    return updated, True
