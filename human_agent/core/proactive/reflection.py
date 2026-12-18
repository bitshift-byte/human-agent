"""Turn scoped supervisor receipts into advisory observations without model or tool calls."""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections import defaultdict
from collections.abc import Iterable

from human_agent.contracts import (
    AppraisalDecision, AppraisalLevel, ObservationEvent, ObservationSourceKind, ProactiveBudgetPolicy,
    ReflectionEvidence, ReflectionKind, observation_text,
)
from human_agent.ports import ProactiveStore

from .budget import ProactiveBudgetTracker
from .salience_gate import SalienceGate


def _digest(*values: str) -> str:
    return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


class ReflectionEngine:
    GOAL_GRACE_SECONDS = 15 * 60
    MAX_AGE_SECONDS = 14 * ProactiveBudgetTracker.DAY

    @staticmethod
    def session_suffix(session_id: str) -> str:
        # Keep the scope matchable even after the underlying journal entries expire.
        return ":" + _digest(session_id)[:24]

    @staticmethod
    def project_token(project_key: str) -> str:
        return ":" + _digest(project_key)[:24] + ":"

    @classmethod
    def in_scope(cls, source_id: str, project_key: str, session_id: str) -> bool:
        return source_id in {cls._source(kind, project_key, session_id) for kind in ReflectionKind}

    @classmethod
    def _source(cls, kind: ReflectionKind, project_key: str, session_id: str) -> str:
        return f"{kind}:{_digest(project_key)[:24]}{cls.session_suffix(session_id)}"

    def discover(
        self, evidence: Iterable[ReflectionEvidence], *, project_key: str, session_id: str, now: float | None = None,
    ) -> list[ObservationEvent]:
        """Evaluate a complete, scoped snapshot. Unknown scopes never produce workspace-wide suggestions."""
        if not project_key or not project_key.strip() or not session_id or not session_id.strip():
            return []
        now = time.time() if now is None else now
        groups: dict[tuple[ReflectionKind, str, str], dict[str, ReflectionEvidence]] = defaultdict(dict)
        for item in evidence:
            if (item.project_key != project_key or item.session_id != session_id or type(item.active) is not bool
                    or not item.evidence_id.strip() or not item.subject.strip()
                    or not math.isfinite(item.occurred_at)
                    or (item.occurred_at and not 0 <= now - item.occurred_at <= self.MAX_AGE_SECONDS)):
                continue
            receipts = groups[item.kind, item.subject.strip().casefold(), item.group_key]
            identifier = item.evidence_id.strip()
            previous = receipts.get(identifier)
            if previous is None or (item.occurred_at, not item.active) > (previous.occurred_at, not previous.active):
                receipts[identifier] = item

        suggestions = []
        for (kind, subject, group_key), receipts in groups.items():
            items = sorted(receipts.values(), key=lambda row: (row.occurred_at, not row.active, row.evidence_id))
            incident = _digest(subject, group_key) if group_key else subject
            if event := self._suggest(kind, incident, items, now):
                suggestions.append(event)
        return sorted(suggestions, key=lambda event: (-event.severity_hint, event.fingerprint))

    def _suggest(
        self, kind: ReflectionKind, key: str, items: list[ReflectionEvidence], now: float,
    ) -> ObservationEvent | None:
        latest = items[-1]
        subject = observation_text(latest.subject, 100)
        if kind == ReflectionKind.OPEN_GOAL:
            if not latest.active or not latest.occurred_at or now - latest.occurred_at < self.GOAL_GRACE_SECONDS:
                return None
            items = [latest]
            title, score = "还有一项目标待确认", .60
            detail = observation_text(latest.detail, 180)
            summary = f"「{subject}」还在等你确认。" + (detail or "还需要继续吗？")
            reason = "上次请求确认已过去至少 15 分钟，目标仍未完成。"
        elif kind == ReflectionKind.DECISION_CONFLICT:
            options = {row.detail.strip().casefold(): row for row in items if row.active and row.detail.strip()}
            if len(options) < 2:
                return None
            items = list(options.values())
            title, score = "同一事项有不同决定", .70
            values = "、".join(f"「{observation_text(row.detail, 90)}」" for row in items[:3])
            summary = f"关于「{subject}」，现有决定包括{values}。这次以哪个为准？"
            reason = f"同一范围内有 {len(items)} 个仍生效的不同取值。"
        elif kind == ReflectionKind.RECURRING_PROBLEM:
            recovered = max((row.occurred_at for row in items if not row.active), default=-1.0)
            if recovered == 0:
                return None  # An undated recovery cannot be ordered against failures.
            items = [row for row in items if row.active and row.occurred_at > recovered]
            if len(items) < 2:
                return None
            title, score = "同一问题反复出现", min(.90, .60 + .05 * (len(items) - 2))
            summary = f"「{subject}」已在 {len(items)} 个任务中出现。建议先核对共同原因，再决定是否重试。"
            reason = "按独立任务计数，相同任务的重试只算一次，最近一次恢复前的失败已排除。"
        elif kind == ReflectionKind.SKILL_OPPORTUNITY:
            items = [row for row in items if row.active and row.verified is True]
            if len(items) < 3:
                return None
            title, score = "这套流程可以复用", min(.85, .60 + .05 * (len(items) - 3))
            summary = f"「{subject}」已有 {len(items)} 个独立任务通过验收。可在「目标与成长」的技能页查看复用建议和验证结果。"
            reason = "仅统计有验收记录的独立任务，还没有创建或启用技能。"
        else:
            return None

        ids = [row.evidence_id.strip() for row in items]
        # Extra receipts strengthen an existing incident, not a second notification.
        initial_count = {ReflectionKind.RECURRING_PROBLEM: 2, ReflectionKind.SKILL_OPPORTUNITY: 3}
        incident_ids = ids[:initial_count.get(kind, len(ids))]
        return ObservationEvent.create(
            ObservationSourceKind.REFLECTION, self._source(kind, latest.project_key, latest.session_id),
            title, summary, session_id=latest.session_id, severity_hint=score,
            incident_key=_digest(key, *incident_ids),
            metadata={"reflection_kind": kind.value, "evidence_count": len(ids), "rationale": reason,
                      "evidence_ids": [observation_text(identifier, 100) for identifier in ids[:5]]},
        )

    def reconcile(
        self, store: ProactiveStore, observations: Iterable[ObservationEvent], *, project_key: str, session_id: str,
    ) -> None:
        """Withdraw stale queued notices before a focus-mode or restart flush."""
        sources = {self._source(kind, project_key, session_id) for kind in ReflectionKind}
        current = {item.fingerprint for item in observations}
        stale = [
            row["observation_id"] for row in store.deferred_notices()
            if row["source_kind"] == ObservationSourceKind.REFLECTION
            and row["session_id"] == session_id and row["source_id"] in sources and row["fingerprint"] not in current
        ]
        if stale:
            store.suppress_notices(stale)

    def record(
        self, store: ProactiveStore, observation: ObservationEvent, *, now: float, policy: ProactiveBudgetPolicy,
    ) -> AppraisalDecision | None:
        """Atomically gate a suggestion. Only the supervisor can enqueue its yellow notice."""
        kind = observation.metadata.get("reflection_kind")
        if (observation.source_kind != ObservationSourceKind.REFLECTION or not observation.session_id
                or kind not in ReflectionKind or not observation.source_id.startswith(f"{kind}:")
                or not observation.source_id.endswith(self.session_suffix(observation.session_id))
                or not observation.metadata.get("evidence_ids") or not observation.metadata.get("evidence_count")
                or not observation.metadata.get("rationale")):
            return None
        gate = SalienceGate(ProactiveBudgetTracker(policy))
        reserved = store.record_observation(observation, now, lambda state: gate.evaluate(
            state, severity=observation.severity_hint, source_kind=observation.source_kind,
        ))
        if not reserved:
            return None
        return AppraisalDecision(
            AppraisalLevel.NOTIFY_YELLOW, True, observation.severity_hint, .4,
            observation.metadata["rationale"], user_notice=observation.summary,
        )
