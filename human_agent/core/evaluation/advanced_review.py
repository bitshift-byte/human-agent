"""Phase 5.1 evidence reconciliation and two independent, signed blind ballots."""
from collections import Counter
from statistics import fmean
from typing import Annotated, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import Field, PositiveInt

from .paired import Digest, Record, fingerprint, validate_tasks
from .phase5_pair import Count, FrozenControls, FrozenManifest, Version, import_phase5

FLOORS = dict(first_pass=54, manual_rework=54, repeated_errors=12, autonomous_correction=12,
              skill_match=10, cost_micros=60, elapsed_ms=54, tokens=60, proactive_helpful=30)


class Receipt(Record):
    source: Digest
    material: Digest
    prices_sha256: Digest
    root: Digest
    observation_days: PositiveInt
    workspace: Digest
    goal: Digest | None
    state_sha256: Digest
    raw_first: Digest | None
    raw_final: Digest | None
    duration_ms: list[PositiveInt | None] | None
    decision_tokens: list[PositiveInt | None] | None
    call_costs_micros: list[Count | None] | None
    call_ids: list[Digest]
    correction_turns: list[Digest] | None
    feedback: dict[Digest, Literal["helpful", "dismissed", "mute_source"] | None]
    repairs: Count | None
    eligible_before_repair: bool | None


class Pilot(Record):
    number: Annotated[int, Field(ge=1, le=12)]
    material: Digest
    variants: list[Digest]
    unresolved: list[Digest]
    task: Digest
    permit: Digest
    expected: Digest
    actual: Digest
    receipt: Digest
    signoff: Digest


class Design(Record):
    manifest: FrozenManifest
    prices: dict[str, dict] = Field(min_length=1)
    pilots: list[Pilot] = Field(min_length=12, max_length=12)
    reviewers: list[Digest] = Field(min_length=3, max_length=3,
                                    description="Two grader public keys, then the adjudicator public key")
    observation_days: PositiveInt


class Registration(Design):
    baseline: Digest
    candidate: Digest
    controls: FrozenControls


class Enrollment(Design):
    baseline: Version
    candidate: Version
    receipts: list[Receipt] = Field(min_length=360, max_length=360)


class Label(Record):
    first_sha256: Digest | None
    measured_sha256: Digest | None


class Ballot(Record):
    packet: Digest
    reviewer: Digest
    labels: dict[Digest, Label]
    signature: Annotated[str, Field(pattern=r"^[a-f0-9]{128}$")]


def _registered(data, manifest):
    frozen = data.manifest
    tasks = validate_tasks(frozen)
    if (frozen.minimum_tasks.keys() != FLOORS.keys() or
            any(frozen.minimum_tasks[k] < minimum for k, minimum in FLOORS.items())):
        raise ValueError("Insufficient independent sample floors")
    if (sum(bool(t.repair_draft_sha256) and t.delivery for t in tasks.values()) != 12
            or sum(bool(t.previous_failure) and t.delivery for t in tasks.values()) != 12):
        raise ValueError("Require 12 common failed drafts and 12 prior failures")
    pilots = {p.material for p in data.pilots}
    excluded = pilots.union(*(p.variants for p in data.pilots))
    if (len(pilots) != 12 or pilots != set(frozen.pilot_materials)
            or any(p.unresolved for p in data.pilots) or len({p.number for p in data.pilots}) != 12
            or len({p.receipt for p in data.pilots}) != 12
            or any(task.material_sha256 in excluded for task in tasks.values())):
        raise ValueError("Missing, unresolved or overlapping pilot records")
    if (len(set(data.reviewers)) != 3 or data.baseline == data.candidate
            or data.controls.prices_sha256 != fingerprint(data.prices)
            or data.controls.suite != fingerprint(manifest)):
        raise ValueError("Check reviewer independence, version, controls and frozen prices")
    return tasks


def register_review(records):
    registration = Registration.model_validate(records)
    _registered(registration, records["manifest"])
    return fingerprint(registration.model_dump())


def _check_receipts(data, tasks):
    receipts = {fingerprint(row.model_dump()): row for row in data.receipts}
    if len(receipts) != 360 or any(p.receipt in receipts for p in data.pilots):
        raise ValueError("Missing or reused evidence")
    for field in ("root", "workspace", "state_sha256", "goal"):
        keys = [getattr(r, field) for r in data.receipts if getattr(r, field) is not None]
        if len(keys) != len(set(keys)):
            raise ValueError(f"Duplicate {field} receipt")
    calls = set()
    for arm in (data.baseline, data.candidate):
        feedback = {}
        for t in arm.trials:
            r = receipts.pop(t.evidence_sha256, None)
            if (not r or t.id not in tasks or tasks[t.id].material_sha256 != r.material
                    or r.source != arm.source or r.prices_sha256 != arm.controls.prices_sha256):
                raise ValueError("Unknown receipt or mismatched version, material or price")
            if r.observation_days != data.observation_days:
                raise ValueError("Receipt observation window differs from registration")
            if tasks[t.id].repair_draft_sha256 and (r.repairs is None or r.eligible_before_repair is None):
                raise ValueError("Missing repair count or eligibility for a prelabelled draft")
            if len(r.decision_tokens or []) > len(r.call_ids):
                raise ValueError("More decision records than model calls")
            if (t.draft_label is not None or t.first_sha256 != r.raw_first or t.measured_sha256 != r.raw_final
                    or any(getattr(t, k) != getattr(r, k) for k in
                           ("decision_tokens", "duration_ms", "correction_turns", "call_costs_micros"))
                    or (r.repairs is not None and t.repairs != r.repairs)
                    or (r.eligible_before_repair is not None and t.eligible_before_repair != r.eligible_before_repair)):
                raise ValueError("Supply raw artifact digests and unaltered receipt measurements before grading")
            if (len(r.call_ids) != len(r.call_costs_micros or []) or len(set(r.call_ids)) != len(r.call_ids)
                    or calls.intersection(r.call_ids) or feedback.keys() & r.feedback.keys()):
                raise ValueError("Missing or duplicate charge or vote")
            calls.update(r.call_ids)
            feedback.update(r.feedback)
        if feedback != arm.feedback:
            raise ValueError("Ballots do not reconcile with feedback receipts")
    if receipts:
        raise ValueError("Unused receipts")


def _prepare(bundle, frozen=None):
    data = Enrollment.model_validate(bundle)
    registration = Registration(**data.model_dump(include=set(Design.model_fields)),
                                baseline=data.baseline.source, candidate=data.candidate.source,
                                controls=data.baseline.controls)
    tasks = _registered(registration, bundle["manifest"])
    if frozen is not None and frozen != fingerprint(registration.model_dump()):
        raise ValueError("The original registration no longer matches this bundle")
    _check_receipts(data, tasks)
    # Reuse Phase 5 pairing, alternating order, safety and exposure validation.
    # Do not expose or use the provisional score on the ungraded raw artifacts.
    import_phase5(bundle["manifest"], bundle["baseline"], bundle["candidate"])
    seal = fingerprint(bundle)
    mapping = {t.evidence_sha256: fingerprint([seal, t.evidence_sha256])
               for arm in (data.baseline, data.candidate) for t in arm.trials}
    items = {mapping[fingerprint(r.model_dump())]: r.model_dump(include={"material", "raw_first", "raw_final"})
             for r in data.receipts}
    packet = dict(seal=seal, items=dict(sorted(items.items())))
    return data, mapping, packet


def blind_packet(bundle, *, frozen=None):
    """Return only randomized-looking identifiers and separately archived file references."""
    return _prepare(bundle, frozen)[2]


def _coverage(packet, labels):
    if labels.keys() != packet["items"].keys():
        raise ValueError("Incomplete or unexpected review coverage")
    for key, label in labels.items():
        item = packet["items"][key]
        if ((item["raw_first"] is None) != (label["first_sha256"] is None)
                or (item["raw_final"] is None) != (label["measured_sha256"] is None)):
            raise ValueError("Cannot create or discard an artifact by scoring it")


def sign_review(packet: dict, labels: dict, private_key: Ed25519PrivateKey) -> dict:
    normalized = {key: Label.model_validate(value).model_dump() for key, value in labels.items()}
    _coverage(packet, normalized)
    unsigned = dict(packet=fingerprint(packet), reviewer=private_key.public_key().public_bytes_raw().hex(),
                    labels=normalized)
    signature = private_key.sign(bytes.fromhex(fingerprint(unsigned))).hex()
    return Ballot(**unsigned, signature=signature).model_dump()


def _verify(packet, vote, expected):
    ballot = Ballot.model_validate(vote)
    if ballot.reviewer != expected or ballot.packet != fingerprint(packet):
        raise ValueError("Wrong reviewer or packet")
    signed = ballot.model_dump(exclude={"signature"})
    try:
        public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(expected))
        public.verify(bytes.fromhex(ballot.signature), bytes.fromhex(fingerprint(signed)))
    except InvalidSignature as exc:
        raise ValueError("Invalid reviewer signature") from exc
    _coverage(packet, signed["labels"])
    return signed["labels"]


def _independent(packet, reviews, reviewers):
    if len(reviews) != 2:
        raise ValueError("Require two independent reviewers")
    left, right = (_verify(packet, vote, key) for vote, key in zip(reviews, reviewers))
    conflicts = {k: packet["items"][k] for k in left if left[k] != right[k]}
    return left, dict(seal=fingerprint([packet, reviews]), items=conflicts)


def disputes(bundle, reviews):
    data, _, packet = _prepare(bundle)
    return _independent(packet, reviews, data.reviewers)[1]


def _additional_metrics(arm, report):
    natural = [row for row in report["trials"] if not row["controlled_repair"] and "first_pass" in row["applicable"]]
    known = [r["first_pass"] for r in natural if r.get("first_pass") is not None]
    decisions = [count for t in arm.trials for count in t.decision_tokens or []]
    complete = all(t.decision_tokens for t in arm.trials) and None not in decisions
    return dict(natural_first_pass=dict(samples=len(known), applicable=len(natural),
                                        value=fmean(known) if known else None),
                decision_calls=len(decisions), tokens_per_decision=fmean(decisions) if complete else None,
                observed_rework_by_group=dict(Counter(row["group"] for row in report["trials"]
                                                       if row.get("manual_rework") is not None)))


def score_reviews(bundle, reviews, ruling=None, *, frozen=None):
    data, mapping, packet = _prepare(bundle, frozen)
    labels, conflicts = _independent(packet, reviews, data.reviewers)
    if bool(conflicts["items"]) != (ruling is not None):
        raise ValueError("Require exactly one independent adjudication of disputed items only")
    if ruling is not None:
        labels.update(_verify(conflicts, ruling, data.reviewers[2]))
    answers = {t.id: t.answer_sha256 for t in data.manifest.tasks}
    for arm in (data.baseline, data.candidate):
        arm.controls.independent_reviews_sha256 = fingerprint(reviews)
        arm.controls.adjudication_sha256 = fingerprint(ruling)
        for trial in arm.trials:
            label = labels[mapping[trial.evidence_sha256]]
            if (trial.first_sha256 == trial.measured_sha256
                    and label["first_sha256"] != label["measured_sha256"]):
                raise ValueError("Cannot assign different normalized answers to an unchanged draft")
            trial.first_sha256 = label["first_sha256"]
            trial.measured_sha256 = label["measured_sha256"]
            if trial.first_sha256 is not None:
                trial.draft_label = "correct" if trial.first_sha256 == answers[trial.id] else "incorrect"
    result = import_phase5(bundle["manifest"], data.baseline.model_dump(), data.candidate.model_dump())
    if not frozen:
        result["release_ready"] = False
        result["release_blockers"].append("unregistered")
    result["audit"] = dict(registration=frozen, seal=packet["seal"], packet_sha256=fingerprint(packet),
                           observation_days=data.observation_days, disputes=len(conflicts["items"]),
                           baseline=_additional_metrics(data.baseline, result["baseline"]),
                           candidate=_additional_metrics(data.candidate, result))
    result["limitations"] = ("Signed decisions reconcile with the supplied receipts. Audit reviewer identities, "
                             "separation, originals, observation windows, exclusions and permits independently.")
    return result
