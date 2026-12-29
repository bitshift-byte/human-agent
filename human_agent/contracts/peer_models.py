"""Public data exchanged by instances in a collaboration space and over A2A."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, get_args

from .assistant_models import SECRET_MASK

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

_CAP_FIRST = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
_CAP_REST = _CAP_FIRST | frozenset("_.:-")

A2AAuthType = Literal["none", "bearer", "api_key"]
A2ATaskState = Literal["submitted", "working", "input-required", "completed", "failed", "canceled"]


def is_valid_peer_capability(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 64
        and value[0] in _CAP_FIRST
        and all(ch in _CAP_REST for ch in value[1:])
    )


def peer_capability_label(capability: str, fallback_name: str = "") -> str:
    if capability in PEER_CAPABILITY_LABELS:
        return PEER_CAPABILITY_LABELS[capability]
    cleaned = fallback_name.strip()
    return cleaned or capability


@dataclass(frozen=True, slots=True)
class PeerSkill:
    id: str
    name: str
    description: str = ""
    tags: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "tags": list(self.tags),
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> PeerSkill:
        tags = raw.get("tags") or ()
        return cls(
            id=str(raw.get("id") or "").strip(),
            name=str(raw.get("name") or raw.get("id") or "").strip(),
            description=str(raw.get("description") or "").strip(),
            tags=tuple(str(item).strip() for item in tags if isinstance(item, str) and item.strip()),
        )


@dataclass(frozen=True, slots=True)
class PeerProfile:
    peer_id: str
    name: str
    title: str = ""
    capabilities: tuple[str, ...] = ()
    protocol: Literal["mesh", "a2a"] = "mesh"
    endpoint_url: str = ""
    skills: tuple[PeerSkill, ...] = ()


@dataclass(frozen=True, slots=True)
class PeerCapabilityReputation:
    capability: str
    label: str
    weight: float
    verified_count: int
    success_streak: int
    source: Literal["declared", "observed", "a2a"]
    last_outcome_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "capability": self.capability,
            "label": self.label,
            "weight": self.weight,
            "score": round(self.weight * 100),
            "verified_count": self.verified_count,
            "success_streak": self.success_streak,
            "source": self.source,
            "last_outcome_at": self.last_outcome_at,
        }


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
    context_id: str = ""


@dataclass(frozen=True, slots=True)
class PeerReply:
    success: bool
    text: str
    verified: bool | None = None
    needs_input: bool = False


@dataclass(slots=True)
class A2APeerConfig:
    agent_id: str
    url: str
    display_name: str = ""
    card_url: str = ""
    enabled: bool = True
    auth_type: A2AAuthType = "none"
    auth_header: str = "X-API-Key"
    auth_secret: str = ""
    timeout_sec: float = 60.0
    cached_card: dict[str, Any] | None = None
    last_synced_at: str = ""
    last_error: str = ""
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self, *, mask_secrets: bool = True) -> dict[str, Any]:
        has_secret = bool(self.auth_secret)
        return {
            "agent_id": self.agent_id,
            "url": self.url,
            "card_url": self.card_url,
            "display_name": self.display_name,
            "enabled": self.enabled,
            "auth_type": self.auth_type,
            "auth_header": self.auth_header,
            "auth_secret": (SECRET_MASK if has_secret else "") if mask_secrets else self.auth_secret,
            "auth_secret_configured": has_secret,
            "timeout_sec": self.timeout_sec,
            "cached_card": self.cached_card,
            "last_synced_at": self.last_synced_at,
            "last_error": self.last_error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> A2APeerConfig:
        auth_type = str(raw.get("auth_type") or "none").strip().lower()
        if auth_type not in {"none", "bearer", "api_key"}:
            auth_type = "none"
        cached = raw.get("cached_card")
        return cls(
            agent_id=str(raw.get("agent_id") or "").strip(),
            url=str(raw.get("url") or "").strip(),
            display_name=str(raw.get("display_name") or "").strip(),
            card_url=str(raw.get("card_url") or "").strip(),
            enabled=bool(raw.get("enabled", True)),
            auth_type=auth_type,  # type: ignore[arg-type]
            auth_header=str(raw.get("auth_header") or "X-API-Key").strip() or "X-API-Key",
            auth_secret=str(raw.get("auth_secret") or ""),
            timeout_sec=float(raw.get("timeout_sec", 60.0) or 60.0),
            cached_card=dict(cached) if isinstance(cached, dict) else None,
            last_synced_at=str(raw.get("last_synced_at") or ""),
            last_error=str(raw.get("last_error") or ""),
            created_at=str(raw.get("created_at") or ""),
            updated_at=str(raw.get("updated_at") or ""),
        )


@dataclass(slots=True)
class A2AServerConfig:
    enabled: bool = False
    name: str = "Human Agent"
    description: str = "Human Agent 只读共享协作助手（基于 A2A 协议提供受控资料核对与建议）"
    public_url: str = ""
    require_auth: bool = True
    auth_token: str = ""
    capabilities: list[str] = field(default_factory=lambda: ["research", "engineering", "report"])
    paired_tokens: dict[str, str] = field(default_factory=dict)
    inbound_mode: Literal["auto", "approve"] = "auto"

    def to_dict(self, *, mask_secrets: bool = True) -> dict[str, Any]:
        has_token = bool(self.auth_token)
        data: dict[str, Any] = {
            "enabled": self.enabled,
            "name": self.name,
            "description": self.description,
            "public_url": self.public_url,
            "require_auth": self.require_auth,
            "auth_token": (SECRET_MASK if has_token else "") if mask_secrets else self.auth_token,
            "auth_token_configured": has_token,
            "capabilities": list(self.capabilities),
            "paired_peer_ids": sorted(self.paired_tokens.keys()),
            "inbound_mode": self.inbound_mode,
        }
        if not mask_secrets:
            data["paired_tokens"] = dict(self.paired_tokens)
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> A2AServerConfig:
        caps = raw.get("capabilities")
        if isinstance(caps, list):
            clean_caps = [str(item).strip() for item in caps if is_valid_peer_capability(str(item).strip())]
        else:
            clean_caps = ["research", "engineering", "report"]
        raw_paired = raw.get("paired_tokens")
        paired_tokens = (
            {str(k).strip(): str(v).strip() for k, v in raw_paired.items() if str(k).strip() and str(v).strip()}
            if isinstance(raw_paired, dict)
            else {}
        )
        raw_mode = str(raw.get("inbound_mode") or "auto").strip().lower()
        inbound_mode: Literal["auto", "approve"] = "approve" if raw_mode == "approve" else "auto"
        return cls(
            enabled=bool(raw.get("enabled", False)),
            name=str(raw.get("name") or "Human Agent").strip() or "Human Agent",
            description=str(
                raw.get("description")
                or "Human Agent 只读共享协作助手（基于 A2A 协议提供受控资料核对与建议）"
            ).strip(),
            public_url=str(raw.get("public_url") or "").strip(),
            require_auth=bool(raw.get("require_auth", True)),
            auth_token=str(raw.get("auth_token") or ""),
            capabilities=clean_caps or ["research"],
            paired_tokens=paired_tokens,
            inbound_mode=inbound_mode,
        )


@dataclass(slots=True)
class A2ATaskRecord:
    task_id: str
    context_id: str
    state: A2ATaskState
    instruction: str
    result_text: str = ""
    error_message: str = ""
    created_at: str = ""
    updated_at: str = ""

    def to_a2a_task(self) -> dict[str, Any]:
        message_text = self.result_text or self.error_message
        status: dict[str, Any] = {
            "state": self.state,
            "timestamp": self.updated_at or self.created_at,
        }
        if message_text:
            status["message"] = {
                "role": "agent",
                "messageId": f"msg_{self.task_id}",
                "parts": [{"kind": "text", "text": message_text}],
            }
        artifacts: list[dict[str, Any]] = []
        if self.state == "completed" and self.result_text:
            artifacts.append({
                "artifactId": f"art_{self.task_id}",
                "name": "response",
                "parts": [{"kind": "text", "text": self.result_text}],
            })
        return {
            "kind": "task",
            "id": self.task_id,
            "contextId": self.context_id,
            "status": status,
            "artifacts": artifacts,
        }
