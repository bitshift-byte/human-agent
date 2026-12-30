"""Contracts for V3.0 Unified Associative Memory Graph and 「1+1+1」 Consciousness Frame."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from .graph_models import utc_now_iso

UnifiedNodeKind = Literal["episode", "fact", "habit", "actor"]
UnifiedEdgeKind = Literal["RELATES_TO", "SUPERSEDES", "SOLVED_BY", "CO_ACTIVATED"]
UnifiedNodeStatus = Literal["trial", "active", "expired"]


def estimate_text_tokens(text: str) -> int:
    """Estimate token count for CJK + ASCII text cleanly without external tokenizers."""
    if not text:
        return 0
    cjk = sum(1 for ch in text if ord(ch) > 0x7F)
    ascii_chars = len(text) - cjk
    return max(1, round(cjk * 0.7 + ascii_chars * 0.28))


@dataclass(slots=True)
class UnifiedMemoryNode:
    """Single node in the Unified Memory Graph: Episode, Fact, Habit/Skill, or Actor."""

    node_id: str
    node_kind: UnifiedNodeKind
    project_key: str
    title: str
    summary: str
    pointer_uri: str = ""
    status: UnifiedNodeStatus = "active"
    credit_weight: float = 0.62
    pinned: bool = False
    stability_hours: float = 168.0
    access_count: int = 0
    last_accessed_at: str | None = None
    valid_from: str = field(default_factory=utc_now_iso)
    valid_until: str | None = None
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    metadata: dict[str, Any] = field(default_factory=dict)
    namespace: str = "global"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class UnifiedMemoryEdge:
    """Directed synapse in the Unified Memory Graph (RELATES_TO / SUPERSEDES / SOLVED_BY / CO_ACTIVATED)."""

    edge_id: str
    src_id: str
    edge_kind: UnifiedEdgeKind
    dst_id: str
    label: str = ""
    weight: float = 0.60
    confidence: float = 0.85
    status: UnifiedNodeStatus = "active"
    source_episode_id: str | None = None
    valid_from: str = field(default_factory=utc_now_iso)
    valid_until: str | None = None
    superseded_by: str | None = None
    recorded_at: str = field(default_factory=utc_now_iso)
    project_key: str = "default"
    namespace: str = "global"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class EncodedFactChange:
    """Structured bi-temporal fact proposal extracted by the zero-regex async encoder."""

    subject: str
    attribute: str
    value: str
    fact_text: str
    supersedes_previous: bool = True
    confidence: float = 0.88

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class EncodedEpisodePayload:
    """Strict structured output from the background async memory encoder (zero regex)."""

    episode_summary: str
    entities: list[str] = field(default_factory=list)
    fact_changes: list[EncodedFactChange] = field(default_factory=list)
    solved_by_actor_id: str | None = None
    solved_by_label: str = ""
    co_activated_ids: list[str] = field(default_factory=list)
    importance: float = 0.55

    def to_dict(self) -> dict[str, Any]:
        return {
            "episode_summary": self.episode_summary,
            "entities": list(self.entities),
            "fact_changes": [f.to_dict() for f in self.fact_changes],
            "solved_by_actor_id": self.solved_by_actor_id,
            "solved_by_label": self.solved_by_label,
            "co_activated_ids": list(self.co_activated_ids),
            "importance": self.importance,
        }


@dataclass(frozen=True, slots=True)
class ConsciousnessFramePolicy:
    """Budget policy for the constant ~1.5K-2.5K token 「1+1+1」 Consciousness Frame."""

    model_window: int = 32000
    echoic_max_turns: int = 2
    echoic_cap_tokens: int = 420
    associative_cap_tokens: int = 1220
    invariants_cap_tokens: int = 360
    associative_top_k: int = 10
    payload_fold_tokens: int = 380

    @property
    def target_frame_tokens(self) -> int:
        return self.echoic_cap_tokens + self.associative_cap_tokens + self.invariants_cap_tokens

    @property
    def output_reserve(self) -> int:
        return min(
            max(256, self.model_window // 4),
            min(4096, max(1024, int(self.model_window * 0.15))),
        )

    def to_dict(self) -> dict[str, int]:
        return {
            "model_window": self.model_window,
            "target_frame_tokens": self.target_frame_tokens,
            "echoic_max_turns": self.echoic_max_turns,
            "echoic_cap_tokens": self.echoic_cap_tokens,
            "associative_cap_tokens": self.associative_cap_tokens,
            "invariants_cap_tokens": self.invariants_cap_tokens,
            "associative_top_k": self.associative_top_k,
            "output_reserve": self.output_reserve,
            "payload_fold_tokens": self.payload_fold_tokens,
        }


@dataclass(slots=True)
class EchoicBuffer:
    """Layer 1 (~400 tok): verbatim last 1-2 exchanges + current active goal for seamless coreference."""

    recent_turns: list[dict[str, str]] = field(default_factory=list)
    current_goal: str = ""
    topic_title: str = ""
    tokens: int = 0
    folded_episode_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AssociativeNodeItem:
    """One activated node surfaced in Layer 2 (~1.2K tok) from the Unified Memory Graph."""

    node_id: str
    node_kind: UnifiedNodeKind
    title: str
    summary: str
    pointer_uri: str = ""
    score: float = 0.0
    semantic_score: float = 0.0
    ppr_score: float = 0.0
    ebbinghaus_stability: float = 1.0
    credit_weight: float = 0.62
    age_hours: float = 0.0
    via_edge_kinds: list[str] = field(default_factory=list)
    reason: str = ""
    artifact_paths: list[str] = field(default_factory=list)
    actor_meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ActiveInvariantItem:
    """One pinned hard constraint or active bi-temporal fact in Layer 3 (~300 tok)."""

    invariant_id: str
    fact_text: str
    kind: Literal["fact", "constraint", "decision", "rejected", "profile"] = "fact"
    src_id: str = ""
    relation: str = ""
    valid_from: str = ""
    source_episode_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ConsciousnessFrameBudget:
    """Token breakdown across the three fixed-budget layers of the Consciousness Frame."""

    target_tokens: int = 2000
    echoic_tokens: int = 0
    associative_tokens: int = 0
    invariants_tokens: int = 0
    used_total: int = 0
    echoic_cap: int = 420
    associative_cap: int = 1220
    invariants_cap: int = 360

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


@dataclass(slots=True)
class ConsciousnessFrame:
    """Complete 「1+1+1」 Consciousness Frame assembled fresh on every supervisor turn (~1.5K-2.5K tok)."""

    frame_id: str
    topic_id: str
    project_key: str
    echoic: EchoicBuffer
    associative_nodes: list[AssociativeNodeItem] = field(default_factory=list)
    active_invariants: list[ActiveInvariantItem] = field(default_factory=list)
    historical_facts: list[BiTemporalEdge] = field(default_factory=list)
    budget: ConsciousnessFrameBudget = field(default_factory=ConsciousnessFrameBudget)
    assembly_ms: float = 0.0
    funnel: dict[str, int] = field(default_factory=dict)
    pointers_available: bool = False
    embedding_status: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "topic_id": self.topic_id,
            "project_key": self.project_key,
            "echoic": self.echoic.to_dict(),
            "associative_nodes": [item.to_dict() for item in self.associative_nodes],
            "active_invariants": [item.to_dict() for item in self.active_invariants],
            "historical_facts": [item.to_dict() for item in self.historical_facts],
            "budget": self.budget.to_dict(),
            "assembly_ms": round(self.assembly_ms, 2),
            "funnel": dict(self.funnel),
            "pointers_available": self.pointers_available,
            "embedding_status": dict(self.embedding_status),
        }


@dataclass(slots=True)
class WorkingStateCard:
    topic_id: str
    project_key: str
    title: str
    goal: str = ""
    constraints: list[str] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    rejected_options: list[str] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    key_artifacts: list[str] = field(default_factory=list)
    excluded_episode_ids: list[str] = field(default_factory=list)
    updated_at: str = field(default_factory=utc_now_iso)
    goal_after_seq: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> WorkingStateCard:
        return cls(
            topic_id=str(raw.get("topic_id", "")),
            project_key=str(raw.get("project_key", "default")),
            title=str(raw.get("title", "")),
            goal=str(raw.get("goal", "")),
            constraints=[str(x) for x in raw.get("constraints", ()) if str(x).strip()],
            decisions=[dict(d) for d in raw.get("decisions", ()) if isinstance(d, dict)],
            rejected_options=[str(x) for x in raw.get("rejected_options", ()) if str(x).strip()],
            open_questions=[str(x) for x in raw.get("open_questions", ()) if str(x).strip()],
            key_artifacts=[str(x) for x in raw.get("key_artifacts", ()) if str(x).strip()],
            excluded_episode_ids=[str(x) for x in raw.get("excluded_episode_ids", ()) if str(x).strip()],
            goal_after_seq=int(raw.get("goal_after_seq", 0)),
            updated_at=str(raw.get("updated_at") or utc_now_iso()),
        )


@dataclass(slots=True)
class MemoryEpisode:
    episode_id: str
    session_id: str
    topic_id: str
    project_key: str
    sequence: int
    user_text: str
    assistant_text: str
    summary: str = ""
    artifact_paths: list[str] = field(default_factory=list)
    importance: float = 0.5
    stability_hours: float = 72.0
    access_count: int = 0
    last_accessed_at: str | None = None
    created_at: str = field(default_factory=utc_now_iso)
    namespace: str = "global"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MemoryNode:
    node_id: str
    node_type: Literal["project", "topic", "entity", "preference", "specialist", "constraint", "workspace"]
    project_key: str
    title: str
    summary: str
    pinned: bool = False
    stability_hours: float = 168.0
    access_count: int = 0
    last_accessed_at: str | None = None
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    namespace: str = "global"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class BiTemporalEdge:
    edge_id: str
    src_id: str
    relation: str
    dst_id: str
    fact_text: str
    source_episode_id: str | None = None
    confidence: float = 0.8
    weight: float = 0.5
    valid_from: str = field(default_factory=utc_now_iso)
    valid_until: str | None = None
    superseded_by: str | None = None
    recorded_at: str = field(default_factory=utc_now_iso)
    namespace: str = "global"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class RecalledEpisode:
    episode_id: str
    session_id: str
    topic_id: str
    title: str
    summary: str
    artifact_paths: list[str]
    created_at: str
    score: float
    age_hours: float
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ContextTokenBudget:
    total_limit: int = 2000
    zone_a_tokens: int = 0
    zone_b_tokens: int = 0
    zone_c_tokens: int = 0
    zone_d_tokens: int = 0
    zone_e_tokens: int = 0
    used_total: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MemoryContextBundle:
    topic_id: str
    project_key: str
    working_state: WorkingStateCard
    recent_episodes: list[RecalledEpisode] = field(default_factory=list)
    active_facts: list[BiTemporalEdge] = field(default_factory=list)
    historical_facts: list[BiTemporalEdge] = field(default_factory=list)
    hot_turns: list[dict[str, str]] = field(default_factory=list)
    budget: ContextTokenBudget = field(default_factory=ContextTokenBudget)
    assembly_ms: float = 0.0
    funnel: dict[str, int] = field(default_factory=dict)
    consciousness_frame: ConsciousnessFrame | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "topic_id": self.topic_id,
            "project_key": self.project_key,
            "working_state": self.working_state.to_dict(),
            "recent_episodes": [item.to_dict() for item in self.recent_episodes],
            "active_facts": [item.to_dict() for item in self.active_facts],
            "historical_facts": [item.to_dict() for item in self.historical_facts],
            "hot_turns": list(self.hot_turns),
            "budget": self.budget.to_dict(),
            "assembly_ms": round(self.assembly_ms, 2),
            "funnel": dict(self.funnel),
            **({"consciousness_frame": self.consciousness_frame.to_dict()} if self.consciousness_frame is not None else {}),
        }
