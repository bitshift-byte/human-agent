"""Recognize peers from live cards and verified activity in the shared space."""

from __future__ import annotations

import re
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
    PeerObservation,
    PeerProfile,
    Synapse,
    SynapseStatus,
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
    return f"syn_{peer_node_id}_{capability}"


def _matches(text: str, cue: str) -> bool:
    if not cue:
        return False
    if cue.isascii():
        return re.search(rf"(?<![a-z0-9_]){re.escape(cue)}(?![a-z0-9_])", text) is not None
    return cue in text


def _matching_cue(text: str, topic: _Topic) -> str:
    return next((cue for cue in topic.cues if _matches(text, cue)), "")


def _rank_key(item: PeerCandidate) -> tuple[float, str, str]:
    return (-item.score, item.peer_id, item.capability)


class PeerDirectory:
    """Combine live room membership with local, outcome-based peer reputation."""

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

    def rank(
        self, query: str, profiles: Iterable[PeerProfile], observations: Iterable[PeerObservation] = (),
        *, limit: int = 5,
    ) -> list[PeerCandidate]:
        """Rank each relevant capability separately and keep a bounded shortlist."""
        if not query.strip() or limit <= 0:
            return []
        query = query.casefold()
        cards = {card.peer_id: card for card in profiles}
        matches = {cap: _matching_cue(query, topic) for cap, topic in _TOPICS.items()}
        has_topic = any(matches.values())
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
            for capability in card.capabilities:
                cue = matches[capability]
                if has_topic and not cue and not named:
                    continue
                trust = reputation.get((card.peer_id, capability), _Reputation())
                relevance = 1.0 if cue else 0.7
                match = f"点名「{card.name}」" if named else f"命中「{cue}」"
                reason = (
                    f"{match}，{PEER_CAPABILITY_LABELS[capability]}已验证 {trust.verified_count} 次，"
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
                self._archive_card(card, node_id)
                for capability in card.capabilities:
                    topic = _TOPICS[capability]
                    if not self._ensure_concept(topic):
                        continue
                    key = (topic.concept_id, node_id)
                    trust = reputation.get((card.peer_id, capability), _Reputation())
                    edge = self._archive_link(links.get(key), node_id, capability, trust, now)
                    links[key] = edge

            cutoff = _time(now) - _IDLE_LIMIT
            for link in links.values():
                if link.is_live and link.weight < _WEAK_WEIGHT and _time(link.last_fired_at or link.valid_from) <= cutoff:
                    self._store.upsert_synapse(replace(link, status=SynapseStatus.EXPIRED, valid_until=now))
            return len(recognized)

    def record_outcome(self, peer_id: str, capability: str, verified: bool, *, outcome_id: str) -> None:
        """Record a verified delivery or an objective failure and refresh its existing edge."""
        if not peer_id.strip() or not outcome_id.strip() or capability not in _TOPICS or not isinstance(verified, bool):
            raise ValueError("peer outcomes require a peer, unique outcome ID, supported capability and boolean result")

        with self._writes:
            observation = PeerObservation(self._stored_peer_id(peer_id), outcome_id, capability, utc_now_iso())
            self._store.record_peer_outcomes([(observation, verified)])
            node_id = self._node_id(peer_id)
            concept_id = _TOPICS[capability].concept_id
            links = self._store.get_adjacent_synapses([node_id], limit_per_direction=len(_TOPICS))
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
            if not item.peer_id or not item.observation_id or item.capability not in _TOPICS:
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

    def _archive_card(self, card: PeerProfile, node_id: str) -> None:
        node = self._store.get_neuron(node_id)
        labels = "、".join(PEER_CAPABILITY_LABELS[cap] for cap in card.capabilities)
        summary = "，".join(value for value in (card.title, labels) if value) or card.name
        cues = list(dict.fromkeys(cue for cap in card.capabilities for cue in _TOPICS[cap].cues))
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
        self, edge: Synapse | None, node_id: str, capability: str, trust: _Reputation, now: str,
    ) -> Synapse:
        if edge is not None and edge.is_live:
            return self._write_link(edge, trust)

        identifier = _edge_id(node_id, capability)
        if edge is not None:
            expired_at = edge.valid_until or edge.valid_from
            if trust.last_verified_at is None or _time(trust.last_verified_at) <= _time(expired_at):
                return edge
            identifier += "_" + sha256(edge.edge_id.encode()).hexdigest()[:16]

        new_edge = Synapse(identifier, _TOPICS[capability].concept_id, node_id, valid_from=now)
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
