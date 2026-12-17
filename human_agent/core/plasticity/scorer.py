"""Hebbian + Kairos validation-gated synaptic plasticity & Graphiti temporal habit replacement."""

from __future__ import annotations

import uuid

from human_agent.contracts import (
    DYNAMIC_ORGAN_EDGE_PREFIX,
    LearnedHabitSpec,
    Neuron,
    NeuronType,
    PEER_EDGE_ID_PREFIX,
    CLI_PROFILE_EDGE_PREFIXES,
    Synapse,
    SynapseStatus,
    utc_now_iso,
)
from human_agent.ports import GraphStore


class SynapticPlasticity:
    """Updates synaptic weights deterministically based on objective task outcomes."""

    REWARD_DELTA = 0.08
    PENALTY_DELTA = 0.25
    PROMOTE_STREAK = 2
    PRUNE_THRESHOLD = 0.16

    def apply_outcome(self, store: GraphStore, edge_ids: list[str], success: bool) -> list[Synapse]:
        if not edge_ids:
            return []

        now = utc_now_iso()
        updated: list[Synapse] = []

        for syn in store.get_synapses(edge_ids):
            if syn.edge_id.startswith((PEER_EDGE_ID_PREFIX, DYNAMIC_ORGAN_EDGE_PREFIX, *CLI_PROFILE_EDGE_PREFIXES)):
                continue
            if success:
                syn.weight = round(min(1.0, syn.weight + self.REWARD_DELTA), 4)
                syn.success_streak += 1
                syn.last_fired_at = now
                if syn.status == SynapseStatus.TRIAL and syn.success_streak >= self.PROMOTE_STREAK:
                    syn.status = SynapseStatus.ACTIVE
            else:
                syn.weight = round(max(0.0, syn.weight - self.PENALTY_DELTA), 4)
                syn.success_streak = 0
                syn.last_fired_at = now
                # Trial memories fail fast on first objective error; weak synapses expire immediately.
                if syn.status == SynapseStatus.TRIAL or syn.weight <= self.PRUNE_THRESHOLD:
                    syn.status = SynapseStatus.EXPIRED
                    syn.valid_until = now

            store.upsert_synapse(syn)
            updated.append(syn)

        return updated

    def encode_new_habit(
        self,
        store: GraphStore,
        spec: LearnedHabitSpec,
        anchor_concept_id: str | None = None,
    ) -> tuple[Neuron, list[Synapse], list[Synapse]]:
        """Create a trial habit neuron, expire conflicting old habits on the same topic_key, and wire synapses."""
        now = utc_now_iso()
        neuron, connections = self._prepare_habit(store, spec, anchor_concept_id, now)
        return store.replace_habit(neuron, connections, now)

    def insert_distilled_habits(
        self, store: GraphStore, proposals: list[tuple[LearnedHabitSpec, str | None]], batch_key: str,
        *, scheduled_night: str | None = None,
    ) -> set[str]:
        """Save inferred habits while preserving active and historical preferences."""
        now = utc_now_iso()
        prepared = [self._prepare_habit(store, spec, anchor_id, now) for spec, anchor_id in proposals]
        for _, links in prepared:
            for link in links:
                link.last_decay_night = scheduled_night
        return store.insert_sleep_habits(prepared, batch_key)

    @staticmethod
    def _prepare_habit(
        store: GraphStore, spec: LearnedHabitSpec, anchor_concept_id: str | None, now: str,
    ) -> tuple[Neuron, list[Synapse]]:
        habit_id = f"habit_{spec.topic_key}_{uuid.uuid4().hex[:12]}"
        neuron = Neuron(
            neuron_id=habit_id,
            neuron_type=NeuronType.HABIT,
            title=spec.title,
            trigger_cues=spec.trigger_cues,
            core_summary=spec.core_summary,
            topic_key=spec.topic_key,
            last_activated_at=now,
        )
        connections: list[Synapse] = []
        anchor = store.get_neuron(anchor_concept_id) if anchor_concept_id else None
        if anchor and anchor.retired_at is None and not (
            anchor.neuron_type == NeuronType.HABIT and anchor.topic_key == spec.topic_key
        ):
            s1 = Synapse(
                edge_id=f"syn_{anchor_concept_id}_to_{habit_id}",
                from_id=anchor_concept_id,
                to_id=habit_id,
                weight=Synapse.TRIAL_HABIT_WEIGHT,
                status=SynapseStatus.TRIAL,
                valid_from=now,
            )
            connections.append(s1)

        organ = store.get_neuron(spec.linked_organ_id) if spec.linked_organ_id else None
        if organ and organ.retired_at is None:
            s2 = Synapse(
                edge_id=f"syn_{habit_id}_to_{spec.linked_organ_id}",
                from_id=habit_id,
                to_id=spec.linked_organ_id,
                weight=Synapse.TRIAL_HABIT_WEIGHT,
                status=SynapseStatus.TRIAL,
                valid_from=now,
            )
            connections.append(s2)

        if not connections:
            connections.append(Synapse.habit_feedback(habit_id))
        return neuron, connections
