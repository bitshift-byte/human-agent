"""Compute a read-only impact preview from approved paths. Never infer a new source."""

from hashlib import sha256
import json

from human_agent.contracts import LongTermGoal
from human_agent.ports import AcceptancePort


def validate_dependencies(steps):
    outputs = {step.artifact: i for i, step in enumerate(steps) if step.artifact}
    for i, step in enumerate(steps):
        for source in step.requirements.get("sources", ()):
            if outputs.get(source["path"], -1) >= i:
                raise ValueError("前置文件必须由更早的步骤生成，请消除循环或调整顺序。")


def preview(goal: LongTermGoal, verifier: AcceptancePort, *, review=None, usage=None) -> dict:
    """The order is already topological. A producer's invalidation reaches all descendants."""
    redo, reuse, blocked, reasons, changed, versions = [], [], [], [], set(), {}
    for n, step in enumerate(goal.steps, 1):
        spec = step.requirements
        why = []
        for source in spec.get("sources", ()):
            if owner := source.get("producer"):
                if owner in changed:
                    why.append("依赖更新的前置步骤")
                continue
            path = source["path"]
            if path not in versions:
                versions[path] = verifier.digest(path)
            if versions[path] != source.get("digest", ""):
                why.append(f"{path} 的版本已变化")
                if not versions[path]:
                    blocked.append(f"请补齐 {path}。")
        if step.status == "done":
            if review and (rule := step.audit.get("rule")):
                current = review.history.report_rule(review.project, goal.session_id)
                versions["rule:" + step.step_key] = current.get("id", "")
                if current != rule or "learning" in review.disabled:
                    why.append("原月报偏好已变化")
            if review and (method := step.audit.get("method", {})).get("selected"):
                current = review.methods.select(goal.session_id, spec) if review.methods else {}
                versions["method:" + step.step_key] = current.get("selected", "")
                if current.get("selected") != method["selected"] or current.get("version") != method["version"]:
                    why.append("原环比方法已撤回或改版")
            expected = step.audit.get("artifact_digest","")
            # Legacy opaque readback IDs verify a prefix only. They cannot prove a changed dependency.
            if len(expected)==64 and not verifier.matches(step.artifact, expected):
                blocked.append(f"{step.artifact} 已被修改，请先核对或另存，系统不会覆盖。")
                why.append("交付物版本不符")
            if (changed or why) and (len(expected)!=64 or not spec.get("sources")):
                blocked.append(f"第 {n} 步缺少完整依赖或验收凭据，请手动调整。")
                why.append("无法确认独立性")
        if why:
            changed.add(step.step_key)
            redo.append(n)
            reasons.append(f"第 {n} 步 · " + "、".join(dict.fromkeys(why)))
        elif step.status == "done":
            reuse.append(n)
    minimum = sum(1 for i, step in enumerate(goal.steps, 1) if i in redo or step.status != "done")
    if usage and redo:
        spent = dict(
            calls=usage["calls"], tokens=usage["tokens"] + usage["held"], seconds=usage["elapsed_ms"] / 1000
        )
        if "cents" in goal.budget:
            committed = usage.get("committed_micros",usage.get("cost_micros"))
            if committed is None and usage["calls"]:
                blocked.append("历史费用或预留额度未知，请核对账单。")
            if (committed or 0) >= goal.budget["cents"]*10000:
                blocked.append("费用预算已用尽，请先调整预算。")
        if any(cap - spent[k] < (minimum if k == "calls" else 1) for k, cap in goal.budget.items() if k!="cents"):
            blocked.append("剩余预算不足，请先调整预算。")
    key = [goal.goal_id, goal.revision, versions, redo, reuse, blocked]
    digest = sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    return dict(
        redo=redo,
        min_calls=minimum,
        reuse=reuse,
        reasons=reasons,
        blocked=blocked,
        digest=digest,
        versions=versions,
    )


def refresh(goal: LongTermGoal, view: dict) -> None:
    for index in view["redo"]:
        step = goal.steps[index - 1]
        spec = step.requirements
        for src in spec["sources"]:
            src["digest"] = "" if src.get("producer") else view["versions"][src["path"]]
        if step.status == "done" and "previous" in spec:
            spec["previous"] = step.audit["artifact_digest"]
        step.status, step.evidence, step.audit = "ready", "", {}
    goal.status, goal.auto, goal.allow_repair = "active", False, False
