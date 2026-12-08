"""Minimal ACP JSON-RPC session transport. The caller owns process isolation and lifetime."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any


class ACPStdioClient:
    def __init__(
        self, stdout: asyncio.StreamReader, stdin: asyncio.StreamWriter, *,
        on_update: Callable[[dict[str, Any]], None] | None = None, timeout: float = 60,
    ) -> None:
        self._stdout = stdout
        self._stdin = stdin
        self._on_update = on_update
        self._timeout = timeout
        self._next_id = 0
        self._lock = asyncio.Lock()

    async def _send(self, message: dict[str, Any]) -> None:
        self._stdin.write(json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode("utf-8") + b"\n")
        await self._stdin.drain()

    async def _call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        async with self._lock, asyncio.timeout(self._timeout):
            self._next_id += 1
            request_id = self._next_id
            await self._send({"id": request_id, "method": method, "params": params})
            while line := await self._stdout.readline():
                payload = json.loads(line)
                if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
                    raise ValueError("ACP 返回了无效的 JSON-RPC 消息。")
                if "method" in payload and "id" in payload:
                    # No workspace files, terminals, or permission grants are exposed by this scaffold.
                    await self._send({"id": payload["id"], "error": {"code": -32601, "message": "Method not supported"}})
                elif payload.get("method") == "session/update" and self._on_update:
                    if isinstance(payload.get("params"), dict):
                        self._on_update(payload["params"])
                elif "method" not in payload:
                    if payload.get("id") != request_id:
                        raise ValueError("ACP 响应与当前工单不匹配。")
                    result = payload.get("result")
                    if not isinstance(result, dict):
                        raise ValueError(f"ACP 工单失败（{method}）。")
                    return result
        raise ValueError("ACP 扩展在工单结束前关闭了连接。")

    async def initialize(self) -> None:
        result = await self._call("initialize", {
            "protocolVersion": 1, "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False},
                                                          "terminal": False},
        })
        if result.get("protocolVersion") != 1:
            raise ValueError("ACP 扩展不支持当前协议版本。")

    async def create_session(self, worktree_path: str) -> str:
        result = await self._call("session/new", {"cwd": worktree_path, "mcpServers": []})
        session = result.get("sessionId")
        if not isinstance(session, str) or not session:
            raise ValueError("ACP 扩展未返回会话标识。")
        return session

    async def prompt(self, session_id: str, text: str) -> dict[str, Any]:
        return await self._call("session/prompt", {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]})
