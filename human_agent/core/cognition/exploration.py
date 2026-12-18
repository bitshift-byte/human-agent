"""Local, bounded subgoals. Suggestions cannot expand a goal's tool permissions."""

from collections import Counter

from .reasoning import calibrate
from .sources import fingerprint

_DAY = 86400
_OPEN = ("proposed", "paused")


def capability(previews, kind, group):
    # No grading on suggested or cancelled actions. One result per observed root.
    rows = {p["observed_root"]: p for p in previews
            if p.get("observed_root") and p.get("kind") == kind and not p.get("invalidated")
            and not p.get("source_withdrawn") and p["status"] in ("passed", "blocked")
            and p.get("capability", {}).get("group") == group and type(p.get("first_pass")) is int}
    samples = sorted(rows.values(), key=lambda p: p["observed_at"])
    n = len(samples)
    passed = sum(p["first_pass"] for p in samples)
    prediction = (passed + 1) / (n + 2) if n >= 20 else None
    pairs = [(p["capability"].get("probability"), p["first_pass"]) for p in samples]
    review = calibrate(pairs)
    return dict(kind=kind, group=group, target="first_pass", samples=n, passed=passed,
                probability=prediction, brier=review["brier"],
                bins=review["bins"], advice="同类回执不足 20 条，请核对原始证据。" if n < 20 else
                "同类任务漏检较多，建议独立复核。" if prediction < .8 else "按当前证据核验，仍需通过全部检查。")


def _gaps(facts, preview):
    if preview["branches"]["gap"]:
        yield ("constraint", preview["branches"]["gap"], "恢复预演", "停止派发", True)
        return
    monthly = [f for f in facts if f["metric"] == "本月销售额"]
    if monthly:
        yield ("unique", "按地区和期间核对当期金额与单位", "继续核对引用", "要求指定唯一结算行", False)
    if any(f["metric"].casefold() == "p95" and not f.get("study") for f in facts):
        yield ("matched", "确认两版同负载下的预热和请求集一致", "进行四组复算", "暂停版本归因", True)
    for item in preview["branches"]["hypotheses"]:
        if item["missing"]:
            yield ("evidence", "核对缺失字段 " + "、".join(item["missing"]), item["probe"], "暂缓该项推断", False)


def propose(db, preview, facts, now):
    goal = preview["goal_id"]
    prior = [x for x in db.decision_events("inquiry") if x["goal_id"] == goal]
    if any(x["status"] == "muted" for x in prior):
        return
    ignored = [x["answered"] for x in prior if x["status"] == "ignored"]
    optional = not any(x["created"] + _DAY > now and not x["required"] for x in prior)
    if len(ignored) >= 2 and max(ignored) + 7 * _DAY > now:
        optional = False
    active = [f for f in facts if f["state"] == "active"]
    current = sum(x["status"] in _OPEN for x in prior)
    for kind, task, yes, no, required in _gaps(active, preview):
        if current >= 3 or (not required and not optional) or yes == no:
            continue
        key = fingerprint([goal, preview["fact_ids"], kind, task])
        if db.decision_event("inquiry", key):
            continue
        # Only local predicates with bounded inputs. Unknown utility must stay unknown.
        observations = [x for x in prior if x["kind"] == kind and x["status"] in ("useful", "ignored")]
        rate = sum(x["status"] == "useful" for x in observations) / len(observations) if len(observations) >= 5 else None
        net = round(rate * 10 - 1 - 3, 2) if rate is not None else None
        if not required and net is not None and net <= 0:
            continue
        row = dict(id=key, goal_id=goal, plan_revision=preview["plan_revision"], fact_ids=preview["fact_ids"],
                   snapshot_id=preview["snapshot_id"], expires=preview["expires"], created=now, depth=1,
                   status="proposed", task=task, yes=yes, no=no, required=required, net_minutes=net, kind=kind)
        db.put_decision("inquiry", key, row)
        current += 1
        optional &= required


def reconcile_gaps(db, goals, facts, now, enabled):
    items = db.decision_events("inquiry")
    for item in items:
        goal = goals.get(item["goal_id"])
        ids = [f["id"] for f in facts if f["state"] == "active" and f["goal_id"] in ("", item["goal_id"])]
        if item["status"] in _OPEN and (not enabled or not goal or goal.revision != item["plan_revision"]
                or goal.status not in ("active", "blocked") or goal.inflight or item["expires"] <= now
                or ids != item["fact_ids"]):
            item.update(status="stale", answered=now)
            db.put_decision("inquiry", item["id"], item)
    return items[-30:][::-1]


def respond(db, data, now):
    item = db.decision_event("inquiry", data.get("id"))
    choice = data.get("choice")
    if (not item or item["status"] not in _OPEN or item["snapshot_id"] != data.get("snapshot_id")
            or choice not in ("paused", "proposed", "ignored", "muted", "useful", "check")):
        raise ValueError("子目标已过期。")
    if choice == "check":
        if item["kind"] != "unique" or item["status"] != "proposed":
            raise ValueError("需要补充材料。")
        rows = [db.decision_event("fact", key) for key in item["fact_ids"]]
        amounts = [r for r in rows if r and r["metric"] == "本月销售额"]
        counts = Counter(r["subject"] for r in amounts)
        ok = bool(amounts) and max(counts.values()) == 1 and len({r["unit"] for r in amounts}) == 1
        item.update(result=item["yes"] if ok else item["no"], matched=ok)
        choice = "checked"
    item.update(status=choice, answered=now)
    db.put_decision("inquiry", item["id"], item)
    if choice == "muted":
        for other in db.decision_events("inquiry"):
            if other["goal_id"] == item["goal_id"] and other["status"] in _OPEN:
                other.update(status="muted", answered=now)
                db.put_decision("inquiry", other["id"], other)
    return item
