"""Read-only monthly report checks and a closed, single-span repair language."""

from hashlib import sha256

from .checks import evaluate
from .records import CITATION, RATES, change_rate, period_key, records


# An operation can consume only a previously computed, typed result. There is
# no expression interpreter or caller supplied mapping of names to functions.
_INPUTS = {
    "parse": (),
    "unique_key": ("parse",),
    "amount": ("unique_key",),
    "mom": ("amount",),
    "yoy": ("amount",),
    "locate": ("unique_key",),
    "counterexample": ("parse",),
    "replace_line": ("locate", "amount", "counterexample"),
    "recheck": ("replace_line",),
}


def citation_plan(fields):
    """Compile the checks required by the observed failures, including their dependencies."""
    if not {"citation", "number"} <= set(fields) <= {"citation", "number", *RATES}:
        raise ValueError("未找到可组合的月报核验动作。")
    needed = {"recheck", *(set(fields) & RATES.keys())}
    for action in reversed(_INPUTS):
        if action in needed:
            needed.update(_INPUTS[action])
    return [action for action in _INPUTS if action in needed]


def citation_scope(spec):
    return bool(
        spec.get("enhanced") and spec.get("repairable") and spec.get("kind") == "document"
        and spec.get("metric") == "销售额" and len(spec.get("entities", ())) == 1
        and spec.get("periods") == [spec.get("period")]
        and spec["period"] not in ("上月", "上年同月")
        and {"citation", "number"} <= set(spec["required"]) and "review" not in spec["required"]
        and spec["artifact"].lower().endswith((".txt", ".md"))
        and len(spec["sources"]) == 1 and spec["sources"][0].get("digest")
    )


def _key(spec):
    return spec["entities"][0], spec["period"]


def _rows(spec, sources):
    path = spec["sources"][0]["path"]
    if not sources or set(sources) != {path}:
        raise ValueError("当前来源不可用。")
    return [r for r in records(spec, path, sources[path], source=True) if r.field == "number"]


def _amounts(spec, text, sources):
    # Recalculate without consulting either the citation or another reviewer's outcome.
    rows = _rows(spec, sources)
    by_key = {r.key: r.normalized for r in rows}
    entity, month = _key(spec)
    if len(rows) != len(by_key) or (entity, month) not in by_key:
        raise ValueError("请确认地区与期间对应的唯一销售记录。")
    current = by_key[entity, month]
    claims = list(records(spec, spec["artifact"], text))
    if sorted(r.field for r in claims) != sorted(set(spec["required"]) & {"number", *RATES}):
        raise ValueError("请核对要求的指标。")
    for claim in claims:
        if claim.key != (entity, month):
            raise ValueError("报告对象或期间不一致。")
        if claim.field == "number":
            if claim.normalized != current or spec["unit"] and claim.unit != spec["unit"]:
                return False, "本期金额或单位不符。"
        else:
            prior = period_key("上月" if claim.field == "mom" else "上年同月", month)
            base = by_key.get((entity, prior))
            if base is None or base <= 0:
                raise ValueError("请补充唯一且为正的基期金额。")
            if claim.value != change_rate(current, base) or claim.direction and claim.direction * (current - base) <= 0:
                return False, "变化率或方向不符。"
    return True, "单位、金额与所需变化率均可复算。"


def _location(spec, text, sources):
    index = [r for r in _rows(spec, sources) if r.key == _key(spec)]
    refs = list(CITATION.finditer(text))
    claims = list(records(spec, spec["artifact"], text))
    if len(index) != 1 or len(refs) != 1 or refs[0][1] != spec["sources"][0]["path"]:
        raise ValueError("请确认当前文件中的唯一地区记录和引文。")
    ref = refs[0]
    if not claims or any(r.refs != (f"{ref[1]}:L{ref[2]}",) or r.key != _key(spec) for r in claims):
        raise ValueError("引文未唯一绑定到本行结论。")
    line = index[0].line
    return int(ref[2]) == line, f"按地区和月份应引用第 {line} 行。", line


def _counterexample(spec, text, sources):
    rows = _rows(spec, sources)
    matches = [r for r in rows if r.key == _key(spec)]
    if len(matches) != 1:
        raise ValueError("请确认采用哪条地区记录。")
    current = matches[0]
    others = [r for r in rows if r.entity != current.entity and r.normalized == current.normalized]
    if any(r.line == current.line for r in others):
        raise ValueError("同一行有多个地区的同额记录，请人工核对。")
    return True, f"已排查 {len(others)} 条异地同额记录。"


def citation_reviews(spec, text, sources):
    """Each deterministic reviewer gets only the frozen spec, source and candidate."""
    result = []
    for role, check, stop in (
        ("amount", _amounts, "金额、单位、基期或变化方向不符"),
        ("citation", _location, "行号与地区、期间不匹配"),
        ("counterexample", _counterexample, "重复主键或同一行存在异地同额记录"),
    ):
        try:
            passed, reason, *line = check(spec, text.removeprefix("\ufeff"), sources)
        except ValueError as exc:
            passed, reason, line = None, str(exc), []
        result.append(dict(role=role, status="unknown" if passed is None else "passed" if passed else "failed",
                           detail=reason, stop=stop, line=line[0] if line else None))
    return result


def citation_fields(spec):
    return sorted(set(spec["required"]) & {"citation", "number", *RATES})


def citation_gap(reviews):
    return [r["status"] for r in reviews] == ["passed", "failed", "passed"]


def relocate_citation(spec, text, sources, steps):
    """Execute the compiled action list. No operation has a file or command handle."""
    if not citation_scope(spec) or steps != citation_plan(citation_fields(spec)):
        return None
    body = text.removeprefix("\ufeff")
    try:
        for action in steps:
            if action == "parse":
                rows = _rows(spec, sources)
                claims = list(records(spec, spec["artifact"], body))
                if sorted(r.field for r in claims) != sorted(set(spec["required"]) & {"number", *RATES}):
                    return None
            elif action == "unique_key":
                index = {r.key: r for r in rows}
                if len(index) != len(rows) or any(c.key != _key(spec) for c in claims):
                    return None
                current = index[_key(spec)]
            elif action == "amount":
                amount = next(c for c in claims if c.field == "number")
                if amount.normalized != current.normalized or spec["unit"] and amount.unit != spec["unit"]:
                    return None
            elif action in RATES:
                month = period_key("上月" if action == "mom" else "上年同月", current.period)
                base = index[current.entity, month]
                claim = next(c for c in claims if c.field == action)
                if change_rate(current.normalized, base.normalized) != claim.value:
                    return None
            elif action == "locate":
                matched, _, line = _location(spec, body, sources)
                if matched:
                    return None
            elif action == "counterexample":
                _counterexample(spec, body, sources)
            elif action == "replace_line":
                ref = CITATION.search(text)
                start, end = ref.span(2)
                draft = text[:start] + str(line) + text[end:]
            elif action == "recheck":
                checks = evaluate(spec, path=(True, ""), text=draft.removeprefix("\ufeff"), sources=sources)
                if not checks or any(c["status"] != "passed" for c in checks):
                    return None
                patch = dict(field="citation", old=ref[2], value=str(line), source=f"{ref[1]}:L{line}",
                             line=len(text[:start].splitlines()), start=start, end=end,
                             context=sha256(text.encode()).hexdigest())
                return draft, patch
    except (ValueError, StopIteration, KeyError):
        return None


def citation_pattern(spec, text, sources, reviews):
    """Keep replay features free of entity names, amounts and absolute line numbers."""
    rows = _rows(spec, sources)
    actual = next(r for r in rows if r.key == _key(spec))
    cited = int(CITATION.search(text)[2])
    same = any(r.line == cited and r.entity != actual.entity and r.normalized == actual.normalized for r in rows)
    return dict(earlier=reviews[1]["line"] < cited, same_amount=same)
