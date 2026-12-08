"""Abstract LLMClient and optional TopicRouter socket protocols."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from human_agent.contracts import (
    BrainDecision, BrainReviewAction, BrainReviewDecision, DesktopSnapshot, OrganReportPacket,
    TopicRouteDecision, TopicSummary,
)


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


@runtime_checkable
class OrganResultReviewer(Protocol):
    async def review_organ_result(
        self, packet: OrganReportPacket, allowed_actions: frozenset[BrainReviewAction],
        available_organs: list[dict[str, str]],
    ) -> BrainReviewDecision: ...
