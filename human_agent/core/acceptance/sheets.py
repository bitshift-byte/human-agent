"""Check literal cells and a deliberately small, independently recomputable SUM subset."""

import csv
from collections import Counter
from decimal import Decimal
import re

from human_agent.contracts import SheetEvidence

_TOTAL_LABELS = {"合计", "共计", "总计"}


def _sum(sheet: SheetEvidence, formula: str) -> Decimal | None:
    match = re.fullmatch(r"SUM\(([A-Z]{1,3})([1-9]\d{0,5}):\1([1-9]\d{0,5})\)", formula)
    if not match:
        return None
    start, end = int(match[2]), int(match[3])
    if end < start or end - start >= 10000:
        return None
    total = Decimal(0)
    for n in range(start, end + 1):
        ref = f"{match[1]}{n}"
        value = sheet.cells.get(ref, "")
        if ref not in sheet.numeric or not re.fullmatch(r"-?\d{1,12}(?:\.\d{1,8})?", value):
            return None
        total += Decimal(value)
    return total


def check_sheet(spec: dict, sheet: SheetEvidence, sources: dict | None = None) -> dict:
    checks = {}
    if spec.get("sheet") and not sheet.csv:
        checks["sheet"] = (spec["sheet"] in sheet.names, "按工作簿目录核对指定工作表。")
    if not sheet.cells:
        return checks
    rows = {int(ref.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ")) for ref in sheet.cells}
    data_rows = rows - {1}
    if spec.get("rows") is not None:
        checks["rows"] = (len(data_rows) == spec["rows"], f"除首行标题外有 {len(data_rows)} 行非空数据。")
    if key := spec.get("primary_key"):
        keys = re.split(r"\s*(?:[、,，+]|和|与)\s*", key) if spec.get("metric") or spec.get("enhanced") else [key]
        cols = [cell[:-1] for cell, value in sheet.cells.items()
                if re.fullmatch(r"[A-Z]+1", cell) and value in keys]
        if len(cols) != len(keys) or {sheet.cells[col+"1"] for col in cols} != set(keys):
            checks["primary_key"] = (False, "未找到唯一的指定主键列。")
        else:
            if not any(f"{col}{n}" in sheet.formulas for col in cols for n in data_rows):
                values = [tuple(sheet.cells.get(f"{col}{n}", "").strip() for col in cols) for n in sorted(data_rows)]
                valid = bool(values) and all(all(row) for row in values) and len(set(values)) == len(values)
                checks["primary_key"] = (valid, "核对主键列是否存在空值或重复值。")
                if spec.get("enhanced") and not valid:
                    counts = Counter(values)
                    bad = [n for n, row in zip(sorted(data_rows), values) if not all(row) or counts[row] > 1]
                    checks["primary_key"] = False, "主键缺失或重复，请核对这些行。", dict(rows=bad[:32])
    if not sheet.csv and (formulas := spec.get("formulas")):
        matches = all(sheet.formulas.get(ref, "").upper() == expr for ref, expr in formulas)
        checks["formula"] = (matches, "按指定单元格和公式原文核对。")
        if spec.get("total") and len(formulas) == 1:
            value = _sum(sheet, sheet.formulas.get(formulas[0][0], "").upper())
            if value is not None:
                checks["total"] = (value == Decimal(spec["total"]), "从原始数值独立重算 SUM 区间。")
    if spec.get("enhanced") and not sheet.csv:
        _workbook_checks(checks, spec, sheet, sources, data_rows)
    return checks


def _workbook_checks(checks, spec, sheet, sources, data_rows):
    name = spec.get("sheet") or sheet.names[0]
    issues = list(sheet.issues)
    ranges = {}
    summary_rows = {int(re.search(r"\d+$", ref)[0]) for ref, value in sheet.cells.items()
                    if value.strip() in _TOTAL_LABELS}
    detail_rows = data_rows - summary_rows
    if len(sheet.formulas) > 64:
        issues.append("公式数量超出独立复算范围")
    else:
        for cell, raw in sheet.formulas.items():
            if _sum(sheet, raw.upper()) is None:
                issues.append(f"{cell} 无法独立复算")
                continue
            col, first, last = re.fullmatch(r"SUM\(([A-Z]{1,3})(\d+):\1(\d+)\)", raw.upper()).groups()
            ranges[cell] = col, int(first), int(last)
            target, row = re.fullmatch(r"([A-Z]+)(\d+)", cell).groups()
            if int(row) in summary_rows and (target != col or set(range(int(first), int(last) + 1)) != detail_rows):
                issues.append(f"{cell} 的合计范围未覆盖同列全部明细")
    if issues:
        checks["workbook"] = None, "、".join(issues[:6]) + "，请使用无宏、无外链的可复算副本。"
    else:
        checks["workbook"] = True, "只读检查所选工作表，独立复算可识别的 SUM 公式。"
    if "formula" in checks and not checks["formula"][0]:
        differences = [
            dict(sheet=name, cell=cell, old=sheet.formulas.get(cell, sheet.cells.get(cell, ""))[:120],
                 value=expr[:120], affected=[])
            for cell, expr in spec["formulas"] if sheet.formulas.get(cell, "").upper() != expr
        ]
        checks["formula"] = False, "实际公式与指定公式范围不一致。", dict(differences=differences[:32])
    if not sources or len(sources) != 1 or not checks.get("primary_key", (False,))[0]:
        return
    path, source = next(iter(sources.items()))
    if not path.lower().endswith(".csv"):
        return
    try:
        checks["cells"] = _compare_cells(spec, sheet, name, data_rows, path, source, ranges)
    except (ValueError, csv.Error):
        checks["cells"] = None, "CSV 缺少唯一业务键、列名不符或含无法核对的单元格，请核实。"


def _compare_cells(spec, sheet, name, rows, path, text, ranges):
    """Join by named keys and compare literal values, never computed or cached cells."""
    keys = re.split(r"\s*(?:[、,，+]|和|与)\s*", spec["primary_key"])
    headers = [(value, ref[:-1]) for ref, value in sheet.cells.items() if re.fullmatch(r"[A-Z]+1", ref)]
    columns = dict(headers)
    lines = text.splitlines()
    if len(headers) != len(columns) or not lines or len(lines) > 10001 or len(columns) > 128:
        raise ValueError
    titles, = csv.reader([lines[0]], strict=True)
    if set(titles) != set(columns) or len(titles) != len(columns) or not set(keys) < set(titles):
        raise ValueError
    index = {}
    for number, line in enumerate(lines[1:], 2):
        row, = csv.reader([line], strict=True)
        record = dict(zip(titles, row, strict=True))
        key = tuple(record[k].strip() for k in keys)
        if key in index or not all(key):
            raise ValueError
        index[key] = number, record
    if not index:
        raise ValueError
    differences = []
    for n in sorted(rows):
        key = tuple(sheet.cells.get(f"{columns[k]}{n}", "").strip() for k in keys)
        if key not in index:
            if key[0] in _TOTAL_LABELS and any(f"{col}{n}" in ranges for col in columns.values()):
                continue
            return False, f"第 {n} 行的业务键不在已核实的 CSV 中。"
        number, record = index.pop(key)
        for title, col in columns.items():
            if title in keys:
                continue
            cell = f"{col}{n}"
            old, value = sheet.cells.get(cell, ""), record[title]
            if cell in sheet.formulas or value.startswith(("=", "@")) or len(value) > 120 or len(old) > 120:
                raise ValueError
            if cell in sheet.numeric:
                if not all(re.fullmatch(r"-?\d{1,18}(?:\.\d{1,8})?", v) for v in (old, value)):
                    raise ValueError
                equal = Decimal(old) == Decimal(value)
            else:
                equal = old == value
            if not equal and len(differences) < 32:
                affected = [ref for ref, (c, start, end) in ranges.items() if c == col and start <= n <= end]
                differences.append(dict(sheet=name, cell=cell, old=old, value=value, source=f"{path}:L{number}",
                                        affected=affected))
    if index:
        return False, f"工作表缺少 {len(index)} 条原始记录。", dict(differences=differences)
    return not differences, "按唯一键逐项核对同名列，最多列出 32 处差异。", dict(differences=differences)
