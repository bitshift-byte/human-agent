"""Phase 5 observations. Absence of a measurement is distinct from a measured zero."""

from collections import Counter, defaultdict
from statistics import fmean

from .metrics import TARGETS, _BOOLEAN

PHASE5_TARGETS = {
    **TARGETS, "autonomous_correction": .80, "skill_match": .90,
    "manual_rework": -.40, "cost_micros": -.20,
}
MISSING = {
    "first_pass": "缺少首次结果或验收回执",
    "autonomous_correction": "缺少修订前判定或复验回执",
    "skill_match": "缺少预标注或选择回执",
    "repeated_errors": "错误无法分类",
    "elapsed_ms": "执行时长不完整",
    "tokens": "决策用量不完整",
    "manual_rework": "缺少明确纠错轮次记录",
    "cost_micros": "缺少调用或计费明细",
    "proactive_helpful": "尚无有效评价",
}


def phase5_metrics(rows: list[dict]) -> dict:
    metrics = {}
    for name, target in PHASE5_TARGETS.items():
        eligible = [row for row in rows if name in row.get("applicable", row)]
        values = [row[name] for row in eligible if row.get(name) is not None]
        missing = Counter(row.get("missing", {}).get(name, MISSING[name])
                          for row in eligible if row.get(name) is None)
        kind = "absolute_gte" if name in ("autonomous_correction", "skill_match") else (
            "absolute_gt" if name == "proactive_helpful" else "relative"
        )
        metrics[name] = {
            "value": fmean(values) if values else None, "samples": len(values),
            "numerator": sum(values) if values and name in _BOOLEAN else None,
            "target": target, "target_kind": kind, "applicable": len(eligible),
            "missing": dict(missing),
        }
    return metrics


def goal_costs(calls: list[dict], visible_requests: set[str]) -> tuple[list[dict], dict]:
    """Count the entire goal once, even when planning and retries have separate request IDs."""
    visible = {c["goal_id"] for c in calls if c["request_id"] in visible_requests}
    grouped = defaultdict(list)
    for call in calls:
        if call["goal_id"] in visible:
            grouped[call["goal_id"]].append(call)
    rates = {c["rate_version"] for group in grouped.values() for c in group if c["rate_version"]}
    rows, totals = [], Counter()
    for group in grouped.values():
        reason = ""
        if len(rates) > 1:
            reason = "单价版本不一致"
        elif any(not c["total"] for c in group):
            reason = "调用用量不完整"
        elif any(not c["rate_version"] or type(c["cost_micros"]) is not int or c["cost_micros"] < 0
                 for c in group):
            reason = "单价或费用不完整"
        if reason:
            rows.append({"cost_micros": None, "missing": {"cost_micros": reason}})
            continue
        rows.append({"cost_micros": sum(c["cost_micros"] for c in group)})
        for call in group:
            role = call["role"]
            if role not in ("planning", "decision", "review", "specialist", "semantic"):
                role = "other"
            totals[role] += call["cost_micros"]
    return rows, dict(totals)
