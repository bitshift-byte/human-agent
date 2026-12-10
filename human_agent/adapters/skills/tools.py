"""LangChain progressive-disclosure tools for agentskills.io external skills."""

from __future__ import annotations

from typing import Any

from langchain_core.tools import ToolException, tool

from human_agent.ports import SkillRegistryPort


def build_skill_tools(registry: SkillRegistryPort) -> list[Any]:
    @tool
    def skill_search(query: str = "") -> str:
        """Layer 1：按关键词检索可用外部技能（SKILL.md），返回 skill_id、名称和简述。"""
        hits = registry.search_skills(query, limit=10)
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
        doc = registry.read_skill(skill_id)
        if doc is None:
            raise ToolException(f"未找到外部技能：{skill_id}")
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
        try:
            return registry.read_reference(skill_id, rel_path)
        except (KeyError, ValueError, FileNotFoundError) as exc:
            raise ToolException(str(exc)) from exc

    skill_search.handle_tool_error = True
    skill_load.handle_tool_error = True
    skill_read_reference.handle_tool_error = True
    return [skill_search, skill_load, skill_read_reference]
