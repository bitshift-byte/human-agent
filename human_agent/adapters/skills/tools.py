"""LangChain progressive-disclosure tools for agentskills.io external skills."""

from __future__ import annotations

import logging
from collections.abc import Collection
from typing import Any

from langchain_core.tools import ToolException, tool

from human_agent.ports import SkillRegistryPort

from .scoped import active_scope

logger = logging.getLogger(__name__)


def preload_skill_markdown(
    registry: SkillRegistryPort,
    skill_ids: Collection[str],
    *,
    allowed_skill_ids: Collection[str] | None = None,
    char_budget: int,
) -> str:
    """Render authorized skills in configuration order within the character budget."""
    sections: list[str] = []
    remaining = char_budget
    scope = active_scope.get()
    if scope and scope.active and scope.auto_load:
        skill_ids = dict.fromkeys((scope.auto_load, *skill_ids))
    for skill_id in skill_ids:
        if remaining <= 0:
            break
        if allowed_skill_ids is not None and skill_id not in allowed_skill_ids:
            continue
        try:
            doc = registry.read_skill(skill_id)
        except OSError as exc:
            logger.warning("Cannot preload external skill %s: %s", skill_id, exc)
            continue
        if doc is None or not doc.body_markdown.strip():
            logger.warning("Cannot preload unavailable external skill %s", skill_id)
            continue

        separator = "\n\n" if sections else ""
        heading = f"{separator}## {doc.metadata.name} ({doc.metadata.skill_id})\n"
        if len(heading) >= remaining:
            break
        if scope and skill_id in scope.versions and len(heading + doc.body_markdown) > remaining:
            # A partial method omits some of its instructions and cannot count as a load.
            continue
        section = (heading + doc.body_markdown)[:remaining]
        if len(section) == len(heading + doc.body_markdown) and scope:
            scope.record_load(doc.metadata.skill_id, doc.metadata.skill_md_path)
        sections.append(section)
        remaining -= len(section)
    return "".join(sections)


def build_skill_tools(
    registry: SkillRegistryPort, *, allowed_skill_ids: Collection[str] | None = None,
) -> list[Any]:
    allowed = None if allowed_skill_ids is None else frozenset(allowed_skill_ids)

    def require_skill_access(skill_id: str) -> None:
        if allowed is not None and skill_id not in allowed:
            raise ToolException("该专员未授权访问指定外部技能。")

    @tool
    def skill_search(query: str = "") -> str:
        """Layer 1：按关键词检索可用外部技能（SKILL.md），返回 skill_id、名称和简述。"""
        hits = registry.search_skills(query, limit=10, allowed_skill_ids=allowed)
        if not hits:
            return "未匹配到外部技能。"
        rows = [
            f"- {item.skill_id} ({item.name}, 来源={item.source}): {item.description}"
            for item in hits
        ]
        return "\n".join(rows)[:3000]

    @tool
    def skill_load(skill_id: str) -> str:
        """Layer 2：按 skill_id 加载该外部技能的完整 SKILL.md 指引及可用参考文件清单。"""
        skill_id = skill_id.strip()
        require_skill_access(skill_id)
        doc = registry.read_skill(skill_id)
        if doc is None:
            raise ToolException(f"未找到外部技能：{skill_id}")
        if not doc.body_markdown.strip():
            raise ToolException("外部技能没有可读的操作正文。")
        if scope := active_scope.get():
            scope.record_load(doc.metadata.skill_id, doc.metadata.skill_md_path)
        sections = [f"# {doc.metadata.name} ({doc.metadata.skill_id})\n{doc.body_markdown}"]
        if doc.metadata.reference_files:
            sections.append("可用参考文件（用 skill_read_reference 按需读取）：\n" + "\n".join(
                f"- {path}" for path in doc.metadata.reference_files[:20]
            ))
        if doc.metadata.script_files:
            sections.append("附带脚本路径（仅作参考）：\n" + "\n".join(
                f"- {path}" for path in doc.metadata.script_files[:20]
            ))
        return "\n\n".join(sections)[:12000]

    @tool
    def skill_read_reference(skill_id: str, rel_path: str) -> str:
        """Layer 3：按需读取外部技能目录下的 references/ 或 assets/ 参考文件内容。"""
        skill_id = skill_id.strip()
        require_skill_access(skill_id)
        try:
            return registry.read_reference(skill_id, rel_path)
        except (KeyError, ValueError, FileNotFoundError) as exc:
            raise ToolException(str(exc)) from exc

    skill_search.handle_tool_error = True
    skill_load.handle_tool_error = True
    skill_read_reference.handle_tool_error = True
    return [skill_search, skill_load, skill_read_reference]
