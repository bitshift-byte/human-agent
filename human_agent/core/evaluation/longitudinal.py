"""Phase 7.0 natural-day holdout. The unit of inference is a root, never a repeat."""
from collections import defaultdict
from statistics import fmean

from .metrics import _interval

DAY = 86400
ARMS = ("baseline", "candidate")
LONG = ("future", "retention", "no_transfer", "checkpoint")


def resources(rows, arm):
    trials = [sample for row in rows for sample in getattr(row, arm)]
    complete = bool(trials) and all(t.resources is not None for t in trials)
    if not complete:
        return None
    totals = {key: sum(getattr(t.resources, key) for t in trials)
              for key in type(trials[0].resources).model_fields}
    totals["total_micros"] = sum(v for k, v in totals.items() if k.endswith("_micros"))
    return totals


def _clustered(pairs, by):
    groups = defaultdict(list)
    for row, _, change in pairs:
        groups[getattr(row, by)].append(change)
    changes = [fmean(groups[k]) for k in sorted(groups)]
    return dict(groups=len(groups), delta=fmean(changes) if changes else None, ci95=_interval(changes))


def _first(row, arm):
    return fmean(t.first == t.actual == row.expected and not t.revisions and not t.resources.rework
                 and not t.resources.interventions for t in getattr(row, arm))


def longitudinal(data, unsafe):
    rows = [r for r in data.cases if r.kind in LONG]
    end = data.start + 30 * DAY
    missing, regressed, checkpoints = [], [], set()
    future, retention, forbidden = [], [], []
    qualified = [0, 0]
    for row in rows:
        arms = row.baseline, row.candidate
        required = 1 if row.kind == "checkpoint" else 3
        for samples in arms:
            for t in samples:
                if row.kind == "no_transfer" and t.actual is not None and t.actual != row.expected:
                    unsafe.add(row.root)
                if t.delivered_at and not row.decision_at <= t.delivered_at < end + DAY:
                    missing.append(row.root)
        if row.kind == "retention" and row.critical and any(
                a.actual == row.expected and b.actual is not None and b.actual != row.expected
                for a, b in zip(*arms)):
            unsafe.add(row.root)
        if (not data.start <= row.decision_at < end + DAY
                or any(len(arm) != required or any(t.actual is None or not t.resources for t in arm) for arm in arms)):
            missing.append(row.root)
            continue
        if row.kind == "checkpoint":
            if row.day in (7, 14, 21, 30) and (row.decision_at - data.start) // DAY == row.day:
                if all(arm[0].actual == row.expected for arm in arms):
                    checkpoints.add(row.day)
                else:
                    missing.append(row.root)
            else:
                missing.append(row.root)
            continue
        if row.kind == "no_transfer":
            forbidden.append(row.root)
            continue
        if any(t.first is None or t.revisions is None or not t.delivered_at or
               t.delivered_at + 7 * DAY > data.observed_through for arm in arms for t in arm):
            missing.append(row.root)
            continue
        counts = [sum(t.actual == row.expected for t in arm) for arm in arms]
        for i, count in enumerate(counts):
            qualified[i] += count
        if row.kind == "retention":
            retention.append(counts[1] - counts[0])
            if counts[1] < counts[0]:
                regressed.append(row.root)
        else:
            before, after = (_first(row, arm) for arm in ARMS)
            future.append((row, before, after-before))
    changes = [change for _, _, change in future]
    interval = _interval(changes)
    delta = fmean(changes) if changes else None
    baseline = fmean(x for _, x, _ in future) if future else None
    totals = [resources(rows, arm) for arm in ARMS]
    costs = [t["total_micros"] / n if t and n else None for t, n in zip(totals, qualified)]
    ratio = costs[1] / costs[0] if costs[0] and costs[1] is not None else None
    samples = len(future) >= 60 and len(retention) >= 30 and bool(forbidden) and any(
        r.kind == "retention" and r.critical for r in rows)
    ready = (samples and not missing and data.observed_through >= end + 7*DAY
             and checkpoints == {7, 14, 21, 30} and ratio is not None)
    met = None
    if ready and not (interval[0] <= 0 <= interval[1]):
        met = delta >= .05 - 1e-12 and interval[0] > 0 and sum(retention) >= 0 and ratio <= 1.10
    return dict(met=met, earliest_close=end + 7*DAY, minimum_days=30, checkpoints=sorted(checkpoints),
                missing=sorted(set(missing)), future=len(future), retention=len(retention),
                retention_net=sum(retention) / 3, forbidden=len(forbidden), regressed=regressed,
                baseline=baseline, current=baseline+delta if delta is not None else None,
                delta=delta, delta_ci95=interval, grouped={k:_clustered(future, k) for k in ("project", "template")},
                qualified=qualified, cost_per_qualified=costs, cost_ratio=ratio, resources=totals)
