"""Objective specialist credit and deterministic lifecycle transitions."""

from __future__ import annotations

from dataclasses import replace

from human_agent.contracts import (
    ROUTABLE_ORGAN_STATUSES, DynamicOrganSpec, OrganLifecycleStatus, OrganOrigin, OrganResult, OrganTicket,
    utc_now_iso,
)

WRITE_RESULTS = frozenset({"code_change", "engineering", "file"})

Status = OrganLifecycleStatus


class OrganPlasticityEngine:
    @staticmethod
    def is_success(
        ticket: OrganTicket, result: OrganResult, *, plan_outcome: OrganResult | None = None,
    ) -> bool | None:
        if ticket.task_id != result.task_id or ticket.organ_id != result.organ_id:
            return None
        if result.spinal_violation:
            return False
        if result.needs_input or result.exit_code < 0:
            return None
        if result.approval_denied or False in (result.merge_approved, result.baseline_approved):
            return False
        if result.exit_code > 0 or result.learning_outcome is False or (result.verification_exit_code or 0) > 0:
            return False
        if not result.success or result.verification_passed is False:
            return None
        if ticket.expected_result not in WRITE_RESULTS or ticket.read_only:
            return True if result.verification_passed is True or result.learning_outcome is True else None
        if plan_outcome is not None and not plan_outcome.success:
            if plan_outcome.merge_approved is False:
                return False
            return None
        approval = result.merge_approved if plan_outcome is None else plan_outcome.merge_approved
        return bool(
            approval is True and result.commit_sha and result.changed_files
            and (not ticket.verify_command or result.verification_passed is True)
        )

    def apply_organ_outcome(
        self, spec: DynamicOrganSpec, success: bool, *, followup_round: int = 0, spinal_violation: bool = False,
        at: str | None = None, correction_credit: float | None = None,
    ) -> DynamicOrganSpec:
        if spec.status not in ROUTABLE_ORGAN_STATUSES:
            return spec
        at = at or utc_now_iso()
        protected = spec.pinned or spec.origin == OrganOrigin.BUILTIN
        updated = replace(spec, updated_at=at, last_used_at=max(spec.last_used_at or at, at))
        if success and not spinal_violation:
            updated.weight = round(min(1.0, spec.weight + (0.04 if followup_round else 0.08)), 4)
            updated.success_streak += 1
            updated.consecutive_failures = 0
            updated.total_passed += 1
            if (spec.status == Status.TRIAL and updated.success_streak >= 2
                    and updated.total_passed * 5 > updated.total_runs * 3):
                updated.status = Status.ACTIVE
        else:
            updated.weight = round(max(0.25 if protected else 0.0, spec.weight - (correction_credit or 0) - 0.25), 4)
            updated.success_streak = 0
            updated.consecutive_failures += 1
            updated.total_failed += 1
            if correction_credit is not None:
                updated.total_passed = max(0, updated.total_passed - 1)
            if not protected and (spinal_violation or updated.consecutive_failures >= 2 or updated.weight <= 0.16):
                if spec.status == Status.ACTIVE and not spinal_violation:
                    updated.status, updated.dormant_at = Status.DORMANT, at
                else:
                    updated.status, updated.retired_at = Status.RETIRED, at
                    updated.retired_reason = "spinal_violation" if spinal_violation else "objective_failure"
        return updated
