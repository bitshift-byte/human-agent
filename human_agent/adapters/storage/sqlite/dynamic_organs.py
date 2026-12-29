"""One transaction for a specialist's registry record and graph projection."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, fields
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from human_agent.adapters.subagent_runtime.command_sandbox import is_reparse_point, open_directory
from human_agent.contracts import (
    DYNAMIC_ORGAN_EDGE_PREFIX, MAX_ORGAN_MEMORY_CHARS, MAX_SKILL_CHARS, ROUTABLE_ORGAN_STATUSES,
    DynamicOrganSpec, Neuron, NeuronType,
    OrganCapabilityProfile, OrganLifecycleStatus, OrganOrigin, OrganOutcome, OrganRoutingReceipt, OrganRoutingStats,
    OrganRuntimeConfig, Synapse, SynapseStatus,
)

from .skill_frontmatter import MAX_SKILL_DOCUMENT_CHARS, parse_document, render_document, skill_header, split_document

if TYPE_CHECKING:
    from .store import SQLiteGraphStore

logger = logging.getLogger(__name__)
_ORGAN_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


def _is_valid_organ_id(organ_id: str) -> bool:
    return (
        organ_id.startswith("dyn_")
        and 1 <= len(organ_id) - 4 <= 96
        and all(ch in _ORGAN_ID_CHARS for ch in organ_id[4:])
    )
_JSON_COLUMNS = {"trigger_cues": "trigger_cues_json", "allowed_tools": "allowed_tools_json", "config": "config_json"}
_COLUMNS = tuple(_JSON_COLUMNS.get(field.name, field.name) for field in fields(DynamicOrganSpec))
_SAVE_SPEC = (
    f"INSERT INTO dynamic_organs ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' for _ in _COLUMNS)}) "
    f"ON CONFLICT(organ_id) DO UPDATE SET {', '.join(f'{c}=excluded.{c}' for c in _COLUMNS[1:])}"
)


class SQLiteDynamicOrganStore:
    @staticmethod
    def ensure_schema(connection) -> None:
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(dynamic_organs)")}
        if "config_json" not in columns:
            connection.execute("ALTER TABLE dynamic_organs ADD COLUMN config_json TEXT NOT NULL DEFAULT '{}'")
        outcome_columns = {row["name"] for row in connection.execute("PRAGMA table_info(dynamic_organ_outcomes)")}
        if "memory_lesson" not in outcome_columns:
            connection.execute("ALTER TABLE dynamic_organ_outcomes ADD COLUMN memory_lesson TEXT")
        if "memory_processed" not in outcome_columns:
            connection.execute("ALTER TABLE dynamic_organ_outcomes ADD COLUMN memory_processed INTEGER NOT NULL DEFAULT 0")
        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_dynamic_memory_pending ON dynamic_organ_outcomes(observed_at)
            WHERE success = 1 AND memory_processed = 0 AND memory_lesson IS NOT NULL
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS organ_routing_receipts (
                sequence INTEGER PRIMARY KEY, project_key TEXT NOT NULL,
                root_task_id TEXT NOT NULL, task_id TEXT NOT NULL, organ_id TEXT NOT NULL,
                task_type TEXT NOT NULL, success INTEGER NOT NULL, rework INTEGER NOT NULL,
                duration_ms INTEGER, steps INTEGER, observed_at TEXT NOT NULL, corrected_at TEXT,
                UNIQUE(project_key, organ_id, root_task_id)
            )
        """)
        routing_columns = {r["name"] for r in connection.execute("PRAGMA table_info(organ_routing_receipts)")}
        if "evidence_code" not in routing_columns:
            connection.execute("ALTER TABLE organ_routing_receipts ADD COLUMN evidence_code TEXT NOT NULL DEFAULT ''")
        if "project_key" not in routing_columns:
            connection.execute("ALTER TABLE organ_routing_receipts ADD COLUMN project_key TEXT NOT NULL DEFAULT ''")
        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_project_routing_history
            ON organ_routing_receipts(project_key, task_type, organ_id, sequence DESC)
        """)

        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_project_root_receipts
            ON organ_routing_receipts(project_key, root_task_id)
        """)
        connection.execute("""
            CREATE INDEX IF NOT EXISTS idx_project_recent_receipts
            ON organ_routing_receipts(project_key, sequence DESC)
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS organ_growth_decisions (
                project_key TEXT NOT NULL, proposal_id TEXT NOT NULL, kind TEXT NOT NULL,
                approved INTEGER NOT NULL CHECK(approved IN (0,1)), organ_id TEXT, decided_at TEXT NOT NULL,
                PRIMARY KEY(project_key, proposal_id)
            ) WITHOUT ROWID
        """)

    def __init__(self, graph: SQLiteGraphStore, workspace: Path, *, desktop_root: Path | None = None) -> None:
        self._project = hashlib.sha256(os.fsencode(workspace.resolve())).hexdigest()
        self._graph = graph
        self._conn = graph._conn
        self._lock = graph._lock
        self._root = (workspace if desktop_root is None else desktop_root).resolve()
        self._relative = Path(".human-agent/organs") if desktop_root is None else Path("organs")
        self._document_undo: list[tuple[Path, bytes | None, bytes]] | None = None

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            if self._document_undo is not None:
                yield
                return
            pending: list[tuple[Path, bytes | None, bytes]] = []
            self._document_undo = pending
            try:
                with self._conn:
                    self._conn.execute("BEGIN IMMEDIATE")
                    yield
            except BaseException:
                for path, previous, written in reversed(pending):
                    try:
                        if self._read_bytes(path) == written:
                            self._replace_document(path, previous)
                    except (OSError, ValueError):
                        logger.exception("Could not restore specialist document %s", path)
                raise
            finally:
                self._document_undo = None

    @staticmethod
    def _decode(row) -> DynamicOrganSpec:
        data = dict(row)
        for key, column in _JSON_COLUMNS.items():
            data[key] = json.loads(data.pop(column))
        data["config"] = OrganRuntimeConfig.from_dict(data["config"])
        data.update(
            origin=OrganOrigin(data["origin"]), capability_profile=OrganCapabilityProfile(data["capability_profile"]),
            status=OrganLifecycleStatus(data["status"]), pinned=bool(data["pinned"]),
        )
        return DynamicOrganSpec(**data)

    def get_spec(self, organ_id: str) -> DynamicOrganSpec | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM dynamic_organs WHERE organ_id = ?", (organ_id,)).fetchone()
            return self._decode(row) if row else None

    def list_specs(self, *, statuses: set[OrganLifecycleStatus] | None = None) -> list[DynamicOrganSpec]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM dynamic_organs ORDER BY created_at, organ_id").fetchall()
        return [self._decode(row) for row in rows if statuses is None or row["status"] in statuses]

    def find_by_topic_key(self, topic_key: str, *, include_retired: bool = False) -> list[DynamicOrganSpec]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM dynamic_organs WHERE topic_key = ? AND (? OR status != 'retired') ORDER BY created_at, organ_id",
                (topic_key, include_retired),
            ).fetchall()
        return [self._decode(row) for row in rows]

    def upsert_spec(
        self, spec: DynamicOrganSpec, *, skill_markdown: str | None = None, anchor_concept_id: str | None = None,
        skill_frontmatter: bool = False,
    ) -> None:
        if spec.skill_doc_path != self.skill_path(spec.organ_id):
            raise ValueError("专员操作手册路径不合法。")
        with self.transaction():
            previous = self.get_spec(spec.organ_id) if skill_markdown is None else None
            data = asdict(spec)
            for key, column in _JSON_COLUMNS.items():
                data[column] = json.dumps(data.pop(key), ensure_ascii=False)
            self._conn.execute(_SAVE_SPEC, tuple(data[column] for column in _COLUMNS))
            self._sync_graph(spec, anchor_concept_id)
            if skill_markdown is not None or skill_frontmatter or (
                previous is not None and skill_header(previous) != skill_header(spec)
            ):
                self._sync_skill_md(spec, skill_markdown, force_frontmatter=skill_frontmatter)

    def get_outcome(self, organ_id: str, root_task_id: str) -> OrganOutcome | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT root_task_id, organ_id, success, followup_round, spinal_violation, observed_at, credited_weight
                   FROM dynamic_organ_outcomes WHERE organ_id = ? AND root_task_id = ?""", (organ_id, root_task_id),
            ).fetchone()
        if not row:
            return None
        return OrganOutcome(**{**dict(row), "success": bool(row["success"]), "spinal_violation": bool(row["spinal_violation"])})

    def save_outcome(self, outcome: OrganOutcome, *, memory_lesson: str | None = None) -> None:
        with self.transaction():
            self._conn.execute(
                """
                INSERT INTO dynamic_organ_outcomes (
                    root_task_id, organ_id, success, followup_round, spinal_violation, observed_at, credited_weight, memory_lesson
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(organ_id, root_task_id) DO UPDATE SET
                    success = excluded.success, credited_weight = excluded.credited_weight,
                    memory_lesson = CASE WHEN excluded.success THEN
                        COALESCE(excluded.memory_lesson, dynamic_organ_outcomes.memory_lesson) END
                """,
                (outcome.root_task_id, outcome.organ_id, outcome.success, outcome.followup_round,
                 outcome.spinal_violation, outcome.observed_at, outcome.credited_weight,
                 memory_lesson if outcome.success and not outcome.spinal_violation else None),
            )

    def save_routing_receipt(self, receipt: OrganRoutingReceipt) -> bool:
        with self.transaction():
            cursor = self._conn.execute("""
                INSERT INTO organ_routing_receipts (
                    project_key, root_task_id, task_id, organ_id, task_type, success, rework, duration_ms, steps, observed_at,
                    evidence_code
                ) VALUES (:project, :root_task_id, :task_id, :organ_id, :task_type, :success, :rework,
                          :duration_ms, :steps, :observed_at, :evidence_code)
                ON CONFLICT DO NOTHING
            """, {**asdict(receipt), "project": self._project})
            return cursor.rowcount == 1

    def correct_routing_receipt(self, organ_id: str, root_task_id: str, corrected_at: str) -> bool:
        with self.transaction():
            cursor = self._conn.execute("""
                UPDATE organ_routing_receipts SET corrected_at = ?
                WHERE project_key = ? AND organ_id = ? AND root_task_id = ? AND success = 1 AND corrected_at IS NULL
            """, (corrected_at, self._project, organ_id, root_task_id))
            return cursor.rowcount == 1

    def routing_stats(
        self, task_type: str | None, *, window: int, organ_ids: tuple[str, ...] | None = None,
    ) -> list[OrganRoutingStats]:
        # On the dispatch path, seek just the newest rows of each eligible specialist's covering index.
        if organ_ids is not None and task_type is not None:
            groups = "SELECT DISTINCT :task_type AS task_type, value AS organ_id FROM json_each(:organ_ids)"
        else:
            groups = "SELECT DISTINCT task_type, organ_id FROM organ_routing_receipts WHERE project_key = :project"
            if task_type is not None:
                groups += " AND task_type = :task_type"
        with self._lock:
            rows = self._conn.execute(f"""
                WITH requested AS ({groups}), recent AS (
                    SELECT receipt.* FROM requested AS candidate CROSS JOIN organ_routing_receipts AS receipt
                    WHERE receipt.sequence IN (
                        SELECT sequence FROM organ_routing_receipts
                        WHERE project_key = :project AND task_type = candidate.task_type AND organ_id = candidate.organ_id
                        ORDER BY sequence DESC LIMIT :window
                    )
                )
                SELECT task_type, organ_id, count(*) AS samples,
                       sum(success AND corrected_at IS NULL) AS successes,
                       sum(corrected_at IS NOT NULL) AS corrections, sum(rework) AS reworks,
                       avg(duration_ms) AS mean_duration_ms, count(duration_ms) AS duration_samples,
                       avg(steps) AS mean_steps, count(steps) AS step_samples,
                       group_concat(DISTINCT CASE WHEN corrected_at IS NOT NULL THEN 'corrected'
                                                  ELSE nullif(evidence_code, '') END) AS evidence_codes
                FROM recent GROUP BY task_type, organ_id ORDER BY task_type, organ_id
            """, {"project": self._project, "task_type": task_type, "window": window, "organ_ids": json.dumps(organ_ids)}).fetchall()
        stats = []
        for row in rows:
            data = dict(row)
            codes = data.pop("evidence_codes")
            stats.append(OrganRoutingStats(**data, evidence_codes=tuple(sorted(codes.split(","))) if codes else ()))
        return stats

    def unmet_specialist_needs(self) -> list[tuple[str, int]]:
        # One unsuccessful handoff and its successful replacement are a single resolved root.
        # Bound the dashboard scan. The most recent two settled roots must both lack a delivery.
        with self._lock:
            rows = self._conn.execute("""
                WITH recent AS (
                    SELECT task_type, root_task_id, sequence FROM organ_routing_receipts
                    WHERE project_key = :project ORDER BY sequence DESC LIMIT 512
                ), roots AS (
                    SELECT task_type, root_task_id, max(sequence) AS seq
                    FROM recent GROUP BY task_type, root_task_id
                ), ranked AS (
                    SELECT *, row_number() OVER (PARTITION BY task_type ORDER BY seq DESC) AS rank FROM roots
                )
                SELECT task_type, max(seq) FROM ranked WHERE rank <= 2 AND NOT EXISTS (
                    SELECT 1 FROM organ_routing_receipts AS other
                    WHERE other.project_key = :project AND other.root_task_id = ranked.root_task_id
                      AND ((other.success AND other.corrected_at IS NULL) OR other.evidence_code = 'boundary')
                )
                GROUP BY task_type HAVING count(*) = 2 ORDER BY max(seq) DESC
            """, {"project": self._project}).fetchall()
        return [(row[0], row[1]) for row in rows]

    def growth_proposal_id(self, payload: str) -> str:
        return hashlib.sha256((self._project + payload).encode()).hexdigest()

    def reviewed_growth_ids(self, proposal_ids: list[str]) -> set[str]:
        with self._lock:
            rows = self._conn.execute("""
                SELECT proposal_id FROM organ_growth_decisions
                WHERE project_key = ? AND proposal_id IN (SELECT value FROM json_each(?))
            """, (self._project, json.dumps(proposal_ids))).fetchall()
        return {row[0] for row in rows}

    def save_growth_decision(
        self, proposal_id: str, kind: str, approved: bool, organ_id: str | None, decided_at: str,
    ) -> None:
        with self.transaction():
            self._conn.execute("""
                INSERT INTO organ_growth_decisions(project_key, proposal_id, kind, approved, organ_id, decided_at)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (self._project, proposal_id, kind, approved, organ_id, decided_at))

    def pending_memory_lessons(self, limit: int = 200) -> list[tuple[str, str, str]]:
        with self._lock:
            rows = self._conn.execute("""
                SELECT organ_id, root_task_id, memory_lesson FROM dynamic_organ_outcomes
                WHERE success = 1 AND memory_processed = 0 AND memory_lesson IS NOT NULL
                ORDER BY observed_at, organ_id, root_task_id LIMIT ?
            """, (limit,)).fetchall()
        return [(row["organ_id"], row["root_task_id"], row["memory_lesson"]) for row in rows]

    def mark_memory_lesson_processed(self, organ_id: str, root_task_id: str) -> bool:
        with self.transaction():
            cursor = self._conn.execute("""
                UPDATE dynamic_organ_outcomes SET memory_processed = 1, memory_lesson = NULL
                WHERE organ_id = ? AND root_task_id = ?
                    AND success = 1 AND memory_processed = 0 AND memory_lesson IS NOT NULL
            """, (organ_id, root_task_id))
            return cursor.rowcount == 1

    def _sync_graph(self, spec: DynamicOrganSpec, anchor_concept_id: str | None) -> None:
        graph = self._graph
        current = graph.get_neuron(spec.organ_id)
        node = Neuron(
            spec.organ_id, NeuronType.ORGAN, spec.display_name, list(spec.trigger_cues), spec.core_summary,
            spec.skill_doc_path, spec.topic_key, current.activation_count if current else 0,
            current.last_activated_at if current else None, spec.retired_at,
        )
        if current != node:
            if current and current.retired_at is not None:
                self._conn.execute(
                    "UPDATE neurons SET retired_at = NULL WHERE neuron_id = ? AND neuron_type = 'organ'",
                    (spec.organ_id,),
                )
            self._write_neuron(node)
        if spec.status not in ROUTABLE_ORGAN_STATUSES:
            if spec.status == OrganLifecycleStatus.DORMANT:
                graph._retire_connections([spec.organ_id], spec.dormant_at or spec.updated_at)
                graph._remove_search_rows(json.dumps([spec.organ_id]))
            return
        if current == node and not self._conn.execute(
            "SELECT 1 FROM neuron_search_rows WHERE neuron_id = ?", (node.neuron_id,),
        ).fetchone():
            graph._index_neuron(node, graph._neuron_embed_text(node))
        edge_id = f"{DYNAMIC_ORGAN_EDGE_PREFIX}{spec.organ_id}"
        row = self._conn.execute(
            """
            SELECT * FROM synapses
            WHERE to_id = ? AND (edge_id = ? OR substr(edge_id, 1, ?) = ?)
            ORDER BY valid_until IS NULL DESC, valid_from DESC, edge_id DESC LIMIT 1
            """,
            (spec.organ_id, edge_id, len(edge_id) + 1, f"{edge_id}:"),
        ).fetchone()
        previous = graph._row_to_synapse(row) if row else None
        anchor = graph.get_neuron(previous.from_id if previous else (anchor_concept_id or ""))
        if not anchor or anchor.neuron_type != NeuronType.CONCEPT or anchor.retired_at:
            anchor_id = f"concept_dyn_{spec.topic_key}"
            anchor = graph.get_neuron(anchor_id)
            if anchor is None:
                anchor = Neuron(anchor_id, NeuronType.CONCEPT, spec.topic_key, [], spec.topic_key)
                self._write_neuron(anchor)
        if previous:
            edge_id = previous.edge_id if previous.valid_until is None else f"{edge_id}:{uuid4().hex[:12]}"
        graph._write_synapse(Synapse(
            edge_id, anchor.neuron_id, spec.organ_id, weight=spec.weight,
            status=SynapseStatus.TRIAL if spec.status == OrganLifecycleStatus.TRIAL else SynapseStatus.ACTIVE,
            success_streak=spec.success_streak,
            valid_from=previous.valid_from if previous and previous.is_live else spec.updated_at,
            last_decay_night=spec.last_decay_night,
        ))

    def _write_neuron(self, node: Neuron) -> None:
        text = self._graph._neuron_embed_text(node)
        self._graph._write_neuron(node, text, self._graph._embedder.embed_one(text))

    def _skill_relative(self, organ_id: str) -> Path:
        if not _is_valid_organ_id(organ_id):
            raise ValueError("专员标识无效。")
        return self._relative / organ_id / "SKILL.md"

    def skill_path(self, organ_id: str) -> str:
        return str(self._root / self._skill_relative(organ_id))

    @staticmethod
    def parse_skill_md(markdown: str) -> tuple[dict | None, str]:
        return parse_document(markdown)

    def export_skill_md(self, organ_id: str) -> str:
        with self.transaction():
            spec = self.get_spec(organ_id)
            if spec is None:
                raise KeyError(organ_id)
            return render_document(spec, self.read_skill_md(spec))

    def read_skill_md(self, spec: DynamicOrganSpec) -> str:
        with self._lock:
            raw = self._read_bytes(self._skill_relative(spec.organ_id))
        if raw is None:
            raise FileNotFoundError("专员操作手册不存在。")
        _, skill = split_document(raw.decode("utf-8"))
        self._validate_skill_body(skill)
        return skill

    def write_skill_md(self, organ_id: str, content: str) -> str:
        with self.transaction():
            spec = self.get_spec(organ_id)
            if spec is None:
                raise KeyError(organ_id)
            self._sync_skill_md(spec, content)
        return self.skill_path(organ_id)

    @staticmethod
    def _validate_skill_body(content: str) -> None:
        if not content.strip() or len(content) > MAX_SKILL_CHARS or "\0" in content:
            raise ValueError(f"专员操作手册长度须在 1 至 {MAX_SKILL_CHARS} 字符之间。")

    def _sync_skill_md(
        self, spec: DynamicOrganSpec, body: str | None, *, force_frontmatter: bool = False,
    ) -> None:
        path = self._skill_relative(spec.organ_id)
        previous = self._read_bytes(path)
        header, previous_body = split_document(previous.decode("utf-8")) if previous is not None else (None, "")
        with_frontmatter = force_frontmatter or header is not None or spec.config != OrganRuntimeConfig()
        if body is None and not with_frontmatter:
            return
        if body is None and previous is None:
            raise FileNotFoundError("专员操作手册不存在。")
        content = previous_body if body is None else body
        self._validate_skill_body(content)
        if with_frontmatter:
            content = render_document(spec, content)
        encoded = content.encode("utf-8")
        if encoded != previous:
            self._write_document(spec.organ_id, path, encoded)

    def read_memory_md(self, organ_id: str) -> str:
        path = self._skill_relative(organ_id).with_name("MEMORY.md")
        with self._lock:
            if self.get_spec(organ_id) is None:
                raise KeyError(organ_id)
            data = self._read_bytes(path)
        content = data.decode("utf-8") if data is not None else ""
        if len(content) > MAX_ORGAN_MEMORY_CHARS or "\0" in content:
            raise ValueError("专员记忆文件内容无效或超出长度上限。")
        return content

    def write_memory_md(self, organ_id: str, content: str) -> None:
        if not isinstance(content, str) or len(content) > MAX_ORGAN_MEMORY_CHARS or "\0" in content:
            raise ValueError(f"专员记忆长度须在 0 至 {MAX_ORGAN_MEMORY_CHARS} 字符之间。")
        path = self._skill_relative(organ_id).with_name("MEMORY.md")
        self._write_document(organ_id, path, content.encode("utf-8"))

    def _write_document(self, organ_id: str, path: Path, data: bytes) -> None:
        with self.transaction():
            if self.get_spec(organ_id) is None:
                raise KeyError(organ_id)
            previous = self._read_bytes(path)
            assert self._document_undo is not None
            self._document_undo.append((path, previous, data))
            self._replace_document(path, data)

    @staticmethod
    def _ordinary_file(info: os.stat_result) -> bool:
        return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not is_reparse_point(info)

    def _read_bytes(self, path: Path) -> bytes | None:
        try:
            with open_directory(self._root, path.parent, create=False) as directory:
                if not self._ordinary_file(directory.info(path.name)):
                    raise ValueError("专员操作手册必须是无链接的常规文件。")
                with os.fdopen(directory.read(path.name), "rb") as stream:
                    if not self._ordinary_file(os.fstat(stream.fileno())):
                        raise ValueError("专员操作手册必须是无链接的常规文件。")
                    limit = (MAX_ORGAN_MEMORY_CHARS if path.name == "MEMORY.md" else MAX_SKILL_DOCUMENT_CHARS) * 4
                    data = stream.read(limit + 1)
                    if len(data) > limit:
                        raise ValueError("专员文档超出长度上限。")
                    return data
        except FileNotFoundError:
            return None

    def _replace_document(self, path: Path, data: bytes | None) -> None:
        with open_directory(self._root, path.parent, create=data is not None) as directory:
            try:
                if not self._ordinary_file(directory.info(path.name)):
                    raise ValueError("专员操作手册必须是无链接的常规文件。")
            except FileNotFoundError:
                pass
            if data is None:
                directory.unlink(path.name)
                return
            temp = f".organ-{uuid4().hex}"
            fd = directory.create(temp)
            try:
                with os.fdopen(fd, "wb") as stream:
                    directory.chmod(stream.fileno(), temp, 0o600)
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                directory.replace(temp, path.name)
            finally:
                try:
                    directory.unlink(temp)
                except FileNotFoundError:
                    pass
