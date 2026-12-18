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
