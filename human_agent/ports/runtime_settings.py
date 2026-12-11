"""Desktop settings and credential storage boundaries."""

from __future__ import annotations

from typing import Any, Protocol

from human_agent.contracts import DesktopRuntimeConfig, ModelProfileCredentials

class CredentialStoreError(RuntimeError):
    """The platform credential store is unavailable or rejected an operation."""


class CredentialStore(Protocol):
    def get(self, name: str) -> str | None: ...

    def set(self, name: str, value: str | None) -> None: ...


class RuntimeSettingsPort(Protocol):
    def read_public(self) -> dict[str, Any]: ...

    def save(self, changes: dict[str, Any]) -> dict[str, Any]: ...

    def active(self) -> tuple[DesktopRuntimeConfig, str | None, str | None]: ...


class SystemSettingsPort(Protocol):
    def read_public(self) -> dict[str, Any]: ...

    def save(self, changes: dict[str, Any]) -> dict[str, Any]: ...

    def resolve_model_profile(self, profile_id: str) -> ModelProfileCredentials: ...

    async def test_connection(self, payload: dict[str, Any]) -> dict[str, Any]: ...
