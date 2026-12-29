"""Create and match future conditions without loading conversation history."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from human_agent.contracts import ObservationEvent, ProspectiveIntention, observation_text, unit_score


def _is_ascii_ident_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


class ProspectiveTracker:
    MAX_PER_SESSION = 30
    DEFAULT_HOURS = 72

    def create(
        self, title: str, cues: list[str], condition: str, *, session_id: str | None = None,
        topic_id: str = "", priority: float = 0.5, hours: int = DEFAULT_HOURS, now: datetime | None = None,
    ) -> ProspectiveIntention:
        now = now or datetime.now(timezone.utc)
        title, condition = observation_text(title, 100), observation_text(condition, 400)
        cues = list(dict.fromkeys(cue for item in cues[:12] if (cue := observation_text(item, 80))))
        if not title or not condition or not cues or not 1 <= hours <= 30 * 24:
            raise ValueError("请填写挂心事项、触发线索和关注条件，有效期为 1 小时至 30 天。")
        return ProspectiveIntention(
            uuid4().hex, title, cues, condition, topic_id, session_id, unit_score(priority),
            (now + timedelta(hours=hours)).isoformat(timespec="seconds"), created_at=now.isoformat(timespec="seconds"),
        )

    def match(
        self, observation: ObservationEvent, intentions: list[ProspectiveIntention], now: datetime,
    ) -> tuple[list[ProspectiveIntention], float]:
        text = "\n".join((
            observation.source_kind, observation.source_id, observation.title, observation.summary, observation.raw_ref or "",
        )).casefold()
        scores: list[tuple[float, ProspectiveIntention]] = []
        for item in intentions:
            if item.status != "active" or (item.expires_at and datetime.fromisoformat(item.expires_at) <= now):
                continue
            if observation.session_id and item.session_id not in (None, observation.session_id):
                continue
            hits = sum(self._has_cue(text, cue.casefold()) for cue in item.trigger_cues)
            if hits or observation.raw_ref == f"intention:{item.intention_id}":
                scores.append((min(1.0, 0.70 + 0.24 * item.priority + 0.03 * max(0, hits - 1)), item))
        scores.sort(key=lambda match: (-match[0], match[1].created_at, match[1].intention_id))
        if not scores:
            return [], 0.0
        session = observation.session_id or scores[0][1].session_id
        return [item for _, item in scores if item.session_id in (None, session)][:3], scores[0][0]

    @staticmethod
    def _has_cue(text: str, cue: str) -> bool:
        if not cue:
            return False
        if not cue.isascii():
            return cue in text
        cue_len = len(cue)
        text_len = len(text)
        start = 0
        while True:
            idx = text.find(cue, start)
            if idx == -1:
                return False
            end = idx + cue_len
            left_ok = idx == 0 or not _is_ascii_ident_char(text[idx - 1])
            right_ok = end == text_len or not _is_ascii_ident_char(text[end])
            if left_ok and right_ok:
                return True
            start = idx + 1
