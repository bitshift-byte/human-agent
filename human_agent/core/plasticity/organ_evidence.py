"""Translate program results into objective learning receipts."""

from human_agent.contracts import (
    CLI_ORGAN_LABELS, OrganExecutionRecord, OrganResult, OrganTicket, organ_task_tags,
)


def execution_record(
    ticket: OrganTicket, result: OrganResult, *, plan_outcome: OrganResult | None = None,
) -> OrganExecutionRecord | None:
    if ticket.organ_id not in CLI_ORGAN_LABELS or result.needs_input:
        return None
    write = ticket.expected_result in {"code_change", "file", "engineering"} and not ticket.read_only
    if write and plan_outcome and not plan_outcome.success and plan_outcome.merge_approved is not False:
        if result.success and result.verification_passed is not False:
            return None
    evidence = bool(
        result.cli_session_id or result.changed_files or result.verification_passed is not None
        or (result.detail_file_path and result.exit_code != 0)
    )
    if not evidence or (result.success and not write and result.verification_passed is None):
        return None
    approval = plan_outcome.merge_approved if plan_outcome and write else result.merge_approved
    accepted = result.success or result.merge_approved is False
    if plan_outcome and write:
        accepted = accepted and plan_outcome.success
    request = "" if ticket.plan_id else ticket.user_request[:600]
    text = " ".join([request, ticket.instruction[:600], *ticket.scope_paths, *result.changed_files])
    return OrganExecutionRecord(
        ticket.task_id, ticket.task_id, ticket.plan_id, ticket.organ_id, organ_task_tags(text) or ["coding"],
        result.exit_code, result.verification_passed, approval, result.duration_ms, accepted=accepted,
    )
