"""Read explicitly labelled amounts and changes. Locations are offsets into the original text."""

import csv
from dataclasses import dataclass
from decimal import Decimal, localcontext, ROUND_HALF_UP
import re

REGION = r"华东|华南|华北|华中|西南|西北|东北|华西"
MONTH = r"[1-9]\d{3}(?:年(?:0?[1-9]|1[0-2])月|-(?:0[1-9]|1[0-2]))"
_PERIOD = rf"本月|上月|上年同月|去年同期|去年同月|{MONTH}"
_NUMBER = r"[-+]?(?:[0-9]{1,3}(?:,[0-9]{3}){1,5}|[0-9]{1,18})(?:\.[0-9]{1,8})?"
_VALUE = re.compile(rf"\s*(?P<value>{_NUMBER})\s*(?P<unit>万元|元|件|个|吨|公斤|[%％])?\s*")
_CLAUSE = re.compile(
    rf"\s*(?:[-*]\s+)?(?P<lead_period>{_PERIOD})?\s*(?P<entity>{REGION})?\s*(?:地区)?\s*[：:]?\s*"
    rf"(?P<period>{_PERIOD})?\s*[：:]?\s*(?P<metric>销售额|金额|结存量|库存量)?\s*[：:]?\s*"
    rf"(?P<after>{_PERIOD})?\s*(?:(?P<ratio>环比|同比)(?:增长率|变化率|涨幅)?)?\s*[：:]?\s*"
    r"(?P<direction>增长|上涨|增加|下降|减少|下跌)?\s*(?:为|是|达|[：:=])?\s*"
)
CITATION = re.compile(r"\[([^\[\]\s:]+):[Ll]?([1-9]\d{0,5})\]")
_CELL = re.compile(r'(?:"(?:[^"]|"")*"|[^",]*)(?=,|$)')
RATES = {"mom": "环比", "yoy": "同比"}
_COMPARISON = re.compile(
    r"增长|上涨|增加|下降|减少|下跌|领先|落后|最高|最低|排名|合计|相比|超过|优于|高于|低于|"
    r"不及|不如|逊于|持平|赶超|胜过|少于|多于|相同|相等|更[高低多少大小]|[<>≤≥]|"
    r"最[佳差优强弱好坏多寡]|[冠亚季]军|榜首|榜尾|垫底|首位|第一|位列|名列|夺冠|居首|领跑"
)
_REGIONAL_HEADING = re.compile(
    rf"\s*(?:#{{1,6}}\s+)?(?:{REGION})(?:地区)?(?:本月)?(?:销售额?|库存量?)?(?:月报|报告|摘要|汇总)?\s*"
)


def _unverified_comparison(clause: str) -> bool:
    # A labelled heading is harmless. Other qualitative regional claims need evidence.
    return bool(_COMPARISON.search(clause) or re.search(REGION, clause) and not _REGIONAL_HEADING.fullmatch(clause))


def change_rate(current: Decimal, baseline: Decimal) -> Decimal | None:
    """Return percent change at one decimal place for a positive reference value."""
    if not current.is_finite() or not baseline.is_finite() or baseline <= 0:
        return None
    with localcontext() as ctx:
        ctx.prec = 64
        return ((current - baseline) * 100 / baseline).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def period_key(period: str, target: str = "") -> str:
    if re.fullmatch(MONTH, period):
        year, month = re.split("年|-", period.rstrip("月"))
        return f"{year}-{int(month):02d}"
    if period in ("去年同月", "去年同期"):
        period = "上年同月"
    if period not in {"本月", "上月", "上年同月"}:
        raise ValueError("月份无法识别")
    if not re.fullmatch(MONTH, target):
        return period
    year, month = map(int, target.split("-"))
    delta = {"本月": 0, "上月": 1, "上年同月": 12}[period]
    year, month = divmod(year * 12 + month - 1 - delta, 12)
    return f"{year}-{month+1:02d}"


@dataclass(frozen=True)
class Record:
    entity: str
    period: str
    field: str
    value: Decimal
    unit: str
    line: int
    start: int
    end: int
    column: str = ""
    direction: int = 0
    refs: tuple[str, ...] = ()

    @property
    def key(self):
        return self.entity, self.period

    @property
    def normalized(self):
        return self.value * (10000 if self.unit == "万元" else 1)


def _record(spec, entity, period, field, raw, start, line, *, column="", unit="", direction=0, refs=()):
    match = _VALUE.fullmatch(raw)
    if not match or not entity or not period:
        raise ValueError("缺少对象、期间、数值或单位")
    explicit = match["unit"]
    if explicit and unit and explicit != unit:
        raise ValueError("单位冲突")
    unit = explicit or unit
    allowed = ("件", "个", "吨", "公斤") if spec["metric"] == "结存量" else ("元", "万元")
    if field != "number":
        allowed = ("%", "％")
    if unit not in allowed:
        raise ValueError("缺少或不支持的单位")
    value = Decimal(match["value"].replace(",", ""))
    if direction:
        if value < 0:
            raise ValueError("增减方向与符号冲突")
        value *= direction
    return Record(entity, period_key(period, spec["period"]), field, value, unit, line,
                  start + match.start("value"), start + match.end("value"), column, direction, refs)


_TRAILING_PAREN = re.compile(r"[（(]([^（）()]+)[）)]\s*$")


def _parse_single_clause(spec, clause, clause_offset, line, number, line_offset, entity, period, refs, *, source):
    prefix = _CLAUSE.match(clause)
    seen_periods = [p for p in (prefix["lead_period"], prefix["period"], prefix["after"]) if p]
    if len(seen_periods) > 1:
        raise ValueError("期间不唯一")
    if prefix["entity"]:
        entity, period = prefix["entity"], ""
    elif not (seen_periods or prefix["ratio"]):
        raise ValueError("无法唯一定位对象和期间")
    field = {"同比": "yoy", "环比": "mom"}.get(prefix["ratio"], "number")
    period = (seen_periods[0] if seen_periods else "") or period or spec["period"]
    if prefix["metric"] and prefix["metric"] not in spec["metric_names"]:
        raise ValueError("指标不匹配")
    direction = prefix["direction"]
    if field == "number" and direction:
        raise ValueError("变化量不能作为本期金额")
    if source and prefix["entity"] and field == "number":
        if not prefix["metric"] or not seen_periods:
            raise ValueError("来源缺少指标名称或期间")
    sign = -1 if direction in ("下降", "减少", "下跌") else 1 if direction else 0
    rel_start = clause_offset - line_offset
    local_refs = tuple(f"{m[1]}:L{m[2]}" for m in CITATION.finditer(line, rel_start, rel_start + len(clause)))
    return (
        _record(spec, entity, period, field, clause[prefix.end():],
                clause_offset + prefix.end(), number, direction=sign, refs=local_refs or refs),
        entity,
        period,
    )


def _clauses(spec, line, number, offset, *, source):
    refs = tuple(f"{m[1]}:L{m[2]}" for m in CITATION.finditer(line))
    body = CITATION.sub(lambda m: " " * len(m[0]), line)
    # Strip Markdown emphasis/backtick markers with equal-length spaces to preserve offsets.
    body = re.sub(r"\*\*|__|`|~~", lambda m: " " * len(m[0]), body)
    entity, period = "", ""
    # ASCII commas separating clauses are distinct from thousands separators.
    body = re.sub(r",(?=\s*(?:" + REGION + r"|本月|上月|上年同月|环比|同比))", "，", body)
    for piece in re.finditer(r"[^，。；;、|｜]+", body):
        clause = piece[0]
        if not re.search(r"\d", clause):
            if (spec.get("enhanced") and not source
                    and _unverified_comparison(clause)
                    and not re.search("无法判断|无法证明|尚待核实|待核实|不能推断", clause)):
                raise ValueError("存在未能独立复算的额外比较或结论")
            if not source and re.search("同比|环比|翻倍|减半|增长一|下跌一|下降一", clause):
                if not re.search("无法判断|不能推断|无法证明|无法确定|缺少依据", clause):
                    raise ValueError("变化结论缺少可复算的数值")
            if clause.strip():
                entity, period = "", ""
            continue
        if source and re.fullmatch(r"\s*(?:促销|活动)日期[：: ]*\d{4}[-/]\d{1,2}[-/]\d{1,2}\s*", clause):
            continue
        paren = _TRAILING_PAREN.search(clause)
        if paren and re.search(r"\d", clause[:paren.start()]):
            main_clause = clause[:paren.start()]
            inner_clause = paren.group(1)
            main_rec, entity, period = _parse_single_clause(
                spec, main_clause, offset + piece.start(), line, number, offset, entity, period, refs, source=source,
            )
            yield main_rec
            inner_rec, _, _ = _parse_single_clause(
                spec, inner_clause, offset + piece.start() + paren.start(1), line, number, offset,
                entity, "", refs, source=source,
            )
            yield inner_rec
            continue
        rec, entity, period = _parse_single_clause(
            spec, clause, offset + piece.start(), line, number, offset, entity, period, refs, source=source,
        )
        yield rec


def _csv_cells(line):
    # csv.reader establishes the values. Walk the original spelling separately to retain
    # quotes, whitespace and exact offsets. Multi-line and ambiguous CSVs are unsupported.
    try:
        row = next(csv.reader([line], strict=True))
    except csv.Error as exc:
        raise ValueError("CSV 行格式不明确") from exc
    if not row or len(row) > 128:
        raise ValueError("CSV 列数超出可核对范围")
    offsets = []
    pos = 0
    for cell in row:
        match = _CELL.match(line, pos)
        if not match:
            raise ValueError("CSV 单元格格式不明确")
        offsets.append(pos + int(line[pos:pos+1] == '"'))
        pos = match.end() + 1
    return row, offsets


def _rows(spec, lines, *, source):
    if not lines:
        return
    header, _ = _csv_cells(lines[0].rstrip("\r\n"))
    names = [name.strip() for name in header]
    if "" in names or len(set(names)) != len(names):
        raise ValueError("表头为空或重复")
    mapping = spec.get("columns", {})

    def column(field, choices):
        options = (mapping[field],) if mapping.get(field) else choices
        matches = [i for i, name in enumerate(names) if name in options]
        if len(matches) > 1:
            raise ValueError("存在多列候选数据")
        return matches[0] if matches else None

    entity = column("entity", ("地区", "区域", "仓库"))
    period = column("period", ("月份", "期间", "月度"))
    unit = column("unit", ("单位", "计量单位"))
    currency = column("currency", ("币种", "货币", "货币种类", "币别", "currency", "Currency"))
    if entity is None or period is None:
        raise ValueError("缺少对象或月份列")
    units = {}
    for idx, name in enumerate(names):
        if match := re.fullmatch(r"(.+?)[（(](万元|元|件|个|吨|公斤|%|％)[）)]", name):
            names[idx], units[idx] = match.groups()
    fields = {"number": column("amount", spec["metric_names"])}
    for field, label in RATES.items():
        fields[field] = column(field, (label, label+"增长率", label+"变化率"))
    if all(idx is None for idx in fields.values()):
        raise ValueError("找不到指标列")
    offset = len(lines[0])
    seen = set()
    for n, raw in enumerate(lines[1:], 2):
        row, offsets = _csv_cells(raw.rstrip("\r\n"))
        if len(row) != len(header):
            raise ValueError("CSV 行列不齐")
        key = row[entity].strip(), period_key(row[period].strip(), spec["period"])
        if key in seen or not re.fullmatch(r"[\w-]{1,40}", key[0]):
            raise ValueError("对象和月份组合重复或无效")
        seen.add(key)
        if spec.get("enhanced") and not source:
            known = {entity, period, unit, currency, *fields.values()}
            if any(i not in known and (re.search(r"\d|[=+@]", cell) or _unverified_comparison(cell))
                   for i, cell in enumerate(row)):
                raise ValueError("存在未经核对的附加数据或公式")
        if currency is not None and row[currency].strip().upper() not in ("人民币", "CNY", "RMB"):
            raise ValueError("币种缺失或未获准换算")
        if source and (fields["number"] is None or not row[fields["number"]].strip()):
            raise ValueError("来源缺少指标数值")
        for field, idx in fields.items():
            if idx is None or not row[idx].strip():
                continue
            declared = row[unit].strip() if unit is not None and field == "number" else ""
            if declared and idx in units and declared != units[idx]:
                raise ValueError("表头与数值单位冲突")
            yield _record(spec, *key, field, row[idx], offset + offsets[idx], n, column=header[idx],
                          unit=declared or units.get(idx, ""))
        offset += len(raw)


def records(spec, path, text, *, source=False):
    if any(c in text for c in "\x00\v\f\x1c\x1d\x1e\x85\u2028\u2029"):
        raise ValueError("文档含有不支持的控制符")
    lines = text.splitlines(keepends=True)
    if len(lines) > 10001 or any(len(line) > 8192 for line in lines):
        raise ValueError("材料超过逐条核对范围")
    if path.lower().endswith(".csv"):
        yield from _rows(spec, lines, source=source)
    else:
        offset = 0
        for n, line in enumerate(lines, 1):
            yield from _clauses(spec, line, n, offset, source=source)
            offset += len(line)
