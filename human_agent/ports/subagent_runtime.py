"""Abstract SubAgentRuntime socket protocol (e.g. LangGraph ReAct, DeepAgents, or CLI runner)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from human_agent.contracts import OrganTicket, SubAgentRunOutput, TaskContextPack


class CliTicketRuntime(Protocol):
    def availability(self) -> tuple[bool, str]: ...

    async def run_ticket(self, ticket: OrganTicket, system_skill_md: str = "") -> SubAgentRunOutput: ...


@runtime_checkable
class SubAgentRuntime(Protocol):
    async def run_task(
        self,
        *,
        task_id: str,
        organ_id: str,
        system_skill_md: str,
        instruction: str,
        toolset_kind: str = "research",
        source_needed: str | None = None,
        expected_result: str = "inspect",
        user_request: str = "",
        workspace_override: str | None = None,
        force_read_only: bool = False,
        context_pack: TaskContextPack | None = None,
    ) -> SubAgentRunOutput: ...
