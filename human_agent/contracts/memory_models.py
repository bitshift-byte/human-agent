"""Contracts for HCME v2 (Hippocampal-Cortical Memory Engine)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from .graph_models import utc_now_iso


def estimate_text_tokens(text: str) -> int:
    """Estimate token count for CJK + ASCII text cleanly without external tokenizers."""
    if not text:
        return 0
    cjk = sum(1 for ch in text if ord(ch) > 0x7F)
    ascii_chars = len(text) - cjk
    return max(1, round(cjk * 0.7 + ascii_chars * 0.28))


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
    compacted_milestones: list[dict[str, Any]] = field(default_factory=list)
    excluded_episode_ids: list[str] = field(default_factory=list)
    last_compacted_seq: int = 0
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
            compacted_milestones=[dict(m) for m in raw.get("compacted_milestones", ()) if isinstance(m, dict)],
            excluded_episode_ids=[str(x) for x in raw.get("excluded_episode_ids", ()) if str(x).strip()],
            last_compacted_seq=int(raw.get("last_compacted_seq", 0)),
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
    node_type: Literal["project", "topic", "entity", "preference", "specialist"]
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
    total_limit: int = 16000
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
        }
