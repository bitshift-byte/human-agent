"""24h Cron alarm & Webhook doorbell wake-up channel."""

from __future__ import annotations

from human_agent.contracts import EventKind, NeuralEvent, SignalLamp
from human_agent.core.bus import NerveBus


class HeartbeatScheduler:
    """Emits routine GREEN checks or urgent RED doorbell alerts onto the NerveBus."""

    def __init__(self, bus: NerveBus) -> None:
        self._bus = bus

    def trigger_routine_patrol(self, check_name: str = "定时健康巡检") -> NeuralEvent:
        ev = NeuralEvent(
            kind=EventKind.CRON_TICK,
            lamp=SignalLamp.GREEN,
            source="cron_scheduler",
            payload={"check_name": check_name, "anomaly": False, "detail": "图谱与专员池一切正常"},
        )
        self._bus.emit_nowait(ev)
        return ev

    def trigger_webhook_alarm(self, check_name: str, detail: str) -> NeuralEvent:
        ev = NeuralEvent(
            kind=EventKind.CRON_TICK,
            lamp=SignalLamp.RED,
            source="webhook_doorbell",
            payload={"check_name": check_name, "anomaly": True, "detail": detail},
        )
        self._bus.emit_nowait(ev)
        return ev
