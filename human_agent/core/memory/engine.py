"""HCME v2 Core Engine: Hybrid System 1+2 retrieval, HippoRAG 2 PPR, bi-temporal invalidation, and pointer-preserving compaction."""

from __future__ import annotations

import hashlib
import logging
import math
import time
from collections.abc import Collection
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from human_agent.contracts import (
    BiTemporalEdge,
    ContextTokenBudget,
    ContextWindowPolicy,
    MemoryContextBundle,
    MemoryEpisode,
    MemoryNode,
    OmittedIndexItem,
    RecalledEpisode,
    WorkingStateCard,
    WorkspaceBrief,
    cjk_fts_tokens,
    estimate_text_tokens,
    utc_now_iso,
)
from human_agent.ports import EmbeddingProvider, MemoryEngineStore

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
    collect_recall_candidates,
    compute_idf as _compute_idf,
    extract_constraints as _extract_constraints,
    extract_decisions as _extract_decisions,
    extract_entities as _extract_entities,
    extract_rejections as _extract_rejections,
    jaccard_tokens as _jaccard_tokens,
    load_or_init_working_state,
    one_line as _one_line,
    parse_iso as _parse_iso,
    query_focused_summary as _query_focused_summary,
    run_ppr,
    score_candidate_episodes,
    select_facts_and_prune_state,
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
    """Four-tier HCME v2 engine (L0 Working Desk, L1 Episodes, L2 Bi-Temporal Graph, L3 Consolidation)."""

    def __init__(
        self,
        store: MemoryEngineStore,
        embedder: EmbeddingProvider | None = None,
        *,
        project_key: str = "default",
        zone_e_budget: int = 6000,
        semantic_embedder: EmbeddingProvider | None = None,
        fact_slots: FactSlotRegistry | None = None,
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._semantic = semantic_embedder
        self._semantic_cache: dict[bytes, bytes] = {}
        self._project_key = project_key or "default"
        self._zone_e_budget = max(400, zone_e_budget)
        self._fact_slots = fact_slots.copy() if fact_slots is not None else _DEFAULT_SLOTS.copy()
        self._degraded_errors: int = 0
        self._last_degraded_error: str = ""

    def health_status(self) -> dict[str, Any]:
        """Read-only runtime health summary for embeddings and degraded memory fallbacks."""
        embedder_status: dict[str, Any] = {}
        status_fn = getattr(self._embedder, "status", None)
        if callable(status_fn):
            raw = status_fn()
            if isinstance(raw, dict):
                embedder_status = dict(raw)
        return {
            "degraded_errors": self._degraded_errors,
            "last_degraded_error": self._last_degraded_error,
            "embedder": embedder_status,
            "local_semantic_enabled": self._semantic is not None,
        }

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
        state.last_compacted_seq = max(state.last_compacted_seq, state.goal_after_seq)
        state.compacted_milestones.clear()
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

    def assemble_context(
        self,
        *,
        session_id: str,
        topic_id: str,
        project_key: str | None = None,
        query: str,
        recent_turns_fallback: list[dict[str, str]] | None = None,
        token_limit: int = 16000,
        now_iso: str | None = None,
        namespace: str = "global",
        persist_new_topic: bool = True,
    ) -> MemoryContextBundle:
        """Fast-path deterministic context assembler (Zones A-E) targeting < 80ms."""
        started = time.perf_counter()
        del session_id
        proj = project_key or self._project_key
        now = _parse_iso(now_iso) or datetime.now(timezone.utc)
        working_state = load_or_init_working_state(
            self._store,
            topic_id=topic_id,
            project_key=proj,
            query=query,
            namespace=namespace,
            persist_new_topic=persist_new_topic,
        )

        # Zone E: Token-budgeted hot turns (replaces fixed 4-turn hard cap)
        zone_e_cap = min(self._zone_e_budget, max(600, int(token_limit * 0.4)))
        topic_episodes = self._store.list_topic_episodes(
            topic_id, after_seq=working_state.goal_after_seq, limit=30, namespace=namespace,
        )
        used_e_tokens = 0
        displayed_ep_ids: set[str] = set()

        candidate_turns: list[tuple[str | None, dict[str, str]]] = []
        for ep in topic_episodes:
            if ep.project_key != proj or ep.episode_id in working_state.excluded_episode_ids:
                continue
            if ep.user_text.strip():
                candidate_turns.append((ep.episode_id, {"role": "user", "content": ep.user_text}))
            if ep.assistant_text.strip():
                candidate_turns.append((ep.episode_id, {"role": "assistant", "content": ep.assistant_text}))
        if (
            not topic_episodes
            and not working_state.goal_after_seq
            and not working_state.excluded_episode_ids
            and recent_turns_fallback
        ):
            for turn in recent_turns_fallback:
                content = str(turn.get("content", "")).strip()
                if content:
                    candidate_turns.append((None, {"role": str(turn.get("role", "user")), "content": content}))

        selected_rev: list[dict[str, str]] = []
        for ep_id, turn in reversed(candidate_turns):
            tok = estimate_text_tokens(turn["content"]) + 12
            if selected_rev and used_e_tokens + tok > zone_e_cap:
                break
            selected_rev.append(turn)
            used_e_tokens += tok
            if ep_id:
                displayed_ep_ids.add(ep_id)
        hot_turns = list(reversed(selected_rev))

        excluded = set(working_state.excluded_episode_ids) | displayed_ep_ids
        candidates = collect_recall_candidates(
            self._store,
            query=query,
            project_key=proj,
            namespace=namespace,
            excluded_ids=excluded,
            similarity_fn=self._similarity_map,
            semantic_hits_fn=self._semantic_hits,
            graph_recall_fn=self._graph_recall,
        )
        zone_d_cap = max(300, int(token_limit * 0.07))
        facts = select_facts_and_prune_state(
            self._store,
            self._fact_slots,
            working_state=working_state,
            candidates=candidates,
            query=query,
            project_key=proj,
            namespace=namespace,
            zone_d_cap=zone_d_cap,
            collect_signals_fn=self.collect_project_signals,
        )
        scored_episodes, _ = score_candidate_episodes(
            self._fact_slots,
            candidates=candidates,
            facts=facts,
            topic_id=topic_id,
            project_key=proj,
            now=now,
            use_idf=False,
            same_topic_reason="同话题历史背景",
            allow_same_topic_bypass=False,
        )

        # Lightweight MMR deduplication & Zone C budget packing
        zone_c_cap = max(400, int(token_limit * 0.1))
        recent_episodes: list[RecalledEpisode] = []
        used_c_tokens = 0
        seen_token_sets: list[set[str]] = []
        for score, age_h, reason, ep in scored_episodes:
            if len(recent_episodes) >= 4:
                break
            summary = _query_focused_summary(ep, candidates.query_terms, max_chars=420)
            toks = _jaccard_tokens(summary)
            if any(len(toks & prev) / max(1, len(toks | prev)) > 0.78 for prev in seen_token_sets):
                continue
            need_tok = estimate_text_tokens(summary) + 24
            if recent_episodes and used_c_tokens + need_tok > zone_c_cap:
                continue
            seen_token_sets.append(toks)
            used_c_tokens += need_tok
            recent_episodes.append(RecalledEpisode(
                episode_id=ep.episode_id,
                session_id=ep.session_id,
                topic_id=ep.topic_id,
                title=_one_line(ep.user_text, 36) or "历史记录",
                summary=summary,
                artifact_paths=list(ep.artifact_paths),
                created_at=ep.created_at,
                score=round(score, 4),
                age_hours=round(age_h, 2),
                reason=reason,
            ))

        if recent_episodes:
            self._store.touch_episodes([item.episode_id for item in recent_episodes], namespace=namespace)

        zone_b_tokens = estimate_text_tokens(str(working_state.to_dict()))
        zone_a_tokens = 950
        budget = ContextTokenBudget(
            total_limit=token_limit,
            zone_a_tokens=zone_a_tokens,
            zone_b_tokens=zone_b_tokens,
            zone_c_tokens=used_c_tokens,
            zone_d_tokens=facts.used_d_tokens,
            zone_e_tokens=used_e_tokens,
            used_total=zone_a_tokens + zone_b_tokens + used_c_tokens + facts.used_d_tokens + used_e_tokens,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        funnel = {
            "fts_hits": len(candidates.fts_rank),
            "recent_hits": len(candidates.recent_hits),
            "semantic_hits": len(candidates.semantic_hits),
            "graph_added": len(candidates.graph_added_ids),
            "candidate_pool": len(candidates.all_candidates),
            "scored_pass": len(scored_episodes),
            "selected_episodes": len(recent_episodes),
            "active_facts_selected": len(facts.active_facts),
            "hub_edges_dampened": candidates.ppr_stats.get("hub_edges_dampened", 0),
        }
        return MemoryContextBundle(
            topic_id=topic_id,
            project_key=proj,
            working_state=working_state,
            recent_episodes=recent_episodes,
            active_facts=facts.active_facts,
            historical_facts=facts.historical_facts,
            hot_turns=hot_turns,
            budget=budget,
            assembly_ms=elapsed_ms,
            funnel=funnel,
        )

    def _render_episode_turns(
        self,
        ep: MemoryEpisode,
        *,
        fold: bool,
        threshold_tokens: int,
    ) -> tuple[list[dict[str, str]], bool]:
        turns: list[dict[str, str]] = []
        did_fold = False
        if ep.user_text.strip():
            text = ep.user_text
            if fold:
                text, folded = mask_large_payload(
                    text, ep.episode_id, ep.artifact_paths, threshold_tokens=threshold_tokens,
                )
                did_fold = did_fold or folded
            turns.append({"role": "user", "content": text})
        if ep.assistant_text.strip():
            text = ep.assistant_text
            if fold:
                text, folded = mask_large_payload(
                    text, ep.episode_id, ep.artifact_paths, threshold_tokens=threshold_tokens,
                )
                did_fold = did_fold or folded
            turns.append({"role": "assistant", "content": text})
        return turns, did_fold

    def select_epoch_context(
        self,
        *,
        session_id: str,
        topic_id: str,
        project_key: str | None = None,
        query: str,
        policy: ContextWindowPolicy | None = None,
        recent_turns_fallback: list[dict[str, str]] | None = None,
        now_iso: str | None = None,
        namespace: str = "global",
        persist_new_topic: bool = False,
    ) -> MemoryContextBundle:
        """Sawtooth Epoch assembler: 3-slot quotas (pinned / paired tail / weighted relevance) + omitted index."""
        started = time.perf_counter()
        del session_id
        cfg = policy or ContextWindowPolicy()
        proj = project_key or self._project_key
        now = _parse_iso(now_iso) or datetime.now(timezone.utc)
        working_state = load_or_init_working_state(
            self._store,
            topic_id=topic_id,
            project_key=proj,
            query=query,
            namespace=namespace,
            persist_new_topic=persist_new_topic,
        )

        excluded_state = set(working_state.excluded_episode_ids)
        raw_topic_eps = self._store.list_topic_episodes(
            topic_id, after_seq=working_state.goal_after_seq, limit=60, namespace=namespace,
        )
        topic_episodes = [
            ep for ep in raw_topic_eps
            if ep.project_key == proj and ep.episode_id not in excluded_state
        ]

        # Slot 2: Continuous paired tail (at least `exempt_recent_turns` verbatim)
        tail_selected: list[tuple[MemoryEpisode, list[dict[str, str]]]] = []
        tail_ep_ids: set[str] = set()
        folded_ids: list[str] = []
        used_tail_tokens = 0
        exempt = max(1, cfg.exempt_recent_turns)

        for idx_from_end, ep in enumerate(reversed(topic_episodes)):
            should_fold = idx_from_end >= exempt
            turns, did_fold = self._render_episode_turns(
                ep, fold=should_fold, threshold_tokens=cfg.payload_fold_tokens,
            )
            if not turns:
                continue
            cost = sum(estimate_text_tokens(t["content"]) + 10 for t in turns)
            if idx_from_end >= exempt and used_tail_tokens + cost > cfg.tail_quota:
                break
            tail_selected.append((ep, turns))
            tail_ep_ids.add(ep.episode_id)
            used_tail_tokens += cost
            if did_fold:
                folded_ids.append(ep.episode_id)

        excluded_for_rank = excluded_state | tail_ep_ids
        older_topic_ids = {ep.episode_id for ep in topic_episodes if ep.episode_id not in excluded_for_rank}
        candidates = collect_recall_candidates(
            self._store,
            query=query,
            project_key=proj,
            namespace=namespace,
            excluded_ids=excluded_for_rank,
            similarity_fn=self._similarity_map,
            semantic_hits_fn=self._semantic_hits,
            graph_recall_fn=self._graph_recall,
            extra_candidate_ids=older_topic_ids,
        )

        # Slot 1: Pinned hard constraints & active bi-temporal facts
        zone_d_cap = max(200, cfg.pinned_quota // 2)
        facts = select_facts_and_prune_state(
            self._store,
            self._fact_slots,
            working_state=working_state,
            candidates=candidates,
            query=query,
            project_key=proj,
            namespace=namespace,
            zone_d_cap=zone_d_cap,
            collect_signals_fn=self.collect_project_signals,
        )

        # Slot 3: Weighted × Time × Relevance paired turns (borrows unused tail budget)
        ranked_budget = cfg.ranked_quota + max(0, cfg.tail_quota - used_tail_tokens)
        scored_episodes, cand_idf = score_candidate_episodes(
            self._fact_slots,
            candidates=candidates,
            facts=facts,
            topic_id=topic_id,
            project_key=proj,
            now=now,
            use_idf=True,
            same_topic_reason="同话题历史",
            allow_same_topic_bypass=True,
        )
        ranked_selected: list[tuple[MemoryEpisode, list[dict[str, str]]]] = []
        recent_episodes: list[RecalledEpisode] = []
        used_ranked_tokens = 0
        seen_token_sets: list[set[str]] = []
        for score, age_h, reason, ep in scored_episodes:
            summary = _query_focused_summary(ep, candidates.query_terms, max_chars=420, idf=cand_idf)
            toks = _jaccard_tokens(summary)
            if toks and any(len(toks & prev) / max(1, len(toks | prev)) > 0.78 for prev in seen_token_sets):
                continue
            same_topic = ep.topic_id == topic_id
            added_to_hot = False
            if same_topic:
                # Only same-topic episodes may enter native user/assistant hot_turns.
                turns, did_fold = self._render_episode_turns(
                    ep, fold=True, threshold_tokens=cfg.payload_fold_tokens,
                )
                if turns:
                    cost = sum(estimate_text_tokens(t["content"]) + 10 for t in turns)
                    if used_ranked_tokens + cost <= ranked_budget:
                        ranked_selected.append((ep, turns))
                        used_ranked_tokens += cost
                        added_to_hot = True
                        if did_fold:
                            folded_ids.append(ep.episode_id)
            if added_to_hot or len(recent_episodes) < 4:
                seen_token_sets.append(toks)
            if len(recent_episodes) < 4:
                recent_episodes.append(RecalledEpisode(
                    episode_id=ep.episode_id,
                    session_id=ep.session_id,
                    topic_id=ep.topic_id,
                    title=_one_line(ep.user_text, 36) or "历史记录",
                    summary=summary,
                    artifact_paths=list(ep.artifact_paths),
                    created_at=ep.created_at,
                    score=round(score, 4),
                    age_hours=round(age_h, 2),
                    reason=reason,
                ))

        recent_ep_ids = {item.episode_id for item in recent_episodes}
        selected_ep_ids = tail_ep_ids | {ep.episode_id for ep, _ in ranked_selected}
        omitted_exclude_ids = selected_ep_ids | recent_ep_ids
        if recent_episodes:
            self._store.touch_episodes([item.episode_id for item in recent_episodes], namespace=namespace)

        # Chronological merge of Slot 3 + Slot 2 to preserve causal order
        merged = sorted(
            [*ranked_selected, *tail_selected],
            key=lambda pair: (pair[0].created_at, pair[0].sequence, pair[0].episode_id),
        )
        hot_turns: list[dict[str, str]] = [turn for _, turns in merged for turn in turns]
        if not topic_episodes and not working_state.goal_after_seq and not excluded_state and recent_turns_fallback:
            hot_turns = [
                {"role": str(t.get("role", "user")), "content": str(t.get("content", "")).strip()}
                for t in recent_turns_fallback if str(t.get("content", "")).strip()
            ]

        # Compact omitted-history directory stub (<= max_items, <= max_tokens)
        omitted_pool: dict[str, MemoryEpisode] = {}
        for ep in [*topic_episodes, *candidates.recent_hits]:
            if ep.project_key != proj or ep.episode_id in omitted_exclude_ids or ep.episode_id in excluded_state:
                continue
            omitted_pool.setdefault(ep.episode_id, ep)
        omitted_ranked: list[tuple[float, float, str, MemoryEpisode]] = []
        for ep in omitted_pool.values():
            age_h = _age_hours(ep.created_at, now)
            recency = max(0.15, math.exp(-age_h / max(24.0, float(ep.stability_hours))))
            affinity = 1.35 if ep.topic_id == topic_id else 1.0
            score = affinity * max(0.5, float(ep.importance)) * recency
            reason = "同话题未载入" if ep.topic_id == topic_id else "同项目未载入"
            omitted_ranked.append((score, age_h, reason, ep))
        omitted_ranked.sort(key=lambda item: item[0], reverse=True)

        omitted_index: list[OmittedIndexItem] = []
        used_omitted_tokens = 0
        for _, age_h, reason, ep in omitted_ranked:
            if len(omitted_index) >= cfg.omitted_index_max_items:
                break
            label = _one_line(ep.user_text or ep.summary, 24) or "历史对话"
            arts = list(dict.fromkeys(p for p in ep.artifact_paths if p))[:3]
            stub = f"- mem://ep/{ep.episode_id} | {age_h:.0f}h | {label}" + (f" | {'、'.join(arts)}" if arts else "")
            cost = estimate_text_tokens(stub) + 4
            if omitted_index and used_omitted_tokens + cost > cfg.omitted_index_max_tokens:
                break
            if not omitted_index and cost > cfg.omitted_index_max_tokens:
                break
            used_omitted_tokens += cost
            omitted_index.append(OmittedIndexItem(
                episode_id=ep.episode_id,
                age_hours=round(age_h, 2),
                label=label,
                artifact_paths=arts,
                reason=reason,
            ))

        zone_b_tokens = estimate_text_tokens(str(working_state.to_dict()))
        zone_a_tokens = 950
        budget = ContextTokenBudget(
            total_limit=cfg.base_budget,
            zone_a_tokens=zone_a_tokens,
            zone_b_tokens=zone_b_tokens,
            zone_c_tokens=used_ranked_tokens,
            zone_d_tokens=facts.used_d_tokens,
            zone_e_tokens=used_tail_tokens,
            used_total=zone_a_tokens + zone_b_tokens + used_ranked_tokens + facts.used_d_tokens + used_tail_tokens,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        funnel = {
            "fts_hits": len(candidates.fts_rank),
            "recent_hits": len(candidates.recent_hits),
            "semantic_hits": len(candidates.semantic_hits),
            "graph_added": len(candidates.graph_added_ids),
            "candidate_pool": len(candidates.all_candidates),
            "scored_pass": len(scored_episodes),
            "selected_episodes": len(recent_episodes),
            "active_facts_selected": len(facts.active_facts),
            "hub_edges_dampened": candidates.ppr_stats.get("hub_edges_dampened", 0),
            "tail_turns": len(tail_selected),
            "ranked_turns": len(ranked_selected),
            "folded_count": len(dict.fromkeys(folded_ids)),
            "omitted_index_count": len(omitted_index),
        }
        return MemoryContextBundle(
            topic_id=topic_id,
            project_key=proj,
            working_state=working_state,
            recent_episodes=recent_episodes,
            active_facts=facts.active_facts,
            historical_facts=facts.historical_facts,
            hot_turns=hot_turns,
            budget=budget,
            assembly_ms=elapsed_ms,
            funnel=funnel,
            omitted_index=omitted_index,
            folded_episode_ids=list(dict.fromkeys(folded_ids)),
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
        skip_milestone_compaction: bool = False,
    ) -> MemoryEpisode:
        """Async slow path: persist immutable episode, extract bi-temporal facts, and compact overflow."""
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
        embed_blob = self._embed(f"{user_text}\n{summary}")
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
        entities = _extract_entities(combined)
        for ent in entities:
            ent_id = f"ent:{ent.casefold()}"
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
                embedding=self._embed(ent),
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

        if not skip_milestone_compaction:
            self.compact_topic_if_needed(topic_id, namespace=namespace)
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

    def compact_topic_if_needed(self, topic_id: str, *, namespace: str = "global") -> bool:
        """Pointer-preserving compaction: distill earliest overflowing episodes into WorkingStateCard."""
        state = self._store.get_topic_state(topic_id, namespace=namespace)
        if state is None:
            return False
        episodes = self._store.list_topic_episodes(
            topic_id, after_seq=state.last_compacted_seq, limit=100, namespace=namespace,
        )
        if len(episodes) < 2:
            return False

        total_tokens = sum(
            estimate_text_tokens(ep.user_text) + estimate_text_tokens(ep.assistant_text) + 24
            for ep in episodes
        )
        if total_tokens <= self._zone_e_budget:
            return False

        # Keep the newest turns within 70% of Zone E budget and compact the overflow prefix.
        keep_budget = int(self._zone_e_budget * 0.7)
        kept_tokens = 0
        split_idx = len(episodes)
        for idx in range(len(episodes) - 1, -1, -1):
            ep_tok = estimate_text_tokens(episodes[idx].user_text) + estimate_text_tokens(episodes[idx].assistant_text) + 24
            if split_idx < len(episodes) and kept_tokens + ep_tok > keep_budget:
                break
            kept_tokens += ep_tok
            split_idx = idx

        overflow = episodes[:split_idx]
        if not overflow:
            return False

        ep_ids: list[str] = []
        snippets: list[str] = []
        for ep in overflow:
            if ep.episode_id in state.excluded_episode_ids or ep.project_key != state.project_key:
                continue
            ep_ids.append(ep.episode_id)
            clauses = _assertions(ep.user_text)
            for clause in clauses:
                for c in _extract_constraints(clause):
                    if c not in state.constraints:
                        state.constraints.append(c)
            for d in _decisions(clauses):
                if not any(item.get("text") == d for item in state.decisions):
                    state.decisions.append({"text": d, "episode_id": ep.episode_id})
            for path in ep.artifact_paths:
                if path not in state.key_artifacts:
                    state.key_artifacts.append(path)
            for sym in _extract_entities(ep.user_text):
                if ("/" in sym or "." in sym) and sym not in state.key_artifacts and len(state.key_artifacts) < 24:
                    state.key_artifacts.append(sym)
            snippets.append(f"{_one_line(ep.user_text, 40)} [mem://ep/{ep.episode_id}]")

        state.compacted_milestones.append({
            "summary": "；".join(snippets[:6]),
            "episode_ids": ep_ids,
        })
        state.compacted_milestones = state.compacted_milestones[-12:]
        state.last_compacted_seq = overflow[-1].sequence
        self._store.save_topic_state(state, namespace=namespace)
        self._store.mark_compacted_seq(topic_id, state.last_compacted_seq, namespace=namespace)
        return True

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
                state.compacted_milestones = [
                    m for m in state.compacted_milestones if clean_id not in m.get("episode_ids", ())
                ]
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
        """Search project episodes in memory.db by FTS5 and full-text lexical overlap."""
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
        return self._semantic is not None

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
        """L3 offline sleep consolidation: reinforce frequently recalled episodes & count superseded facts."""
        now = _parse_iso(now_iso) or datetime.now(timezone.utc)
        recent = self._store.list_recent_episodes(max_age_hours=720.0, limit=200, namespace=namespace)
        reinforced_eps = [ep.episode_id for ep in recent if ep.access_count >= 2]
        if reinforced_eps:
            self._store.touch_episodes(reinforced_eps, boost_stability=True, namespace=namespace)
        nodes = self._store.list_nodes(limit=200, namespace=namespace)
        reinforced_nodes = [n.node_id for n in nodes if n.access_count >= 2]
        if reinforced_nodes:
            self._store.touch_nodes(reinforced_nodes, boost_stability=True, namespace=namespace)
        all_edges = self._store.list_edges(include_historical=True, limit=400, namespace=namespace)
        superseded_count = sum(1 for e in all_edges if e.valid_until is not None)
        archived_count = sum(1 for ep in recent if _age_hours(ep.created_at, now) > 720.0 and ep.stability_hours <= 72.0)
        return {
            "reinforced_episodes": len(reinforced_eps),
            "reinforced_nodes": len(reinforced_nodes),
            "superseded_facts": superseded_count,
            "archived_episodes": archived_count,
        }
