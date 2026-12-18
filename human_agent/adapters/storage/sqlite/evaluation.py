"""Bounded, read-only projections of existing receipts for one session."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path
from threading import RLock


def evaluation_receipts(
    conn: sqlite3.Connection, lock: RLock, workspace: Path, roots: list[str], session_id: str,
) -> dict:
    params = {
        "project": hashlib.sha256(os.fsencode(workspace.resolve())).hexdigest(),
        "roots": json.dumps(roots), "session": session_id,
    }
    with lock:
        assignments = conn.execute("""
            SELECT r.root_task_id, r.organ_id, r.task_type, r.success, r.rework, r.duration_ms,
                   r.evidence_code, r.corrected_at IS NOT NULL AS corrected
            FROM organ_routing_receipts r
            WHERE r.project_key = :project AND r.root_task_id IN (SELECT value FROM json_each(:roots))
            ORDER BY r.sequence
        """, params).fetchall()
        corrections = conn.execute("""
            SELECT root_task_id FROM habit_reviews WHERE project_key = :project
              AND root_task_id IN (SELECT value FROM json_each(:roots)) AND outcome = 'corrected'
            UNION
            SELECT root_task_id FROM habit_feedback WHERE project_key = :project
              AND root_task_id IN (SELECT value FROM json_each(:roots))
              AND (verdict = 'violated' OR verification = 'failed')
        """, params).fetchall()
        # Older read-only workspaces have no per-check settlements. Never infer them
        # from task text or an old specialist's self-reported success.
        settlements = []
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='acceptance_settlements'").fetchone():
            rows = conn.execute("""
                SELECT root, task_id, organ_id, task_type, corrected, outcome, state_json
                FROM acceptance_settlements
                WHERE project_key = :project AND session_id = :session
                  AND root IN (SELECT value FROM json_each(:roots)) ORDER BY sequence
            """, params)
            for row in rows:
                item = dict(row)
                try:
                    state = json.loads(item.pop("state_json"))
                except (ValueError, TypeError):
                    state = None
                settlements.append({**item, "state": state if isinstance(state, dict) else {}})
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        # Older forms had no round ID. Collapse those fields into one observed round
        # per delivery, retaining separate, explicitly identified subsequent turns.
        rework = {}
        if "report_feedback" in tables:
            columns = {r[1] for r in conn.execute("PRAGMA table_info(report_feedback)")}
            rounds = "COUNT(DISTINCT COALESCE(round_id, ''))" if "round_id" in columns else "1"
            rework = dict(conn.execute(f"""
                SELECT root, {rounds} FROM report_feedback
                WHERE project_key=:project AND session_id=:session
                  AND root IN (SELECT value FROM json_each(:roots))
                  AND action IN ('region', 'period', 'amount')
                GROUP BY root
            """, params))
        if "decision_events" in tables:
            rework.update(dict(conn.execute("""
                SELECT json_extract(payload,'$.root') AS root,count(DISTINCT json_extract(payload,'$.round_id'))
                FROM decision_events WHERE project_key=:project AND session_id=:session AND kind='correction'
                AND root IN (SELECT value FROM json_each(:roots)) GROUP BY root
            """,params)))
        calls = []
        if "model_calls" in tables and roots:
            calls = [dict(r) for r in conn.execute("""
                WITH visible AS (
                    SELECT DISTINCT t.request_id
                    FROM (SELECT request_id, state_json FROM workspace_turns WHERE session_id=:session
                          ORDER BY sequence DESC LIMIT 200) t, json_each(t.state_json, '$.tasks') task
                    WHERE json_valid(t.state_json)
                      AND json_extract(task.value, '$.task_id') IN (SELECT value FROM json_each(:roots))
                )
                SELECT c.goal_id, c.request_id, c.role, c.total, c.rate_version, c.cost_micros
                FROM model_calls c
                JOIN workspace_goals g USING(project_key, session_id, goal_id)
                WHERE c.project_key=:project AND c.session_id=:session AND json_valid(g.state_json)
                  AND json_extract(g.state_json, '$.status') IN ('completed', 'blocked')
                  AND EXISTS (SELECT 1 FROM model_calls r JOIN visible v USING(request_id)
                              WHERE r.project_key=c.project_key AND r.session_id=c.session_id
                                AND r.goal_id=c.goal_id)
            """, params)]
        goals = conn.execute("""
            SELECT json_extract(state_json, '$.status') AS status, COUNT(*) AS n
            FROM workspace_goals WHERE project_key = :project AND session_id = :session
              AND json_valid(state_json) GROUP BY json_extract(state_json, '$.status')
        """, params).fetchall()
    return {
        "assignments": [dict(row) for row in assignments], "corrections": [row[0] for row in corrections],
        "rework": rework, "calls": calls,
        "settlements": settlements, "goals": {row[0]: row[1] for row in goals},
    }
