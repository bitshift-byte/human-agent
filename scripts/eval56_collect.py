"""Read-only, single-snapshot receipts for one approved root in one workspace."""
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
import sqlite3
import time

from human_agent.core.evaluation import fingerprint
from human_agent.core.goals import quote
from human_agent.core.proactive import ReflectionEngine


def _rounds(db, params, tables):
    rounds = set()
    if "report_feedback" in tables:
        columns = {r[1] for r in db.execute("PRAGMA table_info(report_feedback)")}
        key = "round_id" if "round_id" in columns else "NULL"
        for row in db.execute(f"""
            SELECT {key} FROM report_feedback
            WHERE project_key=:project AND session_id=:session AND root=:root
            AND action IN ('region','period','amount')
        """, params):
            rounds.add(fingerprint([params["root"], row[0] or "legacy"]))
    if "decision_events" in tables:
        for item, in db.execute("""
            SELECT payload FROM decision_events
            WHERE project_key=:project AND session_id=:session AND generation=:generation
            AND kind='correction' AND json_extract(payload,'$.root')=:root
        """, params):
            round_id = json.loads(item).get("round_id")
            if not round_id:
                raise ValueError("Correction without a round ID")
            rounds.add(fingerprint([params["root"], round_id]))
    return sorted(rounds)


def _charges(db, params, rates):
    goals = db.execute("""
        SELECT DISTINCT goal_id FROM model_calls WHERE project_key=:project
        AND session_id=:session AND request_id=:request
    """, params).fetchall()
    if len(goals) > 1:
        raise ValueError("Ambiguous goal for one request")
    if not goals:
        return [], None
    params["goal"] = goals[0][0]
    goal = db.execute("""
        SELECT json_extract(state_json,'$.status') FROM workspace_goals
        WHERE project_key=:project AND session_id=:session AND goal_id=:goal
    """, params).fetchone()
    if not goal or goal[0] not in ("completed", "blocked"):
        raise ValueError("Missing or incomplete goal")
    calls = []
    for row in db.execute("""
        SELECT call_id, role, model, input_tokens, output_tokens, cached, total, rate_version, cost_micros
        FROM model_calls WHERE project_key=:project AND session_id=:session AND goal_id=:goal
        ORDER BY started, call_id
    """, params):
        usage = dict(prompt_tokens=row["input_tokens"], completion_tokens=row["output_tokens"],
                     total_tokens=row["total"], cached_tokens=row["cached"])
        cost = row["cost_micros"]
        if (row["rate_version"] is not None or cost is not None) and (
                not row["total"] or quote(row["model"], usage, rates) != (row["rate_version"], cost)):
            raise ValueError("Ledger and frozen prices disagree")
        calls.append(dict(call=fingerprint(row["call_id"]), total=row["total"], cost=cost,
                          decision=row["role"] == "decision", usage=fingerprint([dict(row), usage])))
    return calls, fingerprint([params["project"], params["session"], params["generation"], params["goal"]])


def _feedback(db, params, row, days):
    # Legacy sessions and turns only record UTC timestamps to the second. At
    # the boundary a prior session with the same name is indistinguishable.
    try:
        created = datetime.fromisoformat(row["session_created"])
        started = datetime.fromisoformat(json.loads(row["state_json"])["created_at"])
    except (KeyError, TypeError, ValueError):
        return {}
    if not created.tzinfo or not started.tzinfo:
        return {}
    lower = max(int(created.timestamp()), int(started.timestamp())) + 1
    now, end = time.time(), started.timestamp() + days * 86400
    columns = {r[1] for r in db.execute("PRAGMA table_info(observation_journal)")}
    if "recorded_at" not in columns:
        return {}
    generation = "AND generation=:generation" if "generation" in columns else ""
    voted = "feedback_at" if "feedback_at" in columns else "NULL"
    feedback = {}
    for vote, verdict, recorded, at, kind, source_id in db.execute(f"""
        SELECT observation_id, feedback, recorded_at, {voted}, source_kind, source_id
        FROM observation_journal WHERE session_id=:session AND notice_delivered=1
        AND recorded_at>=:lower AND recorded_at<:end AND recorded_at<=:now {generation}
    """, dict(params, lower=lower, end=end, now=now)):
        if kind == "reflection" and not ReflectionEngine.in_scope(source_id, params["project"], params["session"]):
            continue
        # In old databases there is no feedback timestamp. The snapshot can
        # only prove timely feedback while the observation window is open.
        timely = (recorded <= at <= now and at < end) if type(at) in (int, float) else (
            "feedback_at" not in columns and now < end)
        valid = timely and verdict in ("helpful", "dismissed", "mute_source")
        feedback[fingerprint(vote)] = verdict if valid else None
    return feedback


def _original(db, params, audit):
    # The current settlement can contain an earlier root's failed checks.
    # Use only that root's own artifact receipt for the original draft.
    if key := audit.get("step_key"):
        prior = db.execute("""
            SELECT state_json FROM acceptance_settlements WHERE project_key=:project
            AND session_id=:session AND root<>:root AND json_extract(state_json,'$.step_key')=:step
            ORDER BY sequence LIMIT 1
        """, dict(params, step=key)).fetchone()
        if prior:
            audit = json.loads(prior[0])
    if audit.get("attempts", 1) > 1:
        return None
    if before := audit.get("patch", {}).get("before"):
        return before
    if audit.get("repair_count") == 0 and not audit.get("first_failed"):
        return audit.get("artifact_digest")
    return None


def collect(database, workspace, session, root, rates, *, source, material, first=None, final=None, observation_days=7):
    """Source, material and optional separately archived draft digests come from the operator."""
    if type(observation_days) is not int or observation_days < 1:
        raise ValueError("A positive observation window is required")
    project = hashlib.sha256(os.fsencode(workspace.resolve())).hexdigest()
    params = dict(project=project, session=session, root=root)
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        rows = db.execute("""
            SELECT t.request_id, t.incomplete, t.state_json, task.value, s.generation, s.created_at AS session_created
            FROM workspace_turns t JOIN workspace_sessions s USING(session_id),
                 json_each(t.state_json,'$.tasks') task
            WHERE t.session_id=:session AND json_extract(task.value,'$.task_id')=:root
        """, params).fetchall()
        if len(rows) != 1 or rows[0]["incomplete"]:
            raise ValueError("Missing, duplicate or incomplete root")
        row = rows[0]
        params.update(generation=row["generation"], request=row["request_id"])
        task = json.loads(row["value"])
        if not row["generation"] or task["status"] not in ("completed", "failed"):
            raise ValueError("Missing session generation or unfinished task")
        settlement = db.execute("""
            SELECT state_json, corrected, outcome FROM acceptance_settlements
            WHERE project_key=:project AND session_id=:session AND root=:root
        """, params).fetchone() if "acceptance_settlements" in tables else None
        audit = json.loads(settlement["state_json"]) if settlement else {}
        if settlement and (audit.get("root") != root or audit.get("outcome") != settlement["outcome"]
                           or audit.get("superseded")):
            raise ValueError("Mismatched or superseded settlement")
        calls, goal = _charges(db, params, rates) if "model_calls" in tables else ([], None)
        if not settlement and not goal:
            raise ValueError("No project-bound receipt for this task")
        rounds = _rounds(db, params, tables)
        feedback = _feedback(db, params, row, observation_days) if "observation_journal" in tables else {}
        actual_first = _original(db, params, audit)
    tracked = audit.get("rework_tracked") is True and audit.get("outcome") == "passed"
    if not rounds and (not tracked or settlement["corrected"]):
        rounds = None
    duration = [item.get("duration_ms") for item in task.get("followup_timeline", [])]
    actual_final = audit.get("artifact_digest")
    if ((first and actual_first and actual_first != first) or (final and actual_final and actual_final != final)):
        raise ValueError("Archived and recorded artifact digests disagree")
    return dict(source=source, material=material, prices_sha256=fingerprint(rates), workspace=project,
                root=fingerprint([project, session, params["generation"], root]), goal=goal,
                state_sha256=fingerprint([row["state_json"], dict(settlement) if settlement else None, calls]),
                raw_first=actual_first or first, raw_final=actual_final or final,
                duration_ms=[v if type(v) is int and v > 0 else None for v in duration] or None,
                decision_tokens=[c["total"] for c in calls if c["decision"]] or None,
                call_costs_micros=[c["cost"] for c in calls] or None,
                call_ids=[c["call"] for c in calls], correction_turns=rounds, feedback=feedback,
                observation_days=observation_days,
                repairs=audit.get("repair_count"), eligible_before_repair=audit.get("correction_eligible"))
