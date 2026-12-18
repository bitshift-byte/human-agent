"""Session-local delivery learning. Call only inside the caller's decision_scope."""

import json
from collections import defaultdict
from hashlib import sha256

from human_agent.core.acceptance import (
    compile_requirements,
    diagram_checks,
    empty_test_run,
    evaluate,
    order_checks,
)

from .practice import LESSONS

_DAY = 86400
_LIMIT = 3
_DAYS = 30
_LIVE = {"pending", "active"}
_HINTS = {
    **LESSONS,
    "messages": "涉及时序图时逐条数消息，核对分支闭合及图外的消息总数。",
    "diagram": "涉及 Mermaid 时核对代码块闭合、图内容及查看器禁用指令。",
    "orders": "涉及订单时按订单号比对重复、缺漏和换算单位后的逐笔金额。",
    "review": "按交付要求逐项比对初稿和独立复核意见，明确仍缺少的证据。",
    "date": "核对日期的唯一来源、行位和格式，遇到多种候选时先询问。",
    "structure": "核对交付物的行数、章节顺序与要求是否一致。",
}
_WRITERS = {
    "file": {"organ_code_hands", "organ_search_eyes"},
    "code": {"organ_code_hands"},
}


def _enabled(db):
    state = db.decision_event("settings", "current") or {}
    return all(state.get(k) is True for k in ("enabled", "global_learning"))


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _fixtures(cause):
    """Independent synthetic inputs, never a user artifact or executable script."""
    for n in (2, 5, 11):
        for broken in (False, True):
            if cause in ("messages", "diagram"):
                block = "```mermaid\nsequenceDiagram\n" + "A->>B: ping\n" * n
                if cause != "diagram" or not broken:
                    block += f"```\n共{n + int(broken)}条消息"
                checks = diagram_checks(block)
            elif cause == "orders":
                head = "order_id,amount_cents\n"
                checks = order_checks([head + f"x,{n}", head + f"x,{n + int(broken)}"])
            elif cause in ("number", "mom", "yoy", "citation", "causality"):
                spec = compile_requirements(
                    "根据 sample.txt 写华东本月销售额月报，引用原文",
                    "report.md",
                    "",
                    "核对金额、环比、同比",
                )
                source = f"华东本月销售额 {120 * n} 万元，上月 {100 * n} 万元，上年同月 {80 * n} 万元。"
                defect = cause if broken else ""
                text = (
                    f"华东本月销售额 {120 * n + int(defect == 'number')} 万元，"
                    f"环比增长 {20 + int(defect == 'mom')}%，同比增长 {50 + int(defect == 'yoy')}% "
                    f"[sample.txt:L{1 + int(defect == 'citation')}]"
                )
                if defect == "causality":
                    text += "。增长归因于促销。"
                checks = evaluate(spec, text=text, sources={"sample.txt": source})
            elif cause in ("tests", "regression"):
                empty = empty_test_run(f"Ran {0 if broken else n} tests")
                checks = [dict(key=cause, status="unknown" if empty else "passed")]
            else:
                # For fields without a standalone parser, test only receipt selection.
                checks = [dict(key=cause, status="failed" if broken else "passed")]
            yield checks + [dict(key="scope", status="passed")] * n, broken
        yield [dict(key="scope", status="failed")], False


def _sandbox(cause):
    """Score extra warnings vs no reminder. This does not estimate live improvement."""
    cases = list(_fixtures(cause))

    def warns(rows):
        return any(c["key"] == cause and c["status"] != "passed" for c in rows)

    return dict(
        baseline=sum(not expected for _, expected in cases),
        passed=sum(warns(rows) == expected for rows, expected in cases),
        total=len(cases),
        metric="warning_selection",
    )


def _signature(item):
    return _digest(
        [
            item[k]
            for k in (
                "kind",
                "cause",
                "version",
                "hint",
                "support",
                "sandbox",
                "limit",
                "days",
            )
        ]
    )


def _facts(db, now):
    corrected = {c["root"] for c in db.decision_events("correction")}
    return {
        r["root"]: r
        for r in db.decision_events("delivery_fact")
        if r.get("eligible") is True
        and r.get("kind") in _WRITERS
        and r.get("outcome") in ("passed", "failed", "unknown")
        and 0 <= r.get("ended", -1) <= now
        and r.get("root") not in corrected
    }


def _uses(facts, item):
    return [
        r
        for r in facts.values()
        if r.get("skill_id") == item["id"]
        and r["kind"] == item["kind"]
        and item.get("approved", float("inf")) <= r["ended"]
    ]


def _status(item, facts, now):
    cause = item["cause"]
    if (
        item["hint"] != _HINTS.get(cause)
        or item["id"] != _signature(item)
        or item["sandbox"] != _sandbox(cause)
        or any(_digest(facts.get(k)) != v for k, v in item["support"].items())
        or any(_digest(facts.get(k)) != v for k, v in item.get("observed", {}).items())
    ):
        return "invalid"
    if item["status"] == "pending":
        return "pending"
    uses = _uses(facts, item)
    if any(r["outcome"] != "passed" or cause in r["failed"] for r in uses):
        return "counterexample"
    if now >= item["approved"] + _DAYS * _DAY or len(uses) >= _LIMIT:
        return "expired"
    return "active"


def reconcile_global(db, now):
    enabled = _enabled(db)
    facts = _facts(db, now) if enabled else {}
    items = db.decision_events("global_checklist")
    history = defaultdict(list)
    for item in items:
        history[item["kind"], item["cause"]].append(item)
        if item["status"] in _LIVE:
            status = _status(item, facts, now) if enabled else "revoked"
            updated = status != item["status"]
            if updated:
                item.update(status=status, stopped_at=now)
            observed = {r["root"]: _digest(r) for r in _uses(facts, item)}
            if observed and observed != item.get("observed"):
                item["observed"] = observed
                updated = True
            if updated:
                db.put_decision("global_checklist", item["id"], item)
    groups = defaultdict(dict)
    for row in facts.values():
        if (
            not row.get("group")
            or row.get("skill_id")
            or row["outcome"] != "passed"
            or row.get("corrected") is not True
        ):
            continue
        for cause in row["failed"]:
            if cause in _HINTS:
                groups[row["kind"], cause].setdefault(row["group"], row)
    for (kind, cause), grouped in groups.items():
        prior = history[kind, cause]
        if any(c["status"] in _LIVE for c in prior):
            continue
        used = {root for c in prior for root in c["support"]}
        support = {
            r["root"]: _digest(r) for r in grouped.values() if r["root"] not in used
        }
        if len(support) < 3:
            continue
        sandbox = _sandbox(cause)
        if (
            sandbox["passed"] != sandbox["total"]
            or sandbox["baseline"] >= sandbox["passed"]
        ):
            continue
        item = dict(
            kind=kind,
            cause=cause,
            version=len(prior) + 1,
            hint=_HINTS[cause],
            support=support,
            samples=len(support),
            status="pending",
            created=now,
            limit=_LIMIT,
            days=_DAYS,
            sandbox=sandbox,
        )
        item["id"] = _signature(item)
        db.put_decision("global_checklist", item["id"], item)
        items.append(item)
    return facts, items


def _profile(facts, kind):
    groups = {}
    for row in facts.values():
        if row["kind"] == kind and row.get("group"):
            groups.setdefault(row["group"], row)

    def clean(r):
        return r["outcome"] == "passed" and not r["corrected"] and not r["failed"]

    n = len(groups)
    risk = (
        "unknown"
        if n < 3
        else "high"
        if sum(map(clean, groups.values())) * 4 < n * 3
        else "normal"
    )
    options = []
    for writer in sorted(_WRITERS[kind]):
        rows = [r for r in groups.values() if r["writer"] == writer]
        if rows:
            costs = [r["duration_ms"] for r in rows if r.get("duration_ms", 0) > 0]
            options.append(
                dict(
                    writer=writer,
                    samples=len(rows),
                    first_pass=sum(map(clean, rows)),
                    mean_ms=round(sum(costs) / len(rows))
                    if len(costs) == len(rows)
                    else None,
                )
            )
    # Compare only peers with measured latency and enough independent outcomes.
    ranked = sorted(
        ((o["first_pass"] + 1) / (o["samples"] + 2), -o["mean_ms"], o["writer"])
        for o in options
        if o["samples"] >= 3 and o["mean_ms"]
    )
    recommended = ""
    if len(ranked) >= 2 and ranked[-1][:2] != ranked[-2][:2] and ranked[-1][0] > 0.5:
        recommended = ranked[-1][2]
    hint = (
        "同类任务常需返工，请先核对材料和验收条件，证据不全时说明缺口。"
        if risk == "high"
        else ""
    )
    return dict(
        kind=kind,
        risk=risk,
        samples=n,
        recommended=recommended,
        hint=hint,
        options=options,
    )


def guidance(db, kind, now):
    if not _enabled(db) or kind not in _WRITERS:
        return {}
    facts, items = reconcile_global(db, now)
    profile = _profile(facts, kind)
    pending = db.decision_events("delivery_pending") + db.decision_events("global_use")
    # A crash between settlement and consumption must not free a trial slot.
    for receipt in db.decision_events("delivery_outbox"):
        pending.append(db.decision_event("delivery_root", receipt["root"]) or {})
    active = next(
        (
            c
            for c in items
            if c["kind"] == kind
            and c["status"] == "active"
            and len(
                {
                    r.get("root", str(i))
                    for i, r in enumerate(pending + _uses(facts, c))
                    if r.get("skill_id") == c["id"]
                }
            )
            < _LIMIT
        ),
        {},
    )
    return dict(
        id=active.get("id", ""),
        hint=profile["hint"] + active.get("hint", ""),
        recommended=profile["recommended"],
        risk=profile["risk"],
    )


def _followup(facts, item, now, days):
    end = item.get("approved", float("inf")) + days * _DAY
    rows = [r for r in _uses(facts, item) if r["ended"] < end]
    return dict(
        total=len(rows),
        passed=sum(r["outcome"] == "passed" for r in rows),
        corrected=sum(r["corrected"] for r in rows),
        complete=now >= end,
    )


def global_view(db, now):
    facts, items = reconcile_global(db, now)
    candidates = []
    for item in reversed(items):
        public = {
            k: item[k]
            for k in (
                "id",
                "kind",
                "version",
                "cause",
                "samples",
                "status",
                "limit",
                "days",
                "sandbox",
                "approved",
                "created",
                "stopped_at",
            )
            if k in item
        }
        public["hint"] = (
            item["hint"] if item["hint"] == _HINTS.get(item["cause"]) else ""
        )
        public["followup"] = {str(d): _followup(facts, item, now, d) for d in (7, 30)}
        candidates.append(public)
    roots = [
        {k: row[k] for k in ("root", "kind", "outcome", "corrected", "ended")}
        for row in reversed(facts.values())
    ]
    return dict(
        enabled=_enabled(db),
        candidates=candidates,
        roots=roots,
        profiles=[_profile(facts, kind) for kind in _WRITERS],
    )


def global_action(db, action, data, now):
    from .service import DecisionError

    if action == "withdraw_global":
        root = data.get("root")
        row = (
            db.decision_event("delivery_fact", root) if isinstance(root, str) else None
        )
        if not row or not row.get("eligible"):
            raise DecisionError("找不到可撤回的交付记录。", 404)
        db.put_decision("delivery_fact", root, dict(row, eligible=False))
        reconcile_global(db, now)
        return dict(status="withdrawn")
    _, items = reconcile_global(db, now)
    item = next((c for c in items if c["id"] == data.get("id")), None)
    if not item or item["status"] not in _LIVE:
        raise DecisionError("当前版本已停用或依据已变化。")
    if action == "approve_global":
        if item["status"] != "pending" or not _enabled(db):
            raise DecisionError("请核对练习许可和试用版本。")
        if any(c["status"] == "active" and c["kind"] == item["kind"] for c in items):
            raise DecisionError("同类任务一次只试用一种检查方法。")
        item.update(status="active", approved=now)
    else:
        item.update(
            status="counterexample" if action == "correct_global" else "revoked",
            stopped_at=now,
        )
    db.put_decision("global_checklist", item["id"], item)
    return dict(id=item["id"], status=item["status"])
