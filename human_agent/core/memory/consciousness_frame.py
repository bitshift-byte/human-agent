"""V3.0 「1 + 1 + 1」 Consciousness Frame assembler (~1.5K-2.5K constant tokens, zero session wall)."""

from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from human_agent.contracts import (
    ActiveInvariantItem,
    AssociativeNodeItem,
    BiTemporalEdge,
    ConsciousnessFrame,
    ConsciousnessFrameBudget,
    ConsciousnessFramePolicy,
    ContextTokenBudget,
    EchoicBuffer,
    MemoryContextBundle,
    MemoryEpisode,
    RecalledEpisode,
    UnifiedMemoryEdge,
    UnifiedMemoryNode,
    estimate_text_tokens,
)
from human_agent.ports import MemoryEngineStore

from .fact_slots import FactSlotRegistry
from .recall_pipeline import (
    age_hours,
    collect_recall_candidates,
    has_decision_cue,
    jaccard_tokens,
    load_or_init_working_state,
    one_line,
    parse_iso,
    query_focused_summary,
    select_facts_and_prune_state,
)


def _fold_echoic_text(
    text: str,
    episode_id: str,
    artifact_paths: list[str] | None,
    *,
    threshold_tokens: int,
) -> tuple[str, bool]:
    raw = (text or "").strip()
    tok = estimate_text_tokens(raw)
    if tok <= max(80, threshold_tokens):
        return raw, False
    head = raw[:140].rstrip()
    tail = raw[-100:].lstrip()
    omitted = max(1, tok - estimate_text_tokens(head) - estimate_text_tokens(tail))
    paths = [p for p in (artifact_paths or []) if p][:4]
    paths_note = f"；产物：{'、'.join(paths)}" if paths else ""
    ptr_note = f'；如需原文调用 memory_fetch("mem://ep/{episode_id}")' if episode_id else ""
    return f"{head}\n... [已折叠约 {omitted} tok{paths_note}{ptr_note}] ...\n{tail}", True


def _run_unified_ppr(
    edges: list[UnifiedMemoryEdge],
    seeds: dict[str, float],
    *,
    alpha: float = 0.5,
    iterations: int = 10,
    hub_threshold: int = 5,
    stats: dict[str, int] | None = None,
) -> tuple[dict[str, float], dict[str, set[str]]]:
    """Hub-dampened Personalized PageRank over the 4 unified synapse kinds."""
    if not seeds or not edges:
        return dict(seeds), {}

    degrees: dict[str, int] = defaultdict(int)
    for edge in edges:
        if edge.valid_until is not None or edge.status == "expired":
            continue
        degrees[edge.src_id] += 1
        degrees[edge.dst_id] += 1

    dampened = 0
    adj: dict[str, list[tuple[str, float, str]]] = defaultdict(list)
    nodes: set[str] = set(seeds.keys())
    for edge in edges:
        if edge.valid_until is not None or edge.status == "expired":
            continue
        # SUPERSEDES edges point from new fact -> old fact; never diffuse back into expired facts.
        if edge.edge_kind == "SUPERSEDES":
            continue
        w = max(0.1, float(edge.weight) * float(edge.confidence))
        if edge.edge_kind == "SOLVED_BY":
            w *= 1.25
        elif edge.edge_kind == "CO_ACTIVATED":
            w *= 1.15
        max_deg = max(degrees.get(edge.src_id, 0), degrees.get(edge.dst_id, 0))
        if max_deg > hub_threshold:
            w = max(0.05, w / math.sqrt(max_deg / float(hub_threshold)))
            dampened += 1
        adj[edge.src_id].append((edge.dst_id, w, edge.edge_kind))
        adj[edge.dst_id].append((edge.src_id, w * 0.72, edge.edge_kind))
        nodes.add(edge.src_id)
        nodes.add(edge.dst_id)

    if stats is not None:
        stats["unified_hub_dampened"] = stats.get("unified_hub_dampened", 0) + dampened

    total_seed = sum(max(0.0, v) for v in seeds.values())
    if total_seed <= 0.0:
        return {}, {}
    personal = {nid: max(0.0, v) / total_seed for nid, v in seeds.items()}
    rank = dict(personal)
    via_kinds: dict[str, set[str]] = defaultdict(set)

    for _ in range(iterations):
        nxt: dict[str, float] = {nid: (1.0 - alpha) * personal.get(nid, 0.0) for nid in nodes}
        for src, score in rank.items():
            if score <= 1e-6:
                continue
            neighbors = adj.get(src)
            if not neighbors:
                nxt[src] += alpha * score
                continue
            out_w = sum(w for _, w, _ in neighbors)
            if out_w <= 0.0:
                continue
            for dst, w, kind in neighbors:
                nxt[dst] += alpha * score * (w / out_w)
                via_kinds[dst].add(kind)
        rank = nxt
    scale = min(1.0, total_seed)
    return {nid: val * scale for nid, val in rank.items()}, via_kinds


def _ebbinghaus_stability(node: UnifiedMemoryNode, now: datetime) -> float:
    # Anchor decay to content timestamp rather than last_accessed_at so touching an
    # arbitrary node on turn N does not turn it into a permanent recency magnet.
    age_h = age_hours(node.updated_at or node.created_at, now)
    base_stability = max(24.0, float(node.stability_hours))
    if node.node_kind in ("fact", "habit", "actor"):
        base_stability = max(base_stability, 720.0)
        return 0.72 + 0.28 * math.exp(-age_h / base_stability)
    return 0.55 + 0.45 * math.exp(-age_h / base_stability)


def assemble_consciousness_frame(
    store: MemoryEngineStore,
    fact_slots: FactSlotRegistry,
    *,
    topic_id: str,
    project_key: str,
    query: str,
    policy: ConsciousnessFramePolicy,
    recent_turns_fallback: list[dict[str, str]] | None = None,
    now_iso: str | None = None,
    namespace: str = "global",
    persist_new_topic: bool = False,
    similarity_fn: Callable[[str, dict[Any, bytes]], dict[Any, float]],
    semantic_hits_fn: Callable[[str, str, str, set[str]], dict[str, float]],
    graph_recall_fn: Callable[..., dict[str, float]],
    collect_signals_fn: Callable[..., tuple[list[str], list[str]]],
    embedding_status: dict[str, Any] | None = None,
) -> MemoryContextBundle:
    """Assemble the constant ~1.5K-2.5K token 「1+1+1」 Consciousness Frame fresh on every turn."""
    started = time.perf_counter()
    now = parse_iso(now_iso) or datetime.now(timezone.utc)
    working_state = load_or_init_working_state(
        store,
        topic_id=topic_id,
        project_key=project_key,
        query=query,
        namespace=namespace,
        persist_new_topic=persist_new_topic,
    )
    excluded_state = set(working_state.excluded_episode_ids)

    # =========================================================================
    # Layer 1: Echoic Buffer (~400 tok) — strictly last 1-2 turns + active goal
    # =========================================================================
    topic_episodes = [
        ep
        for ep in store.list_topic_episodes(topic_id, after_seq=working_state.goal_after_seq, limit=12, namespace=namespace)
        if ep.project_key == project_key and ep.episode_id not in excluded_state
    ]
    echoic_turns: list[dict[str, str]] = []
    echoic_ep_ids: set[str] = set()
    folded_ids: list[str] = []
    echoic_tokens = 0
    max_exchanges = max(1, min(2, policy.echoic_max_turns))

    selected_eps = topic_episodes[-max_exchanges:]
    if selected_eps:
        for ep in selected_eps:
            ep_turns: list[dict[str, str]] = []
            if ep.user_text.strip():
                u_txt, u_fold = _fold_echoic_text(
                    ep.user_text, ep.episode_id, ep.artifact_paths, threshold_tokens=policy.payload_fold_tokens,
                )
                ep_turns.append({"role": "user", "content": u_txt})
                if u_fold:
                    folded_ids.append(ep.episode_id)
            if ep.assistant_text.strip():
                a_txt, a_fold = _fold_echoic_text(
                    ep.assistant_text, ep.episode_id, ep.artifact_paths, threshold_tokens=policy.payload_fold_tokens,
                )
                ep_turns.append({"role": "assistant", "content": a_txt})
                if a_fold:
                    folded_ids.append(ep.episode_id)
            cost = sum(estimate_text_tokens(t["content"]) + 8 for t in ep_turns)
            if echoic_turns and echoic_tokens + cost > policy.echoic_cap_tokens:
                # Keep at least the very latest exchange verbatim; drop older if over cap.
                echoic_turns = ep_turns
                echoic_ep_ids = {ep.episode_id}
                echoic_tokens = cost
            else:
                echoic_turns.extend(ep_turns)
                echoic_ep_ids.add(ep.episode_id)
                echoic_tokens += cost
    elif not working_state.goal_after_seq and not excluded_state and recent_turns_fallback:
        fallback_slice = [
            {"role": str(t.get("role", "user")), "content": str(t.get("content", "")).strip()}
            for t in recent_turns_fallback[-(max_exchanges * 2):]
            if str(t.get("content", "")).strip()
        ]
        for t in fallback_slice:
            txt, _ = _fold_echoic_text(t["content"], "", None, threshold_tokens=policy.payload_fold_tokens)
            cost = estimate_text_tokens(txt) + 8
            if echoic_turns and echoic_tokens + cost > policy.echoic_cap_tokens:
                continue
            echoic_turns.append({"role": t["role"], "content": txt})
            echoic_tokens += cost

    goal_text = working_state.goal or one_line(query, 120)
    echoic_tokens += estimate_text_tokens(goal_text) + 12
    echoic = EchoicBuffer(
        recent_turns=echoic_turns,
        current_goal=goal_text,
        topic_title=working_state.title,
        tokens=echoic_tokens,
        folded_episode_ids=list(dict.fromkeys(folded_ids)),
    )

    # Anchor query combines current input + last 1 echoic turn for omitted-subject coreference
    last_user_echo = next((t["content"] for t in reversed(echoic_turns) if t["role"] == "user"), "")
    anchor_query = f"{query} {last_user_echo[:140]}".strip() if (last_user_echo and len(query.strip()) <= 28) else query

    # =========================================================================
    # Layer 2: Associative Frame (~1,200 tok) — System 1 (Emb + FTS5 + PPR)
    #          across ALL 4 node kinds (Episode / Fact / Habit / Actor) with NO session wall
    # =========================================================================
    excluded_episodes = excluded_state | echoic_ep_ids
    candidates = collect_recall_candidates(
        store,
        query=anchor_query,
        project_key=project_key,
        namespace=namespace,
        excluded_ids=excluded_episodes,
        similarity_fn=similarity_fn,
        semantic_hits_fn=semantic_hits_fn,
        graph_recall_fn=graph_recall_fn,
    )

    # Layer 3 pre-resolution: determine active bi-temporal facts first so superseded choices
    # never leak into Layer 2 associative recall unless the user explicitly asks about history.
    facts = select_facts_and_prune_state(
        store,
        fact_slots,
        working_state=working_state,
        candidates=candidates,
        query=anchor_query,
        project_key=project_key,
        namespace=namespace,
        zone_d_cap=policy.invariants_cap_tokens,
        collect_signals_fn=collect_signals_fn,
    )

    superseded_ep_ids: set[str] = set()
    if not facts.history_requested and facts.current_choices:
        for eid, ep in candidates.all_candidates.items():
            slots = fact_slots.related_relations(ep.user_text) & set(facts.current_choices)
            if any(
                facts.current_choices[slot].source_episode_id != eid
                and has_decision_cue(ep.user_text)
                for slot in slots
            ):
                superseded_ep_ids.add(eid)

    # Unified Graph System 1 Seed Retrieval: FTS5 + Bilingual Semantic Embedding + 2-hop PPR
    fts_nodes = store.search_unified_nodes_fts(
        anchor_query, project_key=project_key, limit=24, namespace=namespace,
    )
    all_unified_nodes = store.list_unified_nodes(
        project_key=project_key, include_expired=False, limit=1200, namespace=namespace,
    )
    node_map: dict[str, UnifiedMemoryNode] = {n.node_id: n for n in all_unified_nodes}
    for n in fts_nodes:
        node_map.setdefault(n.node_id, n)

    node_blobs = store.list_unified_node_embeddings(project_key=project_key, limit=1200, namespace=namespace)
    vec_scores = similarity_fn(anchor_query, node_blobs) if node_blobs else {}

    # Hydrate top semantic-vector hits into node_map even if the graph grows beyond 1200 nodes.
    for nid, _ in sorted(vec_scores.items(), key=lambda pair: pair[1], reverse=True)[:32]:
        if nid not in node_map:
            fetched_vec_node = store.get_unified_node(nid, namespace=namespace)
            if fetched_vec_node is not None and fetched_vec_node.status != "expired" and fetched_vec_node.valid_until is None:
                node_map[nid] = fetched_vec_node

    # Ensure every episode discovered by 2-hop graph/semantic recall is present in node_map (even beyond 260-node cutoff)
    for eid, ep in candidates.all_candidates.items():
        if eid in excluded_episodes or eid in superseded_ep_ids:
            continue
        nid = f"ep:{eid}"
        if nid not in node_map:
            fetched_ep_node = store.get_unified_node(nid, namespace=namespace)
            if fetched_ep_node is not None and fetched_ep_node.status != "expired" and fetched_ep_node.valid_until is None:
                node_map[nid] = fetched_ep_node
            else:
                node_map[nid] = UnifiedMemoryNode(
                    node_id=nid,
                    node_kind="episode",
                    project_key=ep.project_key,
                    title=one_line(ep.user_text, 40) or "历史经历",
                    summary=one_line(ep.summary or ep.user_text, 80),
                    pointer_uri=f"mem://ep/{eid}",
                    status="active",
                    credit_weight=round(max(0.45, min(1.0, float(ep.importance))), 4),
                    stability_hours=ep.stability_hours,
                    access_count=ep.access_count,
                    last_accessed_at=ep.last_accessed_at,
                    valid_from=ep.created_at,
                    created_at=ep.created_at,
                    updated_at=ep.created_at,
                    metadata={"artifact_paths": list(ep.artifact_paths), "session_id": ep.session_id, "topic_id": ep.topic_id},
                    namespace=ep.namespace,
                )

    # Batch-verify episode authorization against source topics (project, namespace,
    # excluded_episode_ids, goal_after_seq, hidden sessions, missing source topic).
    ep_node_ids_in_map = [
        nid.removeprefix("ep:")
        for nid, n in node_map.items()
        if n.node_kind == "episode" and nid.removeprefix("ep:") not in (excluded_episodes | superseded_ep_ids)
    ]
    authorized_episodes: dict[str, MemoryEpisode] = dict(candidates.all_candidates)
    missing_auth_ids = [eid for eid in ep_node_ids_in_map if eid not in authorized_episodes]
    if missing_auth_ids:
        authorized_episodes.update(
            store.get_recall_episodes(missing_auth_ids, project_key=project_key, namespace=namespace)
        )
    for nid in list(node_map.keys()):
        if node_map[nid].node_kind == "episode":
            eid = nid.removeprefix("ep:")
            if eid in excluded_episodes or eid in superseded_ep_ids or eid not in authorized_episodes:
                node_map.pop(nid, None)

    query_terms = jaccard_tokens(anchor_query)
    seeds: dict[str, float] = {}
    fts_rank_map: dict[str, int] = {}
    for idx, n in enumerate(fts_nodes):
        if n.node_id not in node_map:
            continue
        fts_rank_map[n.node_id] = idx + 1
        seeds[n.node_id] = seeds.get(n.node_id, 0.0) + 1.0 / (5.0 + idx)

    is_semantic_backend = bool((embedding_status or {}).get("is_semantic"))
    # High-dimensional neural embeddings have a non-zero anisotropic cosine floor (~0.36-0.44)
    # even for unrelated sentences. Calibrate relative to the pool median so noise drops to 0.
    sem_floor = 0.0
    if is_semantic_backend:
        raw_pool = sorted(
            float(s)
            for s in (*vec_scores.values(), *candidates.ep_vec_scores.values())
            if math.isfinite(float(s)) and float(s) > 0.0
        )
        if len(raw_pool) >= 4:
            med_sim = raw_pool[len(raw_pool) // 2]
            sem_floor = min(0.58, max(0.36, med_sim))
        else:
            sem_floor = 0.38

    def _calibrate_sem(raw_sim: float) -> float:
        if not is_semantic_backend:
            return max(0.0, float(raw_sim))
        if raw_sim <= sem_floor:
            return 0.0
        return min(1.0, (float(raw_sim) - sem_floor) / max(0.15, 1.0 - sem_floor))

    cal_seed_threshold = 0.14 if is_semantic_backend else 0.38
    ranked_vec = sorted(
        (
            (nid, _calibrate_sem(float(sim)))
            for nid, sim in vec_scores.items()
            if nid in node_map and _calibrate_sem(float(sim)) >= cal_seed_threshold
        ),
        key=lambda pair: pair[1],
        reverse=True,
    )
    for nid, cal in (ranked_vec[:12] if is_semantic_backend else ranked_vec):
        boost = cal * 1.45 if is_semantic_backend else cal * 1.15
        seeds[nid] = seeds.get(nid, 0.0) + max(0.05, boost)

    # Also bridge episode recall candidates (cross-session/cross-day & 2-hop PPR hits) directly into unified seeds
    for eid, rank in candidates.fts_rank.items():
        nid = f"ep:{eid}"
        if nid in node_map and eid not in (excluded_episodes | superseded_ep_ids):
            seeds[nid] = seeds.get(nid, 0.0) + 0.9 / (6.0 + rank)
    ranked_ep_vec = sorted(
        (
            (eid, _calibrate_sem(float(sim)))
            for eid, sim in candidates.ep_vec_scores.items()
            if f"ep:{eid}" in node_map
            and eid not in (excluded_episodes | superseded_ep_ids)
            and _calibrate_sem(float(sim)) >= cal_seed_threshold
        ),
        key=lambda pair: pair[1],
        reverse=True,
    )
    for eid, cal in (ranked_ep_vec[:10] if is_semantic_backend else ranked_ep_vec):
        nid = f"ep:{eid}"
        boost = cal * 1.35 if is_semantic_backend else cal
        seeds[nid] = seeds.get(nid, 0.0) + max(0.05, boost)
    for eid, sim in candidates.semantic_hits.items():
        nid = f"ep:{eid}"
        if nid in node_map and eid not in (excluded_episodes | superseded_ep_ids):
            seeds[nid] = seeds.get(nid, 0.0) + float(sim) * 1.3
    for node_id_key, ppr_val in candidates.ppr_scores.items():
        if node_id_key in node_map and ppr_val > 0.01:
            if node_id_key.startswith("ep:") and node_id_key.removeprefix("ep:") in (excluded_episodes | superseded_ep_ids):
                continue
            seeds[node_id_key] = seeds.get(node_id_key, 0.0) + float(ppr_val) * 2.4

    # Exact cue / actor capability / shared-file match boosts
    q_low = anchor_query.casefold()
    for nid, node in node_map.items():
        if node.node_kind == "episode" and nid.removeprefix("ep:") in excluded_episodes:
            continue
        cues = node.metadata.get("trigger_cues") or []
        caps = node.metadata.get("capabilities") or []
        shared_files = node.metadata.get("shared_files") or []
        cue_hit = any(isinstance(c, str) and len(c.strip()) >= 2 and c.strip().casefold() in q_low for c in (*cues, *caps, *shared_files))
        title_hit = bool(node.title and len(node.title.strip()) >= 2 and node.title.strip().casefold() in q_low)
        if cue_hit or title_hit:
            seeds[nid] = seeds.get(nid, 0.0) + (0.85 if cue_hit else 0.65)

    # Top seed frontier -> 2-hop unified graph expansion -> HippoRAG 2 PPR
    top_seed_ids = sorted(seeds, key=seeds.get, reverse=True)[:10]
    frontier = list(top_seed_ids)
    visited: set[str] = set()
    unified_edge_map: dict[str, UnifiedMemoryEdge] = {}
    for _ in range(2):
        if not frontier:
            break
        visited.update(frontier)
        adj_edges = store.list_adjacent_unified_edges(
            frontier, project_key=project_key, per_direction=10, namespace=namespace,
        )
        next_frontier: list[str] = []
        for edge in adj_edges:
            unified_edge_map[edge.edge_id] = edge
            for end_id in (edge.src_id, edge.dst_id):
                if end_id not in visited:
                    next_frontier.append(end_id)
                if end_id not in node_map:
                    fetched = store.get_unified_node(end_id, namespace=namespace)
                    if fetched is not None and fetched.status != "expired" and fetched.valid_until is None:
                        if fetched.node_kind == "episode":
                            ep_end_id = end_id.removeprefix("ep:")
                            if ep_end_id in (excluded_episodes | superseded_ep_ids):
                                continue
                            if ep_end_id not in authorized_episodes:
                                authorized_episodes.update(
                                    store.get_recall_episodes([ep_end_id], project_key=project_key, namespace=namespace)
                                )
                            if ep_end_id not in authorized_episodes:
                                continue
                        node_map[end_id] = fetched
        frontier = list(dict.fromkeys(next_frontier))[:10]

    ppr_stats = dict(candidates.ppr_stats)
    ppr_scores, via_kinds_map = _run_unified_ppr(
        list(unified_edge_map.values()), seeds, stats=ppr_stats,
    )
    for nid, legacy_ppr in candidates.ppr_scores.items():
        if legacy_ppr > 0.0:
            ppr_scores[nid] = max(ppr_scores.get(nid, 0.0), min(1.0, float(legacy_ppr) * 3.0))
            if nid in node_map:
                via_kinds_map.setdefault(nid, set()).add("RELATES_TO")

    # Unified Activation Formula: relevance(semantic + fts + ppr) * Ebbinghaus(t, S) * credit_weight
    scored_nodes: list[tuple[float, AssociativeNodeItem]] = []
    for nid, node in node_map.items():
        if node.status == "expired" or node.valid_until is not None:
            continue
        if node.node_kind == "episode":
            ep_id = nid.removeprefix("ep:")
            if ep_id in excluded_episodes or ep_id in superseded_ep_ids:
                continue
            ep_obj = authorized_episodes.get(ep_id)
            if ep_obj is None or ep_obj.project_key != project_key:
                continue
            if ep_obj.topic_id == topic_id and ep_obj.sequence <= working_state.goal_after_seq and working_state.goal_after_seq:
                continue
            if not facts.history_requested and facts.current_choices:
                ep_slots = fact_slots.related_relations(ep_obj.user_text) & set(facts.current_choices)
                if any(
                    facts.current_choices[slot].source_episode_id != ep_id
                    and has_decision_cue(ep_obj.user_text)
                    for slot in ep_slots
                ):
                    continue
            artifacts = list(ep_obj.artifact_paths)
            age_h = age_hours(ep_obj.created_at, now)
            base_summary = one_line(node.summary, 80) if node.summary else ""
            if query_terms and not (query_terms & jaccard_tokens(base_summary)):
                summary_text = one_line(query_focused_summary(ep_obj, query_terms, max_chars=180), 180)
            else:
                summary_text = base_summary or one_line(query_focused_summary(ep_obj, query_terms, max_chars=120), 120)
        else:
            if not facts.history_requested and facts.current_choices and node.metadata.get("entity"):
                if fact_slots.conflicts_with_choice(f"{node.title} {node.summary}", facts.current_choices):
                    continue
            artifacts = list(node.metadata.get("artifact_paths") or node.metadata.get("shared_files") or [])
            age_h = age_hours(node.updated_at or node.created_at, now)
            summary_text = one_line(node.summary, 80)

        sem = float(vec_scores.get(nid, 0.0))
        if node.node_kind == "episode":
            ep_id = nid.removeprefix("ep:")
            sem = max(sem, float(candidates.ep_vec_scores.get(ep_id, 0.0)), float(candidates.semantic_hits.get(ep_id, 0.0)))
        cal_sem = _calibrate_sem(sem)
        fts_boost = (1.0 / (4.0 + fts_rank_map[nid])) * 2.2 if nid in fts_rank_map else 0.0
        ppr_val = float(ppr_scores.get(nid, 0.0))
        seed_val = float(seeds.get(nid, 0.0))
        lex_overlap = 0.0
        if query_terms:
            doc_tokens = jaccard_tokens(f"{node.title} {summary_text} {' '.join(artifacts)}")
            if doc_tokens:
                lex_overlap = len(query_terms & doc_tokens) / max(1, len(query_terms))

        relevance = max(cal_sem, lex_overlap * 0.85) * 0.55 + fts_boost * 0.30 + ppr_val * 0.90 + min(0.5, seed_val * 0.25)
        if relevance < 0.14:
            continue

        ebbinghaus = _ebbinghaus_stability(node, now)
        credit = max(0.15, min(1.0, float(node.credit_weight)))
        if node.status == "trial":
            credit *= 0.88
        final_score = relevance * ebbinghaus * credit

        via = sorted(via_kinds_map.get(nid, set()))
        if via:
            reason = f"图谱联想({'/'.join(via[:2])})"
        elif sem >= 0.35:
            reason = "语义联想"
        elif nid in fts_rank_map:
            reason = "关键词命中"
        else:
            reason = "跨会话关联"

        actor_meta: dict[str, Any] = {}
        if node.node_kind == "actor":
            actor_meta = {
                "actor_role": node.metadata.get("actor_role", "organ"),
                "peer_id": node.metadata.get("peer_id", ""),
                "capabilities": list(node.metadata.get("capabilities") or []),
                "shared_files": list(node.metadata.get("shared_files") or []),
                "verified_count": int(node.metadata.get("verified_count", 0) or 0),
            }

        scored_nodes.append((
            final_score,
            AssociativeNodeItem(
                node_id=nid,
                node_kind=node.node_kind,
                title=node.title,
                summary=summary_text,
                pointer_uri=node.pointer_uri,
                score=round(final_score, 4),
                semantic_score=round(sem, 4),
                ppr_score=round(ppr_val, 4),
                ebbinghaus_stability=round(ebbinghaus, 4),
                credit_weight=round(credit, 4),
                age_hours=round(age_h, 2),
                via_edge_kinds=via,
                reason=reason,
                artifact_paths=artifacts[:4],
                actor_meta=actor_meta,
            ),
        ))

    scored_nodes.sort(key=lambda item: (-item[0], item[1].node_id))

    # Pack Top 8-10 associative nodes within Layer 2 budget (~1,200 tok) with lightweight MMR dedup
    associative_nodes: list[AssociativeNodeItem] = []
    recalled_episodes: list[RecalledEpisode] = []
    used_assoc_tokens = 0
    seen_token_sets: list[set[str]] = []
    for _, item in scored_nodes:
        if len(associative_nodes) >= policy.associative_top_k:
            break
        toks = jaccard_tokens(f"{item.title} {item.summary}")
        if toks and any(len(toks & prev) / max(1, len(toks | prev)) > 0.80 for prev in seen_token_sets):
            continue
        line_cost = estimate_text_tokens(f"{item.title} {item.summary} {item.pointer_uri}") + 16
        if associative_nodes and used_assoc_tokens + line_cost > policy.associative_cap_tokens:
            continue
        seen_token_sets.append(toks)
        associative_nodes.append(item)
        used_assoc_tokens += line_cost
        if item.node_kind == "episode" and len(recalled_episodes) < 4:
            ep_id = item.node_id.removeprefix("ep:")
            ep_obj = authorized_episodes.get(ep_id)
            if ep_obj is not None:
                recalled_episodes.append(RecalledEpisode(
                    episode_id=ep_obj.episode_id,
                    session_id=ep_obj.session_id,
                    topic_id=ep_obj.topic_id,
                    title=item.title,
                    summary=item.summary,
                    artifact_paths=list(ep_obj.artifact_paths),
                    created_at=ep_obj.created_at,
                    score=item.score,
                    age_hours=item.age_hours,
                    reason=item.reason,
                ))

    if associative_nodes:
        store.touch_unified_nodes([item.node_id for item in associative_nodes], namespace=namespace)
    if recalled_episodes:
        store.touch_episodes([item.episode_id for item in recalled_episodes], namespace=namespace)

    # =========================================================================
    # Layer 3: Active Invariants (~300 tok) — Pinned valid_until IS NULL facts
    #          + active task redlines, never evicted by episode aging
    # =========================================================================
    active_invariants: list[ActiveInvariantItem] = []
    used_inv_tokens = 0
    seen_inv_texts: set[str] = set()

    def _admit_invariant(inv: ActiveInvariantItem) -> bool:
        nonlocal used_inv_tokens
        norm = " ".join(inv.fact_text.split()).strip()
        if not norm or norm.casefold() in seen_inv_texts:
            return False
        cost = estimate_text_tokens(norm) + 8
        if active_invariants and used_inv_tokens + cost > policy.invariants_cap_tokens:
            return False
        seen_inv_texts.add(norm.casefold())
        active_invariants.append(inv)
        used_inv_tokens += cost
        return True

    for edge in facts.active_facts:
        _admit_invariant(ActiveInvariantItem(
            invariant_id=edge.edge_id,
            fact_text=edge.fact_text,
            kind="fact",
            src_id=edge.src_id,
            relation=edge.relation,
            valid_from=edge.valid_from,
            source_episode_id=edge.source_episode_id,
        ))
    for idx, text in enumerate(working_state.constraints):
        _admit_invariant(ActiveInvariantItem(
            invariant_id=f"constraint:{idx}",
            fact_text=text,
            kind="constraint",
        ))
    for idx, dec in enumerate(working_state.decisions):
        d_text = str(dec.get("text", "")).strip()
        if d_text:
            _admit_invariant(ActiveInvariantItem(
                invariant_id=f"decision:{idx}",
                fact_text=d_text,
                kind="decision",
                source_episode_id=str(dec.get("episode_id") or "") or None,
            ))
    for idx, rej in enumerate(working_state.rejected_options):
        _admit_invariant(ActiveInvariantItem(
            invariant_id=f"rejected:{idx}",
            fact_text=f"已否决：{rej}",
            kind="rejected",
        ))

    frame_budget = ConsciousnessFrameBudget(
        target_tokens=policy.target_frame_tokens,
        echoic_tokens=echoic_tokens,
        associative_tokens=used_assoc_tokens,
        invariants_tokens=used_inv_tokens,
        used_total=echoic_tokens + used_assoc_tokens + used_inv_tokens,
        echoic_cap=policy.echoic_cap_tokens,
        associative_cap=policy.associative_cap_tokens,
        invariants_cap=policy.invariants_cap_tokens,
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    pointers_available = bool(
        any(item.pointer_uri.startswith("mem://ep/") for item in associative_nodes)
        or any(inv.source_episode_id for inv in active_invariants)
        or echoic.folded_episode_ids
    )
    funnel = {
        "fts_hits": len(candidates.fts_rank) + len(fts_nodes),
        "recent_hits": len(candidates.recent_hits),
        "vec_hits": len(candidates.vec_rank) + sum(1 for v in vec_scores.values() if _calibrate_sem(float(v)) >= cal_seed_threshold),
        "candidate_pool": len(node_map),
        "scored_pass": len(scored_nodes),
        "selected_episodes": len(recalled_episodes),
        "active_facts_selected": len(facts.active_facts),
        "graph_added": len(candidates.graph_added_ids),
        "unified_seeds": len(seeds),
        "unified_fts_hits": len(fts_nodes),
        "semantic_hits": len(candidates.semantic_hits) + sum(1 for v in vec_scores.values() if _calibrate_sem(float(v)) >= cal_seed_threshold),
        "ppr_edges": len(unified_edge_map),
        "associative_selected": len(associative_nodes),
        "invariants_pinned": len(active_invariants),
        "echoic_turns": len(echoic_turns),
        "hub_edges_dampened": ppr_stats.get("hub_edges_dampened", 0) + ppr_stats.get("unified_hub_dampened", 0),
    }
    frame = ConsciousnessFrame(
        frame_id=f"cf_{uuid4().hex[:10]}",
        topic_id=topic_id,
        project_key=project_key,
        echoic=echoic,
        associative_nodes=associative_nodes,
        active_invariants=active_invariants,
        historical_facts=facts.historical_facts,
        budget=frame_budget,
        assembly_ms=elapsed_ms,
        funnel=funnel,
        pointers_available=pointers_available,
        embedding_status=dict(embedding_status or {}),
    )
    legacy_budget = ContextTokenBudget(
        total_limit=policy.target_frame_tokens,
        zone_a_tokens=0,
        zone_b_tokens=used_inv_tokens,
        zone_c_tokens=used_assoc_tokens,
        zone_d_tokens=facts.used_d_tokens,
        zone_e_tokens=echoic_tokens,
        used_total=frame_budget.used_total,
    )
    return MemoryContextBundle(
        topic_id=topic_id,
        project_key=project_key,
        working_state=working_state,
        recent_episodes=recalled_episodes,
        active_facts=facts.active_facts,
        historical_facts=facts.historical_facts,
        hot_turns=echoic_turns,
        budget=legacy_budget,
        assembly_ms=elapsed_ms,
        funnel=funnel,
        consciousness_frame=frame,
    )
