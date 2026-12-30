"""Zero-regex background async memory encoder orchestrator (0 foreground latency)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from typing import TYPE_CHECKING

from human_agent.contracts import (
    EncodedEpisodePayload,
    MemoryEpisode,
    UnifiedMemoryEdge,
    UnifiedMemoryNode,
    utc_now_iso,
)
from human_agent.ports import MemoryEncoderPort

if TYPE_CHECKING:
    from .engine import HippocampalMemoryEngine

_LOG = logging.getLogger(__name__)


def _one_line(text: str, limit: int = 80) -> str:
    return " ".join((text or "").split())[:limit]


def _slug(text: str) -> str:
    cleaned = "".join(
        ch if (ch.isalnum() or "\u4e00" <= ch <= "\u9fff" or ch in "_-") else "_"
        for ch in text.strip().casefold()
    )
    return cleaned.strip("_")[:48] or hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


class AsyncMemoryEncoder:
    """Encodes finished turns, specialist deliveries, and peer replies into the Unified Memory Graph asynchronously."""

    def __init__(
        self,
        engine: HippocampalMemoryEngine,
        encoder_port: MemoryEncoderPort | None = None,
    ) -> None:
        self._engine = engine
        self._encoder_port = encoder_port

    async def encode_exchange(
        self,
        *,
        session_id: str,
        topic_id: str,
        project_key: str,
        user_text: str,
        assistant_text: str,
        artifact_paths: list[str] | None = None,
        episode_id: str | None = None,
        source_kind: str = "chat",
        actor_id: str | None = None,
        objective_success: bool | None = None,
        co_activated_ids: list[str] | None = None,
        namespace: str = "global",
    ) -> MemoryEpisode:
        """Persist raw episode immediately in worker thread, then enrich graph via structured LLM JSON."""
        episode = await asyncio.to_thread(
            self._engine.ingest_episode,
            session_id=session_id,
            topic_id=topic_id,
            project_key=project_key,
            user_text=user_text,
            assistant_text=assistant_text,
            artifact_paths=artifact_paths,
            episode_id=episode_id,
            namespace=namespace,
        )

        payload: EncodedEpisodePayload | None = None
        if self._encoder_port is not None:
            try:
                active_facts = await asyncio.to_thread(
                    lambda: [f.fact_text for f in self._engine.query_facts(include_historical=False, limit=12, namespace=namespace)]
                )
                payload = await self._encoder_port.encode_episode(
                    user_text=user_text,
                    assistant_text=assistant_text,
                    source_kind=source_kind,
                    actor_id=actor_id,
                    objective_success=objective_success,
                    artifact_paths=artifact_paths,
                    existing_facts=active_facts,
                )
            except Exception as exc:
                _LOG.warning("Async structured memory encoding failed (%s); keeping fast local graph write", type(exc).__name__)

        await asyncio.to_thread(
            self._apply_structured_enrichment,
            episode=episode,
            payload=payload,
            project_key=project_key,
            actor_id=actor_id,
            objective_success=objective_success,
            co_activated_ids=co_activated_ids or [],
            namespace=namespace,
        )
        return episode

    def _apply_structured_enrichment(
        self,
        *,
        episode: MemoryEpisode,
        payload: EncodedEpisodePayload | None,
        project_key: str,
        actor_id: str | None,
        objective_success: bool | None,
        co_activated_ids: list[str],
        namespace: str,
    ) -> None:
        store = self._engine.store
        now = utc_now_iso()
        ep_node_id = f"ep:{episode.episode_id}"

        if payload is not None:
            # Update crisp <=80 char episode nucleus summary
            if payload.episode_summary.strip():
                crisp = _one_line(payload.episode_summary, 80)
                existing_ep = store.get_unified_node(ep_node_id, namespace=namespace)
                if existing_ep is not None:
                    existing_ep.summary = crisp
                    existing_ep.credit_weight = round(max(existing_ep.credit_weight, min(1.0, payload.importance)), 4)
                    store.upsert_unified_node(existing_ep, embedding=self._engine.embed_text(f"{existing_ep.title} {crisp}"))

            # Link extracted entities with RELATES_TO edges
            for ent in payload.entities[:10]:
                clean_ent = _one_line(ent, 48)
                if len(clean_ent) < 2:
                    continue
                ent_id = f"ent:{_slug(clean_ent)}"
                if store.get_unified_node(ent_id, namespace=namespace) is None:
                    store.upsert_unified_node(
                        UnifiedMemoryNode(
                            node_id=ent_id,
                            node_kind="fact",
                            project_key=project_key,
                            title=clean_ent,
                            summary=f"实体：{clean_ent}",
                            status="active",
                            credit_weight=0.68,
                            stability_hours=360.0,
                            created_at=now,
                            updated_at=now,
                            metadata={"entity": True},
                            namespace=namespace,
                        ),
                        embedding=self._engine.embed_text(clean_ent),
                    )
                ent_hash = hashlib.sha256(f"{ep_node_id}:{ent_id}".encode("utf-8")).hexdigest()[:12]
                store.upsert_unified_edge(
                    UnifiedMemoryEdge(
                        edge_id=f"rel:{ent_hash}",
                        src_id=ep_node_id,
                        edge_kind="RELATES_TO",
                        dst_id=ent_id,
                        label=f"关联 {clean_ent}",
                        weight=0.68,
                        confidence=0.88,
                        status="active",
                        source_episode_id=episode.episode_id,
                        valid_from=now,
                        recorded_at=now,
                        project_key=project_key,
                        namespace=namespace,
                    )
                )

            # Persist bi-temporal Fact changes (save_fact auto-creates SUPERSEDES edges!)
            for change in payload.fact_changes[:6]:
                subj = _slug(change.subject)
                attr = _slug(change.attribute)
                val = _slug(change.value)
                fact_text = _one_line(change.fact_text, 140)
                if not subj or not attr or not fact_text:
                    continue
                self._engine.record_fact(
                    src_id=f"fact_subj:{subj}",
                    relation=f"slot_{attr}",
                    dst_id=f"choice:{val}",
                    fact_text=fact_text,
                    source_episode_id=episode.episode_id,
                    project_key=project_key,
                    confidence=max(0.5, min(1.0, float(change.confidence))),
                    weight=0.88,
                    valid_from=now,
                    namespace=namespace,
                )

        # Memory Immunity Iron Law: SOLVED_BY & credit weight updates ONLY from objective outcomes!
        resolved_actor = actor_id or (payload.solved_by_actor_id if (payload and objective_success is True) else None)
        if resolved_actor and objective_success is not None:
            self._engine.record_objective_outcome(
                actor_node_id=resolved_actor,
                episode_id=episode.episode_id,
                success=objective_success,
                label=(payload.solved_by_label if payload and payload.solved_by_label else "verified_delivery"),
                project_key=project_key,
                namespace=namespace,
            )

        # Hebbian CO_ACTIVATED strengthening ONLY when outcome did not fail
        if objective_success is not False:
            co_ids = list(dict.fromkeys([
                ep_node_id,
                *co_activated_ids,
                *(payload.co_activated_ids if payload else []),
                *([resolved_actor] if resolved_actor and objective_success is True else []),
            ]))
            if len(co_ids) >= 2:
                store.reinforce_co_activation(co_ids, project_key=project_key, delta=0.07, namespace=namespace)
