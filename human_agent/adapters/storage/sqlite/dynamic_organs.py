"""One transaction for a specialist's registry record and graph projection."""

from __future__ import annotations

import json
import logging
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, fields
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from human_agent.adapters.subagent_runtime.command_sandbox import is_reparse_point, open_directory
from human_agent.contracts import (
    DYNAMIC_ORGAN_EDGE_PREFIX, MAX_SKILL_CHARS, ROUTABLE_ORGAN_STATUSES, DynamicOrganSpec, Neuron, NeuronType,
    OrganCapabilityProfile, OrganLifecycleStatus, OrganOrigin, OrganOutcome, Synapse, SynapseStatus,
)

if TYPE_CHECKING:
    from .store import SQLiteGraphStore

logger = logging.getLogger(__name__)
_ORGAN_ID = re.compile(r"dyn_[a-z0-9_]{1,96}")
_JSON_COLUMNS = {"trigger_cues": "trigger_cues_json", "allowed_tools": "allowed_tools_json"}
_COLUMNS = tuple(_JSON_COLUMNS.get(field.name, field.name) for field in fields(DynamicOrganSpec))
_SAVE_SPEC = (
    f"INSERT INTO dynamic_organs ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' for _ in _COLUMNS)}) "
    f"ON CONFLICT(organ_id) DO UPDATE SET {', '.join(f'{c}=excluded.{c}' for c in _COLUMNS[1:])}"
)


class SQLiteDynamicOrganStore:
    def __init__(self, graph: SQLiteGraphStore, workspace: Path, *, desktop_root: Path | None = None) -> None:
        self._graph = graph
        self._conn = graph._conn
        self._lock = graph._lock
        self._root = (workspace if desktop_root is None else desktop_root).resolve()
        self._relative = Path(".human-agent/organs") if desktop_root is None else Path("organs")
        self._skill_undo: list[tuple[Path, bytes | None, bytes]] | None = None

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._lock:
            if self._skill_undo is not None:
                yield
                return
            pending: list[tuple[Path, bytes | None, bytes]] = []
            self._skill_undo = pending
            try:
                with self._conn:
                    self._conn.execute("BEGIN IMMEDIATE")
                    yield
            except BaseException:
                for path, previous, written in reversed(pending):
                    try:
                        if self._read_bytes(path) == written:
                            self._replace_skill(path, previous)
                    except (OSError, ValueError):
                        logger.exception("Could not restore specialist skill document %s", path)
                raise
            finally:
                self._skill_undo = None

    @staticmethod
    def _decode(row) -> DynamicOrganSpec:
        data = dict(row)
        for key, column in _JSON_COLUMNS.items():
            data[key] = json.loads(data.pop(column))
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
    ) -> None:
        if spec.skill_doc_path != self.skill_path(spec.organ_id):
            raise ValueError("专员操作手册路径不合法。")
        with self.transaction():
            data = asdict(spec)
            for key, column in _JSON_COLUMNS.items():
                data[column] = json.dumps(data.pop(key), ensure_ascii=False)
            self._conn.execute(_SAVE_SPEC, tuple(data[column] for column in _COLUMNS))
            self._sync_graph(spec, anchor_concept_id)
            if skill_markdown is not None:
                self.write_skill_md(spec.organ_id, skill_markdown)

    def get_outcome(self, organ_id: str, root_task_id: str) -> OrganOutcome | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM dynamic_organ_outcomes WHERE organ_id = ? AND root_task_id = ?", (organ_id, root_task_id),
            ).fetchone()
        if not row:
            return None
        return OrganOutcome(**{**dict(row), "success": bool(row["success"]), "spinal_violation": bool(row["spinal_violation"])})

    def save_outcome(self, outcome: OrganOutcome) -> None:
        with self.transaction():
            self._conn.execute(
                """
                INSERT INTO dynamic_organ_outcomes (
                    root_task_id, organ_id, success, followup_round, spinal_violation, observed_at, credited_weight
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(organ_id, root_task_id) DO UPDATE SET
                    success = excluded.success, credited_weight = excluded.credited_weight
                """,
                (outcome.root_task_id, outcome.organ_id, outcome.success, outcome.followup_round,
                 outcome.spinal_violation, outcome.observed_at, outcome.credited_weight),
            )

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
        if not _ORGAN_ID.fullmatch(organ_id):
            raise ValueError("专员标识无效。")
        return self._relative / organ_id / "SKILL.md"

    def skill_path(self, organ_id: str) -> str:
        return str(self._root / self._skill_relative(organ_id))

    def read_skill_md(self, spec: DynamicOrganSpec) -> str:
        with self._lock:
            raw = self._read_bytes(self._skill_relative(spec.organ_id))
        if raw is None:
            raise FileNotFoundError("专员操作手册不存在。")
        skill = raw.decode("utf-8")
        if not skill.strip() or len(skill) > MAX_SKILL_CHARS:
            raise ValueError("专员操作手册为空或超出长度上限。")
        return skill

    def write_skill_md(self, organ_id: str, content: str) -> str:
        path = self._skill_relative(organ_id)
        if not content.strip() or len(content) > MAX_SKILL_CHARS or "\0" in content:
            raise ValueError(f"专员操作手册长度须在 1 至 {MAX_SKILL_CHARS} 字符之间。")
        data = content.encode("utf-8")
        with self.transaction():
            if self.get_spec(organ_id) is None:
                raise KeyError(organ_id)
            previous = self._read_bytes(path)
            self._replace_skill(path, data)
            assert self._skill_undo is not None
            self._skill_undo.append((path, previous, data))
        return self.skill_path(organ_id)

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
                    data = stream.read(MAX_SKILL_CHARS * 4 + 1)
                    if len(data) > MAX_SKILL_CHARS * 4:
                        raise ValueError("专员操作手册超出长度上限。")
                    return data
        except FileNotFoundError:
            return None

    def _replace_skill(self, path: Path, data: bytes | None) -> None:
        with open_directory(self._root, path.parent, create=data is not None) as directory:
            try:
                if not self._ordinary_file(directory.info(path.name)):
                    raise ValueError("专员操作手册必须是无链接的常规文件。")
            except FileNotFoundError:
                pass
            if data is None:
                directory.unlink(path.name)
                return
            temp = f".skill-{uuid4().hex}"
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
