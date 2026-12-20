"""Independent read-only review of a confirmed goal step."""

from typing import Protocol

from human_agent.contracts import OrganResult, VerifiedFile


class AcceptancePort(Protocol):
    enhanced: bool

    def evidence_text(self, spec: dict, file: VerifiedFile, staged: str | None = None) -> tuple[str,dict[str,str]] | None: ...

    def render(self, text: str) -> dict | None: ...

    def digest(self, path: str) -> str: ...

    def matches(self, path: str, digest: str) -> bool: ...

    def freeze(self, instruction: str, artifact: str, contains: str, acceptance: str) -> dict: ...

    def verify(self, spec: dict, file: VerifiedFile | None, result: OrganResult | None = None) -> list[dict]: ...

    def verify_text(self, spec: dict, text: str) -> list[dict]: ...

    def repair(self, spec: dict, file: VerifiedFile, checks: list[dict], *,
               staged_text: str | None = None) -> str | None: ...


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
