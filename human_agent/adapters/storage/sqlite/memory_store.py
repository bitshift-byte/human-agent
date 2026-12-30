"""SQLite adapter for the V3.0 Unified Associative Memory Graph (shared brain.db WAL + FTS5 + bi-temporal graph)."""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4

from human_agent.contracts import (
    BiTemporalEdge,
    MemoryEpisode,
    MemoryNode,
    UnifiedEdgeKind,
    UnifiedMemoryEdge,
    UnifiedMemoryNode,
    UnifiedNodeKind,
    WorkingStateCard,
    cjk_fts_tokens,
    utc_now_iso,
)

_MEMORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_legacy_exclusions (
    session_id TEXT PRIMARY KEY,
    edge_ids_json TEXT NOT NULL
);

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
    project_key TEXT,
    namespace TEXT NOT NULL DEFAULT 'global'
);

CREATE TABLE IF NOT EXISTS unified_nodes (
    node_id TEXT PRIMARY KEY,
    node_kind TEXT NOT NULL,
    project_key TEXT NOT NULL DEFAULT 'global',
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    pointer_uri TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    credit_weight REAL NOT NULL DEFAULT 0.62,
    pinned INTEGER NOT NULL DEFAULT 0,
    stability_hours REAL NOT NULL DEFAULT 168.0,
    access_count INTEGER NOT NULL DEFAULT 0,
    last_accessed_at TEXT,
    valid_from TEXT NOT NULL,
    valid_until TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    embedding BLOB,
    namespace TEXT NOT NULL DEFAULT 'global'
);

CREATE VIRTUAL TABLE IF NOT EXISTS unified_nodes_fts USING fts5(
    node_id UNINDEXED,
    title_tokens,
    body_tokens,
    tag_tokens
);

CREATE TABLE IF NOT EXISTS unified_edges (
    edge_id TEXT PRIMARY KEY,
    src_id TEXT NOT NULL,
    edge_kind TEXT NOT NULL,
    dst_id TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    weight REAL NOT NULL DEFAULT 0.60,
    confidence REAL NOT NULL DEFAULT 0.85,
    status TEXT NOT NULL DEFAULT 'active',
    source_episode_id TEXT,
    valid_from TEXT NOT NULL,
    valid_until TEXT,
    superseded_by TEXT,
    recorded_at TEXT NOT NULL,
    project_key TEXT NOT NULL DEFAULT 'global',
    namespace TEXT NOT NULL DEFAULT 'global'
);

CREATE TABLE IF NOT EXISTS unified_migration_log (
    migration_key TEXT PRIMARY KEY,
    source_path TEXT NOT NULL,
    migrated_at TEXT NOT NULL,
    stats_json TEXT NOT NULL DEFAULT '{}'
);
"""

_LOWER_HEX = frozenset("0123456789abcdef")
_UUID4_VARIANT = frozenset("89ab")


def _is_web_uuid4(value: str) -> bool:
    if len(value) != 36:
        return False
    if value[8] != "-" or value[13] != "-" or value[18] != "-" or value[23] != "-":
        return False
    if value[14] != "4" or value[19] not in _UUID4_VARIANT:
        return False
    hex_chars = value[:8] + value[9:13] + value[14:18] + value[19:23] + value[24:]
    return all(ch in _LOWER_HEX for ch in hex_chars)
_MEMORY_KEYS = {"episodes": "episode_id", "topics": "topic_id", "edges": "edge_id", "nodes": "node_id"}
_SESSION_EDGES = """
    namespace = 'global' AND (
        source_episode_id IN (
            SELECT episode_id FROM memory_episodes WHERE namespace = 'global' AND session_id = ?
        ) OR (relation IN ('workspace_rules', 'workspace_digest') AND src_id IN (
            SELECT 'workspace:' || project_key FROM memory_episodes WHERE namespace = 'global' AND session_id = ?
        ))
    )
"""

_NAMESPACE_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_mem_topics_scope_time ON memory_topics(namespace, updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_mem_episodes_scope_time ON memory_episodes(namespace, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_mem_episodes_scope_project ON memory_episodes(namespace, project_key, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_mem_episodes_scope_topic ON memory_episodes(namespace, topic_id, sequence)",
    "CREATE INDEX IF NOT EXISTS idx_mem_episodes_session ON memory_episodes(namespace, session_id)",
    "CREATE INDEX IF NOT EXISTS idx_mem_nodes_scope_time ON memory_nodes(namespace, updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_mem_edges_scope_time ON memory_edges(namespace, recorded_at)",
    "CREATE INDEX IF NOT EXISTS idx_mem_edges_source ON memory_edges(namespace, src_id)",
    "CREATE INDEX IF NOT EXISTS idx_mem_edges_target ON memory_edges(namespace, dst_id)",
    """CREATE INDEX IF NOT EXISTS idx_mem_edges_scope_active ON memory_edges(namespace, src_id, relation)
       WHERE valid_until IS NULL""",
    """CREATE INDEX IF NOT EXISTS idx_mem_edges_history ON memory_edges(namespace, relation, recorded_at DESC)
       WHERE valid_until IS NOT NULL""",
    """CREATE INDEX IF NOT EXISTS idx_mem_edges_active_rank ON memory_edges(namespace, weight DESC, recorded_at DESC)
       WHERE valid_until IS NULL""",
    """CREATE INDEX IF NOT EXISTS idx_mem_edges_outgoing ON memory_edges(namespace, src_id, weight DESC, recorded_at DESC)
       WHERE valid_until IS NULL""",
    """CREATE INDEX IF NOT EXISTS idx_mem_edges_incoming ON memory_edges(namespace, dst_id, weight DESC, recorded_at DESC)
       WHERE valid_until IS NULL""",
    "CREATE INDEX IF NOT EXISTS idx_unodes_scope_kind ON unified_nodes(namespace, node_kind, status, updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_unodes_project ON unified_nodes(namespace, project_key, node_kind)",
    "CREATE INDEX IF NOT EXISTS idx_uedges_scope_kind ON unified_edges(namespace, edge_kind, status)",
    """CREATE INDEX IF NOT EXISTS idx_uedges_outgoing ON unified_edges(namespace, src_id, weight DESC, recorded_at DESC)
       WHERE valid_until IS NULL AND status != 'expired'""",
    """CREATE INDEX IF NOT EXISTS idx_uedges_incoming ON unified_edges(namespace, dst_id, weight DESC, recorded_at DESC)
       WHERE valid_until IS NULL AND status != 'expired'""",
)

# Edges store logical IDs, whereas the joined tables use namespace-prefixed keys.
# A sourced fact belongs to the originating episode's project. Shared entities
# can be mentioned in several projects, so their node is not proof of access.
_EDGE_PROJECT = """
    CASE WHEN e.source_episode_id IS NOT NULL THEN EXISTS (
        SELECT 1 FROM visible_episodes AS ep
        WHERE ep.episode_id = ? || e.source_episode_id AND ep.namespace = e.namespace AND ep.project_key = ?
    ) WHEN e.project_key IS NOT NULL THEN e.project_key = ?
    ELSE EXISTS (
        SELECT 1 FROM visible_nodes AS node
        WHERE node.node_id = ? || e.src_id AND node.namespace = e.namespace AND node.project_key IN (?, 'global')
    ) END
"""


def _project_params(namespace: str, project: str) -> tuple[str, ...]:
    prefix = _stored_id(namespace, "")
    return prefix, project, project, prefix, project


def _stored_id(namespace: str, identifier: str) -> str:
    # Keep legacy global primary keys and use a separate physical key for
    # each scoped identifier without rebuilding tables or the FTS index.
    return identifier if namespace == "global" else f"\x1f{len(namespace)}:{namespace}{identifier}"


def _logical_id(namespace: str, identifier: str) -> str:
    return identifier.removeprefix(_stored_id(namespace, ""))


_EN_FTS_STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "am", "be", "been", "being",
    "do", "does", "did", "have", "has", "had", "what", "which", "where", "when",
    "who", "whom", "whose", "how", "why", "my", "me", "i", "you", "your", "we",
    "our", "they", "them", "their", "it", "its", "of", "in", "on", "at", "to",
    "for", "from", "by", "with", "about", "into", "over", "after", "before",
    "up", "down", "out", "off", "and", "or", "but", "if", "as", "that", "this",
    "these", "those", "there", "here", "many", "much", "some", "any", "all",
    "can", "could", "will", "would", "should", "may", "might", "must", "shall",
    "also", "just", "very", "too", "now", "then", "than", "so", "no", "not",
    "only", "own", "other",
})


def _query_tokens(query: str) -> list[str]:
    tokens = list(dict.fromkeys(cjk_fts_tokens(query.casefold())))
    filtered = [tok for tok in tokens if tok not in _EN_FTS_STOPWORDS]
    return (filtered or tokens)[:16]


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


def _unified_node_from_row(row: sqlite3.Row) -> UnifiedMemoryNode:
    return UnifiedMemoryNode(
        node_id=_logical_id(row["namespace"], row["node_id"]),
        node_kind=row["node_kind"],
        project_key=row["project_key"],
        title=row["title"],
        summary=row["summary"],
        pointer_uri=row["pointer_uri"] or "",
        status=row["status"],
        credit_weight=float(row["credit_weight"]),
        pinned=bool(row["pinned"]),
        stability_hours=float(row["stability_hours"]),
        access_count=int(row["access_count"]),
        last_accessed_at=row["last_accessed_at"],
        valid_from=row["valid_from"],
        valid_until=row["valid_until"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        metadata=dict(json.loads(row["metadata_json"] or "{}")),
        namespace=row["namespace"],
    )


def _unified_edge_from_row(row: sqlite3.Row) -> UnifiedMemoryEdge:
    return UnifiedMemoryEdge(
        edge_id=_logical_id(row["namespace"], row["edge_id"]),
        src_id=row["src_id"],
        edge_kind=row["edge_kind"],
        dst_id=row["dst_id"],
        label=row["label"] or "",
        weight=float(row["weight"]),
        confidence=float(row["confidence"]),
        status=row["status"],
        source_episode_id=row["source_episode_id"],
        valid_from=row["valid_from"],
        valid_until=row["valid_until"],
        superseded_by=row["superseded_by"],
        recorded_at=row["recorded_at"],
        project_key=row["project_key"] or "global",
        namespace=row["namespace"],
    )


class SQLiteMemoryStore:
    """Single-file SQLite WAL store for the V3.0 Unified Associative Memory Graph (shared with brain.db)."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        conn: sqlite3.Connection | None = None,
        lock: RLock | None = None,
    ) -> None:
        self._db_path = str(db_path)
        self._owns_connection = conn is None
        if conn is None:
            if self._db_path != ":memory:":
                Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
        else:
            self._conn = conn
        self._conn.create_function("memory_token_hits", 3, _token_hits, deterministic=True)
        self._lock = lock or RLock()
        with self._lock, self._conn:
            if self._owns_connection and self._db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_MEMORY_SCHEMA)
            # Serialize the schema check and ALTERs when two stores open one DB.
            self._conn.execute("BEGIN IMMEDIATE")
            for table in ("memory_topics", "memory_episodes", "memory_nodes", "memory_edges"):
                columns = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
                if not any(column["name"] == "namespace" for column in columns):
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN namespace TEXT NOT NULL DEFAULT 'global'")
                if table == "memory_edges" and not any(column["name"] == "project_key" for column in columns):
                    self._conn.execute("ALTER TABLE memory_edges ADD COLUMN project_key TEXT")
            for statement in _NAMESPACE_INDEXES:
                self._conn.execute(statement)
            # Connection-local filters keep unlinked legacy chats out of all read paths, including FTS.
            self._conn.execute("""CREATE TEMP TABLE IF NOT EXISTS hidden_memory(
                kind TEXT, id TEXT, PRIMARY KEY (kind, id)
            ) WITHOUT ROWID""")
            for kind, key in _MEMORY_KEYS.items():
                self._conn.execute(f"""CREATE TEMP VIEW IF NOT EXISTS visible_{kind} AS SELECT * FROM memory_{kind}
                    WHERE {key} NOT IN (SELECT id FROM hidden_memory WHERE kind = '{kind}')""")
        self._unlinked: set[str] | None = None

    @contextmanager
    def _write_tx(self, *, immediate: bool = False) -> Iterator[None]:
        """Support atomic writes both standalone and nested inside shared brain.db transactions."""
        with self._lock:
            if self._conn.in_transaction:
                sp = f"sp_mem_{uuid4().hex[:12]}"
                self._conn.execute(f"SAVEPOINT {sp}")
                try:
                    yield
                except BaseException:
                    self._conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                    self._conn.execute(f"RELEASE SAVEPOINT {sp}")
                    raise
                else:
                    self._conn.execute(f"RELEASE SAVEPOINT {sp}")
            else:
                with self._conn:
                    if immediate:
                        self._conn.execute("BEGIN IMMEDIATE")
                    yield

    def hide_unlinked_web_chats(self, sessions: set[str]) -> set[str]:
        """Filter pre-fix Web UUID pairs only. A missing history DB is not permission to erase data."""
        with self._write_tx():
            if self._unlinked is not None:
                return self._unlinked
            rows = self._conn.execute("""
                SELECT session_id, substr(episode_id, 4, 36) AS request_id FROM memory_episodes
                WHERE namespace = 'global' AND length(session_id) = 36 AND length(episode_id) = 77
                  AND substr(episode_id, 1, 3) = 'ep_' AND substr(episode_id, 40) = '__' || session_id
                  AND instr(topic_id, session_id || '::') = 1
            """)
            missing = {sid for sid, rid in rows
                       if sid not in sessions and _is_web_uuid4(sid) and _is_web_uuid4(rid)}
            for sid in missing:
                self._conn.execute("""INSERT OR IGNORE INTO hidden_memory SELECT 'topics', topic_id FROM memory_topics
                    WHERE namespace = 'global' AND instr(topic_id, ? || '::') = 1""", (sid,))
                self._conn.execute("""INSERT OR IGNORE INTO hidden_memory SELECT 'episodes', episode_id FROM memory_episodes
                    WHERE namespace = 'global' AND session_id = ?""", (sid,))
                # Snapshot affected IDs once. Later sleep cycles rebuild the same project's summaries
                # from visible evidence, and those new edges must survive the next restart.
                self._conn.execute(f"""INSERT OR IGNORE INTO memory_legacy_exclusions
                    SELECT ?, json_group_array(edge_id) FROM memory_edges WHERE {_SESSION_EDGES}""", (sid, sid, sid))
                self._conn.execute("""INSERT OR IGNORE INTO hidden_memory SELECT 'edges', value
                    FROM memory_legacy_exclusions, json_each(edge_ids_json) WHERE session_id = ?""", (sid,))
            if missing:
                self._conn.execute("""INSERT OR IGNORE INTO hidden_memory
                    SELECT 'nodes', node FROM (
                        SELECT 'ep:' || id AS node FROM hidden_memory WHERE kind = 'episodes'
                        UNION SELECT src_id FROM memory_edges WHERE edge_id IN (SELECT id FROM hidden_memory WHERE kind = 'edges')
                        UNION SELECT dst_id FROM memory_edges WHERE edge_id IN (SELECT id FROM hidden_memory WHERE kind = 'edges')
                    ) WHERE NOT EXISTS (SELECT 1 FROM visible_edges WHERE namespace = 'global' AND src_id = node)
                        AND NOT EXISTS (SELECT 1 FROM visible_edges WHERE namespace = 'global' AND dst_id = node)""")
            self._unlinked = missing
            return missing

    def forget_session(self, session_id: str) -> None:
        """Remove global chat evidence and derived caches. Specialist namespaces are independent."""
        with self._write_tx(immediate=True):
            self._conn.execute("DELETE FROM memory_legacy_exclusions WHERE session_id = ?", (session_id,))
            self._conn.execute(
                """DELETE FROM memory_topics WHERE namespace = 'global'
                   AND instr(topic_id, ? || '::') = 1""", (session_id,),
            )
            removed = self._conn.execute(
                f"DELETE FROM memory_edges WHERE {_SESSION_EDGES} RETURNING edge_id, src_id, dst_id", (session_id, session_id),
            ).fetchall()
            nodes = {node for row in removed for node in (row["src_id"], row["dst_id"])}
            fact_node_ids = [f"fact:{row['edge_id']}" for row in removed]
            self._conn.execute(
                """DELETE FROM memory_episodes_fts WHERE episode_id IN (
                     SELECT episode_id FROM memory_episodes WHERE namespace = 'global' AND session_id = ?
                   )""", (session_id,),
            )
            episodes = self._conn.execute(
                """DELETE FROM memory_episodes WHERE namespace = 'global' AND session_id = ?
                   RETURNING episode_id""", (session_id,),
            ).fetchall()
            ep_node_ids = [f"ep:{row['episode_id']}" for row in episodes]
            nodes.update(ep_node_ids)
            direct_unified_ids = list(dict.fromkeys([*ep_node_ids, *fact_node_ids]))
            if direct_unified_ids:
                direct_json = json.dumps(direct_unified_ids)
                self._conn.execute(
                    "DELETE FROM unified_nodes_fts WHERE node_id IN (SELECT value FROM json_each(?))",
                    (direct_json,),
                )
                self._conn.execute(
                    "DELETE FROM unified_nodes WHERE namespace = 'global' AND node_id IN (SELECT value FROM json_each(?))",
                    (direct_json,),
                )
                self._conn.execute(
                    """DELETE FROM unified_edges WHERE namespace = 'global'
                       AND (src_id IN (SELECT value FROM json_each(?)) OR dst_id IN (SELECT value FROM json_each(?)))""",
                    (direct_json, direct_json),
                )
            # Also prune orphan entity unified_nodes whose backing edges were all deleted with this session.
            ent_candidates = [node for node in nodes if node.startswith("ent:")]
            if ent_candidates:
                for ent_id in ent_candidates:
                    still_linked = self._conn.execute(
                        """SELECT 1 FROM unified_edges WHERE namespace = 'global'
                           AND (src_id = ? OR dst_id = ?) LIMIT 1""",
                        (ent_id, ent_id),
                    ).fetchone()
                    if still_linked is None:
                        self._conn.execute("DELETE FROM unified_nodes_fts WHERE node_id = ?", (ent_id,))
                        self._conn.execute(
                            "DELETE FROM unified_nodes WHERE namespace = 'global' AND node_id = ?",
                            (ent_id,),
                        )
            # Keep shared entities and historical evidence from other sessions.
            self._conn.executemany(
                """DELETE FROM memory_nodes WHERE namespace = 'global' AND node_id = ?
                   AND NOT EXISTS (SELECT 1 FROM memory_edges WHERE namespace = 'global' AND src_id = memory_nodes.node_id)
                   AND NOT EXISTS (SELECT 1 FROM memory_edges WHERE namespace = 'global' AND dst_id = memory_nodes.node_id)""",
                ((node,) for node in nodes),
            )

    def get_topic_state(self, topic_id: str, *, namespace: str = "global") -> WorkingStateCard | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT working_state_json FROM visible_topics WHERE topic_id = ? AND namespace = ?",
                (_stored_id(namespace, topic_id), namespace),
            ).fetchone()
        if row is None:
            return None
        return WorkingStateCard.from_dict(json.loads(row["working_state_json"]))

    def save_topic_state(self, state: WorkingStateCard, *, namespace: str = "global") -> None:
        now = utc_now_iso()
        state.updated_at = now
        payload = json.dumps(state.to_dict(), ensure_ascii=False)
        with self._write_tx():
            result = self._conn.execute(
                """INSERT INTO memory_topics (
                       topic_id, project_key, title, status, working_state_json, last_compacted_seq, updated_at, namespace
                   ) VALUES (?, ?, ?, 'active', ?, 0, ?, ?)
                   ON CONFLICT (topic_id) DO UPDATE SET
                     project_key = excluded.project_key,
                     title = excluded.title,
                     working_state_json = excluded.working_state_json,
                     updated_at = excluded.updated_at
                   WHERE memory_topics.namespace = excluded.namespace AND memory_topics.project_key = excluded.project_key""",
                (
                    _stored_id(namespace, state.topic_id), state.project_key, state.title or state.topic_id,
                    payload, now, namespace,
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
                f"SELECT working_state_json FROM visible_topics WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [WorkingStateCard.from_dict(json.loads(r["working_state_json"])) for r in rows]

    def save_episode(self, episode: MemoryEpisode, embedding: bytes | None = None) -> None:
        stored_id = _stored_id(episode.namespace, episode.episode_id)
        artifacts_json = json.dumps(episode.artifact_paths, ensure_ascii=False)
        title_tokens = " ".join(cjk_fts_tokens((episode.summary or episode.user_text[:80]).casefold()))
        body_tokens = " ".join(cjk_fts_tokens(f"{episode.user_text}\n{episode.assistant_text}".casefold()))
        artifact_tokens = " ".join(cjk_fts_tokens(" ".join(episode.artifact_paths).casefold()))
        with self._write_tx():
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
                   WHERE memory_episodes.namespace = excluded.namespace
                     AND memory_episodes.session_id = excluded.session_id
                     AND memory_episodes.topic_id = excluded.topic_id
                     AND memory_episodes.project_key = excluded.project_key""",
                (
                    stored_id, episode.session_id, episode.topic_id, episode.project_key, episode.sequence,
                    episode.user_text, episode.assistant_text, episode.summary, artifacts_json,
                    episode.importance, episode.stability_hours, episode.access_count, episode.last_accessed_at,
                    embedding, episode.created_at, episode.namespace,
                ),
            )
            if result.rowcount == 0:
                raise ValueError("情景记忆标识与其他命名空间或会话冲突。")
            self._conn.execute("DELETE FROM memory_episodes_fts WHERE episode_id = ?", (stored_id,))
            self._conn.execute(
                "INSERT INTO memory_episodes_fts (episode_id, title_tokens, body_tokens, artifact_tokens) VALUES (?, ?, ?, ?)",
                (stored_id, title_tokens, body_tokens, artifact_tokens),
            )
            # Project into Unified Memory Graph (Episode node, zero physical session wall)
            ep_summary = " ".join((episode.summary or f"{episode.user_text[:36]} -> {episode.assistant_text[:40]}").split())[:80]
            ep_title = " ".join(episode.user_text.split())[:40] or "历史经历"
            self._upsert_unified_node_locked(
                UnifiedMemoryNode(
                    node_id=f"ep:{episode.episode_id}",
                    node_kind="episode",
                    project_key=episode.project_key,
                    title=ep_title,
                    summary=ep_summary,
                    pointer_uri=f"mem://ep/{episode.episode_id}",
                    status="active",
                    credit_weight=round(max(0.45, min(1.0, float(episode.importance))), 4),
                    pinned=False,
                    stability_hours=episode.stability_hours,
                    access_count=episode.access_count,
                    last_accessed_at=episode.last_accessed_at,
                    valid_from=episode.created_at,
                    created_at=episode.created_at,
                    updated_at=episode.created_at,
                    metadata={
                        "session_id": episode.session_id,
                        "topic_id": episode.topic_id,
                        "sequence": episode.sequence,
                        "artifact_paths": list(episode.artifact_paths),
                        "importance": episode.importance,
                    },
                    namespace=episode.namespace,
                ),
                embedding=embedding,
                extra_fts_body=f"{episode.user_text[:300]} {episode.assistant_text[:300]}",
                extra_fts_tags=" ".join(episode.artifact_paths),
            )

    def get_episode(self, episode_id: str, *, namespace: str = "global") -> MemoryEpisode | None:
        clean_id = episode_id.removeprefix("mem://ep/").strip()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM visible_episodes WHERE episode_id = ? AND namespace = ?",
                (_stored_id(namespace, clean_id), namespace),
            ).fetchone()
        return _episode_from_row(row) if row else None

    def get_recall_episodes(
        self, episode_ids: Collection[str], *, project_key: str, namespace: str = "global",
    ) -> dict[str, MemoryEpisode]:
        """Resolve candidate pointers against the visible source and its current assignment."""
        if not episode_ids:
            return {}
        prefix = _stored_id(namespace, "")
        ids = tuple(prefix + eid for eid in dict.fromkeys(episode_ids))
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT e.* FROM visible_episodes AS e
                    JOIN visible_topics AS t ON t.topic_id = ? || e.topic_id AND t.namespace = e.namespace
                        AND t.project_key = e.project_key
                    WHERE e.namespace = ? AND e.project_key = ? AND e.episode_id IN ({placeholders})
                      AND e.sequence > COALESCE(json_extract(t.working_state_json, '$.goal_after_seq'), 0)
                      AND NOT EXISTS (
                          SELECT 1 FROM json_each(t.working_state_json, '$.excluded_episode_ids')
                          WHERE ? || value = e.episode_id
                      )""",
                (prefix, namespace, project_key, *ids, prefix),
            ).fetchall()
        return {_logical_id(namespace, row["episode_id"]): _episode_from_row(row) for row in rows}

    def list_topic_episodes(
        self, topic_id: str, *, after_seq: int = 0, limit: int = 40, namespace: str = "global",
    ) -> list[MemoryEpisode]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM (
                       SELECT * FROM visible_episodes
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
                f"SELECT * FROM visible_episodes WHERE {' AND '.join(clauses)} ORDER BY created_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [_episode_from_row(r) for r in rows]

    def search_episodes_fts(self, query: str, limit: int = 30, *, namespace: str = "global") -> list[MemoryEpisode]:
        tokens = _query_tokens(query)
        if not tokens:
            return []
        match_expr = " OR ".join(f'"{tok}"' for tok in tokens)
        pool_limit = min(200, max(limit * 4, 80))
        query_set = set(tokens)
        with self._lock:
            try:
                total_row = self._conn.execute(
                    "SELECT COUNT(*) AS cnt FROM visible_episodes WHERE namespace = ?",
                    (namespace,),
                ).fetchone()
                total_docs = int(total_row["cnt"]) if total_row else 0
                # Match with FTS5, then rank by namespace-local IDF-weighted overlap.
                # FTS5 BM25 includes corpus statistics from every namespace.
                rows = self._conn.execute(
                    """SELECT e.*, (f.title_tokens || ' ' || f.body_tokens || ' ' || f.artifact_tokens) AS fts_tokens
                       FROM memory_episodes_fts AS f
                       JOIN visible_episodes AS e ON e.episode_id = f.episode_id
                       WHERE memory_episodes_fts MATCH ? AND e.namespace = ?
                       ORDER BY memory_token_hits(f.title_tokens || ' ' || f.body_tokens || ' ' || f.artifact_tokens, ?, 1)
                                    DESC, e.created_at DESC
                       LIMIT ?""",
                    (match_expr, namespace, " ".join(tokens), pool_limit),
                ).fetchall()
            except sqlite3.OperationalError:
                return []
        if not rows:
            return []
        doc_matched: list[set[str]] = []
        df: dict[str, int] = {}
        for row in rows:
            matched = query_set.intersection((row["fts_tokens"] or "").split())
            doc_matched.append(matched)
            for tok in matched:
                df[tok] = df.get(tok, 0) + 1
        denom_docs = max(total_docs, len(rows))
        idf = {tok: math.log(1.0 + (denom_docs + 1.0) / (freq + 1.0)) for tok, freq in df.items()}
        ranked = [
            (sum(idf.get(tok, 0.0) for tok in matched), row["created_at"], row)
            for row, matched in zip(rows, doc_matched)
        ]
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [_episode_from_row(row) for _, _, row in ranked[: max(1, limit)]]

    def list_episode_embeddings(
        self, episode_ids: list[str] | None = None, limit: int = 500, *, namespace: str = "global",
    ) -> dict[str, bytes]:
        with self._lock:
            if episode_ids is not None:
                if not episode_ids:
                    return {}
                placeholders = ",".join("?" for _ in episode_ids)
                rows = self._conn.execute(
                    f"""SELECT episode_id, embedding FROM visible_episodes
                        WHERE namespace = ? AND embedding IS NOT NULL AND episode_id IN ({placeholders})""",
                    (namespace, *(_stored_id(namespace, eid) for eid in episode_ids)),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """SELECT episode_id, embedding FROM visible_episodes WHERE namespace = ? AND embedding IS NOT NULL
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
        with self._write_tx():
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
        with self._write_tx():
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
        if self._unlinked and node.namespace == "global":
            self._conn.execute("DELETE FROM hidden_memory WHERE kind = 'nodes' AND id = ?", (node.node_id,))

    def get_node(self, node_id: str, *, namespace: str = "global") -> MemoryNode | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM visible_nodes WHERE node_id = ? AND namespace = ?",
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
                f"SELECT * FROM visible_nodes WHERE {' AND '.join(clauses)} ORDER BY pinned DESC, updated_at DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
        return [_node_from_row(r) for r in rows]

    def list_node_embeddings(self, limit: int = 500, *, namespace: str = "global") -> dict[str, bytes]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT node_id, embedding FROM visible_nodes WHERE namespace = ? AND embedding IS NOT NULL
                   ORDER BY updated_at DESC LIMIT ?""",
                (namespace, limit),
            ).fetchall()
        return {_logical_id(namespace, row["node_id"]): bytes(row["embedding"]) for row in rows if row["embedding"]}

    def touch_nodes(self, node_ids: list[str], *, boost_stability: bool = False, namespace: str = "global") -> None:
        if not node_ids:
            return
        now = utc_now_iso()
        with self._write_tx():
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
        with self._write_tx():
            self._insert_edge(edge)

    def _insert_edge(self, edge: BiTemporalEdge, project_key: str | None = None) -> None:
        result = self._conn.execute(
            """INSERT INTO memory_edges (
                   edge_id, src_id, relation, dst_id, fact_text, source_episode_id,
                   confidence, weight, valid_from, valid_until, superseded_by, recorded_at, namespace, project_key
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                edge.valid_from, edge.valid_until, edge.superseded_by, edge.recorded_at, edge.namespace, project_key,
            ),
        )
        if result.rowcount == 0:
            raise ValueError("记忆事实标识与其他命名空间冲突。")

    def save_fact(
        self, edge: BiTemporalEdge, nodes: list[tuple[MemoryNode, bytes | None]], *, project_key: str | None = None,
    ) -> BiTemporalEdge:
        """Commit an active fact and any supersession as one write transaction."""
        slot = (edge.namespace, edge.src_id, edge.relation)
        scope = ""
        if project_key is not None:
            scope = f" AND ({_EDGE_PROJECT})"
            slot += _project_params(edge.namespace, project_key)
        with self._write_tx(immediate=True):
            same = self._conn.execute(
                f"""SELECT * FROM visible_edges AS e
                   WHERE namespace = ? AND src_id = ? AND relation = ? {scope} AND dst_id = ? AND valid_until IS NULL
                   ORDER BY weight DESC, recorded_at DESC LIMIT 1""",
                (*slot, edge.dst_id),
            ).fetchone()
            if same is not None and (not edge.source_episode_id or same["source_episode_id"] == edge.source_episode_id):
                return _edge_from_row(same)
            for node, embedding in nodes:
                if node.namespace != edge.namespace:
                    raise ValueError("事实和节点必须属于同一记忆命名空间。")
                if self.get_node(node.node_id, namespace=edge.namespace) is None:
                    self._upsert_node(node, embedding)
            self._insert_edge(edge, project_key)
            superseded_rows = self._conn.execute(
                f"""UPDATE memory_edges AS e SET valid_until = ?, superseded_by = ?
                    WHERE namespace = ? AND src_id = ? AND relation = ? {scope} AND valid_until IS NULL AND edge_id != ?
                    RETURNING edge_id""",
                (
                    edge.valid_from, edge.edge_id, *slot, _stored_id(edge.namespace, edge.edge_id),
                ),
            ).fetchall()
            # Project Fact node and SUPERSEDES directed synapse edges into Unified Memory Graph
            proj = project_key or "global"
            fact_node_id = f"fact:{edge.edge_id}"
            fact_emb = next((emb for _, emb in nodes if emb is not None), None)
            self._upsert_unified_node_locked(
                UnifiedMemoryNode(
                    node_id=fact_node_id,
                    node_kind="fact",
                    project_key=proj,
                    title=" ".join(f"{edge.src_id.split(':', 1)[-1]} {edge.relation}".split())[:40],
                    summary=" ".join(edge.fact_text.split())[:80],
                    pointer_uri=f"mem://ep/{edge.source_episode_id}" if edge.source_episode_id else "",
                    status="active",
                    credit_weight=round(max(0.55, float(edge.weight)), 4),
                    pinned=True,
                    stability_hours=720.0,
                    valid_from=edge.valid_from,
                    valid_until=edge.valid_until,
                    created_at=edge.recorded_at,
                    updated_at=edge.recorded_at,
                    metadata={
                        "src_id": edge.src_id,
                        "relation": edge.relation,
                        "dst_id": edge.dst_id,
                        "source_episode_id": edge.source_episode_id,
                    },
                    namespace=edge.namespace,
                ),
                embedding=fact_emb,
                extra_fts_body=edge.fact_text,
                extra_fts_tags=f"{edge.src_id} {edge.relation} {edge.dst_id}",
            )
            if edge.source_episode_id:
                self._upsert_unified_edge_locked(
                    UnifiedMemoryEdge(
                        edge_id=f"fep:{edge.edge_id}",
                        src_id=f"ep:{edge.source_episode_id}",
                        edge_kind="RELATES_TO",
                        dst_id=fact_node_id,
                        label=edge.relation,
                        weight=edge.weight,
                        confidence=edge.confidence,
                        status="active",
                        source_episode_id=edge.source_episode_id,
                        valid_from=edge.valid_from,
                        recorded_at=edge.recorded_at,
                        project_key=proj,
                        namespace=edge.namespace,
                    )
                )
            for old_row in superseded_rows:
                old_logical = _logical_id(edge.namespace, old_row["edge_id"])
                old_fact_id = f"fact:{old_logical}"
                self._conn.execute(
                    """UPDATE unified_nodes SET status = 'expired', valid_until = ?, updated_at = ?
                       WHERE node_id = ? AND namespace = ?""",
                    (edge.valid_from, edge.valid_from, _stored_id(edge.namespace, old_fact_id), edge.namespace),
                )
                self._upsert_unified_edge_locked(
                    UnifiedMemoryEdge(
                        edge_id=f"sup:{edge.edge_id}:{old_logical}",
                        src_id=fact_node_id,
                        edge_kind="SUPERSEDES",
                        dst_id=old_fact_id,
                        label="supersedes",
                        weight=0.95,
                        confidence=0.95,
                        status="active",
                        source_episode_id=edge.source_episode_id,
                        valid_from=edge.valid_from,
                        recorded_at=edge.recorded_at,
                        project_key=proj,
                        namespace=edge.namespace,
                    )
                )
        return edge

    def invalidate_edge(
        self, edge_id: str, *, valid_until: str, superseded_by: str, namespace: str = "global",
    ) -> None:
        with self._write_tx():
            self._conn.execute(
                """UPDATE memory_edges SET valid_until = ?, superseded_by = ?
                   WHERE edge_id = ? AND namespace = ? AND valid_until IS NULL""",
                (valid_until, superseded_by, _stored_id(namespace, edge_id), namespace),
            )
            self._conn.execute(
                """UPDATE unified_nodes SET status = 'expired', valid_until = ?, updated_at = ?
                   WHERE node_id = ? AND namespace = ? AND valid_until IS NULL""",
                (valid_until, valid_until, _stored_id(namespace, f"fact:{edge_id}"), namespace),
            )

    def invalidate_removed_facts(
        self, *, namespace: str, relation: str, keep_texts: Collection[str], valid_until: str,
    ) -> None:
        remaining = tuple(dict.fromkeys(keep_texts))
        clauses = ["namespace = ?", "relation = ?", "valid_until IS NULL"]
        if remaining:
            placeholders = ",".join("?" for _ in remaining)
            clauses.append(f"fact_text NOT IN ({placeholders})")
        with self._write_tx():
            self._conn.execute(
                f"UPDATE memory_edges SET valid_until = ? WHERE {' AND '.join(clauses)}",
                (valid_until, namespace, relation, *remaining),
            )

    def list_active_edges(
        self, *, src_id: str | None = None, relation: str | None = None, limit: int = 400, namespace: str = "global",
        project_key: str | None = None,
    ) -> list[BiTemporalEdge]:
        clauses = ["namespace = ?", "valid_until IS NULL"]
        params: list[Any] = [namespace]
        if src_id is not None:
            clauses.append("src_id = ?")
            params.append(src_id)
        if relation is not None:
            clauses.append("relation = ?")
            params.append(relation)
        if project_key is not None:
            clauses.append(_EDGE_PROJECT)
            params.extend(_project_params(namespace, project_key))
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM visible_edges AS e WHERE {' AND '.join(clauses)} ORDER BY weight DESC, recorded_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [_edge_from_row(r) for r in rows]

    def list_adjacent_edges(
        self, node_ids: Collection[str], *, project_key: str, namespace: str = "global", per_direction: int = 8,
    ) -> list[BiTemporalEdge]:
        """Read both ends using ranked partial indexes, never scanning the whole graph for a seed."""
        edges: dict[str, BiTemporalEdge] = {}
        scope = _project_params(namespace, project_key)
        with self._lock:
            for node_id in dict.fromkeys(node_ids):
                for column in ("src_id", "dst_id"):
                    rows = self._conn.execute(
                        f"""SELECT * FROM visible_edges AS e
                            WHERE namespace = ? AND {column} = ? AND valid_until IS NULL AND {_EDGE_PROJECT}
                            ORDER BY weight DESC, recorded_at DESC LIMIT ?""",
                        (namespace, node_id, *scope, per_direction),
                    )
                    for row in rows:
                        edges[row["edge_id"]] = _edge_from_row(row)
        return list(edges.values())

    def list_project_facts(
        self, *, project_key: str, namespace: str, active_ids: Collection[str] = (),
        historical_relations: Collection[str] = (), limit: int = 100,
    ) -> list[BiTemporalEdge]:
        """Filter before limiting so other projects and high-volume mentions cannot evict history."""
        if historical_relations:
            condition = "valid_until IS NOT NULL AND relation IN (SELECT value FROM json_each(?))"
            sought = list(historical_relations)
        elif active_ids:
            condition = "valid_until IS NULL AND edge_id IN (SELECT value FROM json_each(?))"
            sought = [_stored_id(namespace, eid) for eid in active_ids]
        else:
            return []
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT * FROM visible_edges AS e WHERE namespace = ? AND {condition} AND {_EDGE_PROJECT}
                    ORDER BY recorded_at DESC LIMIT ?""",
                (namespace, json.dumps(sought), *_project_params(namespace, project_key), limit),
            ).fetchall()
        return [_edge_from_row(row) for row in rows]

    def list_edges(
        self, *, include_historical: bool = False, limit: int = 100, namespace: str = "global",
    ) -> list[BiTemporalEdge]:
        where = "namespace = ?" if include_historical else "namespace = ? AND valid_until IS NULL"
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM visible_edges WHERE {where} ORDER BY recorded_at DESC LIMIT ?",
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
                   FROM visible_edges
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
                   FROM visible_edges AS e
                   JOIN visible_nodes AS n ON n.node_id = ? || e.dst_id
                       AND n.namespace = e.namespace AND n.summary = e.fact_text
                   WHERE e.namespace = ? AND e.valid_until IS NULL AND e.relation != 'mentions'
                       AND n.embedding IS NOT NULL
                   ORDER BY e.recorded_at DESC LIMIT ?""",
                (_stored_id(namespace, ""), namespace, limit),
            ).fetchall()
        return [(_edge_from_row(row), bytes(row["embedding"])) for row in rows if row["embedding"]]

    # --- V3.0 Unified Associative Memory Graph (4 Node Kinds x 4 Directed Synapse Kinds) ---

    def _upsert_unified_node_locked(
        self,
        node: UnifiedMemoryNode,
        embedding: bytes | None = None,
        *,
        extra_fts_body: str = "",
        extra_fts_tags: str = "",
    ) -> None:
        stored_id = _stored_id(node.namespace, node.node_id)
        now = utc_now_iso()
        meta_json = json.dumps(node.metadata, ensure_ascii=False)
        self._conn.execute(
            """INSERT INTO unified_nodes (
                   node_id, node_kind, project_key, title, summary, pointer_uri,
                   status, credit_weight, pinned, stability_hours, access_count,
                   last_accessed_at, valid_from, valid_until, created_at, updated_at,
                   metadata_json, embedding, namespace
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (node_id) DO UPDATE SET
                   node_kind = excluded.node_kind,
                   title = excluded.title,
                   summary = excluded.summary,
                   pointer_uri = CASE WHEN excluded.pointer_uri != '' THEN excluded.pointer_uri ELSE unified_nodes.pointer_uri END,
                   status = excluded.status,
                   credit_weight = excluded.credit_weight,
                   pinned = MAX(unified_nodes.pinned, excluded.pinned),
                   stability_hours = MAX(unified_nodes.stability_hours, excluded.stability_hours),
                   valid_until = excluded.valid_until,
                   updated_at = excluded.updated_at,
                   metadata_json = excluded.metadata_json,
                   embedding = COALESCE(excluded.embedding, unified_nodes.embedding)
               WHERE unified_nodes.namespace = excluded.namespace""",
            (
                stored_id, node.node_kind, node.project_key, node.title, node.summary[:80], node.pointer_uri,
                node.status, float(node.credit_weight), int(node.pinned), float(node.stability_hours),
                int(node.access_count), node.last_accessed_at, node.valid_from, node.valid_until,
                node.created_at, now, meta_json, embedding, node.namespace,
            ),
        )
        cues = node.metadata.get("trigger_cues") or []
        caps = node.metadata.get("capabilities") or []
        shared_files = node.metadata.get("shared_files") or []
        tag_str = " ".join(str(x) for x in (*cues, *caps, *shared_files, extra_fts_tags) if x)
        body_str = f"{node.summary} {extra_fts_body}".strip()
        self._conn.execute("DELETE FROM unified_nodes_fts WHERE node_id = ?", (stored_id,))
        self._conn.execute(
            "INSERT INTO unified_nodes_fts (node_id, title_tokens, body_tokens, tag_tokens) VALUES (?, ?, ?, ?)",
            (
                stored_id,
                " ".join(cjk_fts_tokens(node.title.casefold())),
                " ".join(cjk_fts_tokens(body_str.casefold())),
                " ".join(cjk_fts_tokens(tag_str.casefold())),
            ),
        )

    def upsert_unified_node(self, node: UnifiedMemoryNode, embedding: bytes | None = None) -> None:
        with self._write_tx():
            self._upsert_unified_node_locked(node, embedding=embedding)

    def get_unified_node(self, node_id: str, *, namespace: str = "global") -> UnifiedMemoryNode | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM unified_nodes WHERE node_id = ? AND namespace = ?",
                (_stored_id(namespace, node_id), namespace),
            ).fetchone()
        return _unified_node_from_row(row) if row else None

    def list_unified_nodes(
        self,
        *,
        project_key: str | None = None,
        node_kinds: Collection[UnifiedNodeKind] | None = None,
        include_expired: bool = False,
        limit: int = 200,
        namespace: str = "global",
    ) -> list[UnifiedMemoryNode]:
        clauses = ["namespace = ?"]
        params: list[Any] = [namespace]
        if project_key is not None:
            clauses.append("project_key IN (?, 'global')")
            params.append(project_key)
        if not include_expired:
            clauses.append("status != 'expired' AND valid_until IS NULL")
        if node_kinds:
            kinds = tuple(node_kinds)
            placeholders = ",".join("?" for _ in kinds)
            clauses.append(f"node_kind IN ({placeholders})")
            params.extend(kinds)
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT * FROM unified_nodes
                    WHERE {' AND '.join(clauses)}
                    ORDER BY pinned DESC, credit_weight DESC, updated_at DESC LIMIT ?""",
                params,
            ).fetchall()
        return [_unified_node_from_row(r) for r in rows]

    def search_unified_nodes_fts(
        self,
        query: str,
        *,
        project_key: str | None = None,
        node_kinds: Collection[UnifiedNodeKind] | None = None,
        limit: int = 24,
        namespace: str = "global",
    ) -> list[UnifiedMemoryNode]:
        tokens = _query_tokens(query)
        if not tokens:
            return []
        match_expr = " OR ".join(f'"{tok}"' for tok in tokens)
        clauses = ["unified_nodes_fts MATCH ?", "n.namespace = ?", "n.status != 'expired'", "n.valid_until IS NULL"]
        params: list[Any] = [match_expr, namespace]
        if project_key is not None:
            clauses.append("n.project_key IN (?, 'global')")
            params.append(project_key)
        if node_kinds:
            kinds = tuple(node_kinds)
            placeholders = ",".join("?" for _ in kinds)
            clauses.append(f"n.node_kind IN ({placeholders})")
            params.extend(kinds)
        with self._lock:
            try:
                rows = self._conn.execute(
                    f"""SELECT n.*, (f.title_tokens || ' ' || f.body_tokens || ' ' || f.tag_tokens) AS fts_tokens
                        FROM unified_nodes_fts AS f
                        JOIN unified_nodes AS n ON n.node_id = f.node_id
                        WHERE {' AND '.join(clauses)}
                        ORDER BY memory_token_hits(f.title_tokens || ' ' || f.body_tokens || ' ' || f.tag_tokens, ?, 1) DESC,
                                 n.credit_weight DESC, n.updated_at DESC
                        LIMIT ?""",
                    (*params, " ".join(tokens), max(1, limit)),
                ).fetchall()
            except sqlite3.OperationalError:
                return []
        return [_unified_node_from_row(r) for r in rows]

    def list_unified_node_embeddings(
        self,
        *,
        project_key: str | None = None,
        limit: int = 500,
        namespace: str = "global",
    ) -> dict[str, bytes]:
        clauses = ["namespace = ?", "embedding IS NOT NULL", "status != 'expired'", "valid_until IS NULL"]
        params: list[Any] = [namespace]
        if project_key is not None:
            clauses.append("project_key IN (?, 'global')")
            params.append(project_key)
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT node_id, embedding FROM unified_nodes WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC LIMIT ?",
                params,
            ).fetchall()
        return {_logical_id(namespace, row["node_id"]): bytes(row["embedding"]) for row in rows if row["embedding"]}

    def touch_unified_nodes(
        self, node_ids: Collection[str], *, boost_stability: bool = False, namespace: str = "global",
    ) -> None:
        clean = [nid.strip() for nid in node_ids if nid.strip()]
        if not clean:
            return
        now = utc_now_iso()
        with self._write_tx():
            for nid in clean:
                if boost_stability:
                    self._conn.execute(
                        """UPDATE unified_nodes
                           SET access_count = access_count + 1,
                               last_accessed_at = ?,
                               stability_hours = MIN(2160.0, stability_hours * 1.4)
                           WHERE node_id = ? AND namespace = ?""",
                        (now, _stored_id(namespace, nid), namespace),
                    )
                else:
                    self._conn.execute(
                        """UPDATE unified_nodes SET access_count = access_count + 1, last_accessed_at = ?
                           WHERE node_id = ? AND namespace = ?""",
                        (now, _stored_id(namespace, nid), namespace),
                    )

    def _upsert_unified_edge_locked(self, edge: UnifiedMemoryEdge) -> None:
        self._conn.execute(
            """INSERT INTO unified_edges (
                   edge_id, src_id, edge_kind, dst_id, label, weight, confidence, status,
                   source_episode_id, valid_from, valid_until, superseded_by, recorded_at,
                   project_key, namespace
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (edge_id) DO UPDATE SET
                   label = CASE WHEN excluded.label != '' THEN excluded.label ELSE unified_edges.label END,
                   weight = excluded.weight,
                   confidence = excluded.confidence,
                   status = excluded.status,
                   valid_until = excluded.valid_until,
                   superseded_by = COALESCE(excluded.superseded_by, unified_edges.superseded_by)
               WHERE unified_edges.namespace = excluded.namespace""",
            (
                _stored_id(edge.namespace, edge.edge_id), edge.src_id, edge.edge_kind, edge.dst_id, edge.label,
                float(edge.weight), float(edge.confidence), edge.status, edge.source_episode_id,
                edge.valid_from, edge.valid_until, edge.superseded_by, edge.recorded_at,
                edge.project_key, edge.namespace,
            ),
        )

    def upsert_unified_edge(self, edge: UnifiedMemoryEdge) -> None:
        with self._write_tx():
            self._upsert_unified_edge_locked(edge)

    def list_unified_edges(
        self,
        *,
        project_key: str | None = None,
        edge_kinds: Collection[UnifiedEdgeKind] | None = None,
        include_expired: bool = False,
        limit: int = 400,
        namespace: str = "global",
    ) -> list[UnifiedMemoryEdge]:
        clauses = ["namespace = ?"]
        params: list[Any] = [namespace]
        if project_key is not None:
            clauses.append("project_key IN (?, 'global')")
            params.append(project_key)
        if not include_expired:
            clauses.append("status != 'expired' AND valid_until IS NULL")
        if edge_kinds:
            kinds = tuple(edge_kinds)
            placeholders = ",".join("?" for _ in kinds)
            clauses.append(f"edge_kind IN ({placeholders})")
            params.extend(kinds)
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"""SELECT * FROM unified_edges
                    WHERE {' AND '.join(clauses)}
                    ORDER BY weight DESC, recorded_at DESC LIMIT ?""",
                params,
            ).fetchall()
        return [_unified_edge_from_row(r) for r in rows]

    def list_adjacent_unified_edges(
        self,
        node_ids: Collection[str],
        *,
        project_key: str | None = None,
        per_direction: int = 10,
        namespace: str = "global",
    ) -> list[UnifiedMemoryEdge]:
        edges: dict[str, UnifiedMemoryEdge] = {}
        with self._lock:
            for nid in dict.fromkeys(node_ids):
                for col in ("src_id", "dst_id"):
                    clauses = ["namespace = ?", f"{col} = ?", "status != 'expired'", "valid_until IS NULL"]
                    params: list[Any] = [namespace, nid]
                    if project_key is not None:
                        clauses.append("project_key IN (?, 'global')")
                        params.append(project_key)
                    params.append(per_direction)
                    rows = self._conn.execute(
                        f"""SELECT * FROM unified_edges
                            WHERE {' AND '.join(clauses)}
                            ORDER BY weight DESC, recorded_at DESC LIMIT ?""",
                        params,
                    ).fetchall()
                    for r in rows:
                        edges[r["edge_id"]] = _unified_edge_from_row(r)
        return list(edges.values())

    def reinforce_co_activation(
        self,
        node_ids: Collection[str],
        *,
        project_key: str,
        delta: float = 0.08,
        namespace: str = "global",
    ) -> int:
        ordered = sorted(dict.fromkeys(nid.strip() for nid in node_ids if nid.strip()))[:8]
        if len(ordered) < 2:
            return 0
        now = utc_now_iso()
        updated = 0
        with self._write_tx():
            for i in range(len(ordered)):
                for j in range(i + 1, len(ordered)):
                    a, b = ordered[i], ordered[j]
                    eid = f"coact:{a}__{b}"
                    stored_eid = _stored_id(namespace, eid)
                    row = self._conn.execute(
                        "SELECT weight FROM unified_edges WHERE edge_id = ? AND namespace = ?",
                        (stored_eid, namespace),
                    ).fetchone()
                    new_w = round(min(1.0, (float(row["weight"]) if row else 0.45) + delta), 4)
                    self._upsert_unified_edge_locked(
                        UnifiedMemoryEdge(
                            edge_id=eid,
                            src_id=a,
                            edge_kind="CO_ACTIVATED",
                            dst_id=b,
                            label="co_activated",
                            weight=new_w,
                            confidence=0.85,
                            status="active" if new_w >= 0.65 else "trial",
                            valid_from=now,
                            recorded_at=now,
                            project_key=project_key,
                            namespace=namespace,
                        )
                    )
                    updated += 1
        return updated

    def update_unified_credit(
        self,
        node_id: str,
        *,
        delta: float,
        promote_threshold: float = 0.72,
        demote_threshold: float = 0.28,
        namespace: str = "global",
    ) -> UnifiedMemoryNode | None:
        now = utc_now_iso()
        with self._write_tx():
            node = self.get_unified_node(node_id, namespace=namespace)
            if node is None:
                return None
            new_weight = round(max(0.1, min(1.0, node.credit_weight + delta)), 4)
            new_status = node.status
            valid_until = node.valid_until
            if node.status == "trial" and new_weight >= promote_threshold:
                new_status = "active"
            elif new_weight <= demote_threshold and not node.pinned:
                new_status = "expired"
                valid_until = now
            self._conn.execute(
                """UPDATE unified_nodes
                   SET credit_weight = ?, status = ?, valid_until = ?, updated_at = ?
                   WHERE node_id = ? AND namespace = ?""",
                (new_weight, new_status, valid_until, now, _stored_id(namespace, node_id), namespace),
            )
            return self.get_unified_node(node_id, namespace=namespace)

    def decay_and_prune_unified_edges(
        self,
        *,
        decay_factor: float = 0.90,
        prune_cutoff: float = 0.25,
        idle_hours: float = 168.0,
        now_iso: str | None = None,
        namespace: str = "global",
    ) -> tuple[int, int]:
        now_dt = datetime.fromisoformat((now_iso or utc_now_iso()).replace("Z", "+00:00"))
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        cutoff_iso = (now_dt - timedelta(hours=idle_hours)).isoformat()
        now_str = now_dt.isoformat()
        decayed = 0
        pruned = 0
        with self._write_tx():
            rows = self._conn.execute(
                """SELECT edge_id, weight, status, recorded_at, edge_kind
                   FROM unified_edges
                   WHERE namespace = ? AND valid_until IS NULL AND status != 'expired'
                     AND edge_kind IN ('CO_ACTIVATED', 'RELATES_TO', 'SOLVED_BY')""",
                (namespace,),
            ).fetchall()
            for r in rows:
                is_trial = r["status"] == "trial"
                is_idle = (r["recorded_at"] or "") <= cutoff_iso
                if not is_trial and not is_idle:
                    continue
                new_w = round(float(r["weight"]) * decay_factor, 4)
                decayed += 1
                if new_w < prune_cutoff:
                    self._conn.execute(
                        """UPDATE unified_edges SET weight = ?, status = 'expired', valid_until = ?
                           WHERE edge_id = ? AND namespace = ?""",
                        (new_w, now_str, r["edge_id"], namespace),
                    )
                    pruned += 1
                else:
                    self._conn.execute(
                        "UPDATE unified_edges SET weight = ? WHERE edge_id = ? AND namespace = ?",
                        (new_w, r["edge_id"], namespace),
                    )
        return decayed, pruned

    def unified_graph_stats(self, *, project_key: str | None = None, namespace: str = "global") -> dict[str, Any]:
        node_clauses = ["namespace = ?", "status != 'expired'", "valid_until IS NULL"]
        edge_clauses = ["namespace = ?", "status != 'expired'", "valid_until IS NULL"]
        params: list[Any] = [namespace]
        if project_key is not None:
            node_clauses.append("project_key IN (?, 'global')")
            edge_clauses.append("project_key IN (?, 'global')")
            params.append(project_key)
        with self._lock:
            node_rows = self._conn.execute(
                f"SELECT node_kind, COUNT(*) AS cnt FROM unified_nodes WHERE {' AND '.join(node_clauses)} GROUP BY node_kind",
                params,
            ).fetchall()
            edge_rows = self._conn.execute(
                f"SELECT edge_kind, COUNT(*) AS cnt FROM unified_edges WHERE {' AND '.join(edge_clauses)} GROUP BY edge_kind",
                params,
            ).fetchall()
            mig_rows = self._conn.execute("SELECT migration_key, migrated_at FROM unified_migration_log").fetchall()
        nodes_by_kind = {str(r["node_kind"]): int(r["cnt"]) for r in node_rows}
        edges_by_kind = {str(r["edge_kind"]): int(r["cnt"]) for r in edge_rows}
        return {
            "total_nodes": sum(nodes_by_kind.values()),
            "total_edges": sum(edges_by_kind.values()),
            "nodes_by_kind": nodes_by_kind,
            "edges_by_kind": edges_by_kind,
            "migrations": [{"key": r["migration_key"], "migrated_at": r["migrated_at"]} for r in mig_rows],
        }

    def close(self) -> None:
        if not self._owns_connection:
            return
        with self._lock:
            self._conn.close()
