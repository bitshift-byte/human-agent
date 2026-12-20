"""Bounded observations, watchlist entries, and structured appraisal proposals."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from uuid import uuid4

from .graph_models import utc_now_iso


class ProactiveMode(StrEnum):
    OFF = "off"
    OBSERVE_ONLY = "observe_only"
    ACTIVE = "active"


class ObservationSourceKind(StrEnum):
    WORKSPACE_FS = "workspace_fs"
    LOG_ANOMALY = "log_anomaly"
    TASK_WATCHDOG = "task_watchdog"
    WEBHOOK = "webhook"
    IM_AMBIENT = "im_ambient"
    PROSPECTIVE_DUE = "prospective_due"
    REFLECTION = "reflection"


class ReflectionKind(StrEnum):
    OPEN_GOAL = "open_goal"
    DECISION_CONFLICT = "decision_conflict"
    RECURRING_PROBLEM = "recurring_problem"
    SKILL_OPPORTUNITY = "skill_opportunity"


@dataclass(frozen=True, slots=True)
class ReflectionEvidence:
    """One scoped fact, request or task receipt from a current supervisor snapshot.

    The subject identifies the goal, decision slot, error signature or procedure.
    evidence_id identifies the independent source, never an individual retry.
    An inactive problem is a recovery marker. Skills require verified outcomes.
    """

    kind: ReflectionKind
    project_key: str
    session_id: str
    evidence_id: str
    subject: str
    detail: str = ""
    active: bool = True
    verified: bool = False
    occurred_at: float = 0.0
    group_key: str = field(default="", repr=False)


class AppraisalLevel(StrEnum):
    SILENT_LOG = "silent_log"
    INVESTIGATE_READONLY = "investigate_readonly"
    NOTIFY_YELLOW = "notify_yellow"
    PROPOSE_RED = "propose_red"


class FeedbackVerdict(StrEnum):
    HELPFUL = "helpful"
    HANDLED = "handled"
    DISMISSED = "dismissed"
    MUTE_SOURCE = "mute_source"


_SECRET = re.compile(
    r"(?i)(\b(?:authorization|api[_-]?key|(?:access|bot|verification)[_-]?token|"
    r"(?:client[_-]?)?secret|password|(?:set-)?cookie)[\"']?\s*[=:]\s*)"
    r"(?:bearer\s+)?(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s,;]+)"
    r"|\b(?:sk-|gh[pousr]_|github_pat_|xox[bpar]-)[a-zA-Z0-9_-]{12,}"
    r"|(?<=://)[^\s/@]+:[^\s/@]+(?=@)"
)


def observation_text(value: str, limit: int = 600) -> str:
    """Keep a compact display and prompt excerpt and mask common credential forms."""
    sanitized = _SECRET.sub(lambda m: (m.group(1) or "") + "[已隐藏]", value[: limit * 4])
    return " ".join(sanitized.split())[:limit]


def unit_score(value: float) -> float:
    return min(1.0, max(0.0, value)) if math.isfinite(value) else 0.0


@dataclass(frozen=True, slots=True)
class ObservationEvent:
    observation_id: str
    source_kind: ObservationSourceKind
    source_id: str
    fingerprint: str
    title: str
    summary: str
    raw_ref: str | None = None
    severity_hint: float = 0.3
    observed_at: str = field(default_factory=utc_now_iso)
    metadata: dict[str, Any] = field(default_factory=dict)
    session_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "title", observation_text(self.title, 100))
        object.__setattr__(self, "summary", observation_text(self.summary))
        object.__setattr__(self, "source_id", observation_text(self.source_id, 120))
        object.__setattr__(self, "severity_hint", unit_score(self.severity_hint))

    @classmethod
    def create(
        cls, source_kind: ObservationSourceKind, source_id: str, title: str, summary: str,
        *, incident_key: str = "", raw_ref: str | None = None, severity_hint: float = 0.3,
        session_id: str | None = None, metadata: dict[str, Any] | None = None,
    ) -> ObservationEvent:
        source_id, title, summary = observation_text(source_id, 120), observation_text(title, 100), observation_text(summary)
        identity = incident_key[:600] or f"{title}\n{summary}"
        fingerprint = hashlib.sha256(
            f"{source_kind}\0{source_id}\0{session_id or ''}\0{identity.casefold()}".encode("utf-8")
        ).hexdigest()
        return cls(
            uuid4().hex, source_kind, source_id, fingerprint, title, summary, raw_ref,
            unit_score(severity_hint), session_id=session_id, metadata=metadata or {},
        )


@dataclass(frozen=True, slots=True)
class ProspectiveIntention:
    intention_id: str
    title: str
    trigger_cues: list[str]
    condition_summary: str
    source_topic_id: str = ""
    session_id: str | None = None
    priority: float = 0.5
    expires_at: str | None = None
    status: str = "active"
    created_at: str = field(default_factory=utc_now_iso)


@dataclass(frozen=True, slots=True)
class SalienceVerdict:
    passed: bool
    salience_score: float
    threshold: float
    drop_reason: str = ""
    matched_intentions: list[str] = field(default_factory=list)
    lit_neuron_ids: list[str] = field(default_factory=list)
    features: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AppraisalDecision:
    level: AppraisalLevel
    is_real_problem: bool
    confidence: float
    urgency: float
    rationale: str
    user_notice: str = ""
    investigate_instruction: str = ""
    investigate_organ: str = "organ_search_eyes"
    proposed_action_instruction: str = ""
    resolved_intention_ids: list[str] = field(default_factory=list)
    new_intention: ProspectiveIntention | None = None
    proposed_action_kind: str = ""
    proposed_scope_paths: list[str] = field(default_factory=list)
    proposed_command: str = ""
    proposed_channel_id: str = ""
    proposed_message: str = ""
    delivery_label: str = ""
    delivery_revision: str = ""

    @classmethod
    def silent(cls, reason: str) -> AppraisalDecision:
        return cls(AppraisalLevel.SILENT_LOG, False, 0.0, 0.0, reason)


@dataclass(frozen=True, slots=True)
class AttentionFeedback:
    observation_id: str
    source_kind: ObservationSourceKind
    source_id: str
    verdict: FeedbackVerdict
    feedback_id: str = field(default_factory=lambda: uuid4().hex)
    created_at: str = field(default_factory=utc_now_iso)


@dataclass(frozen=True, slots=True)
class AttentionThreshold:
    threshold: float = 0.55
    cooldown_sec: int = 1800
    muted: bool = False
    helpful_count: int = 0
    dismissed_count: int = 0


@dataclass(frozen=True, slots=True)
class ProactiveBudgetPolicy:
    hourly_limit: int = 12
    daily_limit: int = 60


@dataclass(frozen=True, slots=True)
class BudgetUsage:
    hourly: int = 0
    daily: int = 0


@dataclass(frozen=True, slots=True)
class SalienceWeights:
    """Bounded, normalized feature weights for adaptive salience gating."""

    prior: float = 0.45
    intention: float = 0.30
    energy: float = 0.25

    @classmethod
    def normalized(cls, prior: float, intention: float, energy: float) -> SalienceWeights:
        low, high = 0.15, 0.70
        vals = [min(high, max(low, float(v) if math.isfinite(v) else 0.33)) for v in (prior, intention, energy)]
        # Iteratively clamp & renormalize so every component stays within [0.15, 0.70] and sums to 1.0.
        for _ in range(4):
            total = sum(vals)
            vals = [v / total for v in vals]
            clamped = [min(high, max(low, v)) for v in vals]
            if clamped == vals:
                break
            vals = clamped
        p = round(vals[0], 4)
        i = round(vals[1], 4)
        e = round(1.0 - p - i, 4)
        return cls(prior=p, intention=i, energy=e)


@dataclass(frozen=True, slots=True)
class ObservationAdmission:
    mode: ProactiveMode
    attention: AttentionThreshold
    budget: BudgetUsage
    duplicate: bool = False
    cooling_down: bool = False
