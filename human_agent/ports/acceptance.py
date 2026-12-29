"""Read-only acceptance and independent verifier ports."""

from typing import Protocol

from human_agent.contracts import CriterionSpec, CriterionVerdict, ExecutionScope, OrganResult


class AcceptancePort(Protocol):
    def read_bytes(self, path: str) -> bytes | None: ...

    def digest(self, path: str) -> str: ...

    def matches(self, path: str, digest: str) -> bool: ...


class DomainVerifierPack(Protocol):
    """Pluggable domain-specific verifier kept outside core checks."""

    pack_id: str

    def supports(self, spec: dict) -> bool: ...

    def evaluate(
        self,
        spec: dict,
        *,
        text: str | None = None,
        sources: dict[str, str] | None = None,
        result: OrganResult | None = None,
    ) -> dict[str, tuple[bool | None, str]]: ...


class VerifierAgentPort(Protocol):
    """Read-only tool-using judge that verifies AcceptanceCriteria with evidence."""

    async def evaluate_criteria(
        self,
        *,
        user_request: str,
        criteria: tuple[CriterionSpec, ...],
        artifact_paths: tuple[str, ...],
        source_paths: tuple[str, ...],
        result_summary: str,
        timeout_s: int = 60,
        execution_scope: ExecutionScope | None = None,
    ) -> tuple[tuple[CriterionVerdict, ...], int | None, int]: ...
