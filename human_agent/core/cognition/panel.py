"""Independent fresh contexts, no tools, no automatic dispatch or positive verdict."""

import asyncio
from uuid import uuid4

from human_agent.contracts import HypothesisProposal

from .branches import hypotheses
from .forecasts import resources
from .exploration import propose
from .sources import fingerprint

_ROLES = ("主张核对", "替代解释", "反例核查")


class Consultation:
    def __init__(self, service):
        self.service = service
        self.db = service.db

    def issue(self, session, data, now):
        goal = self.service._goal(session, data.get("goal_id"))
        preview = self.service._pending(data, goal, now)
        if data.get("send_facts") is not True or not preview.get("branches"):
            raise ValueError("未允许发送本次观察。")
        row = dict(id=uuid4().hex, created=now, status="running", goal_id=goal.goal_id,
                   plan_revision=goal.revision, preview_id=preview["id"], snapshot_id=preview["snapshot_id"],
                   fact_ids=preview["fact_ids"], model=self._model(), reports=[])
        if "roles" in preview:
            if not preview["roles"] or data.get("roles")!=preview["roles"]:
                raise ValueError("请确认本次核对角色及预算。")
            row.update(roles=preview["roles"],reserve=preview["resources"]["reserved"])
        if any(x["status"] == "running" for x in self.db.decision_events("panel")):
            raise ValueError("已经在核对。")
        self._packet(session, row, now)
        self._budget(goal,row,preview,len(row.get("roles",[])))
        self.db.put_decision("panel", row["id"], row)
        return row

    def _budget(self,goal,row,preview,count):
        if count and row.get("reserve"):
            usage = resources(self.service.manager,goal,row["model"],preview["minutes"],preview["forecast"])
            if usage["blocked"] or usage["optional_calls"]<count or usage["reserved"]!=row["reserve"]:
                raise ValueError("剩余额度不足，请重新预演。")

    def _model(self):
        name = getattr(self.service.manager.planner, "consultation_model", None)
        return name if isinstance(name, str) and name else "unavailable"

    def _packet(self, session, row, now):
        goal = self.service._goal(session, row["goal_id"])
        preview = self.service._pending(row, goal, now)
        config = self.db.decision_event("settings", "current") or {}
        if (not config.get("enabled") or not config.get("exploration") or
                not self.service.advanced or goal.revision != row["plan_revision"] or
                goal.inflight or not goal.current or goal.status not in ("active", "blocked")
                or self._model() != row["model"] or row["status"] != "running"):
            raise ValueError("条件已变化。")
        versions, issue = self.service.manager.decision_versions(goal)
        facts = self.service.active(goal.goal_id, now)
        if (issue or self.service._blocked(goal.goal_id) or versions != preview["versions"]
                or row["fact_ids"] != [f["id"] for f in facts] or not 1 <= len(facts) <= 12):
            raise ValueError("请先核对 1–12 条有效观察。")
        # Only goal-specific rows are eligible. Global chat observations never leave the session here.
        bound = [f for f in facts if f["goal_id"] == goal.goal_id]
        if not bound:
            raise ValueError("请为当前目标添加专属观察。")
        return goal, [{k: f[k] for k in ("subject", "context", "metric", "unit", "value", "start", "end", "line")}
                      for f in bound]

    async def run(self, session, generation, key):
        manager = self.service.manager
        reports = []
        status, error_type = "incomplete", ""
        try:
            for index in range(len(_ROLES)):
                with self.db.decision_scope(manager.project, session, generation):
                    now = int(self.service.clock())
                    self.service.refresh(session, now)
                    row = self.db.decision_event("panel", key)
                    if not row or row["status"] != "running":
                        return dict(status="stale")
                    goal, packet = self._packet(session, row, now)
                    roles = row.get("roles",_ROLES)
                    if index>=len(roles):
                        break
                    role = roles[index]
                    self._budget(goal,row,self.service._pending(row,goal,now),len(roles)-index)
                account = manager.account(session,key,goal,optional_reserve=row["reserve"]) if row.get("reserve") else manager.account(session,key,goal)
                with account:
                    raw = await manager.planner.probe_hypothesis(role, packet)
                proposal = HypothesisProposal.model_validate(raw["hypothesis"])
                if proposal.cause == proposal.alternative or proposal.probe == proposal.refute:
                    raise ValueError
                evidence = raw["evidence"]
                if type(evidence) is not int or not 1 <= evidence <= len(packet):
                    raise ValueError
                reports.append(dict(role=role, evidence=evidence, position=packet[evidence-1]["line"],
                                    hypothesis=proposal.model_dump()))
            status = "review"
        except asyncio.CancelledError:
            status = "interrupted"
            raise
        except Exception as exc:
            # Do not expose transport credentials, prompts or malformed model output.
            error_type = type(exc).__name__
            status = "budget" if type(exc).__name__ == "BudgetStop" else "unavailable"
            if type(exc).__name__ in ("APITimeoutError", "TimeoutError"):
                status = "timeout"
            if isinstance(exc,(KeyError,ValueError,TypeError)):
                status = "unverified"
        finally:
            if self.db.session_generation(session) == generation:
                with self.db.decision_scope(manager.project, session, generation):
                    now = int(self.service.clock())
                    self.service.refresh(session, now)
                    current = self.db.decision_event("panel", key)
                    if current and current["status"] == "running":
                        try:
                            goal, _ = self._packet(session, current, now)
                            if status == "review":
                                # Add falsifiable questions only. Do not change the confirmed action or its costs.
                                preview = self.service._pending(current, goal, now)
                                facts = self.service.active(goal.goal_id, now)
                                items = hypotheses(goal, facts, [r["hypothesis"] for r in reports])
                                existing = preview["branches"]["hypotheses"]
                                known = {h["cause"] for h in existing}
                                added = [h for h in items if h["cause"] not in known]
                                if added:
                                    preview["branches"]["hypotheses"] = (added + existing)[:16]
                                    self.db.put_decision("preview", preview["id"], preview)
                                    propose(self.db, preview, facts, now)
                        except (ValueError, KeyError):
                            status = "stale"
                        current.update(status=status, completed_roles=len(reports), error_type=error_type,
                                       finished=now, reports=reports if status=="review" else [],
                                       differing=len({fingerprint(r["hypothesis"]["cause"]) for r in reports})>1)
                        if current.get("roles"):
                            current["resolution"] = ("incomplete" if status!="review" else
                                "seek_evidence" if current["differing"] or len({r["evidence"] for r in reports})>1
                                else "independent_check_required")
                        self.db.put_decision("panel", key, current)
        return dict(id=key, status=status)
