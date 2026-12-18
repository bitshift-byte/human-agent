"""Project-scoped habit receipts. All writers run in the graph's IMMEDIATE transaction."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection

from human_agent.contracts import HabitExperience, HabitFeedback


def ensure_schema(conn: sqlite3.Connection) -> None:
    # SQLite cannot extend the original primary key in place. Preserve unscoped
    # receipts as replay guards without assigning their evidence to any project.
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(habit_feedback)")}
    legacy = columns and "project_key" not in columns
    if legacy:
        conn.execute("ALTER TABLE habit_feedback RENAME TO habit_feedback_legacy")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS habit_feedback (
            project_key TEXT NOT NULL,
            root_task_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            habit_id TEXT NOT NULL,
            rule_summary TEXT NOT NULL,
            verdict TEXT NOT NULL CHECK (verdict IN ('met','violated','unknown','not_applicable')),
            evidence_kind TEXT NOT NULL,
            artifact_digest TEXT NOT NULL,
            verification TEXT NOT NULL CHECK (verification IN ('passed','failed','unknown')),
            created_at TEXT NOT NULL,
            PRIMARY KEY (project_key, root_task_id, habit_id)
        )
    """)
    if legacy:
        conn.execute("""
            INSERT INTO habit_feedback
            SELECT '', root_task_id, task_id, habit_id, '', verdict, evidence_kind, artifact_digest, 'unknown', created_at
            FROM habit_feedback_legacy
        """)
        conn.execute("DROP TABLE habit_feedback_legacy")
    conn.execute("CREATE INDEX IF NOT EXISTS ix_habit_project ON habit_feedback(project_key, habit_id)")


def insert_feedback(conn: sqlite3.Connection, item: HabitFeedback, summary: str) -> bool:
    inserted = conn.execute("""
        INSERT INTO habit_feedback (
            project_key, root_task_id, task_id, habit_id, rule_summary, verdict, evidence_kind,
            artifact_digest, verification, created_at
        )
        SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        WHERE NOT EXISTS (
            SELECT 1 FROM habit_feedback WHERE project_key = '' AND root_task_id = ? AND habit_id = ?
        )
        ON CONFLICT(project_key, root_task_id, habit_id) DO NOTHING
    """, (item.project_key, item.root_task_id, item.task_id, item.habit_id, summary, item.verdict,
          item.evidence_kind, item.artifact_digest, item.verification, item.created_at,
          item.root_task_id, item.habit_id))
    return inserted.rowcount == 1


def insert_review(
    conn: sqlite3.Connection, project_key: str, root_task_id: str, habit_id: str, outcome: str, reviewed_at: str,
) -> bool:
    reviewed = conn.execute("""
        INSERT INTO habit_reviews (project_key, root_task_id, habit_id, outcome, reviewed_at)
        SELECT f.project_key, f.root_task_id, f.habit_id, ?, ?
        FROM habit_feedback AS f JOIN neurons AS n ON n.neuron_id = f.habit_id
        WHERE f.project_key = ? AND f.root_task_id = ? AND f.habit_id = ?
          AND n.neuron_type = 'habit' AND n.retired_at IS NULL AND n.core_summary = f.rule_summary
          AND f.verdict != 'not_applicable' AND f.verification != 'failed'
        ON CONFLICT(project_key, root_task_id, habit_id) DO NOTHING
    """, (outcome, reviewed_at, project_key, root_task_id, habit_id))
    return reviewed.rowcount == 1


def summaries(
    conn: sqlite3.Connection, project_key: str, habit_ids: Collection[str] | None, root_task_id: str | None,
) -> list[HabitExperience]:
    # A root filter selects the displayed receipt, never the population counted
    # for the rule. Limit the hot recall path to the activated IDs in the index.
    if root_task_id is not None:
        habit_ids = [row[0] for row in conn.execute(
            "SELECT habit_id FROM habit_feedback WHERE project_key = ? AND root_task_id = ?",
            (project_key, root_task_id),
        ) if habit_ids is None or row[0] in habit_ids]
    if habit_ids is not None and not habit_ids:
        return []
    subset = "AND f.habit_id IN (SELECT value FROM json_each(:ids))" if habit_ids is not None else ""
    rows = conn.execute(f"""
        WITH totals AS (
            SELECT f.habit_id,
                   MAX(CASE WHEN :root IS NULL OR f.root_task_id = :root THEN f.rowid END) AS selected,
                   SUM(f.verdict = 'met') AS met, SUM(f.verdict = 'violated') AS violated,
                   SUM(r.outcome IS 'accepted') AS accepted, SUM(r.outcome IS 'corrected') AS corrected,
                   SUM(f.verification = 'passed') AS passed, SUM(f.verification = 'failed') AS failed,
                   SUM(f.verdict = 'met' AND f.verification = 'passed' AND r.outcome IS NULL) AS verified_met
            FROM habit_feedback AS f
            JOIN neurons AS n ON n.neuron_id = f.habit_id
            LEFT JOIN habit_reviews AS r USING (project_key, root_task_id, habit_id)
            WHERE f.project_key = :project {subset}
              AND n.neuron_type = 'habit' AND n.retired_at IS NULL AND n.core_summary = f.rule_summary
            GROUP BY f.habit_id
        )
        SELECT f.habit_id, n.title, f.rule_summary AS summary, n.habit_origin AS origin,
               t.met, t.violated, t.accepted, t.corrected, t.passed, t.failed, t.verified_met,
               f.root_task_id AS last_root_task_id, f.task_id AS last_task_id, f.verdict AS last_verdict,
               COALESCE(r.outcome, '') AS last_outcome, f.verification, f.evidence_kind, f.artifact_digest,
               COALESCE(r.reviewed_at, f.created_at) AS updated_at
        FROM totals AS t JOIN habit_feedback AS f ON f.rowid = t.selected
        JOIN neurons AS n ON n.neuron_id = f.habit_id
        LEFT JOIN habit_reviews AS r ON (r.project_key, r.root_task_id, r.habit_id) =
                                        (f.project_key, f.root_task_id, f.habit_id)
        ORDER BY updated_at DESC, f.habit_id
    """, {"project": project_key, "ids": json.dumps(list(habit_ids or ())), "root": root_task_id})
    return [HabitExperience(**row) for row in rows]


def experienced_ids(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("""
        SELECT DISTINCT f.habit_id FROM habit_feedback AS f
        JOIN neurons AS n ON n.neuron_id = f.habit_id AND n.core_summary = f.rule_summary
        LEFT JOIN habit_reviews AS r USING (project_key, root_task_id, habit_id)
        WHERE n.retired_at IS NULL AND n.habit_origin = 'inferred' AND f.project_key != ''
          AND (r.outcome IS NOT NULL OR (f.verdict = 'met' AND f.verification = 'passed'))
    """)}
