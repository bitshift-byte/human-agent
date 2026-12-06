"""Durable records for the local conversation workspace."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from .decision_models import ActiveTaskItem
from .graph_models import utc_now_iso

DEFAULT_SESSION_ID = "default"
_KEYWORD_BOUNDARY = re.compile(
    r"[\s，,、；;：:\"'“”‘’「」`]+|(?<=[A-Za-z])(?=[\u3400-\u9fff])|(?<=[\u3400-\u9fff])(?=[A-Za-z])",
)


def conversation_keywords(query: str) -> list[str]:
    """Split a recall query into literal terms, preserving identifier punctuation."""
    value = query.strip().casefold()
    terms = list(dict.fromkeys(filter(None, _KEYWORD_BOUNDARY.split(value))))
    return terms or ([value] if value else [])


@dataclass(slots=True)
class ChatSession:
    session_id: str
    title: str
    created_at: str
    updated_at: str
    pending_approvals: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ChatReply:
    event_id: str
    text: str
    created_at: str
    lamp: str
    task_id: str | None = None
    approval_id: str | None = None


@dataclass(slots=True)
class ChatApproval:
    task_id: str
    organ_name: str
    user_request: str
    instruction: str
    reason: str
    created_at: str
    parent_task_id: str | None = None
    status: Literal["pending", "approved", "rejected", "interrupted"] = "pending"


@dataclass(slots=True)
class ChatTurn:
    session_id: str
    request_id: str
    user_text: str
    created_at: str = field(default_factory=utc_now_iso)
    sequence: int = 0
    status: Literal["pending", "replied", "failed", "interrupted"] = "pending"
    error: str | None = None
    activation: dict[str, Any] | None = None
    replies: list[ChatReply] = field(default_factory=list)
    tasks: list[ActiveTaskItem] = field(default_factory=list)
    approvals: list[ChatApproval] = field(default_factory=list)

    @property
    def pending_approvals(self) -> int:
        return sum(approval.status == "pending" for approval in self.approvals)

    @property
    def incomplete(self) -> bool:
        return self.status == "pending" or bool(self.pending_approvals) or any(
            task.status in ("running", "held") for task in self.tasks
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ChatTurn:
        for obsolete in ("topic_id", "topic_anchor", "used_edges"):
            raw.pop(obsolete, None)
        return cls(**{
            **raw,
            "replies": [ChatReply(**item) for item in raw["replies"]],
            "tasks": [ActiveTaskItem(**item) for item in raw["tasks"]],
            "approvals": [ChatApproval(**item) for item in raw["approvals"]],
        })
