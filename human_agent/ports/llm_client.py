"""Abstract LLMClient and optional TopicRouter socket protocols."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from human_agent.contracts import BrainDecision, DesktopSnapshot, TopicRouteDecision, TopicSummary


@runtime_checkable
class LLMClient(Protocol):
    @property
    def provider_name(self) -> str: ...

    async def decide(self, desktop: DesktopSnapshot) -> BrainDecision: ...


@runtime_checkable
class TopicRouter(Protocol):
    async def route_topic(
        self, current_input: str, topics: list[TopicSummary],
    ) -> TopicRouteDecision | None: ...
