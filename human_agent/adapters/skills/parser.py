"""YAML frontmatter parser and renderer compatible with agentskills.io SKILL.md."""

from __future__ import annotations

import re
from typing import Any

import yaml

_FRONTMATTER_RE = re.compile(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", re.DOTALL)


def parse_allowed_tools(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str):
        return [part.strip() for part in re.split(r"[\s,]+", raw.strip()) if part.strip()]
    return []


def parse_skill_frontmatter(raw: str) -> tuple[dict[str, Any], str]:
    match = _FRONTMATTER_RE.match(raw)
    if not match:
        return {}, raw.strip()
    header_text, body = match.group(1), match.group(2)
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
