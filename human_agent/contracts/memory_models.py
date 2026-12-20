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


@dataclass(frozen=True, slots=True)
class ContextWindowPolicy:
    """Clamped sawtooth context window policy derived from the configured model window."""

    model_window: int = 32000
    base_ratio: float = 0.20
    high_water_ratio: float = 0.70
    payload_fold_tokens: int = 500
    min_base_tokens: int = 4000
    max_base_tokens: int = 20000
    min_high_water_tokens: int = 12000
    max_high_water_tokens: int = 64000
    omitted_index_max_items: int = 8
    omitted_index_max_tokens: int = 240
    exempt_recent_turns: int = 2

    @property
    def base_budget(self) -> int:
        raw = int(self.model_window * self.base_ratio)
        base = max(self.min_base_tokens, min(self.max_base_tokens, raw))
        if self.model_window < self.min_base_tokens * 2:
            base = max(400, min(base, int(self.model_window * 0.35)))
        return base

    @property
    def high_water(self) -> int:
        raw = int(self.model_window * self.high_water_ratio)
        hw = min(self.max_high_water_tokens, raw)
        if self.model_window >= 20000:
            hw = max(self.min_high_water_tokens, hw)
        return max(hw, min(int(self.model_window * 0.80), self.base_budget * 2))

    @property
    def pinned_quota(self) -> int:
        return max(200, int(self.base_budget * 0.20))

    @property
    def tail_quota(self) -> int:
        return max(400, int(self.base_budget * 0.40))

    @property
    def ranked_quota(self) -> int:
        return max(400, self.base_budget - self.pinned_quota - self.tail_quota)

    @property
    def output_reserve(self) -> int:
        return min(
            max(256, self.model_window // 4),
            min(4096, max(1024, int(self.model_window * 0.15))),
        )

    def to_dict(self) -> dict[str, int]:
        return {
            "model_window": self.model_window,
            "base_budget": self.base_budget,
            "high_water": self.high_water,
            "pinned_quota": self.pinned_quota,
            "tail_quota": self.tail_quota,
            "ranked_quota": self.ranked_quota,
            "output_reserve": self.output_reserve,
            "payload_fold_tokens": self.payload_fold_tokens,
        }


@dataclass(slots=True)
class OmittedIndexItem:
    """Compact directory stub pointing to an episode omitted from the current epoch."""

    episode_id: str
    age_hours: float
    label: str
    artifact_paths: list[str] = field(default_factory=list)
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ContextEpochState:
    """Serializable sawtooth epoch state for one conversation topic."""

    epoch_id: str
    topic_id: str
    epoch_event: str = "cold_start"
    anchor_turns: list[dict[str, str]] = field(default_factory=list)
    anchor_episode_ids: list[str] = field(default_factory=list)
    appended_turns: list[dict[str, str]] = field(default_factory=list)
    appended_request_ids: list[str] = field(default_factory=list)
    folded_episode_ids: list[str] = field(default_factory=list)
    omitted_index: list[dict[str, Any]] = field(default_factory=list)
    anchor_tokens: int = 0
    estimated_tokens: int = 0
    base_budget: int = 6400
    high_water: int = 22400
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ContextEpochState:
        return cls(
            epoch_id=str(raw.get("epoch_id", "")),
            topic_id=str(raw.get("topic_id", "")),
            epoch_event=str(raw.get("epoch_event") or "cold_start"),
            anchor_turns=[
                {"role": str(t.get("role", "user")), "content": str(t.get("content", ""))}
                for t in raw.get("anchor_turns", ()) if isinstance(t, dict)
            ],
            anchor_episode_ids=[str(x) for x in raw.get("anchor_episode_ids", ()) if str(x).strip()],
            appended_turns=[
                {
                    "role": str(t.get("role", "user")),
                    "content": str(t.get("content", "")),
                    **({"request_id": str(t["request_id"])} if t.get("request_id") else {}),
                }
                for t in raw.get("appended_turns", ()) if isinstance(t, dict)
            ],
            appended_request_ids=[str(x) for x in raw.get("appended_request_ids", ()) if str(x).strip()],
            folded_episode_ids=[str(x) for x in raw.get("folded_episode_ids", ()) if str(x).strip()],
            omitted_index=[dict(x) for x in raw.get("omitted_index", ()) if isinstance(x, dict)],
            anchor_tokens=int(raw.get("anchor_tokens", 0)),
            estimated_tokens=int(raw.get("estimated_tokens", 0)),
            base_budget=int(raw.get("base_budget", 6400)),
            high_water=int(raw.get("high_water", 22400)),
            created_at=str(raw.get("created_at") or utc_now_iso()),
        )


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
    omitted_index: list[OmittedIndexItem] = field(default_factory=list)
    epoch_event: str = ""
    folded_episode_ids: list[str] = field(default_factory=list)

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
            "omitted_index": [item.to_dict() for item in self.omitted_index],
            "epoch_event": self.epoch_event,
            "folded_episode_ids": list(self.folded_episode_ids),
        }
