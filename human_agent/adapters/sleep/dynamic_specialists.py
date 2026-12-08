"""Persist nightly specialist changes and their graph projection atomically."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import replace
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from human_agent.contracts import DynamicOrganSpec, OrganLifecycleStatus, OrganOrigin
from human_agent.core.dynamic_organs import age_specialist, duplicate_specialists, retire_specialist, specialist_rank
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
            specs = []
            for spec in self._store.list_specs():
                if spec.origin == OrganOrigin.BUILTIN or spec.status == OrganLifecycleStatus.RETIRED or spec.organ_id in busy:
                    continue
                current, action = age_specialist(spec, night, now, self._zone)
                if action:
                    self._store.upsert_spec(current)
                    changes.append(f"{action} · {current.display_name}")
                if current.status != OrganLifecycleStatus.RETIRED:
                    specs.append(current)
            changes.extend(self._merge_duplicates(specs, now))
        if changes and self._on_change:
            self._on_change()
        return changes

    def _merge_duplicates(self, specs: list[DynamicOrganSpec], now: str) -> list[str]:
        # A merge can introduce a new overlap. Settle those overlaps in this transaction, not on replay.
        survivors = {spec.organ_id: spec for spec in specs}
        changes: list[str] = []
        while True:
            before = len(survivors)
            ranked = sorted(survivors.values(), key=specialist_rank, reverse=True)
            for index, candidate in enumerate(ranked):
                winner = survivors.get(candidate.organ_id)
                if winner is None:
                    continue
                cues = {cue.casefold(): cue for cue in winner.trigger_cues}
                absorbed = False
                for other in ranked[index + 1:]:
                    loser = survivors.get(other.organ_id)
                    if loser is None or loser.pinned or not duplicate_specialists(winner, loser):
                        continue
                    for cue in loser.trigger_cues:
                        cues.setdefault(cue.casefold(), cue)
                    self._store.upsert_spec(retire_specialist(loser, now, f"merged_into:{winner.organ_id}"))
                    survivors.pop(loser.organ_id)
                    changes.append(f"合并 · {loser.display_name} → {winner.display_name}")
                    absorbed = True
                if absorbed:
                    winner = replace(winner, trigger_cues=list(cues.values()), updated_at=now)
                    self._store.upsert_spec(winner)
                    survivors[winner.organ_id] = winner
            if len(survivors) == before:
                return changes
