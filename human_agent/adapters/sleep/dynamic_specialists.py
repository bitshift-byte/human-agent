"""Persist nightly specialist changes and their graph projection atomically."""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from human_agent.contracts import OrganLifecycleStatus, OrganOrigin
from human_agent.core.dynamic_organs import age_specialist
from human_agent.ports import DynamicOrganStore


class DynamicOrganSleep:
    def __init__(
        self, store: DynamicOrganStore, *, zone: ZoneInfo | None = None,
        now: Callable[[], datetime] | None = None, on_change: Callable[[], None] | None = None,
        busy_organs: Callable[[], Collection[str]] | None = None,
    ) -> None:
        self._store = store
        self._zone = zone or ZoneInfo("Asia/Shanghai")
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._on_change = on_change
        self._busy_organs = busy_organs

    def run(self, scheduled_night: str | None = None) -> list[str]:
        clock = self._now()
        night = date.fromisoformat(scheduled_night) if scheduled_night else clock.astimezone(self._zone).date()
        now = clock.astimezone(timezone.utc).isoformat(timespec="seconds")
        busy = set(self._busy_organs() if self._busy_organs else ())
        changes: list[str] = []
        with self._store.transaction():
            for spec in self._store.list_specs():
                if spec.origin == OrganOrigin.BUILTIN or spec.status == OrganLifecycleStatus.RETIRED or spec.organ_id in busy:
                    continue
                current, action = age_specialist(spec, night, now, self._zone)
                if action:
                    self._store.upsert_spec(current)
                    changes.append(f"{action} · {current.display_name}")
        if changes and self._on_change:
            self._on_change()
        return changes
