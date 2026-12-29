"""Reserve UI operations before side effects. Do not replay work of uncertain outcome."""

import hashlib
import json

_OP_KEY_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
)


def _is_valid_operation_key(value: object) -> bool:
    return (
        isinstance(value, str)
        and 12 <= len(value) <= 80
        and all(ch in _OP_KEY_CHARS for ch in value)
    )


class Operations:
    def _operation(self, project, session, data):
        key = data.get("operation")
        if not _is_valid_operation_key(key):
            raise ValueError("请检查操作标识。")
        fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        args = (project, session, key)
        if self._conn.execute(
            """INSERT INTO operation_receipts VALUES(?,?,?,?,NULL)
                ON CONFLICT DO NOTHING""",
            (*args, fingerprint),
        ).rowcount:
            return None
        saved = self._conn.execute(
            """SELECT fingerprint,result FROM operation_receipts
            WHERE project_key=? AND session_id=? AND operation=?""",
            args,
        ).fetchone()
        if saved[0] != fingerprint:
            raise ValueError("相同操作编号对应了不同内容。")
        if not saved[1]:
            raise ValueError("此操作执行中或已中断，请刷新核对。")
        return json.loads(saved[1])

    def claim_goal_change(self, project, session, data):
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if not data.get("generation") or self.session_generation(session) != data["generation"]:
                raise ValueError("对话已变化，请刷新。")
            return self._operation(project, session, data)

    def _record_operation(self, project, session, operation, receipt):
        self._conn.execute(
            """UPDATE operation_receipts SET result=? WHERE project_key=? AND session_id=?
            AND operation=? AND result IS NULL""",
            (json.dumps(receipt), project, session, operation),
        )

    def record_goal_change(self, project, session, operation, receipt):
        with self._lock, self._conn:
            self._record_operation(project, session, operation, receipt)

    def settled_publication(self, goal):
        with self._lock:
            row = self._conn.execute(
                """
                SELECT s.state_json FROM acceptance_intents i
                JOIN acceptance_settlements s USING(project_key,session_id,root)
                WHERE i.project_key=? AND i.session_id=? AND i.goal_id=? AND i.request_id=?
                    AND i.step_key=? AND i.digest<>'' AND json_extract(s.state_json,'$.artifact_digest')=i.digest
                    AND s.outcome='passed' AND s.corrected=0 AND json_extract(s.state_json,'$.published')=1
            """,
                (goal.project_key, goal.session_id, goal.goal_id, goal.inflight, goal.current.step_key),
            ).fetchone()
            return json.loads(row[0]) if row else None
