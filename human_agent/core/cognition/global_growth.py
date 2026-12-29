"""Session-local delivery learning. Call only inside the caller's decision_scope."""

import json
from collections import defaultdict
from hashlib import sha256

from human_agent.core.acceptance import empty_test_run

from .intuition import CHECK_KEY_GUARDS
from .practice import LESSONS
from .reasoning import ExperienceLedger, calibrate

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
    """Independent synthetic inputs for receipt-selection self-checks."""
    for n in (2, 5, 11):
        for broken in (False, True):
            if cause in ("tests", "regression"):
                empty = empty_test_run(f"Ran {0 if broken else n} tests")
                checks = [dict(key=cause, status="unknown" if empty else "passed")]
            else:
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
    revisions = {r["topic"]: r["request"] for r in db.decision_events("delivery_revision")}
    grant = (db.decision_event("delivery_grant", "current") or {}).get("id")
    return {
        r["root"]: r
        for r in db.decision_events("delivery_fact")
        if r.get("eligible") is True
        and r.get("grant") == grant
        and r.get("revision") == revisions.get(r.get("topic"))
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
        experience=experience_report(db, now),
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
        db.put_decision("delivery_fact", root, dict(row, eligible=False, exclusions=["withdrawn"]))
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


def experience_rows(db, now, *, excluded=None):
    """Use only current, independently attributable, session-authorized receipts."""
    if not _enabled(db):
        return []
    candidates = [
        row for row in _facts(db, now).values()
        if row.get("experience", {}).get("version") == 1 and row.get("group")
        and row["experience"].get("first_pass") is not None
        and now - row["ended"] <= _DAYS * _DAY
    ]
    roots = [r["root"] for r in candidates if r["experience"].get("habits")]
    verified = db.verified_habit_pairs(roots) if roots else set()
    rows = []
    for row in candidates:
        ex = row.get("experience", {})
        errors = [ExperienceLedger.first_error(ex, h.removeprefix("failure:"))
                  for h in ex["hints"] if h.startswith("failure:")]
        # One confirmed repeat suffices. A clean draft needs evidence for every reminder.
        if None in errors and not any(errors):
            if excluded is not None:
                excluded[row["root"]] = "unverified_hint"
            continue
        if (row["kind"] == "file" and not ex["first_failed"]
                and not set(ex["passed_checks"]) - {"source", "path", "publication"}
                and not any((row["root"], h) in verified for h in ex.get("habits", []))):
            if excluded is not None:
                excluded[row["root"]] = "publication_only"
            continue
        rows.append(row)
    return rows


def _forecast(history, exclude_group, rejected):
    """Count independent support only. Any observed counterexample can stop a trial."""
    groups = {}
    suspended = {}
    for row in history:
        ex = row["experience"]
        for key in ex["first_failed"]:
            if key in CHECK_KEY_GUARDS and "failure:" + key in ex["hints"]:
                suspended[key] = row["root"]
        if row["group"] != exclude_group:
            groups.setdefault(row["group"], row)
    rows = list(groups.values())[-32:]
    links = {}
    for row in rows:
        ex = row["experience"]
        failed = set(ex["first_failed"])
        for key in sorted((failed | set(ex["passed_checks"])) & CHECK_KEY_GUARDS.keys()):
            link = links.setdefault(key, dict(check=key, support=[], verified=[], status="candidate"))
            if "failure:" + key in ex["hints"]:
                if ex["first_pass"] and key in ex["passed_checks"]:
                    link["verified"].append(row["root"])
            elif key in failed and row["root"] not in rejected.get(key, ()):
                link["support"].append(row["root"])
            if key in suspended:
                link.update(status="suspended", counterexample=suspended[key])
            elif len(link["support"]) >= 2:
                link["status"] = "verified" if link["verified"] else "trial"
    successes = sum(r["experience"]["first_pass"] for r in rows)
    return dict(
        samples=len(rows),
        first_pass_probability=round((successes + 1) / (len(rows) + 2), 4) if len(rows) >= 2 else None,
        guards={k: len(link["support"]) for k, link in links.items() if link["status"] in ("trial", "verified")},
        links=list(links.values()),
    )


def predict_delivery(db, row, now):
    history = experience_rows(db, now) if row["eligible"] else []
    rejected = defaultdict(set)
    if history:
        for item in db.decision_events("global_checklist"):
            if item["kind"] == row["contract"]["kind"] and item["status"] in {"counterexample", "revoked"}:
                rejected[item["cause"]].update(item["support"])
    forecast = _forecast((r for r in history if r.get("profile") == row["profile"]), row["group"], rejected)
    return dict(required=list(row["contract"]["required"]), **forecast)


def _counts(rows):
    examples = [r["experience"] for r in rows]
    # Old receipts expose only a flag. Never turn a missing count into a zero.
    counts = [e["rework_count"] for e in examples if type(e.get("rework_count")) is int]
    return dict(
        independent=len(examples), first_pass=sum(e["first_pass"] for e in examples),
        final_pass=sum(e["outcome"] == "passed" for e in examples),
        reworked=sum(e["reworked"] for e in examples),
        rework_samples=len(counts), mean_reworks=sum(counts) / len(counts) if counts else None,
        reminded=sum(any(h.startswith("failure:") for h in e["hints"]) for e in examples),
        repeated=sum(any("failure:" + key in e["hints"] for key in e["first_failed"]) for e in examples),
        duration_ms=sum(e["duration_ms"] for e in examples),
    )


def experience_report(db, now):
    """Counts describe observations, never a claim of causal improvement."""
    facts = db.decision_events("delivery_fact")
    excluded = {}
    current = {r["root"]: r for r in experience_rows(db, now, excluded=excluded)}
    exclusions = defaultdict(int)
    for fact in facts:
        if not fact.get("eligible"):
            for reason in fact.get("exclusions") or ["withdrawn_or_legacy"]:
                exclusions[reason] += 1
        elif fact["root"] in excluded:
            exclusions[excluded[fact["root"]]] += 1
        elif fact["root"] not in current:
            exclusions["inactive_or_outside_window"] += 1

    def within(days):
        unique = {}
        for row in current.values():
            if now - row["ended"] <= days * _DAY:
                unique.setdefault((row["profile"], row["group"]), row)
        return unique.values()

    month = within(_DAYS)
    if len(current) > len(month):
        exclusions["duplicate_source"] = len(current) - len(month)
    windows = {"7d": _counts(within(7)), "30d": _counts(month)}
    return dict(
        **windows["30d"], windows=windows, exclusions=dict(exclusions),
        calibration=calibrate([(r["experience"]["prediction"].get("first_pass_probability"),
                                int(r["experience"]["first_pass"])) for r in month]),
    )


def supported_links(db, rows):
    """Only an applied rule verified against the published version can create a link."""
    roots = [r["root"] for r in rows if r["outcome"] == "passed" and r["experience"]["habits"]]
    verified = db.verified_habit_pairs(roots) if roots else set()
    pairs = defaultdict(dict)
    for row in rows:
        ex = row["experience"]
        if not ex["topic"] or not ex["first_pass"]:
            continue
        for habit in ex["habits"]:
            if (row["root"], habit) in verified:
                for concept in ex["concepts"]:
                    pairs[ex["topic"], concept, habit].setdefault(row["group"], row["root"])
    return [
        dict(topic=topic, concept=concept, habit=habit, support=list(support.values())[-8:])
        for (topic, concept, habit), support in pairs.items() if len(support) >= 2
    ][:64]


def replay_experiences(db, now):
    """Replay the frozen forecast. Completion order can differ from dispatch order."""
    rows = experience_rows(db, now)[-256:]
    current = {row["root"]: row for row in rows}
    seen = set()
    warned = confirmed = evaluated = 0
    for row in rows:
        key = row["profile"], row["group"]
        if key not in seen:
            seen.add(key)
            ex = row["experience"]
            if not ex["reworked"] or ex["first_failed"]:
                for link in ex["prediction"].get("links", []):
                    check = link["check"]
                    support = {current[root]["group"] for root in link["support"] if root in current
                               and current[root]["profile"] == row["profile"]}
                    if check not in ex["prediction"]["guards"] or len(support - {row["group"]}) < 2:
                        continue
                    if ExperienceLedger.first_error(ex, check) is not None:
                        warned += 1
                        confirmed += int(check in ex["first_failed"])
                evaluated += 1
    pairs = supported_links(db, rows)
    db.put_decision("association", "current", dict(created=now, pairs=pairs))
    return dict(independent=evaluated, warnings=warned, matched=confirmed, associations=len(pairs))
