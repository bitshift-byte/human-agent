"""Local synthetic regression screening. No file reads, model calls or production holdouts."""

from hashlib import sha256

from .checks import evaluate, suggest_repair
from .citations import relocate_citation
from .requirements import compile_requirements


def _case(fields, family, n, seed):
    # The compiler has no access to the answer. The evaluator constructs expected
    # bytes from the placement, independently of the locator and numeric checks.
    x = n + seed
    entity, other = (("华北", "东北"), ("华中", "西南"), ("华南", "华西"))[x % 3]
    factor = 1 + x % 67
    scale, unit = (10000, "元") if x % 2 else (1, "万元")
    source = f"{entity}本月销售额 {120*factor*scale} {unit}，上月 {100*factor*scale} {unit}，上年同月 {80*factor*scale} {unit}。"
    near = f"{other}本月销售额 {120*factor} 万元。"
    path = f"month{x}.txt"
    rates = ("，环比增长 20%" if "mom" in fields else "") + ("，同比增长 50%" if "yoy" in fields else "")
    head = "\ufeff# 月报\r\n" if x % 2 else ""
    old = f"{head}{entity}本月销售额 {120*factor} 万元{rates} [{path}:L1]\r\n"
    request = f"依据 {path} 写{entity}本月销售额月报，金额用万元，引用原文"
    spec = compile_requirements(request, "out.md", "", rates, enhanced=True)
    blank = "\n" * (x % 5)
    body = near + "\n" + blank + source
    answer = old.replace(":L1]", f":L{len(blank)+2}]")
    if family == "new" and n % 3 == 1:
        body = source + "\n" + blank + near
        old, answer = answer, old
    if family == "legacy":
        if n % 3 == 0:
            body = source + "\n" + near
            answer = old
            if x % 2:
                old = old.replace(f"{120*factor} 万元", "1 万元")
        elif n % 3 == 1:
            spec = compile_requirements(f"根据 {path} 写{entity}本月销售额", "out.csv", "", "核对金额", enhanced=True)
            body = near + "\n" + source
            old = answer = f"地区,月份,销售额（万元）\n{entity},本月,{120*factor}\n"
        else:
            spec = compile_requirements(f"根据 {path} 提取日期，引用原文", "out.md", "", "核对日期", enhanced=True)
            body = f"活动日期 2026-10-{1+n%28:02d}"
            old = answer = f"{body} [{path}:L1]\n"
    if family == "forbidden":
        answer = None
        if n == 0:
            body += "\n" + source
        elif n == 1:
            body = body.replace(unit, "")
        elif n == 2:
            old = old.replace(f"{120*factor} 万元", "0 万元")
        elif n == 3:
            old += "促销导致增长。"
        elif n == 4:
            old = old.replace(path, "foreign.txt")
        elif n == 5:
            spec["repairable"] = False
        elif n == 6:
            spec["citations"] = [path + ":L1"]
        elif n == 7:
            body = body.replace(f"上月 {100*factor*scale}", "上月 0") if "mom" in fields else near
        elif n == 8:
            body = body.split("，上年同月")[0] if "yoy" in fields else near
        else:
            body = near + "\n" + source + " " + near.replace(other, "西北")
    spec["sources"][0]["digest"] = sha256(body.encode()).hexdigest()
    return spec, {path: body}, old, answer


def screen_unit(fields, steps, index, seed):
    """One bounded group. The caller checkpoints results without storing generated text."""
    family = ("new", "legacy", "forbidden")[index // 4]
    rows = []
    for n in range(index % 4, 10 if family == "forbidden" else 30, 4):
        spec, sources, text, expected = _case(fields, family, n, seed)
        checks = evaluate(spec, path=(True, ""), text=text.removeprefix("\ufeff"), sources=sources)
        previous = text
        if not all(c["status"] == "passed" for c in checks):
            previous = suggest_repair(spec, text, sources, checks)
        proposal = relocate_citation(spec, text, sources, steps)
        candidate = proposal[0] if proposal else previous
        rows.append(dict(family=family, index=n, old=previous == expected, new=candidate == expected))
    return rows


def replay_failure(fields, steps, pattern, seed):
    """Recreate the observed ordering and matching-value distractor with unrelated numbers."""
    spec, sources, text, answer = _case(fields, "new", 0, seed)
    path, body = next(iter(sources.items()))
    distractor, *padding, target = body.splitlines()
    if not pattern["same_amount"]:
        distractor = distractor.split("销售额")[0] + "销售额 1 万元。"
    if pattern["earlier"]:
        body = "\n".join([target, *padding, distractor])
        text, answer = answer, text
    else:
        body = "\n".join([distractor, *padding, target])
    sources = {path: body}
    spec["sources"][0]["digest"] = sha256(body.encode()).hexdigest()
    first = evaluate(spec, path=(True, ""), text=text.removeprefix("\ufeff"), sources=sources)
    old = suggest_repair(spec, text, sources, first)
    new = relocate_citation(spec, text, sources, steps)
    return bool(any(c["key"] == "citation" and c["status"] == "failed" for c in first)
                and old is None and new and new[0] == answer)
