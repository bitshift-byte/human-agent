"""Cohesive coordinator for task dispatch, isolation execution, progress streaming, tool approvals, and cancellation."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import nullcontext
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from human_agent.contracts import (
    ActiveTaskItem,
    BrainReviewAction,
    BrainReviewDecision,
    EventKind,
    LimbStatusRecord,
    NeuralEvent,
    OrganResult,
    OrganTicket,
    SignalLamp,
    SpecialistProposal,
    TaskContextPack,
    trace_span,
    utc_now_iso,
)
from human_agent.core.cognition import UnifiedKnowledgeIndex
from human_agent.core.plasticity import execution_record
from human_agent.ports import OrganPlugin, OrganResultReviewer

from .approval_helpers import (
    SESSION_GRANTABLE_RULES, SpawnApproval, ToolApproval,
    build_spinal_hold_payload, mark_task_cancelled, stamp_ticket_trace, ticket_trace_context,
)
from .workspace_scope import grant_session_path, prepare_ticket_scope
from .organ_review import approval_rejected, build_report, runtime_failure_reply

if TYPE_CHECKING:
    from .brain_loop import SupervisorBrain

logger = logging.getLogger(__name__)


def _scope(session_id: str | None, request_id: str | None) -> dict[str, str]:
    return {"session_id": session_id, "request_id": request_id} if session_id and request_id else {}


class DispatchCoordinator:
    """Encapsulates specialist dispatch, tool-level approvals, streaming progress, isolated execution, and cancellation."""

    def __init__(self, brain: SupervisorBrain) -> None:
        self._brain = brain

    async def execute_plan_step(self, ticket: OrganTicket) -> OrganResult:
        b = self._brain
        organ = b._organ_state.organs.get(ticket.organ_id)
        if organ is None:
            return OrganResult(ticket.task_id, ticket.organ_id, False, "此专员不可用。", exit_code=-1)
        b._task_state.plan_children[ticket.task_id] = ticket
        b._mark_dynamic_use(ticket.organ_id)
        try:
            result = await organ.execute(ticket)
            prefix = f"{ticket.step_id} · {ticket.organ_id}\n"
            result.approval_denied |= any(
                parent == ticket.plan_id and action.startswith(prefix) for parent, action in b._policy_state.rejected_actions
            )
            result.spinal_violation |= ticket.task_id in b._task_state.spinal_violations
            item = b._task_state.active_tasks.get(ticket.plan_id) if ticket.plan_id else None
            if item is not None and ticket.step_id and (not result.success or ticket.step_id not in item.step_outputs):
                item.step_outputs[ticket.step_id] = (
                    runtime_failure_reply(result, ticket.expected_result) or result.deliverable_text or result.one_line_summary
                )
            return result
        finally:
            b._task_state.plan_children.pop(ticket.task_id, None)
            b._task_state.spinal_violations.discard(ticket.task_id)

    def report_plan_step(self, record: LimbStatusRecord) -> None:
        b = self._brain
        item = b._task_state.active_tasks.get(record.plan_id)
        if item is None:
            return
        organ = b._organ_state.organs.get(record.organ_id)
        detail = {
            "step_id": record.step_id, "organ_name": organ.display_name if organ else record.organ_id,
            "status": record.status, "scope_paths": list(record.scope_paths), "detail": record.detail,
            "milestone": record.milestone_note, "attempt": record.attempt, "artifact_paths": record.artifact_paths,
            "updated_at": record.updated_at,
        }
        for index, step in enumerate(item.step_details):
            if step["step_id"] == record.step_id:
                if record.status == "pending" or (record.status == "running" and record.attempt > step["attempt"]):
                    item.step_outputs.pop(record.step_id, None)
                item.step_details[index] = detail
                break
        else:
            item.step_details.append(detail)
        if record.status in {"failed", "needs_input", "interrupted"} and record.detail:
            previous = item.step_outputs.get(record.step_id, "")
            if not previous.startswith(record.detail):
                item.step_outputs[record.step_id] = record.detail
        if record.status in {"completed", "failed", "needs_input", "interrupted"}:
            for entry in item.feed:
                if entry.get("step_id") == record.step_id and entry["status"] == "running":
                    if entry.get("kind") == "thinking":
                        entry["status"], entry["title"] = "done", "已思考"
                    else:
                        entry["status"] = "error"
        owner = b._task_state.running_tickets.get(record.plan_id)
        if not (owner and owner.limb_plan and owner.limb_plan.document_plan):
            item.artifact_paths = list(dict.fromkeys([*item.artifact_paths, *record.artifact_paths]))
        if item.status != "held":
            completed = sum(step["status"] == "completed" for step in item.step_details)
            item.one_line_status = f"正在执行编排，已完成 {completed} 个步骤"
        item.activity.append(f"{record.step_id} · {record.detail}")
        del item.activity[:-24]
        self.emit_task_progress(item)

    def report_task_artifacts(self, task_id: str, paths: list[str]) -> None:
        b = self._brain
        item = b._task_state.active_tasks.get(task_id)
        owner = b._task_state.running_tickets.get(task_id)
        if owner and owner.expected_result == "file" and owner.routing.get("delivery", {}).get("contract", {}).get("mode") == "enforce":
            return
        if item is not None and paths:
            item.artifact_paths = list(dict.fromkeys([*item.artifact_paths, *paths]))
            self.emit_task_progress(item)

    def report_task_progress(self, task_id: str, organ_id: str, text: str) -> None:
        b = self._brain
        child = b._task_state.plan_children.get(task_id)
        if child and child.organ_id == organ_id and child.plan_id and child.step_id and b._organ_state.plan_organ:
            b._organ_state.plan_organ.cerebellum.report_progress(child.plan_id, child.step_id, text)
            return
        item = b._task_state.active_tasks.get(task_id)
        if item is None or item.organ_id != organ_id or item.status == "held" or item.one_line_status == text:
            return
        item.one_line_status = text
        item.activity.append(text)
        del item.activity[:-24]
        self.emit_task_progress(item)

    def report_task_stream(self, task_id: str, organ_id: str, entry: dict[str, Any]) -> None:
        b = self._brain
        child = b._task_state.plan_children.get(task_id)
        step_id: str | None = None
        target_id = task_id
        organ = b._organ_state.organs.get(organ_id)
        organ_name = organ.display_name if organ else organ_id
        if child and child.organ_id == organ_id and child.plan_id:
            target_id = child.plan_id
            step_id = child.step_id
        item = b._task_state.active_tasks.get(target_id)
        if item is None or (step_id is None and item.organ_id != organ_id):
            return
        item.last_progress_at = utc_now_iso()

        kind = entry.get("kind")
        if kind == "usage":
            total = entry.get("total_tokens")
            if not child and type(total) is int and total > 0:
                item.specialist_tokens = total
            return
        payload: dict[str, Any] = {
            "kind": kind,
            "task_id": item.task_id,
            "organ_id": organ_id,
            "organ_name": organ_name,
            **({"step_id": step_id} if step_id else {}),
            **_scope(item.session_id, item.request_id),
        }

        step_meta = {"step_id": step_id, "organ_name": organ_name} if step_id else {}
        if kind in {"tool_start", "tool_end"}:
            entry_id = entry.get("id")
            if not isinstance(entry_id, str) or not entry_id:
                return
            dur = entry.get("duration_ms")
            feed_item = {
                "id": entry_id, "kind": "tool", "tool": str(entry.get("tool", "action")),
                "title": str(entry.get("title", "")), "detail": str(entry.get("detail", ""))[:240],
                "status": "running" if kind == "tool_start" else "error" if entry.get("status") == "error" else "done",
                "ts": utc_now_iso(), **step_meta,
                **({"input": str(entry["input"])[:1600]} if entry.get("input") else {}),
                **({"output": str(entry["output"])[:3200]} if entry.get("output") else {}),
                **({"duration_ms": dur} if isinstance(dur, int) and not isinstance(dur, bool) and dur >= 0 else {}),
            }
            payload["feed_item"] = item.upsert_tool_step(feed_item)
        elif kind == "note":
            text = str(entry.get("text", "")).strip()[:1200]
            if not text:
                return
            entry_id = entry.get("id") if isinstance(entry.get("id"), str) and entry.get("id") else f"note_{uuid.uuid4().hex[:12]}"
            payload["feed_item"] = item.upsert_tool_step({
                "id": entry_id, "kind": "note", "tool": "note", "title": " ".join(text.split())[:120],
                "detail": "", "text": text, "status": "done", "ts": utc_now_iso(), **step_meta,
            })
        elif kind == "message":
            text = str(entry.get("text", "")).strip()
            if not text:
                return
            if step_id is None:
                item.final_text = text
            else:
                item.step_outputs[step_id] = text
            payload["text"] = text
        elif kind == "text_delta":
            delta, reset = entry.get("delta", ""), entry.get("reset") is True
            if not delta and not reset:
                return
            payload["delta"] = delta
            if reset:
                payload["reset"] = True
        elif kind == "thinking":
            text = str(entry.get("text", "")).strip()[:16000]
            if not text:
                return
            entry_id = entry.get("id") if isinstance(entry.get("id"), str) and entry.get("id") else f"think_{uuid.uuid4().hex[:12]}"
            payload["feed_item"] = item.upsert_tool_step({
                "id": entry_id, "kind": "thinking", "tool": "thinking", "title": "已思考",
                "detail": "", "text": text, "status": "done", "ts": utc_now_iso(), **step_meta,
            })
        elif kind == "thinking_delta":
            delta, reset = entry.get("delta", ""), entry.get("reset") is True
            if not delta and not reset:
                return
            if step_id is None:
                item.thinking_text = "" if reset else (item.thinking_text + str(delta))[:16000]
            else:
                item.step_thinking[step_id] = (("" if reset else item.step_thinking.get(step_id, "")) + str(delta))[:16000]
            entry_id = entry.get("id")
            if isinstance(entry_id, str) and entry_id:
                prev_text = "" if reset else next((str(e.get("text") or "") for e in item.feed if e.get("id") == entry_id), "")
                payload["id"] = entry_id
                payload["feed_item"] = item.upsert_tool_step({
                    "id": entry_id, "kind": "thinking", "tool": "thinking", "title": "正在思考…",
                    "detail": "", "text": (prev_text + str(delta))[:16000], "status": "running", "ts": utc_now_iso(), **step_meta,
                })
            payload["delta"] = str(delta)
            if reset:
                payload["reset"] = True
        else:
            return

        b._bus.emit_nowait(NeuralEvent(
            EventKind.ORGAN_STREAM, SignalLamp.GREEN, organ_id, payload,
        ))

    def emit_task_progress(self, item: ActiveTaskItem) -> None:
        item.last_progress_at = utc_now_iso()
        self._brain._bus.emit_nowait(NeuralEvent(
            EventKind.ORGAN_PROGRESS, SignalLamp.GREEN, item.organ_id,
            {"task": item.to_dict(), **_scope(item.session_id, item.request_id)},
        ))

    def get_task_artifact(self, task_id: str, index: int) -> str | None:
        b = self._brain
        for task in (*b._task_state.active_tasks.values(), *b._task_state.recent_tasks):
            if task.task_id == task_id and 0 <= index < len(task.artifact_paths):
                return task.artifact_paths[index]
        return None

    def parent_task(self, approval_id: str) -> dict[str, str]:
        b = self._brain
        pending = b._policy_state.tool_approvals.get(approval_id)
        if pending is None:
            return {}
        parent = b._task_state.active_tasks.get(pending.parent_task_id)
        if parent is None:
            return {}
        ticket = b._task_state.running_tickets.get(parent.task_id)
        return {
            "parent_task_id": parent.task_id, "user_request": parent.request,
            **({"proactive_observation_id": ticket.proactive_observation_id}
               if ticket and ticket.proactive_observation_id else {}),
        }

    async def authorize_tool_action(
        self, task_id: str, organ_id: str, instruction: str, *, rule: str | None = None,
    ) -> bool:
        """Inspect the actual tool arguments before letting the suspended call run."""
        b = self._brain
        attempt_id = task_id
        child = b._task_state.plan_children.get(task_id)
        if child and child.organ_id == organ_id and child.plan_id and b._organ_state.plan_organ:
            instruction = f"{child.step_id} · {organ_id}\n{instruction}"
            task_id, organ_id = child.plan_id, b._organ_state.plan_organ.organ_id
        task = b._task_state.active_tasks.get(task_id)
        if task is None or task.organ_id != organ_id or (task_id, instruction) in b._policy_state.rejected_actions:
            return False
        if any(p.parent_task_id == task_id and p.action == instruction for p in b._policy_state.tool_approvals.values()):
            return False
        scope = _scope(task.session_id, task.request_id)
        running = b._task_state.running_tickets.get(task_id)
        proactive_id = running.proactive_observation_id if running else None
        ticket = OrganTicket(
            f"approval_{uuid.uuid4().hex[:12]}", organ_id, instruction, **scope,
            proactive_observation_id=proactive_id,
        )
        if proactive_id:
            ticket.session_id = task.session_id
        verdict = b._spinal.check_or_hold(ticket, rule=rule)
        if verdict.allowed:
            return True
        if b._auto_approve_by_mode(ticket, verdict):
            return True
        if (
            verdict.matched_rule in SESSION_GRANTABLE_RULES
            and not proactive_id
            and task.session_id
            and verdict.matched_rule in b._policy_state.session_approved_rules.get(task.session_id, set())
        ):
            b._spinal.pop_held_ticket(ticket.task_id)
            return True
        decision = asyncio.get_running_loop().create_future()
        b._policy_state.tool_approvals[ticket.task_id] = ToolApproval(task_id, instruction, decision, verdict.matched_rule, attempt_id)
        task.status = "held"
        if parent := b._task_state.running_tickets.get(task_id):
            b._loop.advance(parent, "held")
        task.one_line_status = "等待工具审批"
        task.activity.append(task.one_line_status)
        del task.activity[:-24]
        self.emit_task_progress(task)
        b._bus.emit_nowait(NeuralEvent(
            EventKind.SPINAL_HOLD, SignalLamp.RED, "spinal_guard",
            build_spinal_hold_payload(
                task_id=ticket.task_id, parent_task_id=task.task_id, organ_id=organ_id,
                organ_name=task.organ_name, user_request=task.request,
                instruction=instruction, reason=verdict.reason, matched_rule=verdict.matched_rule,
                scope={**scope, **({"proactive_observation_id": proactive_id} if proactive_id else {})},
            ),
        ))
        b._emit_reply(
            "专员要执行一项需要批准的操作。",
            SignalLamp.RED, extra={"held_task_id": ticket.task_id, **scope,
                                   **({"proactive_observation_id": proactive_id} if proactive_id else {})},
        )
        try:
            return await decision
        finally:
            if b._policy_state.tool_approvals.pop(ticket.task_id, None) is not None:
                b._spinal.pop_held_ticket(ticket.task_id)
                b._bus.emit_nowait(NeuralEvent(
                    EventKind.SPINAL_RELEASED, SignalLamp.GREEN, "spinal_guard",
                    {"task_id": ticket.task_id, "parent_task_id": task.task_id, "approved": False,
                     "interrupted": True, **scope},
                ))

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        """Cancel a running or held specialist task idempotently."""
        b = self._brain
        if not task_id:
            return {"ok": False, "status": "not_found"}
        task = b._task_state.active_tasks.get(task_id)
        if task is not None:
            running = b._task_state.running_tickets.get(task_id)
            if running and running.proactive_observation_id and b._proactive is not None:
                b._proactive.transition_proposal(running.proactive_observation_id, "approved", "cancelled")
                b._emit_proactive_thought(running.proactive_observation_id, "cancelled")
            if running and b.delivery and running.routing.get("delivery"):
                b.delivery.stop(running)
            b._task_state.cancelled_tasks.add(task_id)
            for _, pending in list(b._policy_state.tool_approvals.items()):
                if pending.parent_task_id == task_id and not pending.decision.done():
                    pending.decision.cancel()
            bg = b._task_state.bg_tasks_by_id.get(task_id)
            if bg is not None and not bg.done():
                bg.cancel()
            if running:
                b._loop.advance(running, "cancelled")
                b._save_context(running.session_id)
            mark_task_cancelled(task)
            b._task_state.active_tasks.pop(task_id, None)
            b._task_state.running_tickets.pop(task_id, None)
            b._task_state.recent_tasks.appendleft(task)
            self.emit_task_progress(task)
            return {"ok": True, "task_id": task_id, "status": "cancelled"}
        held = b._spinal.get_held_ticket(task_id)
        if held and held[0].proactive and held[0].proactive_observation_id and b._proactive is not None:
            identifier = held[0].proactive_observation_id
            b._proactive.transition_proposal(identifier, "pending", "cancelled")
            b._emit_proactive_thought(identifier, "cancelled")
        popped = b._spinal.pop_held_ticket(task_id)
        if popped is not None:
            ticket, _ = popped
            b._loop.advance(ticket, "cancelled")
            b._save_context(ticket.session_id)
            b._task_state.held_organs.pop(task_id, None)
            b._task_state.held_followups.pop(task_id, None)
            b._policy_state.spawn_approvals.pop(task_id, None)
            scope = _scope(ticket.session_id, ticket.request_id)
            b._bus.emit_nowait(NeuralEvent(
                EventKind.SPINAL_RELEASED, SignalLamp.GREEN, "spinal_guard",
                {"task_id": task_id, "approved": False, "interrupted": True, **scope},
            ))
            return {"ok": True, "task_id": task_id, "status": "cancelled"}
        for recent in b._task_state.recent_tasks:
            if recent.task_id == task_id:
                return {"ok": True, "task_id": task_id, "status": recent.status}
        return {"ok": False, "task_id": task_id, "status": "not_found"}

    def dispatch_trial(
        self, proposal: SpecialistProposal, ticket: OrganTicket, fallback: OrganPlugin | None,
        *, existing: ActiveTaskItem | None = None, approved: bool = False,
    ) -> bool:
        b = self._brain
        manager = b.dynamic_organs
        if manager is None or ticket.goal_step:
            return False
        scope = _scope(ticket.session_id, ticket.request_id)
        try:
            if manager.auto_spawn == "confirm" and not approved:
                proposal, _ = manager.check_trial(proposal, expected_result=ticket.expected_result, read_only=ticket.read_only)
                approval = replace(
                    ticket, task_id=f"approval_{uuid.uuid4().hex[:12]}",
                    instruction=f"创建试用专员「{proposal.display_name}」。\n{proposal.core_summary}",
                )
                verdict = b._spinal.check_or_hold(approval, rule="spawn_dynamic_organ")
                if not b._auto_approve_by_mode(approval, verdict):
                    b._policy_state.spawn_approvals[approval.task_id] = SpawnApproval(proposal, ticket, fallback, existing)
                    if existing is not None:
                        existing.status, existing.one_line_status = "held", "等待创建试用专员审批"
                        b._set_attempt_row(existing, ticket, {
                            "status": "held", "organ_name": proposal.display_name, "instruction": ticket.instruction[:800],
                        })
                        self.emit_task_progress(existing)
                    message = f"需要你批准创建试用专员「{proposal.display_name}」。"
                    b._bus.emit_nowait(NeuralEvent(EventKind.SPINAL_HOLD, SignalLamp.RED, "spinal_guard", build_spinal_hold_payload(
                        task_id=approval.task_id, organ_id=ticket.organ_id, organ_name=proposal.display_name,
                        user_request=ticket.user_request, instruction=approval.instruction,
                        reason=verdict.reason, matched_rule=verdict.matched_rule,
                        parent_task_id=existing.task_id if existing else None, scope=scope,
                    )))
                    b._emit_reply(message, SignalLamp.RED, extra={
                        "held_task_id": approval.task_id, "reply_to": ticket.request_id, **scope,
                    })
                    return True
                approved = True
            spec = manager.create_trial(
                proposal, expected_result=ticket.expected_result, read_only=ticket.read_only, approved=approved,
            )
        except (OSError, ValueError) as exc:
            b._note_spawn_rejected(str(exc) if isinstance(exc, ValueError) else "操作手册暂时无法保存。", scope)
            return False
        organ = b._organ_state.organs[spec.organ_id]
        ticket = replace(ticket, organ_id=spec.organ_id, skill_doc_path=spec.skill_doc_path)
        self.dispatch_or_hold(
            organ, ticket, "" if existing is not None else f"已安排{organ.display_name}处理。",
            "", ticket.request_id, existing=existing,
        )
        return True

    def dispatch_or_hold(
        self, organ: OrganPlugin, ticket: OrganTicket, ack_text: str,
        saved_habit_summary: str, reply_to: str | None, *, existing: ActiveTaskItem | None = None,
    ) -> None:
        b = self._brain
        ticket = stamp_ticket_trace(ticket)
        if not ticket.followup_round and ticket.request_id:
            focus = b._context(ticket.session_id).focus
            if focus and focus.request_id == ticket.request_id:
                ticket = replace(ticket, activated_concepts=list(focus.concepts), prior_attempts=[])
        # Bind only an approved method version; execution re-checks authorization and current requirements.
        if b.skill_evolution and hasattr(b.skill_evolution, "prepare_ticket") and not ticket.goal_step:
            try:
                ticket = b.skill_evolution.prepare_ticket(ticket)
            except (ValueError, OSError):
                ticket = replace(ticket, routing={**ticket.routing, "skill_match": {"decision": "unavailable"}})
        verdict = b._spinal.check_or_hold(ticket)
        if not verdict.allowed and not b._auto_approve_by_mode(ticket, verdict):
            ticket = stamp_ticket_trace(ticket, new_span=True)
            b._loop.advance(ticket, "held")
            b._task_state.held_organs[ticket.task_id] = organ
            if existing is not None:
                b._task_state.held_followups[ticket.task_id] = existing
                existing.status, existing.one_line_status = "held", "等待续做审批"
                b._set_attempt_row(existing, ticket, {
                    "status": "held", "organ_name": organ.display_name, "instruction": ticket.instruction[:800],
                })
                self.emit_task_progress(existing)
            hold_msg = f"这项操作需要你的批准。{verdict.reason}"
            if saved_habit_summary:
                hold_msg += f"\n记住了。{saved_habit_summary}"
            b._context(ticket.session_id).desktop.append_turn(
                "assistant", hold_msg, topic_id=ticket.topic_id, request_id=ticket.request_id,
            )
            scope = _scope(ticket.session_id, ticket.request_id)
            b._bus.emit_nowait(
                NeuralEvent(
                    kind=EventKind.SPINAL_HOLD,
                    lamp=SignalLamp.RED,
                    source="spinal_guard",
                    payload=build_spinal_hold_payload(
                        task_id=ticket.task_id,
                        parent_task_id=existing.task_id if existing else None,
                        organ_id=organ.organ_id,
                        organ_name=organ.display_name,
                        user_request=ticket.user_request,
                        instruction=ticket.approval_instruction,
                        reason=verdict.reason,
                        matched_rule=verdict.matched_rule,
                        scope=scope,
                    ),
                )
            )
            b._emit_reply(hold_msg, SignalLamp.RED, extra={
                "held_task_id": ticket.task_id, "reply_to": reply_to, **scope,
            })
            return

        ticket, should_continue = prepare_ticket_scope(
            b, organ, ticket, saved_habit_summary=saved_habit_summary, reply_to=reply_to, existing=existing,
        )
        if not should_continue:
            return

        self.start_task(organ, ticket, ack_text, reply_to, existing=existing)

    def start_task(
        self, organ: OrganPlugin, ticket: OrganTicket, ack_text: str, reply_to: str | None = None,
        *, existing: ActiveTaskItem | None = None,
    ) -> None:
        b = self._brain
        ticket = stamp_ticket_trace(replace(ticket, root_task_id=ticket.root_task_id or ticket.task_id), new_span=True)
        if b.dynamic_organs is not None:
            ticket = b.dynamic_organs.growth.prepare(ticket)
        try:
            if b.goals:
                ticket = b.goals.prepare(ticket)
            if b.skill_evolution and hasattr(b.skill_evolution, "prepare_ticket"):
                ticket = b.skill_evolution.prepare_ticket(ticket)
                if b.goals and ticket.method_card_title and not ticket.requirements:
                    ticket = b.goals.prepare(ticket)
            question = ticket.routing.get("skill_match", {}).get("question")
            if b.delivery and not question:
                ticket = b.delivery.prepare(ticket)
        except (ValueError, OSError) as exc:
            logger.warning("Unable to prepare delivery for %s: %s", ticket.task_id, type(exc).__name__)
            question = str(exc) if isinstance(exc, ValueError) else "无法安全打开交付文件，请检查材料。"
        if question:
            b._loop.advance(ticket, "needs_input", missing="materials")
            if existing:
                existing.status, existing.one_line_status = "needs_input", question
                self.emit_task_progress(existing)
            b._emit_reply(question, SignalLamp.YELLOW, extra={
                "reply_to": reply_to or ticket.request_id, "failed": bool(ticket.goal_step),
                **_scope(ticket.session_id, ticket.request_id),
            })
            return
        if b._policy_state.pre_dispatch_intuition_enabled and not ticket.followup_round and not ticket.routing.get("intuition_item_ids"):
            decision = b._trust_policy.evaluate("pre_dispatch_hint", advisory_enabled=True)
            if decision.allowed:
                habits = []
                if ticket.context_pack and ticket.context_pack.applied_habits:
                    for item in ticket.context_pack.applied_habits:
                        if item.habit_id and item.summary:
                            habits.append({
                                "item_id": item.habit_id,
                                "scope": b._learning_scope,
                                "summary": item.summary,
                                "title": item.title,
                                "status": "active",
                            })
                # A diagnostic shadow record is neither consent nor independent evidence.
                prediction = ticket.routing.get("delivery", {}).get("prediction", {})
                failure_counts = prediction.get("guards", {})
                items = UnifiedKnowledgeIndex.collect_procedural(
                    habits=habits,
                    session_id=ticket.session_id or "",
                    project_key=b._learning_scope,
                )
                artifact_paths: list[str] = list(ticket.scope_paths)
                if ticket.limb_plan:
                    for step in ticket.limb_plan.steps:
                        artifact_paths.extend(step.scope_paths)
                req_artifact = (ticket.requirements or {}).get("artifact")
                if isinstance(req_artifact, str) and req_artifact.strip():
                    artifact_paths.append(req_artifact.strip())
                intuition_query = ticket.user_request or ticket.instruction
                if ticket.instruction and ticket.instruction not in intuition_query:
                    intuition_query = f"{intuition_query}\n{ticket.instruction[:300]}"
                pack = b._intuition_compiler.compile(
                    query=intuition_query,
                    knowledge_items=items,
                    failure_counts=failure_counts,
                    task_kind=ticket.expected_result,
                    organ_id=organ.organ_id,
                    artifact_paths=list(dict.fromkeys(artifact_paths)),
                )
                prompt_block = pack.render_prompt_block()
                if prompt_block:
                    routing = dict(ticket.routing)
                    routing["intuition_item_ids"] = list(pack.applied_item_ids)
                    routing["intuition_chars"] = len(prompt_block)
                    routing["intuition_prompt"] = prompt_block
                    updated_pack = (
                        TaskContextPack(user_request=ticket.user_request, intuition_prompt=prompt_block)
                        if ticket.context_pack is None
                        else replace(ticket.context_pack, intuition_prompt=prompt_block)
                    )
                    plan = replace(ticket.limb_plan, context_pack=updated_pack) if ticket.limb_plan else None
                    ticket = replace(ticket, routing=routing, context_pack=updated_pack, limb_plan=plan)
        b._loop.advance(ticket, "running")
        item = existing or ActiveTaskItem(
            task_id=ticket.task_id,
            organ_id=organ.organ_id,
            organ_name=organ.display_name,
            one_line_status="已接单",
            request=ticket.user_request or ticket.instruction,
            activity=["已接单"],
            routing=ticket.routing,
            session_id=ticket.session_id,
            request_id=ticket.request_id,
            topic_id=ticket.topic_id,
        )
        item.routing = ticket.routing
        item.specialist_tokens = None
        item.skill_match = ticket.routing.get("skill_match", {})
        description = b._describe_candidate(organ)
        item.organ_status, item.organ_origin = description["status"], description["origin"]
        item.organ_id, item.organ_name = organ.organ_id, organ.display_name
        item.status, item.one_line_status = "running", "已接单"
        item.trace_id, item.span_id, item.parent_span_id = ticket.trace_id, ticket.span_id, ticket.parent_span_id
        if existing is not None:
            item.final_text = ""
        if ticket.followup_round:
            b._set_attempt_row(task=item, ticket=ticket, row={
                "status": "running", "instruction": ticket.instruction[:800],
            })
        b._task_state.active_tasks[ticket.task_id] = item
        b._task_state.running_tickets[ticket.task_id] = ticket
        b._mark_dynamic_use(ticket.organ_id)
        if not ack_text:
            self.emit_task_progress(item)
        else:
            b._context(ticket.session_id).desktop.append_turn(
                "assistant", ack_text, topic_id=ticket.topic_id, request_id=ticket.request_id,
            )
            b._bus.emit_nowait(NeuralEvent(
                EventKind.ORGAN_DISPATCH, SignalLamp.GREEN, "supervisor", item.to_dict(),
            ))
            b._emit_reply(ack_text, SignalLamp.YELLOW, extra={
                "dispatched_task_id": item.task_id,
                "reply_to": reply_to or ticket.request_id,
                **_scope(ticket.session_id, ticket.request_id),
            })

        bg = asyncio.create_task(self.execute_organ_isolated(organ, ticket), name=f"organ-{ticket.task_id}")
        self.track_task(ticket.task_id, bg)

    def track_task(self, task_id: str, bg: asyncio.Task[None]) -> None:
        b = self._brain
        b._task_state.bg_tasks.add(bg)
        b._task_state.bg_tasks_by_id[task_id] = bg

        def _cleanup_bg(done: asyncio.Task[None]) -> None:
            b._task_state.bg_tasks.discard(done)
            if b._task_state.bg_tasks_by_id.get(task_id) is done:
                b._task_state.bg_tasks_by_id.pop(task_id, None)
                b._task_state.cancelled_tasks.discard(task_id)
                if done.cancelled():
                    b._task_state.reviews.discard(task_id)

        bg.add_done_callback(_cleanup_bg)

    async def execute_organ_isolated(self, organ: OrganPlugin, ticket: OrganTicket) -> None:
        b = self._brain
        started = time.monotonic()
        try:
            scope = b.goals.review.publisher.scope(ticket.requirements) if ticket.stage_file else nullcontext()
            usage = b.goals.account(ticket.session_id, ticket.request_id) if b.goals and ticket.goal_step else nullcontext()
            with ticket_trace_context(ticket), scope, usage, b.skill_evolution.task_scope(ticket) if b.skill_evolution else nullcontext():
                result = await organ.execute(ticket)
            if result.task_id != ticket.task_id or result.organ_id != ticket.organ_id:
                raise ValueError("Result does not belong to this attempt")
            if not result.used_edge_ids:
                result.used_edge_ids = list(ticket.used_edge_ids)
        except asyncio.CancelledError:
            b._task_state.cancelled_tasks.discard(ticket.task_id)
            b._task_state.spinal_violations.discard(ticket.task_id)
            b._policy_state.rejected_actions = {key for key in b._policy_state.rejected_actions if key[0] != ticket.task_id}
            return
        except Exception:
            logger.exception("Organ task failed: %s", ticket.task_id)
            result = OrganResult(
                task_id=ticket.task_id,
                organ_id=organ.organ_id,
                success=False,
                one_line_summary=f"{organ.display_name}运行失败。", runtime_failure="runtime_error",
                lamp=SignalLamp.RED,
                used_edge_ids=list(ticket.used_edge_ids), exit_code=-1,
            )
        if ticket.task_id in b._task_state.cancelled_tasks or ticket.task_id not in b._task_state.active_tasks:
            b._task_state.cancelled_tasks.discard(ticket.task_id)
            return
        task = b._task_state.active_tasks[ticket.task_id]
        if not result.duration_ms:
            result.duration_ms = max(1, round((time.monotonic() - started) * 1000))
        result.approval_denied |= any(parent == ticket.task_id for parent, _ in b._policy_state.rejected_actions)
        result.spinal_violation |= ticket.task_id in b._task_state.spinal_violations
        b._task_state.spinal_violations.discard(ticket.task_id)
        if b._organ_records is not None and (record := execution_record(ticket, result)):
            try:
                b._organ_records.save_execution_record(record)
            except Exception:
                logger.exception("Could not persist organ execution receipt: %s", ticket.task_id)
        b._policy_state.rejected_actions = {key for key in b._policy_state.rejected_actions if key[0] != ticket.task_id}
        task.status, task.one_line_status = "running", "正在复核结果"
        if result.runtime_failure:
            task.final_text = ""
        elif not result.success or result.spinal_violation or result.verification_passed is False or approval_rejected(result):
            if (
                result.command_summary
                and result.deliverable_text
                and not result.spinal_violation
                and not approval_rejected(result)
                and result.merge_approved is not True
            ):
                task.final_text = f"{result.command_summary}\n\n{result.deliverable_text}"
            else:
                task.final_text = result.command_summary or result.one_line_summary
        elif not task.final_text:
            task.final_text = result.deliverable_text or result.one_line_summary
        for feed_item in task.feed:
            if feed_item.get("status") == "running":
                if feed_item.get("kind") == "thinking":
                    feed_item["status"], feed_item["title"] = "done", "已思考"
                else:
                    feed_item["status"] = "error"
        if ticket.routing.get("delivery", {}).get("contract", {}).get("mode") == "enforce" and ticket.expected_result == "file":
            task.artifact_paths = []
            task.final_text = "正在核对交付内容和版本。"
        elif ticket.stage_file:
            task.artifact_paths = []
            task.final_text = (
                "已暂存本步内容，正在核对原始材料。" if result.success and result.file_readback
                else "" if result.runtime_failure else result.one_line_summary
            )
        else:
            if ticket.limb_plan and ticket.limb_plan.document_plan and result.success:
                task.artifact_paths = list(result.artifact_paths)
                task.final_text = result.deliverable_text
            else:
                task.artifact_paths = list(dict.fromkeys([*task.artifact_paths, *result.artifact_paths]))
        b._bus.emit_nowait(NeuralEvent(
            EventKind.ORGAN_RESULT, result.lamp, organ.organ_id,
            {
                "result": result, "attempt_id": ticket.task_id, "topic_id": ticket.topic_id,
                "learning_outcome": result.learning_outcome, "task_id": task.task_id, "organ_id": result.organ_id,
                "task": task.to_dict(), "needs_input": result.needs_input, "success": result.success,
                "expected_result": ticket.expected_result, "peer_id": ticket.peer_id,
                "peer_capability": ticket.peer_capability,
                "one_line_summary": result.command_summary or build_report(ticket, result, task.organ_name, "").one_line_summary,
                "detail_file_path": result.detail_file_path, **_scope(ticket.session_id, ticket.request_id),
            },
            trace_id=ticket.trace_id, span_id=ticket.span_id, parent_span_id=ticket.parent_span_id,
        ))

    async def on_organ_result(self, event: NeuralEvent) -> None:
        b = self._brain
        if b._stopping:
            return
        result: OrganResult = event.payload["result"]
        ticket = b._task_state.running_tickets.get(event.payload.get("attempt_id", ""))
        task = b._task_state.active_tasks.get(ticket.task_id) if ticket else None
        if not ticket or not task:
            if "attempt_id" not in event.payload:  # Results published by a legacy integration.
                message = runtime_failure_reply(result, event.payload.get("expected_result", "inspect"))
                b._deliver_organ_result(event.payload, result, message or result.one_line_summary)
            return
        if result.task_id != ticket.task_id or result.organ_id != ticket.organ_id:
            logger.warning("Ignoring unrelated receipt for %s", ticket.task_id)
            return
        if ticket.proactive and ticket.proactive_observation_id:
            b._finish_proactive_task(ticket, result, task)
            return
        if ticket.task_id in b._task_state.reviews:
            return
        b._loop.advance(ticket, "reviewing")
        b._task_state.reviews.add(ticket.task_id)
        if isinstance(b._llm, OrganResultReviewer) and getattr(b._llm, "review_enabled", True):
            # Gate/approval events use the same bus and must stay responsive while the model reviews.
            bg = asyncio.create_task(b._review_and_finish(ticket, result, task), name=f"review-{ticket.task_id}")
            self.track_task(ticket.task_id, bg)
        else:
            await b._review_and_finish(ticket, result, task)

    async def on_approval_resolved(self, event: NeuralEvent) -> None:
        b = self._brain
        if b._stopping:
            return
        task_id = str(event.payload.get("task_id", ""))
        approved = event.payload.get("approved") is True
        feedback = str(event.payload.get("feedback") or "").strip()[:500]
        grant_scope = event.payload.get("grant_scope")
        held = b._spinal.get_held_ticket(task_id)
        if held and held[0].proactive and held[0].proactive_observation_id:
            b._resolve_proactive_proposal(held[0], approved, feedback)
            return
        popped = b._spinal.pop_held_ticket(task_id)
        if popped is None:
            return

        ticket, verdict = popped
        pending = b._policy_state.tool_approvals.pop(task_id, None)
        effective_scope: str | None = None
        if approved and grant_scope == "session_rule":
            rule_name = pending.rule if pending is not None else verdict.matched_rule
            if rule_name in SESSION_GRANTABLE_RULES and ticket.session_id and not ticket.proactive_observation_id:
                b._policy_state.session_approved_rules.setdefault(ticket.session_id, set()).add(rule_name)
                effective_scope = "session_rule"
            else:
                effective_scope = "once"
        elif approved:
            effective_scope = "once"
        scope = _scope(ticket.session_id, ticket.request_id)
        release: dict[str, Any] = {
            "task_id": task_id, "approved": approved, **scope,
            **({"feedback": feedback} if feedback else {}),
            **({"grant_scope": effective_scope} if effective_scope else {}),
        }
        spawn = b._policy_state.spawn_approvals.pop(task_id, None)
        if spawn and spawn.existing:
            release["parent_task_id"] = spawn.existing.task_id
        if pending and (parent := b._task_state.active_tasks.get(pending.parent_task_id)):
            release["parent_task_id"] = parent.task_id
        if ticket.proactive_observation_id:
            release["proactive_observation_id"] = ticket.proactive_observation_id
            if ticket.session_id:
                release["session_id"] = ticket.session_id
        with trace_span(ticket.trace_id or None, ticket.span_id or ticket.parent_span_id or None):
            b._bus.emit_nowait(NeuralEvent(EventKind.SPINAL_RELEASED, SignalLamp.GREEN, "spinal_guard", release))
            if spawn is not None:
                fallback = b._organ_state.organs.get(spawn.fallback.organ_id) if spawn.fallback else None
                if approved and self.dispatch_trial(spawn.proposal, spawn.ticket, fallback, existing=spawn.existing, approved=True):
                    b._save_context(ticket.session_id)
                elif approved and fallback is not None and b._supports_expected_result(fallback, spawn.ticket.expected_result):
                    self.dispatch_or_hold(
                        fallback, spawn.ticket, "" if spawn.existing else f"交给{fallback.display_name}处理。",
                        "", spawn.ticket.request_id, existing=spawn.existing,
                    )
                elif spawn.existing is not None:
                    b._set_attempt_row(spawn.existing, spawn.ticket, {
                        "status": "cancelled", "summary": "试用专员未创建。",
                    })
                    result = OrganResult(
                        spawn.ticket.task_id, spawn.ticket.organ_id, False, "试用专员未创建。", baseline_approved=False, exit_code=-1,
                    )
                    b._finish_review(
                        spawn.ticket, result, spawn.existing, BrainReviewDecision(BrainReviewAction.DELIVER),
                        build_report(spawn.ticket, result, spawn.existing.organ_name, ""),
                    )
                else:
                    message = "试用专员未创建，任务已取消。"
                    context = b._context(ticket.session_id)
                    context.desktop.append_turn(
                        "assistant", message, topic_id=ticket.topic_id, request_id=ticket.request_id,
                    )
                    if b._session_state.context_epoch_mode == "on" and ticket.topic_id:
                        context.epoch.append_exchange(ticket.topic_id, "", message, request_id=ticket.request_id)
                    b._save_context(ticket.session_id)
                    b._emit_reply(message, SignalLamp.YELLOW, extra={"task_id": task_id, **scope})
                return
            if pending is not None:
                parent_id = pending.parent_task_id
                if not approved:
                    b._policy_state.rejected_actions.add((parent_id, pending.action))
                    if pending.rule in {"destructive_delete", "financial_transfer", "external_broadcast"}:
                        b._task_state.spinal_violations.add(pending.attempt_id)
                task = b._task_state.active_tasks.get(parent_id)
                if task and not any(p.parent_task_id == parent_id for p in b._policy_state.tool_approvals.values()):
                    task.status = "running"
                    if parent := b._task_state.running_tickets.get(parent_id):
                        b._loop.advance(parent, "running")
                    step = (
                        "工具已获批准"
                        if approved
                        else (f"工具已拒绝（意见：{feedback}）" if feedback else "工具已拒绝，正在检查可行操作")
                    )
                    self.report_task_progress(parent_id, task.organ_id, step)
                if not approved and feedback and ticket.session_id:
                    b._context(ticket.session_id).desktop.append_turn(
                        "user", f"拒绝审批意见：{feedback}", topic_id=ticket.topic_id, request_id=ticket.request_id,
                    )
                if not pending.decision.done():
                    pending.decision.set_result(approved)
                return

            scope_hold = b._policy_state.pending_scope_approvals.pop(task_id, None)
            if scope_hold is not None:
                ticket = b._task_state.running_tickets.pop(task_id, ticket)
                if approved:
                    grant_session_path(b._policy_state, ticket.session_id, scope_hold[0], scope_hold[1])
            organ = b._task_state.held_organs.pop(task_id, None) or b._organ_state.organs.get(ticket.organ_id)
            existing = b._task_state.held_followups.pop(task_id, None)
            if ticket.organ_id.startswith("dyn_"):
                organ = b._organ_state.organs.get(ticket.organ_id)
            if approved and organ is not None:
                self.start_task(
                    organ, ticket, f"已批准，{organ.display_name}开始处理。" if existing is None else "",
                    existing=existing,
                )
                b._save_context(ticket.session_id)
            elif existing is not None:
                b._set_attempt_row(existing, ticket, {"status": "cancelled", "summary": "续做已取消。"})
                result = OrganResult(
                    ticket.task_id, ticket.organ_id, False, "续做已取消。", baseline_approved=False, exit_code=-1,
                )
                decision = BrainReviewDecision(BrainReviewAction.DELIVER)
                b._finish_review(ticket, result, existing, decision, build_report(ticket, result, existing.organ_name, ""))
            else:
                b._loop.advance(ticket, "cancelled")
                item = ActiveTaskItem(
                    task_id=ticket.task_id,
                    organ_id=ticket.organ_id,
                    organ_name=organ.display_name if organ else "专员",
                    one_line_status="已取消",
                    request=ticket.user_request or ticket.instruction,
                    status="cancelled",
                    activity=["等待审批", "已取消"],
                    session_id=ticket.session_id,
                    request_id=ticket.request_id,
                    topic_id=ticket.topic_id,
                )
                b._task_state.recent_tasks.appendleft(item)
                self.emit_task_progress(item)
                reply_msg = f"已取消任务并记录你的意见：{feedback}" if feedback else "好的，任务已取消。"
                if ticket.session_id:
                    context = b._context(ticket.session_id)
                    if feedback:
                        context.desktop.append_turn(
                            "user", f"拒绝审批意见：{feedback}", topic_id=ticket.topic_id, request_id=ticket.request_id,
                        )
                    if b._session_state.context_epoch_mode == "on" and ticket.topic_id:
                        context.epoch.append_exchange(ticket.topic_id, "", reply_msg, request_id=ticket.request_id)
                    b._save_context(ticket.session_id)
                b._emit_reply(reply_msg, SignalLamp.YELLOW, extra={"task_id": task_id, **scope})
