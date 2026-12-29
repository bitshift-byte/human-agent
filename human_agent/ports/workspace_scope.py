"""Port for validating session workspaces and resolving per-ticket ExecutionScopes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from human_agent.contracts import ExecutionScope


@dataclass(frozen=True, slots=True)
class ScopeResolution:
    """Outcome of resolving a ticket's workspace root and mounts."""

    status: Literal["default", "ok", "missing", "forbidden", "ambiguous"]
    scope: ExecutionScope | None = None
    approval_key: str = ""
    approval_rule: str = ""
    approval_text: str = ""
    reason: str = ""


class WorkspaceScopeResolverPort(Protocol):
    @property
    def default_workspace(self) -> str: ...

    def validate_session_workspace(self, raw_path: str) -> tuple[str | None, str]: ...

    def resolve_ticket_scope(
        self,
        *,
        session_workspace: str,
        user_request: str,
        source_needed: str | None,
        expected_result: str,
        read_only: bool,
        require_isolated_write: bool,
        has_artifact_outputs: bool,
    ) -> ScopeResolution: ...

    def is_protected_app_workspace(self, workspace_root: str) -> bool: ...
