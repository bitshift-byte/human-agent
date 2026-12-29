"""Pure aggregation and partial-failure helpers for parallel orchestration waves."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath

from human_agent.contracts import (
    DELIVERABLE_TEXT_LIMIT,
    LimbStepSpec,
    OrganResult,
    PLAN_ORGAN_LABELS,
    sanitize_deliverable_text,
)


def _trim_report(text: str, limit: int) -> str:
    if len(text) <= limit:
        return sanitize_deliverable_text(text, limit)
    marker = "\n…"
    target = max(0, limit - len(marker))
    cut = text.rfind("\n", int(target * 0.65), target + 1)
    if cut > 0:
        return sanitize_deliverable_text(text[:cut].rstrip() + marker, limit)
    return sanitize_deliverable_text(text, limit)


def build_plan_deliverable(
    steps: Sequence[LimbStepSpec],
    results: Mapping[str, OrganResult],
    *,
    handoff_steps: set[str],
    outputs: Sequence[str],
    revisions: int,
    reviewer: str | None,
) -> str:
    """Combine terminal plan outputs into one bounded deliverable markdown block."""
    if reviewer:
        review = results[reviewer].document_review
        assert review is not None and review.verdict == "pass"
        label = "已修正并复验通过" if revisions else "已完成并复核通过"
        files = "、".join(PurePosixPath(p).name for p in outputs)
        return sanitize_deliverable_text(f"{label}。{files}\n\n{review.summary}")

    terminal_steps = [
        step
        for step in steps
        if step.expected_result in {"inspect", "file"}
        and (
            step.step_id not in handoff_steps
            or ((res := results.get(step.step_id)) is not None and not res.success)
        )
    ]
    organ_counts = Counter(step.organ_id for step in terminal_steps)
    reports: list[tuple[str, str]] = []
    for step in terminal_steps:
        result = results.get(step.step_id)
        if result is None:
            continue
        base_label = PLAN_ORGAN_LABELS.get(step.organ_id, "结果")
        label = f"{base_label}（{step.step_id}）" if organ_counts[step.organ_id] >= 2 else base_label
        if result.success:
            text = sanitize_deliverable_text(
                result.deliverable_text or result.structured_findings or result.one_line_summary
            )
        else:
            detail = sanitize_deliverable_text(
                result.command_summary or result.one_line_summary or "执行失败", 300
            )
            text = f"未完成：{detail}"
        if text:
            reports.append((label, text))

    if len(reports) < 2:
        return reports[0][1] if reports else ""

    headings = ["" if text.startswith("#") else f"### {label}\n" for label, text in reports]
    bodies = [text for _, text in reports]
    remaining = DELIVERABLE_TEXT_LIMIT - sum(map(len, headings)) - 2 * (len(bodies) - 1)
    # Short reports use only their share, leaving the rest for longer reports.
    for rank, index in enumerate(sorted(range(len(bodies)), key=lambda i: len(bodies[i]))):
        share = remaining // (len(bodies) - rank)
        bodies[index] = _trim_report(bodies[index], share)
        remaining -= len(bodies[index])
    return "\n\n".join(heading + body for heading, body in zip(headings, bodies))


def summarize_partial_read_only(
    steps: Sequence[LimbStepSpec],
    results: Mapping[str, OrganResult],
) -> str:
    """Summarize mixed outcomes for a pure read-only parallel inspection plan."""
    total = len(steps)
    ok_count = sum(1 for step in steps if (r := results.get(step.step_id)) is not None and r.success)
    failed_names = [
        f"{PLAN_ORGAN_LABELS.get(step.organ_id, step.organ_id)}（{step.step_id}）"
        for step in steps
        if (r := results.get(step.step_id)) is not None and not r.success
    ]
    joined = "、".join(failed_names)
    return f"并行检查部分完成（{ok_count}/{total} 步成功）；失败步骤：{joined}。"[:320]
