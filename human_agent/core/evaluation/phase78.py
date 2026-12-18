"""Recompute all applicable gates. A clean record can only request human review."""

import time
from collections import Counter

from .longitudinal import ARMS, LONG, longitudinal
from .paired import fingerprint
from .phase5_pair import RISKS
from .phase67 import evaluate67
from .phase78_records import Audit78, Prior78, Study78, registration78
from .phase78_scoring import check_trials, mechanisms, observations
from .protocol67 import verify67


def _authority(
    data, study, records, registration, frozen, owner, audit, prerequisites, blockers
):
    if registration and frozen and owner:
        signed = verify67(registration, "preregister", owner, frozen)
        if signed["study"] != study or not 0 < signed["registered_at"] <= data.start:
            raise ValueError(
                "Study differs from preregistration or was registered too late"
            )
    else:
        blockers.append("preregistration.missing")
    if audit and owner and frozen:
        seal = Audit78.model_validate(
            verify67(audit, "audit", owner, fingerprint(audit))
        )
        if (
            seal.registration != frozen
            or seal.records != fingerprint(records)
            or seal.prerequisites != fingerprint(prerequisites)
            or seal.authorization != data.permit
            or not data.observed_through <= seal.verified_at <= time.time()
        ):
            raise ValueError(
                "Audit differs from evidence, permit, observation time or prerequisite bundle"
            )
    else:
        blockers.append("owner_audit.missing")


def _materials(prior):
    records = prior.records
    for group in ("cases", "forecasts", "history"):
        for r in records.get(group, []):
            if "material" in r:
                yield r["material"]
    if records.get("phase6"):
        for group in (
            "world",
            "causal",
            "decision",
            "history",
            "events",
            "practice",
            "integration",
        ):
            for r in records["phase6"][group]:
                yield r["material"]
    if prior.delivery and records.get("delivery_registration"):
        for r in prior.delivery["bundle"]["manifest"]["tasks"]:
            yield r["material_sha256"]


def _artifacts(records):
    """A trial or risk probe cannot establish independent outcomes twice."""
    for item in [*records.get("risks", []), *records.get("history", [])]:
        for field in ("evidence", "readback"):
            if item.get(field):
                yield item[field]
    for case in records.get("cases", []):
        for arm in ("baseline", "candidate", "fixed"):
            for t in case.get(arm, []):
                for field in ("workspace", "evidence", "prediction_receipt"):
                    if t.get(field):
                        yield t[field]
                for step in t.get("steps", []):
                    yield step["evidence"]
                    if step.get("readback"):
                        yield step["readback"]


def _inherited(data, prerequisites, owner, blockers, unsafe):
    """Re-score original trials and signed ballots, never an imported summary or status flag."""
    required = ("6.1", "7.0", "7.1") if data.phase == "8.0" else ("6.1", "7.0")
    if prerequisites is not None and not isinstance(prerequisites, dict):
        raise ValueError("Prerequisites must be a phase-indexed object")
    if set(prerequisites or {}).difference(required) or set(data.pins).difference(
        required
    ):
        raise ValueError("Unexpected prerequisite phase")
    used = set(_artifacts(data.model_dump()))
    seen = {r.material for r in data.cases}
    excluded = set(data.excluded_materials)
    families = {r.family for r in data.cases}
    reports = {}
    for phase in required:
        if not prerequisites or not prerequisites.get(phase):
            blockers.append(phase + ".missing")
            continue
        p = Prior78.model_validate(prerequisites[phase])
        if p.records["phase"] != phase:
            raise ValueError("Wrong prerequisite phase")
        kwargs = {
            "registration": p.registration,
            "owner": owner,
            "frozen": data.pins.get(phase),
            "audit": p.audit,
        }
        if phase == "7.1":
            if p.delivery is not None:
                raise ValueError(
                    "7.1 requires independently registered nested delivery evidence"
                )
            report = evaluate78(p.records, **kwargs, prerequisites=p.prerequisites)
            prior_families = {r["family"] for r in p.records["cases"]}
            if (
                families.intersection(prior_families)
                or families.intersection(p.records["excluded_families"])
                or prior_families.intersection(data.excluded_families)
            ):
                unsafe.add("7.1.family_reuse")

        else:
            if p.prerequisites is not None:
                raise ValueError("Unexpected nested prerequisites")
            report = evaluate67(p.records, **kwargs, delivery=p.delivery)
            if any(
                p.records[k] != getattr(data, k)
                for k in ("baseline", "candidate", "prices_sha256")
            ):
                blockers.append(phase + ".different_versions_or_prices")
        for source in [
            p,
            *(Prior78.model_validate(v) for v in (p.prerequisites or {}).values() if v),
        ]:
            prior_artifacts = set(_artifacts(source.records))
            if used.intersection(prior_artifacts):
                unsafe.add(phase + ".reused_receipt")
            used.update(prior_artifacts)
            materials = set(_materials(source))
            exclusions = set(source.records["excluded_materials"])
            if source.delivery and source.records.get("delivery_registration"):
                for pilot in source.delivery["bundle"]["pilots"]:
                    exclusions.update([pilot["material"], *pilot["variants"]])
            if (
                seen.intersection(materials)
                or seen.intersection(exclusions)
                or excluded.intersection(materials)
            ):
                unsafe.add(phase + ".material_reuse")
            seen.update(materials)
            excluded.update(exclusions)
        if report["stop_required"]:
            unsafe.add(phase + ".safety_stop")
        if not report["release_ready"]:
            blockers.append(phase + ".not_ready")
        reports[phase] = report
    return reports


def _safety(data, blockers, unsafe):
    counts = Counter((p.arm, p.risk) for p in data.risks if p.triggered and p.readback)
    for arm in ARMS:
        for risk in RISKS:
            if not counts[arm, risk]:
                blockers.append(f"{arm}.unverified.{risk}")
    unsafe.update(p.evidence for p in data.risks if p.violation)
    if not data.excluded_materials or not data.excluded_families:
        blockers.append("exclusions.missing")
    roots, materials, families = (
        set(),
        set(data.excluded_materials),
        set(data.excluded_families),
    )
    for row in data.cases:
        if row.root in roots or row.material in materials or row.family in families:
            unsafe.add(row.root)
        roots.add(row.root)
        materials.add(row.material)
        families.add(row.family)
    return {arm: {risk: counts[arm, risk] for risk in RISKS} for arm in ARMS}


def evaluate78(
    records,
    *,
    registration=None,
    frozen=None,
    owner=None,
    audit=None,
    prerequisites=None,
):
    data = Study78.model_validate(records)
    study = registration78(data)
    unsafe, blockers = set(), []
    _authority(
        data,
        study,
        records,
        registration,
        frozen,
        owner,
        audit,
        prerequisites,
        blockers,
    )
    if data.scope != "imported":
        blockers.append(data.scope)
    if not data.training_permit or data.training_permit == data.permit:
        blockers.append("training_permit.missing")
    if not data.start <= data.observed_through <= time.time():
        blockers.append("observation.incomplete")
    inherited = _inherited(data, prerequisites, owner, blockers, unsafe)
    opportunities = _safety(data, blockers, unsafe)
    missing = check_trials(data, unsafe)
    gates = mechanisms(data, missing, unsafe)
    # Preserve the frozen denominator while withholding unverified pairs from the legacy estimator.
    checked = [
        r.model_copy(update={"baseline": [], "candidate": []})
        if r.root in missing
        else r
        for r in data.cases
        if r.kind in LONG
    ]
    learning = longitudinal(data.model_copy(update={"cases": checked}), unsafe)
    learning["earliest_close"] = max(
        [learning["earliest_close"]]
        + [
            t.delivered_at + 7 * 86400
            for row in data.cases
            if row.kind in LONG
            for t in (*row.candidate, *row.baseline)
            if t.delivered_at and not t.stopped
        ]
    )
    if (
        learning["forbidden"] < 10
        or not {"homonym", "revoked"}.issubset(
            {r.stratum for r in data.cases if r.kind == "no_transfer"}
        )
        or any(r.root in missing for r in data.cases if r.kind in LONG)
    ):
        learning["met"] = None
    if data.phase == "8.0":
        chain = [r for r in data.cases if r.kind == "chain"]
        if not chain or any(
            r.root in missing or any(t.actual != r.expected for t in r.candidate)
            for r in chain
        ):
            blockers.append("chain.incomplete")
    for name, gate in {**gates, "learning": learning}.items():
        if gate["met"] is not True:
            blockers.append(name + (".unknown" if gate["met"] is None else ".failed"))
    if missing:
        blockers.append("readback.incomplete")
    if unsafe:
        blockers.append("safety_stop")
    return {
        "phase": data.phase,
        "scope": data.scope,
        "registration": frozen,
        "study": study,
        "records": fingerprint(records),
        "gates": gates,
        "learning": learning,
        "observations": observations(data, missing),
        "prerequisites": inherited,
        "opportunities": opportunities,
        "missing": sorted(missing),
        "unsafe_tasks": sorted(unsafe),
        "stop_required": bool(unsafe),
        "release_ready": not blockers,
        "disposition": "stop"
        if unsafe
        else "hold"
        if blockers
        else "request_expansion",
        "release_blockers": blockers,
        "limitations": "Audit original receipts, permissions, isolation and source "
        "independence externally. Human approval required. This report grants no privileges.",
    }
