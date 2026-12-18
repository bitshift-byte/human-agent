"""Advisory two-step comparisons. The normal confirmation path remains authoritative."""

import json
from hashlib import sha256
from math import ceil

from human_agent.contracts import HypothesisProposal

from .reasoning import HYPOTHESES


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def hypotheses(goal, facts, proposals=()):
    """Only structured, falsifiable proposals become questions, never executable instructions."""
    if not isinstance(proposals, (tuple, list)) or len(proposals) > 4:
        raise ValueError("每次最多补充四个可验证假设。")
    known = {f["metric"].casefold() for f in facts}
    question = (goal.title + " " + goal.current.instruction).casefold()
    items = []

    def add(cause, metric, control, probe, refute, alternative, requires):
        if any(item["cause"] == cause for item in items):
            return
        missing = [name for name in requires if name.casefold() not in known]
        items.append(
            {
                "goal_id": goal.goal_id,
                "cause": cause,
                "metric": metric,
                "control": control,
                "probe": probe,
                "refute": refute,
                "alternative": alternative,
                "requires": requires,
                "missing": missing,
                "stop": "条件不一致、出现异常或到达上限时停止",
                "max_cents": 0,
                "level": "unknown" if missing else "question",
            }
        )

    for item in proposals:
        hypothesis = HypothesisProposal.model_validate(item)
        if hypothesis.probe == hypothesis.refute or hypothesis.alternative == hypothesis.cause:
            raise ValueError("请提供独立的反证和替代解释。")
        add(**hypothesis.model_dump())

    if any(name in question for name in ("月报", "引文", "销售额", "地区")) or any(
        "销售额" in metric for metric in known
    ):
        add(
            "行序改变",
            "地区引用错误数",
            "固定地区和数值，仅调整行序",
            "按行号和唯一地区键分别定位",
            "换序后原行号定位仍然正确",
            "单位换算错误",
            ["本月销售额"],
        )
        add(
            "同额异地误匹配",
            "地区引用错误数",
            "固定数据与单位，只调换行序",
            "检查同额地区，分别按数值和唯一地区键查找",
            "换序后数值定位仍能稳定选中目标地区",
            "单位换算错误",
            ["本月销售额"],
        )
        add(
            "单位换算",
            "金额差",
            "固定地区与期间，统一单位",
            "比对原值和换算公式",
            "原值换算与引文完全一致",
            "引用行错位",
            ["本月销售额", "换算系数"],
        )

    if "p95" in known or any(word in question for word in ("请求", "负载", "时延", "订单", "p95")):
        for cause, probe, refute in HYPOTHESES:
            add(cause, "P95", "固定区域、请求集和预热条件", probe, refute, "请求大小变化", ["P95"])
        add(
            "请求大小变化",
            "P95",
            "匹配路由、版本、负载和预热",
            "按请求体大小分层比较",
            "同一路由下大小组差值落在预登记等效区间且精度足够",
            "队列拥塞",
            ["请求大小", "路由", "P95"],
        )
    return items


def _dependencies(goal, facts, versions):
    # Only references are retained. Replacing a file must not replay its contents in previews.
    dependencies = {
        "step:" + goal.current.step_key: fingerprint([goal.current.instruction, goal.current.acceptance])
    }
    for step in goal.steps:
        if step.status == "done" and step.audit.get("outcome") == "passed":
            dependencies["done:" + step.step_key] = fingerprint(
                [step.request_id, step.audit.get("artifact_digest")]
            )
    for path, version in versions.items():
        dependencies["file:" + fingerprint(path)] = version
    for fact in facts:
        dependencies["fact:" + fact["id"]] = fact["version"]
    return dependencies


def plan_branches(
    goal,
    facts,
    mode,
    minutes,
    *,
    previous=None,
    trials=(),
    blocked="",
    versions=None,
    proposals=(),
    retry=False,
    impact=None,
):
    """Rank at most three actionable choices plus wait, with estimates kept separate from receipts."""
    active = [f for f in facts if f["state"] == "active" and f["goal_id"] in ("", goal.goal_id)]
    questions = hypotheses(goal, active, proposals)
    impact = impact or {}
    dependencies = _dependencies(goal, active, versions or {})
    for index in impact.get("redo", []):
        dependencies.pop("done:" + goal.steps[index - 1].step_key, None)
    if impact.get("blocked"):
        blocked = blocked or impact["blocked"][0]
    previous = previous or {}
    old = previous.get("dependencies", {})
    retained = [key for key in old if old[key] == dependencies.get(key)]
    invalidated = [key for key in old if key not in retained]
    relevant = [t for t in trials if t["goal_id"] == goal.goal_id]
    reserved = sum(t.get("reserved_seconds", 0) for t in relevant)
    spent = sum(t.get("elapsed_seconds", 0) for t in relevant)
    remaining = max(0, minutes * 60 - ceil(spent + reserved))
    choices = []
    unavailable = []

    def consider(key, label, upper, score, reason, distinguishes=False, **detail):
        reason = blocked or reason or ("剩余时间不足" if upper * 60 > remaining else "")
        if reason:
            unavailable.append({"key": key, "label": label, "reason": reason})
            return
        choices.append(
            dict(
                key=key,
                label=label,
                upper=upper,
                score=score,
                eligible=True,
                reason="",
                distinguishes=distinguishes,
                **detail,
            )
        )

    for option in mode["options"]:
        if option["key"] not in ("replay", "inspect"):
            continue
        consider(
            option["key"],
            option["label"],
            option["upper"],
            option["score"],
            "" if option["eligible"] else option["reason"],
            option["key"] == "replay",
        )

    # Equal inputs and hypotheses constitute a single choice even after repeated previews.
    seen = set()
    for trial in relevant:
        if trial["status"] != "proposed" or trial["plan_revision"] != goal.revision:
            continue
        key = trial["template"]
        if key in seen:
            continue
        seen.add(key)
        upper = ceil(trial["max_seconds"] / 60)
        # Controlled tasks have bounded duration. Existing evidence is cheaper to verify first.
        consider(
            key,
            trial["title"],
            upper,
            4 - upper * 0.25,
            "" if set(trial["fact_ids"]).issubset({f["id"] for f in active}) else "原材料已失效",
            True,
            trial_id=trial["id"],
            requires_confirmation=True,
        )

    choices.sort(key=lambda c: (-c["score"], not c["distinguishes"], c["upper"]))
    gap = blocked or ("" if choices else "请补充可比材料、授权或时间预算。")
    signature = fingerprint([goal.goal_id, goal.revision, dependencies, goal.budget, gap, minutes, questions])
    repeated = previous.get("gap_count", 0) if not retry and previous.get("signature") == signature else 0
    gap_count = repeated + 1 if gap else 0
    for choice in choices[:3]:
        left = remaining - 60 * choice["upper"]
        following = next(
            (c["key"] for c in choices if c["key"] != choice["key"] and c["upper"] * 60 <= left), "wait"
        )
        choice["forecast"] = {"matched": following, "mismatch": "wait", "remaining_seconds": left}
    wait = {"key": "wait", "label": "等待或提问", "eligible": True, "score": None, "upper": 0, "reason": gap}
    return {
        "shadow": True,
        "selected": choices[0]["key"] if choices else "wait",
        "options": choices[:3] + [wait],
        "unavailable": unavailable,
        "hypotheses": questions,
        "dependencies": dependencies,
        "retained": retained,
        "redo_steps": impact.get("redo", []),
        "reused_steps": impact.get("reuse", []),
        "step_reasons": impact.get("reasons", []),
        "invalidated": invalidated,
        "changed": [k for k in dependencies if k not in retained],
        "gap": gap,
        "gap_count": gap_count,
        "paused": gap_count >= 2,
        "signature": signature,
        "spent_seconds": spent,
        "reserved_seconds": reserved,
        "remaining_seconds": remaining,
    }
