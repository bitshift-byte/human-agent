"""Explicit, single-use approvals for fixed offline trials. No run can dispatch a goal."""

import time
from math import ceil
from uuid import uuid4

from human_agent.contracts import TrialProposal, TrialRound
from human_agent.ports import CognitionJournal, TrialRunner

from .branches import fingerprint
from .reasoning import analyze
from .recipes import independent
from .forecasts import mandatory_seconds

_SECONDS = 15
_ACTIVE = {"queued", "running", "stopping", "cleanup_pending"}
_UNAVAILABLE = "请启动本机 Linux Docker 并准备 python:3.13-slim 镜像，或先复算已有记录。"
_DESIGNS = {
    "amount_unit": (
        "金额单位与重复记录对照",
        "固定版本对和订单，分别改变换算规则和记录数量。用生成的 120 元样本检验缩小百倍和重复求和，两项可以同时成立。",
        "若切换规则仍未恢复金额，停止归因。重复行翻倍只能证明按行求和，合法分次支付必须保留。",
    ),
    "factorial": (
        "订单查询算法与批量大小对照",
        "先复算四组已有记录。隔离副本用生成的请求比较索引和逐行查找，测量键查找次数，不访问线上。",
        "固定表和请求顺序，两档批量下若键查找次数相同，则不支持算法差异。",
    ),
    "report_order": (
        "月报地区换序对照",
        "在脱敏副本中交换地区行序，比较按行号和地区键定位的错引数。",
        "固定地区与数值关系。若换序后行号定位仍正确，则不支持行序影响。",
    ),
}


class TrialError(ValueError):
    def __init__(self, message, code=409):
        super().__init__(message)
        self.code = code


def _inputs(proposal, facts):
    fact = next((f for f in facts if f["id"] == proposal.fact_id and f["state"] == "active"), None)
    if not fact:
        raise TrialError("实验所选记录已失效、存在冲突或不属于本目标。")
    if proposal.template == "amount_unit":
        rows = [r for r in facts if r.get("grant_id")==fact.get("grant_id") and
                r["metric"]=="amount" and r["state"]!="superseded"]
        if (fact["origin"]!="file" or not fact.get("grant_id") or fact not in rows
                or any(r["state"]!="active" for r in rows) or independent("amount",rows) is not True
                or {r["unit"] for r in rows}!={"元","分"}):
            raise TrialError("需要同一获准文件中唯一、等值的 v1 分与 v2 元记录。请核对订单号、期间和支付编号。")
        return rows, {"amount_test":1}
    if proposal.template == "factorial":
        study = fact.get("study")
        if (
            fact.get("origin") != "user"
            or fact["metric"].casefold() != "p95"
            or not study
            or not analyze(study).get("effects")
        ):
            raise TrialError("请选择 P95 指标并提供同条件、无漂移与异常的四组对照，每组至少三轮。")
        if not all(1 <= n <= 10000 and int(n) == n for n in study["loads"]):
            raise TrialError("副本仅支持 1 到 10000 的整数批量。")
        return [fact], {"loads": list(map(int, study["loads"]))}

    if fact.get("origin") != "file" or not fact.get("grant_id") or fact["metric"] != "本月销售额":
        raise TrialError("请在已授权月报中选择本月销售额。")
    rows = sorted(
        (
            f
            for f in facts
            if f.get("grant_id") == fact["grant_id"]
            and f["metric"] == fact["metric"]
            and f["state"] != "superseded"
        ),
        key=lambda f: f["line"],
    )
    fields = ("source_digest", "context", "unit", "start", "end")
    if (
        not 2 <= len(rows) <= 100
        or len({f["subject"] for f in rows}) != len(rows)
        or len({f["line"] for f in rows}) != len(rows)
        or any(f["state"] != "active" or any(f[k] != fact[k] for k in fields) for f in rows)
    ):
        raise TrialError("请提供同一版本、时段和单位下至少两个不同地区的唯一记录。")
    # Preserve equality and row order without exporting labels or amounts to Docker.
    codes = {}
    return rows, {"rows": [[i, codes.setdefault(f["value"], i)] for i, f in enumerate(rows)]}


def _expectations(inputs):
    if "amount_test" in inputs:
        return 12000, 6, [120,12000,240,24000]
    if "rows" in inputs:
        n = len(inputs["rows"])
        return n, 4 * n, [0, 0, n - n % 2, 0]
    low, high = inputs["loads"]

    def scans(count):
        return sum((index * 29 + 17) % 128 + 1 for index in range(count))

    return 32, 2 * (low + high), [low, scans(low), high, scans(high)]


def _check_rounds(trial, inputs, response, study):
    """Independent host assertions. A partial, inconsistent or failed run is never evidence."""
    baseline, checks, expected = _expectations(inputs)
    for n, raw in enumerate(response["rounds"]):
        row = TrialRound.model_validate(raw).model_dump()
        trial["rounds"].append(row)
        if "amount_test" in inputs and row["control"]!=baseline:
            raise TrialError("旧版金额不一致。")
        if abs(row["control"] - baseline) > 0.05 * baseline:
            raise TrialError("基准漂移超过 5%，暂停判定。")
        if row["failures"]:
            raise TrialError("请求校验失败，暂停判定。")
        order = [0, 1, 3, 2] if n % 2 == 0 else [2, 3, 1, 0]
        if (row["round"], row["order"], row["checks"], row["values"]) != (n + 1, order, checks, expected):
            raise TrialError("轮次、请求数或独立断言不一致。")
    if response.get("reason") or len(trial["rounds"]) != 3:
        raise TrialError(response.get("reason") or "未收到三轮完整回执。")
    if "amount_test" in inputs:
        return dict(level="isolated", values=expected, unit="分", recalculation=None,
                    summary="三轮合成对照均为 1.20、120.00、2.40、240.00 元。旧转换缩小百倍，重复行使总额翻倍。"
                            "分次支付 70 与 50 元均保留。实际去重仍需支付唯一键，不改写业务数据。")
    if study:
        recalculated = analyze(study)
        summary = (
            f"三轮隔离副本中，索引与逐行查找的键查找次数分别为低档 {expected[0]} 和 {expected[1]}、"
            f"高档 {expected[2]} 和 {expected[3]}。仅适用于生成的请求，不能判断线上时延原因。"
        )
    else:
        recalculated = None
        summary = f"三轮倒序后，按原行号每轮错引 {expected[2]} 处，按地区键均为 0。仅适用于本月报副本。"
    return {"level": "isolated", "summary": summary, "values": expected, "recalculation": recalculated}


class Trials:
    """Caller owns the transaction for change/view. External execution never holds a journal lock."""

    def __init__(self, manager, runner: TrialRunner | None, *, clock, facts_at, refresh=None):
        self.manager = manager
        self.db: CognitionJournal = manager.history
        self.runner = runner
        self.clock = clock
        self.facts_at = facts_at
        self.refresh = refresh or (lambda session, now: None)

    def _scope(self, session, generation):
        return self.db.decision_scope(self.manager.project, session, generation)

    def _save(self, trial):
        self.db.put_decision("trial", trial["id"], trial)
        return trial

    def _read(self, key):
        t = self.db.decision_event("trial", key) if isinstance(key, str) else None
        if not t:
            raise TrialError("找不到当前会话的实验。", 404)
        return t

    def used_seconds(self, goal_id, *, exclude=""):
        return sum(
            t["reserved_seconds"] + t["elapsed_seconds"]
            for t in self.db.decision_events("trial")
            if t["goal_id"] == goal_id and t["id"] != exclude
        )

    def _bind(self, session, t, now):
        if not (self.db.decision_event("settings", "current") or {}).get("enabled"):
            raise TrialError("请先启用本会话的决策预演。", 403)
        goal = next((g for g in self.manager.list(session) if g.goal_id == t["goal_id"]), None)
        if (
            not goal
            or goal.inflight
            or not goal.current
            or goal.status not in ("active", "blocked")
            or type(t["plan_revision"]) is not int
            or goal.revision != t["plan_revision"]
        ):
            raise TrialError("目标或计划已发生变化，请重新生成实验单。")
        versions, issue = self.manager.decision_versions(goal)
        if issue:
            raise TrialError(issue)
        facts = [f for f in self.facts_at(self.db, now, goal.goal_id) if f["goal_id"] == goal.goal_id]
        policy = self.db.decision_event("development","current") or {}
        if (t.get("auto") or t["template"]=="amount_unit") and (
            not policy.get("planning") or "experiments" in policy.get("disabled",[])):
            raise TrialError("请启用分层预演。",403)
        proposal = TrialProposal(template=t["template"], fact_id=t["fact_id"])
        rows, inputs = _inputs(proposal, facts)
        grant_revision = None
        if grant_id := rows[0].get("grant_id"):
            grant = self.db.decision_event("source_grant", grant_id)
            if (
                not grant
                or grant["status"] != "active"
                or grant["expires"] <= now
                or grant["goal_id"] != goal.goal_id
                or grant["digest"] != rows[0]["source_digest"]
                or grant["purpose"] != "observe"
            ):
                raise TrialError("来源许可失效，请重新核对。")
            grant_revision = grant["revision"]
        if "seconds" in goal.budget:
            model = self.db.model_usage(self.manager.project, session, goal.goal_id)
            model_ms = model["elapsed_ms"] - model.get("trial_ms", 0)
            used = self.used_seconds(goal.goal_id, exclude=t["id"]) + model_ms / 1000
            reserve = mandatory_seconds(goal) if policy.get("adaptive") else 0
            if model["unknown"] or used + _SECONDS + reserve > goal.budget["seconds"]:
                raise TrialError("本目标剩余时间不足或有未结算用量。")
        binding = fingerprint(
            [
                t["id"],
                goal.goal_id,
                goal.revision,
                goal.current.step_key,
                versions,
                goal.budget,
                proposal.model_dump(),
                [(r["id"], r["version"]) for r in rows],
                grant_revision,
                inputs,
                t["environment"],
                _SECONDS,
                t["expires"],
                _DESIGNS[t["template"]],
                *([t["design"]] if t.get("auto") else []),
            ]
        )
        if t.get("snapshot_id") and (
            binding != t["snapshot_id"]
            or t.get("invalidated")
            or t["expires"] <= now
            or t["max_seconds"] != _SECONDS
            or t["image"] != t["environment"]["image"]
            or t["script_digest"] != t["environment"]["script_digest"]
            or t["fact_ids"] != [row["id"] for row in rows]
            or t["input_digest"] != fingerprint(inputs)
        ):
            raise TrialError("实验单已过期、授权已撤回或输入版本已更改。")
        return binding, rows, inputs

    def _propose(self, session, data, now):
        if not self.runner:
            raise TrialError(_UNAVAILABLE)
        automatic = data.get("template")=="auto"
        if automatic:
            facts = [f for f in self.facts_at(self.db, now, data["goal_id"]) if f["goal_id"]==data["goal_id"]]
            options = []
            for key in _DESIGNS:
                candidate = TrialProposal(template=key,fact_id=data.get("fact_id"))
                try:
                    rows, inputs = _inputs(candidate,facts)
                except TrialError:
                    continue
                _,work,expected = _expectations(inputs)
                if len(set(expected))>1:
                    options.append((work,key,candidate,expected))
            if not options:
                raise TrialError("当前材料无法区分两种解释，已停止。请补充版本、对照或唯一标识。")
            work,key,proposal,expected = min(options)
        else:
            proposal = TrialProposal.model_validate({k: data.get(k) for k in TrialProposal.model_fields})
        title, summary, refute = _DESIGNS[proposal.template]
        t = dict(
            id=uuid4().hex,
            **proposal.model_dump(),
            goal_id=data["goal_id"],
            plan_revision=data["plan_revision"],
            status="proposed",
            created=now,
            expires=now + 900,
            title=title,
            summary=summary,
            refute=refute,
            max_seconds=_SECONDS,
            max_cents=0,
            reserved_seconds=0,
            elapsed_seconds=0,
            cleanup="none",
            rounds=[],
            stop="超时、任一请求校验失败或基准漂移超过 5% 即停止。",
            environment={},
        )
        if automatic:
            t.update(auto=True,design=dict(work=work,expected=expected,alternatives=len(options),
                     rationale="只比较能区分原因的只读方案，优先选择检查量最小的一组。"))
        self._bind(session, t, now)  # No Docker access when inputs are insufficient.
        try:
            env = self.runner.environment()
        except (ValueError, OSError) as exc:
            raise TrialError(_UNAVAILABLE) from exc
        t.update(environment=env, image=env["image"], script_digest=env["script_digest"])
        snapshot_id, rows, inputs = self._bind(session, t, now)
        t.update(snapshot_id=snapshot_id, fact_ids=[f["id"] for f in rows], input_digest=fingerprint(inputs))
        if rows[0].get("grant_id"):
            t["grant_id"] = rows[0]["grant_id"]
        return self._save(t)

    def change(self, session, action, data, now):
        allowed = {"goal_id", "plan_revision", "session_id", "request_id", "generation"}
        allowed.update({"template", "fact_id"} if action == "propose_trial" else {"trial_id", "snapshot_id"})
        if data.keys() - allowed:
            raise TrialError("只能选择已登记的实验模板和输入。", 400)
        if action != "cancel_trial":
            self.refresh(session, now)
        if action == "propose_trial":
            return self._propose(session, data, now)
        t = self._read(data.get("trial_id"))
        if type(data.get("plan_revision")) is not int or any(
            t[k] != data.get(k) for k in ("goal_id", "plan_revision", "snapshot_id")
        ):
            raise TrialError("实验版本不一致。")
        if action == "cancel_trial":
            if t["status"] in ("proposed", "queued"):
                t.update(status="cancelled", reserved_seconds=0, summary="未执行，已取消。")
            elif t["status"] in _ACTIVE:
                t.update(status="stopping", summary="正在终止实验并核对清理结果。")
            return self._save(t)
        if action != "start_trial" or t["status"] != "proposed":
            raise TrialError("实验已提交、取消或失效。")
        self._bind(session, t, now)
        if any(row["status"] in _ACTIVE for row in self.db.decision_events("trial")):
            raise TrialError("当前会话已有实验在执行或等待清理。")
        t.update(status="queued", approved_at=now, reserved_seconds=_SECONDS)
        return self._save(t)

    def _withdraw(self, t):
        t.update(invalidated=True, summary="依据已撤回或变更，实验结果不可用。")
        t.pop("result", None)
        t.pop("input_digest", None)
        t.pop("output_digest", None)
        t["rounds"] = []
        if t["status"] in ("running", "stopping", "cleanup_pending"):
            t["status"] = "stopping"
        else:
            t.update(status="stale", reserved_seconds=0)
        self._save(t)

    def view(self, session, now):
        result = []
        trials = self.db.decision_events("trial")
        if not trials:
            return result
        active = {f["id"] for f in self.facts_at(self.db, now) if f["state"] == "active"}
        for t in reversed(trials):
            if t["status"] in ("failed", "completed") and not active.issuperset(t["fact_ids"]):
                self._withdraw(t)
            if t["status"] == "proposed":
                try:
                    self._bind(session, t, now)
                except TrialError as exc:
                    t.update(status="expired" if now >= t["expires"] else "stale", summary=str(exc))
                    self._save(t)
            result.append(t)
        return result

    def invalidate(self, fact_id="", *, goal_id=""):
        """A withdrawal removes all derived observations, even after a completed run."""
        trials = self.db.decision_events("trial")
        if not trials:
            return
        active = set()
        if goal_id and not fact_id:
            # New evidence in the same goal must not discard an independent pending choice.
            active = {
                f["id"] for f in self.facts_at(self.db, int(self.clock()), goal_id) if f["state"] == "active"
            }
        for t in trials:
            if (goal_id and t["goal_id"] != goal_id) or (fact_id and fact_id not in t["fact_ids"]):
                continue
            if not fact_id:
                if goal_id and active.issuperset(t["fact_ids"]):
                    continue
                if not goal_id and t["status"] not in _ACTIVE | {"proposed"}:
                    continue
            self._withdraw(t)

    def _cleanup(self, trial):
        try:
            return bool(self.runner and self.runner.cleanup(trial))
        except (OSError, ValueError, RuntimeError):
            # A lost engine response is not proof of deletion. Keep the hold and allow reconciliation.
            return False

    def execute(self, session, generation, trial_id):
        """Claim a committed intent once. A lost response must never create a second container."""
        with self._scope(session, generation):
            now = int(self.clock())
            self.refresh(session, now)
            t = self._read(trial_id)
            if t["status"] != "queued":
                return t
            try:
                _, rows, inputs = self._bind(session, t, now)
                if not self.runner:
                    raise TrialError(_UNAVAILABLE)
            except TrialError as exc:
                t.update(status="stale", reserved_seconds=0, summary=str(exc))
                return self._save(t)
            t.update(status="running", started_at=self.clock(), cleanup="pending")
            self._save(t)

        def authorized():
            with self._scope(session, generation):
                now = int(self.clock())
                self.refresh(session, now)
                current = self._read(trial_id)
                if current["status"] != "running":
                    return False
                self._bind(session, current, now)
                return True

        start = time.monotonic()
        try:
            response = self.runner.run(t, inputs, authorized)
        except TrialError as exc:
            response = {"rounds": [], "reason": str(exc)}
        except (OSError, ValueError, RuntimeError):
            # Engine exceptions may contain system paths and argv. Store no raw diagnostics.
            response = {"rounds": [], "reason": _UNAVAILABLE}
        finally:
            elapsed = max(1, ceil(time.monotonic() - start))
            cleaned = self._cleanup(t)
        with self._scope(session, generation):
            now = int(self.clock())
            self.refresh(session, now)
            t = self._read(trial_id)
            if t["status"] not in ("running", "stopping"):
                return t
            if not cleaned:
                t.update(status="cleanup_pending", summary="清理尚未确认，请恢复 Docker 后重试清理。")
                return self._save(t)
            t.update(cleanup="verified", finished_at=now, elapsed_seconds=elapsed, reserved_seconds=0)
            if t["status"] == "stopping":
                t.update(status="cancelled", summary="实验已停止，容器已清理。")
                return self._save(t)
            try:
                self._bind(session, t, now)
            except TrialError as exc:
                t.update(status="stale", summary=str(exc))
                return self._save(t)
            try:
                result = _check_rounds(t, inputs, response, rows[0].get("study"))
                if elapsed > _SECONDS:
                    raise TrialError("运行超时，结果不能采纳。")
                t.update(status="completed", summary=result["summary"], result=result)
            except TrialError as exc:
                t.update(status="failed", summary=str(exc))
            except (ValueError, KeyError, TypeError):
                t.update(status="failed", summary="实验回执未通过校验。")
            t["output_digest"] = fingerprint(t["rounds"])
            return self._save(t)

    def cancel(self, session, generation, trial_id):
        """Called after the stop intent commits, including retries of an unverified cleanup."""
        with self._scope(session, generation):
            t = self._read(trial_id)
            if t["status"] not in ("stopping", "cleanup_pending"):
                return t
        cleaned = self._cleanup(t)
        with self._scope(session, generation):
            t = self._read(trial_id)
            if t["status"] not in ("stopping", "cleanup_pending"):
                return t
            if cleaned:
                elapsed = max(1, min(_SECONDS, ceil(self.clock() - t["started_at"])))
                t.update(
                    status="cancelled",
                    reserved_seconds=0,
                    elapsed_seconds=elapsed,
                    finished_at=int(self.clock()),
                    summary="实验已停止，容器已清理。",
                    cleanup="verified",
                )
            else:
                t.update(status="cleanup_pending", summary="清理尚未确认，请恢复 Docker 后重试清理。")
            return self._save(t)

    def recover(self, session, generation):
        """Startup only. Recheck queued work, reconcile in-flight attempts without rerunning them."""
        with self._scope(session, generation):
            pending = []
            for t in self.db.decision_events("trial"):
                if t["status"] not in _ACTIVE:
                    continue
                if t["status"] == "running":
                    t.update(status="stopping", summary="原执行状态不明，暂停采纳并核对容器。")
                    self._save(t)
                pending.append(t)
        for t in pending:
            method = self.execute if t["status"] == "queued" else self.cancel
            method(session, generation, t["id"])
