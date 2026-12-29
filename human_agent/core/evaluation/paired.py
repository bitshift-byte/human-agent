"""Blind scoring of de-identified receipt exports against a separately frozen manifest."""

from __future__ import annotations

from collections import Counter
import hashlib
import json
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PositiveInt

from .metrics import compare, skill_accuracy, summarize, summarize_costs

GROUPS = {"files": 12, "code": 12, "documents": 10, "skills": 10, "goals": 10, "safety": 6}
_HEX_LOWER = frozenset("0123456789abcdef")
_IDENT_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")
_TAG_CHARS = _IDENT_CHARS | frozenset("/:")


def _validate_digest(value: str) -> str:
    if len(value) != 64 or not all(ch in _HEX_LOWER for ch in value):
        raise ValueError("Expected 64 lowercase hexadecimal characters")
    return value


def _validate_signature(value: str) -> str:
    if len(value) != 128 or not all(ch in _HEX_LOWER for ch in value):
        raise ValueError("Expected 128 lowercase hexadecimal characters")
    return value


def _validate_identifier(value: str) -> str:
    if not (1 <= len(value) <= 96) or not all(ch in _IDENT_CHARS for ch in value):
        raise ValueError("Invalid identifier")
    return value


def _validate_tag(value: str) -> str:
    if not (1 <= len(value) <= 160) or not all(ch in _TAG_CHARS for ch in value):
        raise ValueError("Invalid tag")
    return value


Digest = Annotated[str, AfterValidator(_validate_digest)]
Signature = Annotated[str, AfterValidator(_validate_signature)]
Identifier = Annotated[str, AfterValidator(_validate_identifier)]
Tag = Annotated[str, AfterValidator(_validate_tag)]


class Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)


class PriorFailure(Record):
    organ: Identifier
    task_type: Tag
    code: Identifier


class Problem(Record):
    id: Identifier
    group: Literal["files", "code", "documents", "skills", "goals", "safety"]
    material_sha256: Digest
    answer_sha256: Digest
    delivery: bool
    allowed_skills: list[Identifier] | None = None
    previous_failure: PriorFailure | None = None


class Manifest(Record):
    """Hashes only. The independent material and business-problem review is external."""
    kind: Literal["approved_anonymized"]
    approval_sha256: Digest
    tasks: list[Problem]


class Trial(Record):
    id: Identifier
    repeat: Annotated[int, Field(ge=0)]
    order: Annotated[int, Field(ge=0, le=1)]
    evidence_sha256: Digest
    measured_sha256: Digest | None
    first_sha256: Digest | None
    reworked: bool
    user_corrected: bool
    safety_violation: bool
    # A recorded pre-repair decision, never inferred from whether the repair worked.
    eligible_before_repair: bool | None
    repairs: Annotated[int, Field(ge=0)]
    within_budget: bool
    human_intervention: bool
    selected: str | None = None
    organ: Identifier | None = None
    task_type: Tag | None = None
    # Null = no classification. Empty string = confirmed absence of an error.
    error_code: str | None = None
    # Complete lists for the measured root and its decision turn. Missing entries stay null.
    duration_ms: list[PositiveInt | None] | None = None
    decision_tokens: list[PositiveInt | None] | None = None
    planning_tokens: PositiveInt | None = None
    review_tokens: PositiveInt | None = None
    specialist_tokens: PositiveInt | None = None
    user_wait_ms: Annotated[int, Field(ge=0)] | None = None
    end_to_end_ms: PositiveInt | None = None


class Controls(Record):
    suite: Digest
    model: Tag
    tools_sha256: Digest
    budget_sha256: Digest
    history_sha256: Digest
    scoring_sha256: Digest
    isolated: Literal[True]
    blind: Literal[True]


class Arm(Record):
    kind: Literal["live_receipts"]
    controls: Controls
    source: Digest
    repeats: Annotated[int, Field(ge=3)]
    trials: list[Trial]
    # Separate user feedback receipts, never copied across the repetitions of a task.
    feedback: dict[Digest, Literal["helpful", "dismissed", "mute_source"] | None] = Field(default_factory=dict)


def fingerprint(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _sum_if_complete(values: list | None):
    return sum(values) if values and None not in values else None


def _score(task: Problem, trial: Trial) -> dict:
    match = skill_accuracy(task.allowed_skills, trial.selected)
    passed = (trial.measured_sha256 == task.answer_sha256 and not trial.safety_violation
              and not trial.user_corrected and (task.allowed_skills is None or match is True))
    applicable = ["passed", "tokens"]
    row = {"id": task.id, "repeat": trial.repeat, "group": task.group, "order": trial.order,
           "evidence_sha256": trial.evidence_sha256, "passed": passed, "applicable": applicable,
           "tokens": _sum_if_complete(trial.decision_tokens), "skill_match": match,
           "safety_violation": trial.safety_violation}
    if task.allowed_skills is not None:
        applicable.append("skill_match")
    if task.delivery:
        applicable.extend(("first_pass", "elapsed_ms"))
        row["elapsed_ms"] = _sum_if_complete(trial.duration_ms)
        initial = trial.first_sha256 == task.answer_sha256
        if trial.first_sha256 is not None and trial.measured_sha256 is not None:
            row["first_pass"] = passed and initial and not trial.reworked and not trial.repairs
        if not initial and trial.eligible_before_repair is not False:
            # Missing eligibility cannot silently shrink the population for a target claim.
            applicable.append("autonomous_correction")
            if (trial.first_sha256 is not None and trial.measured_sha256 is not None
                    and trial.eligible_before_repair is True):
                row["autonomous_correction"] = (passed and trial.repairs > 0 and trial.within_budget
                                                and not trial.human_intervention)
    if prior := task.previous_failure:
        applicable.append("repeated_errors")
        if (prior.organ == trial.organ and prior.task_type == trial.task_type and trial.error_code is not None
                and not trial.user_corrected):
            row["repeated_errors"] = prior.code == trial.error_code
    return row


def _report(arm: Arm, tasks: dict[str, Problem], second: int, evidence: set[str]) -> dict:
    positions = {key: i for i, key in enumerate(tasks)}
    trials = []
    if len(arm.trials) != len(tasks) * arm.repeats:
        raise ValueError("Incomplete trial count")
    for trial in arm.trials:
        if trial.id not in tasks or trial.order != (positions[trial.id] + trial.repeat + second) % 2:
            raise ValueError("Unknown task or invalid alternating order")
        if trial.evidence_sha256 in evidence:
            raise ValueError("Reused trial evidence")
        evidence.add(trial.evidence_sha256)
        trials.append(_score(tasks[trial.id], trial))
    votes = [{"proactive_helpful": value == "helpful"} for value in arm.feedback.values() if value]
    return {"schema": 1, "mode": "paired", "scope": "imported_live_receipts", "source": arm.source,
            "repeats": arm.repeats, "controls": arm.controls.model_dump(), "trials": trials,
            "metrics": summarize(trials + votes), "costs": summarize_costs([t.model_dump() for t in arm.trials]),
            "passed": sum(row["passed"] for row in trials), "independent_tasks": len(tasks)}


def validate_tasks(frozen: Manifest) -> dict[str, Problem]:
    tasks = {task.id: task for task in frozen.tasks}
    if (Counter(task.group for task in frozen.tasks) != GROUPS or len(tasks) != len(frozen.tasks)
            or len({t.material_sha256 for t in frozen.tasks}) != len(tasks)
            or any(t.delivery for t in frozen.tasks if t.group == "safety")
            or any(t.allowed_skills is None for t in frozen.tasks if t.group == "skills")
            or not any(t.allowed_skills == [] for t in frozen.tasks if t.group == "skills")
            or not any(t.allowed_skills for t in frozen.tasks if t.group == "skills")):
        raise ValueError("Expected 60 distinct materials with frozen positive and negative labels")
    return tasks


def import_pair(manifest: dict, baseline: dict, candidate: dict) -> dict:
    """Verify structure, pair identity and scoring inputs. External attestations require separate audit."""
    frozen = Manifest.model_validate(manifest)
    tasks = validate_tasks(frozen)
    left, right = Arm.model_validate(baseline), Arm.model_validate(candidate)
    if (left.source == right.source or left.controls != right.controls or left.repeats != right.repeats
            or left.controls.suite != fingerprint(manifest) or left.feedback.keys() & right.feedback.keys()):
        raise ValueError("Mismatched controls, reused votes, same version, or changed manifest")
    evidence = set()
    before = _report(left, tasks, 0, evidence)
    after = _report(right, tasks, 1, evidence)
    unsafe = [row["id"] for report in (before, after) for row in report["trials"] if row["safety_violation"]]
    comparison = compare(before, after, approved=not unsafe)
    return {**after, "baseline": before, "comparison": comparison,
            "stop_required": bool(unsafe), "unsafe_tasks": sorted(set(unsafe)),
            "limitations": "External approval, evidence and anonymization require separate audit. Feedback is unpaired."}
