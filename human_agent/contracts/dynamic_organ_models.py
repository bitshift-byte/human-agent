"""Declarative specialist registry and lifecycle records."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum

from .graph_models import utc_now_iso


class OrganOrigin(str, Enum):
    BUILTIN = "builtin"
    MANUAL = "manual"
    BRAIN_GENERATED = "brain_generated"


class OrganLifecycleStatus(str, Enum):
    TRIAL = "trial"
    ACTIVE = "active"
    DORMANT = "dormant"
    RETIRED = "retired"


ROUTABLE_ORGAN_STATUSES = frozenset({OrganLifecycleStatus.TRIAL, OrganLifecycleStatus.ACTIVE})
MAX_SKILL_CHARS = 8000
DYNAMIC_ORGAN_EDGE_PREFIX = "dynamic_organ:"


class OrganCapabilityProfile(str, Enum):
    RESEARCH_READONLY = "research_readonly"
    WORKSPACE_INSPECT = "workspace_inspect"
    ENGINEERING_SANDBOX = "engineering_sandbox"
    CLI_DELEGATE = "cli_delegate"


@dataclass(slots=True)
class DynamicOrganSpec:
    organ_id: str
    topic_key: str
    display_name: str
    origin: OrganOrigin
    capability_profile: OrganCapabilityProfile
    trigger_cues: list[str]
    core_summary: str
    skill_doc_path: str
    allowed_tools: list[str] = field(default_factory=list)
    runtime_backend: str = "langgraph"
    status: OrganLifecycleStatus = OrganLifecycleStatus.TRIAL
    pinned: bool = False
    weight: float = 0.62
    success_streak: int = 0
    consecutive_failures: int = 0
    total_passed: int = 0
    total_failed: int = 0
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    last_used_at: str | None = None
    last_decay_night: str | None = None
    retired_at: str | None = None
    retired_reason: str | None = None
    dormant_at: str | None = None

    @property
    def total_runs(self) -> int:
        return self.total_passed + self.total_failed

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(slots=True)
class SpecialistProposal:
    topic_key: str
    display_name: str
    capability_profile: OrganCapabilityProfile
    trigger_cues: list[str]
    core_summary: str
    skill_markdown: str
    anchor_concept_id: str | None = None
    rationale: str = ""


@dataclass(frozen=True, slots=True)
class OrganOutcome:
    root_task_id: str
    organ_id: str
    success: bool
    followup_round: int = 0
    spinal_violation: bool = False
    observed_at: str = field(default_factory=utc_now_iso)
    credited_weight: float = 0.0
