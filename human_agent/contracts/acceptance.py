"""Transient normalized evidence. Reports retain only bounded mismatch previews."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import json
from typing import Any


@dataclass(frozen=True, slots=True)
class SheetEvidence:
    names: tuple[str, ...]
    cells: dict[str, str] = field(default_factory=dict)
    formulas: dict[str, str] = field(default_factory=dict)
    csv: bool = False
    numeric: frozenset[str] = frozenset()
    issues: tuple[str, ...] = ()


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
            key=str(data["key"]),
            kind=str(data["kind"]),
            target=str(data.get("target") or ""),
            expected=data.get("expected"),
            pattern=str(data.get("pattern") or ""),
            tolerance=None if data.get("tolerance") is None else float(data["tolerance"]),
            required=bool(data.get("required", True)),
            description=str(data.get("description") or ""),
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
