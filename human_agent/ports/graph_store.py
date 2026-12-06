"""Abstract GraphStore socket protocol."""

from __future__ import annotations

from collections.abc import Collection
from typing import Protocol, runtime_checkable

from human_agent.contracts import Neuron, PeerObservation, Synapse


@runtime_checkable
class GraphStore(Protocol):
    def upsert_neuron(self, neuron: Neuron) -> None: ...

    def get_neuron(self, neuron_id: str) -> Neuron | None: ...

    def get_neurons(self, neuron_ids: Collection[str]) -> list[Neuron]:
        """Fetch active neurons for the given IDs."""
        ...

    def list_neurons(self) -> list[Neuron]: ...

    def upsert_synapse(self, synapse: Synapse) -> None: ...

    def list_synapses(self, include_expired: bool = False) -> list[Synapse]: ...

    def get_synapses(self, edge_ids: Collection[str]) -> list[Synapse]:
        """Fetch connections whose validity has not ended."""
        ...

    def get_adjacent_synapses(
        self, neuron_ids: Collection[str], *, limit_per_direction: int,
    ) -> list[Synapse]:
        """Fetch the strongest live edges per endpoint and direction."""
        ...

    def record_peer_outcomes(self, outcomes: Collection[tuple[PeerObservation, bool]]) -> None:
        """Commit objective peer outcomes once per peer and observation ID."""
        ...

    def get_peer_outcomes(self, peer_ids: Collection[str]) -> list[tuple[PeerObservation, bool]]:
        """Read the durable outcome receipts for these peers."""
        ...

    def replace_habit(
        self, neuron: Neuron, synapses: list[Synapse], replaced_at: str,
    ) -> tuple[Neuron, list[Synapse], list[Synapse]]:
        """Save a taught habit and retire its topic's prior habits atomically.

        Return the persisted habit, edges added and edges expired. Reuse an
        existing active habit when the taught topic and rule are unchanged.
        """
        ...

    def get_sleep_checkpoint(self, batch_key: str) -> set[str] | None:
        """Return the inserted IDs when this batch has already committed."""
        ...

    def insert_sleep_habits(self, habits: list[tuple[Neuron, list[Synapse]]], batch_key: str) -> set[str]:
        """Insert novel inferred habits in one transaction and return their IDs.

        Existing topics and rules take precedence. Store the batch receipt with the inserted rows.
        """
        ...

    def forget_habit(self, neuron_id: str, expired_at: str) -> tuple[Neuron | None, list[Synapse]]:
        """Retire an active habit by ID, retaining it and its expired edges for history."""
        ...

    def expire_topic_habits(self, topic_key: str, except_neuron_id: str, expired_at: str) -> list[Synapse]: ...

    def record_activation(self, neuron_ids: list[str], activated_at: str) -> None: ...

    def search_dendrite_seeds(self, cue_text: str, limit: int = 5) -> dict[str, float]: ...
