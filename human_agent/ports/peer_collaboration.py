"""The supervisor's interface to online collaborators."""

from __future__ import annotations

from typing import Any, Protocol

from human_agent.contracts import PeerCandidate

from .organ_plugin import OrganPlugin


class PeerCollaboration(Protocol):
    def candidates(self, query: str) -> list[PeerCandidate]: ...

    def organ(self, peer_id: str, capability: str) -> OrganPlugin | None: ...

    def status(self) -> dict[str, Any]: ...
