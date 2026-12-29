"""Shared System 1 + System 2 recall, PPR, fact filtering, and episode scoring pipeline for HCME v2."""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime, timezone

from human_agent.contracts import (
    BiTemporalEdge,
    MemoryEpisode,
    WorkingStateCard,
    WorkspaceBrief,
    conversation_keywords,
    estimate_text_tokens,
)
from human_agent.ports import MemoryEngineStore

from .fact_slots import FactSlotRegistry, extract_assertions

_LOG = logging.getLogger(__name__)

_CN_CONSTRAINT_CUES: tuple[str, ...] = (
    "统一使用", "统一用", "必须", "不要", "不能", "禁止", "严禁", "只用", "保持", "务必", "切勿",
)
_EN_CONSTRAINT_CUES: tuple[tuple[str, ...], ...] = (
    ("must", "not"),
    ("do", "not"),
    ("strictly", "use"),
    ("only", "use"),
    ("keep", "using"),
    ("don't",),
    ("never",),
    ("always",),
    ("must",),
)
_CN_DECISION_CUES: tuple[str, ...] = ("决定", "确定", "采用", "改用", "换成", "改为", "选择", "定下")
_EN_DECISION_CUES: tuple[tuple[str, ...], ...] = (
    ("standardized", "on"),
    ("decided", "to"),
    ("chose", "to"),
    ("selected",),
    ("adopted",),
)
_EN_DECISION_SHIFT_VERBS: tuple[str, ...] = ("switched", "migrated", "changed")
_CN_REJECT_CUES: tuple[str, ...] = ("不再用", "放弃", "不用", "排除", "否决", "去掉")
_EN_REJECT_CUES: tuple[tuple[str, ...], ...] = (
    ("no", "longer", "use"),
    ("avoid", "using"),
    ("deprecated",),
    ("rejected",),
    ("excluded",),
    ("dropped",),
)
_CN_STOPS = frozenset("，,；;。！？\n")
_EN_STOPS = frozenset(",;.!?\n")
_KNOWN_CODE_EXTS = frozenset({
    "py", "ts", "tsx", "js", "jsx", "toml", "yaml", "yml",
    "json", "md", "sql", "rs", "go", "sh", "css", "html",
})
_CN_HISTORY_CUES: tuple[str, ...] = (
    "以前", "之前", "曾经", "历史", "原先", "原来", "上次", "过去", "变更记录",
)
_EN_HISTORY_CUES: tuple[str, ...] = ("history", "previously", "formerly")
_WS_MAP_CUES: tuple[str, ...] = (
    "项目结构", "工作区", "目录结构", "入口文件", "模块", "测试命令", "运行测试", "怎么测试", "project structure",
)
_WS_PITFALL_CUES: tuple[str, ...] = ("常见错", "失败", "报错", "踩坑", "避坑", "故障", "error", "failure")
_WS_RULE_SUBJECTS: tuple[str, ...] = ("项目", "工作区", "开发", "仓库")
_WS_RULE_NOUNS: tuple[str, ...] = ("规范", "规则", "约束", "决策", "规定", "要求")


def _is_ascii_ident(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch == "_")


def _match_words_at(text_cf: str, pos: int, words: tuple[str, ...]) -> int | None:
    n = len(text_cf)
    if pos > 0 and _is_ascii_ident(text_cf[pos - 1]):
        return None
    cur = pos
    for idx, word in enumerate(words):
        if idx > 0:
            ws = cur
            while cur < n and text_cf[cur].isspace():
                cur += 1
            if cur == ws:
                return None
        if not text_cf.startswith(word, cur):
            return None
        cur += len(word)
    if cur < n and _is_ascii_ident(text_cf[cur]):
        return None
    return cur


def _match_en_shift_to(text_cf: str, pos: int) -> int | None:
    n = len(text_cf)
    for verb in _EN_DECISION_SHIFT_VERBS:
        v_end = _match_words_at(text_cf, pos, (verb,))
        if v_end is None or v_end >= n:
            continue
        k = v_end
        limit = min(n, v_end + 25)
        while k < limit:
            if text_cf[k].isspace():
                t = k
                while t < n and text_cf[t].isspace():
                    t += 1
                to_end = _match_words_at(text_cf, t, ("to",))
                if to_end is not None:
                    return to_end
            if not (text_cf[k].isascii() and (text_cf[k].isalnum() or text_cf[k] in "_ -")):
                break
            k += 1
    return None


def _extract_cue_spans(
    text: str,
    *,
    cn_cues: tuple[str, ...],
    en_cues: tuple[tuple[str, ...], ...],
    max_tail: int,
    allow_en_shift: bool = False,
) -> list[str]:
    found: list[str] = []
    n = len(text)
    low = text.casefold()
    i = 0
    while i < n:
        cue_end: int | None = None
        stops = _CN_STOPS
        for cue in cn_cues:
            if text.startswith(cue, i):
                cue_end = i + len(cue)
                stops = _CN_STOPS
                break
        if cue_end is None:
            for words in en_cues:
                end = _match_words_at(low, i, words)
                if end is not None:
                    cue_end = end
                    stops = _EN_STOPS
                    break
        if cue_end is None and allow_en_shift:
            end = _match_en_shift_to(low, i)
            if end is not None:
                cue_end = end
                stops = _EN_STOPS
        if cue_end is None:
            i += 1
            continue
        end = cue_end
        limit = min(n, cue_end + max_tail)
        while end < limit and text[end] not in stops:
            end += 1
        if end - cue_end >= 2:
            snippet = text[i:end].strip()
            if snippet:
                found.append(snippet)
            i = end
        else:
            i += 1
    return found


def extract_constraints(text: str) -> list[str]:
    return _extract_cue_spans(text, cn_cues=_CN_CONSTRAINT_CUES, en_cues=_EN_CONSTRAINT_CUES, max_tail=60)


def extract_decisions(text: str) -> list[str]:
    return _extract_cue_spans(
        text, cn_cues=_CN_DECISION_CUES, en_cues=_EN_DECISION_CUES, max_tail=60, allow_en_shift=True,
    )


def extract_rejections(text: str) -> list[str]:
    return _extract_cue_spans(text, cn_cues=_CN_REJECT_CUES, en_cues=_EN_REJECT_CUES, max_tail=50)


def has_decision_cue(text: str) -> bool:
    return bool(extract_decisions(text))


def is_history_query(query: str) -> bool:
    if any(cue in query for cue in _CN_HISTORY_CUES):
        return True
    low = query.casefold()
    n = len(low)
    for cue in _EN_HISTORY_CUES:
        pos = 0
        while True:
            idx = low.find(cue, pos)
            if idx == -1:
                break
            end = idx + len(cue)
            if (idx == 0 or not _is_ascii_ident(low[idx - 1])) and (end == n or not _is_ascii_ident(low[end])):
                return True
            pos = idx + 1
    return False


def matches_workspace_intent(relation: str, query: str) -> bool:
    low = query.casefold()
    if relation == "workspace_map":
        return any(cue in low for cue in _WS_MAP_CUES)
    if relation == "workspace_pitfalls":
        return any(cue in low for cue in _WS_PITFALL_CUES)
    if relation == "workspace_rules":
        if "硬性约束" in query:
            return True
        for subj in _WS_RULE_SUBJECTS:
            pos = 0
            while True:
                idx = query.find(subj, pos)
                if idx == -1:
                    break
                rest = query[idx + len(subj) :]
                if rest.startswith("的"):
                    rest = rest[1:]
                if any(rest.startswith(noun) for noun in _WS_RULE_NOUNS):
                    return True
                pos = idx + 1
    return False

_EN_STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "am", "be", "been", "being",
    "do", "does", "did", "have", "has", "had", "what", "which", "where", "when",
    "who", "whom", "whose", "how", "why", "my", "me", "i", "you", "your", "our",
    "we", "they", "them", "their", "it", "its", "of", "in", "on", "at", "to",
    "for", "from", "by", "with", "about", "into", "over", "after", "before",
    "up", "down", "out", "off", "and", "or", "but", "if", "as", "that", "this",
    "these", "those", "there", "here", "many", "much", "some", "any", "all",
    "can", "could", "will", "would", "should", "may", "might", "must", "shall",
    "also", "just", "very", "too", "now", "then", "than", "so", "no", "not",
    "only", "own", "other",
})


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def age_hours(ts: str | None, now: datetime) -> float:
    dt = parse_iso(ts)
    if dt is None:
        return 0.0
    return max(0.0, (now - dt).total_seconds() / 3600.0)


def one_line(text: str, limit: int = 160) -> str:
    return " ".join(text.split())[:limit]


def _is_path_sym_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "_./-")


def _is_backtick_sym_char(ch: str) -> bool:
    return ch.isascii() and (ch.isalnum() or ch in "_.:/-")


def _extract_path_or_symbols(text: str) -> list[str]:
    found: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "`":
            end = text.find("`", i + 1)
            if end != -1:
                inner = text[i + 1 : end]
                if 2 <= len(inner) <= 64 and all(_is_backtick_sym_char(c) for c in inner):
                    found.append(inner)
                    i = end + 1
                    continue
            i += 1
            continue
        if _is_path_sym_char(ch):
            j = i + 1
            while j < n and _is_path_sym_char(text[j]):
                j += 1
            token = text[i:j]
            if "/" in token:
                prefix, _, _ = token.partition("/")
                stem, dot, ext = token.rpartition(".")
                if prefix and dot == "." and stem and 1 <= len(ext) <= 8 and ext.isalnum():
                    found.append(token)
            elif "." in token:
                stem, _, ext = token.rpartition(".")
                if stem and ext in _KNOWN_CODE_EXTS:
                    found.append(token)
            elif token.startswith("_") and len(token) >= 4 and all(
                ("A" <= c <= "Z") or ("0" <= c <= "9") or c == "_" for c in token[1:]
            ):
                found.append(token)
            i = j
            continue
        i += 1
    return found


def extract_entities(text: str) -> list[str]:
    found: list[str] = []
    for raw in _extract_path_or_symbols(text):
        token = raw.strip("`").rstrip("。，,；;：:！!？?\"'”’」】")
        if len(token) >= 2 and token not in found:
            found.append(token)
    for kw in conversation_keywords(text):
        if len(kw) >= 2 and kw not in found:
            found.append(kw)
        if len(found) >= 14:
            break
    return found[:14]


def jaccard_tokens(text: str) -> set[str]:
    raw = {t for t in conversation_keywords(text.casefold()) if len(t) >= 2}
    filtered = raw - _EN_STOPWORDS
    return filtered or raw


def compute_idf(query_terms: set[str], doc_token_sets: Collection[set[str]]) -> dict[str, float]:
    if not query_terms:
        return {}
    n_docs = len(doc_token_sets)
    if n_docs == 0:
        return {t: 1.0 for t in query_terms}
    df: dict[str, int] = {}
    for tokens in doc_token_sets:
        for term in query_terms & tokens:
            df[term] = df.get(term, 0) + 1
    return {t: math.log(1.0 + (n_docs + 1.0) / (df.get(t, 0) + 1.0)) for t in query_terms}


def weighted_overlap(query_terms: set[str], doc_tokens: set[str], idf: dict[str, float]) -> float:
    if not query_terms:
        return 0.0
    total = sum(idf.get(t, 1.0) for t in query_terms)
    if total <= 0.0:
        return 0.0
    hit = sum(idf.get(t, 1.0) for t in (query_terms & doc_tokens))
    return hit / total


def _split_summary_segments(text: str) -> list[str]:
    segments: list[str] = []
    buf: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        buf.append(ch)
        if ch in ".!?。！？\n" and (i + 1 < n and text[i + 1].isspace()):
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf.clear()
            i += 1
            while i < n and text[i].isspace():
                i += 1
            continue
        i += 1
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


def query_focused_summary(
    ep: MemoryEpisode,
    query_terms: set[str],
    max_chars: int = 420,
    idf: dict[str, float] | None = None,
) -> str:
    """Return a summary snippet centered on the highest IDF-weighted query-term overlap in the episode."""
    base = ep.summary or one_line(ep.assistant_text or ep.user_text, 180)
    if not query_terms:
        return base
    full_text = "\n".join(part for part in (ep.user_text.strip(), ep.assistant_text.strip()) if part)
    if not full_text:
        return base
    weights = {t.casefold(): (idf.get(t, 1.0) if idf else 1.0) for t in query_terms}
    lowered_terms = set(weights)
    base_score = sum(weights.get(t, 0.0) for t in (lowered_terms & jaccard_tokens(base)))
    segments = _split_summary_segments(full_text)
    if not segments:
        return base
    best_score = base_score
    best_text = base
    for i in range(len(segments)):
        window = " ".join(segments[i : i + 2])
        win_tokens = jaccard_tokens(window)
        overlap = sum(weights.get(t, 0.0) for t in (lowered_terms & win_tokens))
        if overlap == 0.0:
            win_low = window.casefold()
            overlap = sum(weights.get(t, 0.0) for t in lowered_terms if len(t) >= 3 and t in win_low)
        if overlap > best_score + 1e-9:
            best_score = overlap
            best_text = window
    if best_score > base_score + 1e-9:
        return " ".join(best_text.split())[:max_chars]
    if len(full_text) <= max_chars:
        return " ".join(full_text.split())
    return base


def run_ppr(
    active_edges: list[BiTemporalEdge],
    seed_weights: dict[str, float],
    *,
    alpha: float = 0.5,
    iterations: int = 10,
    hub_threshold: int = 4,
    stats: dict[str, int] | None = None,
) -> dict[str, float]:
    """HippoRAG 2 Personalized PageRank over active bi-temporal graph edges with hub dampening."""
    if not seed_weights or not active_edges:
        return dict(seed_weights)
    ent_degrees: dict[str, int] = defaultdict(int)
    for edge in active_edges:
        if edge.relation == "mentions":
            if edge.src_id.startswith("ent:"):
                ent_degrees[edge.src_id] += 1
            if edge.dst_id.startswith("ent:"):
                ent_degrees[edge.dst_id] += 1
    dampened_count = 0
    adj: dict[str, list[tuple[str, float]]] = defaultdict(list)
    nodes: set[str] = set(seed_weights.keys())
    for edge in active_edges:
        w = max(0.1, float(edge.weight) * float(edge.confidence))
        if edge.relation == "mentions":
            max_deg = max(
                ent_degrees.get(edge.src_id, 0) if edge.src_id.startswith("ent:") else 0,
                ent_degrees.get(edge.dst_id, 0) if edge.dst_id.startswith("ent:") else 0,
            )
            if max_deg > hub_threshold:
                w = max(0.05, w / math.sqrt(max_deg / float(hub_threshold)))
                dampened_count += 1
        adj[edge.src_id].append((edge.dst_id, w))
        adj[edge.dst_id].append((edge.src_id, w * 0.85))
        nodes.add(edge.src_id)
        nodes.add(edge.dst_id)
    if stats is not None:
        stats["hub_edges_dampened"] = dampened_count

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


def load_or_init_working_state(
    store: MemoryEngineStore,
    *,
    topic_id: str,
    project_key: str,
    query: str,
    namespace: str,
    persist_new_topic: bool,
) -> WorkingStateCard:
    working_state = store.get_topic_state(topic_id, namespace=namespace)
    if working_state is not None and working_state.project_key != project_key:
        raise ValueError("话题不属于当前项目。")
    if working_state is None:
        working_state = WorkingStateCard(
            topic_id=topic_id,
            project_key=project_key,
            title=one_line(query, 36) or "当前任务",
            goal=one_line(query, 120),
        )
        if persist_new_topic:
            store.save_topic_state(working_state, namespace=namespace)
    return working_state


def visible_facts(
    store: MemoryEngineStore,
    fact_slots: FactSlotRegistry,
    edges: list[BiTemporalEdge],
    *,
    project_key: str,
    namespace: str,
    excluded: set[str],
) -> list[BiTemporalEdge]:
    """Recheck the original speaker, current source visibility and the fact's exact value."""
    ids = {edge.source_episode_id for edge in edges if edge.source_episode_id} - excluded
    sources = store.get_recall_episodes(ids, project_key=project_key, namespace=namespace)
    slot_rels = fact_slots.slot_relations()
    visible: list[BiTemporalEdge] = []
    for edge in edges:
        if edge.source_episode_id:
            source = sources.get(edge.source_episode_id)
            if not source:
                continue
            if edge.relation in slot_rels:
                selected = fact_slots.technology_choices(extract_assertions(source.user_text))
                value = selected.get((edge.src_id, edge.relation))
                if not value or edge.dst_id != f"choice:{value}":
                    continue
        visible.append(edge)
    return visible


@dataclass(slots=True)
class RecallCandidates:
    query_terms: set[str]
    fts_rank: dict[str, int]
    recent_hits: list[MemoryEpisode]
    semantic_hits: dict[str, float]
    ep_vec_scores: dict[str, float]
    vec_rank: dict[str, int]
    active_edges: list[BiTemporalEdge]
    ppr_scores: dict[str, float]
    ppr_stats: dict[str, int]
    graph_added_ids: list[str]
    all_candidates: dict[str, MemoryEpisode]


def collect_recall_candidates(
    store: MemoryEngineStore,
    *,
    query: str,
    project_key: str,
    namespace: str,
    excluded_ids: set[str],
    similarity_fn: Callable[[str, dict[str, bytes]], dict[str, float]],
    semantic_hits_fn: Callable[[str, str, str, set[str]], dict[str, float]],
    graph_recall_fn: Callable[..., dict[str, float]],
    extra_candidate_ids: Collection[str] = (),
) -> RecallCandidates:
    """Run System 1 (FTS5 + recent 96h + vector + optional local semantic) and System 2 (HippoRAG 2 PPR)."""
    query_terms = jaccard_tokens(query)
    fts_query = " ".join(sorted(query_terms)) if query_terms else query
    fts_hits = store.search_episodes_fts(fts_query, limit=30, namespace=namespace)
    recent_hits = store.list_recent_episodes(
        project_key=project_key, max_age_hours=96.0, limit=120, namespace=namespace,
    )
    fts_rank = {ep.episode_id: idx + 1 for idx, ep in enumerate(fts_hits) if ep.project_key == project_key}
    candidate_ids = (
        set(fts_rank)
        | {ep.episode_id for ep in recent_hits if ep.project_key == project_key}
        | set(extra_candidate_ids)
    ) - excluded_ids

    ep_blobs = store.list_episode_embeddings(list(candidate_ids), namespace=namespace)
    ep_vec_scores = similarity_fn(query, ep_blobs)
    semantic_hits = semantic_hits_fn(query, project_key, namespace, excluded_ids)
    candidate_ids.update(semantic_hits)
    for eid, score in semantic_hits.items():
        ep_vec_scores[eid] = max(score, ep_vec_scores.get(eid, 0.0))
    vec_sorted = sorted(ep_vec_scores.items(), key=lambda x: x[1], reverse=True)
    vec_rank = {eid: idx + 1 for idx, (eid, score) in enumerate(vec_sorted) if score > 0.25}

    active_edges: list[BiTemporalEdge] = []
    ppr_stats: dict[str, int] = {}
    try:
        active_edges = store.list_active_edges(limit=400, namespace=namespace, project_key=project_key)
        ppr_scores = graph_recall_fn(
            query, project_key, namespace, active_edges, fts_rank, vec_rank, stats=ppr_stats,
        )
    except Exception as exc:
        _LOG.warning("Graph recall unavailable (%s), using lexical and recent candidates", type(exc).__name__)
        ppr_scores = {}

    ranked_graph = sorted(
        (
            (score, key[3:])
            for key, score in ppr_scores.items()
            if key.startswith("ep:")
            and score > 0
            and key[3:] not in excluded_ids
            and key[3:] not in candidate_ids
        ),
        reverse=True,
    )
    graph_added_ids = [eid for _, eid in ranked_graph[:8]]
    candidate_ids.update(graph_added_ids)
    all_candidates = store.get_recall_episodes(candidate_ids, project_key=project_key, namespace=namespace)
    return RecallCandidates(
        query_terms=query_terms,
        fts_rank=fts_rank,
        recent_hits=recent_hits,
        semantic_hits=semantic_hits,
        ep_vec_scores=ep_vec_scores,
        vec_rank=vec_rank,
        active_edges=active_edges,
        ppr_scores=ppr_scores,
        ppr_stats=ppr_stats,
        graph_added_ids=graph_added_ids,
        all_candidates=all_candidates,
    )


@dataclass(slots=True)
class FactSelectionResult:
    related_technology: set[str]
    history_requested: bool
    current_choices: dict[str, BiTemporalEdge]
    active_facts: list[BiTemporalEdge]
    historical_facts: list[BiTemporalEdge]
    used_d_tokens: int


def select_facts_and_prune_state(
    store: MemoryEngineStore,
    fact_slots: FactSlotRegistry,
    *,
    working_state: WorkingStateCard,
    candidates: RecallCandidates,
    query: str,
    project_key: str,
    namespace: str,
    zone_d_cap: int,
    collect_signals_fn: Callable[..., tuple[list[str], list[str]]],
) -> FactSelectionResult:
    """Filter active/historical bi-temporal facts and prune superseded decisions from working_state."""
    excluded_state = set(working_state.excluded_episode_ids)
    slot_relations = fact_slots.slot_relations()
    related_technology = fact_slots.related_relations(query)
    history_requested = bool(related_technology and is_history_query(query))
    available = visible_facts(
        store,
        fact_slots,
        [edge for edge in candidates.active_edges if edge.relation != "mentions"],
        project_key=project_key,
        namespace=namespace,
        excluded=excluded_state,
    )
    current_choices = {edge.relation: edge for edge in available if edge.relation in slot_relations}

    working_state.constraints = [
        text
        for text in working_state.constraints
        if not fact_slots.conflicts_with_choice(text, current_choices)
    ]
    working_state.decisions = [
        item
        for item in working_state.decisions
        if not item.get("episode_id")
        or (
            item["episode_id"] not in excluded_state
            and all(
                slot in current_choices and item["episode_id"] == current_choices[slot].source_episode_id
                for slot in fact_slots.related_relations(str(item.get("text", "")))
            )
        )
    ]

    scored_facts: list[tuple[float, BiTemporalEdge]] = []
    for edge in available:
        if edge.relation.startswith("workspace_"):
            if not matches_workspace_intent(edge.relation, query) or edge.src_id != f"workspace:{project_key}":
                continue
            if edge.relation == "workspace_rules":
                constraints, decisions = collect_signals_fn(
                    project_key, namespace=namespace, excluded=working_state.excluded_episode_ids,
                )
                current = WorkspaceBrief(
                    project_key=project_key,
                    workspace_root="",
                    active_constraints=constraints,
                    active_decisions=decisions,
                )
                if edge.fact_text != current.rules_fact_text():
                    continue
        elif edge.relation in slot_relations:
            if edge.relation not in related_technology:
                continue
        elif not (
            candidates.query_terms & jaccard_tokens(edge.fact_text)
            or candidates.ppr_scores.get(edge.src_id, 0) > 0.01
        ):
            continue
        edge_score = (
            candidates.ppr_scores.get(edge.src_id, 0.0)
            + candidates.ppr_scores.get(edge.dst_id, 0.0)
            + (0.3 if len(candidates.query_terms & jaccard_tokens(edge.fact_text)) > 0 else 0.0)
            + edge.weight * 0.25
        )
        scored_facts.append((edge_score, edge))
    scored_facts.sort(key=lambda item: item[0], reverse=True)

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

    historical_facts: list[BiTemporalEdge] = []
    if history_requested:
        past = store.list_project_facts(
            project_key=project_key,
            namespace=namespace,
            historical_relations=related_technology,
            limit=40,
        )
        for edge in visible_facts(
            store, fact_slots, past, project_key=project_key, namespace=namespace, excluded=excluded_state,
        ):
            cost = estimate_text_tokens(edge.fact_text + edge.valid_from + (edge.valid_until or "")) + 12
            if used_d_tokens + cost <= zone_d_cap:
                historical_facts.append(edge)
                used_d_tokens += cost
            if len(historical_facts) == 4:
                break

    return FactSelectionResult(
        related_technology=related_technology,
        history_requested=history_requested,
        current_choices=current_choices,
        active_facts=active_facts,
        historical_facts=historical_facts,
        used_d_tokens=used_d_tokens,
    )


def score_candidate_episodes(
    fact_slots: FactSlotRegistry,
    *,
    candidates: RecallCandidates,
    facts: FactSelectionResult,
    topic_id: str,
    project_key: str,
    now: datetime,
    use_idf: bool,
    same_topic_reason: str,
    allow_same_topic_bypass: bool,
) -> tuple[list[tuple[float, float, str, MemoryEpisode]], dict[str, float] | None]:
    """Four-factor scoring (RRF + lexical/semantic + PPR, recency, topic affinity, importance)."""
    ep_tokens_map = {
        eid: jaccard_tokens(f"{ep.summary} {ep.user_text[:4000]}")
        for eid, ep in candidates.all_candidates.items()
    }
    cand_idf = compute_idf(candidates.query_terms, ep_tokens_map.values()) if use_idf else None
    scored: list[tuple[float, float, str, MemoryEpisode]] = []
    for eid, ep in candidates.all_candidates.items():
        if not facts.history_requested and facts.related_technology:
            slots = fact_slots.related_relations(ep.user_text) & facts.related_technology
            if any(
                slot in facts.current_choices
                and facts.current_choices[slot].source_episode_id != eid
                and has_decision_cue(ep.user_text)
                for slot in slots
            ):
                continue
        rrf = (1.0 / (20 + candidates.fts_rank[eid]) if eid in candidates.fts_rank else 0.0) + (
            1.0 / (20 + candidates.vec_rank[eid]) if eid in candidates.vec_rank else 0.0
        )
        ep_tokens = ep_tokens_map[eid]
        if cand_idf is not None:
            lexical_overlap = weighted_overlap(candidates.query_terms, ep_tokens, cand_idf)
        else:
            lexical_overlap = len(candidates.query_terms & ep_tokens) / max(1, len(candidates.query_terms))
        semantic = candidates.ep_vec_scores[eid] if eid in candidates.vec_rank else 0.0
        rel_hybrid = min(1.0, rrf * 16.0 + lexical_overlap * 0.65 + semantic * 0.5)
        ppr_val = min(1.0, candidates.ppr_scores.get(f"ep:{eid}", 0.0) * 6.0)

        age_h = age_hours(ep.created_at, now)
        stability = max(24.0, float(ep.stability_hours))
        recency = max(0.15, math.exp(-age_h / stability))

        if ep.topic_id == topic_id:
            affinity = 1.35
            reason = same_topic_reason
        else:
            affinity = 1.20
            reason = "同项目近期对话" if age_h <= 72.0 else "同项目历史记录"

        if eid in candidates.semantic_hits and eid not in candidates.fts_rank:
            reason = "本地语义关联"
        if ppr_val > 0.25 and rel_hybrid < 0.2:
            reason = "图谱多跳关联"

        imp = max(0.6, min(1.4, 0.65 + ep.importance * 0.75))
        combined_rel = 0.55 * rel_hybrid + 0.45 * ppr_val
        if (not allow_same_topic_bypass or ep.topic_id != topic_id) and combined_rel < 0.06 and age_h > 72.0:
            continue
        final_score = max(0.02, combined_rel) * recency * affinity * imp
        if (
            (allow_same_topic_bypass and ep.topic_id == topic_id)
            or (age_h <= 72.0 and ep.project_key == project_key and combined_rel >= 0.05)
            or combined_rel >= 0.12
        ):
            scored.append((final_score, age_h, reason, ep))

    scored.sort(key=lambda item: item[0], reverse=True)
    return scored, cand_idf
