"""Purpose-scoped local practice and read-only trials inside the existing decision transaction."""

from collections import defaultdict
from datetime import date
from time import monotonic
from uuid import uuid4

from human_agent.contracts import DevelopmentPolicy, TrialScope

from .forecasts import (
    estimate,
    forecast,
    hierarchy,
    resources,
    simulate,
    team_plan,
    world,
)
from .learning import skill_view
from .recipes import (
    DOMAINS,
    compile_recipe,
    exam_unit,
    execute,
    independent,
    remap,
    results,
)
from .sources import fingerprint

ACTIONS = {
    "development",
    "allow_source_use",
    "revoke_source_use",
    "develop_methods",
    "simulate_plan",
    "propose_method_trial",
    "approve_method_trial",
    "stop_method_trial",
    "transfer_method",
}
_VERSION = "review-1"
_INTERVALS = (1, 3, 7, 14)


def _policy(db):
    return DevelopmentPolicy.model_validate(
        db.decision_event("development", "current") or {}
    ).model_dump()


def _check(satisfied, message, code=409):
    if not satisfied:
        from .service import DecisionError

        raise DecisionError(message, code)


def _id(method):
    return fingerprint(
        [
            _VERSION,
            method["metric"],
            method["steps"],
            method["parents"],
            method["fact_ids"],
            method["scores"],
            method["previous"],
            method["created"],
            method.get("transfer_from"),
        ]
    )


def _valid(method):
    return (
        method.get("version") == _VERSION
        and method.get("metric") in DOMAINS
        and method.get("steps")
        == compile_recipe(method["metric"], mapping=bool(method.get("transfer_from")))
        and (method["scores"].get("valid") or method.get("status") == "quarantined")
        and method["id"] == _id(method)
    )


def _trial_digest(row):
    return fingerprint(
        [
            row[k]
            for k in (
                "id",
                "method_version",
                "goal_id",
                "plan_revision",
                "snapshot_id",
                "preview_id",
                "max_uses",
                "valid_days",
                "created",
                "approve_by",
                "fact_ids",
                "purpose",
            )
        ]
    )


class Development:
    def __init__(self, service, facts_at):
        self.facts_at = facts_at
        self.s = service
        self.db = service.db

    def policy(self):
        return _policy(self.db)

    def _put(self, kind, row):
        self.db.put_decision(kind, row["id"], row)
        return row

    def _stop(self, t, now, reason):
        t.update(
            status="stopped",
            stopped_at=now,
            reason=reason,
            remaining=0,
            inflight=0,
            fallback="standard",
            affected=[u["preview_id"] for u in t["uses"]],
        )
        return self._put("method_trial", t)

    def purge(self, subject, now):
        deps = self.db.decision_dependents(subject)
        removed = {key for kind, key in deps if kind == "method"}
        if self.db.decision_event("method", subject):
            removed.add(subject)
        for kind, key in deps:
            if kind not in (
                "learning_grant",
                "method",
                "method_trial",
                "simulation",
                "lesson",
            ):
                continue
            self.db.forget_decision(kind, key)
        if removed:
            for p in self.db.decision_events("preview"):
                if p.get("method_check", {}).get("method_version") in removed:
                    p.pop("method_check", None)
                    self.db.put_decision("preview", p["id"], p)
        return len(removed)

    def revoke_learning(self, grant, now):
        key = grant["id"]
        count = 0
        for permit in self.db.decision_events("learning_grant"):
            if permit["grant_id"] == key:
                count += self.purge(permit["id"], now)
                self.db.forget_decision("learning_grant", permit["id"])
        return count

    def disable(self, now):
        for permit in self.db.decision_events("learning_grant"):
            self.purge(permit["id"], now)
            self.db.forget_decision("learning_grant", permit["id"])
        self.db.put_decision("development", "current", DevelopmentPolicy().model_dump())

    def _target(self, goal, method, facts):
        rows = [
            r
            for r in facts
            if r["goal_id"] == goal.goal_id and r["metric"] == method["metric"]
        ]
        if (
            not rows
            or any(r["state"] != "active" or not r.get("grant_id") for r in rows)
            or len({r["grant_id"] for r in rows}) != 1
            or set(method["fact_ids"]) & {r["id"] for r in rows}
        ):
            return []
        examples = [
            r for r in self.db.decision_events("fact") if r["id"] in method["fact_ids"]
        ]
        if len(examples) != len(method["fact_ids"]) or any(
            r["goal_id"] == goal.goal_id
            or r["source_digest"] == rows[0]["source_digest"]
            or any(
                r["subject"].split("/")[0] == f["subject"].split("/")[0] for f in rows
            )
            for r in examples
        ):
            return []
        return rows

    def reconcile(self, now, session=None):
        permits = self.db.decision_events("learning_grant")
        for permit in permits:
            grant = self.db.decision_event("source_grant", permit["grant_id"])
            if (
                not grant
                or grant.get("status") != "active"
                or now >= grant["expires"]
                or grant["digest"] != permit["digest"]
                or grant["revision"] != permit["revision"]
            ):
                self.purge(permit["id"], now)
                self.db.forget_decision("learning_grant", permit["id"])
        methods = self.db.decision_events("method")
        if methods:
            allowed = {
                r["id"] for r in self.facts_at(self.db, now) if r["state"] == "active"
            }
            permits = {r["id"] for r in self.db.decision_events("learning_grant")}
            for m in methods:
                if (
                    not set(m["fact_ids"]) <= allowed
                    or not set(m["parents"]) - {m.get("transfer_from")} <= permits
                    or not _valid(m)
                ):
                    self.purge(m["id"], now)
                    self.db.forget_decision("method", m["id"])
            methods = self.db.decision_events("method")
        if any(m.get("transfer_from") for m in methods):
            skills = skill_view(self.db, now, self.s.verifier)["skill_versions"]
            live = {
                i["id"]
                for i in skills
                if i["status"] in ("pending", "previewed", "active")
            }
            for m in methods:
                if m.get("transfer_from") and m["transfer_from"] not in live:
                    self.purge(m["transfer_from"], now)
        trials = self.db.decision_events("method_trial")
        goals = (
            {g.goal_id: g for g in self.s.manager.list(session)}
            if session and trials
            else {}
        )
        current = (
            {r["id"] for r in self.facts_at(self.db, now) if r["state"] == "active"}
            if trials
            else set()
        )
        for row in trials:
            if row["status"] not in ("pending", "active"):
                continue
            method = self.db.decision_event("method", row["method_version"])
            if (
                not method
                or method["status"] != "shadow"
                or not _valid(method)
                or row["digest"] != _trial_digest(row)
            ):
                self._stop(row, now, "版本或摘要不一致。")
            elif not set(row["fact_ids"]) <= current or (
                session
                and (
                    row["goal_id"] not in goals
                    or goals[row["goal_id"]].revision != row["plan_revision"]
                    or goals[row["goal_id"]].status not in ("active", "blocked")
                )
            ):
                self._stop(row, now, "目标版本或试用依据已变化。")
            elif now >= row.get("expires", row["approve_by"]):
                self._stop(row, now, "试用或确认时间已到。")
            elif row["status"] == "pending":
                p = self.db.decision_event("preview", row["preview_id"])
                if not p or p["status"] != "pending":
                    self._stop(row, now, "预演已变更。")

    def view(self, session, facts, now):
        self.reconcile(now)
        policy = self.policy()
        simulations = self.db.decision_events("simulation")[-20:][::-1]
        goals = self.s.manager.list(session)
        revisions = {g.goal_id: g.revision for g in goals}
        active_ids = {r["id"] for r in facts if r["state"] == "active"}
        for sim in simulations:
            p = self.db.decision_event("preview", sim["preview_id"])
            if not p or p.get("invalidated") or p.get("source_withdrawn"):
                sim["status"] = "stale"
            elif p.get("observed_root"):
                sim.update(
                    status="observed",
                    actual=p["selected"],
                    outcome=p["status"],
                    elapsed_seconds=p.get("elapsed_seconds"),
                    first_pass=p.get("first_pass"),
                )
            elif (
                not set(sim["fact_ids"]) <= active_ids
                or revisions.get(sim["goal_id"]) != sim["plan_revision"]
                or p["status"] != "pending"
                or now >= p["expires"]
            ):
                sim["status"] = "stale"
        model = world(facts, goals) if policy["planning"] else {}
        if "world" in policy["disabled"]:
            model.pop("changes", None)
        if "memory" in policy["disabled"]:
            model = {"changes": model.get("changes", [])}
        trials = self.db.decision_events("method_trial")[::-1]
        live = [t for t in trials if t["status"] in ("active", "pending")]
        closed = [t for t in trials if t["status"] not in ("active", "pending")]
        return dict(
            policy=policy,
            world=model,
            permits=self.db.decision_events("learning_grant"),
            methods=self.db.decision_events("method"),
            lessons=self.db.decision_events("lesson")[-30:][::-1],
            simulations=simulations,
            method_trials=live + closed[:30],
            cleanups=self.db.decision_events("cleanup")[-10:][::-1],
        )

    def change(self, session, action, data, state, now):
        policy = self.policy()
        if action == "stop_method_trial":
            t = self.db.decision_event("method_trial", data["trial_id"])
            _check(t, "试用已移除。", 404)
            return t if t["status"] == "stopped" else self._stop(t, now, "用户已停止。")
        if action == "revoke_source_use":
            grant = self.db.decision_event("source_grant", data["grant_id"])
            _check(
                grant
                and grant["status"] != "revoked"
                and data.get("purpose") in ("all", "learning"),
                "找不到可撤回的许可。",
                403,
            )
            removed = self.revoke_learning(grant, now)
            if data["purpose"] == "all":
                self.s.sources.withdraw(grant["id"], now)
            return self._put(
                "cleanup",
                dict(
                    id=uuid4().hex,
                    status="revoked",
                    at=now,
                    methods=removed,
                    purpose=data["purpose"],
                    local="complete",
                    external="not_verified",
                    detail="本地学习派生记录已清理。原件、已交付结果、备份与外部服务保留记录需另行核对。",
                ),
            )
        _check(self.s.advanced and state["enabled"], "请开启决策预演。", 403)
        if action == "development":
            cfg = DevelopmentPolicy.model_validate(
                {k: data[k] for k in DevelopmentPolicy.model_fields if k in data}
            )
            for t in self.db.decision_events("method_trial"):
                if t["status"] in ("pending", "active"):
                    method = self.db.decision_event("method", t["method_version"])
                    if (
                        "evolution" in cfg.disabled
                        or method
                        and ("transfer" if method.get("transfer_from") else "skills")
                        in cfg.disabled
                    ):
                        self._stop(t, now, "试用范围已关闭。")
            _check(not cfg.learning or state["training"], "请先允许离线练习。", 403)
            _check(
                not cfg.team or state.get("exploration"),
                "请先允许提出待核对问题。",
                403,
            )
            if not cfg.learning:
                self.disable(now)
            if cfg.model_dump() != policy:
                self.s._invalidate(inflight=False)
            self.db.put_decision("development", "current", cfg.model_dump())
            return dict(status="configured")
        if action == "allow_source_use":
            grant = self.db.decision_event("source_grant", data["grant_id"])
            _check(
                policy["learning"]
                and state["training"]
                and data.get("purpose") == "learning",
                "请先开启本会话方法练习并明确用途。",
                403,
            )
            _check(
                grant
                and grant["status"] == "active"
                and grant["kind"] == "file"
                and grant["digest"] == data.get("digest")
                and grant["path"].endswith(".csv"),
                "请核对授权的 CSV 版本。",
            )
            _check(
                not any(
                    p["grant_id"] == grant["id"]
                    for p in self.db.decision_events("learning_grant")
                ),
                "该来源已授权。",
            )
            return self._put(
                "learning_grant",
                dict(
                    id=uuid4().hex,
                    status="active",
                    grant_id=grant["id"],
                    digest=grant["digest"],
                    revision=grant["revision"],
                    expires=grant["expires"],
                    at=now,
                ),
            )
        if action in ("develop_methods", "transfer_method"):
            _check(policy["learning"] and state["training"], "请先开启方法练习。", 403)
            _check(
                ("transfer" if action == "transfer_method" else "skills")
                not in policy["disabled"],
                "对应练习已停用。",
                403,
            )
            if action == "transfer_method":
                skill = next(
                    (
                        s
                        for s in skill_view(self.db, now, self.s.verifier)[
                            "skill_versions"
                        ]
                        if s["id"] == data.get("skill_id")
                        and s["status"] in ("pending", "previewed", "active")
                    ),
                    None,
                )
                _check(
                    skill and data.get("metric") in DOMAINS,
                    "月报原方法或目标领域不可用。",
                )
                return self.train(now, donor=skill, target=data["metric"])
            return self.train(now)
        goal = self.s._goal(session, data.get("goal_id"))
        p = self.s._pending(data, goal, now)
        versions, issue = (
            self.s.manager.decision_versions(goal)
            if goal.current
            else ({}, "目标已结束。")
        )
        _check(
            goal.revision == p["plan_revision"]
            and not goal.inflight
            and not issue
            and goal.status in ("active", "blocked")
            and versions == p["versions"],
            "计划已更新，请重新预演。",
        )
        facts = self.s.active(goal.goal_id, now)
        _check(
            [f["id"] for f in facts] == p["fact_ids"]
            and not self.s._blocked(goal.goal_id)
            and not any(
                f["state"] in ("expired", "conflict")
                for f in self.facts_at(self.db, now, goal.goal_id)
            ),
            "观察已失效或有冲突，请重新预演。",
        )
        if action == "simulate_plan":
            _check(
                policy["planning"]
                and p.get("allow_simulation")
                and "simulation" not in policy["disabled"],
                "请开启分层预演并刷新。",
                403,
            )
            current = dict(
                p,
                resources=resources(
                    self.s.manager,
                    goal,
                    self.s.panel._model(),
                    p["minutes"],
                    p["forecast"],
                ),
            )
            row = simulate(current, now)
            previous = next(
                (
                    s
                    for s in self.db.decision_events("simulation")
                    if s["preview_id"] == p["id"] and s["basis"] == row["basis"]
                ),
                None,
            )
            return previous or self._put("simulation", row)
        _check(
            policy["learning"]
            and state["training"]
            and "evolution" not in policy["disabled"],
            "方法练习已关闭。",
            403,
        )
        if action == "propose_method_trial":
            scope = TrialScope.model_validate(
                {k: data.get(k) for k in TrialScope.model_fields}
            )
            m = self.db.decision_event("method", scope.method_version)
            _check(m and _valid(m) and m["status"] == "shadow", "候选未通过复验。")
            _check(
                ("transfer" if m["transfer_from"] else "skills")
                not in policy["disabled"],
                "方法已关闭。",
                403,
            )
            rows = self._target(goal, m, facts)
            _check(
                rows and execute(m["steps"], m["metric"], rows),
                "需要独立目标的唯一版本对。",
            )
            _check(
                not any(
                    t["goal_id"] == goal.goal_id
                    and t["status"] in ("active", "pending")
                    for t in self.db.decision_events("method_trial")
                ),
                "请先停止已有试用。",
            )
            row = dict(
                **scope.model_dump(),
                id=uuid4().hex,
                goal_id=goal.goal_id,
                plan_revision=goal.revision,
                preview_id=p["id"],
                snapshot_id=p["snapshot_id"],
                created=now,
                status="pending",
                parents=[m["id"]],
                fact_ids=[r["id"] for r in rows],
                approve_by=min(now + 600, p["expires"]),
                remaining=0,
                uses=[],
            )
            row["digest"] = _trial_digest(row)
            return self._put("method_trial", row)
        row = self.db.decision_event("method_trial", data["trial_id"])
        _check(
            row
            and row["status"] == "pending"
            and row["preview_id"] == p["id"]
            and data.get("approved") is True
            and row["digest"] == data.get("digest") == _trial_digest(row),
            "请核对本次试用的编号、范围和期限。",
        )
        m = self.db.decision_event("method", row["method_version"])
        _check(
            m
            and m["status"] == "shadow"
            and _valid(m)
            and self._target(goal, m, facts),
            "方法已暂停或不再适用。",
        )
        row.update(
            status="active",
            approved_at=now,
            remaining=row["max_uses"],
            expires=now + row["valid_days"] * 86400,
        )
        return self._put("method_trial", row)

    def _support(self, now):
        # Recompute the legacy converter and canonical comparison over consented versions.
        # A source can supply only one independent failure per metric.
        groups = defaultdict(list)
        seen = defaultdict(set)
        rows = [r for r in self.facts_at(self.db, now) if r["state"] == "active"]
        for p in self.db.decision_events("learning_grant"):
            packet = [
                r
                for r in rows
                if r.get("grant_id") == p["grant_id"]
                and r.get("source_digest") == p["digest"]
                and "replaced_at" not in r
                and r["expires"] > now
            ]
            for metric in DOMAINS:
                case = [r for r in packet if r["metric"] == metric]
                if independent(metric, case) is not True:
                    continue
                outcome = execute(compile_recipe(metric), metric, case)
                if not outcome or not outcome["matched"] or outcome["old_matched"]:
                    continue
                root = case[0]["goal_id"]
                keys = {
                    ("goal", root),
                    ("source", p["digest"]),
                    ("subject", case[0]["subject"].split("/", 1)[0]),
                }
                if keys & seen[metric]:
                    continue
                seen[metric].update(keys)
                groups[metric].append((p["id"], [r["id"] for r in case]))
        return groups

    def train(self, now, *, donor=None, target="", idle=lambda: True):
        transfer = donor["id"] if donor else ""
        self.reconcile(now)
        groups = self._support(now)
        previous = self.db.decision_events("method")
        count = 0
        for metric, support in sorted(groups.items(), key=lambda pair: -len(pair[1])):
            if len(support) < 3 or target and metric != target:
                continue
            if not idle():
                return dict(status="deferred", created=count)
            parents = [p for p, _ in support] + ([transfer] if transfer else [])
            steps = remap(donor, metric) if donor else compile_recipe(metric)
            ids = [i for _, rows in support for i in rows]
            # A new night or request ID is not new evidence for a rejected version.
            if any(
                m["metric"] == metric
                and m["steps"] == steps
                and m["version"] == _VERSION
                and (m["status"] == "shadow" or set(ids) <= set(m["fact_ids"]))
                for m in previous
            ):
                continue
            seed = int(fingerprint(ids)[:6], 16)
            scores = results([exam_unit(steps, metric, i, seed) for i in range(12)])
            if transfer and scores["passed"] - scores["local"] < 3:
                scores["valid"] = False
            m = dict(
                version=_VERSION,
                metric=metric,
                steps=steps,
                parents=parents,
                fact_ids=ids,
                created=now,
                scores=scores,
                transfer_from=transfer,
                previous="standard",
                support=len(support),
                status="shadow" if scores["valid"] else "quarantined",
                day_index=0,
                due=date.fromtimestamp(now).toordinal() + 1,
                hint="先核对版本与唯一身份，再按单位定点换算。只读核对，不改动原件。",
            )
            m["id"] = _id(m)
            self._put("method", m)
            count += 1
        return dict(status="screened" if count else "insufficient", created=count)

    def practice(self, night, now, idle):
        start = monotonic()
        if (
            "skills" not in self.policy()["disabled"]
            and self.train(now, idle=idle)["status"] == "deferred"
        ):
            return False
        if "curriculum" in self.policy()["disabled"]:
            return True
        today = date.fromtimestamp(now).toordinal()
        methods = sorted(
            self.db.decision_events("method"), key=lambda m: (m["due"], -m["support"])
        )
        for m in methods:
            if m["status"] != "shadow" or m["due"] > today or not _valid(m):
                continue
            key = fingerprint([m["id"], night])
            row = self.db.decision_event("lesson", key) or dict(
                id=key,
                night=night,
                parents=[m["id"]],
                due=m["due"],
                late_days=today - m["due"],
                units=[],
                status="deferred",
                metric=m["metric"],
            )
            if row["status"] != "deferred":
                continue
            while len(row["units"]) < 12:
                if not idle() or monotonic() - start >= 1200:
                    self._put("lesson", row)
                    return False
                row["units"].append(
                    exam_unit(
                        m["steps"], m["metric"], len(row["units"]), int(key[:6], 16)
                    )
                )
            score = results(row.pop("units"))
            row.update(
                status="passed" if score["valid"] else "failed",
                scores=score,
                evaluated=70,
            )
            self._put("lesson", row)
            if not score["valid"]:
                m.update(status="paused", day_index=0, due=today + 1)
                for t in self.db.decision_events("method_trial"):
                    if t["method_version"] == m["id"] and t["status"] in (
                        "pending",
                        "active",
                    ):
                        self._stop(t, now, "复测发现退化。")
            else:
                index = m["day_index"] + 1
                gap = (
                    _INTERVALS[index] - _INTERVALS[index - 1]
                    if index < len(_INTERVALS)
                    else 14
                )
                m.update(day_index=index, due=today + gap)
            self._put("method", m)
        return True

    def enrich(self, goal, facts, group, result, now):
        policy = self.policy()
        if not any(policy[k] for k in ("planning", "team", "adaptive", "learning")):
            return
        active = [
            r for r in facts if r["state"] == "active" and r["goal_id"] == goal.goal_id
        ]
        f = forecast(
            goal,
            active,
            group,
            []
            if "forecast" in policy["disabled"]
            else self.db.decision_events("preview"),
        )
        budget = resources(
            self.s.manager, goal, self.s.panel._model(), result["minutes"], f
        )
        result.update(forecast=f, resources=budget)
        budget["enforced"] = policy["adaptive"] or policy["team"]
        if policy["adaptive"] and budget["blocked"] and result["selected"] == "inspect":
            b = result["branches"]
            b["options"] = [o for o in b["options"] if o["key"] != "inspect"]
            if b["selected"] == "inspect":
                b["selected"] = "wait"
            b["unavailable"].append(
                dict(key="inspect", label="按原计划执行一步", reason=budget["blocked"])
            )
            result.update(selected="wait", advice=budget["blocked"])
            result["options"][0].update(eligible=False, reason=budget["blocked"])
        if policy["team"]:
            result["roles"] = team_plan(active, f, budget)
        elif policy["adaptive"]:
            result["roles"] = (
                ["主张核对", "替代解释", "反例核查"]
                if budget["optional_calls"] >= 3
                else []
            )
        if policy["planning"] and "simulation" not in policy["disabled"]:
            result["allow_simulation"] = True
        if policy["planning"] and "hierarchy" not in policy["disabled"]:
            result["hierarchy"] = hierarchy(goal, result, result["snapshot_id"])
        if (
            not policy["learning"]
            or "evolution" in policy["disabled"]
            or result["selected"] == "wait"
        ):
            return
        for t in self.db.decision_events("method_trial"):
            if t["status"] != "active" or t["goal_id"] != goal.goal_id:
                continue
            m = self.db.decision_event("method", t["method_version"])
            if ("transfer" if m["transfer_from"] else "skills") in policy["disabled"]:
                self._stop(t, now, "方法已停用。")
                continue
            rows = self._target(goal, m, active)
            if (
                t["plan_revision"] != goal.revision
                or t["snapshot_id"] != result["snapshot_id"]
                or t["fact_ids"] != [r["id"] for r in rows]
                or not rows
                or not _valid(m)
                or m["status"] != "shadow"
            ):
                self._stop(t, now, "计划或输入已变更。")
                continue
            check = execute(m["steps"], m["metric"], rows)
            expected = independent(
                m["metric"], rows, mapping=bool(m.get("transfer_from"))
            )
            failed = expected is None or not check or check["matched"] != expected
            status = "failed" if failed else "verified" if expected else "mismatch"
            result["method_check"] = dict(
                method_version=m["id"],
                status=status,
                metric=m["metric"],
                read_only=True,
                identities=check.get("identities", 1) if check else 0,
                baseline_matched=check.get("old_matched") if check else None,
            )
            t["uses"].append(
                dict(preview_id=result["id"], status=status, at=now, model_calls=0)
            )
            t["remaining"] -= 1
            if failed and (m.get("transfer_from") or check and check["matched"]):
                m["status"] = "paused"
                self._put("method", m)
                self._stop(t, now, "独立核对发现关键退化。")
            elif len(t["uses"]) >= 2 and all(
                u["status"] == "failed" for u in t["uses"][-2:]
            ):
                m["status"] = "paused"
                self._put("method", m)
                self._stop(t, now, "连续两次核对失败。")
            elif not t["remaining"]:
                self._stop(t, now, "次数已用完。")
            else:
                self._put("method_trial", t)

    def bind_specialist(self, ticket):
        """Record the actual route before the first specialist call, once per approved run."""
        session = ticket.session_id
        if not session or not ticket.acceptance_generation:
            return
        with self.db.decision_scope(
            self.s.manager.project, session, ticket.acceptance_generation
        ):
            if (
                not any(self.policy().values())
                or "forecast" in self.policy()["disabled"]
            ):
                return
            rows = self.db.decision_events("preview")
            p = next(
                (
                    p
                    for p in rows
                    if p.get("run_id") == ticket.request_id
                    and p["status"] == "submitted"
                ),
                None,
            )
            if (
                not p
                or "forecast" not in p
                or "dispatch_forecast" in p
                or p.get("invalidated")
            ):
                return
            config = ticket.organ_config.to_dict() if ticket.organ_config else {}
            version = fingerprint(
                [
                    ticket.organ_id,
                    config,
                    ticket.restricted_tools,
                    ticket.expected_result,
                ]
            )
            key = dict(
                p["forecast"]["group"],
                specialist=ticket.organ_id,
                specialist_version=version,
            )
            p["dispatch_forecast"] = estimate(key, rows, field="dispatch_forecast")
            p["predicted_at"] = self.s.clock()
            self._put("preview", p)

    def preflight(self, goal, p):
        if self.policy()["adaptive"]:
            _check(p.get("forecast"), "预算策略已变更，请重新预演。")
            budget = resources(
                self.s.manager, goal, self.s.panel._model(), p["minutes"], p["forecast"]
            )
            _check(not budget["blocked"], budget["blocked"])
