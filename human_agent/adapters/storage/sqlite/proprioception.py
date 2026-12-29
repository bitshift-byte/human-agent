"""SQLite collaboration state with an atomically refreshed Markdown projection."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from dataclasses import asdict
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock

from human_agent.contracts import (
    BoardNoteRecord, LimbPlan, LimbStatusRecord, LimbStepSpec, PlanBoardSnapshot, PlanBoardSummary, utc_now_iso,
)

_COMPONENT_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
)
_MAX_NOTE_BYTES = 4096
_MAX_NOTE_CHARS = 800


def _is_valid_component(value: str) -> bool:
    return 1 <= len(value) <= 96 and all(ch in _COMPONENT_CHARS for ch in value)


def _clean(value: str, limit: int = 240) -> str:
    return " ".join("".join(ch for ch in value if ch.isprintable() or ch.isspace()).split())[:limit]


def _clean_block(value: str, limit: int = _MAX_NOTE_CHARS) -> str:
    filtered = "".join(ch for ch in value if ch == "\n" or ch.isprintable() or ch == " " or ch == "\t")
    lines = [" ".join(line.split()) for line in filtered.splitlines()]
    compact = "\n".join(line for line in lines if line)
    return compact[:limit]


def _safe_text(value: str) -> str:
    return value.replace("<", "&lt;").replace(">", "&gt;")


def _cell(value: str) -> str:
    return _safe_text(_clean(value)).replace("|", "\\|")


class SQLiteProprioceptionStore:
    def __init__(self, conn: sqlite3.Connection, lock: RLock, workspace: Path) -> None:
        self._conn = conn
        self._lock = lock
        self._root = workspace.resolve() / ".human-agent" / "collab"
        self._synced_notes: dict[tuple[str, str], str] = {}

    def _directory(self, plan_id: str) -> Path:
        if not _is_valid_component(plan_id):
            raise ValueError("编排标识无效。")
        chosen = self._root / plan_id
        if chosen.resolve() != chosen:
            raise ValueError("看板路径包含符号链接。")
        return chosen

    def init_plan_board(self, plan: LimbPlan) -> str:
        folder = self._directory(plan.plan_id)
        with self._lock:
            folder.mkdir(mode=0o700, parents=True)
            (folder / "notes").mkdir(mode=0o700)
            with self._conn:
                self._conn.execute(
                    "INSERT INTO limb_plans (plan_id, status, state_json, updated_at) VALUES (?, ?, ?, ?)",
                    (plan.plan_id, "running", json.dumps(asdict(plan), ensure_ascii=False), utc_now_iso()),
                )
                for position, step in enumerate(plan.steps):
                    record = LimbStatusRecord(plan.plan_id, step.step_id, step.organ_id, "pending",
                                              scope_paths=list(step.scope_paths))
                    self._conn.execute(
                        "INSERT INTO limb_step_states VALUES (?, ?, ?, ?)",
                        (plan.plan_id, step.step_id, position, json.dumps(asdict(record), ensure_ascii=False)),
                    )
            self._render(plan.plan_id)
        return str(folder / "board.md")

    def update_step_status(self, record: LimbStatusRecord) -> None:
        with self._lock:
            with self._conn:
                self._conn.execute(
                    """INSERT INTO limb_step_states VALUES (?, ?, (
                           SELECT COALESCE(MAX(position) + 1, 0) FROM limb_step_states WHERE plan_id = ?
                       ), ?) ON CONFLICT (plan_id, step_id) DO UPDATE SET state_json = excluded.state_json""",
                    (record.plan_id, record.step_id, record.plan_id, json.dumps(asdict(record), ensure_ascii=False)),
                )
            self._render(record.plan_id)

    def get_plan_snapshot(self, plan_id: str) -> list[LimbStatusRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT state_json FROM limb_step_states WHERE plan_id = ? ORDER BY position", (plan_id,),
            ).fetchall()
            return [LimbStatusRecord(**json.loads(row["state_json"])) for row in rows]

    def append_note(self, plan_id: str, organ_id: str, note: str) -> None:
        cleaned = _clean_block(note)
        if not cleaned:
            return
        with self._lock:
            with self._conn:
                self._conn.execute(
                    "INSERT INTO limb_plan_notes (plan_id, organ_id, note, created_at) VALUES (?, ?, ?, ?)",
                    (plan_id, _clean(organ_id, 120), cleaned, utc_now_iso()),
                )
            self._render(plan_id)

    def note_path(self, plan_id: str, step_id: str) -> str:
        if not _is_valid_component(step_id):
            raise ValueError("步骤标识无效。")
        path = self._directory(plan_id) / "notes" / f"{step_id}.txt"
        if not path.exists():
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
            os.close(fd)
        return str(path)

    def collect_note(self, plan_id: str, step_id: str) -> str:
        path = self._directory(plan_id) / "notes" / f"{step_id}.txt"
        try:
            before = path.lstat()
            reparse = getattr(before, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
            if reparse or not stat.S_ISREG(before.st_mode):
                return ""
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        except OSError:
            return ""
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not os.path.samestat(before, info):
                return ""
            raw = source.read(_MAX_NOTE_BYTES).decode("utf-8", "replace")
        block = _clean_block(raw, limit=_MAX_NOTE_BYTES)
        if not block:
            return ""
        key = (plan_id, step_id)
        latest = block
        with self._lock:
            previous = self._synced_notes.get(key, "")
            if block != previous:
                # Append-only writers add new lines; rewriting writers repeat old ones. Keep only unseen lines.
                seen = set(previous.splitlines())
                delta = _clean_block("\n".join(line for line in block.splitlines() if line not in seen))
                self._synced_notes[key] = block
                if delta:
                    latest = delta
                    label = self._step_author(plan_id, step_id)
                    with self._conn:
                        self._conn.execute(
                            "INSERT INTO limb_plan_notes (plan_id, organ_id, note, created_at) VALUES (?, ?, ?, ?)",
                            (plan_id, label, delta, utc_now_iso()),
                        )
                    self._render(plan_id)
            elif "\n" in block:
                latest = block.rsplit("\n", 1)[-1]
        return _clean(latest)

    def _step_author(self, plan_id: str, step_id: str) -> str:
        row = self._conn.execute(
            "SELECT state_json FROM limb_step_states WHERE plan_id = ? AND step_id = ?",
            (plan_id, step_id),
        ).fetchone()
        if row is not None:
            organ_id = str(json.loads(row["state_json"]).get("organ_id", "")).strip()
            if organ_id:
                return _clean(f"{step_id} · {organ_id}", 120)
        return _clean(step_id, 120)

    def finish_plan(self, plan_id: str, status: str) -> None:
        with self._lock:
            for key in [item for item in self._synced_notes if item[0] == plan_id]:
                self._synced_notes.pop(key, None)
            with self._conn:
                self._conn.execute(
                    "UPDATE limb_plans SET status = ?, updated_at = ? WHERE plan_id = ?",
                    (status, utc_now_iso(), plan_id),
                )
            self._render(plan_id)

    def interrupt_unfinished(self) -> None:
        with self._lock:
            plan_ids = [row["plan_id"] for row in self._conn.execute(
                "SELECT plan_id FROM limb_plans WHERE status IN ('running', 'waiting_approval')",
            )]
            for plan_id in plan_ids:
                self._directory(plan_id).mkdir(mode=0o700, parents=True, exist_ok=True)
                for record in self.get_plan_snapshot(plan_id):
                    if record.status in {"running", "pending"}:
                        record.status = "interrupted"
                        record.detail = "服务重启后已中断"
                        record.updated_at = utc_now_iso()
                        self.update_step_status(record)
                self.finish_plan(plan_id, "interrupted")

    def _board_file(self, plan_id: str) -> Path:
        return self._directory(plan_id) / "board.md"

    def _board_display_path(self, plan_id: str) -> str:
        return f".human-agent/collab/{plan_id}/board.md"

    def _read_board_file(self, plan_id: str) -> tuple[str | None, int]:
        try:
            path = self._board_file(plan_id)
            if not path.is_file() or path.is_symlink():
                return None, 0
            raw = path.read_bytes()
            return raw.decode("utf-8", "replace"), len(raw)
        except (OSError, ValueError):
            return None, 0

    @staticmethod
    def _parse_step_spec(raw: dict[str, object]) -> LimbStepSpec:
        return LimbStepSpec(
            step_id=str(raw.get("step_id", "")),
            organ_id=str(raw.get("organ_id", "")),
            instruction=str(raw.get("instruction", "")),
            depends_on=[str(x) for x in raw.get("depends_on", ()) if isinstance(x, str)],
            scope_paths=[str(x) for x in raw.get("scope_paths", ()) if isinstance(x, str)],
            expected_result=str(raw.get("expected_result", "code_change")),
            verify_command=str(raw["verify_command"]) if raw.get("verify_command") else None,
            on_failure_retry_step=str(raw["on_failure_retry_step"]) if raw.get("on_failure_retry_step") else None,
            max_retries=int(raw.get("max_retries", 1)) if isinstance(raw.get("max_retries", 1), int) else 1,
            read_only=bool(raw.get("read_only", False)),
            source_needed=str(raw["source_needed"]) if raw.get("source_needed") else None,
        )

    def list_plans(self, session_id: str | None = None, limit: int = 20) -> list[PlanBoardSummary]:
        capped = max(1, min(limit, 100))
        with self._lock:
            rows = self._conn.execute(
                "SELECT plan_id, status, state_json, updated_at FROM limb_plans ORDER BY updated_at DESC, rowid DESC",
            ).fetchall()
            summaries: list[PlanBoardSummary] = []
            for row in rows:
                try:
                    state = json.loads(row["state_json"])
                except (TypeError, ValueError):
                    state = {}
                plan_session = state.get("session_id")
                if session_id is not None and plan_session != session_id:
                    continue
                plan_id = str(row["plan_id"])
                records = self.get_plan_snapshot(plan_id)
                note_row = self._conn.execute(
                    "SELECT COUNT(*) AS cnt FROM limb_plan_notes WHERE plan_id = ?", (plan_id,),
                ).fetchone()
                _, board_bytes = self._read_board_file(plan_id)
                if board_bytes == 0:
                    rendered = self._render_markdown(plan_id)
                    board_bytes = len(rendered.encode("utf-8"))
                summaries.append(PlanBoardSummary(
                    plan_id=plan_id,
                    status=str(row["status"]),
                    user_request=str(state.get("user_request", "")),
                    session_id=str(plan_session) if plan_session else None,
                    request_id=str(state["request_id"]) if state.get("request_id") else None,
                    step_count=len(records) or len(state.get("steps", ())),
                    completed_count=sum(1 for r in records if r.status == "completed"),
                    running_count=sum(1 for r in records if r.status == "running"),
                    note_count=int(note_row["cnt"]) if note_row else 0,
                    board_bytes=board_bytes,
                    updated_at=str(row["updated_at"]),
                ))
                if len(summaries) >= capped:
                    break
            return summaries

    def get_board_snapshot(self, plan_id: str) -> PlanBoardSnapshot | None:
        if not _is_valid_component(plan_id):
            return None
        with self._lock:
            plan_row = self._conn.execute(
                "SELECT plan_id, status, state_json, updated_at FROM limb_plans WHERE plan_id = ?", (plan_id,),
            ).fetchone()
            if plan_row is None:
                return None
            try:
                state = json.loads(plan_row["state_json"])
            except (TypeError, ValueError):
                state = {}
            step_specs = [
                self._parse_step_spec(item)
                for item in state.get("steps", ())
                if isinstance(item, dict)
            ]
            steps = self.get_plan_snapshot(plan_id)
            note_rows = self._conn.execute(
                "SELECT seq, plan_id, organ_id, note, created_at FROM limb_plan_notes WHERE plan_id = ? ORDER BY seq ASC",
                (plan_id,),
            ).fetchall()
            notes = [
                BoardNoteRecord(
                    seq=int(r["seq"]),
                    plan_id=str(r["plan_id"]),
                    organ_id=str(r["organ_id"]),
                    note=str(r["note"]),
                    created_at=str(r["created_at"] or ""),
                )
                for r in note_rows
            ]
            expected_markdown = self._render_markdown(plan_id)
            disk_markdown, disk_bytes = self._read_board_file(plan_id)
            if disk_markdown is not None:
                board_markdown = disk_markdown
                board_bytes = disk_bytes
                board_in_sync = disk_markdown == expected_markdown
            else:
                board_markdown = expected_markdown
                board_bytes = len(expected_markdown.encode("utf-8"))
                board_in_sync = False
            return PlanBoardSnapshot(
                plan_id=plan_id,
                status=str(plan_row["status"]),
                updated_at=str(plan_row["updated_at"]),
                user_request=str(state.get("user_request", "")),
                session_id=str(state["session_id"]) if state.get("session_id") else None,
                request_id=str(state["request_id"]) if state.get("request_id") else None,
                require_merge_approval=bool(state.get("require_merge_approval", True)),
                verify_command=str(state["verify_command"]) if state.get("verify_command") else None,
                step_specs=step_specs,
                steps=steps,
                notes=notes,
                board_path=self._board_display_path(plan_id),
                board_markdown=board_markdown,
                board_bytes=board_bytes,
                board_in_sync=board_in_sync,
            )

    def _render_markdown(self, plan_id: str) -> str:
        records = self.get_plan_snapshot(plan_id)
        status = self._conn.execute("SELECT status FROM limb_plans WHERE plan_id = ?", (plan_id,)).fetchone()
        notes = self._conn.execute(
            """SELECT organ_id, note FROM (
                   SELECT seq, organ_id, note FROM limb_plan_notes WHERE plan_id = ? ORDER BY seq DESC LIMIT 20
               ) ORDER BY seq ASC""",
            (plan_id,),
        ).fetchall()
        status_label = status["status"] if status is not None else "unknown"
        lines = [f"# 协作状态 · {plan_id}", "", f"编排状态　{status_label}", "",
                 "| 步骤 | 专员 | 负责范围 | 状态 | 备忘 |", "| --- | --- | --- | --- | --- |"]
        for record in records:
            cells = (record.step_id, record.organ_id, "、".join(record.scope_paths), record.status,
                     record.milestone_note or record.detail)
            lines.append("| " + " | ".join(map(_cell, cells)) + " |")
        if notes:
            lines.extend(["", "## 共享契约与交接备忘"])
            for row in notes:
                note_lines = [_safe_text(part) for part in _clean_block(row["note"]).splitlines()]
                if not note_lines:
                    continue
                lines.append(f"- [{_safe_text(_clean(row['organ_id'], 120))}] {note_lines[0]}")
                lines.extend(f"  {part}" for part in note_lines[1:])
        return "\n".join(lines) + "\n"

    def _render(self, plan_id: str) -> None:
        folder = self._directory(plan_id)
        rendered = self._render_markdown(plan_id)
        target = NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False)
        try:
            with target:
                target.write(rendered)
            os.replace(target.name, folder / "board.md")
        finally:
            Path(target.name).unlink(missing_ok=True)
