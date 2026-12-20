"""Dynamic specialist outcome settlement and assignment recording helpers."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from human_agent.contracts import ActiveTaskItem, DynamicOrganSpec, OrganOutcome, OrganResult, OrganTicket
from human_agent.core.dynamic_organs import DynamicOrganManager, OrganPlasticityEngine, objective_memory_lesson

logger = logging.getLogger(__name__)


def remember_failed_attempt(
    manager: DynamicOrganManager | None,
    incomplete_attempts: dict[str, dict[str, tuple[OrganTicket, OrganResult]]],
    ticket: OrganTicket,
    result: OrganResult,
) -> None:
    if manager and OrganPlasticityEngine.is_success(ticket, result) is False:
        incomplete_attempts.setdefault(ticket.root_task_id or ticket.task_id, {})[ticket.organ_id] = (ticket, result)


def record_assignment(
    manager: DynamicOrganManager | None,
    ticket: OrganTicket,
    result: OrganResult,
    task: ActiveTaskItem,
    allow_success: bool,
) -> bool:
    if manager is None:
        return False
    attempts = [row for row in task.followup_timeline if row.get("organ_id") == ticket.organ_id]
    try:
        return manager.routing.record(
            ticket, result, allow_success=allow_success,
            duration_ms=sum(row.get("duration_ms", 0) for row in attempts) or result.duration_ms,
            steps=sum(row.get("steps_taken", 0) for row in attempts) or result.steps_taken,
        )
    except Exception:
        logger.exception("Could not save assignment history for %s", ticket.task_id)
        return False


def credit_dynamic(
    manager: DynamicOrganManager | None,
    all_dynamic_specs: Mapping[str, DynamicOrganSpec],
    ticket: OrganTicket,
    result: OrganResult,
    success: bool,
) -> bool:
    if result.approval_denied or result.baseline_approved is False or result.merge_approved is False:
        return False
    if manager is None or ticket.organ_id not in all_dynamic_specs:
        return False
    root = ticket.root_task_id or ticket.task_id
    try:
        return manager.record_outcome(OrganOutcome(
            root, ticket.organ_id, success, ticket.followup_round, result.spinal_violation,
        ), memory_lesson=objective_memory_lesson(ticket, result) if success else None) is not None
    except Exception:
        logger.exception("Could not persist specialist outcome: %s/%s", ticket.organ_id, root)
        return False


def settle_dynamic_attempts(
    manager: DynamicOrganManager | None,
    all_dynamic_specs: Mapping[str, DynamicOrganSpec],
    incomplete_attempts: dict[str, dict[str, tuple[OrganTicket, OrganResult]]],
    running_tickets: Mapping[str, Any],
    ticket: OrganTicket,
    result: OrganResult,
    task: ActiveTaskItem,
    *,
    allow_success: bool,
) -> tuple[str, str] | None:
    root = ticket.root_task_id or ticket.task_id
    failures = incomplete_attempts.pop(root, {})
    attempted = ticket.task_id in running_tickets
    final = OrganPlasticityEngine.is_success(ticket, result) if attempted else None
    if final is not None:
        failures.pop(ticket.organ_id, None)
    for original, outcome in failures.values():
        record_assignment(manager, original, outcome, task, False)
        credit_dynamic(manager, all_dynamic_specs, original, outcome, False)
    recorded = attempted and record_assignment(manager, ticket, result, task, allow_success)
    if final is not None and (not final or allow_success):
        if credit_dynamic(manager, all_dynamic_specs, ticket, result, final) and final:
            return ticket.organ_id, root
    if recorded and allow_success and result.success and not result.spinal_violation:
        return ticket.organ_id, root
    return None


def record_plan_specialists(
    manager: DynamicOrganManager | None,
    all_dynamic_specs: Mapping[str, DynamicOrganSpec],
    plan_id: str,
    evidence: list[tuple[OrganTicket, OrganResult]],
    result: OrganResult,
) -> None:
    if manager is None:
        return
    latest = {(ticket.organ_id, ticket.step_id): (ticket, step) for ticket, step in evidence}
    grouped: dict[str, list[tuple[bool, int, bool]]] = {}
    lessons: dict[str, list[str]] = {}
    for (organ_id, step_id), (ticket, step) in latest.items():
        if organ_id not in all_dynamic_specs:
            continue
        objective = OrganPlasticityEngine.is_success(ticket, step, plan_outcome=result)
        if objective is None:
            continue
        attempts = sum(original.organ_id == organ_id and original.step_id == step_id for original, _ in evidence)
        grouped.setdefault(organ_id, []).append((objective, max(0, attempts - 1), step.spinal_violation))
        if objective and (lesson := objective_memory_lesson(ticket, step, plan_outcome=result)):
            lessons.setdefault(organ_id, []).append(lesson)
    for organ_id, judgments in grouped.items():
        manager.record_outcome(OrganOutcome(
            plan_id, organ_id, all(item[0] for item in judgments), max(item[1] for item in judgments),
            any(item[2] for item in judgments),
        ), memory_lesson="；".join(dict.fromkeys(lessons.get(organ_id, [])))[:480] or None)
