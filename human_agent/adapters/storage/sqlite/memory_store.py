"""SQLite adapter for HCME v2 (single-file WAL + FTS5 + bi-temporal graph)."""

from __future__ import annotations

import json
import sqlite3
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
    updated_at TEXT NOT NULL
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
    created_at TEXT NOT NULL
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
    updated_at TEXT NOT NULL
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
    recorded_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_edges_active_src ON memory_edges(src_id, relation) WHERE valid_until IS NULL;
CREATE INDEX IF NOT EXISTS idx_edges_active_dst ON memory_edges(dst_id) WHERE valid_until IS NULL;
CREATE INDEX IF NOT EXISTS idx_episodes_project_time ON memory_episodes(project_key, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_episodes_topic_seq ON memory_episodes(topic_id, sequence ASC);
"""


def _episode_from_row(row: sqlite3.Row) -> MemoryEpisode:
    return MemoryEpisode(
        episode_id=row["episode_id"],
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
    )


def _node_from_row(row: sqlite3.Row) -> MemoryNode:
    return MemoryNode(
        node_id=row["node_id"],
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
    )


def _edge_from_row(row: sqlite3.Row) -> BiTemporalEdge:
    return BiTemporalEdge(
        edge_id=row["edge_id"],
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
    )


class SQLiteMemoryStore:
    """Single-file SQLite WAL store for HCME v2 topics, episodes, FTS5, and bi-temporal graph."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = RLock()
        with self._lock, self._conn:
            if self._db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_MEMORY_SCHEMA)

    def get_topic_state(self, topic_id: str) -> WorkingStateCard | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT working_state_json, last_compacted_seq FROM memory_topics WHERE topic_id = ?",
                (topic_id,),
            ).fetchone()
        if row is None:
            return None
        card = WorkingStateCard.from_dict(json.loads(row["working_state_json"]))
        card.last_compacted_seq = max(card.last_compacted_seq, int(row["last_compacted_seq"]))
        return card

    def save_topic_state(self, state: WorkingStateCard) -> None:
        now = utc_now_iso()
        state.updated_at = now
        payload = json.dumps(state.to_dict(), ensure_ascii=False)
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO memory_topics (topic_id, project_key, title, status, working_state_json, last_compacted_seq, updated_at)
                   VALUES (?, ?, ?, 'active', ?, ?, ?)
                   ON CONFLICT (topic_id) DO UPDATE SET
                     project_key = excluded.project_key,
                     title = excluded.title,
                     working_state_json = excluded.working_state_json,
                     last_compacted_seq = excluded.last_compacted_seq,
                     updated_at = excluded.updated_at""",
                (state.topic_id, state.project_key, state.title or state.topic_id, payload, state.last_compacted_seq, now),
            )

    def list_topics(self, project_key: str | None = None, limit: int = 30) -> list[WorkingStateCard]:
        with self._lock:
            if project_key is not None:
                rows = self._conn.execute(
                    "SELECT working_state_json FROM memory_topics WHERE project_key = ? ORDER BY updated_at DESC LIMIT ?",
                    (project_key, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT working_state_json FROM memory_topics ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [WorkingStateCard.from_dict(json.loads(r["working_state_json"])) for r in rows]

    def mark_compacted_seq(self, topic_id: str, sequence: int) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE memory_topics SET last_compacted_seq = MAX(last_compacted_seq, ?) WHERE topic_id = ?",
                (sequence, topic_id),
            )

    def save_episode(self, episode: MemoryEpisode, embedding: bytes | None = None) -> None:
        artifacts_json = json.dumps(episode.artifact_paths, ensure_ascii=False)
        title_tokens = " ".join(cjk_fts_tokens((episode.summary or episode.user_text[:80]).casefold()))
        body_tokens = " ".join(cjk_fts_tokens(f"{episode.user_text}\n{episode.assistant_text}".casefold()))
        artifact_tokens = " ".join(cjk_fts_tokens(" ".join(episode.artifact_paths).casefold()))
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO memory_episodes (
                       episode_id, session_id, topic_id, project_key, sequence,
                       user_text, assistant_text, summary, artifact_paths_json,
                       importance, stability_hours, access_count, last_accessed_at,
                       embedding, created_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (episode_id) DO UPDATE SET
                       assistant_text = excluded.assistant_text,
                       summary = excluded.summary,
                       artifact_paths_json = excluded.artifact_paths_json,
                       importance = MAX(memory_episodes.importance, excluded.importance),
                       embedding = COALESCE(excluded.embedding, memory_episodes.embedding)""",
                (
                    episode.episode_id, episode.session_id, episode.topic_id, episode.project_key, episode.sequence,
                    episode.user_text, episode.assistant_text, episode.summary, artifacts_json,
                    episode.importance, episode.stability_hours, episode.access_count, episode.last_accessed_at,
                    embedding, episode.created_at,
                ),
            )
            self._conn.execute("DELETE FROM memory_episodes_fts WHERE episode_id = ?", (episode.episode_id,))
            self._conn.execute(
                "INSERT INTO memory_episodes_fts (episode_id, title_tokens, body_tokens, artifact_tokens) VALUES (?, ?, ?, ?)",
                (episode.episode_id, title_tokens, body_tokens, artifact_tokens),
            )

    def get_episode(self, episode_id: str) -> MemoryEpisode | None:
        clean_id = episode_id.removeprefix("mem://ep/").strip()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM memory_episodes WHERE episode_id = ?", (clean_id,),
            ).fetchone()
        return _episode_from_row(row) if row else None

    def list_topic_episodes(self, topic_id: str, *, after_seq: int = 0, limit: int = 40) -> list[MemoryEpisode]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM (
                       SELECT * FROM memory_episodes
                       WHERE topic_id = ? AND sequence > ?
                       ORDER BY sequence DESC, created_at DESC LIMIT ?
                   ) ORDER BY sequence ASC, created_at ASC""",
                (topic_id, after_seq, limit),
            ).fetchall()
        return [_episode_from_row(r) for r in rows]

    def list_recent_episodes(
        self, *, project_key: str | None = None, max_age_hours: float | None = 96.0, limit: int = 50,
    ) -> list[MemoryEpisode]:
        clauses: list[str] = []
        params: list[Any] = []
        if project_key is not None:
            clauses.append("project_key = ?")
            params.append(project_key)
        if max_age_hours is not None:
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=max_age_hours)).isoformat()
            clauses.append("created_at >= ?")
            params.append(cutoff)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM memory_episodes {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [_episode_from_row(r) for r in rows]

    def search_episodes_fts(self, query: str, limit: int = 30) -> list[MemoryEpisode]:
        tokens = cjk_fts_tokens(query.casefold())
        # Keep strictly alphanumeric or CJK tokens for safe FTS5 MATCH syntax.
        safe_tokens = [tok.replace('"', "") for tok in tokens if tok.strip() and '"' not in tok]
        unique = list(dict.fromkeys(safe_tokens))[:16]
        if not unique:
            return []
        match_expr = " OR ".join(f'"{tok}"' for tok in unique)
        with self._lock:
            try:
                rows = self._conn.execute(
                    """SELECT e.* FROM memory_episodes_fts AS f
                       JOIN memory_episodes AS e ON e.episode_id = f.episode_id
                       WHERE memory_episodes_fts MATCH ?
                       ORDER BY bm25(memory_episodes_fts) ASC, e.created_at DESC
                       LIMIT ?""",
                    (match_expr, limit),
                ).fetchall()
            except sqlite3.OperationalError:
                return []
        return [_episode_from_row(r) for r in rows]

    def list_episode_embeddings(self, episode_ids: list[str] | None = None, limit: int = 500) -> dict[str, bytes]:
        with self._lock:
            if episode_ids is not None:
                if not episode_ids:
                    return {}
                placeholders = ",".join("?" for _ in episode_ids)
                rows = self._conn.execute(
                    f"SELECT episode_id, embedding FROM memory_episodes WHERE embedding IS NOT NULL AND episode_id IN ({placeholders})",
                    episode_ids,
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT episode_id, embedding FROM memory_episodes WHERE embedding IS NOT NULL ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return {row["episode_id"]: bytes(row["embedding"]) for row in rows if row["embedding"]}

    def touch_episodes(self, episode_ids: list[str], *, boost_stability: bool = False) -> None:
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
                           WHERE episode_id = ?""",
                        (now, eid),
                    )
                else:
                    self._conn.execute(
                        "UPDATE memory_episodes SET access_count = access_count + 1, last_accessed_at = ? WHERE episode_id = ?",
                        (now, eid),
                    )

    def upsert_node(self, node: MemoryNode, embedding: bytes | None = None) -> None:
        now = utc_now_iso()
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO memory_nodes (
                       node_id, node_type, project_key, title, summary,
                       pinned, stability_hours, access_count, last_accessed_at,
                       embedding, created_at, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (node_id) DO UPDATE SET
                       title = excluded.title,
                       summary = excluded.summary,
                       pinned = MAX(memory_nodes.pinned, excluded.pinned),
                       stability_hours = MAX(memory_nodes.stability_hours, excluded.stability_hours),
                       embedding = COALESCE(excluded.embedding, memory_nodes.embedding),
                       updated_at = ?""",
                (
                    node.node_id, node.node_type, node.project_key, node.title, node.summary,
                    1 if node.pinned else 0, node.stability_hours, node.access_count, node.last_accessed_at,
                    embedding, node.created_at, now, now,
                ),
            )

    def get_node(self, node_id: str) -> MemoryNode | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM memory_nodes WHERE node_id = ?", (node_id,)).fetchone()
        return _node_from_row(row) if row else None

    def list_nodes(self, *, project_key: str | None = None, limit: int = 200) -> list[MemoryNode]:
        with self._lock:
            if project_key is not None:
                rows = self._conn.execute(
                    "SELECT * FROM memory_nodes WHERE project_key IN (?, 'global') ORDER BY pinned DESC, updated_at DESC LIMIT ?",
                    (project_key, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM memory_nodes ORDER BY pinned DESC, updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [_node_from_row(r) for r in rows]

    def list_node_embeddings(self, limit: int = 500) -> dict[str, bytes]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT node_id, embedding FROM memory_nodes WHERE embedding IS NOT NULL ORDER BY updated_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return {row["node_id"]: bytes(row["embedding"]) for row in rows if row["embedding"]}

    def touch_nodes(self, node_ids: list[str], *, boost_stability: bool = False) -> None:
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
                           WHERE node_id = ?""",
                        (now, nid),
                    )
                else:
                    self._conn.execute(
                        "UPDATE memory_nodes SET access_count = access_count + 1, last_accessed_at = ? WHERE node_id = ?",
                        (now, nid),
                    )

    def insert_edge(self, edge: BiTemporalEdge) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO memory_edges (
                       edge_id, src_id, relation, dst_id, fact_text, source_episode_id,
                       confidence, weight, valid_from, valid_until, superseded_by, recorded_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (edge_id) DO UPDATE SET
                       fact_text = excluded.fact_text,
                       confidence = excluded.confidence,
                       weight = excluded.weight,
                       valid_until = excluded.valid_until,
                       superseded_by = excluded.superseded_by""",
                (
                    edge.edge_id, edge.src_id, edge.relation, edge.dst_id, edge.fact_text,
                    edge.source_episode_id, edge.confidence, edge.weight,
                    edge.valid_from, edge.valid_until, edge.superseded_by, edge.recorded_at,
                ),
            )

    def invalidate_edge(self, edge_id: str, *, valid_until: str, superseded_by: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE memory_edges SET valid_until = ?, superseded_by = ? WHERE edge_id = ? AND valid_until IS NULL",
                (valid_until, superseded_by, edge_id),
            )

    def list_active_edges(
        self, *, src_id: str | None = None, relation: str | None = None, limit: int = 400,
    ) -> list[BiTemporalEdge]:
        clauses = ["valid_until IS NULL"]
        params: list[Any] = []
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

    def list_edges(self, *, include_historical: bool = False, limit: int = 100) -> list[BiTemporalEdge]:
        where = "" if include_historical else "WHERE valid_until IS NULL"
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM memory_edges {where} ORDER BY recorded_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [_edge_from_row(r) for r in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
