"""Small, auditable interventions and bounded two-stage action comparison."""

from math import isfinite, ceil
from statistics import median, fmean

from human_agent.contracts import ControlledStudy

HYPOTHESES = (
    ("版本差异", "同一负载下切换版本，比较指标与分段耗时", "两档负载下版本差都消失"),
    ("负载变化", "固定版本后改变请求量，核对等待时间", "改变负载后指标保持稳定"),
    ("缓存与环境", "预热后比较命中率，同步测未改动的对照接口", "命中率相近且对照接口稳定"),
)


def analyze(study):
    result = {
        "hypotheses": [dict(cause=c, probe=p, refute=r) for c, p, r in HYPOTHESES],
        "level": "unknown",
        "summary": "目前只能确认观察值。请提供相同口径的版本和负载对照记录。",
    }
    if not study:
        return result
    data = ControlledStudy.model_validate(study)
    if not data.matched or not data.controlled:
        result["summary"] = "条件不可比，暂不归因。请核对请求集、区域、预热与版本。"
    elif data.control_drift or data.failure_rate_exceeded:
        result["summary"] = "对照漂移或失败率异常，暂停归因并先排查试验环境。"
    elif min(map(len, data.samples)) < 3:
        result["summary"] = "每组至少需要三轮观测，暂不归因。"
    else:
        a, b, c, d = map(median, data.samples)
        result.update(
            level="conditional",
            medians=[a, b, c, d],
            effects=dict(version=[b - a, d - c], load=[c - a, d - b], interaction=d - c - b + a),
            summary=f"按提供的四组对照，低、高负载下版本差为 {b - a:g} 和 {d - c:g}，"
            f"两版的负载差为 {c - a:g} 和 {d - b:g}，交互项为 {d - c - b + a:g}。"
            "仅适用于这些条件，仍须核对具体调用记录。",
        )
    return result


def compare_actions(minutes, replay, inspect, *, blocked="", durations=()):
    # End-to-end clock includes waiting for approvals. Never infer a faster limit from a tiny sample.
    recent = sorted(durations[-50:])
    typical, conservative = 4, 5
    if len(recent) >= 5:
        typical = max(1, ceil(median(recent) / 60))
        conservative = max(typical, ceil(recent[ceil(0.9 * len(recent)) - 1] / 60))
    options = []
    for key, label, allowed, benefit, estimate, upper, next_step in (
        ("inspect", "只读核对", inspect, 2, typical, conservative, "核对采样条件，缺材料时暂停"),
        ("replay", "隔离对照", replay, 8, 16, 18, "检查失败率与对照漂移，异常时停止"),
        ("change", "修改生产状态", False, 0, 0, 0, "不在预演权限内"),
    ):
        reason = (
            blocked
            or ("" if allowed else "未获得该操作的权限或材料")
            or ("保守耗时超过可用预算" if upper > minutes else "")
        )
        if benefit - estimate * 0.25 <= 0 and not reason:
            reason = "预计耗时过长，请缩小步骤范围"
        options.append(
            dict(
                key=key,
                label=label,
                eligible=not reason,
                reason=reason,
                estimate=estimate,
                upper=upper,
                score=None if reason else benefit - estimate * 0.25,
                next_step=next_step,
            )
        )
    best = max((o for o in options if o["eligible"]), key=lambda x: (x["score"], -x["upper"]), default=None)
    return dict(
        options=options,
        selected=best["key"] if best else "wait",
        advice=best["next_step"] if best else blocked or "请补充材料、权限或时间预算。",
    )


def calibrate(records):
    rows = [(p, y) for p, y in records if y is not None and p is not None]
    if any(not isfinite(p) or not 0 <= p <= 1 or y not in (0, 1) for p, y in rows):
        raise ValueError("预测或结果超出范围。")
    bins = []
    for k in range(5):
        group = [(p, y) for p, y in rows if min(4, int(5 * p)) == k]
        if group:
            bins.append(
                dict(n=len(group), predicted=fmean(p for p, _ in group), observed=fmean(y for _, y in group))
            )
    return dict(
        observed=len(rows),
        missing=len(records) - len(rows),
        bins=bins,
        brier=fmean((p - y) ** 2 for p, y in rows) if rows else None,
        calibrated=len(rows) >= 100 and len(rows) >= 0.9 * len(records),
    )


class ExperienceLedger:
    """Compact projection of the existing delivery journal. No model verdict or raw text."""

    @staticmethod
    def attempt(ticket, result):
        return dict(
            id=ticket.task_id, organ=ticket.organ_id, round=ticket.followup_round,
            exit_code=result.exit_code, verification=result.verification_passed,
            steps=result.steps_taken, duration_ms=result.duration_ms,
            hints=list(ticket.routing.get("intuition_item_ids") or ())[:8],
            failed_checks=sorted({c["key"] for c in result.initial_checks or result.bundle_checks
                                  if c.get("key") and c.get("status") == "failed"})[:16],
        )

    @staticmethod
    def outcome(ticket, result, audit, *, blocked=False):
        """A successful process alone says nothing about the requested deliverable."""
        if (blocked or result.needs_input or result.spinal_violation or result.approval_denied
                or result.merge_approved is False or result.baseline_approved is False
                or result.task_id != ticket.task_id or result.organ_id != ticket.organ_id):
            return "unknown"
        if audit:
            status = audit.get("outcome")
            checks = [c for c in (audit.get("checks") or []) if c.get("severity") != "soft"]
            if (audit.get("legacy") or not checks or any(
                    c.get("key") in {"source", "publication"} and c.get("status") != "passed"
                    for c in checks)):
                return "unknown"
            if status == "failed":
                mismatch = any(c.get("status") == "failed" and c.get("key") != "execution" for c in checks)
                return "failed" if mismatch else "unknown"
            if status != "passed" or any(c.get("status") != "passed" for c in checks):
                return "unknown"
        elif not (result.verification_passed is True and result.verification_exit_code == 0):
            return "failed" if result.verification_passed is False and (result.verification_exit_code or 0) > 0 else "unknown"
        if (not result.success or result.exit_code != 0 or result.learning_outcome is False
                or result.verification_passed is False or result.verification_exit_code not in (None, 0)):
            return "unknown"
        return "passed"

    @staticmethod
    def first_error(experience, key):
        """A final check after a rewrite cannot certify the original draft."""
        if experience.get("first_pass") is None:
            return None
        if key in experience["first_failed"]:
            return True
        if not experience["reworked"] and key in experience["passed_checks"]:
            return False
        return None

    @staticmethod
    def summarize(row, audit, outcome):
        prediction = row.get("prediction") or {}
        attempts = row.get("attempts", [])
        initial = [c for c in (audit.get("first_checks") or audit.get("checks", [])) if c.get("severity") != "soft"]
        failures = sorted({c["key"] for c in initial
                           if c.get("key") and c.get("status") == "failed"})
        if row.get("round", 0):
            # A late attempt cannot tell us which checks the original draft failed.
            failures = attempts[0].get("failed_checks", []) if len(attempts) > 1 else []
        passed = sorted({c["key"] for c in audit.get("checks", [])
                         if c.get("severity") != "soft" and c.get("key") and c.get("status") == "passed"})
        rework = bool(row.get("round") or audit.get("corrected") or audit.get("repair_count"))
        repairs = audit.get("repair_count", 0)
        rework_count = row.get("round", 0) + repairs if (
            type(repairs) is int and repairs >= 0 and (repairs or not audit.get("corrected"))
        ) else None
        first = None if outcome == "unknown" else outcome == "passed" and not rework and not failures
        if not failures and any(c.get("status") == "unknown" for c in initial):
            first = None
        probability = prediction.get("first_pass_probability")
        return dict(
            version=1, root=row["root"], request=row.get("request"), topic=row.get("topic", ""),
            prediction=prediction, attempts=attempts, first_pass=first, first_failed=failures,
            passed_checks=passed, outcome=outcome, reworked=rework, rework_count=rework_count,
            prediction_error=round(int(first) - probability, 4) if probability is not None and first is not None else None,
            duration_ms=sum(a["duration_ms"] for a in attempts), steps=sum(a["steps"] for a in attempts),
            habits=row.get("habits", []), concepts=row.get("concepts", []),
            hints=attempts[0]["hints"] if attempts else [],
        )

    @classmethod
    def review(cls, ticket, result, audit, *, blocked=False):
        delivery = ticket.routing.get("delivery") or {}
        row = dict(delivery, root=ticket.root_task_id or ticket.task_id, request=ticket.request_id,
                   topic=ticket.topic_id, round=ticket.followup_round,
                   attempts=[*ticket.prior_attempts, cls.attempt(ticket, result)])
        return cls.summarize(row, audit, cls.outcome(ticket, result, audit, blocked=blocked))
