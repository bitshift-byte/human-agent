"""Pure nightly aging and comparison rules for dynamic specialists."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, tzinfo

from human_agent.contracts import DynamicOrganSpec, OrganLifecycleStatus, OrganOrigin

Status = OrganLifecycleStatus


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
    if first.topic_key == second.topic_key:
        return True
    first_cues = {cue.strip().casefold() for cue in first.trigger_cues}
    second_cues = {cue.strip().casefold() for cue in second.trigger_cues}
    return len(first_cues & second_cues) * 5 >= max(1, len(first_cues | second_cues)) * 3
