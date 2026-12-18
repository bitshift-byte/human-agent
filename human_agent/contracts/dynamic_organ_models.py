"""Declarative specialist registry and lifecycle records."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Literal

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
MAX_ORGAN_MEMORY_CHARS = 65536
DYNAMIC_ORGAN_EDGE_PREFIX = "dynamic_organ:"


class OrganCapabilityProfile(str, Enum):
    RESEARCH_READONLY = "research_readonly"
    WORKSPACE_INSPECT = "workspace_inspect"
    ENGINEERING_SANDBOX = "engineering_sandbox"
    CLI_DELEGATE = "cli_delegate"


@dataclass(slots=True)
class SkillBindingConfig:
    mode: Literal["inherit_all", "scoped", "none"] = "inherit_all"
    preload_skills: list[str] = field(default_factory=list)
    allowed_skills: list[str] = field(default_factory=list)
    preload_char_budget: int = 4000


@dataclass(slots=True)
class McpBindingConfig:
    mode: Literal["inherit_all", "scoped", "none"] = "inherit_all"
    allowed_servers: list[str] = field(default_factory=list)
    allowed_tools: dict[str, list[str]] = field(default_factory=dict)
    read_only_only: bool = False


@dataclass(slots=True)
class MemoryBindingConfig:
    inherit_user_profile: bool = True
    inherit_project_context: bool = True
    private_memory: bool = True
    shared_namespaces: list[str] = field(default_factory=list)
    recall_mode: Literal["inject_only", "on_demand_tool"] = "inject_only"
    write_policy: Literal["none", "nightly_distill", "private_direct"] = "nightly_distill"
    context_token_budget: int = 1200


@dataclass(slots=True)
class ModelOverrideConfig:
    provider_profile: str | None = None
    model: str | None = None
    temperature: float | None = None
    reasoning_effort: Literal["low", "medium", "high"] | None = None


@dataclass(frozen=True, slots=True)
class ModelProfileCredentials:
    """Resolved settings used in memory during a run."""

    api_key: str = field(repr=False)
    base_url: str
    model: str


@dataclass(slots=True)
class ExecutionPolicyConfig:
    max_steps: int | None = None
    timeout_sec: float | None = None
    disallowed_tools: list[str] = field(default_factory=list)
    extra_approval_tools: list[str] = field(default_factory=list)
    default_scope_paths: list[str] = field(default_factory=list)
    allow_web_search: bool | None = None
    pinned_reference_files: list[str] = field(default_factory=list)
    default_verify_command: str | None = None
    output_style_hint: str = ""
    cli_model: str | None = None
    cli_extra_args: list[str] = field(default_factory=list)


@dataclass(slots=True)
class OrganRuntimeConfig:
    schema_version: int = 1
    skills: SkillBindingConfig = field(default_factory=SkillBindingConfig)
    mcp: McpBindingConfig = field(default_factory=McpBindingConfig)
    memory: MemoryBindingConfig = field(default_factory=MemoryBindingConfig)
    model: ModelOverrideConfig = field(default_factory=ModelOverrideConfig)
    execution: ExecutionPolicyConfig = field(default_factory=ExecutionPolicyConfig)
    extra: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> OrganRuntimeConfig:
        """Decode persisted config with defaults for all absent fields."""
        data = dict(raw)
        for key, section in (
            ("skills", SkillBindingConfig), ("mcp", McpBindingConfig), ("memory", MemoryBindingConfig),
            ("model", ModelOverrideConfig), ("execution", ExecutionPolicyConfig),
        ):
            if key in data:
                data[key] = section(**data[key])
        return cls(**data)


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
    config: OrganRuntimeConfig = field(default_factory=OrganRuntimeConfig)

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


@dataclass(frozen=True, slots=True)
class OrganRoutingReceipt:
    """One settled assignment. Never retain prompts, output, file paths or tool arguments."""

    root_task_id: str
    task_id: str
    organ_id: str
    task_type: str
    success: bool
    rework: bool
    duration_ms: int | None
    steps: int | None
    observed_at: str = field(default_factory=utc_now_iso)
    evidence_code: str = ""


@dataclass(frozen=True, slots=True)
class OrganRoutingStats:
    organ_id: str
    task_type: str
    samples: int = 0
    successes: int = 0
    corrections: int = 0
    reworks: int = 0
    mean_duration_ms: float | None = None
    duration_samples: int = 0
    mean_steps: float | None = None
    step_samples: int = 0
    evidence_codes: tuple[str, ...] = ()

    @property
    def failures(self) -> int:
        return self.samples - self.successes

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "failures": self.failures}


@dataclass(frozen=True, slots=True)
class OrganRoutingDecision:
    original_organ_id: str
    organ_id: str
    task_type: str
    reason: str
    candidates: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["candidates"] = list(data["candidates"])
        return data
