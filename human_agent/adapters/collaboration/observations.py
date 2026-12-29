"""Identify public capability evidence without publishing the content."""

from __future__ import annotations

import csv
from io import StringIO
from pathlib import Path
from xml.etree.ElementTree import ParseError, fromstring

_DATA_TERMS = ("数据分析", "统计数据", "图表", "图形", "报表", "可视化", "chart", "data analysis", "visualization")
_ARTIFACT_BYTES = 512 * 1024


def chart_artifacts(request: str, paths: list[str]) -> tuple[str, ...]:
    lowered = request.casefold()
    if not any(term in lowered for term in _DATA_TERMS):
        return ()
    return tuple(path for path in paths if Path(path).suffix.lower() in {".csv", ".tsv", ".svg"})


def has_verified_chart_artifact(workspace: Path, paths: tuple[str, ...]) -> bool:
    workspace = workspace.resolve()
    for candidate in paths:
        path = (workspace / candidate).resolve()
        if not path.is_relative_to(workspace) or not path.is_file():
            continue
        try:
            with path.open("rb") as source:
                content = source.read(_ARTIFACT_BYTES + 1)
            if len(content) > _ARTIFACT_BYTES:
                continue
            text = content.decode("utf-8-sig")
            if path.suffix.lower() == ".svg":
                if "<!DOCTYPE" in text.upper():
                    continue
                chart = fromstring(text)
                if chart.tag.rsplit("}", 1)[-1] == "svg" and any(
                    element.tag.rsplit("}", 1)[-1] in {"path", "rect", "line", "polyline", "circle"}
                    for element in chart.iter()
                ):
                    return True
            else:
                rows = csv.reader(StringIO(text), delimiter="\t" if path.suffix.lower() == ".tsv" else ",", strict=True)
                header = next(rows, [])
                sample = next(rows, [])
                if len(header) >= 2 and all(cell.strip() for cell in header) and len(sample) == len(header) and any(sample):
                    return True
        except (OSError, UnicodeError, csv.Error, ParseError):
            continue
    return False
