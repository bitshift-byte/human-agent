"""Only server-verified task facts may back a scoped rule. No free text is stored."""

from hashlib import sha256
import json
from uuid import uuid4

from human_agent.contracts import utc_now_iso

_TOKEN_ID_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
)


def _is_valid_token_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and 12 <= len(value) <= 80
        and all(ch in _TOKEN_ID_CHARS for ch in value)
    )


class ReportLearning:
    def report_rules(self, project: str, session: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT id,unit,state,CASE WHEN scope='' THEN 'project' ELSE 'session' END AS scope
                FROM report_preferences WHERE project_key=? AND scope IN ('',?)
                AND state IN ('active','paused') ORDER BY scope='' ASC
            """,
                (project, session),
            )
            return [dict(r) for r in rows]

    def report_rule(self, project: str, session: str) -> dict:
        return next((r for r in self.report_rules(project, session) if r["state"] == "active"), {})

    def report_experience(self, project: str, session: str) -> dict:
        with self._lock:
            matches = self._conn.execute(
                """
                SELECT f.unit,count(DISTINCT f.root) n FROM report_feedback f
                JOIN acceptance_settlements s USING(project_key,session_id,root)
                WHERE f.project_key=? AND f.session_id=? AND f.action='compare' AND s.corrected=0
                AND coalesce(json_extract(s.state_json,'$.superseded'),0)=0
                GROUP BY f.unit HAVING count(DISTINCT f.root)>=3 ORDER BY n DESC
            """,
                (project, session),
            ).fetchall()
            recent = self._conn.execute(
                """
                SELECT action FROM report_feedback WHERE project_key=? AND session_id=?
                AND action IN ('region','period','amount') ORDER BY rowid DESC LIMIT 1
            """,
                (project, session),
            ).fetchone()
            return dict(
                rules=self.report_rules(project, session),
                generation=self.session_generation(session),
                suggestion=matches[0][0] if len(matches) == 1 else "",
                error=recent[0] if recent else "",
            )

    def learn_report(self, project: str, session: str, root: str, data: dict) -> None:
        op = data.get("operation")
        if not _is_valid_token_id(op):
            raise ValueError("需要独立的操作标识。")
        round_id = data.get("round_id", op)
        if not _is_valid_token_id(round_id):
            raise ValueError("请核对反馈轮次。")
        action, unit, scope = data.get("action"), data.get("unit", ""), data.get("scope", "session")
        if scope not in ("session", "project") or not session or not project:
            raise ValueError("请确认保存范围。")
        key = session if scope == "session" else ""
        fingerprint = sha256(json.dumps([project, session, root, data], sort_keys=True).encode()).hexdigest()
        with self._lock, self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if not data.get("generation") or self.session_generation(session) != data["generation"]:
                raise ValueError("对话已更换，请刷新。")
            saved = self._conn.execute(
                "SELECT fingerprint FROM report_feedback WHERE operation=?", (op,)
            ).fetchone()
            if saved:
                if saved[0] != fingerprint:
                    raise ValueError("操作标识重复，请刷新。")
                return
            row = self._conn.execute(
                """
                SELECT state_json FROM acceptance_settlements
                WHERE project_key=? AND session_id=? AND root=? AND outcome='passed'
            """,
                (project, session, root),
            ).fetchone()
            evidence = json.loads(row[0]) if row else {}
            if (
                evidence.get("metric") != "销售额"
                or evidence.get("superseded")
                or not data.get("digest")
                or evidence.get("artifact_digest") != data["digest"]
            ):
                raise ValueError("请从本对话已核验的销售报告中选择原始版本。")
            if action in ("remember", "revoke", "pause", "resume"):
                current = next((v for v in self.report_rules(project, session) if v["scope"] == scope), {})
                if data.get("prior") != current.get("id", "") or (not current and action != "remember"):
                    raise ValueError("偏好已变化，请刷新后确认。")
                if current:
                    status = "paused" if action == "pause" else "revoked"
                    self._conn.execute("UPDATE report_preferences SET state=? WHERE id=?", (status, current["id"]))
                if action in ("remember", "resume"):
                    if action == "resume":
                        unit = current["unit"]
                    if unit not in ("元", "万元"):
                        raise ValueError("目前只支持元或万元。")
                    self._conn.execute(
                        "INSERT INTO report_preferences VALUES(?,?,?,?,?,?,?,?)",
                        (uuid4().hex, project, session, key, root, unit, "active", utc_now_iso()),
                    )
            elif action in ("amount", "region", "period"):
                unit = ""
                self._conn.execute(
                    """UPDATE acceptance_settlements SET corrected=1
                    WHERE project_key=? AND root=?""",
                    (project, root),
                )
                if self._conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='organ_routing_receipts'"
                ).fetchone():
                    self._conn.execute(
                        """UPDATE organ_routing_receipts SET corrected_at=?
                        WHERE project_key=? AND root_task_id=? AND corrected_at IS NULL""",
                        (utc_now_iso(), project, root),
                    )
            elif action != "compare" or unit not in ("元", "万元"):
                raise ValueError("请指定纠正位置或可核验的改动。")
            self._conn.execute(
                "INSERT INTO report_feedback VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    op,
                    project,
                    session,
                    root,
                    action,
                    unit if unit in ("元", "万元") else "",
                    fingerprint,
                    utc_now_iso(),
                    round_id,
                ),
            )
