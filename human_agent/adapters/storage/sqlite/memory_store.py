"""SQLite adapter for HCME v2 (single-file WAL + FTS5 + bi-temporal graph)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from human_agent.contracts import (
    BiTemporalEdge,
    MemoryEpisode,
    MemoryNode,
    WorkingStateCard,
    cjk_fts_tokens,
    utc_now_iso,
)

_MEMORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_topics (
    topic_id TEXT PRIMARY KEY,
    project_key TEXT NOT NULL DEFAULT 'default',
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    working_state_json TEXT NOT NULL,
    last_compacted_seq INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    namespace TEXT NOT NULL DEFAULT 'global'
);

CREATE TABLE IF NOT EXISTS memory_episodes (
    episode_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    project_key TEXT NOT NULL DEFAULT 'default',
    sequence INTEGER NOT NULL,
    user_text TEXT NOT NULL,
    assistant_text TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    artifact_paths_json TEXT NOT NULL DEFAULT '[]',
    importance REAL NOT NULL DEFAULT 0.5,
    stability_hours REAL NOT NULL DEFAULT 72.0,
    access_count INTEGER NOT NULL DEFAULT 0,
    last_accessed_at TEXT,
    embedding BLOB,
    created_at TEXT NOT NULL,
    namespace TEXT NOT NULL DEFAULT 'global'
);

CREATE VIRTUAL TABLE IF NOT EXISTS memory_episodes_fts USING fts5(
    episode_id UNINDEXED,
    title_tokens,
    body_tokens,
    artifact_tokens
);

CREATE TABLE IF NOT EXISTS memory_nodes (
    node_id TEXT PRIMARY KEY,
    node_type TEXT NOT NULL,
    project_key TEXT NOT NULL DEFAULT 'global',
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    pinned INTEGER NOT NULL DEFAULT 0,
    stability_hours REAL NOT NULL DEFAULT 168.0,
    access_count INTEGER NOT NULL DEFAULT 0,
    last_accessed_at TEXT,
    embedding BLOB,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    namespace TEXT NOT NULL DEFAULT 'global'
);

CREATE TABLE IF NOT EXISTS memory_edges (
    edge_id TEXT PRIMARY KEY,
    src_id TEXT NOT NULL,
    relation TEXT NOT NULL,
    dst_id TEXT NOT NULL,
    fact_text TEXT NOT NULL,
    source_episode_id TEXT,
    confidence REAL NOT NULL DEFAULT 0.8,
    weight REAL NOT NULL DEFAULT 0.5,
    valid_from TEXT NOT NULL,
    valid_until TEXT,
    superseded_by TEXT,
    recorded_at TEXT NOT NULL,
    namespace TEXT NOT NULL DEFAULT 'global'
);
"""

_NAMESPACE_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_mem_topics_scope_time ON memory_topics(namespace, updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_mem_episodes_scope_time ON memory_episodes(namespace, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_mem_episodes_scope_project ON memory_episodes(namespace, project_key, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_mem_episodes_scope_topic ON memory_episodes(namespace, topic_id, sequence)",
    "CREATE INDEX IF NOT EXISTS idx_mem_nodes_scope_time ON memory_nodes(namespace, updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_mem_edges_scope_time ON memory_edges(namespace, recorded_at)",
    """CREATE INDEX IF NOT EXISTS idx_mem_edges_scope_active ON memory_edges(namespace, src_id, relation)
       WHERE valid_until IS NULL""",
)


def _stored_id(namespace: str, identifier: str) -> str:
    # Keep legacy global primary keys and use a separate physical key for
    # each scoped identifier without rebuilding tables or the FTS index.
    return identifier if namespace == "global" else f"\x1f{len(namespace)}:{namespace}{identifier}"


def _logical_id(namespace: str, identifier: str) -> str:
    return identifier.removeprefix(_stored_id(namespace, ""))


def _query_tokens(query: str) -> list[str]:
    return list(dict.fromkeys(cjk_fts_tokens(query.casefold())))[:16]


def _token_hits(text: str, query_tokens: str, pretokenized: bool) -> int:
    if not query_tokens:
        return 0
    source = text.split() if pretokenized else cjk_fts_tokens(text.casefold())
    return len(set(source).intersection(query_tokens.split()))


def _episode_from_row(row: sqlite3.Row) -> MemoryEpisode:
    return MemoryEpisode(
        episode_id=_logical_id(row["namespace"], row["episode_id"]),
        session_id=row["session_id"],
        topic_id=row["topic_id"],
        project_key=row["project_key"],
        sequence=int(row["sequence"]),
        user_text=row["user_text"],
        assistant_text=row["assistant_text"],
        summary=row["summary"],
        artifact_paths=list(json.loads(row["artifact_paths_json"] or "[]")),
        importance=float(row["importance"]),
        stability_hours=float(row["stability_hours"]),
        access_count=int(row["access_count"]),
        last_accessed_at=row["last_accessed_at"],
        created_at=row["created_at"],
        namespace=row["namespace"],
    )


def _node_from_row(row: sqlite3.Row) -> MemoryNode:
    return MemoryNode(
        node_id=_logical_id(row["namespace"], row["node_id"]),
        node_type=row["node_type"],
        project_key=row["project_key"],
        title=row["title"],
        summary=row["summary"],
        pinned=bool(row["pinned"]),
        stability_hours=float(row["stability_hours"]),
        access_count=int(row["access_count"]),
        last_accessed_at=row["last_accessed_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        namespace=row["namespace"],
    )


def _edge_from_row(row: sqlite3.Row) -> BiTemporalEdge:
    return BiTemporalEdge(
        edge_id=_logical_id(row["namespace"], row["edge_id"]),
        src_id=row["src_id"],
        relation=row["relation"],
        dst_id=row["dst_id"],
        fact_text=row["fact_text"],
        source_episode_id=row["source_episode_id"],
        confidence=float(row["confidence"]),
        weight=float(row["weight"]),
        valid_from=row["valid_from"],
        valid_until=row["valid_until"],
        superseded_by=row["superseded_by"],
        recorded_at=row["recorded_at"],
        namespace=row["namespace"],
    )


class SQLiteMemoryStore:
    """Single-file SQLite WAL store for HCME v2 topics, episodes, FTS5, and bi-temporal graph."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.create_function("memory_token_hits", 3, _token_hits, deterministic=True)
        self._lock = RLock()
        with self._lock, self._conn:
            if self._db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_MEMORY_SCHEMA)
            # Serialize the schema check and ALTERs when two stores open one DB.
            self._conn.execute("BEGIN IMMEDIATE")
            for table in ("memory_topics", "memory_episodes", "memory_nodes", "memory_edges"):
                columns = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
                if not any(column["name"] == "namespace" for column in columns):
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN namespace TEXT NOT NULL DEFAULT 'global'")
            for statement in _NAMESPACE_INDEXES:
                self._conn.execute(statement)

    def get_topic_state(self, topic_id: str, *, namespace: str = "global") -> WorkingStateCard | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT working_state_json, last_compacted_seq FROM memory_topics WHERE topic_id = ? AND namespace = ?",
                (_stored_id(namespace, topic_id), namespace),
            ).fetchone()
        if row is None:
            return None
        card = WorkingStateCard.from_dict(json.loads(row["working_state_json"]))
        card.last_compacted_seq = max(card.last_compacted_seq, int(row["last_compacted_seq"]))
        return card

    def save_topic_state(self, state: WorkingStateCard, *, namespace: str = "global") -> None:
        now = utc_now_iso()
        state.updated_at = now
        payload = json.dumps(state.to_dict(), ensure_ascii=False)
        with self._lock, self._conn:
            result = self._conn.execute(
                """INSERT INTO memory_topics (
                       topic_id, project_key, title, status, working_state_json, last_compacted_seq, updated_at, namespace
                   ) VALUES (?, ?, ?, 'active', ?, ?, ?, ?)
                   ON CONFLICT (topic_id) DO UPDATE SET
                     project_key = excluded.project_key,
                     title = excluded.title,
                     working_state_json = excluded.working_state_json,
                     last_compacted_seq = excluded.last_compacted_seq,
                     updated_at = excluded.updated_at
                   WHERE memory_topics.namespace = excluded.namespace""",
                (
                    _stored_id(namespace, state.topic_id), state.project_key, state.title or state.topic_id,
                    payload, state.last_compacted_seq, now, namespace,
                ),
            )
            if result.rowcount == 0:
                raise ValueError("记忆主题标识与其他命名空间冲突。")

    def list_topics(
        self, project_key: str | None = None, limit: int = 30, *, namespace: str = "global",
    ) -> list[WorkingStateCard]:
        clauses = ["namespace = ?"]
        params: list[Any] = [namespace]
        if project_key is not None:
            clauses.append("project_key = ?")
            params.append(project_key)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT working_state_json FROM memory_topics WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [WorkingStateCard.from_dict(json.loads(r["working_state_json"])) for r in rows]

    def mark_compacted_seq(self, topic_id: str, sequence: int, *, namespace: str = "global") -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """UPDATE memory_topics SET last_compacted_seq = MAX(last_compacted_seq, ?)
                   WHERE topic_id = ? AND namespace = ?""",
                (sequence, _stored_id(namespace, topic_id), namespace),
            )

    def save_episode(self, episode: MemoryEpisode, embedding: bytes | None = None) -> None:
        stored_id = _stored_id(episode.namespace, episode.episode_id)
        artifacts_json = json.dumps(episode.artifact_paths, ensure_ascii=False)
        title_tokens = " ".join(cjk_fts_tokens((episode.summary or episode.user_text[:80]).casefold()))
        body_tokens = " ".join(cjk_fts_tokens(f"{episode.user_text}\n{episode.assistant_text}".casefold()))
        artifact_tokens = " ".join(cjk_fts_tokens(" ".join(episode.artifact_paths).casefold()))
        with self._lock, self._conn:
            result = self._conn.execute(
                """INSERT INTO memory_episodes (
                       episode_id, session_id, topic_id, project_key, sequence,
                       user_text, assistant_text, summary, artifact_paths_json,
                       importance, stability_hours, access_count, last_accessed_at,
                       embedding, created_at, namespace
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (episode_id) DO UPDATE SET
                       assistant_text = excluded.assistant_text,
                       summary = excluded.summary,
                       artifact_paths_json = excluded.artifact_paths_json,
                       importance = MAX(memory_episodes.importance, excluded.importance),
                       embedding = COALESCE(excluded.embedding, memory_episodes.embedding)
                   WHERE memory_episodes.namespace = excluded.namespace""",
                (
                    stored_id, episode.session_id, episode.topic_id, episode.project_key, episode.sequence,
                    episode.user_text, episode.assistant_text, episode.summary, artifacts_json,
                    episode.importance, episode.stability_hours, episode.access_count, episode.last_accessed_at,
                    embedding, episode.created_at, episode.namespace,
                ),
            )
            if result.rowcount == 0:
                raise ValueError("情景记忆标识与其他命名空间冲突。")
            self._conn.execute("DELETE FROM memory_episodes_fts WHERE episode_id = ?", (stored_id,))
            self._conn.execute(
                "INSERT INTO memory_episodes_fts (episode_id, title_tokens, body_tokens, artifact_tokens) VALUES (?, ?, ?, ?)",
                (stored_id, title_tokens, body_tokens, artifact_tokens),
            )

    def get_episode(self, episode_id: str, *, namespace: str = "global") -> MemoryEpisode | None:
        clean_id = episode_id.removeprefix("mem://ep/").strip()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM memory_episodes WHERE episode_id = ? AND namespace = ?",
                (_stored_id(namespace, clean_id), namespace),
            ).fetchone()
        return _episode_from_row(row) if row else None

    def list_topic_episodes(
        self, topic_id: str, *, after_seq: int = 0, limit: int = 40, namespace: str = "global",
    ) -> list[MemoryEpisode]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM (
                       SELECT * FROM memory_episodes
                       WHERE namespace = ? AND topic_id = ? AND sequence > ?
                       ORDER BY sequence DESC, created_at DESC LIMIT ?
                   ) ORDER BY sequence ASC, created_at ASC""",
                (namespace, topic_id, after_seq, limit),
            ).fetchall()
        return [_episode_from_row(r) for r in rows]

    def list_recent_episodes(
        self, *, project_key: str | None = None, max_age_hours: float | None = 96.0, limit: int = 50,
        namespace: str = "global",
    ) -> list[MemoryEpisode]:
        clauses = ["namespace = ?"]
        params: list[Any] = [namespace]
        if project_key is not None:
            clauses.append("project_key = ?")
            params.append(project_key)
        if max_age_hours is not None:
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=max_age_hours)).isoformat()
            clauses.append("created_at >= ?")
            params.append(cutoff)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM memory_episodes WHERE {' AND '.join(clauses)} ORDER BY created_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [_episode_from_row(r) for r in rows]

    def search_episodes_fts(self, query: str, limit: int = 30, *, namespace: str = "global") -> list[MemoryEpisode]:
        tokens = _query_tokens(query)
        if not tokens:
            return []
        match_expr = " OR ".join(f'"{tok}"' for tok in tokens)
        with self._lock:
            try:
                # Match with FTS5, then rank by document-local term overlap.
                # FTS5 BM25 includes corpus statistics from every namespace.
                rows = self._conn.execute(
                    """SELECT e.* FROM memory_episodes_fts AS f
                       JOIN memory_episodes AS e ON e.episode_id = f.episode_id
                       WHERE memory_episodes_fts MATCH ? AND e.namespace = ?
                       ORDER BY memory_token_hits(f.title_tokens || ' ' || f.body_tokens || ' ' || f.artifact_tokens, ?, 1)
                                    DESC, e.created_at DESC
                       LIMIT ?""",
                    (match_expr, namespace, " ".join(tokens), limit),
                ).fetchall()
            except sqlite3.OperationalError:
                return []
        return [_episode_from_row(r) for r in rows]

    def list_episode_embeddings(
        self, episode_ids: list[str] | None = None, limit: int = 500, *, namespace: str = "global",
    ) -> dict[str, bytes]:
        with self._lock:
            if episode_ids is not None:
                if not episode_ids:
                    return {}
                placeholders = ",".join("?" for _ in episode_ids)
                rows = self._conn.execute(
                    f"""SELECT episode_id, embedding FROM memory_episodes
                        WHERE namespace = ? AND embedding IS NOT NULL AND episode_id IN ({placeholders})""",
                    (namespace, *(_stored_id(namespace, eid) for eid in episode_ids)),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """SELECT episode_id, embedding FROM memory_episodes WHERE namespace = ? AND embedding IS NOT NULL
                       ORDER BY created_at DESC LIMIT ?""",
                    (namespace, limit),
                ).fetchall()
        return {_logical_id(namespace, row["episode_id"]): bytes(row["embedding"]) for row in rows if row["embedding"]}

    def touch_episodes(
        self, episode_ids: list[str], *, boost_stability: bool = False, namespace: str = "global",
    ) -> None:
        clean = [eid.removeprefix("mem://ep/").strip() for eid in episode_ids if eid.strip()]
        if not clean:
            return
        now = utc_now_iso()
        with self._lock, self._conn:
            for eid in clean:
                if boost_stability:
                    self._conn.execute(
                        """UPDATE memory_episodes
                           SET access_count = access_count + 1,
                               last_accessed_at = ?,
                               stability_hours = MIN(720.0, stability_hours * 1.5)
                           WHERE episode_id = ? AND namespace = ?""",
                        (now, _stored_id(namespace, eid), namespace),
                    )
                else:
                    self._conn.execute(
                        """UPDATE memory_episodes SET access_count = access_count + 1, last_accessed_at = ?
                           WHERE episode_id = ? AND namespace = ?""",
                        (now, _stored_id(namespace, eid), namespace),
                    )

    def upsert_node(self, node: MemoryNode, embedding: bytes | None = None) -> None:
        with self._lock, self._conn:
            self._upsert_node(node, embedding)

    def _upsert_node(self, node: MemoryNode, embedding: bytes | None) -> None:
        result = self._conn.execute(
            """INSERT INTO memory_nodes (
                   node_id, node_type, project_key, title, summary,
                   pinned, stability_hours, access_count, last_accessed_at,
                   embedding, created_at, updated_at, namespace
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (node_id) DO UPDATE SET
                   title = excluded.title,
                   summary = excluded.summary,
                   pinned = MAX(memory_nodes.pinned, excluded.pinned),
                   stability_hours = MAX(memory_nodes.stability_hours, excluded.stability_hours),
                   embedding = COALESCE(excluded.embedding, memory_nodes.embedding),
                   updated_at = excluded.updated_at
               WHERE memory_nodes.namespace = excluded.namespace""",
            (
                _stored_id(node.namespace, node.node_id), node.node_type, node.project_key, node.title, node.summary,
                int(node.pinned), node.stability_hours, node.access_count, node.last_accessed_at,
                embedding, node.created_at, utc_now_iso(), node.namespace,
            ),
        )
        if result.rowcount == 0:
            raise ValueError("记忆节点标识与其他命名空间冲突。")

    def get_node(self, node_id: str, *, namespace: str = "global") -> MemoryNode | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM memory_nodes WHERE node_id = ? AND namespace = ?",
                (_stored_id(namespace, node_id), namespace),
            ).fetchone()
        return _node_from_row(row) if row else None

    def list_nodes(
        self, *, project_key: str | None = None, limit: int = 200, namespace: str = "global",
    ) -> list[MemoryNode]:
        clauses = ["namespace = ?"]
        params: list[Any] = [namespace]
        if project_key is not None:
            clauses.append("project_key IN (?, 'global')")
            params.append(project_key)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM memory_nodes WHERE {' AND '.join(clauses)} ORDER BY pinned DESC, updated_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [_node_from_row(r) for r in rows]

    def list_node_embeddings(self, limit: int = 500, *, namespace: str = "global") -> dict[str, bytes]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT node_id, embedding FROM memory_nodes WHERE namespace = ? AND embedding IS NOT NULL
                   ORDER BY updated_at DESC LIMIT ?""",
                (namespace, limit),
            ).fetchall()
        return {_logical_id(namespace, row["node_id"]): bytes(row["embedding"]) for row in rows if row["embedding"]}

    def touch_nodes(self, node_ids: list[str], *, boost_stability: bool = False, namespace: str = "global") -> None:
        if not node_ids:
            return
        now = utc_now_iso()
        with self._lock, self._conn:
            for nid in node_ids:
                if boost_stability:
                    self._conn.execute(
                        """UPDATE memory_nodes
                           SET access_count = access_count + 1,
                               last_accessed_at = ?,
                               stability_hours = MIN(1440.0, stability_hours * 1.5)
                           WHERE node_id = ? AND namespace = ?""",
                        (now, _stored_id(namespace, nid), namespace),
                    )
                else:
                    self._conn.execute(
                        """UPDATE memory_nodes SET access_count = access_count + 1, last_accessed_at = ?
                           WHERE node_id = ? AND namespace = ?""",
                        (now, _stored_id(namespace, nid), namespace),
                    )

    def insert_edge(self, edge: BiTemporalEdge) -> None:
        with self._lock, self._conn:
            self._insert_edge(edge)

    def _insert_edge(self, edge: BiTemporalEdge) -> None:
        result = self._conn.execute(
            """INSERT INTO memory_edges (
                   edge_id, src_id, relation, dst_id, fact_text, source_episode_id,
                   confidence, weight, valid_from, valid_until, superseded_by, recorded_at, namespace
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (edge_id) DO UPDATE SET
                   fact_text = excluded.fact_text,
                   confidence = excluded.confidence,
                   weight = excluded.weight,
                   valid_until = excluded.valid_until,
                   superseded_by = excluded.superseded_by
               WHERE memory_edges.namespace = excluded.namespace""",
            (
                _stored_id(edge.namespace, edge.edge_id), edge.src_id, edge.relation, edge.dst_id, edge.fact_text,
                edge.source_episode_id, edge.confidence, edge.weight,
                edge.valid_from, edge.valid_until, edge.superseded_by, edge.recorded_at, edge.namespace,
            ),
        )
        if result.rowcount == 0:
            raise ValueError("记忆事实标识与其他命名空间冲突。")

    def save_fact(
        self, edge: BiTemporalEdge, nodes: list[tuple[MemoryNode, bytes | None]],
    ) -> BiTemporalEdge:
        """Commit an active fact and any supersession as one write transaction."""
        slot = (edge.namespace, edge.src_id, edge.relation)
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            same = self._conn.execute(
                """SELECT * FROM memory_edges
                   WHERE namespace = ? AND src_id = ? AND relation = ? AND dst_id = ? AND valid_until IS NULL
                   ORDER BY weight DESC, recorded_at DESC LIMIT 1""",
                (*slot, edge.dst_id),
            ).fetchone()
            if same is not None:
                return _edge_from_row(same)
            for node, embedding in nodes:
                if node.namespace != edge.namespace:
                    raise ValueError("事实和节点必须属于同一记忆命名空间。")
                if self.get_node(node.node_id, namespace=edge.namespace) is None:
                    self._upsert_node(node, embedding)
            self._insert_edge(edge)
            self._conn.execute(
                """UPDATE memory_edges SET valid_until = ?, superseded_by = ?
                   WHERE namespace = ? AND src_id = ? AND relation = ? AND valid_until IS NULL AND edge_id != ?""",
                (
                    edge.valid_from, edge.edge_id, *slot, _stored_id(edge.namespace, edge.edge_id),
                ),
            )
        return edge

    def invalidate_edge(
        self, edge_id: str, *, valid_until: str, superseded_by: str, namespace: str = "global",
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """UPDATE memory_edges SET valid_until = ?, superseded_by = ?
                   WHERE edge_id = ? AND namespace = ? AND valid_until IS NULL""",
                (valid_until, superseded_by, _stored_id(namespace, edge_id), namespace),
            )

    def invalidate_removed_facts(
        self, *, namespace: str, relation: str, keep_texts: Collection[str], valid_until: str,
    ) -> None:
        remaining = tuple(dict.fromkeys(keep_texts))
        clauses = ["namespace = ?", "relation = ?", "valid_until IS NULL"]
        if remaining:
            placeholders = ",".join("?" for _ in remaining)
            clauses.append(f"fact_text NOT IN ({placeholders})")
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE memory_edges SET valid_until = ? WHERE {' AND '.join(clauses)}",
                (valid_until, namespace, relation, *remaining),
            )

    def list_active_edges(
        self, *, src_id: str | None = None, relation: str | None = None, limit: int = 400, namespace: str = "global",
    ) -> list[BiTemporalEdge]:
        clauses = ["namespace = ?", "valid_until IS NULL"]
        params: list[Any] = [namespace]
        if src_id is not None:
            clauses.append("src_id = ?")
            params.append(src_id)
        if relation is not None:
            clauses.append("relation = ?")
            params.append(relation)
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM memory_edges WHERE {' AND '.join(clauses)} ORDER BY weight DESC, recorded_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [_edge_from_row(r) for r in rows]

    def list_edges(
        self, *, include_historical: bool = False, limit: int = 100, namespace: str = "global",
    ) -> list[BiTemporalEdge]:
        where = "namespace = ?" if include_historical else "namespace = ? AND valid_until IS NULL"
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM memory_edges WHERE {where} ORDER BY recorded_at DESC LIMIT ?",
                (namespace, limit),
            ).fetchall()
        return [_edge_from_row(r) for r in rows]

    def search_facts(self, query: str, *, namespace: str = "global", limit: int = 30) -> list[BiTemporalEdge]:
        tokens = _query_tokens(query)
        if query.strip() and not tokens:
            return []
        with self._lock:
            rows = self._conn.execute(
                """SELECT *, memory_token_hits(fact_text, ?, 0) AS hits
                   FROM memory_edges
                   WHERE namespace = ? AND valid_until IS NULL AND relation != 'mentions'
                     AND (hits > 0 OR ? = '')
                   ORDER BY hits DESC, recorded_at DESC LIMIT ?""",
                (" ".join(tokens), namespace, query.strip(), limit),
            ).fetchall()
        return [_edge_from_row(row) for row in rows]

    def list_embedded_facts(
        self, *, namespace: str = "global", limit: int = 30,
    ) -> list[tuple[BiTemporalEdge, bytes]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT e.*, n.embedding
                   FROM memory_edges AS e
                   JOIN memory_nodes AS n ON n.node_id = ? || e.dst_id
                       AND n.namespace = e.namespace AND n.summary = e.fact_text
                   WHERE e.namespace = ? AND e.valid_until IS NULL AND e.relation != 'mentions'
                       AND n.embedding IS NOT NULL
                   ORDER BY e.recorded_at DESC LIMIT ?""",
                (_stored_id(namespace, ""), namespace, limit),
            ).fetchall()
        return [(_edge_from_row(row), bytes(row["embedding"])) for row in rows if row["embedding"]]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
