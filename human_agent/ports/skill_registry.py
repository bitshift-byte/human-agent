"""Abstract port contract for agentskills.io skill registry."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any, Protocol

from human_agent.contracts import AgentSkillDocument, AgentSkillMetadata


class SkillRegistryPort(Protocol):
    def list_skills(self, *, allowed_skill_ids: Collection[str] | None = None) -> list[AgentSkillMetadata]: ...

    def search_skills(
        self, query: str = "", *, limit: int = 8, allowed_skill_ids: Collection[str] | None = None,
    ) -> list[AgentSkillMetadata]: ...

    def read_skill(self, skill_id: str) -> AgentSkillDocument | None: ...

    def read_reference(self, skill_id: str, rel_path: str) -> str: ...

    def import_to_organ_proposal(
        self, skill_id: str, *, capability_profile: str = "research_readonly",
    ) -> dict[str, Any]: ...
