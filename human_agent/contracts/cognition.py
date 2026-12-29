"""Bounded observations and study designs. Predictions cannot be supplied as verdicts."""

from typing import Annotated, Literal
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


def _check_label_chars(value: str) -> str:
    if any(ord(ch) < 32 for ch in value):
        raise ValueError("标签不能包含控制字符。")
    return value


Label = Annotated[str, Field(min_length=1, max_length=90), AfterValidator(_check_label_chars)]
Number = Annotated[float, Field(ge=-1e12, le=1e12, allow_inf_nan=False)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Observation(StrictModel):
    subject: Label
    context: Label
    metric: Label
    unit: Label
    source: Label
    line: int = Field(ge=1, le=10000000)
    start: int = Field(ge=0)
    end: int = Field(ge=1)
    value: Number
    ttl: int = Field(ge=1, le=86400 * 30)

    @model_validator(mode="after")
    def interval(self):
        if self.end <= self.start:
            raise ValueError("结束时间应晚于开始时间。")
        return self


class Study(StrictModel):
    versions: list[Label] = Field(min_length=2, max_length=2)
    loads: list[Number] = Field(min_length=2, max_length=2)
    matched: bool
    controlled: bool
    samples: list[Annotated[list[Number], Field(min_length=1, max_length=100)]] = Field(
        min_length=4, max_length=4
    )
    control_drift: bool = False
    failure_rate_exceeded: bool = False

    @model_validator(mode="after")
    def distinct(self):
        if self.versions[0] == self.versions[1] or not 0 <= self.loads[0] < self.loads[1]:
            raise ValueError("需要两个版本和递增的负载。")
        return self

class SourceGrant(StrictModel):
    """Input field names match the session board. Other purposes require fresh consent."""
    kind: Literal["file", "receipts"]
    path: str = Field(default="", max_length=90)
    ttl: int = Field(ge=1, le=2592000)
    first_line: int = Field(default=1, ge=1, le=10000)
    last_line: int = Field(default=10000, ge=1, le=10000)

    @model_validator(mode="after")
    def confined(self):
        if self.kind == "file":
            if (not self.path.endswith((".txt", ".csv", ".md")) or
                    any(ch in "\\:" or ord(ch) < 32 for ch in self.path) or
                    any(not s or s.startswith(".") for s in self.path.split("/")) or
                    self.first_line > self.last_line):
                raise ValueError("请选择工作区内的文本或指标表。")
        elif self.path:
            raise ValueError("回执不需要文件。")
        return self



class DevelopmentPolicy(StrictModel):
    learning: bool = False
    planning: bool = False
    team: bool = False
    adaptive: bool = False
    disabled: list[Literal["skills","experiments","forecast","curriculum","memory","world",
                           "simulation","hierarchy","evolution","transfer"]] = Field(default_factory=list,max_length=10)


class TrialScope(StrictModel):
    method_version: Label
    purpose: Literal["trial"]
    max_uses: int = Field(ge=1, le=5)
    valid_days: int = Field(ge=1, le=7)


class ReviewAction(StrictModel):
    """Pure transforms on a finite packet. There is no command or tool field."""
    operation: Literal["version_pair", "unique_entity", "partition_keys", "currency", "duration", "mass", "compare"]
    accepts: Literal["rows", "versions", "pair", "normalized"]
    produces: Literal["rows", "versions", "pair", "normalized", "finding"]
    effect: Literal["read_only"] = "read_only"
    max_rows: Literal[100] = 100


from dataclasses import dataclass
from enum import StrEnum


class TrustTier(StrEnum):
    """Progressive trust tiers separating silent observation from irreversible actions."""

    TIER_0_OBSERVE = "tier_0_observe"
    TIER_1_ADVISORY = "tier_1_advisory"
    TIER_2_REVERSIBLE_WRITE = "tier_2_reversible_write"
    TIER_3_IRREVERSIBLE = "tier_3_irreversible"


@dataclass(frozen=True, slots=True)
class TrustDecision:
    tier: TrustTier
    action: str
    allowed: bool
    require_approval: bool
    shadow_only: bool
    reason: str


@dataclass(frozen=True, slots=True)
class ProceduralKnowledgeItem:
    """Unified read-only projection over habits, skills, methods, and lessons."""

    item_id: str
    source_kind: Literal["habit", "skill", "method", "lesson"]
    scope: str
    trigger_tags: tuple[str, ...]
    guidance: str
    confidence: float
    verified_count: int
    status: str
    version: str = "1"
    conflicts_with: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class UnifiedFactSummary:
    """Unified read-only view across memory bi-temporal edges and cognition facts."""

    fact_key: str
    subject: str
    relation: str
    value: str
    unit: str
    source_layer: Literal["memory_bitemporal", "cognition_fact"]
    state: str
    valid_from: str = ""
    known_at: str = ""
    invalidated_at: str = ""


@dataclass(frozen=True, slots=True)
class IntuitionPack:
    """Bounded System-2 -> System-1 pre-dispatch intuition bundle."""

    check_before_submit: tuple[str, ...] = ()
    pitfall_guards: tuple[str, ...] = ()
    preferred_methods: tuple[str, ...] = ()
    applied_item_ids: tuple[str, ...] = ()
    char_count: int = 0

    def render_prompt_block(self) -> str:
        lines: list[str] = []
        if self.pitfall_guards:
            lines.append("【提交前避坑提醒】")
            lines.extend(f"- {item}" for item in self.pitfall_guards)
        if self.preferred_methods:
            lines.append("【优先复用已验证方法】")
            lines.extend(f"- {item}" for item in self.preferred_methods)
        if self.check_before_submit:
            lines.append("【提交前自查清单】")
            lines.extend(f"- {item}" for item in self.check_before_submit)
        return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class BrainState:
    """Current focus only. Tasks, topic history and facts retain their own authorities."""

    request_id: str
    topic_id: str
    goal: str
    phase: str
    action: str = ""
    active_ids: tuple[str, ...] = ()
    concepts: tuple[str, ...] = ()
    recalled: int = 0
    missing: str = ""
    root: str = ""
    attempt: str = ""
    organ: str = ""
    expected: tuple[str, ...] = ()
    risks: tuple[str, ...] = ()
    outcome: str = ""
    first_pass: bool | None = None
    used_tokens: int | None = None
