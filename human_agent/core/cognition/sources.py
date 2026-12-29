"""Project already-authorized rows and terminal receipts into versioned local facts."""

import csv
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from uuid import uuid4

from human_agent.contracts import SourceGrant, WorldObservation
from human_agent.ports import ObservationReader

_COLUMNS = ["subject", "context", "metric", "unit", "value", "start", "end"]


def _is_region_char(ch: str) -> bool:
    return ("\u4e00" <= ch <= "\u9fff") or (ch.isascii() and ch.isalnum())


def _consume_amount_unit(text: str) -> tuple[str, str, str] | None:
    s = text.lstrip()
    n = len(s)
    if not n or not ("0" <= s[0] <= "9"):
        return None
    j = 1
    while j < n and "0" <= s[j] <= "9":
        j += 1
    if j + 1 < n and s[j] == "." and "0" <= s[j + 1] <= "9":
        j += 1
        while j < n and "0" <= s[j] <= "9":
            j += 1
    num = s[:j]
    after = s[j:].lstrip()
    if after.startswith("万元"):
        return num, "万元", after[2:]
    if after.startswith("元"):
        return num, "元", after[1:]
    return None


def _parse_sales_line(
    raw: str,
) -> tuple[str, str, str, str | None, str | None, str | None, str | None] | None:
    text = raw.strip()
    if text.endswith(("。", ".")):
        text = text[:-1]
    region, sep, rest = text.partition("本月销售额")
    if not sep or not (1 <= len(region) <= 20) or not all(_is_region_char(ch) for ch in region):
        return None
    parsed = _consume_amount_unit(rest)
    if parsed is None:
        return None
    amount, unit, rest = parsed
    month: str | None = None
    m_unit: str | None = None
    year: str | None = None
    y_unit: str | None = None
    if rest.startswith(("，", ",")):
        after_comma = rest[1:].lstrip()
        if after_comma.startswith("上月"):
            parsed_m = _consume_amount_unit(after_comma[2:])
            if parsed_m is None:
                return None
            month, m_unit, rest = parsed_m
    if rest.startswith(("，", ",")):
        after_comma = rest[1:].lstrip()
        if after_comma.startswith("上年同月"):
            parsed_y = _consume_amount_unit(after_comma[4:])
            if parsed_y is None:
                return None
            year, y_unit, rest = parsed_y
    if rest:
        return None
    return region, amount, unit, month, m_unit, year, y_unit


def fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def extract(grant, lines, now):
    for index, line in enumerate(lines, grant["first_line"]):
        if not line.strip():
            continue
        if grant["path"].endswith(".csv"):
            fields = next(csv.reader([line], strict=True))
            if index == 1 and fields == _COLUMNS:
                continue
            subject, context, metric, unit, value, start, end = fields
            if int(end) > now:
                raise ValueError("观察在未来。")
            try:
                value_exact = Decimal(value)
                if not value_exact.is_finite() or Decimal(str(float(value_exact)))!=value_exact:
                    raise ValueError("指标无法无损表示。")
            except InvalidOperation as exc:
                raise ValueError("无效的十进制数。") from exc
            yield dict(subject=subject, context=context, metric=metric, unit=unit,
                       value=float(value), start=int(start), end=int(end), line=index)
        else:
            parsed = _parse_sales_line(line)
            if parsed is None:
                raise ValueError("无法完整解析所选行。")
            region, amount, unit, month, m_unit, year, y_unit = parsed
            for metric, raw, units in [("本月销售额", amount, unit), ("上月销售额", month, m_unit),
                                       ("上年同月销售额", year, y_unit)]:
                if raw is not None:
                    # No absolute month in this format. Never merge across goal scopes.
                    yield dict(subject=region, context="月报原文", metric=metric, unit=units,
                               value=float(raw), start=grant["created"] - 1, end=grant["created"], line=index)


def receipts(grant, goal):
    for n, step in enumerate(goal.steps, 1):
        if step.status not in ("blocked", "done") or not step.request_id:
            continue
        checks = step.audit.get("checks") or []
        for metric, value in [("验收通过数", sum(c["status"] == "passed" for c in checks)),
                              ("验收失败数", sum(c["status"] == "failed" for c in checks))]:
            if checks:
                yield dict(subject=f"步骤 {n}", context=step.request_id[:90], metric=metric, unit="项",
                           value=value, start=grant["created"] - 1, end=grant["created"], line=n)


class Sources:
    def __init__(self, service, reader: ObservationReader | None):
        self.service = service
        self.db = service.db
        self.reader = reader

    def _snapshot(self, grant, goal, now):
        if grant["kind"] == "file":
            if not self.reader:
                raise ValueError("没有可用的工作区读取器。")
            version, lines = self.reader.snapshot(grant["path"], grant["first_line"], grant["last_line"])
            rows = list(extract(grant, lines, now))
            if not rows:
                raise ValueError("文件没有可核验的记录。")
        else:
            rows = list(receipts(grant, goal))
            version = fingerprint(rows)
        if len(rows) > 100:
            raise ValueError("请缩小读取范围。")
        parsed = [WorldObservation.model_validate(dict(**row, source=grant["path"] or "目标验收回执",
                                                       ttl=grant["ttl"])).model_dump() for row in rows]
        return version, parsed

    def _update(self, grant, goal, now, *, opening=False):
        stale = now >= grant["expires"] or not goal or goal.status == "cancelled"
        version, rows = "", []
        status = "expired" if stale else "active"
        if not stale:
            try:
                version, rows = self._snapshot(grant, goal, now)
            except (ValueError, OSError, csv.Error, StopIteration):
                if opening:
                    raise ValueError("请检查文件路径、UTF-8 编码、行范围与记录格式。") from None
                status = "unavailable"
        grant["checked"] = now
        if status != grant.get("status") or version != grant.get("digest"):
            if len(self.db.decision_events("fact")) + len(rows) > 512:
                if opening:
                    raise ValueError("观察已达上限，请先清理。")
                version, rows, status = "", [], "unavailable"
            for f in self.db.decision_events("fact"):
                if f.get("grant_id") == grant["id"] and "replaced_at" not in f:
                    f["replaced_at"] = now
                    self.db.put_decision("fact", f["id"], f)
            if status != "active":
                for kind, key in self.db.decision_dependents(grant["id"]):
                    if kind == "fact":
                        self.service._invalidate(fact_id=key)
                        self.db.forget_decision("fact", key)
                    elif kind in ("panel", "inquiry"):
                        self.db.forget_decision(kind, key)
            grant.update(status=status, digest=version, revision=grant.get("revision", 0) + 1, count=len(rows))
            for row in rows:
                fact = dict(**row, id=uuid4().hex, version=fingerprint([version, row]),
                            origin=grant["kind"], goal_id=grant["goal_id"], grant_id=grant["id"],
                            source_digest=version, known=now, expires=grant["expires"], study=None)
                self.db.put_decision("fact", fact["id"], fact)
            self.service._invalidate(grant["goal_id"])
        self.db.put_decision("source_grant", grant["id"], grant)

    def refresh(self, session, now):
        grants = self.db.decision_events("source_grant")
        if grants:
            goals = {g.goal_id: g for g in self.service.manager.list(session)}
            for grant in grants:
                if grant["status"] not in ("expired", "revoked"):
                    self._update(grant, goals.get(grant["goal_id"]), now)

    def grant(self, session, data, now):
        goal = self.service._goal(session, data.get("goal_id"))
        if goal.status not in ("active", "blocked") or goal.revision != data.get("plan_revision"):
            raise ValueError("目标已变更。")
        config = SourceGrant.model_validate({k: data[k] for k in SourceGrant.model_fields if k in data})
        active = [g for g in self.db.decision_events("source_grant") if g["status"] in ("active", "unavailable")]
        if len(active) >= 8 or any(g["path"] == config.path and g["goal_id"] == goal.goal_id for g in active):
            raise ValueError("请勿重复授权同一来源，每个会话最多八份。")
        grant = dict(**config.model_dump(), goal_id=goal.goal_id, goal_title=goal.title, created=now, expires=now + config.ttl,
                     id=uuid4().hex, purpose="observe")
        self._update(grant, goal, now, opening=True)
        return grant

    def withdraw(self, key, now):
        grant = self.db.decision_event("source_grant", key)
        if not grant or grant["status"] == "revoked":
            raise ValueError("授权已失效。")
        dependents = self.db.decision_dependents(key)
        if grant["path"]:
            self.db.put_decision("withdrawn_source", sha256(grant["path"].encode()).hexdigest(),
                                 dict(at=now, goal_id=grant["goal_id"]))
        for kind, event in dependents:
            if kind == "fact":
                self.service._invalidate(fact_id=event)
                self.db.forget_decision(kind, event)
            elif kind in ("panel", "inquiry"):
                self.db.forget_decision(kind, event)
        tombstone = dict(id=key, goal_id=grant["goal_id"], status="revoked", revoked_at=now,
                         affected=len(dependents))
        self.db.put_decision("source_grant", key, tombstone)
        return tombstone
