"""Read bounded local CSV and OOXML cells. Never run formulas or follow external links."""

import csv
from io import BytesIO, StringIO
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile
from zlib import error as ZlibError

from human_agent.contracts import SheetEvidence


def _xml(archive: ZipFile, name: str) -> ET.Element:
    info = archive.getinfo(name)
    if info.file_size > 2_097_152 or info.compress_type not in {0, 8} or info.flag_bits & 1:
        raise ValueError("Unsupported workbook member")
    text = archive.read(info).decode("utf-8-sig")
    if "\0" in text or "<!" in text:
        raise ValueError("Unsafe workbook XML")
    return ET.fromstring(text)


def _column(n: int) -> str:
    output = ""
    while n:
        n, digit = divmod(n - 1, 26)
        output = chr(65 + digit) + output
    return output


def _csv(data: bytes) -> SheetEvidence:
    cells = {}
    for n, row in enumerate(csv.reader(StringIO(data.decode("utf-8-sig")), strict=True), 1):
        if n > 10001 or len(row) > 1024 or len(cells) > 50000:
            raise ValueError("CSV too large")
        for i, value in enumerate(row, 1):
            if value:
                cells[f"{_column(i)}{n}"] = value
    return SheetEvidence((), cells, csv=True)


def _xlsx(archive: ZipFile, wanted: str, *, enhanced: bool = False) -> SheetEvidence:
    members = archive.namelist()
    if len(members) > 512 or len(set(members)) != len(members):
        raise ValueError("Ambiguous workbook")
    sheets = _xml(archive, "xl/workbook.xml").findall("./{*}sheets/{*}sheet")
    names = tuple(s.attrib["name"] for s in sheets)
    if len(set(names)) != len(names):
        raise ValueError("Duplicate worksheet names")
    if not wanted and len(sheets) == 1:
        wanted = names[0]
    if wanted not in names:
        return SheetEvidence(names)
    sheet = sheets[names.index(wanted)]
    rel_id, = [v for k, v in sheet.attrib.items() if k.endswith("}id")]
    rels = _xml(archive, "xl/_rels/workbook.xml.rels")
    relation, = [el for el in rels if el.get("Id") == rel_id]
    target = relation.attrib["Target"].removeprefix("/xl/")
    if relation.get("TargetMode") == "External" or not re.fullmatch(r"worksheets/[\w.-]+\.xml", target):
        raise ValueError("Unexpected worksheet location")
    strings = []
    if "xl/sharedStrings.xml" in members:
        strings = ["".join(t.text or "" for t in item.iterfind(".//{*}t"))
                   for item in _xml(archive, "xl/sharedStrings.xml").findall("{*}si")]
    cells, formulas = {}, {}
    numeric = set()
    contents = _xml(archive, "xl/" + target)
    issues = []
    if enhanced:
        if any("vbaproject" in name.lower() or "macrosheet" in name.lower() for name in members):
            issues.append("含宏")
        if (any("externallinks/" in name.lower() for name in members)
                or any(el.get("TargetMode") == "External" for el in rels)):
            issues.append("存在外部引用")
        if contents.find(".//{*}mergeCells") is not None:
            issues.append("合并单元格范围不明确")
    for row in contents.findall("./{*}sheetData/{*}row"):
        for cell in row.findall("{*}c"):
            ref = cell.attrib["r"]
            match = re.fullmatch(r"[A-Z]{1,3}([1-9]\d{0,5})", ref)
            if not match or row.get("r", match[1]) != match[1] or ref in cells:
                raise ValueError("Ambiguous cell reference")
            formula = cell.find("{*}f")
            value = cell.findtext("{*}v", "")
            if formula is not None:
                formulas[ref] = formula.text or ""
                value = ""  # Cached values are not calculation evidence.
            elif cell.get("t") == "s":
                if not value.isdecimal():
                    raise ValueError("Invalid shared string index")
                value = strings[int(value)]
            elif cell.get("t") == "inlineStr":
                value = "".join(t.text or "" for t in cell.iterfind(".//{*}t"))
            elif cell.get("t", "n") == "n":
                numeric.add(ref)
            if value or formula is not None:
                cells[ref] = value
    return SheetEvidence(names, cells, formulas, numeric=frozenset(numeric), issues=tuple(issues))


def read_sheet(data: bytes, spec: dict) -> SheetEvidence | None:
    try:
        if spec["artifact"].lower().endswith(".csv"):
            return _csv(data)
        with ZipFile(BytesIO(data)) as archive:
            return _xlsx(archive, spec.get("sheet", ""), enhanced=spec.get("enhanced", False))
    except (OSError, ValueError, IndexError, KeyError, csv.Error, ET.ParseError, BadZipFile, ZlibError, EOFError):
        return None
