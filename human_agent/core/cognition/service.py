"""Decisions are advisory until a user submits one specific existing goal step."""

import hashlib
import json
import logging
import time
from uuid import uuid4

from pydantic import ValidationError

from human_agent.contracts import WorldObservation, ControlledStudy
from human_agent.ports import CognitionJournal
from .global_growth import global_action, global_view, reconcile_global, replay_experiences
from .practice import matches, reconcile, train
from .reasoning import analyze, calibrate, compare_actions
from .sources import Sources
from .branches import plan_branches
from .exploration import capability, propose, reconcile_gaps, respond
from .learning import skill_action, skill_view, suspend_skills, train_skills
from .trials import TrialError, Trials
from .panel import Consultation
from .development import Development, ACTIONS


def _is_safe_token(value: object, *, max_len: int = 96) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= max_len
        and all(ch.isascii() and (ch.isalnum() or ch in "_-") for ch in value)
    )


class DecisionError(ValueError):
    def __init__(self, message, code=409):
        super().__init__(message)
        self.code = code


def digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()


def identity(fact):
    return tuple(fact[k] for k in ("subject", "context", "metric", "unit", "start", "end"))


def settings(db):
    return next(iter(db.decision_events("settings")), dict(enabled=False, training=False))


def facts_at(db, now, goal=None):
    visible = {g["id"] for g in db.decision_events("source_grant") if g["status"] == "active"}
    facts = [
        f
        for f in db.decision_events("fact")
        if f["known"] <= now and (goal is None or f["goal_id"] in ("", goal))
        and (not f.get("grant_id") or f["grant_id"] in visible)
    ]
    values = {}
    def claim(f):
        return tuple(f[k] for k in ("subject","context","metric","start","end"))

    for f in facts:
        if f.get("replaced_at", float("inf")) <= now:
            f["state"] = "superseded"
        elif f["expires"] <= now:
            f["state"] = "expired"
        else:
            f["state"] = "active"
            values.setdefault((f["goal_id"], claim(f)), set()).add((f["unit"],f["value"]))
    for f in facts:
        key = claim(f)
        in_scope = values.get((f["goal_id"], key), set()) | values.get(("", key), set())
        if f["state"] == "active" and len(in_scope) > 1:
            f["state"] = "conflict"
        if f["state"] != "active":
            f.pop("analysis", None)
        if f.get("replaced_at", 0) > now:
            f.pop("replaced_at", None)
    return facts


def public_preview(p, now):
    if p["status"] == "pending" and p["expires"] <= now:
        p = {**p, "status": "expired"}
    return p


class Decisions:
    def __init__(self, manager, *, clock=time.time, reader=None, trial_runner=None, advanced=True):
        self.manager = manager
        self.db: CognitionJournal = manager.history
        self.clock = clock
        self.advanced = advanced
        self.sources = Sources(self, reader)
        self.trials = Trials(manager, trial_runner, clock=clock, facts_at=facts_at, refresh=self.refresh)
        self.verifier = manager.review.verifier if manager.review else None
        self.panel = Consultation(self)
        self.development = Development(self, facts_at)

    def active(self, goal_id, now):
        facts = facts_at(self.db, now, goal_id)
        if any(f["state"] not in ("active", "superseded") for f in facts):
            return []
        return [f for f in facts if f["state"] == "active"]

    def _inquiries(self, session, now):
        return reconcile_gaps(self.db, {g.goal_id: g for g in self.manager.list(session)},
                              facts_at(self.db, now), now, settings(self.db).get("exploration"))

    def refresh(self, session, now):
        if not self.advanced:
            if any(self.development.policy().values()):
                self.development.disable(now)
            for grant in self.db.decision_events("source_grant"):
                if grant["status"] != "revoked":
                    self.sources.withdraw(grant["id"], now)
            return
        if settings(self.db)["enabled"]:
            self.sources.refresh(session, now)
            self.development.reconcile(now,session)

    def _blocked(self, goal_id):
        return any(g["goal_id"] == goal_id and g["status"] in ("unavailable", "expired")
                   for g in self.db.decision_events("source_grant"))

    def recover(self):
        for session, generation in self.db.unfinished_decisions(self.manager.project):
            with self.db.decision_scope(self.manager.project, session, generation):
                if not self.advanced:
                    self.trials.invalidate()
                    suspend_skills(self.db, int(self.clock()))
                for panel in self.db.decision_events("panel"):
                    if panel["status"] == "running":
                        panel.update(status="interrupted")
                        self.db.put_decision("panel", panel["id"], panel)
            self.trials.recover(session, generation)

    def submit(self, session, action, data, *, busy=False):
        """Commit a durable receipt before any container starts. Never hold SQLite during execution."""
        result = self.handle(session, action, data, busy=busy)
        try:
            if action == "start_trial" and result.get("status") == "queued" and self.advanced:
                return self.trials.execute(session, data["generation"], result["id"])
            if action == "cancel_trial" and result.get("status") == "stopping":
                return self.trials.cancel(session, data["generation"], result["id"])
            return result
        except TrialError as exc:
            raise DecisionError(str(exc), exc.code) from exc

    def view(self, session, *, as_of=None, valid_at=None):
        generation = self.db.session_generation(session)
        if not generation:
            raise DecisionError("找不到当前对话。", 404)
        now = int(self.clock())
        with self.db.decision_scope(self.manager.project, session, generation):
            state = settings(self.db)
            self.refresh(session, now)
            if as_of is not None or valid_at is not None:
                as_of = now if as_of is None else as_of
                if not 0 <= as_of <= now or (valid_at is not None and not 0<=valid_at<=now):
                    raise DecisionError("请选择已发生的时间。", 400)
                rows = facts_at(self.db, as_of)
                if valid_at is not None:
                    if "world" in self.development.policy()["disabled"]:
                        raise DecisionError("双时间查询已停用。",403)
                    rows = [f for f in rows if f["start"]<=valid_at<f["end"]
                            and f["state"] in ("active","conflict") and f["expires"]>now]
                return dict(facts=rows, as_of=as_of, valid_at=valid_at)
            if state["training"]:
                reconcile(self.db)
            facts = facts_at(self.db, now)
            development = self.development.view(session,facts,now)
            previews = [public_preview(p, now) for p in self.db.decision_events("preview")]
            history = [
                (
                    p["prediction"],
                    int(p["status"] == "passed") if p["status"] in ("passed", "blocked") else None,
                )
                for p in previews
                if p.get("run_id")
            ]
            growth = global_view(self.db, now) if self.advanced else {}
            if growth.get("enabled"):
                # Compare snapshots only within one workspace, session generation and consent period.
                growth["observed_at"] = now
                growth["cohort"] = digest([self.manager.project, session, generation,
                                           self.db.decision_event("delivery_grant", "current")])
            return dict(
                **state,
                advanced=self.advanced,
                sources=self.db.decision_events("source_grant"),
                inquiries=self._inquiries(session, now),
                trials=self.trials.view(session, now)[:25] if self.advanced else [],
                panels=self.db.decision_events("panel")[-10:][::-1],
                **(skill_view(self.db, now, self.verifier) if self.advanced else {}),
                generation=generation,
                global_growth=growth,
                deliveries=self.db.deliveries(),
                facts=facts, development=development,
                previews=previews[-50:][::-1],
                calibration=calibrate(history),
                candidates=self.db.decision_events("candidate"),
                nights=self.db.decision_events("night")[-7:],
                goals=[
                    dict(id=g.goal_id, revision=g.revision, title=g.title)
                    for g in self.manager.list(session)
                    if g.status in ("active", "blocked") and not g.inflight
                ],
            )

    def handle(self, session, action, data, *, busy=False):
        if not isinstance(data, dict) or not isinstance(data.get("generation"), str):
            raise DecisionError("请先刷新对话。")
        op = data.get("request_id")
        if not _is_safe_token(op):
            raise DecisionError("请求编号无效。", 400)
        gen = data["generation"]
        if self.db.session_generation(session) != gen:
            raise DecisionError("对话已过期。", 410)
        try:
            signature = digest([action, data])
            with self.db.decision_scope(self.manager.project, session, gen):
                old = self.db.decision_event("operation", op)
                if old:
                    if old["signature"] != signature:
                        raise DecisionError("请求号已用于不同内容。")
                    return dict(**old["receipt"], replayed=True)
                if busy and action in ("confirm", "train", "train_skills", "develop_methods", "transfer_method", "start_trial","consult"):
                    raise DecisionError("当前有任务进行中，请稍后刷新。")
                now = int(self.clock())
                if action not in ("settings", "forget", "revoke_source", "revoke_source_use","stop_method_trial"):
                    self.refresh(session, now)
                result = self._change(session, action, data, now)
                if action in {"settings", "forget", "observe", "revoke", "grant_source", "revoke_source", "revoke_source_use"}:
                    result["stop_requests"] = [
                        p["run_id"]
                        for p in self.db.decision_events("preview")
                        if p["status"] == "submitted" and p.get("invalidated")
                    ]
                receipt = {k: v for k, v in result.items() if k in ("status", "id", "run_id", "snapshot_id", "stopped_at", "inflight", "affected", "local", "external")}
                self.db.put_decision("operation", op, dict(op=op, signature=signature, receipt=receipt))
            return result
        except TrialError as exc:
            raise DecisionError(str(exc), exc.code) from exc
        except ValidationError as exc:
            raise DecisionError("请核对记录的字段、时间范围、单位与对照样本。", 400) from exc
        except DecisionError:
            raise
        except (TypeError, KeyError, OverflowError, ValueError) as exc:
            raise DecisionError("材料、目标状态或输入不符合要求，请刷新并核对。") from exc

    def valid_run(self, session, run_id):
        generation = self.db.session_generation(session)
        if not generation:
            return False
        with self.db.decision_scope(self.manager.project, session, generation):
            self.refresh(session, int(self.clock()))
            p = next((r for r in self.db.decision_events("preview") if r.get("run_id") == run_id), None)
            if not p:
                return True
            if (
                p["status"] != "submitted"
                or not settings(self.db)["enabled"]
                or p.get("source_withdrawn")
                or p.get("invalidated")
                or self._blocked(p["goal_id"])
            ):
                return False
            facts = facts_at(self.db, int(self.clock()), p["goal_id"])
            return not any(f["state"] in ("expired", "conflict") for f in facts) and p["fact_ids"] == [
                f["id"] for f in facts if f["state"] == "active"
            ]

    def _invalidate(self, goal_id="", fact_id="", *, inflight=True):
        if fact_id:
            self.development.purge(fact_id,int(self.clock()))
        if inflight:
            self.trials.invalidate(fact_id, goal_id=goal_id)
            for kind in ("inquiry", "panel"):
                for item in self.db.decision_events(kind):
                    if fact_id and fact_id in item["fact_ids"]:
                        self.db.forget_decision(kind, item["id"])
                    elif not fact_id and (not goal_id or item["goal_id"] == goal_id) and item["status"] in ("proposed","running","paused","review"):
                        item["status"] = "stale"
                        self.db.put_decision(kind, item["id"], item)
        for p in self.db.decision_events("preview"):
            if goal_id and p["goal_id"] != goal_id:
                continue
            if fact_id and fact_id not in p["fact_ids"]:
                continue
            if p["status"] not in ("pending", "submitted") and not fact_id:
                continue
            if p["status"] == "submitted" and inflight:
                p["invalidated"] = True
            if fact_id:
                p["fact_ids"].remove(fact_id)
                p["source_withdrawn"] = True
                p.pop("result", None)
                p.pop("study_id", None)
                p.pop("branches", None)
                for key in ("method_check","hierarchy","forecast","resources","roles","dispatch_forecast","allow_simulation"):
                    p.pop(key,None)
            if p["status"] == "pending":
                p["status"] = "stale"
            self.db.put_decision("preview", p["id"], p)

    def _goal(self, session, key):
        goal = next((g for g in self.manager.list(session) if g.goal_id == key), None)
        if not goal:
            raise DecisionError("找不到该目标。", 404)
        return goal

    def _change(self, session, action, data, now):
        state = settings(self.db)
        if action in ("approve_global", "revoke_global", "correct_global", "withdraw_global"):
            if action == "approve_global" and not self.advanced:
                raise DecisionError("当前已停用试用。", 403)
            return global_action(self.db, action, data, now)
        if action in ACTIONS:
            return self.development.change(session, action, data, state, now)
        if action == "settings":
            if any(type(data.get(k)) is not bool for k in ("enabled", "training")):
                raise DecisionError("请明确选择开关。", 400)
            value = dict(enabled=data["enabled"], training=data["enabled"] and data["training"])
            if self.advanced:
                value.update(global_learning=value["enabled"] and data.get(
                                 "global_learning", state.get("global_learning", False)) is True,
                             exploration=value["enabled"] and data.get("exploration") is True,
                             skills=value["training"] and data.get("skills") is True)
            if not value["enabled"]:
                for grant in self.db.decision_events("source_grant"):
                    if grant["status"] != "revoked":
                        self.sources.withdraw(grant["id"], now)
            if state.get("global_learning") and not value.get("global_learning"):
                self.db.put_decision("delivery_grant", "current", dict(id=uuid4().hex))
                self.db.forget_decision("association", "current")
            self.db.put_decision("settings", "current", value)
            reconcile_global(self.db, now)
            policy = self.development.policy()
            if not value["enabled"]:
                self.development.disable(now)
            elif policy["learning"] and not value["training"] or policy["team"] and not value.get("exploration"):
                if not value["training"]:
                    self.development.disable(now)
                    policy["learning"] = False
                if not value.get("exploration"):
                    policy["team"] = False
                self.db.put_decision("development","current",policy)
                self._invalidate(inflight=False)
            if not value.get("skills"):
                suspend_skills(self.db, now)
            if value["enabled"] != state["enabled"]:
                self._invalidate()
            return value
        if action == "correct":
            category = {"citation": "文档引文", "regression": "代码回归"}.get(data.get("category"))
            key = data.get("round_id")
            if (
                not category
                or not _is_safe_token(key)
                or not self.db.correct_delivery(data.get("root"), category)
            ):
                raise DecisionError("请从当前对话已交付的结果中选择。", 404)
            self.db.put_decision(
                "correction",
                digest([data["root"], key]),
                dict(root=data["root"], round_id=key, category=data["category"]),
            )
            reconcile_global(self.db, now)
            return dict(status="corrected")
        if action == "forget":
            key = data.get("fact_id")
            if any(f["id"] == key and f.get("grant_id") for f in self.db.decision_events("fact")):
                raise DecisionError("自动记录请从来源列表撤回。")
            if not any(f["id"] == key for f in self.db.decision_events("fact")):
                raise DecisionError("观察已移除。", 404)
            self.db.forget_decision("fact", key)
            self._invalidate(fact_id=key)
            return dict(status="deleted")
        if action == "revoke_source":
            return self.sources.withdraw(data.get("grant_id"), now)
        if action == "retire_skill":
            return skill_action(self.db, action, data, now, self.verifier)
        if action == "cancel_trial":
            return self.trials.change(session, action, data, now)
        if not state["enabled"]:
            raise DecisionError("本对话尚未启用决策预演。", 403)
        if self.advanced and action == "consult" and state.get("exploration"):
            return self.panel.issue(session, data, now)
        if self.advanced and action in ("propose_trial", "start_trial"):
            return self.trials.change(session, action, data, now)
        if self.advanced and action == "respond" and state.get("exploration"):
            self._inquiries(session, now)
            return respond(self.db, data, now)
        if self.advanced and action in ("preview_skill", "activate_skill", "train_skills"):
            if not state.get("skills"):
                raise DecisionError("请先允许在本对话练习新方法。", 403)
            if action == "train_skills":
                return train_skills(self.db, now, self.verifier)
            return skill_action(self.db, action, data, now, self.verifier)
        if self.advanced and action == "grant_source":
            try:
                return self.sources.grant(session, data, now)
            except ValueError as exc:
                raise DecisionError("请确认目标、文件路径和行范围。仅支持规范月报或指标 CSV，同一目标的来源不要重复授权。", 400) from exc
        if action == "observe":
            return self._observe(session, data, now)
        if action in ("train", "approve", "disable"):
            return self._practice(action, data, now, state)
        if action not in ("preview", "confirm", "revoke"):
            raise DecisionError("不支持此操作。", 404)
        goal = self._goal(session, data.get("goal_id"))
        if action == "revoke":
            existing = (
                self.db.decision_event("preview", data.get("preview_id"))
                if isinstance(data.get("preview_id"), str)
                else None
            )
            if (
                existing
                and existing["status"] == "submitted"
                and existing["goal_id"] == goal.goal_id
                and existing.get("run_id") == goal.inflight
                and existing["snapshot_id"] == data.get("snapshot_id")
                and existing["plan_revision"] == data.get("plan_revision")
            ):
                existing["invalidated"] = True
                self.db.put_decision("preview", existing["id"], existing)
                return dict(id=existing["id"], status="stopping", run_id=goal.inflight)
            p = self._pending(data, goal, now)
            p["status"] = "revoked"
            self.db.put_decision("preview", p["id"], p)
            return p
        if (
            type(data.get("plan_revision")) is not int
            or data["plan_revision"] != goal.revision
            or goal.inflight
            or not goal.current
            or goal.status not in ("active", "blocked")
        ):
            raise DecisionError("计划已更改或已派发。")
        facts = facts_at(self.db, now, goal.goal_id)
        blocked = ""
        if self._blocked(goal.goal_id):
            blocked = "授权来源不可用或过期。请重新核对文件或撤回来源。"
        elif any(f["state"] == "conflict" for f in facts):
            blocked = "同一时段的材料存在冲突，请确认来源。"
        elif any(f["state"] == "expired" for f in facts):
            blocked = "观察已过期，请更新或移除旧记录。"
        versions, problem = self.manager.decision_versions(goal)
        blocked = blocked or problem
        snapshot = digest(
            [
                goal.goal_id,
                goal.revision,
                goal.current.step_key,
                versions,
                [(f["id"], f["version"], f["state"]) for f in facts],
                blocked,
            ]
        )
        if action == "preview":
            minutes = data.get("minutes")
            if type(minutes) is not int or not 0 <= minutes <= 1440:
                raise DecisionError("预计时间应为 0 到 1440 分钟。", 400)
            self._invalidate(goal.goal_id, inflight=False)
            records = [
                p
                for p in self.db.decision_events("preview")
                if p["status"] in ("passed", "blocked")
                and not p.get("source_withdrawn") and not p.get("invalidated")
                and p.get("kind") == goal.current.requirements.get("kind")
            ]
            wins = sum(p["status"] == "passed" for p in records)
            studies = [
                f
                for f in facts
                if f["state"] == "active"
                and f.get("study")
                and f["goal_id"] == goal.goal_id
                and "effects" in f["analysis"]
            ]
            replay = bool(data.get("allow_replay") is True and len(studies) == 1)
            prior = [p["elapsed_seconds"] for p in records if p.get("elapsed_seconds") is not None]
            sufficient = True
            if goal.budget:
                usage = self.manager.history.model_usage(self.manager.project, session, goal.goal_id)
                spent = {
                    "calls": usage["calls"],
                    "tokens": usage["tokens"] + usage["held"],
                    "seconds": usage["elapsed_ms"] / 1000,
                    "cents": (usage.get("committed_micros") or 0) / 10000,
                }
                sufficient = all(cap > spent[key] for key, cap in goal.budget.items())
                if "cents" in goal.budget and usage["calls"] and usage.get("committed_micros") is None:
                    sufficient = False
            mode = compare_actions(minutes, replay, sufficient, blocked=blocked, durations=prior)
            if not sufficient and not blocked:
                mode["options"][0]["reason"] = "目标预算不足或费用尚未结清，请检查用量。"
            if replay:
                mode["options"][1]["label"] = "在本地复算四组已提供的对照"
                mode["study_id"] = studies[0]["id"]
                if mode["selected"] == "replay":
                    mode["advice"] = "仅对已有数据进行独立复算，不会运行目标或访问外部服务。"
            # Never describe a general goal action as a read-only operation.
            mode["options"][0]["label"] = "按原计划执行一步"
            mode["options"][0]["next_step"] = goal.current.instruction
            if self.advanced:
                spec = goal.current.requirements
                group = dict(model=self.panel._model(), version=spec.get("version"),
                             tool="staged_file" if goal.current.artifact else "read_only_or_other",
                             semantic=goal.semantic_review, enhanced=bool(spec.get("enhanced")))
                mode["capability"] = capability(records, spec.get("kind"), group)
                previous = next((p.get("branches") for p in reversed(self.db.decision_events("preview"))
                                 if p["goal_id"] == goal.goal_id), None)
                mode["branches"] = plan_branches(goal, facts, mode, minutes, previous=previous,
                    impact=self.manager.impact(goal) if hasattr(self.manager.review, "disabled") else None,
                    blocked=blocked, versions=versions, proposals=data.get("hypotheses", []),
                    trials=self.trials.view(session, now), retry=data.get("retry") is True)
            if mode["selected"] == "inspect":
                mode["advice"] = "核对下方完整步骤，确认后进入常规派发和工具审批。"
            result = dict(
                id=uuid4().hex,
                goal_title=goal.title,
                goal_id=goal.goal_id,
                plan_revision=goal.revision,
                snapshot_id=snapshot,
                created=now,
                expires=now + 900,
                status="pending",
                requires_staging=bool(goal.current.artifact and mode["selected"] == "inspect"),
                versions=versions,
                step=goal.current.instruction,
                target=goal.current.artifact,
                acceptance=goal.current.acceptance,
                budget=goal.budget,
                minutes=minutes,
                kind=goal.current.requirements.get("kind"),
                fact_ids=[f["id"] for f in facts if f["state"] == "active"],
                bound_count=sum(f["state"] == "active" and f["goal_id"] == goal.goal_id for f in facts),
                prediction=(wins + 1) / (len(records) + 2),
                samples=len(records),
                **mode,
            )
            if self.advanced:
                self.development.enrich(goal,facts,group,result,now)
            self.db.put_decision("preview", result["id"], result)
            if self.advanced and state.get("exploration"):
                self._inquiries(session, now)
                propose(self.db, result, facts, now)
            return result
        p = self._pending(data, goal, now)
        if p["snapshot_id"] != snapshot or blocked or p["selected"] == "wait":
            raise DecisionError(blocked or "条件变化或预算不足，请重新预演。")
        if p["selected"] == "replay":
            fact = next(f for f in facts if f["id"] == p["study_id"])
            p.update(status="calculated", result=analyze(fact["study"]))
            self.db.put_decision("preview", p["id"], p)
            return p
        if p.get("requires_staging") and data.get("allow_repair") is not True:
            raise DecisionError("请明确允许暂存、核对和必要的单次修订。", 403)
        self.development.preflight(goal,p)
        goal.allow_repair = bool(p.get("requires_staging"))
        run = self.manager.reserve(goal, auto=False)
        p.update(status="submitted", run_id=run.inflight, submitted_at=now)
        self.db.put_decision("preview", p["id"], p)
        return dict(**p, dispatch=run)

    def _pending(self, data, goal, now):
        p = (
            self.db.decision_event("preview", data.get("preview_id"))
            if isinstance(data.get("preview_id"), str)
            else None
        )
        if not p or p["goal_id"] != goal.goal_id:
            raise DecisionError("预览不存在。", 404)
        if p["status"] != "pending" or now >= p["expires"]:
            raise DecisionError("预览已过期、撤回或提交。", 410)
        if p["snapshot_id"] != data.get("snapshot_id") or p["plan_revision"] != data.get("plan_revision"):
            raise DecisionError("预览版本不一致。")
        return p

    def _observe(self, session, data, now):
        goal_id = data.get("goal_id", "")
        if goal_id != "":
            self._goal(session, goal_id)
        obs = WorldObservation.model_validate(data["observation"]).model_dump()
        if obs["end"] > now:
            raise DecisionError("观察窗口不能在未来。", 400)
        study = (
            ControlledStudy.model_validate(data["study"]).model_dump()
            if data.get("study") is not None
            else None
        )
        version = digest([obs, study, goal_id])
        items = self.db.decision_events("fact")
        if len(items) >= 256:
            raise DecisionError("请先清理不再需要的观察。")
        if data.get("replaces"):
            prior = next((f for f in items if f["id"] == data["replaces"] and not f.get("replaced_at")), None)
            if (
                not prior
                or prior["source"] != obs["source"]
                or prior["goal_id"] != goal_id
                or prior.get("grant_id")
                or identity(prior) != identity(obs)
            ):
                raise DecisionError("只能更正相同来源、对象、范围和时段的观察。")
            self.db.put_decision("fact", prior["id"], dict(**prior, replaced_at=now))
        elif any(f["version"] == version and "replaced_at" not in f for f in items):
            raise DecisionError("观察已存在。要更新请指定原记录。")
        fact = dict(
            **obs,
            id=uuid4().hex,
            goal_id=goal_id,
            version=version,
            known=now,
            expires=now + obs["ttl"],
            analysis=analyze(study),
            study=study,
            origin="user",
            replaces=data.get("replaces", ""),
        )
        self.db.put_decision("fact", fact["id"], fact)
        self._invalidate(goal_id)
        return fact

    def _practice(self, action, data, now, state):
        if action != "disable" and not state["training"]:
            raise DecisionError("尚未开启本对话的离线练习。", 403)
        if action == "train":
            return dict(items=train(self.db, now))
        _, items = reconcile(self.db)
        item = next((c for c in items if c["id"] == data.get("candidate_id")), None)
        if not item or (action == "approve" and item["status"] != "pending"):
            raise DecisionError("候选已失效，请重新检查来源。")
        item["status"] = "approved" if action == "approve" else "disabled"
        self.db.put_decision("candidate", item["id"], item)
        return item

    def lesson(self, session, required, *, trusted=True, missing=False):
        generation = self.db.session_generation(session)
        if not generation:
            return {}
        with self.db.decision_scope(self.manager.project, session, generation):
            if not settings(self.db)["training"]:
                return {}
            _, items = reconcile(self.db)
            return next(
                (
                    c
                    for c in items
                    if c["status"] == "approved"
                    and matches(c["policy"], c["key"], required, trusted, missing)
                ),
                {},
            )

    def consolidate(self, night, idle=lambda: True):
        project = self.manager.project
        for session, generation in self.db.training_sessions(project):
            if not idle():
                return False
            if self.db.session_generation(session) != generation:
                continue
            with self.db.decision_scope(project, session, generation):
                if not settings(self.db)["training"] or any(
                    n["night"] == night for n in self.db.decision_events("night")
                ):
                    continue
                now = int(self.clock())
                if self.advanced and settings(self.db).get("skills"):
                    self.refresh(session, now)
                    batch = train_skills(self.db, now, self.verifier, night=night, idle=idle)
                    if batch["status"] == "deferred":
                        return False
                if self.advanced and self.development.policy()["learning"]:
                    self.refresh(session,now)
                    if not self.development.practice(night,now,idle):
                        return False
                items = train(self.db, now)
                facts = facts_at(self.db, now)
                evidence = self.db.practice_evidence()
                batch = digest([(r["root"], r["corrected"], r["report"].get("outcome")) for r in evidence])
                replay = {}
                if self.advanced and settings(self.db).get("global_learning"):
                    try:
                        replay = replay_experiences(self.db, now)
                    except Exception:
                        logging.getLogger(__name__).exception("Cannot replay delivery evidence")
                        replay = dict(status="unavailable")
                self.db.put_decision(
                    "night",
                    night,
                    dict(
                        night=night,
                        created=now,
                        new=len(items),
                        replay=replay,
                        conflicts=sum(f["state"] == "conflict" for f in facts),
                        expired=sum(f["state"] == "expired" for f in facts),
                        evaluated=len(evidence),
                        batch=batch,
                    ),
                )
        return True
