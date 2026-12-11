"""LangChain progressive-disclosure meta-tools for MCP tool discovery and governed invocation."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from typing import Any

from langchain_core.tools import ToolException, tool

from human_agent.contracts import MCPToolDescriptor
from human_agent.ports import MCPRegistryPort

_NO_MATCHES = "未匹配到可用的外部 MCP 工具。请调整关键词，或检查 MCP 服务是否已启用且连接正常。"


def _schema_summary(schema: dict[str, Any]) -> str:
    props = schema.get("properties")
    if not isinstance(props, dict) or not props:
        return "无参数"
    required = set(schema.get("required") or ())
    fields = [f"{name}{'*' if name in required else ''}" for name in list(props)[:8]]
    return "参数(" + ", ".join(fields) + ")"


def mcp_target_allowed(
    server_id: str,
    tool_name: str,
    *,
    allowed_servers: Collection[str] | None = None,
    allowed_tools: Mapping[str, Collection[str]] | None = None,
) -> bool:
    """Check the configured IDs without reading or contacting the registry."""
    server_id = server_id.strip()
    tool_name = tool_name.strip()
    if not server_id or not tool_name:
        return False
    if allowed_servers is not None and server_id not in allowed_servers:
        return False
    names = allowed_tools.get(server_id) if allowed_tools is not None else None
    return names is None or tool_name in names


def mcp_tool_is_read_only(descriptor: MCPToolDescriptor | None) -> bool:
    return descriptor is not None and descriptor.read_only and not descriptor.destructive


def build_mcp_tools(
    registry: MCPRegistryPort,
    *,
    allowed_servers: Collection[str] | None = None,
    allowed_tools: Mapping[str, Collection[str]] | None = None,
    read_only_only: bool = False,
) -> list[Any]:
    servers = None if allowed_servers is None else frozenset(allowed_servers)
    names_by_server = {sid: frozenset(names) for sid, names in (allowed_tools or {}).items()}

    def server_has_allowed_tools(server_id: str) -> bool:
        if not server_id or (servers is not None and server_id not in servers):
            return False
        return server_id not in names_by_server or bool(names_by_server[server_id])

    def tool_in_scope(descriptor: MCPToolDescriptor) -> bool:
        return mcp_target_allowed(
            descriptor.server_id, descriptor.name, allowed_servers=servers, allowed_tools=names_by_server,
        ) and (not read_only_only or mcp_tool_is_read_only(descriptor))

    @tool
    async def mcp_search_tools(query: str = "", server_id: str | None = None) -> str:
        """按关键词检索已配置的外部 MCP 工具，返回 server_id、工具名、只读标记与参数摘要。"""
        if server_id is not None:
            server_id = server_id.strip()
            if not server_has_allowed_tools(server_id):
                raise ToolException("该专员未授权访问指定 MCP 服务的工具。")
        candidates = [
            cfg.server_id for cfg in registry.list_configs()
            if cfg.enabled and (server_id is None or cfg.server_id == server_id)
            and server_has_allowed_tools(cfg.server_id)
        ]
        if not candidates:
            return _NO_MATCHES
        statuses = {st.server_id: st for st in registry.list_statuses(server_ids=candidates)}
        for candidate in candidates:
            st = statuses.get(candidate)
            if st is None or (st.tool_count == 0 and st.last_error is None):
                try:
                    await registry.refresh_server(candidate)
                except KeyError:
                    # Configuration can be deleted while an earlier server is being discovered.
                    continue

        matches = registry.search_tools(query, server_ids=candidates, tool_filter=tool_in_scope, limit=10)
        if not matches:
            return _NO_MATCHES
        lines = []
        for item in matches:
            mode = "只读" if mcp_tool_is_read_only(item) else "需审批写/外联"
            desc = item.description or "无描述"
            lines.append(
                f"- {item.server_id}.{item.name} [{mode}] | {_schema_summary(item.input_schema)} | {desc}"
            )
        return "\n".join(lines)[:3500]

    @tool
    async def mcp_call_tool(server_id: str, tool_name: str, arguments_json: str = "{}") -> str:
        """调用通过 mcp_search_tools 查到的外部 MCP 工具。arguments_json 须为合法 JSON 对象字符串。"""
        server_id = server_id.strip()
        tool_name = tool_name.strip()
        if not mcp_target_allowed(server_id, tool_name, allowed_servers=servers, allowed_tools=names_by_server):
            raise ToolException("该专员未授权访问指定 MCP 工具。")
        descriptor = registry.get_tool(server_id, tool_name)
        if descriptor is None:
            raise ToolException("未找到已发现的 MCP 工具。请先调用 mcp_search_tools 检索。")
        if read_only_only and not mcp_tool_is_read_only(descriptor):
            raise ToolException("该专员仅可调用只读 MCP 工具。")
        try:
            parsed = json.loads(arguments_json) if arguments_json.strip() else {}
        except ValueError as exc:
            raise ToolException(f"arguments_json 不是合法 JSON：{exc}") from exc
        if not isinstance(parsed, dict):
            raise ToolException("arguments_json 必须解析为 JSON 对象。")
        ok, output = await registry.call_tool(server_id, tool_name, parsed)
        if not ok:
            raise ToolException(output)
        return output

    mcp_search_tools.handle_tool_error = True
    mcp_call_tool.handle_tool_error = True
    return [mcp_search_tools, mcp_call_tool]
