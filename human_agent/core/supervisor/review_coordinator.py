"""Cohesive coordinator for specialist review, acceptance settlement, plasticity learning, and delivery."""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import nullcontext
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from human_agent.contracts import (
    ActiveTaskItem,
    BrainReviewAction,
    BrainReviewDecision,
    CLI_ORGAN_LABELS,
    EventKind,
    NeuralEvent,
    OrganReportPacket,
    OrganResult,
    OrganTicket,
    SignalLamp,
    has_internal_collaboration_path,
    sanitize_deliverable_text,
    utc_now_iso,
)
from human_agent.core.dynamic_organs import has_specialist_gap
from human_agent.core.goals import BudgetStop
from human_agent.ports import OrganResultReviewer

from .approval_helpers import DeferredOrganNotice
from .organ_review import (
    allowed_review_actions,
    approval_rejected,
    build_report,
    can_fast_deliver,
    continuation_ticket,
    ensure_valuable_delivery,
    fast_delivery_decision,
)

if TYPE_CHECKING:
    from .brain_loop import SupervisorBrain

_GENERAL_ORGANS = frozenset({*CLI_ORGAN_LABELS, "organ_acp", "organ_search_eyes", "organ_code_hands"})
logger = logging.getLogger(__name__)


def _scope(session_id: str | None, request_id: str | None) -> dict[str, str]:
    return {"session_id": session_id, "request_id": request_id} if session_id and request_id else {}


class ReviewCoordinator:
    """Encapsulates the post-execution review, settlement, learning, and delivery lifecycle."""

    def __init__(self, brain: SupervisorBrain) -> None:
        self._brain = brain

    async def review_and_finish(
        self, ticket: OrganTicket, result: OrganResult, task: ActiveTaskItem,
    ) -> None:
        b = self._brain
        try:
            actions, reason = allowed_review_actions(ticket, result)
            packet = build_report(
                ticket, result, task.organ_name, reason,
                user_style_hint=b._read_pinned_user_profile()[:400],
            )
            if (not ticket.goal_step and BrainReviewAction.HANDOFF_OTHER_ORGAN in actions and b.dynamic_organs
                    and b.dynamic_organs.auto_spawn != "off"):
                candidates = {
                    key for key, organ in b._organs.items()
                    if key != ticket.organ_id and key not in _GENERAL_ORGANS
                    and b._organ_availability(organ)["available"]
                }
                try:
                    trace = await asyncio.to_thread(
                        b._activator.activate, b._store, ticket.user_request, top_k=0,
                        organ_specs=b._all_dynamic_specs, rank_candidates=b._rank_experience,
                    )
                except Exception:
                    logger.exception("Could not check specialist coverage during review")
                else:
                    packet = replace(packet, allow_specialist_spawn=has_specialist_gap(
                        ticket.user_request, trace.organ_energies, candidates,
                    ))
            try:
                usage = (
                    b.goals.account(ticket.session_id, ticket.request_id)
                    if b.goals and ticket.goal_step
                    else nullcontext()
                )
                with usage:
                    if (b._fast_review_skip and BrainReviewAction.DELIVER in actions
                            and can_fast_deliver(ticket, result, packet)):
                        decision = fast_delivery_decision(packet)
                        reason = reason or "fast_path_verified"
                    else:
                        decision = await b.review_organ_result(packet, actions)
                    if (b.goals and ticket.goal_step and result.success and not result.needs_input
                            and not result.spinal_violation and result.exit_code == 0 and not approval_rejected(result)
                            and (decision.action == BrainReviewAction.DELIVER
                                 or ticket.stage_file and decision.action != BrainReviewAction.ASK_USER)):
                        await b.goals.scrutinize(ticket, result)
            except BudgetStop as exc:
                result.success = False
                result.one_line_summary = result.deliverable_text = str(exc)
                decision = BrainReviewDecision(BrainReviewAction.ASK_USER)
            if b._stopping or b._active_tasks.get(ticket.task_id) is not task:
                return
            if decision.action not in actions:
                decision = BrainReviewDecision(
                    BrainReviewAction.ASK_USER if result.needs_input and not reason else BrainReviewAction.DELIVER,
                )
            b._set_attempt_row(task, ticket, {
                "status": "rejected" if approval_rejected(result) else "needs_input" if result.needs_input
                else "completed" if result.success else "failed",
                "summary": packet.one_line_summary, "instruction": packet.followup_instruction,
                "review": decision.action.value, "reason": reason or decision.gap_reason[:240],
                "review_tokens": decision.review_tokens, "specialist_tokens": task.specialist_tokens,
                "duration_ms": result.duration_ms, "steps_taken": result.steps_taken,
            })
            if (not ticket.stage_file and (ticket.root_task_id or ticket.task_id) not in b._context(ticket.session_id).superseded_tasks
                    and decision.action in {BrainReviewAction.FOLLOWUP_SAME_ORGAN, BrainReviewAction.HANDOFF_OTHER_ORGAN}):
                if b._continue_organ_review(ticket, result, task, packet, decision):
                    return
            if (b.delivery and result.success and not ticket.limb_plan
                    and ticket.routing.get("delivery", {}).get("contract", {}).get("mode") == "enforce"
                    and any(p.endswith(".md") for p in ticket.routing["delivery"]["contract"]["targets"])):
                try:
                    publisher = b.goals.review.publisher if b.goals and b.goals.review else None
                    await asyncio.to_thread(b.delivery.check_rendering, ticket, result, publisher)
                except (ValueError, OSError):
                    logger.info("No verified Markdown snapshot for %s", ticket.task_id)
                if b._stopping or b._active_tasks.get(ticket.task_id) is not task:
                    return
            b._finish_review(ticket, result, task, decision, packet)
        finally:
            b._reviews.discard(ticket.task_id)
            b._running_tickets.pop(ticket.task_id, None)

    async def review_organ_result(
        self, packet: OrganReportPacket, allowed: frozenset[BrainReviewAction],
    ) -> BrainReviewDecision:
        b = self._brain
        fallback = BrainReviewDecision(
            BrainReviewAction.ASK_USER if allowed == {BrainReviewAction.ASK_USER} else BrainReviewAction.DELIVER,
        )
        if not isinstance(b._llm, OrganResultReviewer) or not getattr(b._llm, "review_enabled", True):
            return fallback
        candidates = [
            b._describe_candidate(organ) for organ in b._organs.values()
            if organ.organ_id != packet.organ_id and b._organ_availability(organ)["available"]
        ]
        try:
            decision = await asyncio.wait_for(
                b._llm.review_organ_result(packet, allowed, candidates), timeout=120,
            )
            if not isinstance(decision, BrainReviewDecision):
                raise ValueError("Invalid specialist review decision")
            return decision
        except BudgetStop:
            raise
        except Exception:
            logger.warning("Specialist review fell back for %s", packet.organ_id, exc_info=True)
            return fallback

    def continue_organ_review(
        self, ticket: OrganTicket, result: OrganResult, task: ActiveTaskItem, packet: OrganReportPacket,
        decision: BrainReviewDecision,
    ) -> bool:
        b = self._brain
        same = decision.action == BrainReviewAction.FOLLOWUP_SAME_ORGAN
        target = ticket.organ_id if same else decision.target_organ
        organ = b._organs.get(target or "")
        instruction = (decision.followup_instruction or "").strip()[:4000]
        propose = not ticket.goal_step and not same and packet.allow_specialist_spawn and decision.spawn_specialist is not None
        if propose and organ is None:
            organ = b._fallback_organ(ticket.expected_result, ticket.read_only)
        if (not instruction or not organ or not b._organ_availability(organ)["available"]
                or (not same and organ.organ_id == ticket.organ_id and not propose)):
            task.followup_timeline[-1].update(review="deliver", reason="续做指令或目标专员不可用")
            return False
        can_run = b._supports_expected_result(organ, ticket.expected_result)
        if not can_run and not propose:
            task.followup_timeline[-1].update(review="deliver", reason="目标专员没有工单所需权限")
            return False
        retry = continuation_ticket(
            ticket, result, packet, task_id=f"task_{uuid.uuid4().hex[:16]}", target_organ=organ.organ_id,
            skill_doc_path=organ.skill_doc_path, instruction=instruction, handoff=not same,
        )
        retry = replace(retry, require_isolated_write=True)
        if propose and decision.spawn_specialist is not None:
            if b._dispatch_trial(decision.spawn_specialist, retry, organ, existing=task):
                b._remember_failed_attempt(ticket, result)
                b._cleanup_review_checkout(result)
                b._active_tasks.pop(ticket.task_id, None)
                return True
            if organ.organ_id == ticket.organ_id or not can_run:
                task.followup_timeline[-1].update(review="deliver", reason="试用专员不可用")
                return False
        if organ.organ_id == "organ_search_eyes":
            retry = replace(retry, read_only=True)
        b._dispatch_or_hold(organ, retry, "", "", ticket.request_id, existing=task)
        b._remember_failed_attempt(ticket, result)
        if not same:
            b._cleanup_review_checkout(result)
        b._active_tasks.pop(ticket.task_id, None)
        return True

    def learn_organ_result(self, ticket: OrganTicket, result: OrganResult) -> None:
        b = self._brain
        try:
            updated = b._plasticity.assess_delivery(b._store, ticket, result, project_key=b._learning_scope)
        except Exception:
            logger.exception("Could not settle verified habit evidence for %s", ticket.task_id)
            return
        if updated:
            b._bus.emit_nowait(NeuralEvent(
                EventKind.SYNAPSE_UPDATED, SignalLamp.GREEN, "plasticity",
                {"reason": "habit_evidence",
                 "updated_synapses": [edge.to_dict() for edge in updated]},
            ))

    def finish_review(
        self, ticket: OrganTicket, result: OrganResult, task: ActiveTaskItem, decision: BrainReviewDecision,
        packet: OrganReportPacket,
    ) -> None:
        b = self._brain
        b._active_tasks.pop(ticket.task_id, None)
        ask = decision.action == BrainReviewAction.ASK_USER and not approval_rejected(result)
        task.status = (
            "cancelled" if result.baseline_approved is False else "rejected" if result.merge_approved is False
            else "needs_input" if ask else "completed" if result.success else "rejected" if result.approval_denied
            else "failed"
        )
        task.one_line_status = result.one_line_summary
        context = b._context(ticket.session_id)
        root_id = ticket.root_task_id or ticket.task_id
        acceptance_message = ""
        failed_regression = (
            ticket.requirements.get("regression_required") and result.regression_readback is not None
            and ticket.organ_id == "organ_code_hands" and not result.success
            and result.verification_passed is False and result.exit_code == 1
        )
        completed = (result.success and result.exit_code == 0
                     and result.verification_exit_code in (None, 0) and result.verification_passed is not False)
        if (b.goals and ticket.requirements and not ask and root_id not in context.superseded_tasks
                and not result.spinal_violation and not result.needs_input and not approval_rejected(result)
                and (completed or failed_regression)):
            try:
                task.acceptance = b.goals.assess(ticket, result)
            except Exception as exc:
                logger.exception("Independent review stopped for %s", root_id)
                detail = str(exc) if isinstance(exc, ValueError) else "验收服务不可用，请核对已有文件。"
                task.acceptance = {"outcome": "unknown", "root": root_id, "checks": [
                    {"key": "publication", "status": "unknown", "detail": detail}]}
            outcome = task.acceptance["outcome"]
            result.acceptance_outcome = outcome
            if ticket.goal_step:
                task.goal_check = {"passed": "verified", "failed": "mismatch", "unknown": "review"}[outcome]
            if outcome == "failed":
                result.learning_outcome = False
                task.status = "failed"
            if ticket.stage_file:
                if task.acceptance.get("published"):
                    task.artifact_paths = list(result.artifact_paths)
                else:
                    result.artifact_paths = []
                    result.file_readback = None
            if outcome != "passed":
                reason = next(c["detail"] for c in task.acceptance["checks"] if c["status"] != "passed")
                prefix = "验收未通过。" if outcome == "failed" else "需要复核。"
                acceptance_message = prefix + reason
                if ticket.stage_file and not task.acceptance.get("published"):
                    acceptance_message += "未发布临时副本。请核对材料后调整计划。"
                elif outcome == "unknown" and (result.artifact_paths or ticket.requirements.get("kind") == "review"):
                    task.acceptance["manual_review"] = True
                task.one_line_status = task.final_text = acceptance_message
            elif ticket.stage_file:
                action = "已修订并重新核对" if task.acceptance.get("corrected") else "已生成并核对"
                acceptance_message = f"{action} {ticket.requirements['artifact']}，{len(task.acceptance['checks'])} 项验收通过。"
                task.one_line_status = task.final_text = acceptance_message
                result.one_line_summary = result.deliverable_text = acceptance_message
            task.skill_match = ticket.routing.get("skill_match", {})
        elif b.goals and ticket.goal_step:
            try:
                task.goal_check = b.goals.check(ticket, result, superseded=root_id in context.superseded_tasks)
            except Exception:
                logger.exception("Cannot verify goal step for %s", root_id)
                task.goal_check = "failed"
        if b.delivery and ticket.routing.get("delivery"):
            enforced = ticket.routing["delivery"]["contract"]["mode"] == "enforce"
            try:
                if root_id in context.superseded_tasks or ask:
                    b.delivery.stop(ticket)
                    audit = {"outcome": "unknown", "checks": [{"key": "review", "status": "unknown",
                             "detail": "任务已变更或需要补充材料。"}]}
                else:
                    audit = b.delivery.finish(ticket, result, task.acceptance)
            except Exception:
                logger.exception("Delivery stopped for %s", root_id)
                audit = {"outcome": "unknown", "checks": [{"key": "publication", "status": "unknown",
                       "detail": "无法确认交付版本，请核对现有结果。"}]}
            if enforced:
                task.acceptance = audit
                result.acceptance_outcome = audit["outcome"]
                if ticket.expected_result == "file":
                    task.artifact_paths = ([f["path"] for f in audit.get("manifest", [])]
                                           if not audit.get("published") else list(result.artifact_paths))
                    result.artifact_paths = list(task.artifact_paths)
                    if audit["outcome"] == "passed":
                        task.final_text = result.deliverable_text or result.one_line_summary
                if audit["outcome"] != "passed":
                    result.learning_outcome = False
                    if task.status == "completed":
                        task.status = "failed" if audit["outcome"] == "failed" else "needs_input"
                    if not ask and not approval_rejected(result):
                        issue = next((c["detail"] for c in audit["checks"] if c["status"] != "passed"), "请核对交付物。")
                        acceptance_message = "未完成验收。" + issue
                        task.final_text = task.one_line_status = acceptance_message
                        result.success = False
                elif ticket.limb_plan and ticket.limb_plan.document_plan:
                    acceptance_message = result.deliverable_text
        b._recent_tasks.appendleft(task)
        b._emit_task_progress(task)
        if root_id in context.superseded_tasks:
            b._incomplete_attempts.pop(root_id, None)
            # Keep the result on the original task, outside the revised conversation.
            b._cleanup_review_checkout(result)
            return
        accepted = (not ask and result.acceptance_outcome in ("", "passed")
                    and (not ticket.goal_step or task.goal_check == "verified"))
        if task.goal_check == "mismatch":
            result = replace(result, learning_outcome=False)
        credit = b._settle_dynamic_attempts(ticket, result, task, allow_success=accepted)
        if accepted and decision.action == BrainReviewAction.DELIVER:
            b._learn_organ_result(ticket, result)
        if not ticket.goal_step and ask and ticket.organ_id in b._organs and (
            result.cli_session_id or result.worktree or ticket.organ_id in b._dynamic_specs
        ):
            context.pending_cli_topics[ticket.topic_id] = replace(
                ticket, cli_session_id=result.cli_session_id,
                worktree=None if result.success and result.merge_approved is True else result.worktree,
                worktree_base_ref=None if result.success and result.merge_approved is True else ticket.worktree_base_ref,
                worktree_key=ticket.worktree_key or ticket.task_id,
            )
            if len(context.pending_cli_topics) > 8:
                context.pending_cli_topics.pop(next(iter(context.pending_cli_topics)))
        elif not ask:
            b._cleanup_review_checkout(result)
        message = decision.user_reply.strip()[:4000]
        if approval_rejected(result):
            message = "这项操作未获批准，已停止自动续做。"
            if result.success:
                message += packet.one_line_summary
        elif not message:
            message = packet.deliverable_text or result.command_summary or result.one_line_summary or (
                "请提供完成任务所需的材料。" if ask else "任务未取得可交付结果。"
            )
        if not approval_rejected(result) and not ask:
            facts: list[str] = []
            if packet.stop_reason and (not result.success or not packet.deliverable_text):
                facts.append(packet.stop_reason)
            if result.verification_passed is False:
                facts.append("验收未通过")
            elif result.merge_approved is True and not result.success:
                facts.append("合并未完成")
            elif result.spinal_violation:
                facts.append("任务已被安全规则拦截")
            elif not result.success and decision.user_reply:
                facts.append("任务未完成")
            if facts:
                summary = result.command_summary or packet.one_line_summary
                message = "。".join([*facts, *([summary] if summary and not any(summary.startswith(fact) for fact in facts) else [])])
                if not message.endswith(("。", "！", "？", ".", "!", "?")):
                    message += "。"
                if (
                    not result.spinal_violation
                    and not approval_rejected(result)
                    and result.merge_approved is not True
                    and result.deliverable_text
                    and not has_internal_collaboration_path(result.deliverable_text)
                ):
                    detail = sanitize_deliverable_text(result.deliverable_text)
                    if detail and detail != summary:
                        message = f"{message}\n\n{detail}"[:4000]
            elif result.success and packet.deliverable_text:
                message = ensure_valuable_delivery(message, packet)[:4000]
        if acceptance_message:
            message = acceptance_message
        uses_specialist_memory = ticket.organ_id in b._all_dynamic_specs or (
            ticket.limb_plan is not None and any(step.organ_id in b._all_dynamic_specs for step in ticket.limb_plan.steps)
        )
        if not uses_specialist_memory and not ticket.goal_step and (not task.acceptance or accepted or ask):
            b._schedule_memory_ingest(
                session_id=ticket.session_id,
                topic_id=ticket.topic_id,
                user_text=ticket.user_request or ticket.instruction,
                assistant_text=message,
                artifact_paths=list(result.artifact_paths) if accepted else [],
                episode_id=f"ep_{ticket.request_id}" if ticket.request_id else None,
            )
        b._deliver_organ_result({
            "session_id": ticket.session_id, "request_id": ticket.request_id, "topic_id": ticket.topic_id,
            "peer_id": ticket.peer_id, "peer_capability": ticket.peer_capability, "task_id": task.task_id,
        }, replace(result, needs_input=ask, lamp=SignalLamp.RED if packet.stop_reason == "连续两轮出现同一错误"
                   else result.lamp), message, credit=credit, safe_history=(
            packet.one_line_summary if not decision.user_reply and (
                result.command_summary or ticket.expected_result in {"command", "tests"}
            ) else None
        ))
        if accepted or not result.success or ask or task.acceptance:
            b._reflect_result(ticket, result, ask=ask)
            if ticket.routing.get("skill_match"):
                task.skill_match = ticket.routing["skill_match"]
                b._emit_task_progress(task)
        if getattr(b, "_shadow_observer", None) is not None and not ask:
            checks = (task.acceptance or {}).get("checks") or ()
            failed_keys = [
                str(c.get("key")) for c in checks if isinstance(c, dict) and c.get("status") == "failed" and c.get("key")
            ]
            b._shadow_observer.observe(
                root_task_id=root_id,
                session_id=ticket.session_id or "",
                task_kind=ticket.expected_result,
                organ_id=ticket.organ_id,
                first_pass=bool(accepted and not ticket.followup_round and not failed_keys),
                failed_check_keys=failed_keys,
                duration_ms=float(result.duration_ms or 0.0),
                intuition_item_ids=ticket.routing.get("intuition_item_ids") or (),
            )

    def note_visible_organ_result(
        self, session_id: str | None, topic_id: str | None, credit: tuple[str, str] | None,
    ) -> None:
        b = self._brain
        if topic_id is None:
            return
        outcomes = b._context(session_id).last_dynamic_pass
        if credit is None:
            outcomes.pop(topic_id, None)
        else:
            outcomes[topic_id] = credit
            if len(outcomes) > 8:
                outcomes.pop(next(iter(outcomes)))
        b._save_context(session_id)

    def deliver_organ_result(
        self, payload: dict[str, Any], result: OrganResult, message: str, *, safe_history: str | None = None,
        credit: tuple[str, str] | None = None,
    ) -> None:
        b = self._brain
        session_id = payload.get("session_id")
        context = b._context(session_id)
        topic = payload.get("topic_id")
        request_id = payload.get("request_id") or payload.get("task", {}).get("request_id")
        history_text = safe_history or message
        context.desktop.append_turn("assistant", history_text, topic_id=topic, request_id=request_id)
        if b._context_epoch_mode == "on" and isinstance(topic, str) and history_text:
            context.epoch.append_exchange(topic, "", history_text, request_id=request_id)
        if result.needs_input and isinstance(topic, str):
            context.desktop.note_missing_input(topic)
        if isinstance(topic, str) and (peer_id := payload.get("peer_id")):
            if result.needs_input:
                context.pending_peer_topics[topic] = (peer_id, payload["peer_capability"])
                if len(context.pending_peer_topics) > 8:
                    context.pending_peer_topics.pop(next(iter(context.pending_peer_topics)))
            else:
                context.pending_peer_topics.pop(topic, None)
        b._save_context(session_id)
        extra = {"task_id": payload.get("task_id", result.task_id), **_scope(session_id, request_id)}
        lamp = SignalLamp.RED if result.spinal_violation else SignalLamp.YELLOW if approval_rejected(result) else result.lamp
        busy = b._conversation_busy(session_id)
        if lamp == SignalLamp.YELLOW and (b._focus_dnd_mode or busy) and not result.needs_input:
            b._deferred_yellow_notices.append(DeferredOrganNotice(message, extra, topic, credit))
        elif lamp != SignalLamp.GREEN or result.needs_input:
            b._note_visible_organ_result(session_id, topic, credit)
            b._emit_reply(message, lamp, extra=extra)
