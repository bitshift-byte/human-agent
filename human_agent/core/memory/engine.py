"""V3.0 Unified Associative Memory Engine: 4-Node/4-Edge Graph, 「1+1+1」 Consciousness Frame, Bi-Temporal Facts, and Sleep Consolidation."""

from __future__ import annotations

import hashlib
import logging
import math
from collections import defaultdict
from collections.abc import Collection
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from human_agent.contracts import (
    BiTemporalEdge,
    ConsciousnessFramePolicy,
    MemoryContextBundle,
    MemoryEpisode,
    MemoryNode,
    UnifiedMemoryEdge,
    UnifiedMemoryNode,
    WorkingStateCard,
    WorkspaceBrief,
    cjk_fts_tokens,
    estimate_text_tokens,
    utc_now_iso,
)
from human_agent.ports import EmbeddingProvider, MemoryEngineStore

from .consciousness_frame import assemble_consciousness_frame as _assemble_consciousness_frame
from .fact_slots import (
    FactSlotRegistry,
    FactSlotSpec,
    StructuredFactProposal,
    extract_assertions as _assertions,
    extract_open_fact_proposals,
    is_negated as _is_negated,
)
from .recall_pipeline import (
    age_hours as _age_hours,
    compute_idf as _compute_idf,
    extract_constraints as _extract_constraints,
    extract_decisions as _extract_decisions,
    extract_entities as _extract_entities,
    extract_rejections as _extract_rejections,
    jaccard_tokens as _jaccard_tokens,
    one_line as _one_line,
    parse_iso as _parse_iso,
    query_focused_summary as _query_focused_summary,
    run_ppr,
    visible_facts,
    weighted_overlap as _weighted_overlap,
)

_LOG = logging.getLogger(__name__)
_DEFAULT_SLOTS = FactSlotRegistry()


def _extract_literal_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if not (text[i].isalnum() or text[i] in "_./-"):
            i += 1
            continue
        j = i + 1
        while j < n and (text[j].isalnum() or text[j] in "_./-"):
            j += 1
        chunk = text[i:j]
        for start in range(0, len(chunk), 64):
            piece = chunk[start : start + 64]
            if len(piece) >= 2:
                tokens.append(piece)
        i = j
    return tokens


def _decisions(clauses: list[str]) -> list[str]:
    return [item for clause in clauses if not _is_negated(clause) for item in _extract_decisions(clause)]


def stated_choices(text: str) -> dict[str, list[str]]:
    """Same-turn explicit decisions only. Superseded facts and hypothetical examples are excluded."""
    return _DEFAULT_SLOTS.stated_choices(_assertions(text))


def mask_large_payload(
    text: str,
    episode_id: str,
    artifact_paths: list[str] | None = None,
    *,
    threshold_tokens: int = 500,
) -> tuple[str, bool]:
    """Fold verbose historical payloads mechanically while preserving head, tail, artifacts, and pointer."""
    raw = text or ""
    total_tokens = estimate_text_tokens(raw)
    if total_tokens <= max(80, threshold_tokens):
        return raw, False
    head = raw[:160].rstrip()
    tail = raw[-120:].lstrip()
    omitted = max(1, total_tokens - estimate_text_tokens(head) - estimate_text_tokens(tail))
    paths = [p for p in (artifact_paths or []) if p][:5]
    paths_note = f"；关联产物：{'、'.join(paths)}" if paths else ""
    ptr_note = f'；如需精确原文请调用 memory_fetch("mem://ep/{episode_id}")' if episode_id else ""
    marker = f"... [已折叠约 {omitted} tokens{paths_note}{ptr_note}] ..."
    return f"{head}\n{marker}\n{tail}", True


class HippocampalMemoryEngine:
    """V3.0 Unified Associative Memory Graph engine (「1+1+1」 Consciousness Frame + bi-temporal graph + sleep consolidation)."""

    def __init__(
        self,
        store: MemoryEngineStore,
        embedder: EmbeddingProvider | None = None,
        *,
        project_key: str = "default",
        semantic_embedder: EmbeddingProvider | None = None,
        fact_slots: FactSlotRegistry | None = None,
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._semantic = semantic_embedder
        self._semantic_cache: dict[bytes, bytes] = {}
        self._project_key = project_key or "default"
        self._fact_slots = fact_slots.copy() if fact_slots is not None else _DEFAULT_SLOTS.copy()
        self._degraded_errors: int = 0
        self._last_degraded_error: str = ""

    @property
    def store(self) -> MemoryEngineStore:
        return self._store

    def embed_text(self, text: str) -> bytes | None:
        return self._embed(text)

    def health_status(self) -> dict[str, Any]:
        """Read-only runtime health summary for embeddings and degraded memory fallbacks."""
        embedder_status: dict[str, Any] = {}
        status_fn = getattr(self._embedder, "status", None)
        if callable(status_fn):
            raw = status_fn()
            if isinstance(raw, dict):
                embedder_status = dict(raw)
        is_semantic = bool(
            embedder_status.get("is_semantic")
            or self._semantic is not None
        )
        return {
            "degraded_errors": self._degraded_errors,
            "last_degraded_error": self._last_degraded_error,
            "embedder": embedder_status,
            "local_semantic_enabled": is_semantic,
            "unified_graph": self.unified_graph_stats(),
        }

    def unified_graph_stats(self, *, namespace: str = "global") -> dict[str, Any]:
        return self._store.unified_graph_stats(project_key=self._project_key, namespace=namespace)

    def register_actor_node(
        self,
        *,
        actor_id: str,
        actor_role: str,
        title: str,
        summary: str,
        capabilities: list[str] | None = None,
        shared_files: list[str] | None = None,
        trigger_cues: list[str] | None = None,
        credit_weight: float = 0.72,
        verified_count: int = 0,
        pointer_uri: str = "",
        peer_id: str = "",
        project_key: str | None = None,
        namespace: str = "global",
    ) -> UnifiedMemoryNode:
        """Upsert a local specialist or federated A2A peer as an Actor node in the Unified Memory Graph."""
        now = utc_now_iso()
        caps = list(dict.fromkeys(c.strip() for c in (capabilities or []) if c and c.strip()))
        files = list(dict.fromkeys(f.strip() for f in (shared_files or []) if f and f.strip()))
        cues = list(dict.fromkeys(c.strip() for c in (trigger_cues or []) if c and c.strip()))
        existing = self._store.get_unified_node(actor_id, namespace=namespace)
        node = UnifiedMemoryNode(
            node_id=actor_id,
            node_kind="actor",
            project_key=project_key or "global",
            title=_one_line(title, 48),
            summary=_one_line(summary, 80),
            pointer_uri=pointer_uri,
            status="active",
            credit_weight=round(max(0.15, min(1.0, float(credit_weight))), 4),
            pinned=False,
            stability_hours=1440.0,
            access_count=existing.access_count if existing else 0,
            last_accessed_at=existing.last_accessed_at if existing else None,
            valid_from=existing.valid_from if existing else now,
            created_at=existing.created_at if existing else now,
            updated_at=now,
            metadata={
                "actor_role": actor_role,
                "peer_id": peer_id,
                "capabilities": caps,
                "shared_files": files,
                "trigger_cues": cues,
                "verified_count": int(verified_count),
            },
            namespace=namespace,
        )
        embed_input = " ".join(part for part in (title, summary, *caps, *files, *cues) if part)
        self._store.upsert_unified_node(node, embedding=self._embed(embed_input))
        # Link capability concepts to this Actor via RELATES_TO so associative diffusion surfaces peers on gaps
        for cap in caps[:8]:
            cap_id = f"cap:{cap.casefold()}"
            if self._store.get_unified_node(cap_id, namespace=namespace) is None:
                self._store.upsert_unified_node(
                    UnifiedMemoryNode(
                        node_id=cap_id,
                        node_kind="fact",
                        project_key="global",
                        title=cap,
                        summary=f"能力标签：{cap}",
                        status="active",
                        credit_weight=0.75,
                        stability_hours=1440.0,
                        created_at=now,
                        updated_at=now,
                        metadata={"capability_tag": cap, "trigger_cues": [cap, *cues[:4]]},
                        namespace=namespace,
                    ),
                    embedding=self._embed(f"{cap} {' '.join(cues[:4])}"),
                )
            cap_hash = hashlib.sha256(f"{cap_id}:{actor_id}".encode("utf-8")).hexdigest()[:12]
            self._store.upsert_unified_edge(
                UnifiedMemoryEdge(
                    edge_id=f"actcap:{cap_hash}",
                    src_id=cap_id,
                    edge_kind="SOLVED_BY",
                    dst_id=actor_id,
                    label=f"capability:{cap}",
                    weight=node.credit_weight,
                    confidence=0.90,
                    status="active",
                    valid_from=now,
                    recorded_at=now,
                    project_key="global",
                    namespace=namespace,
                )
            )
        return node

    def record_objective_outcome(
        self,
        *,
        actor_node_id: str,
        episode_id: str | None = None,
        success: bool,
        label: str = "verified_delivery",
        applied_habit_ids: Collection[str] = (),
        project_key: str | None = None,
        namespace: str = "global",
    ) -> None:
        """Memory Immunity Iron Law: adjust credit weights and SOLVED_BY edges strictly from objective outcomes."""
        proj = project_key or self._project_key
        now = utc_now_iso()
        delta = 0.08 if success else -0.14
        self._store.update_unified_credit(actor_node_id, delta=delta, namespace=namespace)
        for hid in applied_habit_ids:
            self._store.update_unified_credit(hid, delta=(0.10 if success else -0.16), namespace=namespace)
        if episode_id:
            ep_node_id = f"ep:{episode_id}"
            edge_hash = hashlib.sha256(f"{ep_node_id}:{actor_node_id}".encode("utf-8")).hexdigest()[:12]
            self._store.upsert_unified_edge(
                UnifiedMemoryEdge(
                    edge_id=f"solved:{edge_hash}",
                    src_id=ep_node_id,
                    edge_kind="SOLVED_BY",
                    dst_id=actor_node_id,
                    label=_one_line(label, 48),
                    weight=0.88 if success else 0.25,
                    confidence=0.95,
                    status="active" if success else "expired",
                    source_episode_id=episode_id,
                    valid_from=now,
                    valid_until=None if success else now,
                    recorded_at=now,
                    project_key=proj,
                    namespace=namespace,
                )
            )

    def register_fact_slot(self, spec: FactSlotSpec) -> None:
        """Register an additional bi-temporal fact slot on this engine instance."""
        self._fact_slots.register(spec)

    def _embed(self, text: str) -> bytes | None:
        if self._embedder is None or not text.strip():
            return None
        try:
            return self._embedder.embed_one(text[:2000])
        except Exception as exc:
            self._degraded_errors += 1
            self._last_degraded_error = type(exc).__name__
            _LOG.warning("Memory embedding degraded (%s)", type(exc).__name__, exc_info=True)
            return None

    def _embed_many(self, texts: list[str]) -> list[bytes | None]:
        if self._embedder is None or not texts:
            return [None for _ in texts]
        clipped = [t[:2000] for t in texts]
        batch_fn = getattr(self._embedder, "embed_many", None)
        if callable(batch_fn) and len(clipped) > 1:
            try:
                non_empty_idx = [i for i, t in enumerate(clipped) if t.strip()]
                if not non_empty_idx:
                    return [None for _ in texts]
                blobs = batch_fn([clipped[i] for i in non_empty_idx])
                out: list[bytes | None] = [None for _ in texts]
                for i, blob in zip(non_empty_idx, blobs):
                    out[i] = blob
                return out
            except Exception as exc:
                self._degraded_errors += 1
                self._last_degraded_error = type(exc).__name__
                _LOG.warning("Memory batch embedding degraded (%s)", type(exc).__name__, exc_info=True)
        return [self._embed(t) for t in clipped]

    def _similarity_map[Key](self, query: str, blobs: dict[Key, bytes]) -> dict[Key, float]:
        if self._embedder is None or not blobs or not query.strip():
            return {}
        try:
            q_blob = self._embedder.embed_one(query[:2000])
            keys = list(blobs.keys())
            scores = self._embedder.similarity_scores(q_blob, [blobs[k] for k in keys])
            return {k: max(0.0, float(s)) for k, s in zip(keys, scores)}
        except Exception as exc:
            self._degraded_errors += 1
            self._last_degraded_error = type(exc).__name__
            _LOG.warning("Memory similarity scoring degraded (%s)", type(exc).__name__, exc_info=True)
            return {}

    def _semantic_hits(self, query: str, project: str, namespace: str, excluded: set[str]) -> dict[str, float]:
        """A separate, bounded vector space. Re-resolve IDs before scoring or reusing any cached vector."""
        model = self._semantic
        if model is None or not query.strip():
            return {}
        try:
            recent = self._store.list_recent_episodes(
                project_key=project, namespace=namespace, max_age_hours=None, limit=64,
            )
            sources = self._store.get_recall_episodes(
                [ep.episode_id for ep in recent if ep.episode_id not in excluded],
                project_key=project, namespace=namespace,
            )
            # Retain only digests and vectors for this authorized window, never raw excerpts or query text.
            previous, cache = self._semantic_cache, {}
            vectors = []
            for ep in sources.values():
                text = ep.summary or _one_line(ep.user_text, 200)
                digest = hashlib.sha256(text.encode("utf-8")).digest()
                blob = previous.get(digest) or model.embed_one(text)
                vectors.append(blob)
                cache[digest] = blob
            self._semantic_cache = cache
            if not vectors:
                return {}
            scores = model.similarity_scores(model.embed_one(query[:2000]), vectors)
            ranked = sorted(zip(sources, scores, strict=True), key=lambda pair: pair[1], reverse=True)
            return {eid: score for eid, score in ranked[:8] if math.isfinite(score) and 0.48 <= score <= 1.0001}
        except Exception as exc:
            _LOG.warning("Local semantic retrieval unavailable (%s), using standard recall", type(exc).__name__)
            return {}

    def _run_ppr(
        self,
        active_edges: list[BiTemporalEdge],
        seed_weights: dict[str, float],
        *,
        alpha: float = 0.5,
        iterations: int = 10,
        hub_threshold: int = 4,
        stats: dict[str, int] | None = None,
    ) -> dict[str, float]:
        """HippoRAG 2 Personalized PageRank over active bi-temporal graph edges with hub dampening."""
        return run_ppr(
            active_edges,
            seed_weights,
            alpha=alpha,
            iterations=iterations,
            hub_threshold=hub_threshold,
            stats=stats,
        )

    def _graph_recall(
        self, query: str, project: str, namespace: str, active_edges: list[BiTemporalEdge],
        fts_rank: dict[str, int], vec_rank: dict[str, int],
        *,
        stats: dict[str, int] | None = None,
    ) -> dict[str, float]:
        nodes = self._store.list_nodes(project_key=project, limit=200, namespace=namespace)
        node_blobs = self._store.list_node_embeddings(limit=300, namespace=namespace)
        node_vec_scores = self._similarity_map(query, node_blobs)
        query_terms = _jaccard_tokens(query)
        seeds: dict[str, float] = {}
        for ranks in (fts_rank, vec_rank):
            for eid, rank in ranks.items():
                seeds[f"ep:{eid}"] = seeds.get(f"ep:{eid}", 0.0) + 1.0 / (10.0 + rank)
        for node in nodes:
            if node.node_type == "workspace":
                continue
            hits = len(query_terms & _jaccard_tokens(f"{node.title} {node.summary}"))
            similarity = node_vec_scores.get(node.node_id, 0.0)
            if hits or similarity > 0.25 or (node.title and node.title.casefold() in query.casefold()):
                seeds[node.node_id] = max(0.2, hits * 0.4 + similarity)

        # The 200 most recent nodes may no longer include an exact entity.
        # Literal probes preserve mixed identifiers such as "iframe白屏".
        literals = [f"ent:{word}" for word in _extract_literal_tokens(query.casefold())]
        matched = [key for key in sorted(seeds, key=seeds.get, reverse=True) if key.startswith("ent:")]
        ep_frontier = list(dict.fromkeys(
            [f"ep:{eid}" for eid in list(fts_rank)[:2] + list(vec_rank)[:2]]
        ))
        frontier = list(dict.fromkeys(matched + literals))[:8]
        visited: set[str] = set()
        graph = {edge.edge_id: edge for edge in active_edges}
        for hop in range(2):
            probe = list(dict.fromkeys(frontier + (ep_frontier if hop == 0 else [])))
            if not probe:
                break
            visited.update(probe)
            neighbors = self._store.list_adjacent_edges(
                probe, project_key=project, namespace=namespace, per_direction=8,
            )
            following = {}
            for edge in neighbors:
                graph[edge.edge_id] = edge
                for nid in (edge.src_id, edge.dst_id):
                    if hop == 0 and nid in frontier:
                        seeds.setdefault(nid, 1.0)
                    if nid.startswith("ent:") and nid not in visited:
                        following[nid] = max(following.get(nid, 0.0), edge.weight)
            frontier = sorted(following, key=following.get, reverse=True)[:8]
        return self._run_ppr(list(graph.values()), seeds, stats=stats)

    def revise_goal(self, topic_id: str, goal: str, *, project_key: str, namespace: str = "global") -> None:
        """Keep historical episodes addressable, but stop replaying the previous assignment."""
        state = self._store.get_topic_state(topic_id, namespace=namespace)
        if state is not None and state.project_key != project_key:
            raise ValueError("话题不属于当前项目。")
        if state is None:
            state = WorkingStateCard(topic_id, project_key, _one_line(goal, 36))
        # Legacy cards store plain strings without provenance. Only remove entries
        # traceable to the old assignment, retaining manual additions and exclusions.
        has_items = bool(state.constraints or state.rejected_options or state.key_artifacts)
        episodes = self._store.list_topic_episodes(
            topic_id, after_seq=state.goal_after_seq, limit=-1 if has_items else 1, namespace=namespace,
        )
        derived_rules: set[str] = set()
        derived_paths: set[str] = set()
        for ep in episodes:
            source = f"{ep.user_text}\n{ep.assistant_text}"
            derived_rules.update(_extract_constraints(source))
            derived_rules.update(_extract_rejections(source))
            if state.key_artifacts:
                derived_paths.update(ep.artifact_paths)
                derived_paths.update(_extract_entities(source))
        state.constraints = [item for item in state.constraints if item not in derived_rules]
        state.rejected_options = [item for item in state.rejected_options if item not in derived_rules]
        state.key_artifacts = [item for item in state.key_artifacts if item not in derived_paths]
        state.title = _one_line(goal, 36)
        state.goal = _one_line(goal, 240)
        if episodes:
            state.goal_after_seq = episodes[-1].sequence
        state.decisions = [item for item in state.decisions if not item.get("episode_id")]
        self._store.save_topic_state(state, namespace=namespace)
        self.invalidate_workspace_summaries(project_key=project_key, reason="goal_revised", namespace=namespace)

    def _visible_facts(
        self, edges: list[BiTemporalEdge], project: str, namespace: str, excluded: set[str],
    ) -> list[BiTemporalEdge]:
        """Recheck the original speaker, current source visibility and the fact's exact value."""
        return visible_facts(
            self._store, self._fact_slots, edges, project_key=project, namespace=namespace, excluded=excluded,
        )

    def assemble_consciousness_frame(
        self,
        *,
        session_id: str,
        topic_id: str,
        project_key: str | None = None,
        query: str,
        policy: ConsciousnessFramePolicy | None = None,
        recent_turns_fallback: list[dict[str, str]] | None = None,
        now_iso: str | None = None,
        namespace: str = "global",
        persist_new_topic: bool = False,
    ) -> MemoryContextBundle:
        """Assemble the V3.0 「1+1+1」 Consciousness Frame (~1.5K-2.5K constant tokens, zero session wall)."""
        del session_id
        proj = project_key or self._project_key
        cfg = policy or ConsciousnessFramePolicy()
        embed_status: dict[str, Any] = {}
        status_fn = getattr(self._embedder, "status", None)
        if callable(status_fn):
            raw_status = status_fn()
            if isinstance(raw_status, dict):
                embed_status = dict(raw_status)
        return _assemble_consciousness_frame(
            self._store,
            self._fact_slots,
            topic_id=topic_id,
            project_key=proj,
            query=query,
            policy=cfg,
            recent_turns_fallback=recent_turns_fallback,
            now_iso=now_iso,
            namespace=namespace,
            persist_new_topic=persist_new_topic,
            similarity_fn=self._similarity_map,
            semantic_hits_fn=self._semantic_hits,
            graph_recall_fn=self._graph_recall,
            collect_signals_fn=self.collect_project_signals,
            embedding_status=embed_status,
        )

    def assemble_context(
        self,
        *,
        session_id: str,
        topic_id: str,
        project_key: str | None = None,
        query: str,
        recent_turns_fallback: list[dict[str, str]] | None = None,
        token_limit: int = 2000,
        now_iso: str | None = None,
        namespace: str = "global",
        persist_new_topic: bool = True,
    ) -> MemoryContextBundle:
        """Unified single-path entry delegating directly to the 「1+1+1」 Consciousness Frame."""
        policy = ConsciousnessFramePolicy(model_window=max(4000, token_limit * 4))
        return self.assemble_consciousness_frame(
            session_id=session_id,
            topic_id=topic_id,
            project_key=project_key,
            query=query,
            policy=policy,
            recent_turns_fallback=recent_turns_fallback,
            now_iso=now_iso,
            namespace=namespace,
            persist_new_topic=persist_new_topic,
        )

    def ingest_episode(
        self,
        *,
        session_id: str,
        topic_id: str,
        project_key: str | None = None,
        sequence: int | None = None,
        user_text: str,
        assistant_text: str,
        artifact_paths: list[str] | None = None,
        created_at: str | None = None,
        episode_id: str | None = None,
        namespace: str = "global",
    ) -> MemoryEpisode:
        """Persist immutable episode, link unified entities/facts, and update active invariants (zero compaction)."""
        proj = project_key or self._project_key
        eid = episode_id or f"ep_{uuid4().hex[:10]}"
        previous = self._store.get_episode(eid, namespace=namespace) if episode_id else None
        state = self._store.get_topic_state(topic_id, namespace=namespace)
        if state is not None and state.project_key != proj:
            raise ValueError("话题不属于当前项目。")
        if previous is not None:
            # A receipt updates the original episode, never the user's earlier choice.
            if previous.session_id != session_id or previous.topic_id != topic_id or previous.project_key != proj:
                raise ValueError("情景记忆标识与其他会话或话题冲突。")
            sequence = previous.sequence
            user_text = previous.user_text
            created_at = previous.created_at
            artifact_paths = [*previous.artifact_paths, *(artifact_paths or [])]
        elif sequence is None:
            latest = self._store.list_topic_episodes(topic_id, limit=1, namespace=namespace)
            sequence = latest[-1].sequence + 1 if latest else 1
        ts = created_at or utc_now_iso()
        artifacts = list(dict.fromkeys(p for p in (artifact_paths or []) if p))

        combined = f"{user_text}\n{assistant_text}"
        clauses = [] if previous else _assertions(user_text)
        constraints = [item for clause in clauses for item in _extract_constraints(clause)]
        decisions = _decisions(clauses)
        rejected = [item for clause in clauses for item in _extract_rejections(clause)]

        importance = 0.45
        if constraints or "记住" in user_text:
            importance += 0.35
        if decisions:
            importance += 0.25
        if artifacts:
            importance += 0.15
        importance = min(1.0, importance)

        stability = 336.0 if (constraints or decisions or "记住" in user_text) else 72.0
        summary = _one_line(
            f"{_one_line(user_text, 64)} -> {_one_line(assistant_text or '已记录', 120)}",
            200,
        )

        episode = MemoryEpisode(
            episode_id=eid,
            session_id=session_id,
            topic_id=topic_id,
            project_key=proj,
            sequence=sequence,
            user_text=user_text,
            assistant_text=assistant_text,
            summary=summary,
            artifact_paths=artifacts,
            importance=importance,
            stability_hours=stability,
            created_at=ts,
            namespace=namespace,
        )
        entities = _extract_entities(combined)
        new_entities = [
            ent for ent in entities
            if self._store.get_unified_node(f"ent:{ent.casefold()}", namespace=namespace) is None
        ]
        batch_inputs = [f"{user_text}\n{summary}", *new_entities]
        batch_blobs = self._embed_many(batch_inputs)
        embed_blob = batch_blobs[0]
        ent_blobs = {ent: blob for ent, blob in zip(new_entities, batch_blobs[1:])}
        self._store.save_episode(episode, embedding=embed_blob)
        if state and sequence <= state.goal_after_seq and state.goal_after_seq:
            return episode

        # Link semantic entities & episode node into HippoRAG 2 dual-node graph
        ep_node_id = f"ep:{eid}"
        self._store.upsert_node(
            MemoryNode(
                node_id=ep_node_id,
                node_type="topic",
                project_key=proj,
                title=_one_line(user_text, 40),
                summary=summary,
                stability_hours=stability,
                created_at=ts,
                updated_at=ts,
                namespace=namespace,
            ),
            embedding=embed_blob,
        )
        for ent in entities:
            ent_id = f"ent:{ent.casefold()}"
            ent_blob = ent_blobs.get(ent)
            self._store.upsert_node(
                MemoryNode(
                    node_id=ent_id,
                    node_type="entity",
                    project_key=proj,
                    title=ent,
                    summary=f"关联实体：{ent}",
                    created_at=ts,
                    updated_at=ts,
                    namespace=namespace,
                ),
                embedding=ent_blob,
            )
            ent_hash = hashlib.sha256(ent_id.encode("utf-8")).hexdigest()[:12]
            self._store.insert_edge(BiTemporalEdge(
                edge_id=f"mention_{eid}_{ent_hash}",
                src_id=ent_id,
                relation="mentions",
                dst_id=ep_node_id,
                fact_text=f"{ent} 出现在对话「{_one_line(user_text, 28)}」",
                source_episode_id=eid,
                confidence=0.8,
                weight=0.6,
                valid_from=ts,
                recorded_at=ts,
                namespace=namespace,
            ))
            # Mirror entity + RELATES_TO synapse into Unified Memory Graph
            if ent in ent_blobs:
                self._store.upsert_unified_node(
                    UnifiedMemoryNode(
                        node_id=ent_id,
                        node_kind="fact",
                        project_key=proj,
                        title=ent,
                        summary=f"关联实体：{ent}",
                        status="active",
                        credit_weight=0.65,
                        stability_hours=360.0,
                        created_at=ts,
                        updated_at=ts,
                        metadata={"entity": True},
                        namespace=namespace,
                    ),
                    embedding=ent_blob,
                )
            self._store.upsert_unified_edge(
                UnifiedMemoryEdge(
                    edge_id=f"urel:{eid}:{ent_hash}",
                    src_id=ent_id,
                    edge_kind="RELATES_TO",
                    dst_id=ep_node_id,
                    label=f"关联 {ent}",
                    weight=0.62,
                    confidence=0.8,
                    status="active",
                    source_episode_id=eid,
                    valid_from=ts,
                    recorded_at=ts,
                    project_key=proj,
                    namespace=namespace,
                )
            )

        # Deterministic bi-temporal tech-slot contradiction detection (Invalidate-Not-Delete)
        tech_choices = self._fact_slots.technology_choices(clauses)
        for (src_id, relation), value in tech_choices.items():
            self.record_fact(
                src_id=src_id, relation=relation, dst_id=f"choice:{value}",
                fact_text=f"当前配置 {src_id.split(':', 1)[-1]} 采用 {value}",
                source_episode_id=eid, project_key=proj, valid_from=ts, namespace=namespace,
            )
        open_proposals = extract_open_fact_proposals(
            user_text,
            excluded_relations=self._fact_slots.slot_relations().keys(),
        )
        for proposal in open_proposals:
            self.apply_structured_fact(
                proposal,
                source_episode_id=eid,
                recorded_at=ts,
                project_key=proj,
                namespace=namespace,
            )
        if tech_choices:
            self.invalidate_workspace_summaries(
                project_key=proj, reason="fact_slot_updated", now_iso=ts, namespace=namespace,
            )

        # Update working state card & run pointer-preserving compaction if Zone E overflows
        state = state or WorkingStateCard(
            topic_id=topic_id, project_key=proj, title=_one_line(user_text, 36), goal=_one_line(user_text, 120),
        )
        for item in constraints:
            if item not in state.constraints:
                state.constraints.append(item)
        for dec in decisions:
            if not any(dec in str(d.get("text", "")) or str(d.get("text", "")) in dec for d in state.decisions):
                state.decisions.append({"text": dec, "episode_id": eid})
        for rej in rejected:
            if rej not in state.rejected_options:
                state.rejected_options.append(rej)
        for sym in entities:
            if ("/" in sym or "." in sym) and sym not in state.key_artifacts and len(state.key_artifacts) < 24:
                state.key_artifacts.append(sym)
        for art in artifacts:
            if art not in state.key_artifacts:
                state.key_artifacts.append(art)
        self._store.save_topic_state(state, namespace=namespace)
        return episode

    def record_fact(
        self,
        *,
        src_id: str,
        relation: str,
        dst_id: str,
        fact_text: str,
        source_episode_id: str | None = None,
        project_key: str | None = None,
        confidence: float = 0.9,
        weight: float = 0.85,
        valid_from: str | None = None,
        namespace: str = "global",
    ) -> BiTemporalEdge:
        """Insert a bi-temporal fact edge, soft-invalidating conflicting active edges instead of deleting."""
        now = valid_from or datetime.now(timezone.utc).isoformat()
        proj = project_key or self._project_key
        missing_nodes: list[MemoryNode] = []
        for nid in dict.fromkeys((src_id, dst_id)):
            if self._store.get_node(nid, namespace=namespace) is None:
                if nid.startswith(("pref:", "user_md:")):
                    node_type, pinned = "preference", True
                elif nid.startswith("memory_md:"):
                    node_type, pinned = "constraint", True
                elif nid.startswith("workspace:") or nid.startswith("ws_"):
                    node_type, pinned = "workspace", True
                else:
                    node_type, pinned = "entity", False
                missing_nodes.append(
                    MemoryNode(
                        node_id=nid,
                        node_type=node_type,
                        project_key=proj,
                        title=nid.split(":", 1)[-1],
                        summary=fact_text,
                        pinned=pinned,
                        created_at=now,
                        updated_at=now,
                        namespace=namespace,
                    ),
                )

        edge = BiTemporalEdge(
            edge_id=f"edge_{uuid4().hex[:12]}",
            src_id=src_id,
            relation=relation,
            dst_id=dst_id,
            fact_text=fact_text,
            source_episode_id=source_episode_id,
            confidence=confidence,
            weight=weight,
            valid_from=now,
            recorded_at=now,
            namespace=namespace,
        )
        embedding = self._embed(fact_text) if missing_nodes else None
        return self._store.save_fact(
            edge, [(node, embedding) for node in missing_nodes], project_key=proj,
        )

    def fetch_episode(self, episode_id: str, *, namespace: str = "global") -> MemoryEpisode | None:
        episode = self._store.get_episode(episode_id, namespace=namespace)
        return episode if episode and episode.project_key == self._project_key else None

    def is_episode_excluded(self, topic_id: str, episode_id: str, *, namespace: str = "global") -> bool:
        clean_id = episode_id.removeprefix("mem://ep/").strip()
        if not clean_id:
            return False
        state = self._store.get_topic_state(topic_id, namespace=namespace)
        if state is None:
            return False
        return clean_id in state.excluded_episode_ids

    def update_working_state(
        self,
        topic_id: str,
        *,
        goal: str | None = None,
        constraints: list[str] | None = None,
        decisions: list[dict[str, Any]] | None = None,
        rejected_options: list[str] | None = None,
        key_artifacts: list[str] | None = None,
        namespace: str = "global",
    ) -> WorkingStateCard | None:
        state = self._store.get_topic_state(topic_id, namespace=namespace)
        if state is None:
            return None
        if goal is not None:
            state.goal = goal.strip()[:240]
        if constraints is not None:
            state.constraints = [str(c).strip() for c in constraints if str(c).strip()][:30]
        if decisions is not None:
            state.decisions = [dict(d) for d in decisions if isinstance(d, dict) and str(d.get("text", "")).strip()][:30]
        if rejected_options is not None:
            state.rejected_options = [str(r).strip() for r in rejected_options if str(r).strip()][:20]
        if key_artifacts is not None:
            state.key_artifacts = [str(a).strip() for a in key_artifacts if str(a).strip()][:30]
        self._store.save_topic_state(state, namespace=namespace)
        if any(value is not None for value in (constraints, decisions, rejected_options)):
            self.invalidate_workspace_summaries(
                project_key=state.project_key, reason="working_state_updated", namespace=namespace,
            )
        return state

    def exclude_episode(self, topic_id: str, episode_id: str, *, namespace: str = "global") -> WorkingStateCard | None:
        state = self._store.get_topic_state(topic_id, namespace=namespace)
        if state is None:
            return None
        clean_id = episode_id.removeprefix("mem://ep/").strip()
        if clean_id and clean_id not in state.excluded_episode_ids:
            state.excluded_episode_ids.append(clean_id)
            source = self._store.get_episode(clean_id, namespace=namespace)
            if source and source.topic_id == topic_id and source.project_key == state.project_key:
                clauses = _assertions(source.user_text)
                derived = {
                    item
                    for text in clauses
                    for item in (*_extract_constraints(text), *_extract_rejections(text))
                }
                state.constraints = [text for text in state.constraints if text not in derived]
                state.rejected_options = [text for text in state.rejected_options if text not in derived]
                state.decisions = [d for d in state.decisions if d.get("episode_id") != clean_id]
                if state.title == _one_line(source.user_text, 36):
                    state.title = "当前任务"
                if state.goal == _one_line(source.user_text, 120):
                    state.goal = ""
            self.invalidate_workspace_summaries(
                project_key=state.project_key, reason="episode_excluded", namespace=namespace,
            )
        self._store.save_topic_state(state, namespace=namespace)
        return state

    def query_facts(
        self, *, include_historical: bool = False, limit: int = 40, namespace: str = "global",
    ) -> list[BiTemporalEdge]:
        return self._store.list_edges(include_historical=include_historical, limit=limit, namespace=namespace)

    def recall_namespaces(self, query: str, namespaces: Collection[str], *, limit: int = 8) -> list[str]:
        """Recall active facts and matching episodes from the caller's exact allowlist."""
        if not namespaces or limit <= 0:
            return []
        query = query.strip()
        terms = set(list(dict.fromkeys(cjk_fts_tokens(query.casefold())))[:16])
        candidate_limit = max(limit * 4, 24)
        ranked: list[tuple[float, str, str]] = []
        facts: dict[tuple[str, str], BiTemporalEdge] = {}
        episodes: dict[tuple[str, str], MemoryEpisode] = {}
        embeddings: dict[tuple[str, str, str], bytes] = {}

        def coverage(text: str) -> float:
            return len(terms.intersection(cjk_fts_tokens(text.casefold()))) / max(1, len(terms))

        for namespace in sorted(set(namespaces)):
            for edge in self._store.search_facts(query, namespace=namespace, limit=candidate_limit):
                facts[(namespace, edge.edge_id)] = edge
            if query:
                for ep in self._store.search_episodes_fts(query, limit=candidate_limit, namespace=namespace):
                    episodes[(namespace, ep.episode_id)] = ep
                if self._embedder is not None:
                    blobs = self._store.list_episode_embeddings(limit=candidate_limit, namespace=namespace)
                    embeddings.update({("episode", namespace, eid): blob for eid, blob in blobs.items()})
                    for edge, blob in self._store.list_embedded_facts(namespace=namespace, limit=candidate_limit):
                        facts[(namespace, edge.edge_id)] = edge
                        embeddings[("fact", namespace, edge.edge_id)] = blob

        semantic_scores = self._similarity_map(query, embeddings)
        for (kind, namespace, episode_id), score in semantic_scores.items():
            key = (namespace, episode_id)
            if kind == "episode" and score > 0.25 and key not in episodes:
                ep = self._store.get_episode(episode_id, namespace=namespace)
                if ep is not None:
                    episodes[key] = ep

        # Revalidate both lexical and vector candidates, even for an allowlisted namespace.
        visible_facts = {}
        visible_episodes = {}
        for namespace in set(namespaces):
            scoped = self._store.list_project_facts(
                project_key=self._project_key, namespace=namespace,
                active_ids=[eid for ns, eid in facts if ns == namespace], limit=candidate_limit * 2,
            )
            for edge in self._visible_facts(scoped, self._project_key, namespace, set()):
                visible_facts[namespace, edge.edge_id] = edge
            resolved = self._store.get_recall_episodes(
                [eid for ns, eid in episodes if ns == namespace], project_key=self._project_key, namespace=namespace,
            )
            visible_episodes.update({(namespace, eid): ep for eid, ep in resolved.items()})

        for key, edge in visible_facts.items():
            # Compiled workspace text can combine multiple topics and carry stale conclusions.
            if edge.relation in {"workspace_rules", "workspace_digest"}:
                continue
            lexical = coverage(edge.fact_text) if query else 0.0
            semantic = semantic_scores.get(("fact", *key), 0.0)
            if not query or lexical > 0 or semantic > 0.25:
                ranked.append((max(lexical, semantic), edge.recorded_at, edge.fact_text))

        for key, ep in visible_episodes.items():
            relevance = max(
                coverage(f"{ep.summary} {ep.user_text} {ep.assistant_text} {' '.join(ep.artifact_paths)}"),
                semantic_scores.get(("episode", *key), 0.0),
            )
            summary = ep.summary or _one_line(ep.assistant_text or ep.user_text, 180)
            if summary:
                ranked.append((relevance, ep.created_at, summary))

        return list(dict.fromkeys(text for _, _, text in sorted(ranked, reverse=True) if text.strip()))[:limit]

    def search_episodes(
        self,
        query: str,
        *,
        project_key: str | None = None,
        exclude_episode_ids: Collection[str] = (),
        limit: int = 5,
        namespace: str = "global",
    ) -> list[MemoryEpisode]:
        """Search project episodes in the unified brain.db store by FTS5 and full-text lexical overlap."""
        proj = project_key or self._project_key
        excluded = set(exclude_episode_ids)
        query_terms = _jaccard_tokens(query)
        filtered_query = " ".join(sorted(query_terms)) if query_terms else query.strip()
        fts_hits = self._store.search_episodes_fts(filtered_query, limit=30, namespace=namespace) if filtered_query else []
        recent_hits = self._store.list_recent_episodes(
            project_key=proj, max_age_hours=24 * 30, limit=60, namespace=namespace,
        )
        fts_rank = {ep.episode_id: idx + 1 for idx, ep in enumerate(fts_hits) if ep.project_key == proj}
        candidate_ids = (set(fts_rank) | {ep.episode_id for ep in recent_hits}) - excluded
        if not candidate_ids:
            return []
        candidates = self._store.get_recall_episodes(candidate_ids, project_key=proj, namespace=namespace)
        full_tokens_map = {
            eid: _jaccard_tokens(f"{ep.summary} {ep.user_text[:4000]} {ep.assistant_text[:2000]}")
            for eid, ep in candidates.items()
        }
        cand_idf = _compute_idf(query_terms, full_tokens_map.values())
        scored: list[tuple[float, str, MemoryEpisode]] = []
        for eid, ep in candidates.items():
            full_tokens = full_tokens_map[eid]
            overlap = _weighted_overlap(query_terms, full_tokens, cand_idf)
            if query_terms and overlap == 0.0 and eid not in fts_rank:
                low_text = f"{ep.user_text} {ep.assistant_text}".casefold()
                total_w = sum(cand_idf.get(t, 1.0) for t in query_terms) or 1.0
                sub_w = sum(cand_idf.get(t, 1.0) for t in query_terms if len(t) >= 3 and t in low_text)
                if sub_w == 0.0:
                    continue
                overlap = (sub_w / total_w) * 0.5
            rank_bonus = (1.0 / (10 + fts_rank[eid])) * 10.0 if eid in fts_rank else 0.0
            scored.append((overlap * 2.0 + rank_bonus, ep.created_at, ep))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [ep for _, _, ep in scored[: max(1, limit)]]

    def query_focused_excerpt(self, episode: MemoryEpisode, query: str, *, max_chars: int = 560) -> str:
        """Build a query-centered excerpt for recall notes."""
        return _query_focused_summary(episode, _jaccard_tokens(query), max_chars=max_chars)

    def reconcile_organ_notes(self, namespace: str, keep_texts: Collection[str]) -> None:
        """End the validity of managed private notes removed from the organ's Markdown."""
        if not namespace.startswith("organ:") or not namespace.removeprefix("organ:"):
            raise ValueError("只能同步专员私有命名空间中的笔记。")
        self._store.invalidate_removed_facts(
            namespace=namespace, relation="organ_private_note", keep_texts=keep_texts,
            valid_until=datetime.now(timezone.utc).isoformat(),
        )

    def collect_project_signals(
        self,
        project_key: str | None = None,
        *,
        max_episodes: int = 80,
        excluded: Collection[str] = (),
        namespace: str = "global",
    ) -> tuple[list[str], list[str]]:
        """Collect recent project constraints and decisions for sleep-time pre-compilation."""
        proj = project_key or self._project_key
        episodes = self._store.list_recent_episodes(
            project_key=proj, max_age_hours=720.0, limit=max_episodes, namespace=namespace,
        )
        sources = self._store.get_recall_episodes(
            [ep.episode_id for ep in episodes if ep.episode_id not in excluded], project_key=proj, namespace=namespace,
        )
        constraints: list[str] = []
        decisions: list[str] = []
        current = {}
        for relation in self._fact_slots.slot_relations():
            for edge in self._store.list_active_edges(relation=relation, project_key=proj, namespace=namespace):
                source = sources.get(edge.source_episode_id)
                if not source:
                    continue
                choices = self._fact_slots.technology_choices(_assertions(source.user_text))
                if edge.dst_id == f"choice:{choices.get((edge.src_id, relation))}":
                    decisions.append(edge.fact_text)
                    current[relation] = edge
        for ep in episodes:
            if ep.episode_id not in sources:
                continue
            clauses = _assertions(ep.user_text)
            for clause in clauses:
                for item in _extract_constraints(clause):
                    if item and item not in constraints and not self._fact_slots.conflicts_with_choice(item, current):
                        constraints.append(item)
            for item in _decisions(clauses):
                if not self._fact_slots.related_relations(item) and item not in decisions:
                    decisions.append(item)
        return constraints[:8], decisions[:8]

    def apply_structured_fact(
        self,
        proposal: StructuredFactProposal,
        *,
        session_id: str = "",
        source_episode_id: str | None = None,
        recorded_at: str | None = None,
        project_key: str | None = None,
        namespace: str = "global",
    ) -> tuple[bool, str]:
        """Validate and persist an open structured fact slot with bi-temporal invalidation."""
        del session_id
        ok, reason = self._fact_slots.validate_proposal(proposal)
        if not ok:
            return False, reason
        normalized = self._fact_slots.normalize_open_slot(proposal)
        assert normalized is not None
        src_id, relation, value = normalized
        proj = project_key or self._project_key
        ts = recorded_at or utc_now_iso()
        self.record_fact(
            src_id=src_id,
            relation=relation,
            dst_id=f"choice:{value}",
            fact_text=f"当前配置 {src_id.split(':', 1)[-1]} 采用 {value}",
            source_episode_id=source_episode_id,
            project_key=proj,
            valid_from=ts,
            namespace=namespace,
        )
        self.invalidate_workspace_summaries(
            project_key=proj,
            reason="open_fact_slot_updated",
            now_iso=ts,
            namespace=namespace,
        )
        return True, "ok"

    def invalidate_workspace_summaries(
        self,
        *,
        project_key: str | None = None,
        reason: str = "",
        now_iso: str | None = None,
        namespace: str = "global",
    ) -> int:
        """Soft-invalidate precompiled workspace rule/digest edges after upstream edits or revocations."""
        proj = project_key or self._project_key
        src_id = f"workspace:{proj}"
        ts = now_iso or utc_now_iso()
        tag = f"invalidated:{reason}" if reason else "invalidated"
        count = 0
        for relation in ("workspace_rules", "workspace_digest"):
            for edge in self._store.list_active_edges(src_id=src_id, relation=relation, namespace=namespace):
                self._store.invalidate_edge(edge.edge_id, valid_until=ts, superseded_by=tag, namespace=namespace)
                count += 1
        return count

    def store_workspace_brief(
        self,
        brief: WorkspaceBrief,
        *,
        now_iso: str | None = None,
        namespace: str = "global",
    ) -> list[BiTemporalEdge]:
        """Persist pre-compiled workspace brief via bi-temporal edges (Invalidate-Not-Delete)."""
        ts = now_iso or brief.compiled_at or utc_now_iso()
        src_id = f"workspace:{brief.project_key}"
        edges: list[BiTemporalEdge] = []

        edges.append(self.record_fact(
            src_id=src_id,
            relation="workspace_map",
            dst_id=f"ws_map:{brief.fingerprint[:12]}",
            fact_text=brief.structure_fact_text(),
            project_key=brief.project_key,
            confidence=0.95,
            weight=0.92,
            valid_from=ts,
            namespace=namespace,
        ))

        if brief.active_constraints or brief.active_decisions:
            rules_text = brief.rules_fact_text()
            rules_sig = hashlib.sha256(rules_text.encode("utf-8")).hexdigest()[:12]
            edges.append(self.record_fact(
                src_id=src_id,
                relation="workspace_rules",
                dst_id=f"ws_rules:{rules_sig}",
                fact_text=rules_text,
                project_key=brief.project_key,
                confidence=0.9,
                weight=0.9,
                valid_from=ts,
                namespace=namespace,
            ))

        # Retire old summaries even when the new compilation has no rules.
        obsolete = ["workspace_digest"]
        if not (brief.active_constraints or brief.active_decisions):
            obsolete.append("workspace_rules")
        if not brief.recurring_errors:
            obsolete.append("workspace_pitfalls")
        for relation in obsolete:
            for edge in self._store.list_active_edges(src_id=src_id, relation=relation, namespace=namespace):
                self._store.invalidate_edge(edge.edge_id, valid_until=ts, superseded_by="", namespace=namespace)

        if brief.recurring_errors:
            err_text = brief.pitfalls_fact_text()
            err_sig = hashlib.sha256(err_text.encode("utf-8")).hexdigest()[:12]
            edges.append(self.record_fact(
                src_id=src_id,
                relation="workspace_pitfalls",
                dst_id=f"ws_pitfalls:{err_sig}",
                fact_text=err_text,
                project_key=brief.project_key,
                confidence=0.88,
                weight=0.88,
                valid_from=ts,
                namespace=namespace,
            ))
        return edges

    @property
    def has_semantic_embedder(self) -> bool:
        if self._semantic is not None:
            return True
        return bool(getattr(self._embedder, "is_semantic", False))

    def get_workspace_brief_summary(self, project_key: str, *, namespace: str = "global") -> dict[str, Any]:
        """Return active pre-compiled workspace brief facts for read-only UI inspection."""
        src_id = f"workspace:{project_key}"
        relations = {
            "workspace_map": "map",
            "workspace_rules": "rules",
            "workspace_pitfalls": "pitfalls",
            "workspace_digest": "digest",
        }
        result: dict[str, Any] = {
            "compiled": False,
            "compiled_at": None,
            "map": None,
            "rules": None,
            "pitfalls": None,
            "digest": None,
        }
        latest_ts = ""
        for rel, key in relations.items():
            edges = self._store.list_active_edges(src_id=src_id, relation=rel, namespace=namespace)
            if not edges:
                continue
            edge = sorted(edges, key=lambda e: e.valid_from, reverse=True)[0]
            result[key] = edge.fact_text
            if edge.valid_from and edge.valid_from > latest_ts:
                latest_ts = edge.valid_from
        if latest_ts or any(result[k] for k in ("map", "rules", "pitfalls", "digest")):
            result["compiled"] = True
            result["compiled_at"] = latest_ts or None
        return result

    def consolidate(self, *, now_iso: str | None = None, namespace: str = "global") -> dict[str, int]:
        """V3.0 Nightly Deep Sleep on the Unified Memory Graph:
        1. Reinforce frequently recalled episodes & unified nodes (Ebbinghaus stability boost);
        2. Build cross-day RELATES_TO bridge edges across episodes sharing entities;
        3. Distill recurring episode patterns (>=3 similar episodes) into trial Habit nodes;
        4. Decay & prune unvalidated/idle weak synapses.
        """
        now = _parse_iso(now_iso) or datetime.now(timezone.utc)
        now_str = now.isoformat()
        recent = self._store.list_recent_episodes(max_age_hours=720.0, limit=200, namespace=namespace)
        reinforced_eps = [ep.episode_id for ep in recent if ep.access_count >= 2]
        if reinforced_eps:
            self._store.touch_episodes(reinforced_eps, boost_stability=True, namespace=namespace)
            self._store.touch_unified_nodes([f"ep:{eid}" for eid in reinforced_eps], boost_stability=True, namespace=namespace)
        nodes = self._store.list_nodes(limit=200, namespace=namespace)
        reinforced_nodes = [n.node_id for n in nodes if n.access_count >= 2]
        if reinforced_nodes:
            self._store.touch_nodes(reinforced_nodes, boost_stability=True, namespace=namespace)

        # Cross-day bridge edges: connect episodes from different calendar days that share an entity
        ep_days: dict[str, str] = {f"ep:{ep.episode_id}": (ep.created_at or "")[:10] for ep in recent}
        entity_episodes: dict[str, list[str]] = defaultdict(list)
        for edge in self._store.list_unified_edges(
            project_key=self._project_key, edge_kinds=("RELATES_TO",), limit=500, namespace=namespace,
        ):
            if edge.src_id.startswith("ent:") and edge.dst_id.startswith("ep:"):
                entity_episodes[edge.src_id].append(edge.dst_id)
            elif edge.dst_id.startswith("ent:") and edge.src_id.startswith("ep:"):
                entity_episodes[edge.dst_id].append(edge.src_id)

        bridge_edges_created = 0
        for ent_id, ep_nodes in entity_episodes.items():
            unique_eps = list(dict.fromkeys(ep_nodes))
            if len(unique_eps) < 2:
                continue
            for idx in range(len(unique_eps) - 1):
                a, b = unique_eps[idx], unique_eps[idx + 1]
                day_a, day_b = ep_days.get(a, ""), ep_days.get(b, "")
                if day_a and day_b and day_a != day_b:
                    pair = sorted((a, b))
                    bhash = hashlib.sha256(f"{pair[0]}:{pair[1]}".encode("utf-8")).hexdigest()[:12]
                    self._store.upsert_unified_edge(
                        UnifiedMemoryEdge(
                            edge_id=f"bridge:{bhash}",
                            src_id=pair[0],
                            edge_kind="RELATES_TO",
                            dst_id=pair[1],
                            label=f"cross_day:{ent_id.removeprefix('ent:')}",
                            weight=0.72,
                            confidence=0.85,
                            status="active",
                            valid_from=now_str,
                            recorded_at=now_str,
                            project_key=self._project_key,
                            namespace=namespace,
                        )
                    )
                    bridge_edges_created += 1

        # Distill recurring high-frequency entity episode clusters (>=3 episodes) into trial Habit/Skill nodes
        distilled_habits = 0
        for ent_id, ep_nodes in entity_episodes.items():
            unique_eps = list(dict.fromkeys(ep_nodes))
            if len(unique_eps) < 3:
                continue
            ent_name = ent_id.removeprefix("ent:")
            habit_id = f"habit_sleep_{hashlib.sha256(ent_name.encode('utf-8')).hexdigest()[:10]}"
            if self._store.get_unified_node(habit_id, namespace=namespace) is not None:
                continue
            ep_summaries = [
                (self._store.get_unified_node(eid, namespace=namespace).summary)
                for eid in unique_eps[:3]
                if self._store.get_unified_node(eid, namespace=namespace) is not None
            ]
            if not ep_summaries:
                continue
            summary = _one_line(f"围绕「{ent_name}」高频模式：{ep_summaries[0]}", 80)
            self._store.upsert_unified_node(
                UnifiedMemoryNode(
                    node_id=habit_id,
                    node_kind="habit",
                    project_key=self._project_key,
                    title=_one_line(f"{ent_name} 经验模式", 40),
                    summary=summary,
                    pointer_uri=f"mem://ep/{unique_eps[0].removeprefix('ep:')}",
                    status="trial",
                    credit_weight=0.62,
                    pinned=False,
                    stability_hours=336.0,
                    valid_from=now_str,
                    created_at=now_str,
                    updated_at=now_str,
                    metadata={
                        "origin": "sleep_distilled",
                        "source_episodes": unique_eps[:5],
                        "trigger_cues": [ent_name],
                    },
                    namespace=namespace,
                ),
                embedding=self._embed(f"{ent_name} {summary}"),
            )
            self._store.upsert_unified_edge(
                UnifiedMemoryEdge(
                    edge_id=f"distill:{habit_id}",
                    src_id=ent_id,
                    edge_kind="SOLVED_BY",
                    dst_id=habit_id,
                    label="sleep_distilled",
                    weight=0.62,
                    confidence=0.80,
                    status="trial",
                    valid_from=now_str,
                    recorded_at=now_str,
                    project_key=self._project_key,
                    namespace=namespace,
                )
            )
            distilled_habits += 1

        decayed_edges, pruned_edges = self._store.decay_and_prune_unified_edges(
            now_iso=now_str, namespace=namespace,
        )
        all_edges = self._store.list_edges(include_historical=True, limit=400, namespace=namespace)
        superseded_count = sum(1 for e in all_edges if e.valid_until is not None)
        archived_count = sum(1 for ep in recent if _age_hours(ep.created_at, now) > 720.0 and ep.stability_hours <= 72.0)
        return {
            "reinforced_episodes": len(reinforced_eps),
            "reinforced_nodes": len(reinforced_nodes),
            "bridge_edges_created": bridge_edges_created,
            "distilled_habits": distilled_habits,
            "decayed_edges": decayed_edges,
            "pruned_edges": pruned_edges,
            "superseded_facts": superseded_count,
            "archived_episodes": archived_count,
        }
