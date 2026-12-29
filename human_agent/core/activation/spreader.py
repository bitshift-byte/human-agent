"""HippoRAG-2 / Personalized-PageRank inspired 2-hop spreading activation engine."""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import replace
from collections.abc import Callable, Mapping

from human_agent.contracts import (
    ROUTABLE_ORGAN_STATUSES,
    ActivatedNode,
    DynamicOrganSpec,
    NeuronType,
    OrganLifecycleStatus,
    ActivationTrace,
    Neuron,
    Synapse,
    is_short_ascii_cue,
    short_ascii_cues,
    utc_now_iso,
)
from human_agent.ports import GraphStore


def _char_bigrams(text: str) -> set[str]:
    cleaned = "".join(ch.lower() for ch in text if not ch.isspace())
    if len(cleaned) < 2:
        return {cleaned} if cleaned else set()
    return {cleaned[i : i + 2] for i in range(len(cleaned) - 1)}


class SpreadingActivator:
    """Millisecond-speed pure-math neural activation engine (zero LLM cost)."""

    _MAX_SEEDS = 5
    _CANDIDATE_LIMIT = 16
    _EDGES_PER_DIRECTION = 8

    def __init__(self, damping: float = 0.75, max_hops: int = 2) -> None:
        self._damping = damping
        self._max_hops = max(0, min(max_hops, 2))

    def activate(
        self, store: GraphStore, cue_text: str, top_k: int = 3,
        *, organ_specs: Mapping[str, DynamicOrganSpec] | None = None, local_only: bool = False,
        rank_candidates: Callable[[list[ActivatedNode]], list[ActivatedNode]] | None = None,
    ) -> ActivationTrace:
        organ_specs = organ_specs or {}
        inactive = {organ_id for organ_id, spec in organ_specs.items() if spec.status not in ROUTABLE_ORGAN_STATUSES}
        t0 = time.perf_counter()
        search = getattr(store, "search_local_dendrite_seeds", None) if local_only else store.search_dendrite_seeds
        semantic_hits = search(cue_text, limit=self._CANDIDATE_LIMIT) if search else {}
        def eligible(ids: set[str]) -> dict[str, Neuron]:
            nodes = {n.neuron_id: n for n in store.get_neurons(ids - inactive)
                     if n.retired_at is None and n.neuron_id not in inactive}
            if rank_candidates:
                habits = [ActivatedNode(n, 0.0) for n in nodes.values() if n.neuron_type == NeuronType.HABIT]
                if habits:
                    live = {item.neuron.neuron_id for item in rank_candidates(habits)}
                    for item in habits:
                        key = item.neuron.neuron_id
                        if key not in live:
                            inactive.add(key)
                            nodes.pop(key, None)
            return nodes

        # Disabled habits cannot seed or relay energy, including review-only gap checks.
        neuron_map = eligible(set(semantic_hits))

        # Score exact cues only within the store's indexed candidate set.
        query_lower = cue_text.lower()
        query_bg = _char_bigrams(cue_text)
        short_tokens = short_ascii_cues(query_lower)
        scored_seeds: list[tuple[str, float]] = []
        for neuron_id, neuron in neuron_map.items():
            lexical_score = self._score_dendrite(neuron, query_lower, query_bg, short_tokens)
            score = max(lexical_score, semantic_hits[neuron_id])
            if score >= 0.25:
                scored_seeds.append((neuron_id, min(1.0, score)))
        seeds = sorted(scored_seeds, key=lambda item: (-item[1], item[0]))[: self._MAX_SEEDS]
        seed_ids = [neuron_id for neuron_id, _ in seeds]
        energy: dict[str, float] = defaultdict(float, seeds)
        via_edges: dict[str, list[str]] = defaultdict(list)
        feedback: dict[str, Synapse] = {}
        habit_edges: dict[str, set[str]] = defaultdict(set)

        traversed: set[str] = set()
        frontier = dict(seeds)

        for _ in range(self._max_hops):
            if not frontier:
                break
            synapses = store.get_adjacent_synapses(frontier, limit_per_direction=self._EDGES_PER_DIRECTION)
            neighbor_ids = {node_id for syn in synapses for node_id in (syn.from_id, syn.to_id)}
            neuron_map.update(eligible(neighbor_ids - neuron_map.keys()))
            adj: dict[str, list[tuple[str, Synapse, float]]] = defaultdict(list)
            for syn in synapses:
                if syn.is_habit_feedback:
                    if syn.is_live and syn.from_id in seed_ids:
                        feedback[syn.from_id] = syn
                    continue
                if syn.is_live and syn.from_id in neuron_map and syn.to_id in neuron_map:
                    for endpoint in (syn.from_id, syn.to_id):
                        if neuron_map[endpoint].neuron_type == NeuronType.HABIT:
                            habit_edges[endpoint].add(syn.edge_id)
                    adj[syn.from_id].append((syn.to_id, syn, 1.0))
                    adj[syn.to_id].append((syn.from_id, syn, 0.65))

            next_frontier: dict[str, float] = defaultdict(float)
            for nid, cur_e in frontier.items():
                if cur_e < 0.08:
                    continue
                for target_id, syn, dir_factor in adj.get(nid, []):
                    transmitted = cur_e * syn.weight * self._damping * dir_factor
                    if transmitted > 0.08:
                        traversed.add(syn.edge_id)
                        if transmitted > energy[target_id]:
                            energy[target_id] = min(1.25, energy[target_id] + transmitted)
                            next_frontier[target_id] = transmitted
                        else:
                            energy[target_id] = min(1.25, energy[target_id] + transmitted * 0.45)
                        for prev_edge in via_edges[nid]:
                            if prev_edge not in via_edges[target_id]:
                                via_edges[target_id].append(prev_edge)
                        if syn.edge_id not in via_edges[target_id]:
                            via_edges[target_id].append(syn.edge_id)
            frontier = next_frontier

        # Only the applied habit receives credit. Shared concepts can spread energy,
        # but must not pass a different habit's reward or penalty along that path.
        for nid, own_edges in habit_edges.items():
            via_edges[nid] = [edge for edge in via_edges[nid] if edge in own_edges]
        for nid, syn in feedback.items():
            energy[nid] = min(1.25, energy[nid] * (1.0 + syn.weight - Synapse.TRIAL_HABIT_WEIGHT))
            via_edges[nid].append(syn.edge_id)

        for organ_id, spec in organ_specs.items():
            graph_energy = energy.get(organ_id, 0.0)
            if spec.status == OrganLifecycleStatus.TRIAL and graph_energy >= 0.35:
                energy[organ_id] = min(1.25, graph_energy + 0.15 / (1 + spec.total_runs))

        ranked = sorted(
            ((nid, val) for nid, val in energy.items() if val >= 0.18 and nid in neuron_map),
            key=lambda item: (-item[1], item[0]),
        )[: self._CANDIDATE_LIMIT]

        top_nodes = [
            ActivatedNode(
                neuron=neuron_map[nid],
                energy=val,
                via_edges=via_edges.get(nid, []),
            )
            for nid, val in ranked
        ]

        if rank_candidates and top_k > 0 and any(n.neuron.neuron_type == NeuronType.HABIT for n in top_nodes):
            top_nodes = rank_candidates(top_nodes)
        top_nodes = top_nodes[:max(0, min(top_k, 3))]
        if top_nodes:
            store.record_activation([item.neuron.neuron_id for item in top_nodes], utc_now_iso())

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return ActivationTrace(
            cue_text=cue_text,
            seed_ids=seed_ids,
            top_nodes=top_nodes,
            traversed_edges=sorted(traversed),
            elapsed_ms=elapsed_ms,
            organ_energies={nid: value for nid, value in energy.items() if neuron_map[nid].neuron_type == NeuronType.ORGAN},
        )

    @staticmethod
    def _score_dendrite(neuron: Neuron, query_lower: str, query_bg: set[str], short_tokens: set[str]) -> float:
        best = 0.0
        for cue in neuron.trigger_cues:
            c_low = cue.lower().strip()
            if not c_low:
                continue
            if is_short_ascii_cue(c_low) and c_low not in short_tokens:
                continue
            if c_low in query_lower:
                best = max(best, 1.0)
            elif query_bg:
                c_bg = _char_bigrams(c_low)
                if c_bg:
                    overlap = len(query_bg & c_bg) / len(c_bg)
                    if overlap >= 0.5:
                        best = max(best, overlap * 0.75)

        title_low = neuron.title.lower()
        if title_low and title_low in query_lower and (not is_short_ascii_cue(title_low) or title_low in short_tokens):
            best = max(best, 0.85)
        return best

    def associate(self, store: GraphStore, trace: ActivationTrace, links: list[dict], *,
                  rank_candidates=None) -> ActivationTrace:
        """One scoped hop after topic routing. Never add session links to the shared graph."""
        concepts = {a.neuron.neuron_id: a.energy for a in trace.top_nodes
                    if a.neuron.neuron_type == NeuronType.CONCEPT}
        selected = {a.neuron.neuron_id for a in trace.top_nodes}
        scores = {}
        for link in links:
            concept, habit = link["concept"], link["habit"]
            if concept in concepts and habit not in selected:
                weight = min(0.84, 0.5 + 0.05 * len(set(link["support"])))
                scores[habit] = max(scores.get(habit, 0), concepts[concept] * weight * self._damping)
        if not scores:
            return trace
        candidates = list(trace.top_nodes)
        for neuron in store.get_neurons(set(scores)):
            if neuron.neuron_type != NeuronType.HABIT or neuron.retired_at:
                continue
            edges = [s.edge_id for s in store.get_adjacent_synapses([neuron.neuron_id], limit_per_direction=8)
                     if s.is_habit_feedback and s.is_live]
            # A connected habit may not have a self-feedback edge. Never attribute
            # this scoped lookup to one of its unrelated concept or specialist edges.
            if scores[neuron.neuron_id] >= 0.18:
                candidates.append(ActivatedNode(neuron, scores[neuron.neuron_id], via_edges=edges))
        candidates.sort(key=lambda n: (-n.energy, n.neuron.neuron_id))
        ranked = rank_candidates(candidates) if rank_candidates else candidates
        # Do not displace a concept or specialist, only fill spare slots or re-rank habits.
        mandatory = [n for n in trace.top_nodes if n.neuron.neuron_type != NeuronType.HABIT]
        kept = [n for n in ranked if n.neuron.neuron_type == NeuronType.HABIT][:3-len(mandatory)]
        nodes = [n for n in ranked if n in mandatory or n in kept]
        added = [n.neuron.neuron_id for n in nodes if n.neuron.neuron_id not in selected]
        if not added:
            return trace
        store.record_activation(added, utc_now_iso())
        return replace(trace, top_nodes=nodes)
