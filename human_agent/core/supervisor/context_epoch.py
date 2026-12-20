"""Sawtooth context epoch state machine for append-only KV-Cache friendly multi-turn dialogs."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from human_agent.contracts import (
    ContextEpochState,
    ContextWindowPolicy,
    estimate_text_tokens,
    utc_now_iso,
)


def _turns_tokens(turns: list[dict[str, str]]) -> int:
    return sum(estimate_text_tokens(str(t.get("content", ""))) + 8 for t in turns)


class ContextEpochManager:
    """Tracks the active sawtooth epoch per topic: 20% baseline -> append-only -> high-water GC reset."""

    def __init__(self, policy: ContextWindowPolicy | None = None) -> None:
        self._policy = policy or ContextWindowPolicy()
        self._active_topic_id: str = ""
        self._epochs: dict[str, ContextEpochState] = {}

    @property
    def policy(self) -> ContextWindowPolicy:
        return self._policy

    def decide_action(
        self,
        topic_id: str,
        *,
        route_relation: str | None = None,
        incoming_tokens: int = 0,
    ) -> str:
        """Return one of: cold_start | topic_switch | revise_goal | high_water_reset | append."""
        if route_relation == "revise_goal":
            return "revise_goal"
        if not self._active_topic_id and topic_id not in self._epochs:
            return "cold_start"
        if (self._active_topic_id and self._active_topic_id != topic_id) or topic_id not in self._epochs:
            return "topic_switch"
        state = self._epochs[topic_id]
        if state.estimated_tokens + max(0, incoming_tokens) >= self._policy.high_water:
            return "high_water_reset"
        return "append"

    def begin_epoch(
        self,
        topic_id: str,
        *,
        event: str,
        anchor_turns: list[dict[str, str]],
        anchor_episode_ids: list[str] | None = None,
        folded_episode_ids: list[str] | None = None,
        omitted_index: list[dict[str, Any]] | None = None,
        pinned_tokens: int = 0,
    ) -> ContextEpochState:
        """Start a fresh epoch anchored at the 20% selected baseline."""
        cleaned_turns = [
            {"role": str(t.get("role", "user")), "content": str(t.get("content", ""))}
            for t in anchor_turns
            if str(t.get("content", "")).strip()
        ]
        anchor_tokens = _turns_tokens(cleaned_turns)
        state = ContextEpochState(
            epoch_id=f"epc_{uuid4().hex[:10]}",
            topic_id=topic_id,
            epoch_event=event,
            anchor_turns=cleaned_turns,
            anchor_episode_ids=list(dict.fromkeys(anchor_episode_ids or [])),
            appended_turns=[],
            appended_request_ids=[],
            folded_episode_ids=list(dict.fromkeys(folded_episode_ids or [])),
            omitted_index=[dict(item) for item in (omitted_index or [])],
            anchor_tokens=anchor_tokens,
            estimated_tokens=max(0, pinned_tokens) + anchor_tokens,
            base_budget=self._policy.base_budget,
            high_water=self._policy.high_water,
            created_at=utc_now_iso(),
        )
        self._epochs[topic_id] = state
        self._active_topic_id = topic_id
        return state

    def get_epoch(self, topic_id: str) -> ContextEpochState | None:
        return self._epochs.get(topic_id)

    def active_turns(self, topic_id: str) -> list[dict[str, str]]:
        state = self._epochs.get(topic_id)
        if state is None:
            return []
        return [
            {"role": t["role"], "content": t["content"]}
            for t in (*state.anchor_turns, *state.appended_turns)
        ]

    def append_exchange(
        self,
        topic_id: str,
        user_text: str,
        assistant_text: str,
        *,
        request_id: str | None = None,
    ) -> None:
        """Append one completed exchange verbatim without mutating prior turns (idempotent by request_id)."""
        state = self._epochs.get(topic_id)
        if state is None:
            return
        u_clean = user_text.strip()
        a_clean = assistant_text.strip()
        if not u_clean and not a_clean:
            return
        if request_id and request_id in state.appended_request_ids:
            # Update the matching assistant reply in place without duplicating the exchange.
            if a_clean:
                for idx in range(len(state.appended_turns) - 1, -1, -1):
                    turn = state.appended_turns[idx]
                    if turn.get("request_id") == request_id and turn.get("role") == "assistant":
                        delta = estimate_text_tokens(a_clean) - estimate_text_tokens(turn["content"])
                        turn["content"] = a_clean
                        state.estimated_tokens = max(state.anchor_tokens, state.estimated_tokens + delta)
                        return
                entry: dict[str, str] = {"role": "assistant", "content": a_clean, "request_id": request_id}
                state.appended_turns.append(entry)
                state.estimated_tokens += estimate_text_tokens(a_clean) + 8
            return

        added = 0
        if u_clean:
            entry = {"role": "user", "content": u_clean}
            if request_id:
                entry["request_id"] = request_id
            state.appended_turns.append(entry)
            added += estimate_text_tokens(u_clean) + 8
        if a_clean:
            entry = {"role": "assistant", "content": a_clean}
            if request_id:
                entry["request_id"] = request_id
            state.appended_turns.append(entry)
            added += estimate_text_tokens(a_clean) + 8
        if request_id:
            state.appended_request_ids.append(request_id)
        state.estimated_tokens += added

    def mark_append_turn(self, topic_id: str, *, pinned_tokens: int = 0) -> ContextEpochState | None:
        """Record an append-only turn and refresh estimated context pressure."""
        state = self._epochs.get(topic_id)
        if state is None:
            return None
        state.epoch_event = "append"
        state.base_budget = self._policy.base_budget
        state.high_water = self._policy.high_water
        state.estimated_tokens = max(0, pinned_tokens) + state.anchor_tokens + _turns_tokens(state.appended_turns)
        self._active_topic_id = topic_id
        return state

    def invalidate_topic(self, topic_id: str) -> None:
        self._epochs.pop(topic_id, None)
        if self._active_topic_id == topic_id:
            self._active_topic_id = ""

    def clear(self) -> None:
        self._epochs.clear()
        self._active_topic_id = ""

    def export_state(self) -> dict[str, Any]:
        return {
            "active_topic_id": self._active_topic_id,
            "epochs": {tid: state.to_dict() for tid, state in list(self._epochs.items())[-12:]},
        }

    def restore_state(self, raw: dict[str, Any] | None) -> None:
        if not isinstance(raw, dict):
            return
        self._active_topic_id = str(raw.get("active_topic_id") or "")
        restored: dict[str, ContextEpochState] = {}
        epochs_raw = raw.get("epochs")
        if isinstance(epochs_raw, dict):
            for tid, item in epochs_raw.items():
                if isinstance(item, dict):
                    restored[str(tid)] = ContextEpochState.from_dict(item)
        self._epochs = restored
