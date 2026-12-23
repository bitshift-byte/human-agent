"""24h Cron alarm & Webhook doorbell wake-up channel."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timezone

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from human_agent.contracts import EventKind, NeuralEvent, ObservationEvent, ObservationSourceKind, SignalLamp
from human_agent.core.bus import NerveBus
from human_agent.ports import ObservationSource

logger = logging.getLogger(__name__)


class HeartbeatScheduler:
    """Publishes routine patrols and doorbells for appraisal."""

    def __init__(self, bus: NerveBus, *, enabled: Callable[[], bool] | None = None) -> None:
        self._bus = bus
        self._enabled = enabled
        self._sources: list[ObservationSource] = []
        self._clock: AsyncIOScheduler | None = None
        self._interval_sec: int = 60

    def trigger_routine_patrol(self, check_name: str = "定时健康巡检") -> NeuralEvent:
        return self.publish_observation(ObservationEvent.create(
            ObservationSourceKind.WORKSPACE_FS, "heartbeat:routine", check_name, "例行巡检信号。",
            severity_hint=0.1,
        ))

    def trigger_webhook_alarm(
        self, check_name: str, detail: str, *, source_id: str = "", incident_key: str = "",
        severity_hint: float = 0.95,
    ) -> NeuralEvent:
        return self.publish_observation(ObservationEvent.create(
            ObservationSourceKind.WEBHOOK, source_id or f"webhook:{check_name}", check_name, detail,
            incident_key=incident_key, severity_hint=severity_hint,
        ))

    def publish_observation(self, observation: ObservationEvent) -> NeuralEvent:
        ev = NeuralEvent(
            kind=EventKind.OBSERVATION_RECEIVED,
            lamp=SignalLamp.RED if observation.source_kind == ObservationSourceKind.WEBHOOK
            and observation.severity_hint >= 0.9 else SignalLamp.GREEN,
            source="observation_source",
            payload={"observation": observation},
        )
        if self._enabled is None or self._enabled():
            self._bus.emit_nowait(ev)
        return ev

    def start(self, *, enabled: Callable[[], bool], interval: int = 60) -> None:
        self._interval_sec = max(1, int(interval))
        if self._clock is not None or not self._sources:
            return
        self._clock = AsyncIOScheduler()
        self._clock.add_job(
            self.collect, "interval", seconds=self._interval_sec, args=[enabled], coalesce=True, max_instances=1,
            next_run_time=datetime.now(timezone.utc),
        )
        self._clock.start()

    def status(self) -> dict[str, object]:
        return {
            "running": self._clock is not None,
            "interval_sec": self._interval_sec,
            "sources": [
                s.describe() if hasattr(s, "describe") else {"kind": type(s).__name__}
                for s in self._sources
            ],
        }

    def stop(self) -> None:
        if self._clock is not None:
            self._clock.shutdown(wait=False)
            self._clock = None

    def register(self, *sources: ObservationSource) -> None:
        self._sources.extend(sources)

    async def collect(self, enabled: Callable[[], bool]) -> None:
        for source in self._sources:
            try:
                if not enabled():
                    return
                for observation in await source.collect():
                    if enabled():
                        self.publish_observation(observation)
            except asyncio.CancelledError:
                return
            except asyncio.QueueFull:
                logger.warning("Observation mailbox is full; skipped remaining patrol observations")
                return
            except Exception:
                logger.warning("Observation source %s skipped this patrol", type(source).__name__, exc_info=True)
