"""SQLite conversation adapter using the graph store's connection and lock."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from threading import RLock
from typing import Any

from human_agent.contracts import (
    ChatSession, ChatTurn, LongTermGoal, OrganTicket, SessionSummary, cjk_fts_tokens, conversation_keywords, conversation_literal_patterns,
    conversation_word_patterns, is_substantive_exchange, utc_now_iso,
)

from contextlib import nullcontext
from .decisions import DecisionStorage
from .operations import Operations
from .report_methods import MethodBindings
from .model_ledger import ModelLedger
from .report_learning import ReportLearning
from .memory_store import SQLiteMemoryStore

_SESSION_SELECT = """
    SELECT s.session_id, s.title, s.created_at, s.updated_at,
        COALESCE((SELECT SUM(t.pending_approvals) FROM workspace_turns AS t
            WHERE t.session_id = s.session_id AND t.pending_approvals > 0), 0) AS pending_approvals,
        COALESCE(s.pinned, 0) AS pinned,
        COALESCE(s.workspace_root, '') AS workspace_root
    FROM workspace_sessions AS s
"""
_ARTIFACT_PREFIXES = ("data/logs/", "data/artifacts/", "artifacts/")
_PATH_PRECEDE_BLOCKED = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_./"
)
_PATH_STOP_CHARS = frozenset("""`"'*<>|\\()[]（），。；：！？、】""")
# Turns saved before replies carried dispatched_task_id can only be recognized by wording.
_ACK_FIXED_BODIES = frozenset({
    "已接单", "等待审批", "任务已取消",
    *(
        f"我{a}去{b}{c}"
        for a in ("", "先", "这就")
        for b in ("查", "找", "看看", "检查")
        for c in ("", "一下")
    ),
})
_ACK_DELEGATE_PREFIXES = tuple(
    f"{a}{b}" for a in ("我先", "已经", "已", "") for b in ("交给", "交由", "派给", "安排")
)
_ACK_LEAD_PUNCT = frozenset("，,。！!")
_ACK_TRAIL_PUNCT = frozenset("。！？!?")
_ACK_FORBIDDEN_REST = frozenset("。！？!?\n")
_GENERIC_BIGRAMS = frozenset({"任务", "历史", "之前", "刚才", "刚刚", "东西", "资料", "记录", "内容", "相关", "项目", "会话"})
_INSERT_FTS = """INSERT INTO workspace_turns_fts (rowid, user_tokens, reply_tokens, artifact_tokens)
                 VALUES (?, ?, ?, ?)"""


def _extract_artifact_paths(text: str) -> list[str]:
    found: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        matched_prefix = None
        if i == 0 or text[i - 1] not in _PATH_PRECEDE_BLOCKED:
            for prefix in _ARTIFACT_PREFIXES:
                if text.startswith(prefix, i):
                    matched_prefix = prefix
                    break
        if matched_prefix is not None:
            j = i + len(matched_prefix)
            while j < n and not text[j].isspace() and text[j] not in _PATH_STOP_CHARS:
                j += 1
            if j > i + len(matched_prefix):
                found.append(text[i:j])
                i = j
                continue
        i += 1
    return found


def _is_task_ack(text: str) -> bool:
    s = text
    for lead in ("好的", "收到"):
        if s.startswith(lead):
            s = s[len(lead):]
            idx = 0
            while idx < len(s) and (s[idx] in _ACK_LEAD_PUNCT or s[idx].isspace()):
                idx += 1
            s = s[idx:]
            break
    end = len(s)
    while end > 0 and s[end - 1] in _ACK_TRAIL_PUNCT:
        end -= 1
    s = s[:end]
    if s in _ACK_FIXED_BODIES:
        return True
    for prefix in _ACK_DELEGATE_PREFIXES:
        if s.startswith(prefix):
            rest = s[len(prefix):]
            return len(rest) <= 48 and not any(ch in _ACK_FORBIDDEN_REST for ch in rest)
    return False


def _is_incomplete_outcome(text: str) -> bool:
    if text.startswith(("编排未完成。", "编排未完成，", "编排未完成,")):
        return True
    s = text
    if s.startswith("好的"):
        s = s[2:]
        idx = 0
        while idx < len(s) and (s[idx] in "，,。" or s[idx].isspace()):
            idx += 1
        s = s[idx:]
    return s.startswith("任务已取消")


def _recall_record(turn: ChatTurn) -> dict[str, Any]:
    answers = []
    reported_tasks = set()
    for reply in turn.replies:
        text = reply.text.strip()
        if reply.approval_id or reply.dispatched_task_id or ((turn.tasks or turn.approvals) and not reply.task_id and _is_task_ack(text)):
            continue
        if is_substantive_exchange(turn.user_text, text):
            answers.append(text)
            if reply.task_id:
                reported_tasks.add(reply.task_id)
    # A finished task may have a receipt before its chat notification can be delivered.
    for task in turn.tasks:
        if task.status == "completed" and task.task_id not in reported_tasks:
            text = (task.final_text or task.one_line_status).strip()
            if text and not _is_task_ack(text) and is_substantive_exchange(turn.user_text, text):
                answers.append(text)
    reply_text = "\n".join(dict.fromkeys(answers))
    paths = [path for task in turn.tasks if task.status not in {"running", "held", "interrupted", "cancelled"}
             for path in task.artifact_paths if path]
    for text in (turn.user_text, reply_text):
        for matched in _extract_artifact_paths(text):
            path = matched.rstrip(".,;:!?…")
            if ".." not in Path(path).parts:
                paths.append(path)
    unique_paths = list(dict.fromkeys(paths))[:5]
    has_completed_task = any(task.status == "completed" for task in turn.tasks)
    only_failed_tasks = bool(turn.tasks) and not has_completed_task and not unique_paths and all(
        task.status in {"failed", "cancelled", "rejected", "interrupted"} for task in turn.tasks
    )
    incomplete_outcome = only_failed_tasks or bool(
        reply_text and not unique_paths and _is_incomplete_outcome(reply_text)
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


class SQLiteConversationStore(DecisionStorage, ReportLearning, ModelLedger, MethodBindings, Operations):
    def __init__(
        self, connection: sqlite3.Connection, lock: RLock, *, memory: SQLiteMemoryStore | None = None,
    ) -> None:
        self._conn = connection
        self._lock = lock
        self._memory = memory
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
            if "workspace_root" not in {row["name"] for row in self._conn.execute("PRAGMA table_info(workspace_sessions)")}:
                self._conn.execute("ALTER TABLE workspace_sessions ADD COLUMN workspace_root TEXT NOT NULL DEFAULT ''")
            if "generation" not in {row["name"] for row in self._conn.execute("PRAGMA table_info(workspace_sessions)")}:
                self._conn.execute("ALTER TABLE workspace_sessions ADD COLUMN generation TEXT")
            self._conn.execute("UPDATE workspace_sessions SET generation=lower(hex(randomblob(16))) WHERE generation IS NULL")
            if "round_id" not in {r["name"] for r in self._conn.execute("PRAGMA table_info(report_feedback)")}:
                self._conn.execute("ALTER TABLE report_feedback ADD COLUMN round_id TEXT")
            if "reserved_micros" not in {r["name"] for r in self._conn.execute("PRAGMA table_info(model_calls)")}:
                self._conn.execute("ALTER TABLE model_calls ADD COLUMN reserved_micros INTEGER")
            self._backfill_turn_index()
            self._unlinked_sources = memory.hide_unlinked_web_chats({
                row[0] for row in self._conn.execute("SELECT session_id FROM workspace_sessions")
            }) if memory is not None else set()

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

    def reserve_publication(self, goal: LongTermGoal, generation: str, root: str, repairs: int,
                            digest: str) -> bool:
        step = goal.current
        if not step or not step.step_key or not goal.inflight or (repairs and not goal.allow_repair):
            return False
        with self._lock, self._conn:
            cursor = self._conn.execute("""
                INSERT INTO acceptance_intents(project_key,session_id,goal_id,step_key,root,request_id,repairs,digest)
                SELECT :p,:s,:g,:step,:root,:request,:n,:digest
                FROM workspace_goals g JOIN workspace_sessions s USING(session_id)
                WHERE g.project_key=:p AND g.session_id=:s AND g.goal_id=:g AND g.revision=:v
                  AND g.inflight=:request AND s.generation=:gen
                  AND (:n=0 OR json_extract(g.state_json,'$.allow_repair')=1)
                  AND (SELECT COALESCE(sum(repairs),0) FROM acceptance_intents
                       WHERE project_key=:p AND goal_id=:g)+:n<=3
                  AND (SELECT COALESCE(sum(repairs),0) FROM acceptance_intents
                       WHERE project_key=:p AND goal_id=:g AND step_key=:step)+:n<=2
                ON CONFLICT DO NOTHING
            """, dict(p=goal.project_key, s=goal.session_id, g=goal.goal_id, step=step.step_key,
                      root=root, request=goal.inflight, n=repairs, digest=digest, v=goal.revision, gen=generation))
            return cursor.rowcount == 1

    def publication_digest(self, goal: LongTermGoal) -> str | None:
        with self._lock:
            row = self._conn.execute("""
                SELECT digest FROM acceptance_intents
                WHERE project_key=? AND session_id=? AND goal_id=? AND request_id=?
            """, (goal.project_key, goal.session_id, goal.goal_id, goal.inflight)).fetchone()
            return row[0] if row else None

    def confirm_publication(self, goal: LongTermGoal, generation: str, root: str, digest: str) -> bool:
        with self._lock, self._conn:
            return self._conn.execute("""
                UPDATE acceptance_intents SET digest=:digest
                WHERE project_key=:p AND session_id=:s AND goal_id=:g AND root=:root AND request_id=:r
                  AND digest='' AND EXISTS (
                      SELECT 1 FROM workspace_goals g JOIN workspace_sessions s USING(session_id)
                      WHERE g.project_key=:p AND g.session_id=:s AND g.goal_id=:g AND g.revision=:v
                        AND g.inflight=:r AND s.generation=:gen AND json_extract(g.state_json,'$.allow_repair')=1
                  ) AND :r=(SELECT request_id FROM workspace_turns WHERE session_id=:s ORDER BY sequence DESC LIMIT 1)
            """, dict(digest=digest, p=goal.project_key, s=goal.session_id, g=goal.goal_id, v=goal.revision,
                      root=root, r=goal.inflight, gen=generation)).rowcount == 1

    def settle_acceptance(self, project: str, generation: str, ticket: OrganTicket,
                          task_type: str, report: dict) -> bool:
        session = ticket.session_id or ""
        root = ticket.root_task_id or ticket.task_id
        with self._lock, self._conn:
            if self._conn.execute("""SELECT 1 FROM decision_events WHERE project_key=? AND session_id=?
                    AND generation=? AND kind='settings' AND json_extract(payload,'$.training')=1""",
                    (project,session,generation)).fetchone():
                report["learning_version"]=6
                report["lesson"]=ticket.routing.get("lesson",report.get("lesson"))
            cursor = self._conn.execute("""
                INSERT INTO acceptance_settlements(project_key,session_id,root,task_id,organ_id,task_type,outcome,state_json)
                SELECT ?,?,?,?,?,?,?,? FROM workspace_sessions WHERE session_id=? AND generation=?
                ON CONFLICT DO NOTHING
            """, (project, session, root, ticket.task_id, ticket.organ_id, task_type,
                  report["outcome"], json.dumps(report, ensure_ascii=False), session, generation))
            if not cursor.rowcount:
                return False
            # Retain every attempt for audit, but only the most recent one contributes to a step.
            if step_key := report.get("step_key"):
                prior = self._conn.execute("""
                    SELECT root, state_json FROM acceptance_settlements WHERE project_key=? AND session_id=?
                      AND root<>? AND json_extract(state_json,'$.step_key')=? ORDER BY sequence DESC LIMIT 1
                """, (project, session, root, step_key)).fetchone()
                if prior:
                    previous = json.loads(prior[1])
                    first = previous.get("first_checks") or previous["checks"]
                    report.update(first_checks=first, first_failed=previous.get("first_failed", False))
                    self._conn.execute("""
                        UPDATE acceptance_settlements SET state_json=json_set(state_json,'$.superseded',1)
                        WHERE project_key=? AND root=?
                    """, (project, prior[0]))
                    self._conn.execute("UPDATE acceptance_settlements SET state_json=? WHERE project_key=? AND root=?",
                                       (json.dumps(report, ensure_ascii=False), project, root))
            self._record_method_result(project, session, report)
            # Count the original mistake once even when the final version was repaired.
            checks = report.get("first_checks") or report["checks"]
            self._conn.executemany("""
                INSERT INTO acceptance_checks(project_key,session_id,root,organ_id,task_type,item,status)
                VALUES(?,?,?,?,?,?,?)
            """, [(project, session, root, ticket.organ_id, task_type, item, status)
                  for item, status in {c["key"]:c["status"] for c in checks}.items()])
            return True

    def revoke_acceptance(self, project: str, root: str) -> bool:
        with self._lock, self._conn:
            self.withdraw_observation(project,root)
            return self._conn.execute("""
                UPDATE acceptance_settlements SET corrected=1
                WHERE project_key=? AND root=? AND corrected=0
            """, (project,root)).rowcount == 1

    def acceptance_history(self, project: str, organ: str, task_type: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("""
                WITH ranked AS (
                    SELECT c.sequence,c.item AS key,
                           CASE WHEN s.corrected THEN 'unknown' ELSE c.status END AS status,
                           row_number() OVER (PARTITION BY c.item ORDER BY c.sequence DESC) AS pos
                    FROM acceptance_checks c JOIN acceptance_settlements s USING(project_key,root)
                    WHERE c.project_key=? AND c.organ_id=? AND c.task_type=?
                      AND json_extract(s.state_json,'$.superseded') IS NULL
                )
                SELECT key,status FROM ranked WHERE pos<=32 ORDER BY sequence
            """, (project,organ,task_type)).fetchall()
            return [dict(r) for r in rows]

    def list_goals(self, project: str, session: str | None, *, inflight: str | None = None) -> list[LongTermGoal]:
        sql = "SELECT state_json FROM workspace_goals WHERE project_key=?"
        args = [project]
        if session is not None:
            sql += " AND session_id=?"
            args.append(session)
        else:  # Recovery only reads interrupted runs.
            sql += " AND (inflight<>'' OR json_extract(state_json,'$.auto')=1)"
        if inflight is not None:
            sql += " AND inflight=?"
            args.append(inflight)
        with self._lock:
            rows = self._conn.execute(sql + " ORDER BY rowid DESC", args).fetchall()
        return [LongTermGoal.model_validate_json(row[0]) for row in rows]

    def session_generation(self, session: str) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT generation FROM workspace_sessions WHERE session_id=?", (session,)).fetchone()
            return row[0] if row else None

    def save_goal(self, goal: LongTermGoal, expected_revision: int, generation: str | None = None) -> bool:
        key = (goal.project_key, goal.session_id, goal.goal_id)
        state = (goal.revision, goal.inflight, goal.model_dump_json())
        if goal.revision != expected_revision + 1:
            raise ValueError("目标版本不连续。")
        with self._lock, (nullcontext() if self._decision_key else self._conn):
            if not expected_revision:
                cursor = self._conn.execute("""
                    INSERT INTO workspace_goals(project_key,session_id,goal_id,revision,inflight,state_json)
                    SELECT ?,?,?,?,?,? WHERE EXISTS (SELECT 1 FROM workspace_sessions WHERE session_id=? AND generation=?)
                    ON CONFLICT DO NOTHING
                """, (*key, *state, goal.session_id, generation))
            else:
                cursor = self._conn.execute("""
                    UPDATE OR IGNORE workspace_goals SET revision=?, inflight=?, state_json=?
                    WHERE project_key=? AND session_id=? AND goal_id=? AND revision=?
                """, (*state, *key, expected_revision))
            if cursor.rowcount and (not expected_revision or (goal.history and
                    goal.history[-1].startswith(("已重新规划","已更新来源")))):
                graph = [dict(key=s.step_key,artifact=s.artifact,sources=s.requirements.get("sources",[]))
                         for s in goal.steps]
                self._conn.execute("INSERT INTO goal_dependencies VALUES(?,?,?,?,?)",
                                   (*key,goal.revision,json.dumps(graph,ensure_ascii=False)))
            if cursor.rowcount:
                self.settle_decision(goal)
            return cursor.rowcount == 1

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
                """INSERT INTO workspace_sessions (session_id, title, created_at, updated_at, generation)
                   VALUES (?, ?, ?, ?, lower(hex(randomblob(16)))) ON CONFLICT (session_id) DO NOTHING""",
                (session_id, title, now, now),
            )
            session = self.get_session(session_id)
            assert session is not None
            return session, cursor.rowcount == 1

    def update_session(
        self, session_id: str, *, title: str | None = None, pinned: bool | None = None,
        workspace_root: str | None = None,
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
            if workspace_root is not None:
                updates.append("workspace_root = ?")
                params.append(workspace_root.strip())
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
            for table in ("decision_events", "operation_receipts", "goal_dependencies", "method_grants", "method_bindings", "model_calls", "report_preferences", "report_feedback", "acceptance_checks", "acceptance_settlements", "acceptance_intents", "workspace_goals"):
                self._conn.execute(f"DELETE FROM {table} WHERE session_id = ?", (session_id,))
            self._conn.execute("DELETE FROM workspace_context WHERE session_id = ?", (session_id,))
            # Explicit recall can pin a source excerpt in a different session's desktop.
            others = self._conn.execute(
                "SELECT session_id, state_json FROM workspace_context WHERE instr(state_json, ?) > 0",
                (json.dumps(session_id),),
            ).fetchall()
            for row in others:
                state = json.loads(row["state_json"])
                self._remove_excerpts(state, {session_id})
                self._conn.execute(
                    "UPDATE workspace_context SET state_json = ? WHERE session_id = ?",
                    (json.dumps(state, ensure_ascii=False), row["session_id"]),
                )
            self._conn.execute("DELETE FROM workspace_sessions WHERE session_id = ?", (session_id,))
            # Leave the original session available for retry if the memory transaction fails.
            if self._memory is not None:
                self._memory.forget_session(session_id)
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

    @staticmethod
    def _remove_excerpts(state: dict[str, Any], sources: set[str]) -> None:
        notes = state.get("desktop", {}).get("recalled_notes", {})
        for items in notes.values():
            items[:] = [item for item in items if item.get("source_session_id") not in sources]

    def pending_reflection_sessions(self) -> list[str]:
        """At startup, load only sessions that still have an outstanding check."""
        with self._lock:
            return [row[0] for row in self._conn.execute(
                """SELECT session_id FROM workspace_context
                   WHERE json_valid(state_json) AND json_extract(state_json, '$.reflection_pending') = 1"""
            )]

    def get_context(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT state_json FROM workspace_context WHERE session_id = ?", (session_id,),
            ).fetchone()
        if row is None:
            return None
        state = json.loads(row["state_json"])
        if self._unlinked_sources:
            self._remove_excerpts(state, self._unlinked_sources)
        return state

    def save_context(self, session_id: str, state: dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """INSERT INTO workspace_context (session_id, state_json) VALUES (?, ?)
                   ON CONFLICT (session_id) DO UPDATE SET state_json = excluded.state_json""",
                (session_id, json.dumps(state, ensure_ascii=False)),
            )

    def _restore_publication(self, turn, task) -> bool:
        if any(a.status == "pending" for a in turn.approvals):
            return False
        records = self._conn.execute("""
            SELECT e.payload FROM decision_events e
            JOIN workspace_sessions s USING(session_id, generation)
            WHERE e.session_id=? AND kind='delivery_root' AND event_key=?
              AND json_extract(payload,'$.request')=?""",
            (turn.session_id, task.task_id, turn.request_id)).fetchall()
        if len(records) != 1:
            return False
        receipt = json.loads(records[0]["payload"])
        audit = receipt.get("audit", {})
        manifest = audit.get("manifest")
        if (receipt["contract"]["mode"] != "enforce" or not manifest
                or audit.get("outcome") != "passed"):
            return False
        indexes = self._conn.execute(
            "SELECT file_index,path,revision FROM workspace_artifacts WHERE task_id=? ORDER BY file_index",
            (receipt["attempt"],)).fetchall()
        if [tuple(r) for r in indexes] != [
                (i, item["path"], "sha256:"+item["digest"]) for i,item in enumerate(manifest)]:
            return False
        task.artifact_paths = [item["path"] for item in manifest]
        task.acceptance = audit
        task.status = "completed"
        task.one_line_status = task.final_text = "服务重启后已恢复验收通过的文件。"
        return True

    def interrupt_unfinished(self) -> None:
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT sequence, state_json FROM workspace_turns WHERE incomplete = 1"
            ).fetchall()
            for row in rows:
                turn = self._turn(row)
                restored = False
                pending = turn.status == "pending"
                if pending:
                    turn.status = "interrupted"
                    turn.error = "服务已重启，这条消息未处理完。"
                for task in turn.tasks:
                    if task.status == "running" or task.status == "held":
                        if self._restore_publication(turn, task):
                            restored = True
                            continue
                        task.status = "interrupted"
                        task.one_line_status = "服务重启，任务已中断。"
                        for entry in task.feed:
                            if entry.get("status") == "running":
                                entry["status"] = "error"
                        for step in task.step_details:
                            if step["status"] in {"pending", "running"}:
                                step["status"] = "interrupted"
                                step["detail"] = "服务重启，步骤已中断。"
                if restored and pending and all(t.status == "completed" for t in turn.tasks):
                    turn.status, turn.error = "replied", ""
                for approval in turn.approvals:
                    if approval.status == "pending":
                        approval.status = "interrupted"
                self._save(turn)
