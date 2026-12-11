"""Abstract port contracts for MCP configuration store and client registry."""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any, Protocol

from human_agent.contracts import MCPServerConfig, MCPServerStatus, MCPToolDescriptor


class MCPConfigStore(Protocol):
    def list_servers(self) -> list[MCPServerConfig]: ...

    def get_server(self, server_id: str) -> MCPServerConfig | None: ...

    def upsert_server(self, config: MCPServerConfig) -> MCPServerConfig: ...

    def delete_server(self, server_id: str) -> bool: ...

    async def aclose(self) -> None: ...


class MCPRegistryPort(Protocol):
    def list_configs(self) -> list[MCPServerConfig]: ...

    def list_statuses(self, *, server_ids: Collection[str] | None = None) -> list[MCPServerStatus]: ...

    def get_tool(self, server_id: str, tool_name: str) -> MCPToolDescriptor | None: ...

    def search_tools(
        self,
        query: str = "",
        *,
        server_id: str | None = None,
        server_ids: Collection[str] | None = None,
        tool_filter: Callable[[MCPToolDescriptor], bool] | None = None,
        limit: int = 8,
    ) -> list[MCPToolDescriptor]: ...

    async def call_tool(
        self, server_id: str, tool_name: str, arguments: dict[str, Any],
    ) -> tuple[bool, str]: ...

    async def refresh_server(self, server_id: str) -> MCPServerStatus: ...

    def upsert_server(self, config: MCPServerConfig) -> MCPServerConfig: ...

    def delete_server(self, server_id: str) -> bool: ...

    async def aclose(self) -> None: ...
