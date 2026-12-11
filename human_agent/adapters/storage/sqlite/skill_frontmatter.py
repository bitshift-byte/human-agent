"""Codec for optional YAML metadata in specialist skill documents."""

from __future__ import annotations

import re
from dataclasses import asdict

import yaml

from human_agent.contracts import MAX_SKILL_CHARS, DynamicOrganSpec

_MAX_HEADER_CHARS = 64 * 1024
MAX_SKILL_DOCUMENT_CHARS = MAX_SKILL_CHARS + _MAX_HEADER_CHARS + 16
_OPEN = re.compile(r"\A\ufeff?---[ \t]*\r?\n")
_CLOSE = re.compile(r"^---[ \t]*(?:\r?\n|$)", re.MULTILINE)
_JSON_TAGS = frozenset(f"tag:yaml.org,2002:{name}" for name in ("null", "bool", "int", "float", "str", "seq", "map"))


class _FrontmatterLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        event = self.peek_event()
        if getattr(event, "anchor", None) is not None:
            raise ValueError("操作手册 YAML 不能使用锚点或别名。")
        if getattr(event, "tag", None) is not None:
            raise ValueError("操作手册 YAML 不能使用显式数据标签。")
        node = super().compose_node(parent, index)
        if node.tag not in _JSON_TAGS:
            raise ValueError("操作手册 YAML 只能使用可表示为 JSON 的值。")
        return node

    def construct_mapping(self, node, deep=False):
        if not isinstance(node, yaml.MappingNode):
            return super().construct_mapping(node, deep=deep)
        mapping = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in mapping:
                raise ValueError("操作手册 YAML 的字段名必须为文本且不能重复。")
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def split_document(markdown: str) -> tuple[str | None, str]:
    """Separate the envelope from the body without interpreting its metadata."""
    opening = _OPEN.match(markdown)
    closing = _CLOSE.search(markdown, opening.end()) if opening else None
    if opening is None or closing is None:
        return None, markdown
    return markdown[opening.end():closing.start()], markdown[closing.end():]


def parse_document(markdown: str) -> tuple[dict | None, str]:
    if len(markdown) > MAX_SKILL_DOCUMENT_CHARS:
        raise ValueError("专员操作手册超出长度上限。")
    header, body = split_document(markdown)
    if header is None:
        return None, body
    if len(header) > _MAX_HEADER_CHARS:
        raise ValueError("操作手册 YAML 超出长度上限。")
    try:
        values = yaml.load(header, Loader=_FrontmatterLoader)
    except (yaml.YAMLError, RecursionError, OverflowError):
        raise ValueError("操作手册 YAML 格式无效。") from None
    if not isinstance(values, dict):
        raise ValueError("操作手册 YAML 必须为对象。")
    return values, body


def skill_header(spec: DynamicOrganSpec) -> dict:
    config = asdict(spec.config)
    return {
        "name": spec.display_name,
        "description": spec.core_summary,
        "topic_key": spec.topic_key,
        "trigger_cues": spec.trigger_cues,
        "capability_profile": spec.capability_profile.value,
        "runtime_backend": spec.runtime_backend,
        "allowed_tools": spec.allowed_tools,
        "pinned": spec.pinned,
        "schema_version": config["schema_version"],
        "skills": config["skills"],
        "mcp_servers": config["mcp"],
        "memory": config["memory"],
        "model": config["model"],
        "execution": config["execution"],
        "extra": config["extra"],
    }


def render_document(spec: DynamicOrganSpec, body: str) -> str:
    header = yaml.safe_dump(skill_header(spec), allow_unicode=True, sort_keys=False)
    if len(header) > _MAX_HEADER_CHARS:
        raise ValueError("操作手册 YAML 超出长度上限。")
    return f"---\n{header}---\n{body}"
