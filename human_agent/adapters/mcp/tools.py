"""LangChain progressive-disclosure meta-tools for MCP tool discovery and governed invocation."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.tools import ToolException, tool

from human_agent.ports import MCPRegistryPort


def _schema_summary(schema: dict[str, Any]) -> str:
    props = schema.get("properties")
    if not isinstance(props, dict) or not props:
        return "无参数"
    required = set(schema.get("required") or ())
    fields = [f"{name}{'*' if name in required else ''}" for name in list(props)[:8]]
    return "参数(" + ", ".join(fields) + ")"


def build_mcp_tools(registry: MCPRegistryPort) -> list[Any]:
    @tool
    async def mcp_search_tools(query: str = "", server_id: str | None = None) -> str:
        """按关键词检索已配置的外部 MCP 工具，返回 server_id、工具名、只读标记与参数摘要。"""
        statuses = {st.server_id: st for st in registry.list_statuses()}
        for cfg in registry.list_configs():
            if not cfg.enabled:
                continue
            if server_id is not None and cfg.server_id != server_id:
                continue
            st = statuses.get(cfg.server_id)
            if st is None or (not st.connected and st.tool_count == 0 and st.last_error is None):
                await registry.refresh_server(cfg.server_id)

        matches = registry.search_tools(query, server_id=server_id, limit=10)
        if not matches:
            return "未匹配到可用的外部 MCP 工具。请调整关键词，或检查 MCP 服务连接状态。"
        lines = []
        for item in matches:
            mode = "只读" if item.read_only else "需审批写/外联"
            desc = item.description or "无描述"
            lines.append(
                f"- {item.server_id}.{item.name} [{mode}] | {_schema_summary(item.input_schema)} | {desc}"
            )
        return "\n".join(lines)[:3500]

    @tool
    async def mcp_call_tool(server_id: str, tool_name: str, arguments_json: str = "{}") -> str:
        """调用通过 mcp_search_tools 查到的外部 MCP 工具。arguments_json 须为合法 JSON 对象字符串。"""
        try:
            parsed = json.loads(arguments_json) if arguments_json.strip() else {}
        except ValueError as exc:
            raise ToolException(f"arguments_json 不是合法 JSON：{exc}") from exc
        if not isinstance(parsed, dict):
            raise ToolException("arguments_json 必须解析为 JSON 对象。")
        ok, output = await registry.call_tool(server_id.strip(), tool_name.strip(), parsed)
        if not ok:
            raise ToolException(output)
        return output

    mcp_search_tools.handle_tool_error = True
    mcp_call_tool.handle_tool_error = True
    return [mcp_search_tools, mcp_call_tool]
