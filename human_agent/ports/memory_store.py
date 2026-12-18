"""Abstract storage port for HCME v2 (Hippocampal-Cortical Memory Engine)."""

from __future__ import annotations

from collections.abc import Collection
from typing import Protocol

from human_agent.contracts import BiTemporalEdge, MemoryEpisode, MemoryNode, WorkingStateCard


class MemoryEngineStore(Protocol):
    def get_topic_state(self, topic_id: str, *, namespace: str = "global") -> WorkingStateCard | None: ...

    def save_topic_state(self, state: WorkingStateCard, *, namespace: str = "global") -> None: ...

    def list_topics(
        self, project_key: str | None = None, limit: int = 30, *, namespace: str = "global",
    ) -> list[WorkingStateCard]: ...

    def mark_compacted_seq(self, topic_id: str, sequence: int, *, namespace: str = "global") -> None: ...

    def save_episode(self, episode: MemoryEpisode, embedding: bytes | None = None) -> None: ...

    def get_episode(self, episode_id: str, *, namespace: str = "global") -> MemoryEpisode | None: ...

    def get_recall_episodes(
        self, episode_ids: Collection[str], *, project_key: str, namespace: str = "global",
    ) -> dict[str, MemoryEpisode]: ...

    def list_topic_episodes(
        self, topic_id: str, *, after_seq: int = 0, limit: int = 40, namespace: str = "global",
    ) -> list[MemoryEpisode]: ...

    def list_recent_episodes(
        self, *, project_key: str | None = None, max_age_hours: float | None = 96.0, limit: int = 50,
        namespace: str = "global",
    ) -> list[MemoryEpisode]: ...

    def search_episodes_fts(
        self, query: str, limit: int = 30, *, namespace: str = "global",
    ) -> list[MemoryEpisode]: ...

    def list_episode_embeddings(
        self, episode_ids: list[str] | None = None, limit: int = 500, *, namespace: str = "global",
    ) -> dict[str, bytes]: ...

    def touch_episodes(
        self, episode_ids: list[str], *, boost_stability: bool = False, namespace: str = "global",
    ) -> None: ...

    def upsert_node(self, node: MemoryNode, embedding: bytes | None = None) -> None: ...

    def get_node(self, node_id: str, *, namespace: str = "global") -> MemoryNode | None: ...

    def list_nodes(
        self, *, project_key: str | None = None, limit: int = 200, namespace: str = "global",
    ) -> list[MemoryNode]: ...

    def list_node_embeddings(self, limit: int = 500, *, namespace: str = "global") -> dict[str, bytes]: ...

    def touch_nodes(self, node_ids: list[str], *, boost_stability: bool = False, namespace: str = "global") -> None: ...

    def insert_edge(self, edge: BiTemporalEdge) -> None: ...

    def save_fact(
        self, edge: BiTemporalEdge, nodes: list[tuple[MemoryNode, bytes | None]], *, project_key: str | None = None,
    ) -> BiTemporalEdge: ...

    def invalidate_edge(
        self, edge_id: str, *, valid_until: str, superseded_by: str, namespace: str = "global",
    ) -> None: ...

    def invalidate_removed_facts(
        self, *, namespace: str, relation: str, keep_texts: Collection[str], valid_until: str,
    ) -> None: ...

    def list_active_edges(
        self, *, src_id: str | None = None, relation: str | None = None, limit: int = 400, namespace: str = "global",
        project_key: str | None = None,
    ) -> list[BiTemporalEdge]: ...

    def list_adjacent_edges(
        self, node_ids: Collection[str], *, project_key: str, namespace: str = "global", per_direction: int = 8,
    ) -> list[BiTemporalEdge]: ...

    def list_project_facts(
        self, *, project_key: str, namespace: str, active_ids: Collection[str] = (),
        historical_relations: Collection[str] = (), limit: int = 100,
    ) -> list[BiTemporalEdge]: ...

    def list_edges(
        self, *, include_historical: bool = False, limit: int = 100, namespace: str = "global",
    ) -> list[BiTemporalEdge]: ...

    def search_facts(self, query: str, *, namespace: str = "global", limit: int = 30) -> list[BiTemporalEdge]: ...

    def list_embedded_facts(
        self, *, namespace: str = "global", limit: int = 30,
    ) -> list[tuple[BiTemporalEdge, bytes]]: ...

    def close(self) -> None: ...
