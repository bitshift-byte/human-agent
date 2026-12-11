"""HCME v2 Core Engine: Hybrid System 1+2 retrieval, HippoRAG 2 PPR, bi-temporal invalidation, and pointer-preserving compaction."""

from __future__ import annotations

import hashlib
import math
import re
import time
from collections import defaultdict
from collections.abc import Collection
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from human_agent.contracts import (
    BiTemporalEdge,
    ContextTokenBudget,
    MemoryContextBundle,
    MemoryEpisode,
    MemoryNode,
    RecalledEpisode,
    WorkingStateCard,
    WorkspaceBrief,
    cjk_fts_tokens,
    conversation_keywords,
    estimate_text_tokens,
    utc_now_iso,
)
from human_agent.ports import EmbeddingProvider, MemoryEngineStore

_CONSTRAINT_RE = re.compile(
    r"(?:必须|不要|不能|禁止|严禁|只用|保持|统一(?:使用|用)|务必|切勿)[^，,；;。！？\n]{2,60}"
)
_DECISION_RE = re.compile(
    r"(?:决定|确定|采用|改用|换成|改为|选择|定下|放弃|不再用|取消)[^，,；;。！？\n]{2,60}"
)
_REJECT_RE = re.compile(
    r"(?:放弃|不用|不再用|排除|否决|去掉)[^，,；;。！？\n]{2,50}"
)
_PATH_OR_SYMBOL_RE = re.compile(
    r"(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,8}|"
    r"\b[A-Za-z0-9_.-]+\.(?:py|ts|tsx|js|jsx|toml|yaml|yml|json|md|sql|rs|go|sh|css|html)\b|"
    r"`([A-Za-z0-9_.:/-]{2,64})`|_[A-Z0-9_]{3,})"
)

# Domain slots for deterministic bi-temporal contradiction detection (Invalidate-Not-Delete)
_TECH_SLOT_PATTERNS: list[tuple[str, str, list[tuple[str, tuple[str, ...]]]]] = [
    ("pref:sandbox", "uses_sandbox", [
        ("native", ("原生", "seatbelt", "native", "去docker", "不用docker", "放弃docker")),
        ("docker", ("docker", "容器")),
        ("microvm", ("microvm", "微沙箱")),
    ]),
    ("pref:database", "uses_database", [
        ("sqlite", ("sqlite", "sqlite3")),
        ("postgres", ("postgres", "postgresql")),
        ("mongodb", ("mongodb", "mongo")),
        ("neo4j", ("neo4j",)),
    ]),
    ("pref:frontend", "uses_frontend", [
        ("react", ("react", "vite")),
        ("vue", ("vue",)),
        ("svelte", ("svelte",)),
    ]),
]


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _age_hours(ts: str | None, now: datetime) -> float:
    dt = _parse_iso(ts)
    if dt is None:
        return 0.0
    return max(0.0, (now - dt).total_seconds() / 3600.0)


def _one_line(text: str, limit: int = 160) -> str:
    return " ".join(text.split())[:limit]


def _extract_entities(text: str) -> list[str]:
    found: list[str] = []
    for match in _PATH_OR_SYMBOL_RE.finditer(text):
        token = (match.group(1) or match.group(0)).strip("`").rstrip("。，,；;：:！!？?\"'”’」】")
        if len(token) >= 2 and token not in found:
            found.append(token)
    for kw in conversation_keywords(text):
        if len(kw) >= 2 and kw not in found:
            found.append(kw)
        if len(found) >= 14:
            break
    return found[:14]


def _jaccard_tokens(text: str) -> set[str]:
    return {t for t in conversation_keywords(text.casefold()) if len(t) >= 2}


class HippocampalMemoryEngine:
    """Four-tier HCME v2 engine (L0 Working Desk, L1 Episodes, L2 Bi-Temporal Graph, L3 Consolidation)."""

    def __init__(
        self,
        store: MemoryEngineStore,
        embedder: EmbeddingProvider | None = None,
        *,
        project_key: str = "default",
        zone_e_budget: int = 6000,
    ) -> None:
        self._store = store
        self._embedder = embedder
        self._project_key = project_key or "default"
        self._zone_e_budget = max(400, zone_e_budget)

    def _embed(self, text: str) -> bytes | None:
        if self._embedder is None or not text.strip():
            return None
        try:
            return self._embedder.embed_one(text[:2000])
        except Exception:
            return None

    def _similarity_map[Key](self, query: str, blobs: dict[Key, bytes]) -> dict[Key, float]:
        if self._embedder is None or not blobs or not query.strip():
            return {}
        try:
            q_blob = self._embedder.embed_one(query[:2000])
            keys = list(blobs.keys())
            scores = self._embedder.similarity_scores(q_blob, [blobs[k] for k in keys])
            return {k: max(0.0, float(s)) for k, s in zip(keys, scores)}
        except Exception:
            return {}

    def _run_ppr(
        self,
        active_edges: list[BiTemporalEdge],
        seed_weights: dict[str, float],
        *,
        alpha: float = 0.5,
        iterations: int = 10,
    ) -> dict[str, float]:
        """HippoRAG 2 Personalized PageRank over active bi-temporal graph edges."""
        if not seed_weights or not active_edges:
            return dict(seed_weights)
        adj: dict[str, list[tuple[str, float]]] = defaultdict(list)
        nodes: set[str] = set(seed_weights.keys())
        for edge in active_edges:
            w = max(0.1, float(edge.weight) * float(edge.confidence))
            adj[edge.src_id].append((edge.dst_id, w))
            adj[edge.dst_id].append((edge.src_id, w * 0.85))
            nodes.add(edge.src_id)
            nodes.add(edge.dst_id)

        total_seed = sum(max(0.0, v) for v in seed_weights.values())
        if total_seed <= 0:
            return {}
        p = {nid: max(0.0, seed_weights.get(nid, 0.0)) / total_seed for nid in nodes}
        r = dict(p)

        out_sum = {nid: sum(w for _, w in nbrs) for nid, nbrs in adj.items()}
        for _ in range(iterations):
            nxt = {nid: alpha * p[nid] for nid in nodes}
            for src, nbrs in adj.items():
                denom = out_sum.get(src, 0.0)
                if denom <= 0:
                    continue
                mass = (1.0 - alpha) * r.get(src, 0.0) / denom
                if mass <= 1e-9:
                    continue
                for dst, w in nbrs:
                    nxt[dst] = nxt.get(dst, 0.0) + mass * w
            r = nxt
        return r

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
    ) -> MemoryContextBundle:
        """Fast-path deterministic context assembler (Zones A-E) targeting < 80ms."""
        started = time.perf_counter()
        proj = project_key or self._project_key
        now = _parse_iso(now_iso) or datetime.now(timezone.utc)

        working_state = self._store.get_topic_state(topic_id, namespace=namespace)
        if working_state is None:
            working_state = WorkingStateCard(
                topic_id=topic_id,
                project_key=proj,
                title=_one_line(query, 36) or "当前任务",
                goal=_one_line(query, 120),
            )
            self._store.save_topic_state(working_state, namespace=namespace)

        # Zone E: Token-budgeted hot turns (replaces fixed 4-turn hard cap)
        zone_e_cap = min(self._zone_e_budget, max(600, int(token_limit * 0.4)))
        topic_episodes = self._store.list_topic_episodes(topic_id, limit=30, namespace=namespace)
        hot_turns: list[dict[str, str]] = []
        used_e_tokens = 0
        displayed_ep_ids: set[str] = set()

        candidate_turns: list[tuple[str | None, dict[str, str]]] = []
        for ep in topic_episodes:
            if ep.user_text.strip():
                candidate_turns.append((ep.episode_id, {"role": "user", "content": ep.user_text}))
            if ep.assistant_text.strip():
                candidate_turns.append((ep.episode_id, {"role": "assistant", "content": ep.assistant_text}))
        if not candidate_turns and recent_turns_fallback:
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

        # System 1: Lexical FTS5 + Recent 72h–96h project candidates + Dense Vector Similarity
        fts_hits = self._store.search_episodes_fts(query, limit=30, namespace=namespace)
        recent_hits = self._store.list_recent_episodes(
            project_key=proj, max_age_hours=96.0, limit=40, namespace=namespace,
        )
        all_candidates: dict[str, MemoryEpisode] = {}
        fts_rank: dict[str, int] = {}
        for idx, ep in enumerate(fts_hits):
            all_candidates[ep.episode_id] = ep
            fts_rank[ep.episode_id] = idx + 1
        for ep in recent_hits:
            all_candidates.setdefault(ep.episode_id, ep)

        ep_blobs = self._store.list_episode_embeddings(list(all_candidates), namespace=namespace)
        ep_vec_scores = self._similarity_map(query, ep_blobs)
        vec_sorted = sorted(ep_vec_scores.items(), key=lambda x: x[1], reverse=True)
        vec_rank = {eid: idx + 1 for idx, (eid, score) in enumerate(vec_sorted) if score > 0.05}

        # System 2: HippoRAG 2 PPR over active bi-temporal edges (valid_until IS NULL)
        active_edges = self._store.list_active_edges(limit=400, namespace=namespace)
        nodes = self._store.list_nodes(project_key=proj, limit=200, namespace=namespace)
        node_blobs = self._store.list_node_embeddings(limit=300, namespace=namespace)
        node_vec_scores = self._similarity_map(query, node_blobs)
        query_terms = _jaccard_tokens(query)

        seed_weights: dict[str, float] = {}
        for eid, rank in fts_rank.items():
            seed_weights[f"ep:{eid}"] = seed_weights.get(f"ep:{eid}", 0.0) + 1.0 / (10.0 + rank)
        for eid, rank in vec_rank.items():
            seed_weights[f"ep:{eid}"] = seed_weights.get(f"ep:{eid}", 0.0) + 1.0 / (10.0 + rank)
        for node in nodes:
            title_hits = len(query_terms & _jaccard_tokens(f"{node.title} {node.summary}"))
            v_score = node_vec_scores.get(node.node_id, 0.0)
            if title_hits > 0 or v_score > 0.25 or node.title.casefold() in query.casefold():
                seed_weights[node.node_id] = max(0.2, title_hits * 0.4 + v_score)

        ppr_scores = self._run_ppr(active_edges, seed_weights)

        # Four-factor scoring for Zone C (72h topic-scoped auto pre-recall)
        excluded = set(working_state.excluded_episode_ids) | displayed_ep_ids
        scored_episodes: list[tuple[float, float, str, MemoryEpisode]] = []
        for eid, ep in all_candidates.items():
            if eid in excluded:
                continue
            # RRF hybrid relevance normalized to ~[0, 1]
            rrf = (1.0 / (20 + fts_rank[eid]) if eid in fts_rank else 0.0) + (
                1.0 / (20 + vec_rank[eid]) if eid in vec_rank else 0.0
            )
            ep_tokens = _jaccard_tokens(f"{ep.summary} {ep.user_text[:200]}")
            lexical_overlap = len(query_terms & ep_tokens) / max(1, len(query_terms))
            rel_hybrid = min(1.0, rrf * 16.0 + lexical_overlap * 0.65 + ep_vec_scores.get(eid, 0.0) * 0.5)
            ppr_val = min(1.0, ppr_scores.get(f"ep:{eid}", 0.0) * 6.0)

            age_h = _age_hours(ep.created_at, now)
            # Ebbinghaus recency curve: 72h default half-life stability, floor 0.15
            stability = max(24.0, float(ep.stability_hours))
            recency = max(0.15, math.exp(-age_h / stability))

            if ep.topic_id == topic_id:
                affinity = 1.35
                reason = "同话题历史背景"
            elif ep.project_key == proj:
                affinity = 1.20
                reason = "同项目近期对话" if age_h <= 72.0 else "同项目历史记录"
            else:
                affinity = 0.75
                reason = "跨项目相关线索"

            if ppr_val > 0.25 and rel_hybrid < 0.2:
                reason = "图谱多跳关联"

            imp = max(0.6, min(1.4, 0.65 + ep.importance * 0.75))
            combined_rel = 0.55 * rel_hybrid + 0.45 * ppr_val
            if combined_rel < 0.06 and age_h > 72.0:
                continue
            final_score = max(0.02, combined_rel) * recency * affinity * imp
            # Prefer recent 72h same-project context even if query wording changed slightly
            if age_h <= 72.0 and ep.project_key == proj and (combined_rel >= 0.05 or ep.importance >= 0.7):
                scored_episodes.append((final_score, age_h, reason, ep))
            elif combined_rel >= 0.12:
                scored_episodes.append((final_score, age_h, reason, ep))

        scored_episodes.sort(key=lambda item: item[0], reverse=True)

        # Lightweight MMR deduplication & Zone C 1500-token budget packing
        zone_c_cap = max(400, int(token_limit * 0.1))
        recent_episodes: list[RecalledEpisode] = []
        used_c_tokens = 0
        seen_token_sets: list[set[str]] = []
        for score, age_h, reason, ep in scored_episodes:
            if len(recent_episodes) >= 4:
                break
            summary = ep.summary or _one_line(ep.assistant_text or ep.user_text, 180)
            toks = _jaccard_tokens(summary)
            if any(
                len(toks & prev) / max(1, len(toks | prev)) > 0.78
                for prev in seen_token_sets
            ):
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

        # Zone D: Active bi-temporal facts (valid_until IS NULL) + historical superseded audit
        scored_facts: list[tuple[float, BiTemporalEdge]] = []
        for edge in active_edges:
            if edge.relation == "mentions" and edge.dst_id.startswith("ep:"):
                continue
            edge_score = (
                ppr_scores.get(edge.src_id, 0.0)
                + ppr_scores.get(edge.dst_id, 0.0)
                + (0.3 if len(query_terms & _jaccard_tokens(edge.fact_text)) > 0 else 0.0)
                + edge.weight * 0.25
            )
            scored_facts.append((edge_score, edge))
        scored_facts.sort(key=lambda item: item[0], reverse=True)

        zone_d_cap = max(300, int(token_limit * 0.07))
        active_facts: list[BiTemporalEdge] = []
        used_d_tokens = 0
        for _, edge in scored_facts:
            if len(active_facts) >= 8:
                break
            tok = estimate_text_tokens(edge.fact_text) + 8
            if active_facts and used_d_tokens + tok > zone_d_cap:
                continue
            active_facts.append(edge)
            used_d_tokens += tok

        all_edges = self._store.list_edges(include_historical=True, limit=40, namespace=namespace)
        historical_facts = [edge for edge in all_edges if edge.valid_until is not None][:8]

        zone_b_tokens = estimate_text_tokens(str(working_state.to_dict()))
        zone_a_tokens = 950
        budget = ContextTokenBudget(
            total_limit=token_limit,
            zone_a_tokens=zone_a_tokens,
            zone_b_tokens=zone_b_tokens,
            zone_c_tokens=used_c_tokens,
            zone_d_tokens=used_d_tokens,
            zone_e_tokens=used_e_tokens,
            used_total=zone_a_tokens + zone_b_tokens + used_c_tokens + used_d_tokens + used_e_tokens,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return MemoryContextBundle(
            topic_id=topic_id,
            project_key=proj,
            working_state=working_state,
            recent_episodes=recent_episodes,
            active_facts=active_facts,
            historical_facts=historical_facts,
            hot_turns=hot_turns,
            budget=budget,
            assembly_ms=elapsed_ms,
        )

    def ingest_episode(
        self,
        *,
        session_id: str,
        topic_id: str,
        project_key: str | None = None,
        sequence: int,
        user_text: str,
        assistant_text: str,
        artifact_paths: list[str] | None = None,
        created_at: str | None = None,
        episode_id: str | None = None,
        namespace: str = "global",
    ) -> MemoryEpisode:
        """Async slow path: persist immutable episode, extract bi-temporal facts, and compact overflow."""
        proj = project_key or self._project_key
        eid = episode_id or f"ep_{uuid4().hex[:10]}"
        ts = created_at or utc_now_iso()
        artifacts = list(dict.fromkeys(p for p in (artifact_paths or []) if p))

        combined = f"{user_text}\n{assistant_text}"
        constraints = [m.group(0).strip() for m in _CONSTRAINT_RE.finditer(user_text)]
        decisions = [m.group(0).strip() for m in _DECISION_RE.finditer(combined)]
        rejected = [m.group(0).strip() for m in _REJECT_RE.finditer(combined)]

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
            self._store.insert_edge(BiTemporalEdge(
                edge_id=f"mention_{eid}_{abs(hash(ent_id)) % 100000}",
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
        lowered = user_text.casefold()
        for src_id, relation, candidates in _TECH_SLOT_PATTERNS:
            for value, cues in candidates:
                if any(cue in lowered for cue in cues):
                    dst_id = f"choice:{value}"
                    self.record_fact(
                        src_id=src_id,
                        relation=relation,
                        dst_id=dst_id,
                        fact_text=f"当前配置 {src_id.split(':', 1)[-1]} 采用 {value}",
                        source_episode_id=eid,
                        project_key=proj,
                        valid_from=ts,
                        namespace=namespace,
                    )
                    break

        # Update working state card & run pointer-preserving compaction if Zone E overflows
        state = self._store.get_topic_state(topic_id, namespace=namespace) or WorkingStateCard(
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
        return self._store.save_fact(edge, [(node, embedding) for node in missing_nodes])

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
            ep_ids.append(ep.episode_id)
            for m in _CONSTRAINT_RE.finditer(ep.user_text):
                c = m.group(0).strip()
                if c not in state.constraints:
                    state.constraints.append(c)
            for m in _DECISION_RE.finditer(f"{ep.user_text}\n{ep.assistant_text}"):
                d = m.group(0).strip()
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
        return self._store.get_episode(episode_id, namespace=namespace)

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
        return state

    def exclude_episode(self, topic_id: str, episode_id: str, *, namespace: str = "global") -> WorkingStateCard | None:
        state = self._store.get_topic_state(topic_id, namespace=namespace)
        if state is None:
            return None
        clean_id = episode_id.removeprefix("mem://ep/").strip()
        if clean_id and clean_id not in state.excluded_episode_ids:
            state.excluded_episode_ids.append(clean_id)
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

        for key, edge in facts.items():
            lexical = coverage(edge.fact_text) if query else 0.0
            semantic = semantic_scores.get(("fact", *key), 0.0)
            if not query or lexical > 0 or semantic > 0.25:
                ranked.append((max(lexical, semantic), edge.recorded_at, edge.fact_text))

        for key, ep in episodes.items():
            relevance = max(
                coverage(f"{ep.summary} {ep.user_text} {ep.assistant_text} {' '.join(ep.artifact_paths)}"),
                semantic_scores.get(("episode", *key), 0.0),
            )
            summary = ep.summary or _one_line(ep.assistant_text or ep.user_text, 180)
            if summary:
                ranked.append((relevance, ep.created_at, summary))

        return list(dict.fromkeys(text for _, _, text in sorted(ranked, reverse=True) if text.strip()))[:limit]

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
        namespace: str = "global",
    ) -> tuple[list[str], list[str]]:
        """Collect recent project constraints and decisions for sleep-time pre-compilation."""
        proj = project_key or self._project_key
        episodes = self._store.list_recent_episodes(
            project_key=proj, max_age_hours=720.0, limit=max_episodes, namespace=namespace,
        )
        constraints: list[str] = []
        decisions: list[str] = []
        for ep in episodes:
            for match in _CONSTRAINT_RE.finditer(ep.user_text):
                item = match.group(0).strip()
                if item and item not in constraints:
                    constraints.append(item)
            for match in _DECISION_RE.finditer(f"{ep.user_text}\n{ep.assistant_text}"):
                item = match.group(0).strip()
                if item and item not in decisions:
                    decisions.append(item)
        return constraints[:8], decisions[:8]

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
