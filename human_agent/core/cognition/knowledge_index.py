"""Read-only unified index across parallel procedural knowledge & bi-temporal fact stores."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from human_agent.contracts import (
    BiTemporalEdge,
    ProceduralKnowledgeItem,
    UnifiedFactSummary,
    conversation_keywords,
)

_OVERRIDE_CUES = (
    "不要", "别", "不用", "无需", "跳过", "忽略", "取消", "改用", "改为",
    "只用", "这次不", "本次不", "临时改", "override", "ignore", "skip", "without",
)
_CLAUSE_TRANS = str.maketrans("，,。；;", "\n\n\n\n\n")
_SOURCE_PRIORITY = {"method": 4, "skill": 3, "habit": 2, "lesson": 1}


def _has_override_cue(text_lower: str) -> bool:
    return any(cue in text_lower for cue in _OVERRIDE_CUES)


def _clean_text(value: object, limit: int = 240) -> str:
    return " ".join(str(value or "").split())[:limit]


def _tags(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        items = [t for t in conversation_keywords(value.casefold()) if len(t) >= 2]
        return tuple(dict.fromkeys(items))[:12]
    if isinstance(value, Iterable):
        out: list[str] = []
        for entry in value:
            cleaned = _clean_text(entry, 48).casefold()
            if cleaned and cleaned not in out:
                out.append(cleaned)
        return tuple(out[:12])
    return ()


def _scope_matches(item_scope: str, *, session_id: str, project_key: str) -> bool:
    scope = (item_scope or "").strip()
    if not scope or scope in ("global", "workspace", project_key):
        return True
    if session_id and scope in (session_id, f"session:{session_id}"):
        return True
    if project_key and scope == f"project:{project_key}":
        return True
    if scope.startswith("session:") and session_id and scope != f"session:{session_id}":
        return False
    if scope.startswith("project:") and project_key and scope != f"project:{project_key}":
        return False
    return False


def _normalize_row(
    raw: Any,
    source_kind: str,
    *,
    default_scope: str,
) -> ProceduralKnowledgeItem | None:
    if isinstance(raw, ProceduralKnowledgeItem):
        return raw
    if not isinstance(raw, Mapping):
        return None
    status = str(raw.get("status") or "active").strip().lower()
    if status != "active":
        return None
    item_id = _clean_text(
        raw.get("item_id") or raw.get("id") or raw.get("habit_id") or raw.get("skill_id") or "",
        128,
    )
    guidance = _clean_text(
        raw.get("guidance")
        or raw.get("summary")
        or raw.get("hint")
        or raw.get("description")
        or raw.get("title")
        or "",
        240,
    )
    if not item_id or not guidance:
        return None
    scope = str(raw.get("scope") or default_scope).strip()
    raw_tags = raw.get("trigger_tags") or raw.get("tags") or raw.get("cues") or raw.get("cause") or ""
    tags = _tags(raw_tags) or _tags(f"{raw.get('title', '')} {guidance}")
    try:
        confidence = float(raw.get("confidence", raw.get("weight", 0.7)))
    except (TypeError, ValueError):
        confidence = 0.7
    confidence = min(1.0, max(0.0, confidence))
    try:
        verified = int(raw.get("verified_count", raw.get("success_streak", raw.get("passed", 0))))
    except (TypeError, ValueError):
        verified = 0
    version = _clean_text(raw.get("version") or "1", 32) or "1"
    conflicts = tuple(str(c) for c in (raw.get("conflicts_with") or ()) if str(c).strip())
    return ProceduralKnowledgeItem(
        item_id=item_id,
        source_kind=source_kind,  # type: ignore[arg-type]
        scope=scope,
        trigger_tags=tags,
        guidance=guidance,
        confidence=round(confidence, 4),
        verified_count=max(0, verified),
        status=status,
        version=version,
        conflicts_with=conflicts,
    )


class UnifiedKnowledgeIndex:
    """Pure, zero-migration facade unifying habits, skills, methods, lessons, and bi-temporal facts."""

    @staticmethod
    def collect_procedural(
        *,
        habits: Sequence[Any] = (),
        skills: Sequence[Any] = (),
        methods: Sequence[Any] = (),
        lessons: Sequence[Any] = (),
        session_id: str = "",
        project_key: str = "default",
    ) -> list[ProceduralKnowledgeItem]:
        """Normalize active procedural knowledge from parallel pipelines into one deterministic list."""
        groups: tuple[tuple[str, Sequence[Any]], ...] = (
            ("habit", habits),
            ("skill", skills),
            ("method", methods),
            ("lesson", lessons),
        )
        deduped: dict[tuple[str, str], ProceduralKnowledgeItem] = {}
        for kind, rows in groups:
            for row in rows:
                item = _normalize_row(row, kind, default_scope=project_key or "default")
                if item is None:
                    continue
                if not _scope_matches(item.scope, session_id=session_id, project_key=project_key):
                    continue
                key = (item.source_kind, item.item_id)
                existing = deduped.get(key)
                if existing is None or (item.verified_count, item.confidence) > (
                    existing.verified_count,
                    existing.confidence,
                ):
                    deduped[key] = item
        return sorted(
            deduped.values(),
            key=lambda it: (
                -_SOURCE_PRIORITY.get(it.source_kind, 0),
                -it.verified_count,
                -it.confidence,
                it.item_id,
            ),
        )

    @staticmethod
    def select_relevant(
        items: Sequence[ProceduralKnowledgeItem],
        *,
        query: str,
        task_kind: str = "",
        organ_id: str = "",
        user_overrides: Sequence[str] = (),
        limit: int = 6,
    ) -> list[ProceduralKnowledgeItem]:
        """Filter items relevant to the current request and drop rules overridden by explicit instructions."""
        if limit <= 0 or not items:
            return []
        q_lower = query.casefold()
        q_tokens = set(conversation_keywords(q_lower))
        if task_kind:
            q_tokens.add(task_kind.casefold())
        if organ_id:
            q_tokens.add(organ_id.casefold())
        override_tokens = {tok.casefold() for tok in user_overrides if tok and tok.strip()}
        has_override_cue = _has_override_cue(q_lower)

        scored: list[tuple[float, ProceduralKnowledgeItem]] = []
        for item in items:
            if item.status != "active":
                continue
            item_id_cf = item.item_id.casefold()
            guidance_cf = item.guidance.casefold()
            if override_tokens and (
                item_id_cf in override_tokens
                or any(tok in guidance_cf or tok in item.trigger_tags for tok in override_tokens)
            ):
                continue
            if has_override_cue:
                # If the user explicitly asks to ignore/change a term mentioned in the rule, skip it.
                rule_terms = set(item.trigger_tags) | {
                    t for t in conversation_keywords(guidance_cf) if len(t) >= 2
                }
                for clause in q_lower.translate(_CLAUSE_TRANS).splitlines():
                    if _has_override_cue(clause):
                        clause_tokens = {t for t in conversation_keywords(clause) if len(t) >= 2}
                        if (clause_tokens & rule_terms) or any(
                            len(term) >= 2 and term in clause for term in rule_terms
                        ):
                            break
                        # Handle Chinese phrases inside override clauses where keywords may merge (e.g. 三段式).
                        if any(
                            len(tok) >= 2 and tok in guidance_cf
                            for tok in clause_tokens
                            if tok not in ("不要", "不用", "跳过", "忽略", "取消", "改用", "改为", "只用")
                        ):
                            break
                else:
                    clause_tokens = set()
                if clause_tokens:
                    continue

            overlap = len(q_tokens & set(item.trigger_tags))
            if overlap == 0:
                if any(tag in q_lower for tag in item.trigger_tags if len(tag) >= 2):
                    overlap = 1
                else:
                    continue
            score = overlap * 2.0 + item.confidence + min(1.0, item.verified_count * 0.15)
            scored.append((score, item))

        scored.sort(key=lambda pair: (-pair[0], -_SOURCE_PRIORITY.get(pair[1].source_kind, 0), pair[1].item_id))
        return [item for _, item in scored[:limit]]

    @staticmethod
    def unify_facts(
        *,
        memory_edges: Sequence[BiTemporalEdge | Mapping[str, Any]] = (),
        cognition_facts: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any]:
        """Build a read-only unified view detecting cross-layer conflicts without modifying SQLite."""
        active: list[UnifiedFactSummary] = []
        superseded_count = 0

        for edge in memory_edges:
            if isinstance(edge, BiTemporalEdge):
                src_id = edge.src_id
                rel = edge.relation
                dst_id = edge.dst_id
                valid_from = edge.valid_from
                invalidated_at = edge.valid_until or ""
                known_at = edge.valid_from
                unit = ""
            elif isinstance(edge, Mapping):
                src_id = str(edge.get("src_id") or "")
                rel = str(edge.get("relation") or "")
                dst_id = str(edge.get("dst_id") or "")
                valid_from = str(edge.get("valid_from") or "")
                invalidated_at = str(edge.get("valid_until") or edge.get("invalidated_at") or "")
                known_at = str(edge.get("known_at") or valid_from)
                unit = str(edge.get("unit") or "")
            else:
                continue
            if not src_id or not rel:
                continue
            value = dst_id.removeprefix("choice:")
            subject = src_id.removeprefix("pref:")
            fact_key = f"{subject}:{rel}".casefold()
            if invalidated_at:
                superseded_count += 1
                continue
            active.append(
                UnifiedFactSummary(
                    fact_key=fact_key,
                    subject=subject,
                    relation=rel,
                    value=value,
                    unit=unit,
                    source_layer="memory_bitemporal",
                    state="active",
                    valid_from=valid_from,
                    known_at=known_at,
                    invalidated_at=invalidated_at,
                )
            )

        for fact in cognition_facts:
            if not isinstance(fact, Mapping):
                continue
            state = str(fact.get("state") or "active").lower()
            subject = str(fact.get("subject") or "").strip()
            metric = str(fact.get("metric") or "").strip()
            if not subject or not metric:
                continue
            if state in ("superseded", "expired"):
                superseded_count += 1
                continue
            active.append(
                UnifiedFactSummary(
                    fact_key=f"{subject}:{metric}".casefold(),
                    subject=subject,
                    relation=metric,
                    value=str(fact.get("value") if fact.get("value") is not None else ""),
                    unit=str(fact.get("unit") or ""),
                    source_layer="cognition_fact",
                    state=state,
                    valid_from=str(fact.get("start") or ""),
                    known_at=str(fact.get("known") or ""),
                    invalidated_at=str(fact.get("replaced_at") or ""),
                )
            )

        grouped: dict[str, list[UnifiedFactSummary]] = defaultdict(list)
        for item in active:
            grouped[item.fact_key].append(item)

        conflicts: list[dict[str, Any]] = []
        for fact_key, rows in grouped.items():
            distinct_values = {(r.unit, r.value) for r in rows}
            layers = sorted({r.source_layer for r in rows})
            if len(distinct_values) > 1 or any(r.state == "conflict" for r in rows):
                conflicts.append(
                    {
                        "fact_key": fact_key,
                        "layers": layers,
                        "cross_layer": len(layers) > 1,
                        "values": sorted({f"{r.value}{r.unit}".strip() for r in rows}),
                        "entries": [
                            {
                                "source_layer": r.source_layer,
                                "subject": r.subject,
                                "relation": r.relation,
                                "value": r.value,
                                "unit": r.unit,
                                "state": r.state,
                            }
                            for r in rows
                        ],
                    }
                )

        return {
            "active": active,
            "conflicts": conflicts,
            "superseded_count": superseded_count,
        }
