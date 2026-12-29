"""Atomic, scope-bound journaling for previews and accepted goal runs."""

from contextlib import contextmanager
import json


class DecisionStorage:
    _decision_key = None

    @contextmanager
    def decision_scope(self, project, session, generation):
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if not generation or self.session_generation(session) != generation:
                raise ValueError("对话已变更，请刷新。")
            self._decision_key = (project, session, generation)
            try:
                yield
            finally:
                self._decision_key = None

    def decision_events(self, kind):
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT payload FROM decision_events WHERE project_key=? AND session_id=?
                AND generation=? AND kind=? ORDER BY sequence
            """,
                (*self._decision_key, kind),
            )
            return [json.loads(row[0]) for row in rows]

    def decision_event(self, kind, key):
        with self._lock:
            r = self._conn.execute(
                """SELECT payload FROM decision_events
               WHERE project_key=? AND session_id=? AND generation=? AND kind=? AND event_key=?""",
                (*self._decision_key, kind, key),
            ).fetchone()
            return json.loads(r[0]) if r else None

    def put_decision(self, kind, key, payload):
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO decision_events(project_key,session_id,generation,kind,event_key,payload)
                VALUES(?,?,?,?,?,?) ON CONFLICT(project_key,session_id,generation,kind,event_key)
                DO UPDATE SET payload=excluded.payload
            """,
                (*self._decision_key, kind, key, json.dumps(payload, ensure_ascii=False, allow_nan=False)),
            )
            if kind in {"fact", "preview", "trial", "inquiry", "panel", "method", "method_trial", "lesson", "simulation", "learning_grant"}:
                self._conn.execute(
                    """DELETE FROM decision_dependencies WHERE project_key=? AND session_id=?
                       AND generation=? AND kind=? AND event_key=?""", (*self._decision_key, kind, key))
                parents = set(payload.get("fact_ids", [])) | set(payload.get("parents", []))
                if payload.get("grant_id"):
                    parents.add(payload["grant_id"])
                self._conn.executemany(
                    "INSERT INTO decision_dependencies VALUES (?,?,?,?,?,?)",
                    [(*self._decision_key, source, kind, key) for source in parents])

    def decision_dependents(self, subject):
        """Bound recursive traversal to one live session. UNION also bounds cycles."""
        with self._lock:
            return [tuple(r) for r in self._conn.execute(
                """WITH RECURSIVE related(kind, event_key) AS (
                    SELECT kind,event_key FROM decision_dependencies
                     WHERE project_key=? AND session_id=? AND generation=? AND source=?
                    UNION
                    -- Keep the small frontier outermost so the source column participates in each lookup.
                    SELECT d.kind,d.event_key FROM related r CROSS JOIN decision_dependencies d ON d.source=r.event_key
                     WHERE d.project_key=? AND d.session_id=? AND d.generation=?
                ) SELECT kind, event_key FROM related""",
                (*self._decision_key, subject, *self._decision_key))]

    def forget_decision(self, kind, key):
        with self._lock:
            self._conn.execute(
                """DELETE FROM decision_events WHERE project_key=? AND session_id=?
                AND generation=? AND kind=? AND event_key=?""",
                (*self._decision_key, kind, key),
            )

    def practice_evidence(self):
        with self._lock:
            project, session, _ = self._decision_key
            rows = self._conn.execute(
                """
                SELECT root, corrected, state_json FROM acceptance_settlements
                WHERE project_key=? AND session_id=? AND json_extract(state_json,'$.learning_version')=6
                AND coalesce(json_extract(state_json,'$.superseded'),0)=0 ORDER BY sequence DESC LIMIT 256
            """,
                (project, session),
            )
            return [dict(root=r[0], corrected=bool(r[1]), report=json.loads(r[2])) for r in rows]

    def training_sessions(self, project):
        with self._lock:
            return [
                tuple(row)
                for row in self._conn.execute(
                    """
                SELECT session_id,generation FROM decision_events WHERE project_key=? AND kind='settings'
                AND json_extract(payload,'$.training')=1 AND json_extract(payload,'$.enabled')=1
            """,
                    (project,),
                )
            ]

    def unfinished_decisions(self, project):
        with self._lock:
            rows = self._conn.execute(
                """SELECT DISTINCT d.session_id,d.generation FROM decision_events d JOIN workspace_sessions s
                   ON s.session_id=d.session_id AND s.generation=d.generation WHERE d.project_key=?
                   AND d.kind IN ('panel','trial','skill') AND json_extract(d.payload,'$.status')
                   IN ('running','queued','stopping','cleanup_pending','active','previewed')""", (project,))
            return [tuple(row) for row in rows]

    def settle_decision(self, goal):
        if goal.inflight:
            return
        for step in goal.steps:
            if not step.request_id:
                continue
            if step.status == "done" and step.audit.get("outcome") == "passed":
                status = "passed"
            elif step.status == "blocked" and not any(
                t in step.evidence for t in ("中断", "无法确认", "拒绝")
            ):
                status = "blocked"
            else:
                status = "unobserved"
            # Keep predictions immutable. Only an independent readback supplies a verified version.
            self._conn.execute(
                """
                UPDATE decision_events SET payload=json_set(payload,
                  '$.status',CASE WHEN json_extract(payload,'$.invalidated')=1 THEN 'unobserved' ELSE ? END,
                  '$.completed_revision',?, '$.observed_at',unixepoch(),
                  '$.elapsed_seconds',max(0,unixepoch()-json_extract(payload,'$.submitted_at')),
                  '$.observed_root',?, '$.observed_version',?, '$.rework',?, '$.timeout',?, '$.first_pass',?)
                WHERE project_key=? AND session_id=? AND kind='preview'
                AND generation=(SELECT generation FROM workspace_sessions WHERE session_id=?)
                AND json_extract(payload,'$.run_id')=? AND json_extract(payload,'$.status')='submitted'
            """,
                (
                    status,
                    goal.revision,
                    step.audit.get("root"),
                    step.audit.get("artifact_digest") if status == "passed" else None,
                    (int(bool(step.audit["repair_count"])) if "repair_count" in step.audit else None),
                    (int("超时" in step.evidence) if status != "unobserved" else None),
                    (int(status == "passed" and not step.audit["first_failed"]
                         and not step.audit.get("repair_count"))
                     if status in ("passed", "blocked") and type(step.audit.get("first_failed")) is bool
                     and step.audit.get("outcome") in ("passed", "failed") else None),
                    goal.project_key,
                    goal.session_id,
                    goal.session_id,
                    step.request_id,
                ),
            )

    def withdraw_observation(self, project, root):
        # Cover both the committed learning record and a pending outbox retry.
        self._conn.execute(
            """UPDATE decision_events SET payload=json_set(payload,
                       '$.withdrawn',json('true'),'$.eligible',json('false'),
                       '$.exclusions',json_array('withdrawn'))
               WHERE project_key=? AND event_key=? AND kind IN ('delivery_root','delivery_fact')""",
            (project, root),
        )
        self._conn.execute(
            """UPDATE decision_events SET payload=json_set(payload,
                        '$.status','unobserved','$.withdrawn_at',unixepoch())
                      WHERE project_key=? AND kind='preview'
                      AND json_extract(payload,'$.observed_root')=?
                      AND json_extract(payload,'$.status')='passed'""",
            (project, root),
        )

    def deliveries(self):
        with self._lock:
            project, session, _ = self._decision_key
            return [
                dict(r)
                for r in self._conn.execute(
                    """
                SELECT root,corrected,json_extract(state_json,'$.checklist') AS checklist,
                json_extract(state_json,'$.artifact') AS artifact
                FROM acceptance_settlements WHERE project_key=? AND session_id=?
                AND outcome='passed' AND checklist IN ('文档引文','代码回归')
                AND coalesce(json_extract(state_json,'$.superseded'),0)=0 ORDER BY sequence DESC LIMIT 50
            """,
                    (project, session),
                )
            ]

    def correct_delivery(self, root, category):
        with self._lock:
            if not any(row["root"] == root and row["checklist"] == category for row in self.deliveries()):
                return False
            project, session, _ = self._decision_key
            self.withdraw_observation(project, root)
            self._conn.execute(
                "UPDATE acceptance_settlements SET corrected=1 WHERE project_key=? AND session_id=? AND root=?",
                (project, session, root),
            )
            self._conn.execute(
                """UPDATE organ_routing_receipts SET corrected_at=datetime('now')
                WHERE project_key=? AND root_task_id=? AND corrected_at IS NULL""",
                (project, root),
            )
            return True

    def delivery_sessions(self, project):
        with self._lock:
            return [tuple(r) for r in self._conn.execute(
                """SELECT DISTINCT session_id,generation FROM decision_events
                WHERE project_key=? AND kind IN ('delivery_pending','delivery_outbox')""",(project,))]

    def publish_bundle(self, task, manifest):
        """Called within decision_scope. Claim every immutable index or none."""
        if not self._decision_key or not self._conn.in_transaction:
            raise ValueError("需要有效的发布事务。")
        if self._conn.execute("SELECT 1 FROM workspace_artifacts WHERE task_id=?", (task,)).fetchone():
            raise ValueError("文件编号已被占用。")
        self._conn.executemany("INSERT INTO workspace_artifacts(task_id,file_index,path,revision) VALUES(?,?,?,?)",
                               [(task,i,item["path"],"sha256:"+item["digest"]) for i,item in enumerate(manifest)])

    def verified_habit_pairs(self, roots):
        """Join applied rules to live, digest-bound file evidence inside decision_scope."""
        project, session, generation = self._decision_key
        rows = self._conn.execute("""
            SELECT d.event_key, h.habit_id
              FROM decision_events AS d
              JOIN habit_feedback AS h
                ON h.project_key=d.project_key AND h.root_task_id=d.event_key
              JOIN neurons AS n ON n.neuron_id=h.habit_id AND n.retired_at IS NULL
                AND n.neuron_type='habit' AND n.core_summary=h.rule_summary
              LEFT JOIN habit_reviews AS r USING(project_key, root_task_id, habit_id)
             WHERE d.project_key=? AND d.session_id=? AND d.generation=? AND d.kind='delivery_root'
               AND d.event_key IN (SELECT value FROM json_each(?))
               AND h.task_id=json_extract(d.payload,'$.attempt')
               AND h.verdict='met' AND h.verification!='failed'
               AND r.outcome IS NOT 'corrected'
               AND h.artifact_digest=json_extract(d.payload,'$.audit.manifest[0].digest')
               AND json_array_length(d.payload,'$.audit.manifest')=1
        """, (project, session, generation, json.dumps(list(roots))))
        return {(r[0], r[1]) for r in rows}
