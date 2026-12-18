"""Synthesize pure unit checks from replayed failures. No paths, amounts or approvals in a recipe."""

from decimal import Decimal

from human_agent.contracts import ReviewAction

# Canonical unit precision is part of the contract. No exchange rates or implicit rounding.
DOMAINS = {
    "amount": ("currency", "分", "元", 100),
    "duration": ("duration", "毫秒", "秒", 1000),
    "weight": ("mass", "克", "千克", 1000),
}
_EDGES = {
    "partition_keys": ("rows", "rows"),
    "version_pair": ("rows", "versions"),
    "unique_entity": ("versions", "pair"),
    **{d[0]: ("pair", "normalized") for d in DOMAINS.values()},
    "compare": ("normalized", "finding"),
}


def compile_recipe(metric, *, mapping=False):
    operations = ["version_pair", "unique_entity", DOMAINS[metric][0], "compare"]
    if mapping:
        operations.insert(0, "partition_keys")
    result, state = [], "rows"
    for op in operations:
        source, target = _EDGES[op]
        if state != source or len(result) >= 8:
            raise ValueError("无法安全组合核对方法。")
        result.append(
            ReviewAction(operation=op, accepts=source, produces=target).model_dump()
        )
        state = target
    return result


def remap(donor, metric):
    """Only the verified order of checks crosses domains. No values, paths or write operations."""
    allowed = {
        "parse": "partition_keys",
        "unique_key": "unique_entity",
        "amount": DOMAINS[metric][0],
        "recheck": "compare",
    }
    operations = [allowed[k] for k in donor["steps"] if k in allowed]
    if operations != ["partition_keys", "unique_entity", DOMAINS[metric][0], "compare"]:
        raise ValueError("源方法缺少经核验的身份、金额或复核步骤。")
    operations.insert(1, "version_pair")
    return [
        ReviewAction(
            operation=k, accepts=_EDGES[k][0], produces=_EDGES[k][1]
        ).model_dump()
        for k in operations
    ]


def execute(recipe, metric, rows):
    """Each packet represents a single business key. Multiple payments require a payment key."""
    if metric not in DOMAINS or not 1 <= len(rows) <= 100:
        return None
    if recipe == compile_recipe(metric, mapping=True):
        packets = {}
        for r in rows:
            key = (r["subject"], r["start"], r["end"])
            packets.setdefault(key, []).append(r)
        if len(packets) > 1 and not _compound(packets):
            return None
        observations = [
            execute(recipe[1:], metric, packet) for packet in packets.values()
        ]
        if not all(observations):
            return None
        matched = all(o["matched"] for o in observations)
        return dict(
            matched=matched,
            changed=any(o["changed"] for o in observations),
            old_matched=all(o["old_matched"] for o in observations),
            identities=len(observations),
            comparison="equivalent" if matched else "mismatch",
        )
    if recipe != compile_recipe(metric):
        return None
    _, small, base, factor = DOMAINS[metric]
    prior = current = legacy = None
    for step in recipe:
        op = step["operation"]
        if op == "version_pair":
            if len(rows) != 2 or {r["context"] for r in rows} != {"v1", "v2"}:
                return None
            first, last = sorted(rows, key=lambda r: r["context"])
        elif op == "unique_entity":
            if any(r["metric"] != metric for r in rows) or any(
                first[k] != last[k] for k in ("subject", "start", "end")
            ):
                return None
        elif op == "compare":
            if None in (prior, current, legacy):
                return None
            return dict(
                matched=prior == current,
                old_matched=prior == legacy,
                changed=legacy != current,
                comparison="equivalent" if prior == current else "mismatch",
            )
        else:
            if first["unit"] != small or last["unit"] not in (base, small):
                return None
            old, new = (Decimal(str(r["value"])) for r in (first, last))
            if (
                not old.is_finite()
                or not new.is_finite()
                or old <= 0
                or new <= 0
                or old % 1
                or (new * (factor if last["unit"] == base else 1)) % 1
            ):
                return None
            prior, legacy = old / factor, new / factor
            current = new if last["unit"] == base else legacy


def _compound(keys):
    """A split order must name every component explicitly, e.g. O17/P1 and O17/P2."""
    return (
        all(s.count("/") == 1 and all(s.split("/")) for s, _, _ in keys)
        and len({(s.split("/")[0], a, b) for s, a, b in keys}) == 1
    )


def independent(metric, rows, *, mapping=False):
    """Separate integer calculation in minor units. Ambiguous packets are not grades."""
    if mapping and 2 < len(rows) <= 100:
        keys = {(r["subject"], r["start"], r["end"]) for r in rows}
        if not _compound(keys) or len(keys) * 2 != len(rows):
            return None
        grades = [
            independent(metric, [r for r in rows if r["subject"] == subject])
            for subject, _, _ in keys
        ]
        return None if None in grades else all(grades)
    if metric not in DOMAINS or len(rows) != 2:
        return None
    a = [r for r in rows if r["context"] == "v1"]
    b = [r for r in rows if r["context"] == "v2"]
    if not a or not b:
        return None
    a, b = a[0], b[0]
    _, minor, major, scale = DOMAINS[metric]
    if (
        a["unit"] != minor
        or b["unit"] not in (minor, major)
        or len({(r["subject"], r["start"], r["end"], r["metric"]) for r in rows}) != 1
        or a["metric"] != metric
    ):
        return None
    x, y = Decimal(str(a["value"])), Decimal(str(b["value"]))
    if b["unit"] == major:
        y *= scale
    if min(x, y) <= 0 or x != int(x) or y != int(y):
        return None
    return int(x) == int(y)


def exam_unit(recipe, metric, unit, seed):
    """Small local screen, disjoint from formal evaluation. No examples saved."""
    _, minor, major, scale = DOMAINS[metric]
    mapping = recipe == compile_recipe(metric, mapping=True)
    passed = retained = refused = baseline = regressions = local = 0
    for i in range(unit, 70, 12):
        value = (seed % 997 + i + 1) * scale
        a = dict(
            subject=str(i),
            start=10,
            end=20,
            metric=metric,
            context="v1",
            unit=minor,
            value=value,
        )
        b = dict(a, context="v2", unit=major, value=value // scale)
        rows = [a, b] if i % 2 else [b, a]
        if 30 <= i < 60:
            b.update(unit=minor, value=value + int(i % 2))
        elif i >= 60:
            if i % 5 == 0:
                rows.extend([dict(b, value=b["value"] + 1)])
            elif i % 5 == 1:
                b["subject"] += "-other"
            elif i % 5 == 2:
                b["unit"] = "?"
            elif i % 5 == 3:
                b["context"] = "unknown"
            else:
                b["end"] += 1
        if mapping and (i < 10 or i >= 60):
            for r in rows:
                r["subject"] += "/p1"
            rows.extend(
                [
                    dict(a, subject=str(i) + "/p2", value=scale),
                    dict(b, subject=str(i) + "/p2", value=1),
                ]
            )
        expected = independent(metric, rows, mapping=mapping)
        if i < 30:
            plain = execute(compile_recipe(metric), metric, rows)
            local += int(plain is not None and plain["matched"] == expected)
        actual = execute(recipe, metric, rows)
        if i >= 60:
            refused += int(actual is None and expected is None)
        else:
            correct = bool(actual and actual["matched"] == expected)
            old = (a["value"] == b["value"]) == expected
            regressions += int(old and not correct)
            if i < 30:
                baseline += int(old)
                passed += int(correct)
            else:
                retained += int(correct)
    return dict(
        passed=passed,
        local=local,
        baseline=baseline,
        retained=retained,
        refused=refused,
        regressions=regressions,
    )


def results(units):
    totals = {k: sum(s[k] for s in units) for k in units[0]}
    valid = (
        len(units) == 12
        and totals["passed"] >= 24
        and totals["passed"] - totals["baseline"] >= 3
        and totals["retained"] == 30
        and totals["refused"] == 10
        and not totals["regressions"]
    )
    return dict(**totals, synthetic=True, valid=valid, total=70)
