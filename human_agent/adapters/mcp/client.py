"""Official MCP SDK client manager with persistent session pooling and progressive tool caching."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, get_default_environment, stdio_client
from mcp.client.streamable_http import streamable_http_client

from human_agent.contracts import MCPServerConfig, MCPServerStatus, MCPToolDescriptor
from human_agent.ports import MCPConfigStore

logger = logging.getLogger(__name__)
_MAX_OUTPUT_CHARS = 6000


def _extract_result_text(result: Any) -> str:
    chunks: list[str] = []
    for item in getattr(result, "content", ()) or ():
        text = getattr(item, "text", None)
        if isinstance(text, str) and text.strip():
            chunks.append(text.strip())
        elif hasattr(item, "model_dump"):
            chunks.append(json.dumps(item.model_dump(exclude_none=True), ensure_ascii=False))
        else:
            chunks.append(str(item))
    structured = getattr(result, "structuredContent", None)
    if not chunks and structured is not None:
        chunks.append(json.dumps(structured, ensure_ascii=False))
    return "\n".join(chunks)[:_MAX_OUTPUT_CHARS]


def _config_fingerprint(config: MCPServerConfig) -> str:
    payload = {
        "transport": config.transport,
        "command": config.command,
        "args": list(config.args),
        "env": dict(sorted(config.env.items())),
        "url": config.url,
        "headers": dict(sorted(config.headers.items())),
        "timeout_sec": float(config.timeout_sec),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _discovery_key(config: MCPServerConfig) -> tuple[bool, str, frozenset[str]]:
    return config.enabled, _config_fingerprint(config), frozenset(config.read_only_tools)


@dataclass
class _SessionHolder:
    """Task-affine owner for a live MCP ClientSession (keeps anyio cancel scopes balanced)."""

    fingerprint: str
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    session: ClientSession | None = None
    error: BaseException | None = None
    task: asyncio.Task[None] | None = None


class MCPClientManager:
    def __init__(self, store: MCPConfigStore) -> None:
        self._store = store
        self._tool_cache: dict[str, list[MCPToolDescriptor]] = {}
        self._status_cache: dict[str, MCPServerStatus] = {}
        self._holders: dict[str, _SessionHolder] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    @asynccontextmanager
    async def _open_session(self, config: MCPServerConfig) -> AsyncIterator[ClientSession]:
        read_timeout = timedelta(seconds=config.timeout_sec)
        if config.transport == "stdio":
            env = {**get_default_environment(), **config.env} if config.env else None
            params = StdioServerParameters(command=config.command, args=list(config.args), env=env)
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write, read_timeout_seconds=read_timeout) as session:
                    await session.initialize()
                    yield session
            return

        async with httpx.AsyncClient(
            headers=config.headers or None,
            timeout=config.timeout_sec,
            trust_env=False,
        ) as http_client:
            async with streamable_http_client(config.url, http_client=http_client) as (read, write, _):
                async with ClientSession(read, write, read_timeout_seconds=read_timeout) as session:
                    await session.initialize()
                    yield session

    async def _run_holder(self, config: MCPServerConfig, holder: _SessionHolder) -> None:
        try:
            async with self._open_session(config) as session:
                holder.session = session
                holder.ready.set()
                await holder.stop.wait()
        except BaseException as exc:
            holder.error = exc
        finally:
            holder.session = None
            holder.ready.set()

    async def _close_locked(self, server_id: str) -> None:
        holder = self._holders.pop(server_id, None)
        if holder is None:
            return
        holder.stop.set()
        if holder.task is not None:
            with suppress(Exception, asyncio.CancelledError):
                await asyncio.wait_for(holder.task, timeout=5.0)

    async def _acquire_session(self, config: MCPServerConfig) -> tuple[ClientSession, bool]:
        fp = _config_fingerprint(config)
        existing = self._holders.get(config.server_id)
        if (
            existing is not None
            and existing.fingerprint == fp
            and existing.task is not None
            and not existing.task.done()
            and existing.session is not None
        ):
            return existing.session, True

        await self._close_locked(config.server_id)
        holder = _SessionHolder(fingerprint=fp)
        holder.task = asyncio.create_task(
            self._run_holder(config, holder),
            name=f"mcp-session-{config.server_id}",
        )
        self._holders[config.server_id] = holder
        await holder.ready.wait()
        if holder.session is None:
            err = holder.error or RuntimeError(f"无法建立 MCP 会话：{config.server_id}")
            await self._close_locked(config.server_id)
            raise err
        return holder.session, False

    async def close_server(self, server_id: str) -> None:
        lock = self._locks.setdefault(server_id, asyncio.Lock())
        async with lock:
            await self._close_locked(server_id)

    async def aclose(self) -> None:
        for server_id in list(self._holders):
            await self.close_server(server_id)

    def _schedule_close(self, server_id: str) -> None:
        holder = self._holders.get(server_id)
        if holder is None:
            return
        holder.stop.set()
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.close_server(server_id))
        except RuntimeError:
            self._holders.pop(server_id, None)

    def list_configs(self) -> list[MCPServerConfig]:
        return self._store.list_servers()

    def list_statuses(self, *, server_ids: Collection[str] | None = None) -> list[MCPServerStatus]:
        statuses: list[MCPServerStatus] = []
        for config in self._store.list_servers():
            if server_ids is not None and config.server_id not in server_ids:
                continue
            cached = self._status_cache.get(config.server_id)
            if cached is not None and cached.enabled == config.enabled and cached.display_name == config.display_name:
                statuses.append(cached)
            else:
                tools = list(self._tool_cache.get(config.server_id, ()))
                statuses.append(MCPServerStatus(
                    server_id=config.server_id,
                    display_name=config.display_name,
                    transport=config.transport,
                    enabled=config.enabled,
                    connected=config.server_id in self._holders,
                    tool_count=len(tools),
                    tools=tools,
                    last_error=cached.last_error if cached else None,
                ))
        return statuses

    def upsert_server(self, config: MCPServerConfig) -> MCPServerConfig:
        previous = self._store.get_server(config.server_id)
        saved = self._store.upsert_server(config)
        self._status_cache.pop(saved.server_id, None)
        if previous is None or _discovery_key(previous) != _discovery_key(saved):
            self._tool_cache.pop(saved.server_id, None)
        if not saved.enabled:
            self._schedule_close(saved.server_id)
        return saved

    def delete_server(self, server_id: str) -> bool:
        deleted = self._store.delete_server(server_id)
        self._tool_cache.pop(server_id, None)
        self._status_cache.pop(server_id, None)
        if deleted:
            self._schedule_close(server_id)
        return deleted

    def get_tool(self, server_id: str, tool_name: str) -> MCPToolDescriptor | None:
        config = self._store.get_server(server_id)
        if config is None or not config.enabled:
            return None
        for tool in self._tool_cache.get(server_id, ()):
            if tool.name == tool_name:
                return tool
        return None

    def search_tools(
        self,
        query: str = "",
        *,
        server_id: str | None = None,
        server_ids: Collection[str] | None = None,
        tool_filter: Callable[[MCPToolDescriptor], bool] | None = None,
        limit: int = 8,
    ) -> list[MCPToolDescriptor]:
        enabled_ids = {cfg.server_id for cfg in self._store.list_servers() if cfg.enabled}
        terms = [tok for tok in query.casefold().split() if tok]
        scored: list[tuple[int, MCPToolDescriptor]] = []
        for sid, tools in self._tool_cache.items():
            if sid not in enabled_ids:
                continue
            if server_id is not None and sid != server_id:
                continue
            if server_ids is not None and sid not in server_ids:
                continue
            for tool in tools:
                if tool_filter is not None and not tool_filter(tool):
                    continue
                hay = f"{sid} {tool.name} {tool.description}".casefold()
                if not terms:
                    scored.append((1, tool))
                    continue
                hits = sum(2 if term in tool.name.casefold() else 1 for term in terms if term in hay)
                if hits > 0:
                    scored.append((hits, tool))
        scored.sort(key=lambda item: (-item[0], item[1].server_id, item[1].name))
        return [item[1] for item in scored[:max(1, min(limit, 24))]]

    def _save_discovery(self, config: MCPServerConfig, status: MCPServerStatus) -> None:
        current = self._store.get_server(config.server_id)
        if current is None or _discovery_key(current) != _discovery_key(config):
            return
        self._tool_cache[config.server_id] = list(status.tools)
        self._status_cache[config.server_id] = status

    async def refresh_server(self, server_id: str) -> MCPServerStatus:
        config = self._store.get_server(server_id)
        if config is None:
            raise KeyError(server_id)
        if not config.enabled:
            await self.close_server(server_id)
            status = MCPServerStatus(
                server_id=config.server_id,
                display_name=config.display_name,
                transport=config.transport,
                enabled=False,
                connected=False,
                tool_count=0,
                tools=[],
                last_error=None,
            )
            self._save_discovery(config, status)
            return status

        async def _discover() -> list[MCPToolDescriptor]:
            lock = self._locks.setdefault(server_id, asyncio.Lock())
            async with lock:
                session, reused = await self._acquire_session(config)
                try:
                    listed = await session.list_tools()
                except Exception:
                    if not reused:
                        await self._close_locked(server_id)
                        raise
                    await self._close_locked(server_id)
                    session, _ = await self._acquire_session(config)
                    listed = await session.list_tools()

            descriptors: list[MCPToolDescriptor] = []
            ro_set = set(config.read_only_tools)
            for item in listed.tools:
                ann = getattr(item, "annotations", None)
                destructive = bool(getattr(ann, "destructiveHint", False))
                ro_hint = bool(getattr(ann, "readOnlyHint", False))
                read_only = (not destructive) and (item.name in ro_set or ro_hint)
                descriptors.append(MCPToolDescriptor(
                    server_id=config.server_id,
                    name=item.name,
                    description=(item.description or "").strip()[:300],
                    input_schema=dict(item.inputSchema or {}),
                    read_only=read_only,
                    destructive=destructive,
                ))
            return descriptors

        try:
            tools = await asyncio.wait_for(_discover(), timeout=config.timeout_sec)
            status = MCPServerStatus(
                server_id=config.server_id,
                display_name=config.display_name,
                transport=config.transport,
                enabled=True,
                connected=True,
                tool_count=len(tools),
                tools=tools,
                last_error=None,
            )
        except Exception as exc:
            logger.warning("Failed to refresh MCP server %s: %s", server_id, exc)
            await self.close_server(server_id)
            existing = list(self._tool_cache.get(server_id, ()))
            status = MCPServerStatus(
                server_id=config.server_id,
                display_name=config.display_name,
                transport=config.transport,
                enabled=True,
                connected=False,
                tool_count=len(existing),
                tools=existing,
                last_error=f"连接 MCP 服务失败：{exc}",
            )
        self._save_discovery(config, status)
        return status

    async def call_tool(
        self, server_id: str, tool_name: str, arguments: dict[str, Any],
    ) -> tuple[bool, str]:
        config = self._store.get_server(server_id)
        if config is None:
            return False, f"未找到 MCP 服务：{server_id}"
        if not config.enabled:
            return False, f"MCP 服务「{config.display_name}」已停用。"

        async def _invoke() -> tuple[bool, str]:
            lock = self._locks.setdefault(server_id, asyncio.Lock())
            async with lock:
                session, reused = await self._acquire_session(config)
                try:
                    result = await session.call_tool(tool_name, arguments=arguments)
                except Exception:
                    if not reused:
                        await self._close_locked(server_id)
                        raise
                    await self._close_locked(server_id)
                    session, _ = await self._acquire_session(config)
                    result = await session.call_tool(tool_name, arguments=arguments)
            text = _extract_result_text(result)
            if getattr(result, "isError", False):
                return False, text or f"外部工具 {server_id}.{tool_name} 返回错误。"
            return True, text or "外部工具执行成功（无文本输出）。"

        try:
            return await asyncio.wait_for(_invoke(), timeout=config.timeout_sec)
        except TimeoutError:
            await self.close_server(server_id)
            return False, f"调用 MCP 工具 {server_id}.{tool_name} 超时（>{config.timeout_sec:.0f}s）。"
        except Exception as exc:
            logger.warning("MCP tool call %s.%s failed: %s", server_id, tool_name, exc)
            return False, f"调用 MCP 工具 {server_id}.{tool_name} 失败：{exc}"
