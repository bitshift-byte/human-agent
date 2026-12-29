"""Graph data envelopes: Neuron, Synapse, and ActivationTrace."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, ClassVar, Literal


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def is_short_ascii_cue(cue: str) -> bool:
    return 0 < len(cue) <= 2 and cue.isascii() and cue.isalpha()


_ASCII_LOWER = frozenset("abcdefghijklmnopqrstuvwxyz")


def short_ascii_cues(text: str) -> set[str]:
    lower = text.lower()
    cues: set[str] = set()
    i = 0
    n = len(lower)
    while i < n:
        if lower[i] in _ASCII_LOWER:
            j = i + 1
            while j < n and lower[j] in _ASCII_LOWER:
                j += 1
            if j - i <= 2:
                cues.add(lower[i:j])
            i = j
        else:
            i += 1
    return cues


class NeuronType(str, Enum):
    CONCEPT = "concept"
    HABIT = "habit"
    ORGAN = "organ"
    PEER = "peer"


class SynapseStatus(str, Enum):
    TRIAL = "trial"
    ACTIVE = "active"
    EXPIRED = "expired"


@dataclass(slots=True)
class Neuron:
    """Single lightweight neuron: dendrite cues + 1-sentence nucleus + optional file pointer."""

    neuron_id: str
    neuron_type: NeuronType
    title: str
    trigger_cues: list[str]
    core_summary: str
    doc_path: str | None = None
    topic_key: str | None = None
    activation_count: int = 0
    last_activated_at: str | None = None
    retired_at: str | None = None
    habit_origin: Literal["unknown", "explicit", "inferred", "demo"] = "unknown"

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["neuron_type"] = self.neuron_type.value
        return data


@dataclass(slots=True)
class Synapse:
    """Weighted, temporal-locked synaptic connection between two neurons."""

    TRIAL_HABIT_WEIGHT: ClassVar[float] = 0.62

    edge_id: str
    from_id: str
    to_id: str
    weight: float = 0.55
    status: SynapseStatus = SynapseStatus.TRIAL
    success_streak: int = 0
    valid_from: str = field(default_factory=utc_now_iso)
    valid_until: str | None = None
    last_fired_at: str | None = None
    last_decay_night: str | None = None

    @classmethod
    def habit_feedback(cls, habit_id: str) -> Synapse:
        """Credit a directly matched rule without inventing a concept or specialist."""
        return cls(f"habit_feedback:{habit_id}", habit_id, habit_id, weight=cls.TRIAL_HABIT_WEIGHT)

    @property
    def is_habit_feedback(self) -> bool:
        return self.from_id == self.to_id and self.edge_id == f"habit_feedback:{self.from_id}"

    @property
    def is_live(self) -> bool:
        return self.status != SynapseStatus.EXPIRED and self.valid_until is None and self.weight > 0.12

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value
        return data


@dataclass(slots=True)
class ActivatedNode:
    neuron: Neuron
    energy: float
    via_edges: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "neuron": self.neuron.to_dict(),
            "energy": round(self.energy, 4),
            "via_edges": list(self.via_edges),
        }


@dataclass(slots=True)
class ActivationTrace:
    cue_text: str
    seed_ids: list[str]
    top_nodes: list[ActivatedNode]
    traversed_edges: list[str]
    elapsed_ms: float
    organ_energies: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cue_text": self.cue_text,
            "seed_ids": list(self.seed_ids),
            "top_nodes": [n.to_dict() for n in self.top_nodes],
            "traversed_edges": list(self.traversed_edges),
            "elapsed_ms": round(self.elapsed_ms, 3),
        }


@dataclass(slots=True)
class SleepReport:
    merged_count: int
    decayed_count: int
    pruned_count: int
    summary: str
    distilled_count: int = 0
    success: bool = True
    organ_profile_changes: list[str] = field(default_factory=list)
    organ_lifecycle_changes: list[str] = field(default_factory=list)
    skill_drafts_created: int = 0
    precompiled_facts: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
