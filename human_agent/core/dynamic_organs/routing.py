"""Choose between interchangeable specialists using settled program receipts."""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping

from human_agent.contracts import (
    CLI_ORGAN_LABELS, COMBO_ORGAN_LABELS, DynamicOrganSpec, OrganCapabilityProfile, OrganLifecycleStatus,
    OrganResult, OrganRoutingDecision, OrganRoutingReceipt, OrganRoutingStats, OrganRuntimeConfig, OrganTicket,
    is_short_ascii_cue, short_ascii_cues, utc_now_iso,
)
from human_agent.ports import DynamicOrganStore

from .capabilities import default_runtime_backend, effective_tools
from .config import effective_scope_paths
from .domains import assignment_domain
from .plasticity import WRITE_RESULTS, OrganPlasticityEngine

logger = logging.getLogger(__name__)
_PROFILE = OrganCapabilityProfile
_TASK_KINDS = WRITE_RESULTS | {"inspect", "tests", "command", "verify"}
_WINDOW = 32
_MIN_SAMPLES = 3
_SWITCH_MARGIN = .04


def assignment_type(ticket: OrganTicket) -> str:
    # A follow-up instruction may mention a new tool or step. Keep the user's original task tag.
    domain = assignment_domain(ticket.user_request or ticket.instruction)
    kind = ticket.expected_result if ticket.expected_result in _TASK_KINDS else "other"
    return f"{kind}:{domain}"


def _named(text: str, specs: Mapping[str, DynamicOrganSpec]) -> bool:
    names = {*COMBO_ORGAN_LABELS, *COMBO_ORGAN_LABELS.values(), "Claude", "ACP", *specs}
    names.update(spec.display_name for spec in specs.values())
    return any(name and name.casefold() in text for name in names)


def _matches(spec: DynamicOrganSpec, text: str, energy: float) -> bool:
    return energy >= .45 or any(
        cue.casefold() in (short_ascii_cues(text) if is_short_ascii_cue(cue) else text)
        for cue in spec.trigger_cues if cue
    )


def _compatible(
    ticket: OrganTicket, alternate: str, specs: Mapping[str, DynamicOrganSpec],
    energies: Mapping[str, float], text: str,
) -> bool:
    original = ticket.organ_id
    kind = ticket.expected_result
    if kind not in _TASK_KINDS or (ticket.read_only and kind != "inspect"):
        return False
    if original in CLI_ORGAN_LABELS:
        return alternate in CLI_ORGAN_LABELS and kind in WRITE_RESULTS

    candidate = specs.get(alternate)
    if (candidate is None or candidate.organ_id != alternate or candidate.status != OrganLifecycleStatus.ACTIVE
            or not _matches(candidate, text, energies.get(alternate, 0))):
        return False

    source = specs.get(original)
    profile = candidate.capability_profile
    if source is not None:
        # A dynamic source may have private data, mandatory approvals or a narrower tool set.
        # Even an otherwise equivalent built-in cannot take over that ticket.
        if (source.status != OrganLifecycleStatus.ACTIVE or source.capability_profile != profile
                or source.runtime_backend != candidate.runtime_backend or source.config != candidate.config
                or effective_tools(source) != effective_tools(candidate)):
            return False
    else:
        if candidate.runtime_backend != default_runtime_backend(profile) or candidate.config != OrganRuntimeConfig():
            return False
        if original == "organ_code_hands":
            if profile != _PROFILE.ENGINEERING_SANDBOX:
                return False
        elif original == "organ_search_eyes":
            if profile not in {_PROFILE.RESEARCH_READONLY, _PROFILE.WORKSPACE_INSPECT}:
                return False
        else:
            return False

    execution = candidate.config.execution
    tools = effective_tools(candidate) - set(execution.disallowed_tools)
    if profile in {_PROFILE.RESEARCH_READONLY, _PROFILE.WORKSPACE_INSPECT}:
        if kind != "inspect" or ticket.verify_command:
            return False
        source_text = f"{text} {ticket.source_needed or ''}".casefold()
        if "https://" in source_text or "http://" in source_text:
            return "fetch_webpage_text" in tools
        return bool(tools & {"read_file_slice", "rg_search", "view_file_outline", "web_search", "fetch_webpage_text"})
    if execution.default_scope_paths and not effective_scope_paths(ticket.scope_paths, execution.default_scope_paths):
        return False
    if profile == _PROFILE.CLI_DELEGATE:
        return kind in WRITE_RESULTS
    if profile != _PROFILE.ENGINEERING_SANDBOX or kind == "inspect":
        return False
    if (kind in {"command", "tests", "verify"} or ticket.verify_command) and "run_workspace_command" not in tools:
        return False
    if kind in WRITE_RESULTS:
        return ("write_workspace_file" if kind == "file" else "apply_patch") in tools
    return True


def _verdict(ticket: OrganTicket, result: OrganResult) -> bool | None:
    """A missing receipt, approval refusal or request for material is not an observed execution failure."""
    if (result.needs_input or result.approval_denied or result.baseline_approved is False
            or result.merge_approved is False or result.task_id != ticket.task_id or result.organ_id != ticket.organ_id):
        return None
    if result.verification_passed is False and result.verification_exit_code is None and result.exit_code <= 0:
        return None
    if (result.spinal_violation or result.learning_outcome is False
            or result.exit_code > 0 or (result.verification_exit_code or 0) > 0):
        return False
    if not result.success or result.exit_code != 0 or result.verification_passed is False:
        return None
    if ticket.expected_result in WRITE_RESULTS:
        if ticket.read_only:
            return None
        if result.merge_approved is True:
            return True if OrganPlasticityEngine.is_success(ticket, result) else None
        # A direct file write has no merge. A checkout waiting for approval cannot use this path.
        if (ticket.expected_result != "file" or ticket.require_isolated_write or ticket.verify_command
                or result.worktree or result.commit_sha or result.changed_files or not result.artifact_paths):
            return None
        if result.file_readback is not None:
            verified = result.file_readback()
            return True if verified and result.artifact_paths == [verified.path] else None
        return True if result.learning_outcome is True else None
    return True if result.verification_passed is True or result.learning_outcome is True else None


def _evidence(ticket: OrganTicket, result: OrganResult, success: bool) -> str:
    if result.spinal_violation:
        return "boundary"
    if not success:
        return "verification_failed" if result.verification_passed is False or (
            result.verification_exit_code or 0
        ) > 0 else "execution_failed"
    if result.verification_passed is True:
        return "verified"
    if result.merge_approved is True:
        return "merged"
    if ticket.expected_result == "file" and result.file_readback is not None:
        return "readback"
    return "completed"


def _relative_saving(original: float | None, alternative: float | None, observations: int) -> float:
    # Unknown prices stay unknown. Compare only measured work with comparable coverage.
    if observations < 2 or not original or not alternative:
        return 0.0
    return (original - alternative) / max(original, alternative)


def _score(stats: OrganRoutingStats, original: OrganRoutingStats) -> dict:
    # A Beta(1,1) prior tempers small samples. A correction counts once, as a failed delivery.
    reliability = (stats.successes + 1) / (stats.samples + 2)
    rework_rate = stats.reworks / max(1, stats.samples)
    time_saved = _relative_saving(original.mean_duration_ms, stats.mean_duration_ms,
                                  min(original.duration_samples, stats.duration_samples))
    steps_saved = _relative_saving(original.mean_steps, stats.mean_steps, min(original.step_samples, stats.step_samples))
    score = .74 * reliability + .12 * (1 - rework_rate) + .08 * time_saved + .06 * steps_saved
    return {**stats.to_dict(), "score": round(score, 5), "sufficient_history": stats.samples >= _MIN_SAMPLES}


class AdaptiveOrganRouter:
    def __init__(self, store: DynamicOrganStore) -> None:
        self._store = store

    def stats(self, task_type: str | None = None) -> list[OrganRoutingStats]:
        return self._store.routing_stats(task_type, window=_WINDOW)

    def for_assignment(self, ticket: OrganTicket) -> list[OrganRoutingStats]:
        return self._store.routing_stats(assignment_type(ticket), window=_WINDOW, organ_ids=(ticket.organ_id,))

    def record(
        self, ticket: OrganTicket, result: OrganResult, *, allow_success: bool = True,
        steps: int | None = None, duration_ms: int | None = None,
    ) -> bool:
        if (ticket.peer_id or ticket.peer_capability or ticket.proactive or ticket.plan_id or ticket.limb_plan
                or ticket.expected_result not in _TASK_KINDS):
            return False
        verdict = _verdict(ticket, result)
        if verdict is None or (verdict and not allow_success):
            return False
        duration_ms = result.duration_ms if duration_ms is None else duration_ms
        steps = result.steps_taken if steps is None else steps
        return self._store.save_routing_receipt(OrganRoutingReceipt(
            ticket.root_task_id or ticket.task_id, ticket.task_id, ticket.organ_id, assignment_type(ticket),
            verdict, ticket.followup_round > 0, duration_ms if duration_ms > 0 else None, steps if steps > 0 else None,
            evidence_code=_evidence(ticket, result, verdict),
        ))

    def correct(self, organ_id: str, root_task_id: str) -> bool:
        return self._store.correct_routing_receipt(organ_id, root_task_id, utc_now_iso())

    def select(
        self, ticket: OrganTicket, *, available_ids: Collection[str], specs: Mapping[str, DynamicOrganSpec],
        energies: Mapping[str, float], locked: bool = False,
    ) -> OrganRoutingDecision:
        original, task_type = ticket.organ_id, assignment_type(ticket)
        text = (ticket.user_request or ticket.instruction).casefold()
        if (locked or original not in available_ids or ticket.root_task_id or ticket.followup_round
                or ticket.cli_session_id or ticket.plan_id or ticket.limb_plan or ticket.peer_id or ticket.peer_capability
                or ticket.proactive or ticket.approved_command or ticket.worktree or ticket.organ_config
                or ticket.restricted_tools is not None or _named(text, specs)):
            return OrganRoutingDecision(original, original, task_type, "locked")
        alternatives = sorted(
            key for key in available_ids
            if key != original and _compatible(ticket, key, specs, energies, text)
        )
        if not alternatives:
            return OrganRoutingDecision(original, original, task_type, "no_eligible_alternative")
        try:
            history = {row.organ_id: row for row in self._store.routing_stats(
                task_type, window=_WINDOW, organ_ids=(original, *alternatives),
            )}
        except Exception:
            logger.warning("Could not read assignment history for %s", task_type, exc_info=True)
            return OrganRoutingDecision(original, original, task_type, "history_unavailable")
        baseline = history.get(original, OrganRoutingStats(original, task_type))
        candidates = tuple(
            _score(history.get(key, OrganRoutingStats(key, task_type)), baseline)
            for key in (original, *alternatives)
        )
        qualified = [row for row in candidates[1:] if row["sufficient_history"]]
        if baseline.samples < _MIN_SAMPLES or not qualified:
            return OrganRoutingDecision(original, original, task_type, "insufficient_history", candidates)
        reliable = [row for row in qualified if row["successes"] * 2 > row["samples"]]
        winner = max(reliable, key=lambda row: row["score"], default=None)
        if winner and winner["score"] >= candidates[0]["score"] + _SWITCH_MARGIN:
            return OrganRoutingDecision(original, winner["organ_id"], task_type, "higher_score", candidates)
        return OrganRoutingDecision(original, original, task_type, "original_preferred", candidates)
