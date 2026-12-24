"""Deterministic checks on authorized snapshots. No file access or execution."""

import csv
import io
import re
from collections import Counter
from decimal import Decimal


def check(key, status, detail):
    return dict(key=key, status=status, detail=detail)


def empty_test_run(output):
    return bool(
        re.search(
            r"(?im)^\s*(?:=+\s*)?(?:Ran 0 tests?\b|no tests (?:ran|found|collected)\b|"
            r"collected 0 items\b|0 passing\b|Tests:\s+0 total\b)",
            output,
        )
    )


def _check_step_table(section, messages):
    """Only check an explicit Markdown step table attached to this diagram."""
    table = re.search(
        r"(?im)^\s*\|\s*(?:步骤|消息编号|步骤编号)\s*\|[^\n]*\n[ \t]*\|[ :|-]+\n((?:[ \t]*\|[^\n]*(?:\n|$))+)",
        section,
    )
    if not table:
        return []
    expected = 1
    for row in table[1].splitlines():
        cell = row.split("|")[1].strip(" *`")
        match = re.fullmatch(r"(\d{1,6})(?:\s*[-~—–至]\s*(\d{1,6}))?", cell)
        if not match:
            return [check("messages", "unknown", "步骤表的编号格式需要人工核对。")]
        first, last = int(match[1]), int(match[2] or match[1])
        if first != expected or last < first or last > messages:
            return [
                check(
                    "messages",
                    "failed",
                    f"步骤表应从第 {expected} 条接续，实际为 {cell}。图中共有 {messages} 条消息。",
                )
            ]
        expected = last + 1
    passed = expected == messages + 1
    return [
        check(
            "messages",
            "passed" if passed else "failed",
            f"步骤表覆盖 1–{expected - 1}，图中共有 {messages} 条消息。",
        )
    ]


def diagram_checks(text):
    """Check plain sequence syntax. Leave unsupported numbering explicitly unverified."""
    blocks = re.findall(r"(?ims)^[ \t]*```mermaid[ \t]*\n(.*?)^[ \t]*```[ \t]*$", text)
    if len(blocks) != len(re.findall(r"(?im)^[ \t]*```mermaid\b", text)):
        return [check("diagram", "failed", "Mermaid 代码块没有闭合。")]
    rows = []
    for index, block in enumerate(blocks, 1):
        lines = [
            x.strip()
            for x in block.splitlines()
            if x.strip() and not x.strip().startswith("%%")
        ]
        prefix = f"图 {index} · "
        if (
            not lines
            or re.search(r"(?im)^\s*(?:---|%%\{|click\s)", block)
            or len(block) > 40000
        ):
            rows.append(
                check(
                    "diagram",
                    "failed",
                    prefix
                    + "图为空或包含查看器禁止的指令。请移除 YAML 头、配置指令及 click，把标题移到代码块外。",
                )
            )
            continue
        if lines[0] != "sequenceDiagram":
            continue
        depth = messages = 0
        unknown = False
        for line in lines[1:]:
            word = line.split()[0]
            if word in {
                "alt",
                "loop",
                "rect",
                "par",
                "opt",
                "critical",
                "break",
                "box",
            }:
                depth += 1
            elif line == "end":
                depth -= 1
                if depth < 0:
                    break
            elif re.match(
                r"^[\w.]+\s*(?:--?>>?|--?x|--?\)|<<--?>>)[+-]?\s*[\w.]+\s*:", line
            ):
                messages += 1
            elif line != "autonumber" and word.lower() not in {
                "actor",
                "participant",
                "note",
                "activate",
                "deactivate",
                "else",
                "and",
                "option",
                "title",
            }:
                unknown = True
        if unknown:
            rows.append(
                check(
                    "messages",
                    "unknown",
                    prefix + "请人工核对特殊编号或未支持的时序语法。",
                )
            )
        elif depth or not messages:
            rows.append(check("messages", "failed", prefix + "分支未配对或没有消息。"))
        else:
            if "autonumber" in lines:
                section = text.partition(block)[2].split("```mermaid", 1)[0]
                rows.extend(_check_step_table(section, messages))
            outside = text
            for b in blocks:
                outside = outside.replace(b, "")
            counts = re.findall(r"(?:共|总计|合计|实际)\s*(\d{1,6})\s*条消息", outside)
            conflict = any(int(n) != messages for n in counts)
            if conflict and sum("sequenceDiagram" in b for b in blocks) > 1:
                rows.append(
                    check(
                        "messages",
                        "unknown",
                        prefix + "多个时序图需要分别注明消息总数。",
                    )
                )
            else:
                rows.append(
                    check(
                        "messages",
                        "failed" if conflict else "passed",
                        prefix
                        + f"静态计数 {messages} 条消息。"
                        + ("请更正说明。" if conflict else ""),
                    )
                )
    return rows


def order_checks(texts):
    """Explicit order_id + amount_cents/amount_yuan tables only. Never guess units."""
    tables = []
    for text in texts:
        header = text.partition("\n")[0].strip()
        columns = header.split(",")
        if "order_id" not in columns or not {
            "amount_cents",
            "amount_yuan",
        }.intersection(columns):
            continue
        units = set(columns) & {"amount_cents", "amount_yuan"}
        if len(units) != 1 or len(set(columns)) != len(columns):
            return [check("orders", "unknown", "订单版本或金额单位不唯一。")]
        key = units.pop()
        values, ids = {}, Counter()
        try:
            for row in csv.DictReader(io.StringIO(text), strict=True):
                name = (row["order_id"] or "").strip()
                amount = row[key] or ""
                if (
                    not name
                    or None in row
                    or not re.fullmatch(
                        r"-?\d{1,18}"
                        + (r"(?:\.\d{1,2})?" if key == "amount_yuan" else ""),
                        amount,
                    )
                ):
                    raise ValueError
                ids[name] += 1
                values[name] = Decimal(amount) / (100 if key == "amount_cents" else 1)
        except (ValueError, csv.Error, KeyError):
            return [check("orders", "unknown", "缺少可核对的订单号或金额。")]
        tables.append((key, values, ids))
    if not tables:
        return []
    base = tables[0][1]
    errors = []
    for _, values, ids in tables:
        for label, keys in (
            ("重复", {k for k, n in ids.items() if n > 1}),
            ("缺失或多出", base.keys() ^ values.keys()),
            (
                "金额不符",
                {k for k in base.keys() & values.keys() if base[k] != values[k]},
            ),
        ):
            if keys:
                errors.append(label + " " + ", ".join(sorted(keys)[:8])[:150])
    if not base or errors:
        return [check("orders", "failed", "。".join(errors)[:500] or "没有订单。")]
    if len(tables) < 2:
        return [
            check("orders", "unknown", "需要另一份不同版本的订单材料才能逐笔对账。")
        ]
    return [
        check(
            "orders",
            "passed",
            f"逐笔核对 {len(base)} 笔，合计 {sum(base.values())} 元。",
        )
    ]


def test_evidence(command, output):
    """Recognize positive test discovery, not arbitrary command success."""
    import shlex

    if not command or not output or empty_test_run(output):
        return False
    try:
        argv = shlex.split(command)
    except ValueError:
        return False
    if not argv or any(c in command for c in ";&|\n`$<>"):
        return False
    if argv[0] == "env":
        argv = argv[1:]
    while argv and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=[^\s;&|`$<>]*", argv[0]):
        argv = argv[1:]
    if not argv:
        return False
    if re.fullmatch(r"python(?:3(?:\.\d+)?)?", argv[0]) and argv[1:2] == ["-m"]:
        argv = argv[2:]
    if not argv:
        return False
    if argv[0] == "unittest":
        count = re.search(r"(?m)^Ran (\d+) tests?\b", output)
        skipped = re.search(r"\bskipped=(\d+)", output)
        return bool(
            count
            and int(count[1]) > (int(skipped[1]) if skipped else 0)
            and re.search(r"(?m)^OK(?:\s|$)", output)
        )
    if argv[0] == "pytest":
        return bool(re.search(r"\b[1-9]\d* passed\b", output))
    if argv[:2] in (["npm", "test"], ["node", "--test"]) or argv[0] in {
        "vitest",
        "jest",
    }:
        return bool(re.search(r"(?:\b[1-9]\d* passed\b|# pass [1-9]\d*\b)", output))
    return False
