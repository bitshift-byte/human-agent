"""Abstract SpinalPolicy (hard-coded reflex brake) protocol."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from human_agent.contracts import OrganTicket, SafetyVerdict


@runtime_checkable
class SpinalPolicy(Protocol):
    def inspect(self, ticket: OrganTicket) -> SafetyVerdict: ...
