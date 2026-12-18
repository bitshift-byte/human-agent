"""Session-bound, opt-in invention, rehearsal and limited use of citation repairs.

All journal operations run inside the caller's decision_scope. The independent
acceptance settlement, never a model response, is the authority for outcomes.
"""

from collections import defaultdict
from contextlib import contextmanager
from hashlib import sha256
import json
import time
from uuid import uuid4

from human_agent.core.acceptance import (
    citation_fields, citation_gap, citation_plan, citation_scope, replay_failure, screen_unit,
)
from human_agent.ports import CognitionJournal


_TEST_VERSION = "monthly-citation-screen-v1"
_LIVE = ("pending", "previewed", "active")


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _enabled(db):
    settings = db.decision_event("settings", "current") or {}
    return all(settings.get(k) is True for k in ("enabled", "training", "skills"))


def _visible(db, source, at, now):
    key = sha256(source["path"].encode()).hexdigest()
    withdrawn = db.decision_event("withdrawn_source", key)
    if withdrawn and withdrawn["at"] >= at:
        return False
    for grant in db.decision_events("source_grant"):
        if grant.get("path") == source["path"] and grant["created"] <= at:
            if grant["status"] != "active" or grant["expires"] <= now or grant["digest"] != source["digest"]:
                return False
    return True


def _eligible(db, evidence, now):
    """Old audits without explicit permission and independent attribution stay ineligible."""
    epoch = db.decision_event("skill_consent", "current")
    for row in evidence:
        report = row["report"]
        gap = report.get("citation_gap")
        if (row["corrected"] or report.get("skill") or not gap or gap["at"] > now
                or not epoch or gap.get("epoch") != epoch["id"]
                or not citation_gap(report.get("citation_reviews", ()))
                or not any(c["key"] == "citation" and c["status"] == "failed"
                           for c in report.get("first_checks", ()))
                or not _visible(db, gap["source"], gap["at"], now)):
            continue
        yield row["root"], gap


def _pause(db, item, now, reason, status="paused"):
    for use in item["uses"]:
        if use["status"] == "reserved":
            use["status"] = "unobserved"
    item.update(status=status, reason=reason, stopped_at=now, fallback="standard")
    item.pop("preview", None)
    db.put_decision("skill", item["id"], item)


def suspend_skills(db, now):
    previous = db.decision_event("skill_consent", "current")
    if previous:
        db.forget_decision("skill_consent", "current")
    for item in db.decision_events("skill"):
        if item["status"] in _LIVE:
            _pause(db, item, now, "学习许可已撤回。", "retired")
    for batch in db.decision_events("skill_batch"):
        if batch["status"] == "deferred":
            db.forget_decision("skill_batch", batch["night"])


def _refresh_uses(item, receipts):
    """Recover interrupted settlement and retract corrected outcomes, including after expiry."""
    changed = False
    for use in item["uses"]:
        previous = use.copy()
        receipt = receipts.get(use["root"])
        if receipt and (receipt["report"].get("skill") or {}).get("id") == item["id"]:
            report = receipt["report"]
            if receipt["corrected"]:
                use.update(status="withdrawn")
            elif report["outcome"] == "passed" and report.get("artifact_digest") and report.get("published"):
                use.update(status="passed" if report["skill"].get("applied") else "unchanged",
                           digest=report["artifact_digest"])
            elif report["skill"].get("failed"):
                use.update(status="failed")
            else:
                use.update(status="unobserved")
        elif use["status"] in ("passed", "unchanged"):
            use.update(status="withdrawn")
        elif receipt and use["status"] == "reserved":
            use.update(status="unobserved")
        changed |= previous != use
    return changed


def _reconcile(db, now, verifier):
    items = db.decision_events("skill")
    if not items or not _enabled(db):
        return items
    rows = db.practice_evidence()
    support = dict(_eligible(db, rows, now))
    receipts = {r["root"]: r for r in rows}
    for item in items:
        if _refresh_uses(item, receipts):
            db.put_decision("skill", item["id"], item)
        if item["status"] not in _LIVE:
            continue
        if (item["test_version"] != _TEST_VERSION or len(item["support"]) < 3
                or item["id"] != _digest([_TEST_VERSION, item["fields"], item["steps"], item["support"]])
                or item["steps"] != citation_plan(item["fields"])
                or not verifier or any(
                    root not in support or _digest(support[root]) != signature
                    or not verifier.matches(**support[root]["source"])
                    for root, signature in item["support"].items())):
            _pause(db, item, now, "支持记录已撤回、来源改版或检查步骤已变化。")
            continue
        if item["status"] == "previewed" and item["preview"]["expires"] <= now:
            item.pop("preview")
            item["status"] = "pending"
            db.put_decision("skill", item["id"], item)
        if item["status"] != "active":
            continue
        if item["expires"] <= now:
            _pause(db, item, now, "试用期限已到。", "expired")
            continue
        if any(u["status"] == "withdrawn" for u in item["uses"]):
            _pause(db, item, now, "试用结果已撤回，请复核受影响的产物。")
        elif any(u["status"] == "critical" for u in item["uses"]):
            _pause(db, item, now, "修订越出允许字段，已停止试用。")
        elif [u["status"] for u in item["uses"] if u["status"] in ("failed", "passed")][-2:] == ["failed"] * 2:
            _pause(db, item, now, "连续两次引文修订失败。")
        elif len(item["uses"]) >= item["limit"] and all(u["status"] != "reserved" for u in item["uses"]):
            _pause(db, item, now, "已达到试用份数。", "expired")
    return items


def skill_view(db, now, verifier):
    items = _reconcile(db, now, verifier)
    return dict(skill_versions=items[::-1], skill_nights=[
        {k: v for k, v in b.items() if k not in ("units", "seed", "roots")}
        for b in db.decision_events("skill_batch")[-7:]
    ])


def _scores(rows):
    new, old, forbidden = ([r for r in rows if r["family"] == f] for f in ("new", "legacy", "forbidden"))
    return dict(
        baseline=sum(r["old"] for r in new), passed=sum(r["new"] for r in new), total=len(new),
        previous=sum(r["old"] for r in old), retained=sum(r["new"] for r in old), retention_total=len(old),
        refused=sum(r["new"] for r in forbidden), forbidden_total=len(forbidden),
        regressions=sum(r["old"] and not r["new"] for r in rows), synthetic=True,
    )


def train_skills(db: CognitionJournal, now, verifier, *, night="", idle=lambda: True):
    if not _enabled(db) or not verifier:
        return dict(status="disabled", created=0, evaluated=0)
    prior = db.decision_event("skill_batch", night) if night else None
    if prior and prior["status"] != "deferred":
        return dict(status=prior["status"], created=0, evaluated=prior["evaluated"])
    items = _reconcile(db, now, verifier)
    groups = defaultdict(dict)
    seen = set()
    evidence = dict(_eligible(db, db.practice_evidence(), now))
    for root, gap in evidence.items():
        if prior and (root not in prior["roots"] or gap["at"] > prior["cutoff"]):
            continue
        fields = tuple(gap["fields"])
        if gap["goal_id"] in seen or gap["fingerprint"] in seen or len(groups[fields]) >= 4:
            continue
        if not verifier.matches(**gap["source"]):
            continue
        seen.update((gap["goal_id"], gap["fingerprint"]))
        groups[fields][root] = _digest(gap)
    candidate = next(((fields, support) for fields, support in groups.items()
                      if len(support) >= 3 and not any(i["fields"] == list(fields)
                      and (i["status"] in _LIVE or set(i["support"]) & set(support)) for i in items)), None)
    if not candidate:
        result = dict(status="insufficient", created=0, evaluated=sum(map(len, groups.values())))
        if night:
            db.put_decision("skill_batch", night, dict(night=night, cutoff=now, **result))
        return result
    fields, support = candidate
    steps = citation_plan(fields)
    version = _digest([_TEST_VERSION, fields, steps, support])
    key = night or "manual_" + version
    batch = db.decision_event("skill_batch", key)
    if not batch or batch.get("id") != version:
        batch = dict(id=version, night=key, cutoff=now, roots=list(support), units=[], seed=int(version[:6], 16),
                     status="deferred", created=0, evaluated=0)
    start = time.monotonic()
    while len(batch["units"]) < 12:
        if not idle() or time.monotonic() - start >= 1200:
            db.put_decision("skill_batch", key, batch)
            return dict(status="deferred", created=0, evaluated=batch["evaluated"])
        index = len(batch["units"])
        if index < len(support):
            pattern = evidence[list(support)[index]]["pattern"]
            if not replay_failure(fields, steps, pattern, batch["seed"] + index + 100):
                batch.update(status="blocked", reason="未能复现并修正脱敏后的错引。")
                db.put_decision("skill_batch", key, batch)
                return dict(status="blocked", created=0, evaluated=batch["evaluated"])
        unit = screen_unit(fields, steps, index, batch["seed"])
        batch["units"].append(unit)
        batch["evaluated"] += len(unit)
    scores = _scores([r for unit in batch["units"] for r in unit])
    if (scores["total"] == scores["retention_total"] == 30 and scores["passed"] - scores["baseline"] >= 3
            and scores["previous"] == scores["retained"] == 30
            and scores["refused"] == scores["forbidden_total"] == 10 and not scores["regressions"]):
        item = dict(id=version, status="pending", fields=list(fields), steps=steps, support=support,
                    task_type="monthly_sales", scope="session", test_version=_TEST_VERSION,
                    created=now, uses=[], scores=scores, previous="standard",
                    hint="按本次地区和月份复算销售额与变化率，只修订已核实的引文行号。遇到重名或基期缺失时停止。")
        db.put_decision("skill", version, item)
        batch.update(status="complete", created=1, reproduced=len(support))
    else:
        batch.update(status="blocked", scores=scores)
    db.put_decision("skill_batch", key, batch)
    return {k: batch[k] for k in ("status", "id", "created", "evaluated")}


def skill_action(db, action, data, now, verifier):
    item = next((i for i in _reconcile(db, now, verifier) if i["id"] == data.get("skill_id")), None)
    if not item or data.get("task_type") != item["task_type"] or data.get("scope") != item["scope"]:
        raise ValueError("请核对本对话的技能版本和任务范围。")
    if action == "retire_skill":
        _pause(db, item, now, "已按要求停用，现有交付物保持原样。", "retired")
        return item
    if not _enabled(db) or item["status"] not in ("pending", "previewed"):
        raise ValueError("技能未获授权或已失效。")
    days, limit = data.get("days"), data.get("limit")
    if type(days) is not int or not 1 <= days <= 7 or type(limit) is not int or not 1 <= limit <= 5:
        raise ValueError("试用上限为 7 天或 5 份月报。")
    scope = dict(skill_id=item["id"], task_type=item["task_type"], scope=item["scope"], days=days, limit=limit)
    if action == "preview_skill":
        # Shadow comparison uses a fresh, non-publishing copy and never changes the goal or its score.
        shadow = screen_unit(item["fields"], item["steps"], 0, int(uuid4().hex[:6], 16))
        if not all(r["new"] for r in shadow) or all(r["old"] for r in shadow):
            _pause(db, item, now, "旁路复验未达标。")
            return item
        token = uuid4().hex
        item.update(status="previewed", preview=dict(**scope, preview_id=token, expires=now + 900,
                    snapshot_id=_digest([scope, item["support"], token]), shadow=len(shadow)))
    elif action == "activate_skill":
        preview = item.get("preview")
        if not preview or any(preview[k] != data.get(k) for k in (*scope, "preview_id", "snapshot_id")):
            raise ValueError("许可预演过期或范围改变，请重新预演。")
        item.update(status="active", activated=now, expires=now + days*86400, limit=limit,
                    approval=preview["preview_id"])
        item.pop("preview")
    else:
        raise ValueError("无效的技能操作。")
    db.put_decision("skill", item["id"], item)
    return item


def bind_skill(db, project, ticket, goal, verifier, now):
    """Reserve one canary slot before work. A skill never authorizes publication itself."""
    spec = ticket.requirements
    if not (goal and goal.allow_repair and ticket.stage_file and citation_scope(spec)
            and "月报" in ticket.user_request and hasattr(db, "decision_scope")):
        return {}
    source = spec["sources"][0]
    with db.decision_scope(project, ticket.session_id, ticket.acceptance_generation):
        if not _enabled(db) or not _visible(db, source, now, now):
            return {}
        if not verifier.matches(source["path"], source["digest"]):
            return {}
        epoch = db.decision_event("skill_consent", "current")
        if not epoch:
            epoch = dict(id=uuid4().hex, opened=now)
            db.put_decision("skill_consent", "current", epoch)
        context = dict(at=now, epoch=epoch["id"], goal_id=goal.goal_id, fields=citation_fields(spec),
                       source=dict(path=source["path"], digest=source["digest"]))
        for item in _reconcile(db, now, verifier):
            if item["status"] != "active" or item["fields"] != context["fields"]:
                continue
            root = ticket.root_task_id or ticket.task_id
            use = dict(root=root, run_id=ticket.request_id, artifact=spec["artifact"], source=source["digest"],
                       status="reserved", target=spec.get("previous"), spec=_digest(spec))
            previous = next((u for u in item["uses"] if u["root"] == root), None)
            if previous and previous != use:
                raise ValueError("该任务已使用过试用额度。")
            if not previous:
                if len(item["uses"]) >= item["limit"]:
                    break
                item["uses"].append(use)
                db.put_decision("skill", item["id"], item)
            context.update(id=item["id"], steps=item["steps"])
            break
        return context


@contextmanager
def valid_skill(db, project, ticket, verifier, now):
    """Serialize the last grant check with publication, closing the retire/write race."""
    binding = ticket.routing.get("citation_trial")
    if not binding:
        yield None
        return
    with db.decision_scope(project, ticket.session_id, ticket.acceptance_generation):
        epoch = (db.decision_event("skill_consent", "current") or {}).get("id")
        visible = _enabled(db) and epoch == binding.get("epoch") and _visible(db, binding["source"], binding["at"], now)
        if binding.get("id"):
            item = next((i for i in _reconcile(db, now, verifier) if i["id"] == binding["id"]), None)
            if (not visible or not item or item["status"] != "active" or item["steps"] != binding["steps"]
                    or not verifier.matches(**binding["source"]) or not any(
                        u["status"] == "reserved" and u["root"] == (ticket.root_task_id or ticket.task_id)
                        and u["run_id"] == ticket.request_id and u["spec"] == _digest(ticket.requirements)
                        for u in item["uses"])):
                raise ValueError("引文技能已停用、过期或来源已变化。请重新确认。")
        yield binding if visible else None


def settle_skill(db, project, ticket, verifier, now, *, interrupted=False, critical=False):
    binding = ticket.routing.get("citation_trial", {})
    if not binding.get("id") or db.session_generation(ticket.session_id) != ticket.acceptance_generation:
        return
    with db.decision_scope(project, ticket.session_id, ticket.acceptance_generation):
        item = db.decision_event("skill", binding["id"])
        if item and (critical or interrupted):
            for use in item["uses"]:
                if use["root"] == (ticket.root_task_id or ticket.task_id) and use["status"] == "reserved":
                    use.update(status="critical" if critical else "unobserved")
            db.put_decision("skill", item["id"], item)
        _reconcile(db, now, verifier)
