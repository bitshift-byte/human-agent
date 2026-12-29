"""Idempotent objective receipts and atomic profile mutations in the existing SQLite database."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Collection
from dataclasses import asdict, replace
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from human_agent.contracts import (
    CLI_ORGAN_LABELS, ORGAN_TASK_CUES, Neuron, NeuronType, OrganExecutionRecord, Synapse, SynapseStatus,
    organ_task_tags, utc_now_iso,
)

if TYPE_CHECKING:
    from .store import SQLiteGraphStore


class SQLiteOrganRecordStore:
    def __init__(self, graph: SQLiteGraphStore) -> None:
        self.graph = graph
        self._conn = graph._conn
        self._lock = graph._lock

    def save_execution_record(self, record: OrganExecutionRecord) -> None:
        self.save_execution_records([record])

    def save_execution_records(self, records: Collection[OrganExecutionRecord]) -> None:
        with self._lock, self._conn:
            self._conn.executemany(
                "INSERT OR IGNORE INTO organ_execution_records(record_id, organ_id, state_json) VALUES (?, ?, ?)",
                [(record.record_id, record.organ_id, json.dumps(asdict(record), ensure_ascii=False)) for record in records],
            )

    def list_unprocessed_records(self, limit: int = 200) -> list[OrganExecutionRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT state_json FROM organ_execution_records WHERE processed_at IS NULL ORDER BY sequence LIMIT ?",
                (max(1, min(limit, 2000)),),
            )
            return [OrganExecutionRecord(**json.loads(row["state_json"])) for row in rows]

    def _mark(self, record_ids: list[str]) -> None:
        self._conn.executemany(
            "UPDATE organ_execution_records SET processed_at = ? WHERE record_id = ? AND processed_at IS NULL",
            [(utc_now_iso(), record_id) for record_id in record_ids],
        )

    def mark_records_processed(self, record_ids: list[str]) -> None:
        with self._lock, self._conn:
            self._mark(record_ids)

    def apply_pending(
        self, evolve: Callable[[SQLiteOrganRecordStore, list[OrganExecutionRecord]], list[str]],
        *, limit: int = 200,
    ) -> list[str]:
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            batch = self.list_unprocessed_records(limit)
            if not batch:
                return []
            changes = evolve(self, batch)
            self._mark([record.record_id for record in batch])
            self._conn.executemany(
                "INSERT INTO organ_evolution_log(message, created_at) VALUES (?, ?)",
                [(change, utc_now_iso()) for change in changes],
            )
            return changes

    def add_outcome(self, organ_id: str, tag: str, success: bool) -> None:
        self._conn.execute(
            """INSERT INTO organ_outcome_stats VALUES (?, ?, ?, ?)
               ON CONFLICT(organ_id, tag) DO UPDATE SET
                   successes = successes + excluded.successes, failures = failures + excluded.failures""",
            (organ_id, tag, int(success), int(not success)),
        )

    def organ_stats(self, organ_id: str) -> dict[str, tuple[int, int]]:
        with self._lock:
            return {row["tag"]: (row["successes"], row["failures"]) for row in self._conn.execute(
                "SELECT tag, successes, failures FROM organ_outcome_stats WHERE organ_id = ? ORDER BY tag", (organ_id,),
            )}

    def update_combo(self, combo_id: str, success: bool) -> tuple[int, int]:
        row = self._conn.execute(
            """INSERT INTO organ_combo_stats VALUES (?, ?, ?)
               ON CONFLICT(combo_id) DO UPDATE SET
                   streak = CASE WHEN excluded.streak = 1 THEN streak + 1 ELSE 0 END,
                   total_successes = total_successes + excluded.total_successes
               RETURNING streak, total_successes""",
            (combo_id, int(success), int(success)),
        ).fetchone()
        return row["streak"], row["total_successes"]

    def is_organ_profile_locked(self, organ_id: str) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT locked FROM organ_profile_locks WHERE organ_id = ?", (organ_id,)).fetchone()
            return bool(row and row["locked"])

    def set_organ_profile_locked(self, organ_id: str, locked: bool) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO organ_profile_locks VALUES (?, ?, NULL, ?)
                   ON CONFLICT(organ_id) DO UPDATE SET locked = excluded.locked, updated_at = excluded.updated_at""",
                (organ_id, int(locked), utc_now_iso()),
            )
            if not locked:
                edges = [row["edge_id"] for row in self._conn.execute(
                    "SELECT edge_id FROM organ_preferences WHERE organ_id = ?", (organ_id,),
                )]
                for edge in self.graph.get_synapses(edges):
                    self.write_edge(replace(edge, status=SynapseStatus.EXPIRED, valid_until=utc_now_iso()))
                self._conn.execute("DELETE FROM organ_preferences WHERE organ_id = ?", (organ_id,))
                node = self.graph.get_neuron(organ_id)
                if node and organ_id in CLI_ORGAN_LABELS:
                    self.write_neuron(replace(
                        node, core_summary="在独立工作树内检查和修改代码，执行隔离验收。",
                        trigger_cues=[CLI_ORGAN_LABELS[organ_id]],
                    ))

    def write_neuron(self, neuron: Neuron) -> None:
        text = self.graph._neuron_embed_text(neuron)
        self.graph._write_neuron(neuron, text, self.graph._embedder.embed_one(text))

    def write_edge(self, edge: Synapse) -> None:
        self.graph._write_synapse(edge)

    def ensure_concept(self, tag: str) -> str:
        if tag == "coding" and self.graph.get_neuron("concept_engineering"):
            return "concept_engineering"
        concept_id = f"concept_cli_{tag}"
        if self.graph.get_neuron(concept_id) is None:
            cues = list(ORGAN_TASK_CUES[tag])
            self.write_neuron(Neuron(concept_id, NeuronType.CONCEPT, cues[0], cues, f"{cues[0]}相关工单"))
        return concept_id

    def set_user_profile(self, organ_id: str, summary: str, tag: str) -> None:
        if organ_id not in CLI_ORGAN_LABELS or tag not in ORGAN_TASK_CUES:
            return
        with self._lock, self._conn:
            existing = self.graph.get_neuron(organ_id)
            if not existing:
                return
            cues = list(dict.fromkeys([CLI_ORGAN_LABELS[organ_id], *ORGAN_TASK_CUES[tag], *existing.trigger_cues]))[:12]
            self._lock_profile(organ_id, tag)
            self.write_neuron(replace(existing, core_summary=summary[:240], trigger_cues=cues))
            self._set_preference(organ_id, tag)
            self._conn.execute(
                "INSERT INTO organ_evolution_log(message, created_at) VALUES (?, ?)",
                (f"手动覆写 · {organ_id} · {summary[:240]}", utc_now_iso()),
            )

    def _lock_profile(self, organ_id: str, tag: str | None) -> None:
        self._conn.execute(
            """INSERT INTO organ_profile_locks VALUES (?, 1, ?, ?)
               ON CONFLICT(organ_id) DO UPDATE SET
                   locked = 1, manual_tag = excluded.manual_tag, updated_at = excluded.updated_at""",
            (organ_id, tag, utc_now_iso()),
        )

    def preferred_organ(self, tag: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT organ_preferences.organ_id AS organ_id
                   FROM organ_preferences JOIN organ_profile_locks USING (organ_id)
                   WHERE tag = ? AND locked = 1""", (tag,),
            ).fetchone()
            return row["organ_id"] if row else None

    def _set_preference(self, organ_id: str, tag: str) -> None:
        prior = self._conn.execute("SELECT organ_id, edge_id FROM organ_preferences WHERE tag = ?", (tag,)).fetchone()
        if prior and prior["organ_id"] == organ_id:
            return
        if prior:
            for edge in self.graph.get_synapses([prior["edge_id"]]):
                self.write_edge(replace(edge, status=SynapseStatus.EXPIRED, valid_until=utc_now_iso()))
        concept_id = self.ensure_concept(tag)
        edge_id = f"cli_preferred:{tag}:{organ_id}:{uuid4().hex[:10]}"
        self.write_edge(Synapse(edge_id, concept_id, organ_id, weight=0.98, status=SynapseStatus.ACTIVE))
        self._conn.execute(
            """INSERT INTO organ_preferences VALUES (?, ?, ?) ON CONFLICT(tag)
               DO UPDATE SET organ_id = excluded.organ_id, edge_id = excluded.edge_id""",
            (tag, organ_id, edge_id),
        )

    def sync_skill(self, organ_id: str, path: str | Path) -> None:
        if organ_id not in CLI_ORGAN_LABELS:
            return
        try:
            with Path(path).open("rb") as stream:
                raw = stream.read(16 * 1024)
        except OSError:
            return
        fingerprint = hashlib.sha256(raw).hexdigest()
        with self._lock, self._conn:
            row = self._conn.execute("SELECT digest FROM organ_skill_revisions WHERE organ_id = ?", (organ_id,)).fetchone()
            if row and row["digest"] == fingerprint:
                return
            self._conn.execute(
                """INSERT INTO organ_skill_revisions VALUES (?, ?) ON CONFLICT(organ_id)
                   DO UPDATE SET digest = excluded.digest""", (organ_id, fingerprint),
            )
            lines = [line.strip() for line in raw.decode("utf-8", "replace").splitlines() if line.strip()]
            if not row and not any(line.startswith(("触发词：", "触发词:", "定位：", "定位:")) for line in lines):
                return
            current = self.graph.get_neuron(organ_id)
            if not current:
                return
            body = [line for line in lines if not line.startswith("#") and not line.startswith(("触发词：", "触发词:"))]
            summary = " ".join(body)[:240]
            triggers = [line[4:].strip() for line in lines if line.startswith(("触发词：", "触发词:"))]
            tags = organ_task_tags(" ".join([*triggers, summary]))
            cue_parts = "，".join(triggers).replace("、", ",").replace("，", ",").split(",")
            cues = [CLI_ORGAN_LABELS[organ_id], *(cue.strip()[:70] for cue in cue_parts if cue.strip())]
            if len(cues) == 1:
                cues.extend(ORGAN_TASK_CUES[tag][0] for tag in tags)
            self._lock_profile(organ_id, tags[0] if tags else None)
            self.write_neuron(replace(current, core_summary=summary or current.core_summary, trigger_cues=cues[:12]))
            self._conn.execute(
                "INSERT INTO organ_evolution_log(message, created_at) VALUES (?, ?)",
                (f"技能文件覆写 · {organ_id}", utc_now_iso()),
            )
