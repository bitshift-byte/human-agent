"""Transient normalized evidence. Reports retain only bounded mismatch previews."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ReviewReference(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    document: str = Field(min_length=1, max_length=512)
    line: int = Field(ge=1)


class ProposedLineEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    line: int = Field(ge=1)
    replacement: str = Field(min_length=1, max_length=1024)


class SemanticReview(BaseModel):
    """A proposal. Only the caller can bind these references to captured file versions."""

    model_config = ConfigDict(extra="forbid", strict=True)
    status: Literal["passed", "failed", "unknown"]
    detail: str = Field(min_length=1, max_length=600)
    references: list[ReviewReference] = Field(max_length=16)
    correction: ProposedLineEdit | None = None

    def has_evidence_for(self, documents: dict[str, str]) -> bool:
        if {ref.document for ref in self.references} != set(documents):
            return False
        lines = {name: text.splitlines() for name, text in documents.items()}
        return all(1 <= ref.line <= len(lines[ref.document])
                   and bool(lines[ref.document][ref.line - 1].strip()) for ref in self.references)


VerificationMode = Literal["invariant", "executable", "schema", "judge"]
CriterionSeverity = Literal["hard", "soft"]
VerdictStatus = Literal["passed", "failed", "unknown"]
AcceptanceLayer = Literal["facts", "contract", "semantic"]
AcceptanceTier = Literal[0, 1, 2]


@dataclass(frozen=True, slots=True)
class CriterionSpec:
    """One atomic, verifiable success criterion attached at dispatch time."""

    id: str
    description: str
    mode: VerificationMode = "judge"
    severity: CriterionSeverity = "hard"
    check_expr: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "description": self.description,
            "mode": self.mode,
            "severity": self.severity,
            "check_expr": self.check_expr,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CriterionSpec:
        return cls(
            id=str(data["id"]),
            description=str(data["description"]),
            mode=data.get("mode", "judge"),
            severity=data.get("severity", "hard"),
            check_expr=data.get("check_expr"),
        )


@dataclass(frozen=True, slots=True)
class CriterionVerdict:
    """Structured result for one criterion with mandatory evidence when failing."""

    criterion_id: str
    layer: AcceptanceLayer
    status: VerdictStatus
    severity: CriterionSeverity
    detail: str
    evidence: str = ""
    fix_hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "criterion_id": self.criterion_id,
            "layer": self.layer,
            "status": self.status,
            "severity": self.severity,
            "detail": self.detail,
        }
        if self.evidence:
            out["evidence"] = self.evidence
        if self.fix_hint:
            out["fix_hint"] = self.fix_hint
        return out


@dataclass(frozen=True, slots=True)
class AcceptanceReceipt:
    """Unified structured acceptance outcome."""

    root: str
    tier: AcceptanceTier
    outcome: VerdictStatus
    items: tuple[CriterionVerdict, ...]
    repair_count: int = 0
    corrected: bool = False
    manifest: tuple[dict[str, str], ...] = ()
    judge_tokens: int | None = None
    judge_duration_ms: int | None = None

    @property
    def repair_hint(self) -> str:
        lines: list[str] = []
        for item in self.items:
            if item.status == "failed" and item.severity == "hard":
                parts = [f"[{item.criterion_id}] {item.detail}"]
                if item.evidence:
                    parts.append(f"依据：{item.evidence}")
                if item.fix_hint:
                    parts.append(f"修复建议：{item.fix_hint}")
                lines.append("；".join(parts))
        return "\n".join(lines)

    def to_audit_dict(self) -> dict[str, Any]:
        checks = [
            {
                "key": item.criterion_id,
                "layer": item.layer,
                "status": item.status,
                "severity": item.severity,
                "detail": item.detail,
                **({"evidence": item.evidence} if item.evidence else {}),
                **({"fix_hint": item.fix_hint} if item.fix_hint else {}),
            }
            for item in self.items
        ]
        return {
            "root": self.root,
            "tier": self.tier,
            "outcome": self.outcome,
            "checks": checks,
            "repair_count": self.repair_count,
            "corrected": self.corrected,
            "manifest": list(self.manifest),
            "judge_tokens": self.judge_tokens,
            "judge_duration_ms": self.judge_duration_ms,
        }


@dataclass(frozen=True, slots=True)
class AssertionRule:
    """One safe, deterministic assertion executed without eval/exec."""

    key: str
    kind: str
    target: str = ""
    expected: Any = None
    pattern: str = ""
    tolerance: float | None = None
    required: bool = True
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "kind": self.kind,
            "target": self.target,
            "expected": self.expected,
            "pattern": self.pattern,
            "tolerance": self.tolerance,
            "required": self.required,
            "description": self.description,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AssertionRule:
        return cls(
            str(data["key"]),
            str(data["kind"]),
            str(data.get("target") or ""),
            data.get("expected"),
            str(data.get("pattern") or ""),
            None if data.get("tolerance") is None else float(data["tolerance"]),
            bool(data.get("required", True)),
            str(data.get("description") or ""),
        )


@dataclass(frozen=True, slots=True)
class VerificationContract:
    """Task-specific, reviewable, sandbox-free assertion contract."""

    contract_id: str
    version: int
    artifact: str
    rules: tuple[AssertionRule, ...]
    sources: tuple[str, ...] = ()
    approved_by: str = ""
    digest: str = ""

    def compute_digest(self) -> str:
        payload = {
            "contract_id": self.contract_id,
            "version": self.version,
            "artifact": self.artifact,
            "sources": list(self.sources),
            "rules": [r.to_dict() for r in self.rules],
        }
        return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_id": self.contract_id,
            "version": self.version,
            "artifact": self.artifact,
            "sources": list(self.sources),
            "approved_by": self.approved_by,
            "digest": self.digest or self.compute_digest(),
            "rules": [r.to_dict() for r in self.rules],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VerificationContract:
        rules = tuple(
            r if isinstance(r, AssertionRule) else AssertionRule.from_dict(r)
            for r in (data.get("rules") or ())
        )
        contract = cls(
            contract_id=str(data["contract_id"]),
            version=int(data.get("version", 1)),
            artifact=str(data.get("artifact") or ""),
            rules=rules,
            sources=tuple(str(s) for s in (data.get("sources") or ())),
            approved_by=str(data.get("approved_by") or ""),
            digest=str(data.get("digest") or ""),
        )
        if not contract.digest:
            return cls(
                contract_id=contract.contract_id,
                version=contract.version,
                artifact=contract.artifact,
                rules=contract.rules,
                sources=contract.sources,
                approved_by=contract.approved_by,
                digest=contract.compute_digest(),
            )
        return contract


@dataclass(frozen=True, slots=True)
class TargetedReplacement:
    """Exact single-occurrence replacement preserving all untouched bytes."""

    old: str
    new: str
    anchor_before: str = ""
    anchor_after: str = ""
