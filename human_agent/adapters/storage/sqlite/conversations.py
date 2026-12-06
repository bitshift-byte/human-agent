"""SQLite conversation adapter using the graph store's connection and lock."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from threading import RLock
from typing import Any

from human_agent.contracts import ChatSession, ChatTurn, conversation_keywords, utc_now_iso

_SESSION_SELECT = """
    SELECT s.session_id, s.title, s.created_at, s.updated_at,
        COALESCE((SELECT SUM(t.pending_approvals) FROM workspace_turns AS t
            WHERE t.session_id = s.session_id AND t.pending_approvals > 0), 0) AS pending_approvals
    FROM workspace_sessions AS s
"""


class SQLiteConversationStore:
    def __init__(self, connection: sqlite3.Connection, lock: RLock) -> None:
        self._conn = connection
        self._lock = lock
        schema = Path(__file__).with_name("conversations.sql").read_text(encoding="utf-8")
        with self._lock:
            self._conn.create_function("conversation_casefold", 1, str.casefold, deterministic=True)
            self._conn.executescript(schema)
            if "revision" not in {row["name"] for row in self._conn.execute("PRAGMA table_info(workspace_artifacts)")}:
                self._conn.execute("ALTER TABLE workspace_artifacts ADD COLUMN revision TEXT")

    def list_sessions(self) -> list[ChatSession]:
        with self._lock:
            rows = self._conn.execute(
                _SESSION_SELECT + " ORDER BY s.updated_at DESC, s.last_sequence DESC, s.rowid DESC"
            ).fetchall()
        return [ChatSession(**dict(row)) for row in rows]

    def get_session(self, session_id: str) -> ChatSession | None:
        with self._lock:
            row = self._conn.execute(_SESSION_SELECT + " WHERE s.session_id = ?", (session_id,)).fetchone()
        return ChatSession(**dict(row)) if row else None

    def create_session(self, session_id: str, title: str = "新建对话") -> tuple[ChatSession, bool]:
        now = utc_now_iso()
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """INSERT INTO workspace_sessions (session_id, title, created_at, updated_at)
                   VALUES (?, ?, ?, ?) ON CONFLICT (session_id) DO NOTHING""",
                (session_id, title, now, now),
            )
            session = self.get_session(session_id)
            assert session is not None
            return session, cursor.rowcount == 1

    def add_turn(self, turn: ChatTurn) -> tuple[ChatTurn, bool]:
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """INSERT INTO workspace_turns (session_id, request_id, state_json, incomplete)
                   VALUES (?, ?, ?, 1) ON CONFLICT (session_id, request_id) DO NOTHING""",
                (turn.session_id, turn.request_id, json.dumps(turn.to_dict(), ensure_ascii=False)),
            )
            if cursor.rowcount == 0:
                existing = self.get_turn(turn.session_id, turn.request_id)
                assert existing is not None
                return existing, False
            turn.sequence = cursor.lastrowid
            summary = " ".join(turn.user_text.split())
            title = summary.split("。", 1)[0] or summary
            self._conn.execute(
                """UPDATE workspace_sessions SET
                       title = CASE WHEN last_sequence = 0 AND title = '新建对话' THEN ? ELSE title END,
                       updated_at = ?, last_sequence = ?
                   WHERE session_id = ?""",
                (title[:24] + ("…" if len(title) > 24 else ""), turn.created_at, turn.sequence, turn.session_id),
            )
            return turn, True

    @staticmethod
    def _turn(row: sqlite3.Row) -> ChatTurn:
        return ChatTurn.from_dict({**json.loads(row["state_json"]), "sequence": row["sequence"]})

    def get_turn(self, session_id: str, request_id: str) -> ChatTurn | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT sequence, state_json FROM workspace_turns WHERE session_id = ? AND request_id = ?",
                (session_id, request_id),
            ).fetchone()
        return self._turn(row) if row else None

    def list_turns(self, session_id: str, limit: int, before: int | None = None) -> list[ChatTurn]:
        with self._lock:
            if before is None:
                rows = self._conn.execute(
                    """SELECT sequence, state_json FROM workspace_turns WHERE session_id = ?
                       ORDER BY sequence DESC LIMIT ?""",
                    (session_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """SELECT sequence, state_json FROM workspace_turns WHERE session_id = ? AND sequence < ?
                       ORDER BY sequence DESC LIMIT ?""",
                    (session_id, before, limit),
                ).fetchall()
        return [self._turn(row) for row in reversed(rows)]

    def search_session_turns(self, session_id: str, query: str | None = None, limit: int = 4) -> list[dict[str, str]]:
        if limit <= 0:
            return []
        keyword = (query or "").strip().casefold()
        # The channel inserts the current request before invoking the supervisor.
        # Only replied turns are history. The session index also scopes legacy rows.
        replied = "session_id = :session_id AND json_extract(state_json, '$.status') = 'replied'"
        if keyword:
            sql = f"""
                WITH history AS (
                    SELECT sequence, state_json,
                        conversation_casefold(COALESCE(json_extract(state_json, '$.user_text'), '')) AS user_text,
                        conversation_casefold(COALESCE((
                            SELECT group_concat(json_extract(reply.value, '$.text'), char(10))
                            FROM json_each(state_json, '$.replies') AS reply
                        ), '')) AS reply_text
                    FROM workspace_turns WHERE {replied}
                )
                SELECT sequence, state_json FROM history
                WHERE NOT EXISTS (
                    SELECT 1 FROM json_each(:terms) AS term
                    WHERE instr(user_text, term.value) = 0 AND instr(reply_text, term.value) = 0
                )
                ORDER BY ((instr(user_text, :keyword) > 0) + (instr(reply_text, :keyword) > 0)) DESC,
                         sequence DESC LIMIT :limit
            """
        else:
            sql = f"""
                SELECT sequence, state_json FROM workspace_turns WHERE {replied}
                ORDER BY sequence DESC LIMIT :limit
            """
        args = {
            "session_id": session_id, "limit": limit,
            "keyword": keyword, "terms": json.dumps(conversation_keywords(keyword)),
        }
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [{
            "user_text": turn.user_text,
            "assistant_reply_summary": "\n".join(reply.text for reply in turn.replies if reply.text.strip()),
        } for turn in map(self._turn, rows)]

    def save_turn(self, turn: ChatTurn, artifacts: tuple[tuple[str, int, str, str], ...] = ()) -> None:
        with self._lock, self._conn:
            self._save(turn)
            self._conn.executemany(
                """INSERT INTO workspace_artifacts (task_id, file_index, path, revision) VALUES (?, ?, ?, ?)
                   ON CONFLICT (task_id, file_index) DO NOTHING""",
                artifacts,
            )

    def unfinished_turns(self, session_id: str, before: int) -> list[ChatTurn]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT sequence, state_json FROM workspace_turns
                   WHERE incomplete = 1 AND session_id = ? AND sequence < ? ORDER BY sequence""",
                (session_id, before),
            ).fetchall()
        return [self._turn(row) for row in rows]

    def _save(self, turn: ChatTurn) -> None:
        self._conn.execute(
            """UPDATE workspace_turns SET state_json = ?, incomplete = ?, pending_approvals = ?
               WHERE sequence = ?""",
            (json.dumps(turn.to_dict(), ensure_ascii=False), turn.incomplete, turn.pending_approvals, turn.sequence),
        )

    def get_artifact(self, task_id: str, index: int) -> tuple[str, str | None] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT path, revision FROM workspace_artifacts WHERE task_id = ? AND file_index = ?", (task_id, index)
            ).fetchone()
        return (row["path"], row["revision"]) if row else None

    def get_context(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT state_json FROM workspace_context WHERE session_id = ?", (session_id,),
            ).fetchone()
        return json.loads(row["state_json"]) if row else None

    def save_context(self, session_id: str, state: dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO workspace_context (session_id, state_json) VALUES (?, ?)
                   ON CONFLICT (session_id) DO UPDATE SET state_json = excluded.state_json""",
                (session_id, json.dumps(state, ensure_ascii=False)),
            )

    def interrupt_unfinished(self) -> None:
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT sequence, state_json FROM workspace_turns WHERE incomplete = 1"
            ).fetchall()
            for row in rows:
                turn = self._turn(row)
                if turn.status == "pending":
                    turn.status = "interrupted"
                    turn.error = "服务已重启，这条消息未处理完。"
                for task in turn.tasks:
                    if task.status == "running" or task.status == "held":
                        task.status = "interrupted"
                        task.one_line_status = "服务重启，任务已中断。"
                        for entry in task.feed:
                            if entry.get("status") == "running":
                                entry["status"] = "error"
                        for step in task.step_details:
                            if step["status"] in {"pending", "running"}:
                                step["status"] = "interrupted"
                                step["detail"] = "服务重启，步骤已中断。"
                for approval in turn.approvals:
                    if approval.status == "pending":
                        approval.status = "interrupted"
                self._save(turn)
