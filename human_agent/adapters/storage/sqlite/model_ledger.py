"""SQLite model reservations. A crashed or unmetered call retains its entire hold."""

import time


class ModelLedger:
    def model_usage(self, project, session, goal):
        with self._lock:
            row = self._conn.execute(
                """
                SELECT count(*) calls,coalesce(sum(total),0) tokens,
                  coalesce(sum(CASE WHEN total IS NULL THEN reserved ELSE 0 END),0) held,
                  count(*)-count(total) unknown,coalesce(sum(elapsed_ms),0) elapsed_ms,
                  CASE WHEN count(*)=0 THEN 0 WHEN count(DISTINCT rate_version)=1
                    AND count(*)=count(coalesce(cost_micros, CASE WHEN total IS NULL THEN reserved_micros END))
                    THEN sum(coalesce(cost_micros,reserved_micros)) END committed_micros,
                  CASE WHEN count(*)=count(cost_micros) AND count(DISTINCT rate_version)=1
                    THEN sum(cost_micros) END cost_micros
                FROM model_calls WHERE project_key=? AND session_id=? AND goal_id=?
            """,
                (project, session, goal),
            ).fetchone()
            # The goal's seconds cap covers both model calls and approved local trials.
            trials = self._conn.execute(
                """SELECT coalesce(sum(json_extract(payload,'$.elapsed_seconds')+
                            json_extract(payload,'$.reserved_seconds')),0)
                   FROM decision_events WHERE project_key=? AND session_id=? AND kind='trial'
                   AND generation=(SELECT generation FROM workspace_sessions WHERE session_id=?)
                   AND json_extract(payload,'$.goal_id')=?""",
                (project, session, session, goal)).fetchone()[0]
            result = dict(row)
            if trials:
                result["trial_ms"] = trials * 1000
                result["elapsed_ms"] += result["trial_ms"]
            return result

    def reserve_model(self, project, session, generation, goal, request, call_id, role, model, reserve, budget):
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if not generation or self.session_generation(session) != generation:
                return False
            used = self.model_usage(project, session, goal)
            if "cents" in budget:
                cap=budget["cents"]*10000
                reserved=budget.get("reserved_micros")
                if type(reserved) is not int or reserved<0 or not budget.get("rate_version"):
                    return False
                spent, unknown = self._conn.execute("""
                    SELECT coalesce(sum(coalesce(cost_micros,reserved_micros)),0),
                           count(*)-count(CASE WHEN rate_version=? AND
                                (cost_micros IS NOT NULL OR (total IS NULL AND reserved_micros IS NOT NULL)) THEN 1 END)
                    FROM model_calls WHERE project_key=? AND session_id=? AND goal_id=?
                """,(budget["rate_version"],project,session,goal)).fetchone()
                if unknown or spent+reserved>cap:
                    return False
            if (
                ("calls" in budget and used["calls"] >= budget["calls"])
                or (
                    "tokens" in budget
                    and (
                        reserve <= 0
                        or (
                            used["unknown"]
                            and self._conn.execute(
                                """SELECT 1 FROM model_calls WHERE project_key=? AND session_id=? AND goal_id=? AND total IS NULL AND reserved=0 LIMIT 1""",
                                (project, session, goal),
                            ).fetchone()
                        )
                        or used["tokens"] + used["held"] + reserve > budget["tokens"]
                    )
                )
                or (
                    "seconds" in budget
                    and (
                        used["elapsed_ms"] >= 1000 * budget["seconds"]
                        or self._conn.execute(
                            """SELECT 1 FROM model_calls WHERE project_key=? AND session_id=?
                            AND goal_id=? AND elapsed_ms IS NULL LIMIT 1""",
                            (project, session, goal),
                        ).fetchone()
                    )
                )
            ):
                return False
            return (
                self._conn.execute(
                    """
                INSERT INTO model_calls(call_id,project_key,session_id,goal_id,request_id,role,model,reserved,started,reserved_micros,rate_version)
                VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING
            """,
                    (call_id, project, session, goal, request, role, model, reserve, time.time(),budget.get("reserved_micros"),budget.get("rate_version")),
                ).rowcount
                == 1
            )

    def settle_model(self, call_id, usage, elapsed, price):
        total = usage.get("total_tokens")
        parts = [usage.get(k) for k in ("prompt_tokens", "completion_tokens")]
        if (
            type(total) is not int
            or total <= 0
            or any(type(n) is not int or n < 0 for n in parts)
            or sum(parts) != total
        ):
            usage = {}
            total = None
            price = None
        rate, cost = price or (None, None)
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE model_calls SET total=?,input_tokens=?,output_tokens=?,cached=?,
                    elapsed_ms=?,rate_version=coalesce(?,rate_version),cost_micros=? WHERE call_id=? AND total IS NULL
            """,
                (
                    total,
                    usage.get("prompt_tokens"),
                    usage.get("completion_tokens"),
                    usage.get("cached_tokens"),
                    elapsed,
                    rate,
                    cost,
                    call_id,
                ),
            )
