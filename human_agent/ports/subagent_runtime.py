"""Abstract SubAgentRuntime socket protocol (e.g. LangGraph ReAct, DeepAgents, or CLI runner)."""

from __future__ import annotations

from collections.abc import Collection
from typing import Protocol, runtime_checkable

from human_agent.contracts import ExecutionScope, OrganRuntimeConfig, OrganTicket, SubAgentRunOutput, TaskContextPack


@runtime_checkable
class TicketRuntime(Protocol):
    async def run_ticket(self, ticket: OrganTicket, system_skill_md: str = "") -> SubAgentRunOutput: ...


class CliTicketRuntime(TicketRuntime, Protocol):
    def availability(self) -> tuple[bool, str]: ...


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
        writable: bool = True,
        scope_paths: Collection[str] = (),
        board_path: str | None = None,
        notes_path: str | None = None,
        review_paths: tuple[str, ...] = (),
        allowed_tools: Collection[str] | None = None,
        organ_config: OrganRuntimeConfig | None = None,
        quiet: bool = False,
        approved_command: str | None = None,
        execution_scope: ExecutionScope | None = None,
    ) -> SubAgentRunOutput: ...
