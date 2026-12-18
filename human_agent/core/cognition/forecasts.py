"""Read-only views of bitemporal evidence, forecast calibration and bounded alternatives."""

from collections import defaultdict
from uuid import uuid4

from .reasoning import calibrate
from .sources import fingerprint


def world(facts, goals):
    """Keep sources separate in storage. Collapse equal claims only within one scope."""
    groups, values = defaultdict(list), defaultdict(set)
    fields = ("goal_id", "subject", "context", "metric", "start", "end")
    for f in facts:
        if f["state"] in ("active", "conflict"):
            key = tuple(f[k] for k in fields)
            value = (f["unit"], f["value"])
            groups[key, value].append(f["id"])
            values[key].add(value)
    claims = [
        dict(
            fact_ids=ids,
            state="conflict" if len(values[key]) > 1 else "active",
            **dict(zip(fields, key)),
            unit=value[0],
            value=value[1],
        )
        for (key, value), ids in groups.items()
    ]
    changes = []
    by_goal = {g.goal_id: g for g in goals}
    by_source = defaultdict(list)
    for f in facts:
        by_source[f.get("grant_id") or f["source"], f["goal_id"]].append(f)
    for (_, goal_id), rows in by_source.items():
        goal = by_goal.get(goal_id)
        if not goal or not any("replaced_at" in f for f in rows):
            continue
        at = max(f.get("replaced_at", 0) for f in rows)

        def snapshot(previous, rows=rows, at=at):
            return {
                tuple(f[k] for k in fields): (f["value"], f["unit"])
                for f in rows
                if (f.get("replaced_at") == at if previous else "replaced_at" not in f)
            }

        before, after = snapshot(True), snapshot(False)
        changed = sorted(
            {
                k[3]
                for k in before.keys() | after.keys()
                if before.get(k) != after.get(k)
            }
        )
        if not changed:
            continue
        impacted, producers = [], set()
        for n, step in enumerate(goal.steps, 1):
            text = (step.instruction + " " + step.acceptance).casefold()
            sources = step.requirements.get("sources", [])
            if any(m.casefold() in text for m in changed) or any(
                r.get("producer") in producers or r.get("path") == rows[0]["source"]
                for r in sources
            ):
                impacted.append(n)
                producers.add(step.step_key)
        changes.append(
            dict(
                goal_id=goal_id,
                at=at,
                metrics=changed,
                affected_steps=impacted,
                unresolved=not impacted,
            )
        )
    return dict(
        claims=claims,
        merged=sum(len(c["fact_ids"]) - 1 for c in claims),
        conflicts=sum(len(v) > 1 for v in values.values()),
        changes=changes,
    )


def forecast(goal, active, group, previews):
    kind = goal.current.requirements.get("kind")
    complexity = (
        len(goal.steps) + int(bool(goal.current.artifact)) + int(goal.semantic_review)
    )
    key = dict(
        **group,
        kind=kind,
        difficulty="high" if complexity > 3 else "medium" if complexity > 1 else "low",
        evidence="verified"
        if active and all(f.get("grant_id") for f in active)
        else "manual"
        if active
        else "missing",
        specialist=goal.current.requirements.get("organ_id") or "unassigned",
        policy=1,
    )
    return estimate(key, previews)


def estimate(key, previews, *, field="forecast"):
    rows = {
        p["observed_root"]: p
        for p in previews
        if p.get("observed_root")
        and p.get(field, {}).get("group") == key
        and p.get("status") in ("passed", "blocked")
        and not p.get("invalidated")
        and not p.get("source_withdrawn")
        and not p.get("withdrawn_at")
    }
    result = dict(group=key)
    for metric in ("first_pass", "rework", "timeout"):
        pairs = [
            (p[field][metric]["probability"], p.get(metric)) for p in rows.values()
        ]
        labels = [y for _, y in pairs if y in (0, 1)]
        n = len(labels)
        result[metric] = dict(
            samples=n,
            probability=(sum(labels) + 1) / (n + 2) if n >= 20 else None,
            **calibrate(pairs),
        )
    elapsed = [
        p["elapsed_seconds"]
        for p in rows.values()
        if p.get("rework") == 1 and p.get("elapsed_seconds") is not None
    ]
    result["rework_seconds"] = (
        sum(elapsed) / len(elapsed) if len(elapsed) >= 5 else None
    )
    return result


def mandatory_seconds(goal):
    return 2 + int(goal.semantic_review)


def resources(manager, goal, model, minutes, forecast):
    usage = manager.history.model_usage(manager.project, goal.session_id, goal.goal_id)
    spent = dict(
        calls=usage["calls"],
        tokens=usage["tokens"] + usage["held"],
        seconds=usage["elapsed_ms"] / 1000,
        cents=None
        if usage["committed_micros"] is None
        else usage["committed_micros"] / 10000,
    )
    budget = goal.budget
    left = {
        k: max(0, cap - spent[k]) if spent[k] is not None else None
        for k, cap in budget.items()
    }
    risk = forecast["group"]["difficulty"]
    required = 1 + int(goal.semantic_review)
    bounds = manager.call_bounds(model)
    reserve = dict(
        calls=required,
        seconds=mandatory_seconds(goal),
        tokens=bounds["tokens"] * required,
        cents=None if bounds["cents"] is None else bounds["cents"] * required,
    )
    slots = {"low": 1, "medium": 2, "high": 3}[risk]
    blocked = ""
    if usage["unknown"]:
        blocked = "有未结算的模型调用，暂停新增支出。"
    for k, remaining in left.items():
        cost = reserve[k]
        if (
            remaining is None
            or cost is None
            or (k == "tokens" and not cost)
            or remaining < cost
        ):
            blocked = "必要核验预算不足，或单次用量上限、价格未知。"
            break
        if cost:
            slots = min(slots, int((remaining - cost) // (cost / required)))
    if minutes * 60 < reserve["seconds"]:
        blocked = "请为必要核对和清理留出时间。"
    return dict(
        risk=risk,
        remaining=left,
        reserved=reserve,
        spent=spent,
        held=usage["held"],
        optional_calls=0 if blocked else slots,
        blocked=blocked,
        unknown=usage["unknown"],
        cost_confirmed=usage["unknown"] == 0
        and (not usage["calls"] or usage["cost_micros"] is not None),
    )


def hierarchy(goal, mode, snapshot):
    b = mode["branches"]
    return dict(
        strategy=dict(goal_id=goal.goal_id, revision=goal.revision, title=goal.title),
        tactics=dict(
            version=b["signature"],
            keep=b["reused_steps"],
            redo=b["redo_steps"],
            invalidated=b["invalidated"],
            paused=b["paused"],
        ),
        execution=dict(
            step_key=goal.current.step_key,
            snapshot_id=snapshot,
            action=mode["selected"],
            requires_confirmation=True,
        ),
    )


def team_plan(active, prediction, budget):
    if not active:
        return []
    roles = ["主张核对"]
    if len(active) > 1 or prediction["first_pass"]["probability"] is None:
        roles.append("反例核查")
    if (
        len({f["unit"] for f in active}) > 1
        or prediction["group"]["difficulty"] == "high"
    ):
        roles.append("替代解释")
    return roles[: budget["optional_calls"]]


def simulate(p, now):
    """At most three actions with one conditional follow-up. No tool calls."""
    b = p["branches"]
    paths = []
    forecast = p["forecast"]
    probability = forecast["first_pass"]["probability"]
    risk = forecast["timeout"]["probability"]
    for c in b["options"]:
        if c["key"] == "wait" or not c["eligible"] or p["resources"]["blocked"]:
            continue
        rework = forecast["rework"]["probability"]
        known = c["distinguishes"] or (
            probability is not None
            and risk is not None
            and rework is not None
            and forecast.get("rework_seconds") is not None
        )
        extra = (
            0
            if c["distinguishes"]
            else (rework or 0) * (forecast.get("rework_seconds") or 0)
        )
        loss = (
            0
            if c["distinguishes"]
            else (1 - (probability or 0)) * 4 + (risk or 0) * 2 + extra / 240
        )
        paths.append(
            dict(
                action=c["key"],
                label=c["label"],
                cost_seconds=c["upper"] * 60,
                score=round(c["score"] - loss, 3) if known else None,
                expected_seconds=c["upper"] * 60 + extra if known else None,
                matched=c["forecast"]["matched"],
                mismatch="wait",
                requires_approval=True,
                remaining_seconds=c["forecast"]["remaining_seconds"],
            )
        )
    best = max(
        (c for c in paths if c["score"] is not None and c["score"] > 0),
        key=lambda c: (c["score"], -c["cost_seconds"]),
        default=None,
    )
    return dict(
        id=uuid4().hex,
        schema=1,
        prediction_only=True,
        status="forecast",
        paths=paths,
        selected=best["action"] if best else "unknown",
        created=now,
        basis=fingerprint(
            [p["snapshot_id"], forecast, b["signature"], p["resources"], paths]
        ),
        goal_id=p["goal_id"],
        preview_id=p["id"],
        fact_ids=p["fact_ids"],
        plan_revision=p["plan_revision"],
        reason="按证据区分能力、耗时与历史风险比较。"
        if best
        else "无足够证据或可用预算，保留未知。",
    )
