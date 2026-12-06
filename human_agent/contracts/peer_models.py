"""Public data exchanged by instances in a collaboration space."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, get_args

PeerCapability = Literal["engineering", "testing", "research", "report", "data_analysis", "legal"]
PEER_CAPABILITIES = get_args(PeerCapability)
PEER_EDGE_ID_PREFIX = "syn_peer_space_"
PEER_CAPABILITY_LABELS = {
    "engineering": "工程",
    "testing": "测试",
    "research": "检索",
    "report": "报告",
    "data_analysis": "数据分析",
    "legal": "法务资料",
}


@dataclass(frozen=True, slots=True)
class PeerProfile:
    peer_id: str
    name: str
    title: str = ""
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PeerObservation:
    peer_id: str
    observation_id: str
    capability: str
    observed_at: str


@dataclass(frozen=True, slots=True)
class PeerCandidate:
    profile: PeerProfile
    capability: str
    score: float
    trust: float
    reason: str
    relevance: float = 0.0

    @property
    def peer_id(self) -> str:
        return self.profile.peer_id


@dataclass(frozen=True, slots=True)
class PeerRequest:
    request_id: str
    requester_id: str
    peer_id: str
    instruction: str
    capability: str
    deadline: float
    source_needed: str | None = None


@dataclass(frozen=True, slots=True)
class PeerReply:
    success: bool
    text: str
    verified: bool | None = None
    needs_input: bool = False
