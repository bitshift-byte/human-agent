"""Pure evaluation arithmetic. Unknown measurements never become zero or a win."""

from __future__ import annotations

import math
import random
from collections import defaultdict
from statistics import fmean
from typing import Any

# Fractional targets. Relative changes are ratios, not percentage points.
TARGETS = {
    "first_pass": .15, "repeated_errors": -.5, "elapsed_ms": -.2, "tokens": -.2, "proactive_helpful": .8,
    "autonomous_correction": .6, "skill_match": .85,
}
_ABSOLUTE = {"proactive_helpful", "autonomous_correction", "skill_match"}
_BOOLEAN = {"first_pass", "repeated_errors", "passed", *_ABSOLUTE}
COSTS = ("user_wait_ms", "end_to_end_ms", "planning_tokens", "review_tokens", "specialist_tokens")


def skill_accuracy(allowed: list[str] | None, selected: str | None) -> bool | None:
    """A frozen empty set means abstention. Missing labels or missing decisions stay unknown."""
    if allowed is None or selected is None:
        return None
    if (not isinstance(allowed, list) or not all(isinstance(s, str) and s for s in allowed)
            or not isinstance(selected, str)):
        raise ValueError("Invalid skill label or selection")
    return selected in allowed if allowed else selected == ""


def summarize_costs(rows: list[dict]) -> dict:
    costs = {}
    for name in COSTS:
        values = [n for row in rows if type(n := row.get(name)) is int and n >= 0
                  and (n > 0 or name.endswith("_ms")) and not row.get(name + "_incomplete")]
        costs[name] = {"value": fmean(values) if values else None, "samples": len(values)}
    return costs


def summarize(rows: list[dict]) -> dict:
    metrics = {}
    for name, target in TARGETS.items():
        values = [row[name] for row in rows if row.get(name) is not None]
        metrics[name] = {
            "value": fmean(values) if values else None, "samples": len(values),
            "target": target, "target_kind": "absolute_gt" if name in _ABSOLUTE else "relative",
            "numerator": sum(values) if values and name in _BOOLEAN else None,
        }
    return metrics


def _indexed(report: dict, *, allow_unknown: bool = False) -> dict[tuple[str, int], dict]:
    repeats = report.get("repeats")
    if (report.get("schema") != 1 or report.get("mode") not in ("offline", "live", "growth", "paired")
            or type(repeats) is not int or repeats < 1 or not report.get("source")
            or not isinstance(report.get("controls"), dict) or not report["controls"].get("suite")):
        raise ValueError("Missing evaluation provenance")
    rows = {}
    for row in report["trials"]:
        key = row["id"], row["repeat"]
        unknown = allow_unknown and "passed" in row and row["passed"] is None and row.get("first_pass") is None
        if (not isinstance(key[0], str) or not key[0] or type(key[1]) is not int or not 0 <= key[1] < repeats
                or key in rows or (not unknown and type(row.get("passed")) is not bool)
                or (row.get("first_pass") is True and not row["passed"])):
            raise ValueError("Invalid or duplicate trial")
        for name in TARGETS:
            value = row.get(name)
            if value is None:
                continue
            if name in _BOOLEAN:
                valid = type(value) is bool
            elif name == "tokens":
                valid = type(value) is int and value > 0
            else:
                valid = type(value) in (int, float) and math.isfinite(value) and value >= 0
            if not valid:
                raise ValueError(f"Invalid observation for {name}")
        rows[key] = row
    if not rows or len(rows) != len({key[0] for key in rows}) * repeats:
        raise ValueError("Missing repetitions")
    return rows


def _interval(deltas: list[float]) -> list[float] | None:
    """Percentile bootstrap over independent tasks, keeping all repeats together."""
    if len(deltas) < 2:
        return None
    rng = random.Random(1217)
    estimates = sorted(fmean(rng.choices(deltas, k=len(deltas))) for _ in range(1000))
    return [estimates[24], estimates[974]]


def compare(baseline: dict, current: dict, *, approved: bool = False,
            additional_metrics: tuple[str, ...] = (), allow_unknown: bool = False) -> dict[str, Any]:
    if approved and allow_unknown:
        raise ValueError("Release comparisons require complete verdicts")
    before = _indexed(baseline, allow_unknown=allow_unknown)
    after = _indexed(current, allow_unknown=allow_unknown)
    if before.keys() != after.keys() or any(
        baseline[field] != current[field] for field in ("mode", "controls", "repeats")
    ):
        raise ValueError("Baseline and current tasks, repetitions or controls differ")
    result: dict[str, Any] = {
        "independent_tasks": len(before) // current["repeats"], "paired_runs": len(before),
        "baseline_source": baseline["source"], "metrics": {},
    }
    for name in ("passed", *TARGETS, *additional_metrics):
        groups: dict[str, list[tuple[float, float]]] = defaultdict(list)
        for key in sorted(before):
            left, right = before[key].get(name), after[key].get(name)
            if left is not None and right is not None:
                groups[key[0]].append((left, right))
        # A partially observed task must not outweigh or selectively drop its harder trials.
        groups = {k: v for k, v in groups.items() if len(v) == current["repeats"]}
        deltas = {k: fmean(y - x for x, y in v) for k, v in groups.items()}
        if name == "passed":
            result["improved"] = [k for k, d in deltas.items() if d > 0]
            result["regressed"] = [k for k, d in deltas.items() if d < 0]
        pairs = [pair for task in groups.values() for pair in task]
        base = fmean(x for x, _ in pairs) if pairs else None
        now = fmean(y for _, y in pairs) if pairs else None
        diff = fmean(deltas.values()) if deltas else None
        relative = diff / base if base else None
        interval = _interval(list(deltas.values()))
        met = None
        # Only the controlled importer can opt in. Eligibility must be known for *both*
        # arms, including negative examples. Never choose a favourable subset of repeats.
        eligible = {key for key in before if name in before[key].get("applicable", [])
                    or name in after[key].get("applicable", [])}
        complete = bool(eligible) and len(pairs) == len(eligible) and all(
            name in before[key]["applicable"] and name in after[key]["applicable"] for key in eligible
        )
        if (approved and current["mode"] == "paired" and result["independent_tasks"] >= 60
                and current["repeats"] >= 3 and baseline["source"] != current["source"]
                and interval and name in TARGETS and complete):
            if name in _ABSOLUTE:
                met = now > TARGETS[name]
            elif relative is not None and not interval[0] <= 0 <= interval[1]:
                met = relative >= TARGETS[name] if name == "first_pass" else relative <= TARGETS[name]
        result["metrics"][name] = {
            "baseline": base, "current": now, "delta": diff, "relative_change": relative,
            "paired_runs": len(pairs), "tasks": len(groups), "delta_ci95": interval, "target_met": met,
            "applicable_runs": len(eligible) if current["mode"] == "paired" else None,
        }
    return result
