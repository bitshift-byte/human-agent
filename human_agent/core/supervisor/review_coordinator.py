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
    trace_span,
    utc_now_iso,
)
from human_agent.core.cognition import ExperienceLedger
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
    runtime_failure_reply,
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
        with trace_span(ticket.trace_id or None, ticket.span_id or None):
            await self._review_and_finish_impl(ticket, result, task)

    async def _review_and_finish_impl(
        self, ticket: OrganTicket, result: OrganResult, task: ActiveTaskItem,
    ) -> None:
        b = self._brain
        semantic = None
        try:
            actions, reason = allowed_review_actions(ticket, result)
            packet = build_report(
                ticket, result, task.organ_name, reason,
                user_style_hint=b._read_pinned_user_profile()[:400],
            )
            if (not ticket.goal_step and BrainReviewAction.HANDOFF_OTHER_ORGAN in actions and b.dynamic_organs
                    and b.dynamic_organs.auto_spawn != "off"):
                candidates = {
                    key for key, organ in b._organ_state.organs.items()
                    if key != ticket.organ_id and key not in _GENERAL_ORGANS
                    and b._organ_availability(organ)["available"]
                }
                try:
                    trace = await asyncio.to_thread(
                        b._activator.activate, b._store, ticket.user_request, top_k=0,
                        organ_specs=b._organ_state.all_dynamic_specs, rank_candidates=b._rank_experience,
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
                    if (b._policy_state.fast_review_skip and BrainReviewAction.DELIVER in actions
                            and can_fast_deliver(ticket, result, packet)):
                        decision = fast_delivery_decision(packet)
                        reason = reason or "fast_path_verified"
                    else:
                        decision = await b.review_organ_result(packet, actions)
                    if (b.goals and ticket.goal_step and result.success and not result.needs_input
                            and not result.spinal_violation and result.exit_code == 0 and not approval_rejected(result)
                            and (decision.action == BrainReviewAction.DELIVER
                                 or ticket.stage_file and decision.action != BrainReviewAction.ASK_USER)):
                        semantic = await b.goals.scrutinize(ticket, result)
            except BudgetStop as exc:
                result.success = False
                result.one_line_summary = result.deliverable_text = str(exc)
                decision = BrainReviewDecision(BrainReviewAction.ASK_USER)
            if b._stopping or b._task_state.active_tasks.get(ticket.task_id) is not task:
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
            if (not ticket.stage_file and (ticket.root_task_id or ticket.task_id)
                    not in b._context(ticket.session_id).superseded_tasks):
                if decision.action in {BrainReviewAction.FOLLOWUP_SAME_ORGAN, BrainReviewAction.HANDOFF_OTHER_ORGAN}:
                    if b._continue_organ_review(ticket, result, task, packet, decision):
                        return
                # An unavailable handoff, empty instruction or failed reviewer must not strand a read-only search.
                if (result.runtime_failure == "retrieval_loop" and not ticket.followup_round
                        and BrainReviewAction.FOLLOWUP_SAME_ORGAN in actions
                        and ticket.organ_id == "organ_search_eyes" and ticket.expected_result in {"inspect", "file"}
                        and not ticket.goal_step and not result.artifact_paths):
                    decision = BrainReviewDecision(
                        BrainReviewAction.FOLLOWUP_SAME_ORGAN,
                        followup_instruction=(
                            "先直接读取已指定的材料。若没有明确路径，先列出相关目录，再选取最相关的原文逐份核对。"
                            "不要重复相同的搜索。依据已核实的内容完成原任务，确实缺少材料时只说明缺哪一份。\n"
                            + ticket.instruction
                        ),
                    )
                    task.followup_timeline[-1].update(review=decision.action.value, reason="改用目录定位并直接核对原文")
                    if b._continue_organ_review(ticket, result, task, packet, decision):
                        return
            if (b.acceptance_pipeline is not None and not ticket.goal_step and result.success
                    and not result.needs_input and not result.spinal_violation and not approval_rejected(result)
                    and not result.runtime_failure and decision.action == BrainReviewAction.DELIVER
                    and not (ticket.limb_plan and ticket.limb_plan.document_plan)
                    and not ticket.stage_file):
                src_digests: dict[str, str] = {}
                for path, digest in (ticket.routing.get("delivery", {}).get("contract", {}).get("inputs") or {}).items():
                    if path and digest:
                        src_digests[path] = digest
                for s in ticket.requirements.get("sources", ()):
                    if s.get("path") and s.get("digest"):
                        src_digests[s["path"]] = s["digest"]
                receipt = await b.acceptance_pipeline.evaluate(ticket, result, source_digests=src_digests or None)
                if b._stopping or b._task_state.active_tasks.get(ticket.task_id) is not task:
                    return
                if (receipt.outcome == "failed" and receipt.repair_hint and ticket.followup_round == 0
                        and any(item.layer == "semantic" and item.status == "failed" and item.evidence for item in receipt.items)
                        and BrainReviewAction.FOLLOWUP_SAME_ORGAN in actions and not ticket.limb_plan):
                    repair_decision = BrainReviewDecision(
                        BrainReviewAction.FOLLOWUP_SAME_ORGAN,
                        followup_instruction=b.acceptance_pipeline.build_repair_instruction(ticket, receipt),
                        gap_reason="acceptance_repair",
                    )
                    task.followup_timeline[-1].update(review="followup_same_organ", reason="独立验证眼发现问题，发起靶向自修")
                    if b._continue_organ_review(ticket, result, task, packet, repair_decision):
                        return
                if ticket.followup_round > 0 and receipt.outcome == "passed":
                    receipt = replace(receipt, corrected=True, repair_count=ticket.followup_round)
                task.acceptance = receipt.to_audit_dict()
                result.acceptance_outcome = receipt.outcome
            self.finish_review(ticket, result, task, decision, packet, semantic=semantic)
        finally:
            b._task_state.reviews.discard(ticket.task_id)
            b._task_state.running_tickets.pop(ticket.task_id, None)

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
            b._describe_candidate(organ) for organ in b._organ_state.organs.values()
            if organ.organ_id != packet.organ_id and b._organ_availability(organ)["available"]
            and b._supports_expected_result(organ, packet.expected_result)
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
        organ = b._organ_state.organs.get(target or "")
        instruction = (decision.followup_instruction or "").strip()[:4000]
        propose = not ticket.goal_step and not same and packet.allow_specialist_spawn and decision.spawn_specialist is not None
        if propose and organ is None:
            organ = b._fallback_organ(ticket.expected_result, ticket.read_only)
        if (not instruction or not organ or not b._organ_availability(organ)["available"]
                or (not same and organ.organ_id == ticket.organ_id and not propose)):
            task.followup_timeline[-1].update(review="deliver", reason="续做指令或目标专员不可用")
            return False
        # The original report writer can resume its own scoped artifact, never a new engineering handoff.
        repair_file_in_place = (
            same and ticket.expected_result == "file" and not ticket.read_only
            and not ticket.require_isolated_write and not ticket.worktree and not ticket.defer_merge_approval
            and decision.gap_reason == "acceptance_repair"
        )
        resume_report = repair_file_in_place or (
            same and ticket.organ_id == "organ_search_eyes" and ticket.expected_result == "file"
            and result.runtime_failure == "retrieval_loop" and not ticket.read_only and not ticket.require_isolated_write
            and not ticket.worktree and not ticket.defer_merge_approval
        )
        can_run = resume_report or b._supports_expected_result(organ, ticket.expected_result)
        if not can_run and not propose:
            task.followup_timeline[-1].update(review="deliver", reason="目标专员没有工单所需权限")
            return False
        retry = continuation_ticket(
            ticket, result, packet, task_id=f"task_{uuid.uuid4().hex[:16]}", target_organ=organ.organ_id,
            skill_doc_path=organ.skill_doc_path, instruction=instruction, handoff=not same,
        )
        if resume_report:
            contract = ticket.routing.get("delivery", {}).get("contract", {})
            paths = list(dict.fromkeys([
                *result.artifact_paths,
                *ticket.scope_paths,
            ])) or contract.get("targets") or contract.get("target_dirs") or ["data/artifacts/"]
            retry = replace(retry, scope_paths=list(paths))
        else:
            retry = replace(retry, require_isolated_write=True)
        if propose and decision.spawn_specialist is not None:
            if b._dispatch_trial(decision.spawn_specialist, retry, organ, existing=task):
                b._remember_failed_attempt(ticket, result)
                b._cleanup_review_checkout(result)
                b._task_state.active_tasks.pop(ticket.task_id, None)
                return True
            if organ.organ_id == ticket.organ_id or not can_run:
                task.followup_timeline[-1].update(review="deliver", reason="试用专员不可用")
                return False
        if organ.organ_id == "organ_search_eyes" and not resume_report:
            retry = replace(retry, read_only=True)
        b._dispatch_or_hold(organ, retry, "", "", ticket.request_id, existing=task)
        b._remember_failed_attempt(ticket, result)
        if not same:
            b._cleanup_review_checkout(result)
        b._task_state.active_tasks.pop(ticket.task_id, None)
        return True

    def learn_organ_result(
        self, ticket: OrganTicket, result: OrganResult, *, acceptance_audit: dict | None = None,
    ) -> None:
        b = self._brain
        try:
            updated = b._plasticity.assess_delivery(
                b._store, ticket, result, project_key=b._learning_scope, acceptance_audit=acceptance_audit,
            )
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
        packet: OrganReportPacket, *, semantic: dict | None = None,
    ) -> None:
        b = self._brain
        b._task_state.active_tasks.pop(ticket.task_id, None)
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
        if (b.goals and ticket.goal_step and ticket.requirements and not ask and root_id not in context.superseded_tasks
                and not result.spinal_violation and not result.needs_input and not approval_rejected(result)
                and (completed or failed_regression)):
            try:
                task.acceptance = b.goals.assess(ticket, result, semantic=semantic)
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
                elif outcome == "unknown":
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
        pipeline_audit = task.acceptance if isinstance(task.acceptance, dict) and "tier" in task.acceptance else None
        # When a delivery journal exists it must settle this very receipt, not
        # discard it and let a successful write stand in for content review.
        if pipeline_audit is not None and not (b.delivery and ticket.routing.get("delivery")):
            if root_id not in context.superseded_tasks and not ask:
                result.acceptance_outcome = pipeline_audit["outcome"]
                if pipeline_audit["outcome"] == "failed":
                    result.learning_outcome = False
                    if task.status == "completed":
                        task.status = "failed"
                    if not approval_rejected(result):
                        issue = next((c["detail"] for c in pipeline_audit.get("checks", ()) if c.get("status") == "failed"), "请核对交付物。")
                        acceptance_message = "未完成验收。" + issue
                        task.final_text = task.one_line_status = acceptance_message
                        result.success = False
                elif pipeline_audit["outcome"] == "unknown":
                    result.learning_outcome = False
                    task.acceptance["manual_review"] = True
                    task.artifact_paths = list(result.artifact_paths)
                    # A status-only read or peer call can finish without making a
                    # verified content claim. Keep the streamed activity and withhold credit.
                    receipt_only = (ticket.expected_result == "inspect" and not ticket.acceptance_criteria
                                    and not result.artifact_paths and not result.deliverable_text
                                    and not ticket.routing.get("verification_contract"))
                    if not receipt_only:
                        task.status = "needs_input"
                        issue = next((c["detail"] for c in pipeline_audit["checks"] if c["status"] == "unknown"),
                                     "无法确认全部要求。")
                        # Preserve the specialist's actual answer on unknown (non-failing) review so transient
                        # judge timeouts/gaps never destroy valid deliverables, while transparently flagging manual review.
                        base_body = (result.deliverable_text or result.one_line_summary or "").strip()
                        if base_body and not ticket.stage_file:
                            acceptance_message = f"{base_body}\n\n> 待人工验收：{issue}"
                        else:
                            acceptance_message = "待人工验收。" + issue
                        task.final_text = acceptance_message
                        task.one_line_status = "待人工验收。" + issue
                elif ticket.expected_result == "file":
                    task.artifact_paths = list(result.artifact_paths)
                    task.final_text = result.deliverable_text or result.one_line_summary
        elif b.delivery and ticket.routing.get("delivery"):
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
            if enforced or pipeline_audit is not None:
                task.acceptance = audit
                result.acceptance_outcome = audit["outcome"]
                if ticket.expected_result == "file":
                    if audit["outcome"] == "unknown" and not ticket.stage_file:
                        audit["manual_review"] = True
                        task.artifact_paths = list(result.artifact_paths)
                    else:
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
                        if result.spinal_violation:
                            acceptance_message = (
                                issue if issue.startswith(("安全规则已拦截", "任务已被安全规则拦截"))
                                else f"安全规则已拦截：{issue}"
                            )
                        else:
                            prefix = "待人工验收。" if audit["outcome"] == "unknown" else "未完成验收。"
                            acceptance_message = prefix + issue
                        task.final_text = task.one_line_status = acceptance_message
                        result.success = False
                elif ticket.limb_plan and ticket.limb_plan.document_plan:
                    acceptance_message = result.deliverable_text
        # The audit and attempt log keep the diagnostic. Only the task outcome goes to chat and memory.
        failure_reply = runtime_failure_reply(result, ticket.expected_result)
        if failure_reply:
            task.final_text = task.one_line_status = failure_reply
            acceptance_message = failure_reply
        obsolete = root_id in context.superseded_tasks
        experience = ExperienceLedger.review(ticket, result, task.acceptance or {}, blocked=ask or obsolete)
        task.routing = {**task.routing, "experience": experience}
        if not obsolete:
            b._loop.advance(ticket, task.status, outcome=experience["outcome"],
                            first_pass=experience["first_pass"], missing="materials" if ask else "")
        b._task_state.recent_tasks.appendleft(task)
        b._emit_task_progress(task)
        if root_id in context.superseded_tasks:
            b._task_state.incomplete_attempts.pop(root_id, None)
            # Keep the result on the original task, outside the revised conversation.
            b._cleanup_review_checkout(result)
            return
        accepted = (not ask and not failure_reply and result.acceptance_outcome in ("", "passed")
                    and (not ticket.goal_step or task.goal_check == "verified"))
        if task.goal_check == "mismatch":
            result = replace(result, learning_outcome=False)
        credit = b._settle_dynamic_attempts(ticket, result, task, allow_success=accepted)
        if accepted and decision.action == BrainReviewAction.DELIVER:
            b._learn_organ_result(ticket, result, acceptance_audit=task.acceptance)
        if not ticket.goal_step and ask and ticket.organ_id in b._organ_state.organs and (
            result.cli_session_id or result.worktree or ticket.organ_id in b._organ_state.dynamic_specs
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
        uses_specialist_memory = ticket.organ_id in b._organ_state.all_dynamic_specs or (
            ticket.limb_plan is not None and any(step.organ_id in b._organ_state.all_dynamic_specs for step in ticket.limb_plan.steps)
        )
        if not uses_specialist_memory and not ticket.goal_step and (not task.acceptance or accepted or ask):
            objective_ok: bool | None = (
                result.learning_outcome
                if isinstance(result.learning_outcome, bool)
                else (
                    True if accepted else (
                        False if (not result.success or result.verification_passed is False or result.approval_denied or result.spinal_violation)
                        else (result.verification_passed if isinstance(result.verification_passed, bool) else None)
                    )
                )
            )
            actor_id = f"actor:peer:{ticket.peer_id}" if ticket.peer_id else ticket.organ_id
            b._schedule_memory_ingest(
                session_id=ticket.session_id,
                topic_id=ticket.topic_id,
                user_text=ticket.user_request or ticket.instruction,
                assistant_text=message,
                artifact_paths=list(result.artifact_paths) if accepted else [],
                episode_id=f"ep_{ticket.request_id}" if ticket.request_id else None,
                source_kind="peer_result" if ticket.peer_id else "organ_result",
                actor_id=actor_id,
                objective_success=objective_ok,
            )
        b._deliver_organ_result({
            "session_id": ticket.session_id, "request_id": ticket.request_id, "topic_id": ticket.topic_id,
            "peer_id": ticket.peer_id, "peer_capability": ticket.peer_capability, "task_id": task.task_id,
        }, replace(result, needs_input=ask, lamp=SignalLamp.RED if packet.stop_reason == "连续两轮出现同一错误"
                   else result.lamp), message, credit=credit, safe_history=(
            packet.one_line_summary if not failure_reply and not decision.user_reply and (
                result.command_summary or ticket.expected_result in {"command", "tests"}
            ) else None
        ))
        if accepted or not result.success or ask or task.acceptance:
            evidence = b._plasticity.reviewed_habits(task.acceptance)
            b._reflect_result(ticket, replace(result, reviewed_habits=evidence), ask=ask)
            if ticket.routing.get("skill_match"):
                task.skill_match = ticket.routing["skill_match"]
                b._emit_task_progress(task)
        if b._shadow_observer is not None and experience["first_pass"] is not None:
            try:
                b._shadow_observer.observe(
                    root_task_id=root_id,
                    session_id=ticket.session_id or "",
                    task_kind=ticket.expected_result,
                    organ_id=ticket.organ_id,
                    first_pass=experience["first_pass"],
                    failed_check_keys=experience["first_failed"],
                    duration_ms=float(experience["duration_ms"]),
                    intuition_item_ids=experience["hints"],
                )
            except Exception:
                logger.exception("Cannot save shadow metrics for %s", root_id)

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
        if lamp == SignalLamp.YELLOW and (b._policy_state.focus_dnd_mode or busy) and not result.needs_input:
            b._policy_state.deferred_yellow_notices.append(DeferredOrganNotice(message, extra, topic, credit))
        elif lamp != SignalLamp.GREEN or result.needs_input:
            b._note_visible_organ_result(session_id, topic, credit)
            b._emit_reply(message, lamp, extra=extra)
