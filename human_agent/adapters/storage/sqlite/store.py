"""SQLite graph storage with indexed dendrite recall and weighted adjacency."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable, Collection
from dataclasses import replace
from pathlib import Path

from human_agent.adapters.embedding.hybrid_embedder import HybridEmbeddingProvider, semantic_cluster_ids
from human_agent.contracts import (
    HabitExperience,
    HabitFeedback,
    Neuron,
    NeuronType,
    PeerObservation,
    Synapse,
    SynapseStatus,
    UnifiedMemoryEdge,
    UnifiedMemoryNode,
    cjk_fts_tokens,
    is_short_ascii_cue,
    short_ascii_cues,
    utc_now_iso,
)
from human_agent.ports import EmbeddingProvider

from . import experience
from .conversations import SQLiteConversationStore
from .dynamic_organs import SQLiteDynamicOrganStore
from .memory_store import SQLiteMemoryStore
from .organ_records import SQLiteOrganRecordStore
from .proactive import SQLiteProactiveStore
from .proprioception import SQLiteProprioceptionStore
from .unified_migration import migrate_into_unified_graph


class SQLiteGraphStore:
    """Store the graph and its searchable cues in a single SQLite database."""

    _MAX_CANDIDATES_PER_QUERY = 32
    _MAX_EXACT_CUE_CHARS = 64
    _MAX_EXACT_QUERY_CHARS = 1024
    _DENDRITE_INDEX_VERSION = 1

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        embedder: EmbeddingProvider | None = None,
    ) -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._embedder: EmbeddingProvider = embedder or HybridEmbeddingProvider()
        self._lock = threading.RLock()
        self._memory: SQLiteMemoryStore | None = None
        self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        try:
            schema_sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
            self._conn.executescript(schema_sql)
            with self._conn:
                self._conn.execute("BEGIN IMMEDIATE")
                self._ensure_migrations()
        except BaseException:
            self._conn.close()
            raise

    def _ensure_migrations(self) -> None:
        SQLiteDynamicOrganStore.ensure_schema(self._conn)
        experience.ensure_schema(self._conn)
        columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(neurons)")}
        if "habit_origin" not in columns:
            self._conn.execute("ALTER TABLE neurons ADD COLUMN habit_origin TEXT NOT NULL DEFAULT 'unknown'")
        synapse_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(synapses)")}
        if "last_decay_night" not in synapse_columns:
            self._conn.execute("ALTER TABLE synapses ADD COLUMN last_decay_night TEXT")
        note_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(limb_plan_notes)")}
        if "created_at" not in note_columns:
            self._conn.execute("ALTER TABLE limb_plan_notes ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
        fts_columns = {row["name"] for row in self._conn.execute("PRAGMA table_info(neurons_fts)")}
        legacy_fts = not {"single_cues", "cluster_tokens"} <= fts_columns
        index_version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if "embedding_blob" not in columns:
            self._conn.execute("ALTER TABLE neurons ADD COLUMN embedding_blob BLOB")
        if "retired_at" not in columns:
            self._conn.execute("ALTER TABLE neurons ADD COLUMN retired_at TEXT")
            # A legacy habit with edges is retired only when all of those edges have closed.
            self._conn.execute(
                """
                UPDATE neurons
                SET retired_at = (
                    SELECT MAX(COALESCE(valid_until, last_fired_at, valid_from))
                    FROM synapses WHERE from_id = neurons.neuron_id OR to_id = neurons.neuron_id
                )
                WHERE neuron_type = 'habit'
                  AND NOT EXISTS (
                      SELECT 1 FROM synapses WHERE from_id = neurons.neuron_id
                        AND status != 'expired' AND valid_until IS NULL
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM synapses WHERE to_id = neurons.neuron_id
                        AND status != 'expired' AND valid_until IS NULL
                  )
                """
            )
        # Backfill only never-linked preferences. Historical edges can encode a deliberate retirement.
        standalone = self._conn.execute("""
            SELECT neuron_id FROM neurons
            WHERE neuron_type = 'habit' AND retired_at IS NULL AND length(topic_key) > 0
              AND topic_key NOT GLOB 'cli_combo_*'
              AND NOT EXISTS (SELECT 1 FROM synapses WHERE from_id = neurons.neuron_id)
              AND NOT EXISTS (SELECT 1 FROM synapses WHERE to_id = neurons.neuron_id)
        """).fetchall()
        for row in standalone:
            self._write_synapse(Synapse.habit_feedback(row["neuron_id"]))
        if legacy_fts:
            self._conn.execute("DROP TABLE neurons_fts")
            self._conn.execute("CREATE VIRTUAL TABLE neurons_fts USING fts5(search_tokens, single_cues, cluster_tokens)")
        if (
            "retired_at" not in columns or "embedding_blob" not in columns or legacy_fts
            or index_version < self._DENDRITE_INDEX_VERSION
        ):
            self._conn.execute("DELETE FROM neuron_search_rows")
            self._conn.execute("DELETE FROM neurons_fts")
            self._conn.execute("DELETE FROM neuron_dendrite_cues")
            rows = self._conn.execute("SELECT * FROM neurons WHERE retired_at IS NULL")
            for row in rows:
                neuron = self._row_to_neuron(row)
                doc_text = self._neuron_embed_text(neuron)
                if row["embedding_blob"] is None:
                    self._conn.execute(
                        "UPDATE neurons SET embedding_blob = ? WHERE neuron_id = ?",
                        (self._embedder.embed_one(doc_text), neuron.neuron_id),
                    )
                self._index_neuron(neuron, doc_text)
        if index_version < self._DENDRITE_INDEX_VERSION:
            self._conn.execute(f"PRAGMA user_version = {self._DENDRITE_INDEX_VERSION}")

    def evaluation_receipts(self, workspace: Path, roots: list[str], session_id: str) -> dict:
        from .evaluation import evaluation_receipts

        return evaluation_receipts(self._conn, self._lock, workspace, roots, session_id)

    def open_conversations(self) -> SQLiteConversationStore:
        return SQLiteConversationStore(self._conn, self._lock, memory=self.open_memory())

    @property
    def memory_db_path(self) -> str | Path:
        """Unified V3.0 single-database path (memory lives inside brain.db)."""
        return self._db_path if self._db_path == ":memory:" else Path(self._db_path)

    @property
    def legacy_memory_db_path(self) -> Path | None:
        if self._db_path == ":memory:":
            return None
        return Path(self._db_path).with_name("memory.db")

    def open_memory(self) -> SQLiteMemoryStore:
        with self._lock:
            if self._memory is None:
                self._memory = SQLiteMemoryStore(
                    self._db_path, conn=self._conn, lock=self._lock,
                )
                migrate_into_unified_graph(
                    self._conn,
                    self._lock,
                    legacy_memory_db=self.legacy_memory_db_path,
                    embedder=self._embedder,
                )
            return self._memory

    def open_proactive(self, *, project_key: str | None = None) -> SQLiteProactiveStore:
        return SQLiteProactiveStore(self._conn, self._lock, project_key)

    def open_proprioception(self, workspace: Path) -> SQLiteProprioceptionStore:
        return SQLiteProprioceptionStore(self._conn, self._lock, workspace)

    def open_organ_records(self) -> SQLiteOrganRecordStore:
        return SQLiteOrganRecordStore(self)

    def open_dynamic_organs(self, workspace: Path, *, desktop_root: Path | None = None) -> SQLiteDynamicOrganStore:
        return SQLiteDynamicOrganStore(self, workspace, desktop_root=desktop_root)

    def checkpoint_wal(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()

    def close(self) -> None:
        with self._lock:
            try:
                if self._memory is not None:
                    self._memory.close()
            finally:
                self._conn.close()

    @staticmethod
    def _neuron_embed_text(neuron: Neuron) -> str:
        cues = " ".join(neuron.trigger_cues)
        return f"{neuron.title} {cues} {neuron.core_summary}"

    def _index_neuron(self, neuron: Neuron, doc_text: str) -> None:
        # A stable integer key keeps index updates independent of the neuron table's implicit row IDs.
        search_id = self._conn.execute(
            """
            INSERT INTO neuron_search_rows (neuron_id) VALUES (?)
            ON CONFLICT(neuron_id) DO UPDATE SET neuron_id = excluded.neuron_id
            RETURNING search_id
            """,
            (neuron.neuron_id,),
        ).fetchone()["search_id"]
        cues = {cue.lower().strip() for cue in [neuron.title, *neuron.trigger_cues]} - {""}
        # Keep one-character cues usable inside unsegmented input, including punctuation and symbols.
        single_cues = " ".join(f"u{ord(cue):x}" for cue in sorted(cues) if len(cue) == 1)
        self._conn.execute("DELETE FROM neurons_fts WHERE rowid = ?", (search_id,))
        self._conn.execute(
            "INSERT INTO neurons_fts (rowid, search_tokens, single_cues, cluster_tokens) VALUES (?, ?, ?, ?)",
            (search_id, " ".join(cjk_fts_tokens(doc_text)), single_cues, " ".join(semantic_cluster_ids(doc_text))),
        )
        self._conn.execute("DELETE FROM neuron_dendrite_cues WHERE neuron_id = ?", (neuron.neuron_id,))
        self._conn.executemany(
            "INSERT INTO neuron_dendrite_cues (cue_length, cue, neuron_id) VALUES (?, ?, ?)",
            [(len(cue), cue, neuron.neuron_id) for cue in cues if len(cue) <= self._MAX_EXACT_CUE_CHARS],
        )

    def _remove_search_rows(self, neuron_ids_json: str) -> None:
        self._conn.execute(
            """
            DELETE FROM neurons_fts WHERE rowid IN (
                SELECT search_id FROM neuron_search_rows
                WHERE neuron_id IN (SELECT value FROM json_each(?))
            )
            """,
            (neuron_ids_json,),
        )
        self._conn.execute(
            "DELETE FROM neuron_search_rows WHERE neuron_id IN (SELECT value FROM json_each(?))",
            (neuron_ids_json,),
        )
        self._conn.execute(
            "DELETE FROM neuron_dendrite_cues WHERE neuron_id IN (SELECT value FROM json_each(?))",
            (neuron_ids_json,),
        )

    def upsert_neuron(self, neuron: Neuron) -> None:
        doc_text = self._neuron_embed_text(neuron)
        emb_blob = self._embedder.embed_one(doc_text)
        with self._lock, self._conn:
            self._write_neuron(neuron, doc_text, emb_blob)

    def _write_neuron(self, neuron: Neuron, doc_text: str, emb_blob: bytes) -> None:
        result = self._conn.execute(
            """
            INSERT INTO neurons (
                neuron_id, neuron_type, title, trigger_cues_json, core_summary, doc_path,
                topic_key, activation_count, last_activated_at, embedding_blob, retired_at, habit_origin
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(neuron_id) DO UPDATE SET
                neuron_type = excluded.neuron_type,
                title = excluded.title,
                trigger_cues_json = excluded.trigger_cues_json,
                core_summary = excluded.core_summary,
                doc_path = excluded.doc_path,
                topic_key = excluded.topic_key,
                activation_count = excluded.activation_count,
                last_activated_at = excluded.last_activated_at,
                embedding_blob = excluded.embedding_blob,
                retired_at = excluded.retired_at,
                habit_origin = CASE WHEN neurons.habit_origin = 'explicit' OR excluded.habit_origin = 'unknown'
                                    THEN neurons.habit_origin ELSE excluded.habit_origin END
            WHERE neurons.retired_at IS NULL
            """,
            (
                neuron.neuron_id, neuron.neuron_type.value, neuron.title,
                json.dumps(neuron.trigger_cues, ensure_ascii=False),
                neuron.core_summary, neuron.doc_path, neuron.topic_key, neuron.activation_count,
                neuron.last_activated_at, emb_blob, neuron.retired_at, neuron.habit_origin,
            ),
        )
        if result.rowcount:
            if neuron.retired_at is None:
                self._index_neuron(neuron, doc_text)
            else:
                self._retire_connections([neuron.neuron_id], neuron.retired_at)
            self._mirror_neuron_to_unified(neuron, emb_blob)

    def _mirror_neuron_to_unified(self, neuron: Neuron, emb_blob: bytes | None) -> None:
        if self._memory is None:
            return
        if neuron.neuron_type == NeuronType.HABIT:
            kind = "habit"
            status = "expired" if neuron.retired_at else ("active" if neuron.habit_origin == "explicit" else "trial")
            credit = 0.88 if neuron.habit_origin == "explicit" else 0.62
        elif neuron.neuron_type in (NeuronType.ORGAN, NeuronType.PEER):
            kind = "actor"
            status = "expired" if neuron.retired_at else "active"
            credit = 0.85 if neuron.neuron_type == NeuronType.ORGAN else 0.65
        else:
            kind = "fact"
            status = "expired" if neuron.retired_at else "active"
            credit = 0.75
        now = utc_now_iso()
        self._memory._upsert_unified_node_locked(
            UnifiedMemoryNode(
                node_id=neuron.neuron_id,
                node_kind=kind,
                project_key="global",
                title=neuron.title,
                summary=" ".join(neuron.core_summary.split())[:80],
                pointer_uri=neuron.doc_path or "",
                status=status,
                credit_weight=credit,
                pinned=(kind == "habit" and neuron.habit_origin == "explicit"),
                stability_hours=720.0 if kind in ("habit", "actor") else 360.0,
                access_count=neuron.activation_count,
                last_accessed_at=neuron.last_activated_at,
                valid_from=now,
                valid_until=neuron.retired_at,
                created_at=now,
                updated_at=now,
                metadata={
                    "legacy_neuron_type": neuron.neuron_type.value,
                    "topic_key": neuron.topic_key or "",
                    "trigger_cues": list(neuron.trigger_cues),
                    "habit_origin": neuron.habit_origin,
                    **({"actor_role": neuron.neuron_type.value} if kind == "actor" else {}),
                },
                namespace="global",
            ),
            embedding=emb_blob,
        )

    def _fts_candidates(self, terms: dict[str, list[str]], limit: int) -> list[str]:
        match_expr = " OR ".join(f'{column}:"{token}"' for column, tokens in terms.items() for token in tokens)
        if not match_expr:
            return []
        rows = self._conn.execute(
            """
            SELECT keys.neuron_id
            FROM neurons_fts JOIN neuron_search_rows AS keys ON keys.search_id = neurons_fts.rowid
            WHERE neurons_fts MATCH ?
            ORDER BY rank LIMIT ?
            """,
            (match_expr, limit),
        )
        return [row["neuron_id"] for row in rows]

    def search_dendrite_seeds(self, cue_text: str, limit: int = 5) -> dict[str, float]:
        """Retrieve bounded exact, lexical and synonym candidates for vector reranking."""
        return self._search_dendrite_seeds(cue_text, limit, use_embeddings=True)

    def search_local_dendrite_seeds(self, cue_text: str, limit: int = 5) -> dict[str, float]:
        """Search the same cue indexes without invoking the configured embedding provider."""
        return self._search_dendrite_seeds(cue_text, limit, use_embeddings=False)

    def _search_dendrite_seeds(self, cue_text: str, limit: int, *, use_embeddings: bool) -> dict[str, float]:
        if limit <= 0:
            return {}
        candidate_limit = min(max(limit * 2, 8), self._MAX_CANDIDATES_PER_QUERY)
        short_tokens = short_ascii_cues(cue_text)
        lexical_terms = {
            "search_tokens": list(dict.fromkeys(cjk_fts_tokens(cue_text)))[:64],
            "single_cues": [f"u{ord(char):x}" for char in list(dict.fromkeys(cue_text.lower()))[:64]
                            if not is_short_ascii_cue(char) or char in short_tokens],
        }
        with self._lock:
            exact_ids = self._exact_cue_candidates(cue_text, min(limit, candidate_limit), short_tokens)
            lexical_ids = self._fts_candidates(lexical_terms, candidate_limit)
            semantic_ids = self._fts_candidates({"cluster_tokens": semantic_cluster_ids(cue_text)}, candidate_limit)
            candidate_ids = list(dict.fromkeys(exact_ids + lexical_ids + semantic_ids))[
                : self._MAX_CANDIDATES_PER_QUERY * 2
            ]
            if not candidate_ids:
                return {}
            rows = self._conn.execute(
                """
                SELECT neuron_id, embedding_blob FROM neurons
                WHERE neuron_id IN (SELECT value FROM json_each(?)) AND retired_at IS NULL
                """,
                (json.dumps(candidate_ids),),
            ).fetchall()

        live_ids = {row["neuron_id"] for row in rows}
        vector_rows = [row for row in rows if row["embedding_blob"]]
        combined: dict[str, float] = {}
        if vector_rows and use_embeddings:
            query_blob = self._embedder.embed_one(cue_text)
            cos_scores = self._embedder.similarity_scores(
                query_blob, [row["embedding_blob"] for row in vector_rows],
            )
            vec_ranked = sorted(
                ((row["neuron_id"], sim) for row, sim in zip(vector_rows, cos_scores) if sim >= 0.22),
                key=lambda item: (-item[1], item[0]),
            )
            for rank, (neuron_id, sim) in enumerate(vec_ranked):
                combined[neuron_id] = min(0.95, sim * 0.85 + 0.15 / (rank + 1))

        for rank, neuron_id in enumerate(semantic_ids):
            combined[neuron_id] = max(combined.get(neuron_id, 0.0), 0.33 + 0.14 / (rank + 1))
        # When a recognized topic supplies candidates, a stray shared word carries less weight.
        lexical_floor, lexical_boost = (0.24, 0.20) if semantic_ids else (0.32, 0.35)
        for rank, neuron_id in enumerate(lexical_ids):
            combined[neuron_id] = min(
                0.98, max(combined.get(neuron_id, 0.0), lexical_floor) + lexical_boost / (rank + 1),
            )
        for rank, neuron_id in enumerate(exact_ids):
            combined[neuron_id] = 0.99 + 0.01 / (rank + 1)

        top_items = sorted(
            ((neuron_id, score) for neuron_id, score in combined.items() if neuron_id in live_ids and score >= 0.28),
            key=lambda item: (-item[1], item[0]),
        )[:limit]
        return {neuron_id: round(score, 4) for neuron_id, score in top_items}

    def _exact_cue_candidates(self, cue_text: str, limit: int, short_tokens: set[str]) -> list[str]:
        query = cue_text.lower()
        windows = (query,)
        if len(query) > self._MAX_EXACT_QUERY_CHARS:
            half = self._MAX_EXACT_QUERY_CHARS // 2
            windows = (query[:half], query[-half:])

        # Step between lengths with index seeks even when many neurons share a cue.
        lengths = self._conn.execute(
            """
            WITH RECURSIVE lengths(n) AS (
                SELECT MIN(cue_length) FROM neuron_dendrite_cues WHERE cue_length <= :max_length
                UNION ALL
                SELECT (SELECT MIN(cue_length) FROM neuron_dendrite_cues
                        WHERE cue_length > lengths.n AND cue_length <= :max_length)
                FROM lengths WHERE lengths.n IS NOT NULL
            )
            SELECT n FROM lengths WHERE n IS NOT NULL
            """,
            {"max_length": min(self._MAX_EXACT_CUE_CHARS, max(map(len, windows)))},
        )
        fragments = {
            window[start : start + span]
            for (span,) in lengths
            for window in windows
            for start in range(len(window) - span + 1)
        }
        fragments = {cue for cue in fragments if not is_short_ascii_cue(cue) or cue in short_tokens}
        if not fragments:
            return []

        rows = self._conn.execute(
            """
            SELECT hit.neuron_id, MAX(length(fragment.value)) AS matched_length
            FROM json_each(:fragments) AS fragment
            CROSS JOIN neurons AS hit
            WHERE hit.retired_at IS NULL AND hit.neuron_id IN (
                SELECT neuron_id FROM neuron_dendrite_cues
                WHERE cue_length = length(fragment.value) AND cue = fragment.value
                ORDER BY neuron_id LIMIT :limit
            )
            GROUP BY hit.neuron_id ORDER BY matched_length DESC, hit.neuron_id LIMIT :limit
            """,
            {"fragments": json.dumps(list(fragments), ensure_ascii=False), "limit": limit},
        )
        return [row["neuron_id"] for row in rows]

    def get_neuron(self, neuron_id: str) -> Neuron | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM neurons WHERE neuron_id = ?", (neuron_id,)).fetchone()
        return self._row_to_neuron(row) if row else None

    def get_neurons(self, neuron_ids: Collection[str]) -> list[Neuron]:
        if not neuron_ids:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM neurons WHERE neuron_id IN (SELECT value FROM json_each(?)) AND retired_at IS NULL",
                (json.dumps(list(neuron_ids)),),
            ).fetchall()
        return [self._row_to_neuron(row) for row in rows]

    def list_neurons(self) -> list[Neuron]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM neurons ORDER BY neuron_id").fetchall()
        return [self._row_to_neuron(row) for row in rows]

    def upsert_synapse(self, synapse: Synapse) -> None:
        with self._lock, self._conn:
            saved = self._write_synapse(synapse)
            if saved and (synapse.valid_until is not None or synapse.status == SynapseStatus.EXPIRED):
                self._retire_disconnected_habits(
                    synapse, synapse.valid_until or synapse.last_fired_at or synapse.valid_from,
                )

    def _write_synapse(self, synapse: Synapse) -> bool:
        result = self._conn.execute(
            """
            INSERT INTO synapses (
                edge_id, from_id, to_id, weight, status, success_streak, valid_from, valid_until, last_fired_at,
                last_decay_night
            )
            SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            WHERE ? OR NOT EXISTS (
                SELECT 1 FROM neurons WHERE neuron_id IN (?, ?) AND retired_at IS NOT NULL
            )
            ON CONFLICT(edge_id) DO UPDATE SET
                from_id = excluded.from_id,
                to_id = excluded.to_id,
                weight = excluded.weight,
                status = excluded.status,
                success_streak = excluded.success_streak,
                valid_from = excluded.valid_from,
                valid_until = excluded.valid_until,
                last_fired_at = excluded.last_fired_at,
                last_decay_night = COALESCE(excluded.last_decay_night, synapses.last_decay_night)
            WHERE synapses.status != 'expired' AND synapses.valid_until IS NULL
            """,
            (
                synapse.edge_id, synapse.from_id, synapse.to_id, synapse.weight, synapse.status.value,
                synapse.success_streak, synapse.valid_from, synapse.valid_until, synapse.last_fired_at, synapse.last_decay_night,
                synapse.status == SynapseStatus.EXPIRED or synapse.valid_until is not None,
                synapse.from_id, synapse.to_id,
            ),
        )
        if result.rowcount > 0 and self._memory is not None and synapse.from_id != synapse.to_id:
            edge_kind = (
                "SOLVED_BY"
                if (synapse.to_id.startswith(("organ_", "peer_", "dyn_")) or synapse.edge_id.startswith(("syn_peer_", "cli_")))
                else "RELATES_TO"
            )
            u_status = "expired" if (synapse.status == SynapseStatus.EXPIRED or synapse.valid_until is not None) else synapse.status.value
            self._memory._upsert_unified_edge_locked(
                UnifiedMemoryEdge(
                    edge_id=f"syn:{synapse.edge_id}",
                    src_id=synapse.from_id,
                    edge_kind=edge_kind,
                    dst_id=synapse.to_id,
                    label=edge_kind.lower(),
                    weight=synapse.weight,
                    confidence=0.85,
                    status=u_status,
                    valid_from=synapse.valid_from,
                    valid_until=synapse.valid_until,
                    recorded_at=synapse.last_fired_at or synapse.valid_from,
                    project_key="global",
                    namespace="global",
                )
            )
        return result.rowcount > 0

    def _retire_disconnected_habits(self, synapse: Synapse, expired_at: str) -> None:
        rows = self._conn.execute(
            """
            UPDATE neurons SET retired_at = ?
            WHERE neuron_type = 'habit' AND retired_at IS NULL AND neuron_id IN (?, ?)
              AND NOT EXISTS (
                  SELECT 1 FROM synapses WHERE from_id = neurons.neuron_id
                    AND status != 'expired' AND valid_until IS NULL
              )
              AND NOT EXISTS (
                  SELECT 1 FROM synapses WHERE to_id = neurons.neuron_id
                    AND status != 'expired' AND valid_until IS NULL
              )
            RETURNING neuron_id
            """,
            (expired_at, synapse.from_id, synapse.to_id),
        ).fetchall()
        if rows:
            retired_ids = [row["neuron_id"] for row in rows]
            self._remove_search_rows(json.dumps(retired_ids))
            if self._memory is not None:
                self._conn.execute(
                    """UPDATE unified_nodes SET status = 'expired', valid_until = ?, updated_at = ?
                       WHERE namespace = 'global' AND node_id IN (SELECT value FROM json_each(?))""",
                    (expired_at, expired_at, json.dumps(retired_ids)),
                )

    def list_synapses(self, include_expired: bool = False) -> list[Synapse]:
        with self._lock:
            if include_expired:
                rows = self._conn.execute("SELECT * FROM synapses ORDER BY edge_id").fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM synapses WHERE status != 'expired' AND valid_until IS NULL ORDER BY edge_id"
                ).fetchall()
        return [self._row_to_synapse(row) for row in rows]

    def get_synapses(self, edge_ids: Collection[str]) -> list[Synapse]:
        if not edge_ids:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM synapses
                WHERE edge_id IN (SELECT value FROM json_each(?)) AND status != 'expired' AND valid_until IS NULL
                ORDER BY edge_id
                """,
                (json.dumps(list(edge_ids)),),
            ).fetchall()
        return [self._row_to_synapse(row) for row in rows]

    def settle_habit_feedback(
        self, feedback: HabitFeedback, summary: str, edge_ids: Collection[str], apply: Callable[[Synapse, HabitFeedback], None],
    ) -> list[Synapse]:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            habit = self.get_neuron(feedback.habit_id)
            if (not habit or habit.neuron_type != NeuronType.HABIT or habit.retired_at is not None
                    or habit.core_summary != summary):
                return []
            links = [s for s in self.get_synapses(edge_ids) if s.is_live and habit.neuron_id in (s.from_id, s.to_id)]
            if not links or not feedback.project_key.strip() or not feedback.root_task_id.strip():
                return []
            if habit.habit_origin == "inferred":
                prior = experience.summaries(self._conn, feedback.project_key, [habit.neuron_id], None)
                if prior and prior[0].status == "disabled":
                    return []
            if not experience.insert_feedback(self._conn, feedback, summary):
                return []
            # Only explicit/legacy compliance updates the existing graph links.
            # Inferred preferences are scored in the project's own evidence view.
            if habit.habit_origin == "inferred" or feedback.verdict not in {"met", "violated"}:
                return []
            if feedback.verdict == "violated":
                links = [link for link in links if link.success_streak]
            for link in links:
                apply(link, feedback)
                if not self._write_synapse(link):
                    raise RuntimeError("Unable to update a live habit edge")
            return links

    def get_habit_experience(
        self, project_key: str, *, habit_ids: Collection[str] | None = None, root_task_id: str | None = None,
    ) -> list[HabitExperience]:
        with self._lock:
            return experience.summaries(self._conn, project_key, habit_ids, root_task_id)

    def record_habit_review(
        self, project_key: str, root_task_id: str, habit_id: str, outcome: str, reviewed_at: str,
    ) -> bool:
        if not project_key.strip() or outcome not in ("accepted", "corrected"):
            return False
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            current = experience.summaries(self._conn, project_key, [habit_id], root_task_id)
            if not current or not current[0].reviewable:
                return False
            return experience.insert_review(self._conn, project_key, root_task_id, habit_id, outcome, reviewed_at)

    def experienced_habit_ids(self) -> set[str]:
        with self._lock:
            return experience.experienced_ids(self._conn)

    def get_adjacent_synapses(
        self, neuron_ids: Collection[str], *, limit_per_direction: int,
    ) -> list[Synapse]:
        if not neuron_ids or limit_per_direction <= 0:
            return []

        # Each endpoint probe uses its directional index and stops at the fan-out cap.
        endpoint_queries = [
            f"""
            SELECT edge.edge_id FROM json_each(:ids) AS frontier
            CROSS JOIN synapses AS edge
            WHERE edge.edge_id IN (
                SELECT edge_id FROM synapses
                WHERE {endpoint} = frontier.value
                  AND status != 'expired' AND valid_until IS NULL AND weight > 0.12
                ORDER BY weight DESC, edge_id LIMIT :limit
            )
            """
            for endpoint in ("from_id", "to_id")
        ]
        bounded_edges = " UNION ".join(endpoint_queries)
        with self._lock:
            rows = self._conn.execute(
                f"""
                SELECT edge.* FROM synapses AS edge
                JOIN neurons AS src ON src.neuron_id = edge.from_id AND src.retired_at IS NULL
                JOIN neurons AS dst ON dst.neuron_id = edge.to_id AND dst.retired_at IS NULL
                WHERE edge.edge_id IN ({bounded_edges})
                ORDER BY edge.edge_id
                """,
                {"ids": json.dumps(list(neuron_ids)), "limit": limit_per_direction},
            ).fetchall()
        return [self._row_to_synapse(row) for row in rows]

    def record_peer_outcomes(self, outcomes: Collection[tuple[PeerObservation, bool]]) -> None:
        if not outcomes:
            return
        with self._lock, self._conn:
            self._conn.executemany(
                """
                INSERT INTO peer_outcomes (peer_id, observation_id, capability, observed_at, verified)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(peer_id, observation_id) DO NOTHING
                """,
                [
                    (item.peer_id, item.observation_id, item.capability, item.observed_at, verified)
                    for item, verified in outcomes
                ],
            )

    def get_peer_outcomes(self, peer_ids: Collection[str]) -> list[tuple[PeerObservation, bool]]:
        if not peer_ids:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT peer_id, observation_id, capability, observed_at, verified FROM peer_outcomes
                WHERE peer_id IN (SELECT value FROM json_each(?))
                """,
                (json.dumps(list(peer_ids)),),
            ).fetchall()
        return [
            (
                PeerObservation(row["peer_id"], row["observation_id"], row["capability"], row["observed_at"]),
                bool(row["verified"]),
            )
            for row in rows
        ]

    def replace_habit(
        self, neuron: Neuron, synapses: list[Synapse], replaced_at: str,
    ) -> tuple[Neuron, list[Synapse], list[Synapse]]:
        self._validate_habit(neuron)
        doc_text = self._neuron_embed_text(neuron)
        emb_blob = self._embedder.embed_one(doc_text)
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            existing = self._conn.execute(
                """
                SELECT * FROM neurons
                WHERE neuron_id = ? OR (
                    neuron_type = 'habit' AND retired_at IS NULL AND topic_key = ? AND core_summary = ?
                )
                ORDER BY neuron_id != ?, neuron_id
                LIMIT 1
                """,
                (neuron.neuron_id, neuron.topic_key, neuron.core_summary, neuron.neuron_id),
            ).fetchone()
            if existing is not None:
                current = self._row_to_neuron(existing)
                if current.neuron_id == neuron.neuron_id:
                    return current, [], []
                updated = replace(
                    current, title=neuron.title, trigger_cues=neuron.trigger_cues, doc_path=neuron.doc_path or current.doc_path,
                    habit_origin="explicit" if neuron.habit_origin == "explicit" else current.habit_origin,
                )
                if updated != current:
                    self._write_neuron(updated, doc_text, emb_blob)
                expired = self._expire_topic_habits(neuron.topic_key, current.neuron_id, replaced_at)
                created = self._add_habit_connections(current.neuron_id, neuron.neuron_id, synapses)
                return updated, created, expired
            self._write_neuron(neuron, doc_text, emb_blob)
            expired = self._expire_topic_habits(neuron.topic_key, neuron.neuron_id, replaced_at)
            created = [synapse for synapse in synapses if self._write_synapse(synapse)]
        return neuron, created, expired

    def _add_habit_connections(self, habit_id: str, suggested_id: str, synapses: list[Synapse]) -> list[Synapse]:
        created = []
        for link in synapses:
            if link.is_habit_feedback:
                # A repeated teaching must retain the original evidence, including real anchors.
                if not self.get_adjacent_synapses([habit_id], limit_per_direction=1):
                    feedback = Synapse.habit_feedback(habit_id)
                    if self._write_synapse(feedback):
                        created.append(feedback)
                continue
            source = habit_id if link.from_id == suggested_id else link.from_id
            target = habit_id if link.to_id == suggested_id else link.to_id
            known = self._conn.execute(
                "SELECT 1 FROM synapses WHERE from_id = ? AND to_id = ? LIMIT 1", (source, target),
            ).fetchone()
            if known is None:
                candidate = replace(link, edge_id=f"syn_{source}_to_{target}", from_id=source, to_id=target)
                if self._write_synapse(candidate):
                    created.append(candidate)
        return created

    def get_sleep_checkpoint(self, batch_key: str) -> set[str] | None:
        with self._lock:
            record = self._conn.execute(
                "SELECT habit_ids_json FROM sleep_checkpoint WHERE checkpoint_id = 1 AND batch_key = ?",
                (batch_key,),
            ).fetchone()
        return set(json.loads(record[0])) if record else None

    def insert_sleep_habits(self, habits: list[tuple[Neuron, list[Synapse]]], batch_key: str) -> set[str]:
        prepared = []
        for neuron, synapses in habits:
            self._validate_habit(neuron)
            doc_text = self._neuron_embed_text(neuron)
            prepared.append((neuron, synapses, doc_text, self._embedder.embed_one(doc_text)))
        if not prepared:
            return set()

        inserted: set[str] = set()
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            checkpoint = self.get_sleep_checkpoint(batch_key)
            if checkpoint is not None:
                return checkpoint
            for neuron, synapses, doc_text, emb_blob in prepared:
                known = self._conn.execute(
                    """
                    SELECT 1
                    WHERE EXISTS (SELECT 1 FROM neurons WHERE neuron_id = ?)
                       OR EXISTS (SELECT 1 FROM neurons WHERE neuron_type = 'habit' AND topic_key = ?)
                       OR EXISTS (SELECT 1 FROM neurons WHERE neuron_type = 'habit' AND core_summary = ?)
                    """,
                    (neuron.neuron_id, neuron.topic_key, neuron.core_summary),
                ).fetchone()
                if known is not None:
                    self._merge_inferred_cues(neuron)
                    continue
                self._write_neuron(neuron, doc_text, emb_blob)
                for synapse in synapses:
                    self._write_synapse(synapse)
                inserted.add(neuron.neuron_id)
            if inserted:
                self._conn.execute(
                    """
                    INSERT INTO sleep_checkpoint VALUES (1, ?, ?)
                    ON CONFLICT(checkpoint_id) DO UPDATE SET
                        batch_key = excluded.batch_key, habit_ids_json = excluded.habit_ids_json
                    """,
                    (batch_key, json.dumps(sorted(inserted))),
                )
        return inserted

    def _merge_inferred_cues(self, suggestion: Neuron) -> None:
        """Only extend an identical, live inference. Never revive forgotten or taught rules."""
        if suggestion.habit_origin != "inferred":
            return
        rows = self._conn.execute("""
            SELECT * FROM neurons
            WHERE neuron_type = 'habit' AND (core_summary = ? OR topic_key = ?)
            LIMIT 2
        """, (suggestion.core_summary, suggestion.topic_key)).fetchall()
        if len(rows) != 1:
            return
        current = self._row_to_neuron(rows[0])
        if (current.retired_at or current.habit_origin != "inferred" or current.doc_path != suggestion.doc_path
                or current.core_summary != suggestion.core_summary):
            return
        cues = list(dict.fromkeys([*current.trigger_cues, *suggestion.trigger_cues]))
        if cues != current.trigger_cues:
            updated = replace(current, trigger_cues=cues)
            text = self._neuron_embed_text(updated)
            self._write_neuron(updated, text, self._embedder.embed_one(text))

    @staticmethod
    def _validate_habit(neuron: Neuron) -> None:
        if neuron.neuron_type != NeuronType.HABIT or neuron.retired_at is not None or not neuron.topic_key:
            raise ValueError("habit writes require an active habit with a topic key")

    def forget_habit(self, neuron_id: str, expired_at: str) -> tuple[Neuron | None, list[Synapse]]:
        with self._lock, self._conn:
            row = self._conn.execute(
                """
                UPDATE neurons SET retired_at = ?
                WHERE neuron_id = ? AND neuron_type = 'habit' AND retired_at IS NULL
                RETURNING *
                """,
                (expired_at, neuron_id),
            ).fetchone()
            if row is None:
                return None, []
            expired = self._retire_connections([neuron_id], expired_at)
        return self._row_to_neuron(row), expired

    def expire_topic_habits(self, topic_key: str, except_neuron_id: str, expired_at: str) -> list[Synapse]:
        with self._lock, self._conn:
            return self._expire_topic_habits(topic_key, except_neuron_id, expired_at)

    def _expire_topic_habits(self, topic_key: str, except_neuron_id: str, expired_at: str) -> list[Synapse]:
        rows = self._conn.execute(
            """
            UPDATE neurons SET retired_at = ?
            WHERE topic_key = ? AND neuron_id != ? AND neuron_type = 'habit' AND retired_at IS NULL
            RETURNING neuron_id
            """,
            (expired_at, topic_key, except_neuron_id),
        ).fetchall()
        return self._retire_connections([row["neuron_id"] for row in rows], expired_at)

    def _retire_connections(self, neuron_ids: list[str], expired_at: str) -> list[Synapse]:
        if not neuron_ids:
            return []
        ids_json = json.dumps(neuron_ids)
        self._remove_search_rows(ids_json)
        rows = self._conn.execute(
            """
            UPDATE synapses SET status = 'expired', valid_until = :expired_at
            WHERE status != 'expired' AND valid_until IS NULL
              AND (from_id IN (SELECT value FROM json_each(:ids)) OR to_id IN (SELECT value FROM json_each(:ids)))
            RETURNING *
            """,
            {"expired_at": expired_at, "ids": ids_json},
        ).fetchall()
        if self._memory is not None:
            self._conn.execute(
                """UPDATE unified_nodes SET status = 'expired', valid_until = :expired_at, updated_at = :expired_at
                   WHERE namespace = 'global' AND node_id IN (SELECT value FROM json_each(:ids))""",
                {"expired_at": expired_at, "ids": ids_json},
            )
            self._conn.execute(
                """UPDATE unified_edges SET status = 'expired', valid_until = :expired_at
                   WHERE namespace = 'global' AND status != 'expired' AND valid_until IS NULL
                     AND (src_id IN (SELECT value FROM json_each(:ids)) OR dst_id IN (SELECT value FROM json_each(:ids)))""",
                {"expired_at": expired_at, "ids": ids_json},
            )
        return sorted((self._row_to_synapse(row) for row in rows), key=lambda synapse: synapse.edge_id)

    def record_activation(self, neuron_ids: list[str], activated_at: str) -> None:
        if not neuron_ids:
            return
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE neurons SET activation_count = activation_count + 1, last_activated_at = ?
                WHERE neuron_id IN (SELECT value FROM json_each(?)) AND retired_at IS NULL
                """,
                (activated_at, json.dumps(neuron_ids)),
            )

    @staticmethod
    def _row_to_neuron(row: sqlite3.Row) -> Neuron:
        return Neuron(
            neuron_id=row["neuron_id"],
            neuron_type=NeuronType(row["neuron_type"]),
            title=row["title"],
            trigger_cues=json.loads(row["trigger_cues_json"]),
            core_summary=row["core_summary"],
            doc_path=row["doc_path"],
            topic_key=row["topic_key"],
            activation_count=int(row["activation_count"]),
            last_activated_at=row["last_activated_at"],
            retired_at=row["retired_at"],
            habit_origin=row["habit_origin"],
        )

    @staticmethod
    def _row_to_synapse(row: sqlite3.Row) -> Synapse:
        return Synapse(
            edge_id=row["edge_id"],
            from_id=row["from_id"],
            to_id=row["to_id"],
            weight=float(row["weight"]),
            status=SynapseStatus(row["status"]),
            success_streak=int(row["success_streak"]),
            valid_from=row["valid_from"],
            valid_until=row["valid_until"],
            last_fired_at=row["last_fired_at"],
            last_decay_night=row["last_decay_night"],
        )
