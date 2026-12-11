"""Neural event envelopes for priority Actor mailbox and read-only EEG taps."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Any

from .graph_models import utc_now_iso


class SignalLamp(IntEnum):
    """Traffic-light attention intuition: lower integer = higher priority in queue."""

    RED = 1     # Pain / high-risk hold / error: interrupt immediately
    YELLOW = 2  # Touch / normal chat / major task done: mention at next gap
    GREEN = 3   # Heartbeat / routine check / minor task: silent board update


class EventKind(str, Enum):
    USER_MESSAGE = "user_message"
    NEURON_ACTIVATED = "neuron_activated"
    DESKTOP_ASSEMBLED = "desktop_assembled"
    LLM_TRACE = "llm_trace"
    BRAIN_REPLY = "brain_reply"
    BRAIN_REPLY_DELTA = "brain_reply_delta"
    ORGAN_DISPATCH = "organ_dispatch"
    ORGAN_PROGRESS = "organ_progress"
    ORGAN_STREAM = "organ_stream"
    ORGAN_RESULT = "organ_result"
    SPINAL_HOLD = "spinal_hold"
    SPINAL_RELEASED = "spinal_released"
    APPROVAL_RESOLVED = "approval_resolved"
    SYNAPSE_UPDATED = "synapse_updated"
    BOARD_UPDATED = "board_updated"
    SLEEP_REPORT = "sleep_report"
    CRON_TICK = "cron_tick"
    OBSERVATION_RECEIVED = "observation_received"
    PROACTIVE_THOUGHT = "proactive_thought"


@dataclass(slots=True)
class NeuralEvent:
    kind: EventKind
    lamp: SignalLamp
    source: str
    payload: dict[str, Any] = field(default_factory=dict)
    event_id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    created_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        payload = self.payload
        if self.kind == EventKind.OBSERVATION_RECEIVED:
            observation = self.payload.get("observation")
            payload = {"observation_id": getattr(observation, "observation_id", "")}
        return {
            "event_id": self.event_id,
            "kind": self.kind.value,
            "lamp": self.lamp.name.lower(),
            "source": self.source,
            "payload": payload,
            "created_at": self.created_at,
        }
