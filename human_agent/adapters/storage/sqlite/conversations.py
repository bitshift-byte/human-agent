"""SQLite conversation adapter using the graph store's connection and lock."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from threading import RLock
from typing import Any

from human_agent.contracts import (
    ChatSession, ChatTurn, SessionSummary, cjk_fts_tokens, conversation_keywords, conversation_literal_patterns,
    conversation_word_patterns, is_substantive_exchange, utc_now_iso,
)

_SESSION_SELECT = """
    SELECT s.session_id, s.title, s.created_at, s.updated_at,
        COALESCE((SELECT SUM(t.pending_approvals) FROM workspace_turns AS t
            WHERE t.session_id = s.session_id AND t.pending_approvals > 0), 0) AS pending_approvals,
        COALESCE(s.pinned, 0) AS pinned
    FROM workspace_sessions AS s
"""
_ARTIFACT_PATH = re.compile(
    r'''(?<![A-Za-z0-9_./])(?:data/(?:logs|artifacts)|artifacts)/[^\s`"'*<>|\\()\[\]（），。；：！？、】]+''',
)
_TASK_ACK = re.compile(
    r"^(?:(?:好的|收到)[，,。！!\s]*)?(?:我(?:先|这就)?去(?:查|找|看看|检查)(?:一下)?|已接单|等待审批|任务已取消|"
    r"(?:我先|已|已经)?(?:交给|交由|派给|安排)[^。！？!?\n]{0,48})[。！？!?]*$",
)
_INCOMPLETE_OUTCOME = re.compile(r"^(?:编排未完成[。，,]|(?:好的[，,。\s]*)?任务已取消[。！!]?)")
_GENERIC_BIGRAMS = frozenset({"任务", "历史", "之前", "刚才", "刚刚", "东西", "资料", "记录", "内容", "相关", "项目", "会话"})
_INSERT_FTS = """INSERT INTO workspace_turns_fts (rowid, user_tokens, reply_tokens, artifact_tokens)
                 VALUES (?, ?, ?, ?)"""


def _recall_record(turn: ChatTurn) -> dict[str, Any]:
    answers = []
    reported_tasks = set()
    for reply in turn.replies:
        text = reply.text.strip()
        if reply.approval_id or ((turn.tasks or turn.approvals) and not reply.task_id and _TASK_ACK.fullmatch(text)):
            continue
        if is_substantive_exchange(turn.user_text, text):
            answers.append(text)
            if reply.task_id:
                reported_tasks.add(reply.task_id)
    # A finished task may have a receipt before its chat notification can be delivered.
    for task in turn.tasks:
        if task.status == "completed" and task.task_id not in reported_tasks:
            text = (task.final_text or task.one_line_status).strip()
            if text and not _TASK_ACK.fullmatch(text) and is_substantive_exchange(turn.user_text, text):
                answers.append(text)
    reply_text = "\n".join(dict.fromkeys(answers))
    paths = [path for task in turn.tasks if task.status not in {"running", "held", "interrupted", "cancelled"}
             for path in task.artifact_paths if path]
    for text in (turn.user_text, reply_text):
        for match in _ARTIFACT_PATH.finditer(text):
            path = match[0].rstrip(".,;:!?…")
            if ".." not in Path(path).parts:
                paths.append(path)
    unique_paths = list(dict.fromkeys(paths))[:5]
    has_completed_task = any(task.status == "completed" for task in turn.tasks)
    only_failed_tasks = bool(turn.tasks) and not has_completed_task and not unique_paths and all(
        task.status in {"failed", "cancelled", "rejected", "interrupted"} for task in turn.tasks
    )
    incomplete_outcome = only_failed_tasks or bool(
        reply_text and not unique_paths and _INCOMPLETE_OUTCOME.match(reply_text)
    )
    return {
        "session_id": turn.session_id, "request_id": turn.request_id, "sequence": turn.sequence,
        "created_at": turn.created_at, "user_text": turn.user_text, "assistant_reply_summary": reply_text,
        "artifact_paths": unique_paths, "has_deliverable": bool(unique_paths) or has_completed_task,
        "incomplete_outcome": incomplete_outcome,
    }


def _index_values(turn: ChatTurn) -> tuple[int, str, str, str] | None:
    if turn.status != "replied" or turn.incomplete:
        return None
    record = _recall_record(turn)
    if not record["assistant_reply_summary"] and not any(
        task.status == "completed" and task.artifact_paths for task in turn.tasks
    ):
        return None
    user_tokens, reply_tokens, artifact_tokens = (
        " ".join(cjk_fts_tokens(text.casefold()))
        for text in (turn.user_text, record["assistant_reply_summary"], " ".join(record["artifact_paths"]))
    )
    return turn.sequence, user_tokens, reply_tokens, artifact_tokens


class SQLiteConversationStore:
    def __init__(self, connection: sqlite3.Connection, lock: RLock) -> None:
        self._conn = connection
        self._lock = lock
        schema = Path(__file__).with_name("conversations.sql").read_text(encoding="utf-8")
        with self._lock, self._conn:
            self._conn.create_function("conversation_casefold", 1, str.casefold, deterministic=True)
            self._conn.executescript(schema)
            # A second connection may open or write to the same database during migration.
            self._conn.execute("BEGIN IMMEDIATE")
            if "revision" not in {row["name"] for row in self._conn.execute("PRAGMA table_info(workspace_artifacts)")}:
                self._conn.execute("ALTER TABLE workspace_artifacts ADD COLUMN revision TEXT")
            if "pinned" not in {row["name"] for row in self._conn.execute("PRAGMA table_info(workspace_sessions)")}:
                self._conn.execute("ALTER TABLE workspace_sessions ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
            self._backfill_turn_index()

    def _backfill_turn_index(self) -> None:
        indexed = {
            row["rowid"]: (row["user_tokens"], row["reply_tokens"], row["artifact_tokens"])
            for row in self._conn.execute(
                "SELECT rowid, user_tokens, reply_tokens, artifact_tokens FROM workspace_turns_fts"
            )
        }
        rows = self._conn.execute("""
            SELECT sequence, state_json FROM workspace_turns
            WHERE incomplete = 0 AND json_extract(state_json, '$.status') = 'replied'
        """).fetchall()
        valid_ids: set[int] = set()
        updates: list[tuple[int, str, str, str]] = []
        for row in rows:
            values = _index_values(self._turn(row))
            if values is None:
                continue
            seq = values[0]
            valid_ids.add(seq)
            if indexed.get(seq) != values[1:]:
                updates.append(values)
        stale = [(rowid,) for rowid in indexed.keys() - valid_ids]
        if stale:
            self._conn.executemany("DELETE FROM workspace_turns_fts WHERE rowid = ?", stale)
        if updates:
            self._conn.executemany("DELETE FROM workspace_turns_fts WHERE rowid = ?", [(v[0],) for v in updates])
            self._conn.executemany(_INSERT_FTS, updates)

    @staticmethod
    def _session(row: sqlite3.Row) -> ChatSession:
        raw = dict(row)
        raw["pinned"] = bool(raw.get("pinned", 0))
        return ChatSession(**raw)

    def list_sessions(self) -> list[ChatSession]:
        with self._lock:
            rows = self._conn.execute(
                _SESSION_SELECT + " ORDER BY COALESCE(s.pinned, 0) DESC, s.updated_at DESC, s.last_sequence DESC, s.rowid DESC"
            ).fetchall()
        return [self._session(row) for row in rows]

    def get_session(self, session_id: str) -> ChatSession | None:
        with self._lock:
            row = self._conn.execute(_SESSION_SELECT + " WHERE s.session_id = ?", (session_id,)).fetchone()
        return self._session(row) if row else None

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

    def update_session(
        self, session_id: str, *, title: str | None = None, pinned: bool | None = None,
    ) -> ChatSession | None:
        with self._lock, self._conn:
            if self.get_session(session_id) is None:
                return None
            updates: list[str] = []
            params: list[Any] = []
            if title is not None:
                cleaned = " ".join(title.split())[:80]
                if cleaned:
                    updates.append("title = ?")
                    params.append(cleaned)
            if pinned is not None:
                updates.append("pinned = ?")
                params.append(1 if pinned else 0)
            if updates:
                params.append(session_id)
                self._conn.execute(
                    f"UPDATE workspace_sessions SET {', '.join(updates)} WHERE session_id = ?",
                    params,
                )
            return self.get_session(session_id)

    def delete_session(self, session_id: str) -> bool:
        with self._lock, self._conn:
            existing = self.get_session(session_id)
            if existing is None:
                return False
            seqs = [
                row["sequence"]
                for row in self._conn.execute(
                    "SELECT sequence FROM workspace_turns WHERE session_id = ?", (session_id,),
                ).fetchall()
            ]
            if seqs:
                self._conn.executemany(
                    "DELETE FROM workspace_turns_fts WHERE rowid = ?", [(seq,) for seq in seqs],
                )
            self._conn.execute("DELETE FROM workspace_turns WHERE session_id = ?", (session_id,))
            self._conn.execute("DELETE FROM workspace_context WHERE session_id = ?", (session_id,))
            self._conn.execute("DELETE FROM workspace_sessions WHERE session_id = ?", (session_id,))
            return True

    def search_sessions(self, query: str, limit: int = 20) -> list[dict[str, Any]]:
        cleaned = query.strip()
        if not cleaned:
            return []
        keyword = cleaned.casefold()
        results: list[dict[str, Any]] = []
        seen_sessions: set[str] = set()
        with self._lock:
            title_rows = self._conn.execute(
                _SESSION_SELECT + " WHERE conversation_casefold(s.title) LIKE ? ORDER BY COALESCE(s.pinned, 0) DESC, s.updated_at DESC LIMIT ?",
                (f"%{keyword}%", limit),
            ).fetchall()
            for row in title_rows:
                sess = self._session(row)
                seen_sessions.add(sess.session_id)
                results.append({
                    "session_id": sess.session_id,
                    "title": sess.title,
                    "updated_at": sess.updated_at,
                    "pinned": sess.pinned,
                    "snippet": "",
                    "match_type": "title",
                })
        remaining = max(0, limit - len(results))
        if remaining > 0:
            turn_hits = self.search_workspace_turns(query=cleaned, limit=max(remaining * 2, 10))
            for hit in turn_hits:
                sid = hit["session_id"]
                if sid in seen_sessions:
                    continue
                sess = self.get_session(sid)
                if sess is None:
                    continue
                seen_sessions.add(sid)
                snippet = (hit.get("user_text") or hit.get("assistant_reply_summary") or "").strip()
                results.append({
                    "session_id": sess.session_id,
                    "title": sess.title,
                    "updated_at": sess.updated_at,
                    "pinned": sess.pinned,
                    "snippet": snippet[:140],
                    "sequence": hit.get("sequence"),
                    "match_type": "message",
                })
                if len(results) >= limit:
                    break
        return results

    def add_turn(self, turn: ChatTurn) -> tuple[ChatTurn, bool]:
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """INSERT INTO workspace_turns (session_id, request_id, state_json, incomplete, pending_approvals)
                   VALUES (?, ?, ?, ?, ?) ON CONFLICT (session_id, request_id) DO NOTHING""",
                (turn.session_id, turn.request_id, json.dumps(turn.to_dict(), ensure_ascii=False),
                 turn.incomplete, turn.pending_approvals),
            )
            if cursor.rowcount == 0:
                existing = self.get_turn(turn.session_id, turn.request_id)
                assert existing is not None
                return existing, False
            turn.sequence = cursor.lastrowid
            if (values := _index_values(turn)) is not None:
                self._conn.execute(_INSERT_FTS, values)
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

    def search_session_turns(self, session_id: str, query: str | None = None, limit: int = 4) -> list[dict[str, Any]]:
        if limit <= 0:
            return []
        keyword = (query or "").strip().casefold()
        # Preserve conjunctive, literal local matches before trying Chinese bigrams.
        source = """FROM workspace_turns AS t JOIN workspace_turns_fts AS f ON f.rowid = t.sequence
                    WHERE t.session_id = :session_id AND t.incomplete = 0
                      AND json_extract(t.state_json, '$.status') = 'replied'"""
        if keyword:
            sql = f"""
                WITH history AS (
                    SELECT sequence, state_json,
                        conversation_casefold(COALESCE(json_extract(state_json, '$.user_text'), '')) AS user_text,
                        conversation_casefold(COALESCE((
                            SELECT group_concat(json_extract(reply.value, '$.text'), char(10))
                            FROM json_each(state_json, '$.replies') AS reply
                        ), '')) AS reply_text
                    {source}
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
                SELECT sequence, state_json {source}
                ORDER BY sequence DESC LIMIT :limit
            """
        args = {
            "session_id": session_id, "limit": limit,
            "keyword": keyword, "terms": json.dumps(conversation_keywords(keyword)),
        }
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        if not rows and keyword:
            return self._search_indexed_turns(None, session_id, keyword, limit)
        return [_recall_record(self._turn(row)) for row in rows]

    def list_recent_session_summaries(
        self, exclude_session_id: str | None = None, limit: int = 3,
    ) -> list[SessionSummary]:
        capped = max(0, min(limit, 3))
        if capped == 0:
            return []
        with self._lock:
            sessions = self._conn.execute("""
                SELECT s.session_id, s.title, s.updated_at
                FROM workspace_sessions AS s
                WHERE (:excluded IS NULL OR s.session_id != :excluded)
                  AND EXISTS (
                      SELECT 1 FROM workspace_turns AS recent
                      JOIN workspace_turns_fts AS f ON f.rowid = recent.sequence
                      WHERE recent.session_id = s.session_id AND recent.incomplete = 0
                        AND json_extract(recent.state_json, '$.status') = 'replied'
                  )
                ORDER BY s.updated_at DESC, s.last_sequence DESC, s.rowid DESC LIMIT :limit
            """, {"excluded": exclude_session_id, "limit": capped}).fetchall()
            turn_rows = {
                session["session_id"]: self._conn.execute("""
                    SELECT recent.sequence, recent.state_json
                    FROM workspace_turns AS recent
                    JOIN workspace_turns_fts AS f ON f.rowid = recent.sequence
                    WHERE recent.session_id = ? AND recent.incomplete = 0
                      AND json_extract(recent.state_json, '$.status') = 'replied'
                    ORDER BY recent.sequence DESC LIMIT 6
                """, (session["session_id"],)).fetchall()
                for session in sessions
            }
        summaries = []
        for session in sessions:
            candidates = [
                (turn, _recall_record(turn))
                for turn in (self._turn(row) for row in turn_rows[session["session_id"]])
            ]
            if not candidates:
                continue
            # Prefer the latest deliverable or completed answer over a trailing aborted attempt.
            turn, record = next(
                (pair for pair in candidates if not pair[1]["incomplete_outcome"]),
                candidates[0],
            )
            answer = record["assistant_reply_summary"] or turn.user_text
            summaries.append(SessionSummary(
                turn.session_id, " ".join(session["title"].split())[:24], session["updated_at"],
                " ".join(answer.split())[:48], record["artifact_paths"],
            ))
        return summaries

    def search_workspace_turns(
        self, *, exclude_session_id: str | None = None, target_session_id: str | None = None,
        query: str | None = None, limit: int = 4,
    ) -> list[dict[str, Any]]:
        return self._search_indexed_turns(exclude_session_id, target_session_id, (query or "").strip().casefold(), limit)

    def _search_indexed_turns(
        self, exclude_session_id: str | None, target_session_id: str | None, keyword: str, limit: int,
    ) -> list[dict[str, Any]]:
        tokens = set(cjk_fts_tokens(keyword))
        if limit <= 0 or (keyword and not tokens):
            return []
        search_tokens = tokens - _GENERIC_BIGRAMS or tokens
        args = {
            "excluded": exclude_session_id, "target": target_session_id, "limit": limit,
            "candidate_limit": max(64, limit * 16),
            "match": " OR ".join(f'"{token}"' for token in sorted(search_tokens)),
        }
        source = """
            FROM workspace_turns_fts JOIN workspace_turns AS t ON t.sequence = workspace_turns_fts.rowid
            JOIN workspace_sessions AS s ON s.session_id = t.session_id
            WHERE t.incomplete = 0 AND json_extract(t.state_json, '$.status') = 'replied'
              AND (:excluded IS NULL OR t.session_id != :excluded)
              AND (:target IS NULL OR t.session_id = :target)
        """
        if keyword:
            sql = f"""
                SELECT t.sequence, t.state_json, s.title, user_tokens, reply_tokens, artifact_tokens,
                       bm25(workspace_turns_fts, 2.0, 1.0, 3.0) AS relevance
                {source} AND workspace_turns_fts MATCH :match
                ORDER BY relevance ASC, t.sequence DESC LIMIT :candidate_limit
            """
        else:
            sql = f"""SELECT t.sequence, t.state_json, s.title {source}
                      ORDER BY t.sequence DESC LIMIT :limit"""
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()

        strict_patterns = conversation_literal_patterns(keyword)
        word_patterns = conversation_word_patterns(keyword)

        ranked = []
        for row in rows:
            item = _recall_record(self._turn(row))
            item["session_title"] = row["title"]
            rank = (0, 0, 0, 0, 0, 0.0, -row["sequence"])
            if keyword:
                body_fields = [text.casefold() for text in (
                    item["user_text"], item["assistant_reply_summary"], "\n".join(item["artifact_paths"]),
                )]
                if not all(any(pattern.search(text) for text in body_fields) for pattern in strict_patterns):
                    continue
                all_fields = [*body_fields, row["title"].casefold()]
                word_hits = sum(any(pattern.search(text) for text in all_fields) for pattern in word_patterns)
                if word_patterns and word_hits == 0:
                    continue
                indexed = set(f'{row["user_tokens"]} {row["reply_tokens"]} {row["artifact_tokens"]}'.split())
                title_tokens = set(cjk_fts_tokens(row["title"].casefold()))
                matched_tokens = len(search_tokens & (indexed | title_tokens))
                rank = (
                    -sum(keyword in text for text in body_fields),
                    -word_hits,
                    -matched_tokens,
                    -int(item["has_deliverable"]),
                    int(item["incomplete_outcome"]),
                    row["relevance"],
                    -row["sequence"],
                )
            ranked.append((rank, item))
        ranked.sort(key=lambda match: match[0])
        return [item for _, item in ranked[:limit]]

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
        saved = self._conn.execute(
            """UPDATE workspace_turns SET state_json = ?, incomplete = ?, pending_approvals = ?
               WHERE sequence = ?""",
            (json.dumps(turn.to_dict(), ensure_ascii=False), turn.incomplete, turn.pending_approvals, turn.sequence),
        )
        if saved.rowcount:
            self._conn.execute("DELETE FROM workspace_turns_fts WHERE rowid = ?", (turn.sequence,))
            if (values := _index_values(turn)) is not None:
                self._conn.execute(_INSERT_FTS, values)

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
