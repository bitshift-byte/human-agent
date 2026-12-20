"""Standalone lightweight SQLite store for sanitized metadata-only shadow observations."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any


_SCHEMA = """
CREATE TABLE IF NOT EXISTS shadow_delivery_observations (
    root_task_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    task_kind TEXT NOT NULL,
    organ_id TEXT NOT NULL,
    first_pass INTEGER NOT NULL,
    failed_check_keys_json TEXT NOT NULL,
    duration_ms REAL NOT NULL,
    intuition_item_ids_json TEXT NOT NULL,
    recorded_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_shadow_obs_session ON shadow_delivery_observations(session_id);
CREATE INDEX IF NOT EXISTS idx_shadow_obs_recorded ON shadow_delivery_observations(recorded_at);
"""


class SQLiteShadowStore:
    """Stores shadow delivery metadata separately so brain.db and memory.db schemas remain untouched."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._lock = threading.RLock()
        target = str(db_path)
        if target != ":memory:":
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(target, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            if target != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(_SCHEMA)

    def save(self, record: dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT OR REPLACE INTO shadow_delivery_observations (
                       root_task_id, session_id, task_kind, organ_id, first_pass,
                       failed_check_keys_json, duration_ms, intuition_item_ids_json, recorded_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(record["root_task_id"]),
                    str(record.get("session_id") or ""),
                    str(record.get("task_kind") or "general"),
                    str(record.get("organ_id") or "unknown"),
                    int(bool(record.get("first_pass"))),
                    json.dumps(list(record.get("failed_check_keys") or ()), ensure_ascii=False),
                    float(record.get("duration_ms") or 0.0),
                    json.dumps(list(record.get("intuition_item_ids") or ()), ensure_ascii=False),
                    float(record.get("recorded_at") or 0.0),
                ),
            )

    def list_recent(self, *, limit: int = 500) -> list[dict[str, Any]]:
        cap = max(1, int(limit))
        with self._lock:
            rows = self._conn.execute(
                """SELECT root_task_id, session_id, task_kind, organ_id, first_pass,
                          failed_check_keys_json, duration_ms, intuition_item_ids_json, recorded_at
                   FROM (
                       SELECT * FROM shadow_delivery_observations
                       ORDER BY recorded_at DESC LIMIT ?
                   ) ORDER BY recorded_at ASC""",
                (cap,),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            try:
                failed = json.loads(row["failed_check_keys_json"])
            except json.JSONDecodeError:
                failed = []
            try:
                items = json.loads(row["intuition_item_ids_json"])
            except json.JSONDecodeError:
                items = []
            result.append(
                {
                    "root_task_id": row["root_task_id"],
                    "session_id": row["session_id"],
                    "task_kind": row["task_kind"],
                    "organ_id": row["organ_id"],
                    "first_pass": bool(row["first_pass"]),
                    "failed_check_keys": tuple(str(k) for k in failed if str(k)),
                    "duration_ms": float(row["duration_ms"]),
                    "intuition_item_ids": tuple(str(i) for i in items if str(i)),
                    "recorded_at": float(row["recorded_at"]),
                }
            )
        return result

    def purge(self, *, session_id: str | None = None, root_task_id: str | None = None) -> int:
        with self._lock, self._conn:
            if session_id is None and root_task_id is None:
                cur = self._conn.execute("DELETE FROM shadow_delivery_observations")
                return int(cur.rowcount or 0)
            clauses: list[str] = []
            params: list[str] = []
            if session_id is not None:
                clauses.append("session_id = ?")
                params.append(session_id)
            if root_task_id is not None:
                clauses.append("root_task_id = ?")
                params.append(root_task_id)
            cur = self._conn.execute(
                f"DELETE FROM shadow_delivery_observations WHERE {' OR '.join(clauses)}",
                tuple(params),
            )
            return int(cur.rowcount or 0)

    def count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM shadow_delivery_observations").fetchone()
            return int(row[0] if row else 0)

    def close(self) -> None:
        with self._lock:
            self._conn.close()
