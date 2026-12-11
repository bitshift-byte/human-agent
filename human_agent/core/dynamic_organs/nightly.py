"""Pure nightly aging and comparison rules for dynamic specialists."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, tzinfo

from human_agent.contracts import DynamicOrganSpec, OrganLifecycleStatus, OrganOrigin, OrganResult, OrganTicket

from .plasticity import OrganPlasticityEngine

Status = OrganLifecycleStatus


def objective_memory_lesson(
    ticket: OrganTicket, result: OrganResult, *, plan_outcome: OrganResult | None = None,
) -> str | None:
    """Summarize verified activity using the work order and program-owned receipts."""
    if OrganPlasticityEngine.is_success(ticket, result, plan_outcome=plan_outcome) is not True:
        return None
    approved_merge = (plan_outcome or result).merge_approved is True and bool(result.commit_sha and result.changed_files)
    verified = result.verification_passed is True
    command_passed = ticket.expected_result in {"command", "tests"} and result.learning_outcome is True
    if not (verified or approved_merge or command_passed):
        return None
    details = ["工单 " + " ".join(ticket.instruction.split())[:180]]
    if verified or command_passed:
        details.append("验收通过" + (f"（{' '.join(ticket.verify_command.split())[:120]}）" if ticket.verify_command else ""))
    if approved_merge:
        details.append("批准合并，涉及 " + "、".join(result.changed_files[:4])[:180])
    return "。".join(details)[:480]


def _local_day(timestamp: str, zone: tzinfo) -> date:
    return datetime.fromisoformat(timestamp).astimezone(zone).date()


def age_specialist(spec: DynamicOrganSpec, night: date, now: str, zone: tzinfo) -> tuple[DynamicOrganSpec, str]:
    key = night.isoformat()
    if spec.pinned or spec.origin == OrganOrigin.BUILTIN or (spec.last_decay_night or "") >= key:
        return spec, ""
    updated = replace(spec, updated_at=now, last_decay_night=key)
    if spec.status == Status.TRIAL and spec.success_streak == 0 and _local_day(spec.created_at, zone) < night:
        updated.weight = round(spec.weight * 0.85, 4)
        if updated.weight < 0.48:
            return retire_specialist(updated, now, "trial_decay"), "淘汰"
        return updated, "衰减"
    if spec.status == Status.ACTIVE and (night - _local_day(spec.last_used_at or spec.created_at, zone)).days >= 14:
        updated.weight = round(spec.weight * 0.95, 4)
        if updated.weight < 0.45:
            updated.status, updated.dormant_at = Status.DORMANT, now
            return updated, "休眠"
        return updated, "衰减"
    if spec.status == Status.DORMANT and (night - _local_day(spec.dormant_at or spec.updated_at, zone)).days >= 30:
        return retire_specialist(updated, now, "dormant_archive"), "归档"
    return spec, ""


def retire_specialist(spec: DynamicOrganSpec, now: str, reason: str) -> DynamicOrganSpec:
    return replace(spec, status=Status.RETIRED, retired_at=now, retired_reason=reason, dormant_at=None, updated_at=now)


def specialist_rank(spec: DynamicOrganSpec) -> tuple[bool, bool, float, int, str, str]:
    return spec.pinned, spec.status == Status.ACTIVE, spec.weight, spec.total_passed, spec.last_used_at or "", spec.organ_id


def duplicate_specialists(first: DynamicOrganSpec, second: DynamicOrganSpec) -> bool:
    if (first.capability_profile, first.runtime_backend, first.allowed_tools, first.config) != (
        second.capability_profile, second.runtime_backend, second.allowed_tools, second.config,
    ):
        return False
    if first.topic_key == second.topic_key:
        return True
    first_cues = {cue.strip().casefold() for cue in first.trigger_cues}
    second_cues = {cue.strip().casefold() for cue in second.trigger_cues}
    return len(first_cues & second_cues) * 5 >= max(1, len(first_cues | second_cues)) * 3
