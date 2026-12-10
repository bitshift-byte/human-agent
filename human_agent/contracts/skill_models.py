"""Contracts for agentskills.io-compatible external skill discovery and loading."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal


@dataclass(slots=True)
class AgentSkillMetadata:
    skill_id: str
    name: str
    description: str
    source: Literal["workspace", "user_home", "custom"]
    skill_dir: str
    skill_md_path: str
    has_scripts: bool = False
    has_references: bool = False
    has_assets: bool = False
    allowed_tools: list[str] = field(default_factory=list)
    reference_files: list[str] = field(default_factory=list)
    script_files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class AgentSkillDocument:
    metadata: AgentSkillMetadata
    body_markdown: str
    frontmatter: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "metadata": self.metadata.to_dict(),
            "body_markdown": self.body_markdown,
            "frontmatter": dict(self.frontmatter),
        }
