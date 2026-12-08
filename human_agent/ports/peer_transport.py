"""Transport interfaces for shared workspace collaboration."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from human_agent.contracts import PeerObservation, PeerProfile, PeerReply, PeerRequest

RequestHandler = Callable[[PeerRequest], Awaitable[PeerReply]]
ProgressCallback = Callable[[str], Awaitable[None] | None]
PeerCardReceiver = Callable[[dict[str, Any]], str | None]
PeerEnvelopeReceiver = Callable[[dict[str, Any]], Awaitable[bool]]


class PeerTransport(Protocol):
    async def start(self, handler: RequestHandler) -> None: ...

    async def wait_until_connected(self, timeout: float) -> bool: ...

    async def close(self) -> None: ...

    def peers(self) -> tuple[PeerProfile, ...]: ...

    def known_peers(self) -> tuple[PeerProfile, ...]: ...

    def observations(self) -> tuple[PeerObservation, ...]: ...

    def status(self) -> dict[str, object]: ...

    async def publish_observation(self, observation_id: str, capability: str) -> bool: ...

    async def delegate(
        self, peer_id: str, request_id: str, instruction: str, capability: str,
        source_needed: str | None = None, on_progress: ProgressCallback | None = None,
    ) -> PeerReply: ...


class PeerMeshWire(Protocol):
    async def start(
        self, card: dict[str, Any], on_card: PeerCardReceiver, on_envelope: PeerEnvelopeReceiver,
    ) -> None: ...

    async def send(self, peer_id: str, envelope: dict[str, Any]) -> bool: ...

    def connected(self) -> bool: ...

    def online(self) -> tuple[str, ...]: ...

    async def close(self) -> None: ...
