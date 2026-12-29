"""YAML frontmatter parser and renderer compatible with agentskills.io SKILL.md."""

from __future__ import annotations

from typing import Any

import yaml


def _split_frontmatter(raw: str) -> tuple[str, str] | None:
    if raw.startswith("---\n"):
        start = 4
    elif raw.startswith("---\r\n"):
        start = 5
    else:
        return None
    pos = start
    while True:
        idx = raw.find("\n---", pos)
        if idx == -1:
            return None
        header_end = idx - 1 if idx > start and raw[idx - 1] == "\r" else idx
        after = idx + 4
        if after == len(raw):
            return raw[start:header_end], ""
        if raw[after] == "\n":
            return raw[start:header_end], raw[after + 1:]
        if raw.startswith("\r\n", after):
            return raw[start:header_end], raw[after + 2:]
        pos = after


def parse_allowed_tools(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str):
        return [part for part in raw.replace(",", " ").split() if part]
    return []


def parse_skill_frontmatter(raw: str) -> tuple[dict[str, Any], str]:
    split = _split_frontmatter(raw)
    if split is None:
        return {}, raw.strip()
    header_text, body = split
    try:
        loaded = yaml.safe_load(header_text)
    except yaml.YAMLError:
        return {}, raw.strip()
    if not isinstance(loaded, dict):
        return {}, raw.strip()
    return {str(k): v for k, v in loaded.items()}, body.strip()


def render_skill_markdown(
    name: str,
    description: str,
    body: str,
    *,
    allowed_tools: list[str] | None = None,
) -> str:
    meta: dict[str, Any] = {
        "name": name.strip(),
        "description": description.strip(),
    }
    if allowed_tools:
        meta["allowed-tools"] = " ".join(tool.strip() for tool in allowed_tools if tool.strip())
    frontmatter = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{frontmatter}\n---\n\n{body.strip()}\n"
