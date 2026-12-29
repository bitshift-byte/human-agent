"""Recognize peers from live cards, A2A AgentCards, and verified activity."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from threading import RLock

from human_agent.contracts import (
    PEER_CAPABILITIES,
    PEER_CAPABILITY_LABELS,
    PEER_EDGE_ID_PREFIX,
    Neuron,
    NeuronType,
    PeerCandidate,
    PeerCapabilityReputation,
    PeerObservation,
    PeerProfile,
    PeerSkill,
    Synapse,
    SynapseStatus,
    is_valid_peer_capability,
    peer_capability_label,
    utc_now_iso,
)
from human_agent.core.plasticity import SynapticPlasticity
from human_agent.ports import GraphStore


@dataclass(frozen=True, slots=True)
class _Topic:
    concept_id: str
    title: str
    cues: tuple[str, ...]


_TOPICS = {
    "engineering": _Topic(
        "concept_engineering", "代码与系统运维",
        ("代码", "工程", "脚本", "编程", "构建", "修复", "运维", "engineering", "code", "script", "debug", "bug"),
    ),
    "testing": _Topic(
        "concept_peer_testing", "测试验证",
        ("测试", "单测", "回归", "pytest", "unittest", "testing", "tests", "test", "qa"),
    ),
    "research": _Topic(
        "concept_peer_research", "资料检索",
        ("检索", "调研", "查找", "查资料", "搜索", "research", "search", "sources"),
    ),
    "report": _Topic(
        "concept_weekly", "周报与总结",
        ("周报", "报告", "汇报", "月报", "总结", "纪要", "report", "summary", "recap", "briefing"),
    ),
    "data_analysis": _Topic(
        "concept_peer_data_analysis", "数据与图表",
        ("数据分析", "数据统计", "可视化", "图表", "报表", "分析数据", "data analysis", "data_analysis", "chart"),
    ),
    "legal": _Topic(
        "peer_legal_expert", "合同与法务",
        ("合同", "法务", "合规", "条款", "法律", "协议", "legal", "contract", "compliance", "clause"),
    ),
}

_NODE_PREFIX = "peer_space_"
_DISCOVERY_COUNT = 2
_MAX_RANKED = 10
_IDLE_LIMIT = timedelta(days=30)
_WEAK_WEIGHT = 0.48
_INITIAL_WEIGHT = 0.55
_MIN_WEIGHT = 0.13  # Keep weak edges addressable by live adjacency until nightly pruning.
_TOKEN_SEPARATORS = frozenset(" \t\r\n,，、;；/|:：()（）[]【】《》\"'`")
_ASCII_WORD_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")
_ASCII_STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "into", "using", "use", "can", "agent", "skill", "a2a",
})


@dataclass(slots=True)
class _Reputation:
    weight: float = _INITIAL_WEIGHT
    verified_count: int = 0
    success_streak: int = 0
    last_outcome_at: str | None = None
    last_verified_at: str | None = None

    def observe(self, item: PeerObservation, verified: bool) -> None:
        if verified:
            self.verified_count += 1
            self.success_streak += 1
            self.last_verified_at = item.observed_at
            self.weight = round(min(1.0, self.weight + SynapticPlasticity.REWARD_DELTA), 4)
        else:
            self.success_streak = 0
            self.weight = round(max(_MIN_WEIGHT, self.weight - SynapticPlasticity.PENALTY_DELTA), 4)
        self.last_outcome_at = item.observed_at


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


def _edge_id(peer_node_id: str, capability: str) -> str:
    if capability in _TOPICS:
        return f"syn_{peer_node_id}_{capability}"
    digest = sha256(capability.encode()).hexdigest()[:16]
    return f"syn_{peer_node_id}_a2a_{digest}"


def _matches(text: str, cue: str) -> bool:
    if not cue:
        return False
    if not cue.isascii():
        return cue in text
    start = 0
    step = len(cue)
    while True:
        idx = text.find(cue, start)
        if idx < 0:
            return False
        before_ok = idx == 0 or text[idx - 1] not in _ASCII_WORD_CHARS
        after_idx = idx + step
        after_ok = after_idx >= len(text) or text[after_idx] not in _ASCII_WORD_CHARS
        if before_ok and after_ok:
            return True
        start = idx + 1


def _split_tokens(source: str) -> list[str]:
    tokens: list[str] = []
    current: list[str] = []
    for ch in source:
        if ch in _TOKEN_SEPARATORS:
            if current:
                tokens.append("".join(current))
                current.clear()
        else:
            current.append(ch)
    if current:
        tokens.append("".join(current))
    return tokens


def _matching_cue(text: str, topic: _Topic) -> str:
    return next((cue for cue in topic.cues if _matches(text, cue)), "")


def _rank_key(item: PeerCandidate) -> tuple[float, str, str]:
    return (-item.score, item.peer_id, item.capability)


def _dynamic_concept_id(capability: str) -> str:
    if capability in _TOPICS:
        return _TOPICS[capability].concept_id
    return "concept_a2a_" + sha256(capability.encode()).hexdigest()[:16]


def _extract_skill_cues(skill: PeerSkill) -> tuple[str, ...]:
    raw_items: list[str] = [skill.id, skill.name, *skill.tags]
    for source in (skill.name, *skill.tags, skill.description[:120]):
        if not source:
            continue
        for token in _split_tokens(source):
            cleaned = token.strip().casefold()
            if not cleaned:
                continue
            if cleaned.isascii():
                if len(cleaned) >= 3 and cleaned not in _ASCII_STOPWORDS:
                    raw_items.append(cleaned)
            elif len(cleaned) >= 2:
                raw_items.append(cleaned)
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        candidate = item.strip().casefold()
        if not candidate or candidate in seen:
            continue
        if candidate.isascii() and len(candidate) < 2:
            continue
        seen.add(candidate)
        normalized.append(candidate)
    return tuple(normalized[:16])


def _topic_for_capability(capability: str, skill: PeerSkill | None = None) -> _Topic:
    if capability in _TOPICS:
        base = _TOPICS[capability]
        if skill is None:
            return base
        extra = tuple(cue for cue in _extract_skill_cues(skill) if cue not in base.cues)
        return _Topic(base.concept_id, base.title, (*base.cues, *extra))
    title = (skill.name if skill and skill.name else capability)
    cues = _extract_skill_cues(skill) if skill is not None else (capability.casefold(),)
    return _Topic(_dynamic_concept_id(capability), title, cues or (capability.casefold(),))


def _skill_map(profile: PeerProfile) -> dict[str, PeerSkill]:
    return {skill.id: skill for skill in profile.skills if is_valid_peer_capability(skill.id)}


class PeerDirectory:
    """Combine live room membership and A2A peers with local, outcome-based reputation."""

    def __init__(self, store: GraphStore, *, room_key: str = "") -> None:
        self._store = store
        self._writes = RLock()
        self._room = sha256(room_key.encode()).hexdigest() if room_key else ""
        self._node_prefix = f"{_NODE_PREFIX}{self._room}_" if self._room else _NODE_PREFIX

    def _stored_peer_id(self, peer_id: str) -> str:
        return f"{self._room}:{peer_id}" if self._room else peer_id

    def _node_id(self, peer_id: str) -> str:
        return self._node_prefix + sha256(peer_id.encode()).hexdigest()

    def discover(
        self, profiles: Iterable[PeerProfile], observations: Iterable[PeerObservation] = (),
    ) -> list[PeerProfile]:
        cards = {card.peer_id: card for card in profiles}
        return self._recognized(cards.values(), self._reputations(cards, observations))

    def reputation_snapshot(
        self, profiles: Iterable[PeerProfile], observations: Iterable[PeerObservation] = (),
    ) -> dict[str, list[PeerCapabilityReputation]]:
        """Expose per-peer, per-capability local trust scores and provenance for UI display."""
        cards = {card.peer_id: card for card in profiles}
        if not cards:
            return {}
        reputation = self._reputations(cards, observations)
        recognized = {card.peer_id: card for card in self._recognized(cards.values(), reputation)}
        result: dict[str, list[PeerCapabilityReputation]] = {}
        for peer_id, original in cards.items():
            card = recognized.get(peer_id, original)
            skills = _skill_map(original)
            declared_builtin = set(original.capabilities).intersection(_TOPICS)
            if not declared_builtin and original.title.strip():
                title_lower = original.title.strip().casefold()
                declared_builtin = {cap for cap, topic in _TOPICS.items() if _matching_cue(title_lower, topic)}
            caps = list(card.capabilities)
            for (rep_peer, cap) in reputation:
                if rep_peer == peer_id and cap not in caps:
                    caps.append(cap)
            entries: list[PeerCapabilityReputation] = []
            for cap in caps:
                trust = reputation.get((peer_id, cap), _Reputation())
                skill = skills.get(cap)
                if original.protocol == "a2a" or cap in skills:
                    source = "a2a"
                elif cap in declared_builtin:
                    source = "declared"
                else:
                    source = "observed"
                entries.append(
                    PeerCapabilityReputation(
                        capability=cap,
                        label=peer_capability_label(cap, skill.name if skill else ""),
                        weight=trust.weight,
                        verified_count=trust.verified_count,
                        success_streak=trust.success_streak,
                        source=source,
                        last_outcome_at=trust.last_outcome_at,
                    ),
                )
            entries.sort(key=lambda item: (-item.weight, -item.verified_count, item.capability))
            result[peer_id] = entries
        return result

    def rank(
        self, query: str, profiles: Iterable[PeerProfile], observations: Iterable[PeerObservation] = (),
        *, limit: int = 5,
    ) -> list[PeerCandidate]:
        """Rank each relevant capability separately and keep a bounded shortlist."""
        if not query.strip() or limit <= 0:
            return []
        query = query.casefold()
        cards = {card.peer_id: card for card in profiles}
        builtin_matches = {cap: _matching_cue(query, topic) for cap, topic in _TOPICS.items()}
        skill_matches: dict[tuple[str, str], str] = {}
        for card in cards.values():
            for skill in card.skills:
                if not is_valid_peer_capability(skill.id):
                    continue
                topic = _topic_for_capability(skill.id, skill)
                cue = _matching_cue(query, topic)
                if cue:
                    skill_matches[(card.peer_id, skill.id)] = cue
        has_topic = any(builtin_matches.values()) or bool(skill_matches)
        named_ids = {
            card.peer_id for card in cards.values()
            if any(
                _matches(query, label.casefold())
                for label in (card.name.strip(), card.peer_id)
                if label and (not label.isascii() or len(label) >= 2)
            )
        }
        if named_ids or not has_topic:
            cards = {peer_id: cards[peer_id] for peer_id in named_ids}
        reputation = self._reputations(cards, observations)
        candidates: dict[str, list[PeerCandidate]] = {}
        for card in self._recognized(cards.values(), reputation):
            named = card.peer_id in named_ids
            skills = _skill_map(card)
            for capability in card.capabilities:
                cue = skill_matches.get((card.peer_id, capability)) or builtin_matches.get(capability, "")
                if has_topic and not cue and not named:
                    continue
                trust = reputation.get((card.peer_id, capability), _Reputation())
                relevance = 1.0 if cue else 0.7
                match = f"点名「{card.name}」" if named else f"命中「{cue}」"
                label = peer_capability_label(capability, skills[capability].name if capability in skills else "")
                reason = (
                    f"{match}，{label}已验证 {trust.verified_count} 次，"
                    f"本地口碑 {trust.weight:.2f}"
                )
                score = round(0.7 * relevance + 0.3 * trust.weight, 4)
                candidates.setdefault(capability, []).append(
                    PeerCandidate(card, capability, score, trust.weight, reason, relevance),
                )

        if named_ids:
            sorted_candidates = sorted((item for items in candidates.values() for item in items), key=_rank_key)
            representatives = {}
            for item in sorted_candidates:
                representatives.setdefault(item.peer_id, item)
            primary = list(representatives.values())[:_MAX_RANKED]
            rest = [item for item in sorted_candidates if item not in primary]
            return sorted([*primary, *rest[:_MAX_RANKED - len(primary)]], key=_rank_key)
        per_capability = [sorted(items, key=_rank_key)[:limit] for items in candidates.values()]
        first_choices = [items[0] for items in per_capability]
        alternatives = sorted((item for items in per_capability for item in items[1:]), key=_rank_key)
        return sorted([*first_choices, *alternatives[:_MAX_RANKED - len(first_choices)]], key=_rank_key)

    def directory_roster(
        self, profiles: Iterable[PeerProfile], observations: Iterable[PeerObservation] = (),
        *, limit: int = _MAX_RANKED,
    ) -> list[PeerCandidate]:
        """Return every currently online recognized peer with its top local reputation (no keyword filtering)."""
        if limit <= 0:
            return []
        cards = {card.peer_id: card for card in profiles}
        if not cards:
            return []
        reputation = self._reputations(cards, observations)
        entries: list[PeerCandidate] = []
        for card in self._recognized(cards.values(), reputation):
            skills = _skill_map(card)
            best_for_peer: PeerCandidate | None = None
            for capability in card.capabilities:
                trust = reputation.get((card.peer_id, capability), _Reputation())
                label = peer_capability_label(capability, skills[capability].name if capability in skills else "")
                reason = f"当前在线同伴，擅长「{label}」，已验证 {trust.verified_count} 次，本地口碑 {trust.weight:.2f}"
                candidate = PeerCandidate(card, capability, round(0.5 * trust.weight, 4), trust.weight, reason, 0.5)
                if best_for_peer is None or _rank_key(candidate) < _rank_key(best_for_peer):
                    best_for_peer = candidate
            if best_for_peer is not None:
                entries.append(best_for_peer)
        entries.sort(key=_rank_key)
        return entries[:limit]

    def archive(self, profiles: Iterable[PeerProfile], observations: Iterable[PeerObservation]) -> int:
        """Persist verified observations and project recognized peers into the graph."""
        cards = {card.peer_id: card for card in profiles}
        with self._writes:
            self._store.record_peer_outcomes([
                (replace(item, peer_id=self._stored_peer_id(item.peer_id)), True) for item in self._valid(observations)
            ])
            reputation = self._reputations(cards)
            recognized = self._recognized(cards.values(), reputation)
            links = self._archived_links()
            now = utc_now_iso()
            for card in recognized:
                node_id = self._node_id(card.peer_id)
                skills = _skill_map(card)
                self._archive_card(card, node_id, skills)
                for capability in card.capabilities:
                    topic = _topic_for_capability(capability, skills.get(capability))
                    if not self._ensure_concept(topic):
                        continue
                    key = (topic.concept_id, node_id)
                    trust = reputation.get((card.peer_id, capability), _Reputation())
                    edge = self._archive_link(links.get(key), node_id, capability, topic, trust, now)
                    links[key] = edge

            cutoff = _time(now) - _IDLE_LIMIT
            for link in links.values():
                if link.is_live and link.weight < _WEAK_WEIGHT and _time(link.last_fired_at or link.valid_from) <= cutoff:
                    self._store.upsert_synapse(replace(link, status=SynapseStatus.EXPIRED, valid_until=now))
            return len(recognized)

    def record_outcome(self, peer_id: str, capability: str, verified: bool, *, outcome_id: str) -> None:
        """Record a verified delivery or an objective failure and refresh its existing edge."""
        if (
            not peer_id.strip() or not outcome_id.strip()
            or not is_valid_peer_capability(capability) or not isinstance(verified, bool)
        ):
            raise ValueError("peer outcomes require a peer, unique outcome ID, supported capability and boolean result")

        with self._writes:
            observation = PeerObservation(self._stored_peer_id(peer_id), outcome_id, capability, utc_now_iso())
            self._store.record_peer_outcomes([(observation, verified)])
            node_id = self._node_id(peer_id)
            concept_id = _dynamic_concept_id(capability)
            links = self._store.get_adjacent_synapses([node_id], limit_per_direction=max(len(_TOPICS), 24))
            edge = next((
                link for link in links
                if link.edge_id.startswith(PEER_EDGE_ID_PREFIX) and link.to_id == node_id and link.from_id == concept_id
            ), None)
            if edge is not None:
                trust = self._reputations([peer_id]).get((peer_id, capability))
                if trust is not None:
                    self._write_link(edge, trust)

    @staticmethod
    def _recognized(
        profiles: Iterable[PeerProfile], reputation: dict[tuple[str, str], _Reputation],
    ) -> list[PeerProfile]:
        recognized = []
        for profile in sorted(profiles, key=lambda card: card.peer_id):
            title = profile.title.strip().casefold()
            if profile.protocol == "a2a" or profile.skills:
                declared = {cap for cap in profile.capabilities if is_valid_peer_capability(cap)}
                declared |= {skill.id for skill in profile.skills if is_valid_peer_capability(skill.id)}
                if not declared and title:
                    declared = {cap for cap, topic in _TOPICS.items() if _matching_cue(title, topic)}
            else:
                declared = set(profile.capabilities).intersection(_TOPICS)
                if not declared:
                    declared = {cap for cap, topic in _TOPICS.items() if _matching_cue(title, topic)}
            demonstrated = {
                cap for cap in PEER_CAPABILITIES
                if reputation.get((profile.peer_id, cap), _Reputation()).verified_count >= _DISCOVERY_COUNT
            }
            if title or declared or demonstrated:
                recognized.append(replace(profile, capabilities=tuple(sorted(declared | demonstrated))))
        return recognized

    @staticmethod
    def _valid(observations: Iterable[PeerObservation]) -> Iterable[PeerObservation]:
        for item in observations:
            if not item.peer_id or not item.observation_id or not is_valid_peer_capability(item.capability):
                continue
            try:
                _time(item.observed_at)
            except (TypeError, ValueError):
                continue
            yield item

    def _reputations(
        self, peer_ids: Iterable[str], observations: Iterable[PeerObservation] = (),
    ) -> dict[tuple[str, str], _Reputation]:
        peers = set(peer_ids)
        if not peers:
            return {}
        lookup = {self._stored_peer_id(peer_id): peer_id for peer_id in peers}
        persisted = (
            (replace(item, peer_id=lookup[item.peer_id]), verified)
            for item, verified in self._store.get_peer_outcomes(lookup.keys())
        )
        receipts = {
            (item.peer_id, item.observation_id): (item, verified) for item, verified in persisted
        }
        for item in self._valid(observations):
            if item.peer_id in peers:
                receipts.setdefault((item.peer_id, item.observation_id), (item, True))
        reputation: dict[tuple[str, str], _Reputation] = {}
        ordered = sorted(receipts.values(), key=lambda entry: (_time(entry[0].observed_at), entry[0].observation_id))
        for item, verified in ordered:
            key = (item.peer_id, item.capability)
            reputation.setdefault(key, _Reputation()).observe(item, verified)
        return reputation

    def _archived_links(self) -> dict[tuple[str, str], Synapse]:
        links: dict[tuple[str, str], Synapse] = {}
        for link in self._store.list_synapses(include_expired=True):
            if (not link.edge_id.startswith(PEER_EDGE_ID_PREFIX) or not link.to_id.startswith(self._node_prefix)
                    or len(link.to_id) != len(self._node_prefix) + 64):
                continue
            key = (link.from_id, link.to_id)
            existing = links.get(key)
            if existing is None or (link.is_live, _time(link.valid_from)) > (
                existing.is_live, _time(existing.valid_from)
            ):
                links[key] = link
        return links

    def _archive_card(self, card: PeerProfile, node_id: str, skills: dict[str, PeerSkill]) -> None:
        node = self._store.get_neuron(node_id)
        labels = "、".join(
            peer_capability_label(cap, skills[cap].name if cap in skills else "")
            for cap in card.capabilities
        )
        summary = "，".join(value for value in (card.title, labels) if value) or card.name
        cues = list(dict.fromkeys(
            cue
            for cap in card.capabilities
            for cue in _topic_for_capability(cap, skills.get(cap)).cues
        ))
        updated = Neuron(
            node_id, NeuronType.PEER, card.name, cues, summary,
            activation_count=node.activation_count if node else 0,
            last_activated_at=node.last_activated_at if node else None,
        )
        if updated != node:
            self._store.upsert_neuron(updated)

    def _ensure_concept(self, topic: _Topic) -> bool:
        existing = self._store.get_neuron(topic.concept_id)
        if existing is not None:
            return existing.neuron_type == NeuronType.CONCEPT and existing.retired_at is None
        self._store.upsert_neuron(
            Neuron(topic.concept_id, NeuronType.CONCEPT, topic.title, list(topic.cues), topic.title),
        )
        return True

    def _archive_link(
        self, edge: Synapse | None, node_id: str, capability: str, topic: _Topic, trust: _Reputation, now: str,
    ) -> Synapse:
        if edge is not None and edge.is_live:
            return self._write_link(edge, trust)

        identifier = _edge_id(node_id, capability)
        if edge is not None:
            expired_at = edge.valid_until or edge.valid_from
            if trust.last_verified_at is None or _time(trust.last_verified_at) <= _time(expired_at):
                return edge
            identifier += "_" + sha256(edge.edge_id.encode()).hexdigest()[:16]

        new_edge = Synapse(identifier, topic.concept_id, node_id, valid_from=now)
        return self._write_link(new_edge, trust, new=True)

    def _write_link(self, edge: Synapse, trust: _Reputation, *, new: bool = False) -> Synapse:
        updated = replace(
            edge,
            weight=trust.weight,
            status=SynapseStatus.ACTIVE if trust.verified_count >= _DISCOVERY_COUNT else SynapseStatus.TRIAL,
            success_streak=trust.success_streak,
            last_fired_at=trust.last_outcome_at,
        )
        if new or updated != edge:
            self._store.upsert_synapse(updated)
        return updated
