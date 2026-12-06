"""Abstract hot-swappable OrganPlugin (Sub-Agent body part) protocol."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from human_agent.contracts import OrganResult, OrganTicket


@runtime_checkable
class OrganPlugin(Protocol):
    @property
    def organ_id(self) -> str: ...

    @property
    def display_name(self) -> str: ...

    @property
    def trigger_cues(self) -> list[str]: ...

    @property
    def core_summary(self) -> str: ...

    @property
    def skill_doc_path(self) -> str | None: ...

    async def execute(self, ticket: OrganTicket) -> OrganResult: ...
