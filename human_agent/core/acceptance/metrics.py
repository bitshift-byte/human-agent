"""Bind each assertion to one source record and derive rates without trusting reported totals."""

from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
import re

from .records import CITATION, MONTH, RATES, REGION, change_rate, period_key, records
from .documents import logic_proposal


def configure_metrics(spec: dict, text: str) -> bool:
    inventory = bool(re.search("库存量|结存量|库存月报", text))
    entities = list(dict.fromkeys(re.findall(REGION, text)))
    if inventory and not entities:
        entities = list(dict.fromkeys(re.findall(r"仓库[「“]([\w-]{1,40})[」”]", text)))
    csv = spec["artifact"].lower().endswith(".csv")
    if not (inventory or re.search("销售额|销售月报|销售报告|销售摘要|同比|环比", text)
            or (entities or csv) and re.search("金额|数字|数值|月报", text)):
        return False
    required = spec["required"]
    if not csv:
        spec["kind"] = "document"
    elif "primary_key" in required:
        pairs = re.findall(r"主键(?:为|是|[：:])?\s*[「“]?(地区|区域|仓库)(?:[」”](?=[和与]))?\s*"
                           r"(?:[、,，+]|和|与)\s*[「“]?(月份|期间|月度)[」”]?", text)
        if len(set(pairs)) == 1 and spec.get("primary_key") in ("", pairs[0][0]):
            spec["primary_key"] = "、".join(pairs[0])
    periods = set(map(period_key, re.findall(MONTH, text)))
    units = set(re.findall(r"(?:使用|采用|用|以|单位[为是：:]?|显示为|换算[为成]|转换[为成]|改为|改成)\s*[「“]?((?:万)?元)", text))
    conflict = len(periods) > 1 or len(units) > 1 or inventory and "销售额" in text
    if "review" not in required and (conflict or re.search(r"非完整月份|月均库存|月均结存|截至本月|利润|毛利|成本|客单价|净收入|销量|占比|订单|回款|退货|转化率|客流|单价|营收|(?:和|与|及|、)(?!(?:本月|上月|上年同月|去年同期|去年同月|销售额|结存量|库存量|金额|增长率|变化率|环比|同比))[一-龥]{1,6}(?:量|额|率|数)(?:$|[，。\s])", text)):
        required.append("review")
    period = next(iter(periods)) if len(periods) == 1 else "本月"
    relative = list(dict.fromkeys(period_key(p) for p in re.findall("本月|上月|上年同月|去年同月|去年同期", text)))
    if relative and not periods and "本月" not in relative:
        period = relative[0]
    requested = [period]
    if not periods and re.search(r"(?:本月|上月|上年同月)(?:销售额|金额|结存量|库存量)?(?:和|与|及|、)(?:本月|上月|上年同月|去年同期|去年同月)", text):
        requested = relative
    spec.update(metric="结存量" if inventory else "销售额",
                metric_names=["结存量", "库存量"] if inventory else ["销售额", "金额"],
                period=period, periods=requested, entities=entities, unit=next(iter(units)) if len(units) == 1 else "",
                all_periods=csv and not periods and not re.search("本月|上月|上年同月|去年同月|去年同期|环比|同比", text),
                cause_requested=bool(re.search("归因|原因|因果|为何|为什么", text)))
    ratios = [key for key, label in RATES.items() if label in text]
    if "number" not in required and (not ratios or re.search("金额|销售额|库存量|结存量", text)):
        required.append("number")
    required.extend([*ratios, "causality"])
    return True


def _cause(spec, text):
    unsupported = spec["cause_requested"]
    for sentence in re.split("[，,。；;\n]|但是|但|然而|不过|却", text):
        if (re.search("归因|归功|功劳|得力于|导致|引起|造成|得益于|由于|源于|因为|促使|带来|带动|推动|拉动|原因|驱动|使得|所致|因果|促销[让使]|促销.{0,10}(?:提升|提高|促进|增加|刺激|改善)", sentence)
                and not re.search("无法判断|无法确定|无法证明|不能推断|不足以|缺少依据|尚无证据|不能确定", sentence)):
            unsupported = True
    if unsupported:
        if spec.get("enhanced") and (proposal := logic_proposal(text)):
            return None, "变化率不能证明因果关系，请核实原句与修改建议。", dict(proposal=proposal)
        return None, "变化率不能证明因果关系，请补充归因分析材料。"
    return True, "未发现需要额外证据的归因结论。"


def _plain(value):
    digits = format(value, "f")
    return digits.rstrip("0").rstrip(".") if "." in digits else digits


def _check_value(spec, text, context, claim, index):
    item = index.get(claim.key)
    if not item:
        return None, "找不到对应对象和期间的唯一原始记录。"
    source, ref = item
    evidence = f"{claim.entity}{claim.period}{spec['metric']}，{ref}"
    if ("citation" in spec["required"] or claim.refs) and ref not in claim.refs:
        return False, "该项引用没有指向对应的来源记录。"
    if claim.field == "number":
        if spec["unit"] and claim.unit != spec["unit"]:
            return False, f"第 {claim.line} 行未按要求使用{spec['unit']}。"
        if spec["metric"] == "结存量" and claim.unit != source.unit:
            return None, "库存计量单位不同，请确认换算口径。"
        expected = source.normalized / (10000 if claim.unit == "万元" else 1)
        replacement = _plain(expected)
    else:
        if claim.period not in ("本月", spec["period"]) or claim.period in ("上月", "上年同月"):
            return None, "需要确认变化率的报告月份。"
        base = period_key("上月" if claim.field == "mom" else "上年同月", claim.period)
        prior = index.get((claim.entity, base))
        if not prior:
            return None, f"缺少{claim.entity}{base}的基期记录，请补充。"
        baseline, reference = prior
        if spec["metric"] == "结存量" and baseline.unit != source.unit:
            return None, "库存基期单位不同，请先确认。"
        current, previous = source.normalized, baseline.normalized
        expected = change_rate(current, previous)
        if expected is None:
            return None, f"{base}基数为零或负值，无法计算{RATES[claim.field]}。"
        evidence += f"，{base} {reference}，{RATES[claim.field]} ({current} - {previous}) ÷ {previous} × 100%"
        if claim.direction and claim.direction * (current - previous) <= 0:
            return False, f"{evidence}，增减方向与原文不符。"
        replacement = str(abs(expected) if claim.direction else expected)
    column = f"「{claim.column}」" if claim.column else ""
    detail = f"第 {claim.line} 行{column}，{evidence}，核算为 {replacement}{claim.unit}。"
    if claim.value == expected:
        return True, detail
    old = text[claim.start:claim.end]
    patch = dict(line=claim.line, column=claim.column, start=claim.start, end=claim.end,
                 old=old, value=replacement, context=context)
    if spec.get("enhanced"):
        if claim.field != "number" and claim.value * expected < 0:
            return False, f"{detail}修订将改变增减方向，请复核原句。"
        # Do not round away evidence or rewrite the author's decimal/grouping style.
        places = len(old.partition(".")[2])
        style = ("+" if old.startswith("+") else "") + ("," if "," in old else "")
        value = format(Decimal(replacement), f"{style}.{places}f")
        if Decimal(value.replace(",", "")) != Decimal(replacement):
            return False, f"{detail}原稿精度不足，需确认保留位数。"
        patch.update(field=claim.field, entity=claim.entity, period=claim.period,
                     unit=claim.unit, value=value, source=ref)
        if claim.field in RATES:
            patch["baseline"] = reference
    return False, detail, {"repair": patch}


def _combine(items):
    # Only a single, unambiguous mismatch may carry a proposed patch.
    problems = [item for item in items if item[0] is not True]
    if len(problems) == 1:
        return problems[0]
    if problems:
        return (False if any(item[0] is False for item in problems) else None,
                " ".join(item[1] for item in problems[:3]))
    return True, " ".join(item[1] for item in items[:3])


def metric_checks(spec: dict, text: str, sources: dict[str, str] | None) -> dict:
    fields = set(spec["required"]) & {"number", *RATES}
    checks = {"causality": _cause(spec, text)}

    def unknown(reason):
        return {**checks, **{field: (None, reason) for field in fields}}

    if not sources or set(sources) != {s["path"] for s in spec["sources"]}:
        return unknown("来源缺失或版本已改变，请确认本次材料。")
    index = {}
    try:
        for path, body in sources.items():
            for record in records(spec, path, body, source=True):
                if record.field != "number":
                    continue  # Never use a supplied percentage as evidence of the calculation.
                if record.key in index:
                    return unknown("来源中同一对象和期间有多条记录，请确认唯一依据。")
                index[record.key] = record, f"{path}:L{record.line}"
        claims = list(records(spec, spec["artifact"], text))
    except ValueError as exc:
        return unknown(f"{exc}，请确认对应记录。")
    stated = {f"{match[1]}:L{match[2]}" for match in CITATION.finditer(text)}
    if stated - {ref for _, ref in index.values()}:
        return unknown("引用未指向可核对的原始记录。")
    periods = spec.get("periods") or [spec["period"]]
    targets = set(index)
    if not spec["all_periods"]:
        targets = {key for key in targets if key[1] in periods}
    if entities := spec["entities"]:
        targets = {key for key in targets if key[0] in entities}
        if set(entities) - {key[0] for key in targets}:
            return unknown("来源缺少指定对象或报告月份的数据。")
    if not targets:
        return unknown("没有找到指定期间的原始记录。")
    if not spec["all_periods"]:
        for entity in {key[0] for key in targets}:
            if any((entity, period) not in index for period in periods):
                return unknown(f"来源缺少{entity}指定期间的数据。")
    context = sha256(text.encode()).hexdigest()
    observed = defaultdict(set)
    results = defaultdict(list)
    locations = defaultdict(list)
    for claim in claims:
        if claim.key in observed[claim.field]:
            return unknown("同一对象、期间和指标出现多次，请确认唯一位置。")
        observed[claim.field].add(claim.key)
        if "citation" in spec["required"] and claim.key in index and index[claim.key][1] not in claim.refs:
            checks["citation"] = False, f"第 {claim.line} 行的结论缺少对应原文位置。"
        result = _check_value(spec, text, context, claim, index)
        if claim.field not in fields:
            if result[0] is not True:
                return unknown("附加指标未通过复核，请确认。")
            continue
        results[claim.field].append(result)
        # Retain a per-record audit trail without persisting the input text or copying sheet cells.
        status = "unknown" if result[0] is None else "passed" if result[0] else "failed"
        location = dict(line=claim.line, column=claim.column, status=status,
                        source=index[claim.key][1] if claim.key in index else "")
        if claim.field in RATES:
            base = period_key("上月" if claim.field == "mom" else "上年同月", claim.period)
            if prior := index.get((claim.entity, base)):
                location["baseline"] = prior[1]
        locations[claim.field].append(location)
    for field in fields:
        expected = targets if field == "number" else {key for key in targets if key[1] == spec["period"]}
        missing = expected - observed[field]
        if missing:
            label = RATES.get(field, spec["metric"])
            checks[field] = False, f"缺少 {len(missing)} 项{label}，请补充指定对象和期间的结果。"
            if field in RATES:
                for entity, period in sorted(missing):
                    base = period_key("上月" if field == "mom" else "上年同月", period)
                    prior = index.get((entity, base))
                    if not prior or prior[0].normalized <= 0:
                        checks[field] = None, f"缺少可用的{entity}{base}基数，无法核对{label}。"
                        break
        else:
            checks[field] = _combine(results[field])
        if locations[field]:
            passed, detail, *extra = checks[field]
            checks[field] = passed, detail, dict(locations=locations[field], **(extra[0] if extra else {}))
    return checks
