"""MCP client adapter: JSON config persistence, stdio/HTTP transport, and progressive tools."""

from .client import MCPClientManager
from .store import JSONMCPConfigStore
from .tools import build_mcp_tools, mcp_target_allowed, mcp_tool_is_read_only

__all__ = [
    "JSONMCPConfigStore", "MCPClientManager", "build_mcp_tools", "mcp_target_allowed", "mcp_tool_is_read_only",
]
