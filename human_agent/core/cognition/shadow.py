"""Zero-side-effect shadow observer for low-friction sample accumulation."""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from human_agent.ports import ShadowObservationStore

from .trust_tiers import TrustPolicyEngine


@dataclass(frozen=True, slots=True)
class ShadowDeliveryRecord:
    """Metadata-only observation. Contains no artifact text, secrets, or unapproved content."""

    root_task_id: str
    session_id: str
    task_kind: str
    organ_id: str
    first_pass: bool
    failed_check_keys: tuple[str, ...]
    duration_ms: float
    intuition_item_ids: tuple[str, ...]
    recorded_at: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "root_task_id": self.root_task_id,
            "session_id": self.session_id,
            "task_kind": self.task_kind,
            "organ_id": self.organ_id,
            "first_pass": self.first_pass,
            "failed_check_keys": list(self.failed_check_keys),
            "duration_ms": self.duration_ms,
            "intuition_item_ids": list(self.intuition_item_ids),
            "recorded_at": self.recorded_at,
        }


class ShadowDeliveryObserver:
    """Silently records sanitized delivery metadata without mutating files or promoting rules."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        max_records: int = 500,
        policy: TrustPolicyEngine | None = None,
        store: ShadowObservationStore | None = None,
    ) -> None:
        self._enabled = enabled
        self._max_records = max(10, int(max_records))
        self._policy = policy or TrustPolicyEngine()
        self._store = store
        self._records: list[ShadowDeliveryRecord] = []
        if self._store is not None:
            for raw in self._store.list_recent(limit=self._max_records):
                try:
                    self._records.append(
                        ShadowDeliveryRecord(
                            root_task_id=str(raw["root_task_id"]),
                            session_id=str(raw.get("session_id") or ""),
                            task_kind=str(raw.get("task_kind") or "general"),
                            organ_id=str(raw.get("organ_id") or "unknown"),
                            first_pass=bool(raw.get("first_pass")),
                            failed_check_keys=tuple(str(k) for k in (raw.get("failed_check_keys") or ())),
                            duration_ms=float(raw.get("duration_ms") or 0.0),
                            intuition_item_ids=tuple(str(i) for i in (raw.get("intuition_item_ids") or ())),
                            recorded_at=float(raw.get("recorded_at") or 0.0),
                        )
                    )
                except (KeyError, TypeError, ValueError):
                    continue

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def records(self) -> tuple[ShadowDeliveryRecord, ...]:
        return tuple(self._records)

    def observe(
        self,
        *,
        root_task_id: str,
        session_id: str,
        task_kind: str,
        organ_id: str,
        first_pass: bool,
        failed_check_keys: Sequence[str] = (),
        duration_ms: float = 0.0,
        intuition_item_ids: Sequence[str] = (),
        recorded_at: float | None = None,
    ) -> ShadowDeliveryRecord | None:
        decision = self._policy.evaluate("shadow_observe", observe_enabled=self._enabled)
        if not decision.allowed or not root_task_id.strip():
            return None
        record = ShadowDeliveryRecord(
            root_task_id=root_task_id.strip()[:96],
            session_id=session_id.strip()[:96],
            task_kind=(task_kind or "general").strip()[:48],
            organ_id=(organ_id or "unknown").strip()[:64],
            first_pass=bool(first_pass),
            failed_check_keys=tuple(dict.fromkeys(str(k).strip()[:48] for k in failed_check_keys if str(k).strip())),
            duration_ms=max(0.0, float(duration_ms)),
            intuition_item_ids=tuple(dict.fromkeys(str(i).strip()[:96] for i in intuition_item_ids if str(i).strip())),
            recorded_at=time.time() if recorded_at is None else float(recorded_at),
        )
        # Deduplicate by root task so retries never inflate observation counts.
        self._records = [r for r in self._records if r.root_task_id != record.root_task_id]
        self._records.append(record)
        if len(self._records) > self._max_records:
            self._records = self._records[-self._max_records :]
        if self._store is not None:
            self._store.save(record.to_dict())
        return record

    def purge(self, *, session_id: str | None = None, root_task_id: str | None = None) -> int:
        """Delete matching shadow records (or all records when no filter is supplied)."""
        before = len(self._records)
        if session_id is None and root_task_id is None:
            self._records.clear()
        else:
            self._records = [
                r
                for r in self._records
                if (session_id is not None and r.session_id == session_id) is False
                and (root_task_id is not None and r.root_task_id == root_task_id) is False
            ]
        removed_mem = before - len(self._records)
        if self._store is not None:
            removed_db = self._store.purge(session_id=session_id, root_task_id=root_task_id)
            return max(removed_mem, removed_db)
        return removed_mem

    def snapshot(self, *, limit: int = 50, min_samples: int = 3) -> dict[str, Any]:
        recent = self._records[-max(1, int(limit)) :]
        return {
            "enabled": self._enabled,
            "count": len(self._records),
            "summary": self.summarize_metrics(self._records),
            "gaps": self.summarize_gaps(self._records, min_samples=min_samples),
            "recent": [r.to_dict() for r in recent],
        }

    @staticmethod
    def summarize_metrics(records: Sequence[ShadowDeliveryRecord]) -> dict[str, Any]:
        """Compute read-only longitudinal delivery metrics comparing intuition vs no-intuition tasks."""
        total = len(records)
        if total == 0:
            empty_bucket = {"samples": 0, "first_pass_rate": 0.0, "avg_duration_ms": 0.0}
            return {
                "samples": 0,
                "session_count": 0,
                "first_pass_rate": 0.0,
                "avg_duration_ms": 0.0,
                "intuition_hit_rate": 0.0,
                "with_intuition": dict(empty_bucket),
                "without_intuition": dict(empty_bucket),
                "first_pass_delta": None,
                "duration_delta_ms": None,
                "by_task_kind": {},
                "time_span_days": 0.0,
            }

        def _bucket(rows: Sequence[ShadowDeliveryRecord]) -> dict[str, Any]:
            if not rows:
                return {"samples": 0, "first_pass_rate": 0.0, "avg_duration_ms": 0.0}
            n = len(rows)
            return {
                "samples": n,
                "first_pass_rate": round(sum(1 for r in rows if r.first_pass) / n, 4),
                "avg_duration_ms": round(sum(r.duration_ms for r in rows) / n, 2),
            }

        with_rows = [r for r in records if r.intuition_item_ids]
        without_rows = [r for r in records if not r.intuition_item_ids]
        with_stats = _bucket(with_rows)
        without_stats = _bucket(without_rows)
        fp_delta = (
            round(with_stats["first_pass_rate"] - without_stats["first_pass_rate"], 4)
            if with_rows and without_rows
            else None
        )
        dur_delta = (
            round(with_stats["avg_duration_ms"] - without_stats["avg_duration_ms"], 2)
            if with_rows and without_rows
            else None
        )
        by_kind: dict[str, dict[str, Any]] = {}
        for r in records:
            slot = by_kind.setdefault(r.task_kind, {"samples": 0, "passed": 0, "with_intuition_samples": 0})
            slot["samples"] += 1
            if r.first_pass:
                slot["passed"] += 1
            if r.intuition_item_ids:
                slot["with_intuition_samples"] += 1
        by_task_kind = {
            kind: {
                "samples": slot["samples"],
                "first_pass_rate": round(slot["passed"] / slot["samples"], 4),
                "with_intuition_samples": slot["with_intuition_samples"],
            }
            for kind, slot in sorted(by_kind.items())
        }
        timestamps = [r.recorded_at for r in records if r.recorded_at > 0]
        time_span_days = (
            round((max(timestamps) - min(timestamps)) / 86400.0, 2)
            if len(timestamps) >= 2
            else 0.0
        )
        sessions = {r.session_id for r in records if r.session_id}
        overall = _bucket(records)
        return {
            "samples": total,
            "session_count": len(sessions),
            "first_pass_rate": overall["first_pass_rate"],
            "avg_duration_ms": overall["avg_duration_ms"],
            "intuition_hit_rate": round(len(with_rows) / total, 4),
            "with_intuition": with_stats,
            "without_intuition": without_stats,
            "first_pass_delta": fp_delta,
            "duration_delta_ms": dur_delta,
            "by_task_kind": by_task_kind,
            "time_span_days": time_span_days,
        }

    @staticmethod
    def summarize_gaps(
        records: Sequence[ShadowDeliveryRecord],
        *,
        min_samples: int = 3,
    ) -> list[dict[str, Any]]:
        """Aggregate recurring weak check keys once enough independent root tasks are observed."""
        if len(records) < max(1, min_samples):
            return []
        counts: Counter[str] = Counter()
        for row in records:
            for key in row.failed_check_keys:
                counts[key] += 1
        return [
            {"check_key": key, "failures": count, "samples": len(records), "rate": round(count / len(records), 4)}
            for key, count in counts.most_common()
            if count >= min_samples
        ]
