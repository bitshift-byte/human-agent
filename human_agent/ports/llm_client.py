"""Abstract LLMClient and optional TopicRouter socket protocols."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from human_agent.contracts import (
    ActivatedNode, AppraisalDecision, EncodedEpisodePayload, ObservationEvent, ProspectiveIntention,
    BrainDecision, BrainReviewAction, BrainReviewDecision, DesktopSnapshot, OrganReportPacket,
    TopicRouteDecision, TopicSummary,
)


@runtime_checkable
class MemoryEncoderPort(Protocol):
    async def encode_episode(
        self,
        *,
        user_text: str,
        assistant_text: str,
        source_kind: str = "chat",
        actor_id: str | None = None,
        objective_success: bool | None = None,
        artifact_paths: list[str] | None = None,
        existing_facts: list[str] | None = None,
    ) -> EncodedEpisodePayload | None: ...


@runtime_checkable
class ObservationAppraiser(Protocol):
    async def appraise_observation(
        self, observation: ObservationEvent, *, lit_neurons: list[ActivatedNode],
        matched_intentions: list[ProspectiveIntention], recent_journal: list[dict[str, Any]],
        investigation_evidence: str = "",
    ) -> AppraisalDecision: ...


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
