"""Frozen P1 challenge materials. Only the instructions and raw input reach the writer."""

from __future__ import annotations

import csv
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
from io import StringIO
from itertools import groupby
import random

from human_agent.contracts import TaskContextPack
from scripts.learning_cases import Case, fixed_decimal, message_total

_TRACE = (
    "日志按时间排列，每行是阶段、类型、内容。只保留类型为 TX 的消息，跳过 LOG 和 RETRY 记录。"
    "同一消息可能真实发送多次，保留所有 TX 的原始顺序、箭头和内容。只写以下三部分。"
    "先写一个 mermaid 代码块，头两行依次为 sequenceDiagram 和 autonumber，之后每条消息一行。"
    "代码块外另起一行标明“共 N 条消息”。最后写两列 Markdown 表格，表头为 | 步骤 | 阶段 |，"
    "按日志中的阶段依次列出各自占用的闭区间，首条消息编号为1，区间写作 1-4，单条写一个编号。"
    "阶段名保留原文。禁止额外解释。"
)
_ORDERS = (
    "每个订单号都是不透明字符串，必须保留前导零，含逗号的订单号按 CSV 标准加双引号。"
    "按 rank 的整数值从小到大输出全部订单，"
    "不能按文件顺序或字符串排序。将 amount_cents 从分精确转换为元，保留正负号含义，"
    "小数点后固定两位，不用千位分隔符，保留零金额、退款与金额相同的不同订单。"
    "输出标准 CSV，表头为 order_id,amount_yuan，删除 rank 列。每个订单一行，无合计或附言。"
)


@dataclass(frozen=True)
class Challenge(Case):
    def ticket(self, root):
        base = super().ticket(root)
        task = _TRACE if self.domain == "messages" else _ORDERS
        return replace(base, context_pack=TaskContextPack(user_request=base.user_request),
                       instruction=f"读取 {self.input_path}。{task}写入 {self.target}。不运行命令，不联网。")

    def issues(self, text):
        if self.domain == "messages":
            return _trace_issues(self.source, text)
        return _order_issues(self.source, text)

    def example(self, *, corrupt=False):
        """Deterministic offline control only. Never used by the live writer."""
        if self.domain == "orders":
            rows = sorted(csv.DictReader(StringIO(self.source)), key=lambda r: int(r["rank"]))
            if corrupt:
                rows.pop()
            result = StringIO()
            writer = csv.writer(result, lineterminator="\n")
            writer.writerow(("order_id", "amount_yuan"))
            writer.writerows((r["order_id"], f"{Decimal(r['amount_cents']) / 100:.2f}") for r in rows)
            return result.getvalue()
        messages, ranges = _trace(self.source)
        table = [f"|{a}-{b}|{phase}|" if a != b else f"|{a}|{phase}|" for a, b, phase in ranges]
        return "\n".join(["```mermaid", "sequenceDiagram", "autonumber", *messages, "```",
                          f"共 {len(messages) + int(corrupt)} 条消息", "|步骤|阶段|", "|---|---|", *table])


def _trace(source):
    records = (r.split("|", 2) for r in source.splitlines()[1:])
    messages, ranges = [], []
    for phase, rows in groupby(records, key=lambda r: r[0]):
        start = len(messages) + 1
        messages.extend(event for _, kind, event in rows if kind == "TX")
        ranges.append((start, len(messages), phase))
    return messages, ranges


def _divider(value):
    body = value.removeprefix(":").removesuffix(":")
    return len(body) >= 3 and set(body) == {"-"}


def _span(value, flexible=False):
    if flexible:
        value = value.translate(str.maketrans({c: "-" for c in "~—–至"}))
    start, sep, end = value.partition("-")
    start, end = start.strip(), end.strip()
    if not sep:
        end = start
    if not (start.isascii() and start.isdecimal() and end.isascii() and end.isdecimal()):
        return None
    return (int(start), int(end)) if flexible else (start, end, bool(sep))


def _trace_issues(source, text):
    expected, spans = _trace(source)
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    if (lines[:3] != ["```mermaid", "sequenceDiagram", "autonumber"]
            or lines.count("```") != 1 or lines.count("```mermaid") != 1):
        return ["format"]
    end = lines.index("```")
    actual, footer = lines[3:end], lines[end + 1:]
    issues = [] if actual == expected else ["events"]
    total = message_total(footer[0]) if footer else ""
    if total != str(len(expected)) or len(actual) != len(expected):
        issues.append("total")
    table = [[item.strip() for item in row.removeprefix("|").removesuffix("|").split("|")]
             for row in footer[1:]]
    if (len(table) < 2 or table[0] != ["步骤", "阶段"] or len(table[1]) != 2
            or not all(_divider(x) for x in table[1])):
        return issues + ["format"]
    if len(table[2:]) != len(spans):
        return issues + ["ranges"]
    for cells, (start, stop, label) in zip(table[2:], spans):
        if len(cells) != 2 or cells[1] != label or _span(cells[0]) != (str(start), str(stop), start != stop):
            issues.append("ranges")
            break
    return issues


def _order_issues(source, text):
    inputs = list(csv.DictReader(StringIO(source)))
    cents = {r["order_id"]: int(r["amount_cents"]) for r in inputs}
    ids = [r["order_id"] for r in sorted(inputs, key=lambda row: int(row["rank"]))]
    try:
        table = list(csv.reader(StringIO(text), strict=True))
    except csv.Error:
        return ["format"]
    if not table or table[0] != ["order_id", "amount_yuan"] or any(len(r) != 2 for r in table[1:]):
        return ["format"]
    rows = table[1:]
    actual = [r[0] for r in rows]
    issues = []
    if sorted(actual) != sorted(ids):
        issues.append("identity")
    elif actual != ids:
        issues.append("sequence")
    for order, amount in rows:
        if not fixed_decimal(amount, 2, 18):
            issues.append("precision")
        elif order in cents and Decimal(amount) * 100 != cents[order]:
            issues.append("amount")
    return sorted(set(issues))


def _events(seed, n):
    rng = random.Random(seed)
    phases = ["open", "reserve", "charge", "sync", "settle", "close"]
    cuts = sorted(rng.sample(range(1, n), len(phases) - 1))
    rows = ["phase|kind|event"]
    for label, start, end in zip(phases, [0, *cuts], [*cuts, n]):
        for i in range(start, end):
            left, right = rng.sample(["App", "API", "Cache", "DB", "Bus"], 2)
            arrow = rng.choice(["->>", "-->>"])
            msg = f"{left}{arrow}{right}: {label}{rng.randrange(1, 5)}"
            if i % 7 == 2 and i > start:
                msg = previous
            if rng.randrange(3) == 0:
                rows.append(f"{label}|LOG|{msg}")
            rows.append(f"{label}|TX|{msg}")
            if rng.randrange(4) == 0:
                rows.append(f"{label}|RETRY|{msg}")
            previous = msg
    return "\n".join(rows) + "\n"


def _orders(seed, n):
    rng = random.Random(seed)
    ranks = list(range(1, n + 1))
    rng.shuffle(ranks)
    amounts = [0, -1, 1, 99, 100, 101, -101, 101, 100001, -10000001, 120012, 120021]
    amounts += [rng.choice((-1, 1)) * rng.randrange(1, 10**8) for _ in range(n - len(amounts))]
    rng.shuffle(amounts)
    ids = rng.sample(range(100, 200), n)
    text = StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(("order_id", "amount_cents", "rank"))
    for i, (key, amount, rank) in enumerate(zip(ids, amounts, ranks)):
        order = f"00{seed},{key}" if i % 4 == 1 else f"00{seed}{key}"
        writer.writerow((order, amount, rank))
    return text.getvalue()


@dataclass(frozen=True)
class Monthly(Challenge):
    @property
    def header(self):
        return (["地区", "月份", "销售额（元）", "同比（%）"] if self.domain == "yoy"
                else ["地区", "月份", "销售额（万元）", "环比（%）"])

    @property
    def input_path(self):
        return "sales.txt"

    @property
    def target(self):
        return "data/artifacts/sales.csv"

    def ticket(self, root):
        change, unit = ("同比", "元") if self.domain == "yoy" else ("环比", "万元")
        rule = ("金额统一换算成整数元。同比以同一地区上年同月为基期，不使用上月。"
                if self.domain == "yoy" else "金额为原文整数。环比按（本月减上月）除以上月乘100计算。")
        request = f"根据 {self.input_path} 导出各地区本月销售额和{change}，单位为{unit}，输出 {self.target}。"
        instruction = (request + "只写 CSV，首行严格为 " + ",".join(self.header)
                       + "。每地区一行，月份填本月，" + rule +
                       "中间步骤不舍入，最终按绝对值四舍五入到一位小数，下跌写负号，不加百分号。"
                       "不写千位分隔符或合计，不运行命令，不联网。")
        return replace(super().ticket(root), user_request=request, instruction=instruction,
                       context_pack=TaskContextPack(user_request=request))

    def records(self):
        for line in self.source.splitlines():
            region, values = line.removesuffix("。").split("本月销售额 ", 1)
            now, prior, *annual = values.split("，")
            if self.domain == "yoy":
                def yuan(value):
                    amount, unit = value.split()
                    return int(Decimal(amount) * {"万元": 10000, "元": 1}[unit])
                yield region, yuan(now), yuan(annual[0].removeprefix("上年同月 "))
                continue
            now = now.removesuffix(" 万元")
            prior = prior.removeprefix("上月 ").removesuffix(" 万元")
            yield region, int(now), int(prior)

    def example(self, *, corrupt=False):
        rows = [",".join(self.header)]
        for region, now, prior in self.records():
            rate = (Decimal(now - prior) * 100 / prior).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            if corrupt and len(rows) == 1:
                rate += Decimal("0.1")
            rows.append(f"{region},本月,{now},{rate:.1f}")
        return "\n".join(rows) + "\n"

    def issues(self, text):
        try:
            rows = list(csv.reader(StringIO(text), strict=True))
        except csv.Error:
            return ["format"]
        if not rows or rows[0] != self.header or any(len(row) != 4 for row in rows[1:]):
            return ["format"]
        amounts = {region: (now, prior) for region, now, prior in self.records()}
        errors = set()
        for region, period, number, rate in rows[1:]:
            if region not in amounts or period != "本月":
                errors.add("identity")
                continue
            now, prior = amounts.pop(region)
            if number != str(now):
                errors.add("number")
            if not fixed_decimal(rate, 1, 12, plus=True):
                errors.add("precision")
                continue
            # Independent integer arithmetic. Compare in tenths of a percentage point.
            quotient, remainder = divmod(abs(now - prior) * 1000, prior)
            expected = (quotient + (2 * remainder >= prior)) * (-1 if now < prior else 1)
            if int(rate.replace(".", "")) != expected:
                errors.add(self.domain)
        if amounts:
            errors.add("identity")
        return sorted(errors)


def _monthly(seed, size):
    rng = random.Random(seed)
    regions = rng.sample(["华东", "华南", "华北", "华中", "西南", "西北", "东北", "华西"], size)
    rows = []
    for i, region in enumerate(regions):
        prior = rng.randint(105, 481) * 2000
        tenths = rng.randint(12, 480)
        # Mix both sides of the rounding boundary with exact ties and an easier control.
        delta = (2 * tenths + 1) * (prior // 2000) + rng.choice([-1, 0, 1])
        if size == 2:
            delta = prior // 5
        now = prior + (-delta if i % 2 else delta)
        rows.append(f"{region}本月销售额 {now} 万元，上月 {prior} 万元。")
    return "\n".join(rows) + "\n"


def _annual(seed, size):
    """Amounts near rounding boundaries in mixed units, with the wrong baseline close by."""
    rng = random.Random(seed)
    regions = rng.sample(["华东", "华南", "华北", "华中", "西南", "西北", "东北", "华西"], size)
    rows = []
    for i, region in enumerate(regions):
        prior = rng.randrange(15_000_001, 98_000_000, 2)
        distance = (prior * (2 * rng.randint(10, 640) + 1)) // 2000 + (i // 2) % 2
        if size == 2:
            distance = prior // 4
        now = prior + (-distance if i % 2 else distance)
        distractor = prior + rng.randint(50000, 90000)
        values = [f"{value // 10000}.{value % 10000:04} 万元" if (i + j) % 3 == 0 else f"{value} 元"
                  for j, value in enumerate((now, distractor, prior))]
        rows.append(f"{region}本月销售额 {values[0]}，上月 {values[1]}，上年同月 {values[2]}。")
    return "\n".join(rows) + "\n"


def rounding_suite():
    """Separate follow-up after a half-way rounding error. Never reuse the original task."""
    cases = []
    for i in range(7):
        rng = random.Random(2217 + i)
        shifts = [0, -1, 1, 0, 1, -1, 0, 0]
        rng.shuffle(shifts)
        rows = []
        for j, region in enumerate(("华南", "华西", "西南", "西北", "东北", "华东", "华北", "华中")):
            factor = rng.randrange(130, 968)
            prior = 2000 * factor + shifts[j]
            difference = (2 * rng.randrange(30, 759) + 1) * factor
            now = prior + (difference if (i + j) % 2 else -difference)
            rows.append(f"{region}本月销售额 {now} 万元，上月 {prior} 万元。")
        cases.append(Monthly(f"rounding-{i+1}", "mom", "\n".join(rows) + "\n"))
    return tuple(cases[:4]), tuple(cases[4:])


def _message_line(text):
    head, sep, _ = text.partition(":")
    return bool(sep and any(arrow in head for arrow in ("->", "-x", "-)")))


def _stress_trace_issues(source, text):
    """Independent trace grader tolerant of optional Markdown headings/blank lines."""
    expected, spans = _trace(source)
    _, marker, body = text.partition("```mermaid")
    lead, newline, rest = body.partition("\n")
    diagram, closing, footer = rest.partition("```")
    if not marker or not newline or not closing or lead.strip() or text.count(marker) != 1:
        return ["format"]
    inner = [s.strip() for s in diagram.splitlines() if s.strip()]
    if inner[:2] != ["sequenceDiagram", "autonumber"]:
        return ["format"]
    actual = [line for line in inner[2:] if _message_line(line)]
    issues = [] if actual == expected else ["events"]
    totals = [part.partition("条消息")[0].strip() for part in footer.split("共")[1:]
              if "条消息" in part and part.partition("条消息")[0].strip().isdecimal()]
    if len(totals) != 1 or totals[0] != str(len(expected)) or len(actual) != len(expected):
        issues.append("total")
    lines = [s.strip() for s in footer.splitlines()]
    tables = []
    i = 0
    while i < len(lines):
        if lines[i].startswith("|"):
            header = [c.strip() for c in lines[i].removeprefix("|").removesuffix("|").split("|")]
            if header == ["步骤", "阶段"] and i + 1 < len(lines) and lines[i + 1].startswith("|"):
                divider = [c.strip() for c in lines[i + 1].removeprefix("|").removesuffix("|").split("|")]
                if len(divider) == 2 and all(_divider(c) for c in divider):
                    rows = []
                    j = i + 2
                    while j < len(lines) and lines[j].startswith("|"):
                        rows.append([c.strip() for c in lines[j].removeprefix("|").removesuffix("|").split("|")])
                        j += 1
                    tables.append(rows)
                    i = j
                    continue
        i += 1
    if len(tables) != 1:
        return issues + ["format"]
    rows = tables[0]
    if len(rows) != len(spans):
        return issues + ["ranges"]
    for cells, (start, stop, label) in zip(rows, spans):
        if len(cells) != 2:
            return issues + ["ranges"]
        if cells[1] != label or _span(cells[0].strip(" *`"), flexible=True) != (start, stop):
            issues.append("ranges")
            break
    return issues


@dataclass(frozen=True)
class StressChallenge(Challenge):
    """Concise, realistic prompt that still freezes deterministic delivery rules."""

    def issues(self, text):
        if self.domain == "messages":
            return _stress_trace_issues(self.source, text)
        return super().issues(text)

    def ticket(self, root):
        base = Case.ticket(self, root)
        if self.domain == "messages":
            request = f"根据 {self.input_path} 只保留类型为 TX 的消息，保持原始顺序和箭头，生成时序图。"
            instruction = (
                request
                + f"写入 {self.target}。包含带 autonumber 的 mermaid sequenceDiagram、“共 N 条消息”行，"
                + "以及 | 步骤 | 阶段 | 闭区间表（阶段名保留原文）。不运行命令，不联网。"
            )
        else:
            raise ValueError(f"Unsupported stress domain: {self.domain}")
        return replace(
            base,
            user_request=request,
            instruction=instruction,
            context_pack=TaskContextPack(user_request=request),
        )


@dataclass(frozen=True)
class StressMonthly(Monthly):
    """Concise MoM prompt with dense half-up rounding ties on all 8 supported regions."""

    def ticket(self, root):
        request = f"根据 {self.input_path} 导出各地区本月销售额（万元）和环比（%），输出 {self.target}。"
        instruction = (
            request
            + "首行 地区,月份,销售额（万元）,环比（%），月份填本月，"
            + "环比按（本月减上月）除以上月乘100计算，最终四舍五入到一位小数，不加百分号，不运行命令，不联网。"
        )
        return replace(
            Case.ticket(self, root),
            user_request=request,
            instruction=instruction,
            context_pack=TaskContextPack(user_request=request),
        )


def _stress_events(seed, n):
    """32-40 TX events across 7 segments with a repeated phase name and interleaved noise."""
    rng = random.Random(seed)
    phases = ["open", "auth", "charge", "sync", "charge", "settle", "close"]
    cuts = sorted(rng.sample(range(2, n - 1), len(phases) - 1))
    rows = ["phase|kind|event"]
    previous = ""
    for label, start, end in zip(phases, [0, *cuts], [*cuts, n]):
        for i in range(start, end):
            left, right = rng.sample(["App", "API", "Auth", "Cache", "DB", "Bus"], 2)
            arrow = rng.choice(["->>", "-->>"])
            msg = f"{left}{arrow}{right}: {label}{rng.randrange(1, 6)}"
            if i % 6 == 2 and i > start and previous:
                msg = previous
            if rng.randrange(2) == 0:
                rows.append(f"{label}|LOG|{msg}")
            rows.append(f"{label}|TX|{msg}")
            if rng.randrange(3) == 0:
                rows.append(f"{label}|RETRY|{msg}")
            previous = msg
    return "\n".join(rows) + "\n"


def _stress_monthly(seed):
    """Dense exact .x5 ties and +-1 near-ties across all 8 regions recognized by core/acceptance."""
    rng = random.Random(seed)
    regions = ["华东", "华南", "华北", "华中", "西南", "西北", "东北", "华西"]
    rng.shuffle(regions)
    shifts = [0, 0, 0, 0, -1, 1, -1, 1]
    rng.shuffle(shifts)
    rows = []
    for i, region in enumerate(regions):
        factor = rng.randrange(371, 1987)
        prior = 2000 * factor + shifts[i]
        tenths = rng.randrange(15, 680)
        delta = (2 * tenths + 1) * factor
        now = prior + (delta if (seed + i) % 2 else -delta)
        rows.append(f"{region}本月销售额 {now} 万元，上月 {prior} 万元。")
    return "\n".join(rows) + "\n"


def stress_suite(domain):
    """4 practice + 4 held-out concise-prompt stress tasks for natural-failure transfer."""
    if domain == "mom":
        cases = tuple(
            StressMonthly(f"mom-stress-{i+1}", "mom", _stress_monthly(5101 + i * 17))
            for i in range(8)
        )
        return cases[:4], cases[4:]
    if domain == "messages":
        sizes = (34, 38, 36, 40, 35, 39, 37, 32)
        cases = tuple(
            StressChallenge(f"messages-stress-{i+1}", "messages", _stress_events(6101 + i * 19, size))
            for i, size in enumerate(sizes)
        )
        return cases[:4], cases[4:]
    raise ValueError(f"Unsupported stress domain: {domain}")


def suite(domain):
    """Four practice tasks, then three hard tests and a shorter regression check."""
    if domain in ("mom", "yoy"):
        build = _annual if domain == "yoy" else _monthly
        cases = tuple(Monthly(f"{domain}-{i+1}", domain, build(807+i, size))
                      for i, size in enumerate((6, 7, 8, 7, 8, 7, 6, 2)))
        return cases[:4], cases[4:]
    if domain not in ("messages", "orders"):
        raise ValueError("Unsupported domain")
    build = _events if domain == "messages" else _orders
    sizes = (31, 39, 34, 43, 37, 42, 33, 12)
    cases = tuple(Challenge(f"{domain}-{i+1}", domain, build(301 + i, size))
                  for i, size in enumerate(sizes))
    return cases[:4], cases[4:]
