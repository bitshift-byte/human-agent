"""Atomic grant redemption and version checks in the local workspace database."""

from hashlib import sha256
import json
import secrets
import time
from uuid import uuid4


class MethodBindings:
    def _method_samples(self, project, session):
        return dict(
            self._conn.execute(
                """
            SELECT json_extract(s.state_json,'$.metric'), count(DISTINCT s.root)
            FROM acceptance_settlements s WHERE project_key=? AND session_id=?
              AND outcome='passed' AND corrected=0
              AND coalesce(json_extract(state_json,'$.superseded'),0)=0
              AND json_extract(state_json,'$.phase')=5
              AND json_extract(state_json,'$.artifact_digest') IS NOT NULL
              AND EXISTS (SELECT 1 FROM json_each(s.state_json,'$.checks') c
                WHERE json_extract(c.value,'$.key')='mom' AND json_extract(c.value,'$.status')='passed')
            GROUP BY json_extract(s.state_json,'$.metric')
            UNION ALL
            SELECT json_extract(s.state_json,'$.checklist'), count(DISTINCT s.root)
            FROM acceptance_settlements s WHERE project_key=? AND session_id=?
              AND outcome='passed' AND corrected=0 AND coalesce(json_extract(state_json,'$.superseded'),0)=0
              AND json_extract(s.state_json,'$.checklist') IN ('文档引文','代码回归')
              AND EXISTS (SELECT 1 FROM json_each(s.state_json,'$.checks') c WHERE
                   json_extract(c.value,'$.key')=CASE json_extract(s.state_json,'$.checklist')
                     WHEN '文档引文' THEN 'citation' ELSE 'regression' END
                   AND json_extract(c.value,'$.status')='passed')
            GROUP BY json_extract(s.state_json,'$.checklist')
        """,
                (project, session, project, session),
            )
        )

    def _binding(self, project, key, digest):
        row = self._conn.execute(
            "SELECT * FROM method_bindings WHERE project_key=? AND id=?", (project, key)
        ).fetchone()
        if not row:
            return None
        item = dict(row)
        item["columns"] = json.loads(item.pop("mapping"))
        if digest(item["origin"], item["metric"], item["columns"]) != item["version"]:
            item["state"] = "disabled"
        if item["state"] in ("approved", "pending"):
            if item["origin"]:
                origin = self._conn.execute(
                    """SELECT id FROM method_bindings
                    WHERE project_key=? AND id=? AND origin=''""",
                    (project, item["origin"]),
                ).fetchone()
                source = self._binding(project, origin[0], digest) if origin else None
                if not source or source["state"] != "approved":
                    item["state"] = "disabled"
            elif self._method_samples(project, item["session_id"]).get(item["metric"], 0) < 3:
                item["state"] = "disabled"
        return item

    def method_request(self, project, session, action, fields, digest):
        with self._lock, self._conn:
            if action:
                self._conn.execute("BEGIN IMMEDIATE")
            generation = self.session_generation(session)
            if not generation or (action and generation != fields["generation"]):
                raise ValueError("对话已变更。")
            result = {}
            if action:
                op = fields["operation"]
                old = self._operation(project, session, dict(**fields, action=action)) if op else None
                if old is None:
                    result = self._change_binding(project, session, action, fields, digest)
                    if op:
                        # A one-use secret is only displayed once. Never store it in a replay receipt.
                        self._record_operation(project, session, op, {"issued": bool(result.get("code"))})
                else:
                    result = old
            keys = self._conn.execute(
                """SELECT id FROM method_bindings WHERE project_key=? AND session_id=?
                                    ORDER BY rowid DESC""",
                (project, session),
            ).fetchall()
            items = []
            for (key,) in keys:
                item = self._binding(project, key, digest)
                items.append({k: item[k] for k in ("id", "version", "metric", "columns", "origin", "state")})
            return dict(
                **result, items=items, samples=self._method_samples(project, session), generation=generation
            )

    def _change_binding(self, project, session, action, f, digest):
        if action in ("method_redeem", "method_map"):
            columns = f.get("columns")
            keys = set() if f.get("metric") in ("文档引文", "代码回归") else {"entity", "period", "amount", "unit"}
            if (not isinstance(columns, dict) or set(columns) != keys
                    or not all(isinstance(name, str) and name.strip() for name in columns.values())):
                raise ValueError("旧版本字段映射无效。")
        code_hash = sha256(f["code"].encode()).hexdigest()
        key = f["id"]
        if action == "method_redeem":
            row = self._conn.execute(
                "SELECT method_id FROM method_grants WHERE signature=? AND expires>?", (code_hash, time.time())
            ).fetchone()
            if not row:
                raise ValueError("授权码无效、已使用或已过期。")
            key = row[0]
        source = self._binding(project, key, digest)
        if action not in ("method_source", "method_redeem") and (
            not source or source["session_id"] != session or source["version"] != f["version"]
        ):
            raise ValueError("确认前请刷新方法版本。")
        if action in ("method_approve", "method_revoke"):
            if action == "method_approve" and source["state"] != "pending":
                raise ValueError("该版本无法启用，请重新复验。")
            if action == "method_approve":
                self._conn.execute(
                    """UPDATE method_bindings SET state='revoked' WHERE project_key=?
                    AND session_id=? AND metric=? AND origin<>'' AND state='approved'""",
                    (project, session, source["metric"]),
                )
            self._conn.execute(
                "UPDATE method_bindings SET state=? WHERE id=?",
                ("approved" if action == "method_approve" else "revoked", key),
            )
            return {}
        if action == "method_source":
            if self._method_samples(project, session).get(f["metric"], 0) < 3:
                raise ValueError("需要三个独立通过的对应任务。")
            self._conn.execute(
                """UPDATE method_bindings SET state='revoked'
                WHERE project_key=? AND session_id=? AND metric=? AND origin=''""",
                (project, session, f["metric"]),
            )
            key = ""
        elif not source or source["origin"] or source["state"] != "approved":
            raise ValueError("源方法不可用或已变更。")
        elif action == "method_issue":
            code = secrets.token_urlsafe(24)
            self._conn.execute(
                "INSERT INTO method_grants VALUES(?,?,?,?)",
                (sha256(code.encode()).hexdigest(), key, session, time.time() + 900),
            )
            return dict(code=code)
        elif action in ("method_map", "method_redeem"):
            if {source["metric"],f["metric"]} & {"文档引文","代码回归"}:
                if action!="method_redeem" or source["metric"]!=f["metric"]:
                    raise ValueError("只允许在另一对话复用同类检查顺序。")
            elif source["metric"] == f["metric"]:
                raise ValueError("请选择另一类月报。")
            if action == "method_redeem":
                if source["session_id"] == session:
                    raise ValueError("请在另一个对话使用授权码。")
                self._conn.execute("DELETE FROM method_grants WHERE signature=?", (code_hash,))
        else:
            raise ValueError("不支持的方法操作。")
        self._conn.execute(
            "INSERT INTO method_bindings VALUES(?,?,?,?,?,?,?,?)",
            (
                uuid4().hex,
                project,
                session,
                key,
                f["metric"],
                digest(key, f["metric"], f["columns"]),
                json.dumps(f["columns"]),
                "pending" if key else "approved",
            ),
        )
        return {}

    def _record_method_result(self, project, session, report):
        method = report.get("method") or {}
        if not method.get("loaded") or method.get("grade") != "failed":
            return
        key = method["selected"]
        rows = self._conn.execute(
            """
            SELECT json_extract(state_json,'$.method.grade') grade FROM acceptance_settlements
            WHERE project_key=? AND session_id=? AND json_extract(state_json,'$.method.selected')=?
              AND coalesce(json_extract(state_json,'$.superseded'),0)=0
              AND grade IN ('failed','passed') ORDER BY sequence DESC LIMIT 2
        """,
            (project, session, key),
        )
        if [r[0] for r in rows] == ["failed", "failed"]:
            self._conn.execute(
                """UPDATE method_bindings SET state='disabled' WHERE project_key=?
                AND session_id=? AND id=? AND origin<>''""",
                (project, session, key),
            )
