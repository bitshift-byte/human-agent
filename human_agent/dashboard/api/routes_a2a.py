"""A2A protocol endpoints (/.well-known/agent-card.json, /a2a) and peer management APIs."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote

from human_agent.adapters.a2a import is_allowed_lan_target, local_ipv4_interfaces

from .http_transport import MAX_REQUEST_BYTES, send_json

if TYPE_CHECKING:
    from .server import DashboardServer

logger = logging.getLogger(__name__)

_A2A_CARD_PATHS = frozenset({"/.well-known/agent-card.json", "/.well-known/agent.json"})
_A2A_PAIR_PATHS = frozenset({"/a2a/pair/request", "/a2a/pair/poll", "/a2a/pair/claim", "/a2a/pair/cancel"})


def is_a2a_protocol_path(path: str) -> bool:
    return path in _A2A_CARD_PATHS or path in _A2A_PAIR_PATHS or path == "/a2a" or path.startswith("/a2a/tasks/")


def _infer_base_url(server: DashboardServer, headers: dict[str, str]) -> str:
    host = headers.get("host", "").strip()
    proto = headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if proto not in {"http", "https"}:
        proto = "http"
    if host and not any(ch.isspace() for ch in host):
        return f"{proto}://{host}"
    return f"http://{server._host}:{server.bound_port}"


async def _send_unauthorized(writer: asyncio.StreamWriter) -> None:
    raw = json.dumps({"error": "A2A 鉴权失败，请提供有效的 Bearer Token 或 X-API-Key。"}, ensure_ascii=False).encode("utf-8")
    header = (
        "HTTP/1.1 401 Unauthorized\r\n"
        "Content-Type: application/json; charset=utf-8\r\n"
        "WWW-Authenticate: Bearer\r\n"
        f"Content-Length: {len(raw)}\r\n"
        "Cache-Control: no-store\r\n"
        "Connection: close\r\n\r\n"
    ).encode("utf-8")
    writer.write(header + raw)
    await writer.drain()
    writer.close()


async def _send_sse_stream(writer: asyncio.StreamWriter, stream: Any) -> None:
    header = (
        "HTTP/1.1 200 OK\r\n"
        "Content-Type: text/event-stream; charset=utf-8\r\n"
        "Cache-Control: no-cache\r\n"
        "X-Accel-Buffering: no\r\n"
        "Connection: close\r\n\r\n"
    ).encode("utf-8")
    writer.write(header)
    await writer.drain()
    try:
        async for event in stream:
            chunk = f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode("utf-8")
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError):
        logger.debug("A2A SSE client disconnected")
    finally:
        writer.close()


async def handle_a2a_protocol_routes(
    server: DashboardServer,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    method: str,
    path: str,
    headers: dict[str, str],
) -> bool:
    """Serve standard A2A AgentCard, JSON-RPC 2.0, SSE streaming, and task lookup."""
    if not is_a2a_protocol_path(path):
        return False

    peers = server._peer_collaboration
    if peers is None or not peers.is_a2a_server_enabled():
        await send_json(writer, 404, {"error": "A2A 服务端未启用"})
        return True

    if method == "GET" and path in _A2A_CARD_PATHS:
        card = peers.build_agent_card(_infer_base_url(server, headers))
        if card is None:
            await send_json(writer, 404, {"error": "A2A 服务端未启用"})
        else:
            await send_json(writer, 200, card)
        return True

    if method == "POST" and path in _A2A_PAIR_PATHS:
        peername = writer.get_extra_info("peername") if hasattr(writer, "get_extra_info") else None
        if isinstance(peername, tuple) and peername and isinstance(peername[0], str):
            remote_ip = peername[0].removeprefix("::ffff:")
            if remote_ip not in {"::1"} and not is_allowed_lan_target(remote_ip, local_ipv4_interfaces()):
                await send_json(writer, 403, {"error": "配对码模式仅限局域网或本机同子网使用"})
                return True
        try:
            content_length = int(headers.get("content-length", "0"))
        except ValueError:
            await send_json(writer, 400, {"error": "Invalid Content-Length"})
            return True
        if not 0 <= content_length <= 32_768:
            await send_json(writer, 413, {"error": "配对请求体过大"})
            return True
        body_bytes = await reader.readexactly(content_length) if content_length > 0 else b""
        try:
            payload = json.loads(body_bytes or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("JSON object required")
        except (ValueError, UnicodeError):
            await send_json(writer, 400, {"error": "无效的 JSON 请求"})
            return True
        try:
            if path == "/a2a/pair/request":
                await send_json(writer, 200, peers.handle_inbound_pair_request(payload))
            elif path == "/a2a/pair/poll":
                polled = peers.handle_inbound_pair_poll(payload)
                if polled is None:
                    await send_json(writer, 404, {"error": "配对会话不存在或已过期"})
                else:
                    await send_json(writer, 200, polled)
            elif path == "/a2a/pair/claim":
                claimed = await peers.handle_inbound_pair_claim(payload)
                if claimed is None:
                    await send_json(writer, 409, {"error": "配对尚未批准或已领取"})
                else:
                    await send_json(writer, 200, claimed)
            elif path == "/a2a/pair/cancel":
                await send_json(writer, 200, {"ok": peers.handle_inbound_pair_cancel(payload)})
        except ValueError as exc:
            await send_json(writer, 400, {"error": str(exc)})
        return True

    if not peers.verify_inbound_auth(headers):
        await _send_unauthorized(writer)
        return True

    if method == "GET" and path.startswith("/a2a/tasks/"):
        task_id = unquote(path.removeprefix("/a2a/tasks/")).strip()
        task = peers.get_a2a_task(task_id)
        if task is None:
            await send_json(writer, 404, {"error": "未找到指定的 A2A 任务"})
        else:
            await send_json(writer, 200, task)
        return True

    if method == "POST" and path == "/a2a":
        try:
            content_length = int(headers.get("content-length", "0"))
        except ValueError:
            await send_json(writer, 400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Invalid Content-Length"}})
            return True
        if not 0 <= content_length <= MAX_REQUEST_BYTES:
            await send_json(writer, 413, {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Request too large"}})
            return True
        body_bytes = await reader.readexactly(content_length) if content_length > 0 else b""
        try:
            payload = json.loads(body_bytes or b"{}")
        except (ValueError, UnicodeError):
            await send_json(writer, 200, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return True
        outcome = await peers.handle_a2a_rpc(payload, headers=headers)
        if inspect.isasyncgen(outcome) or hasattr(outcome, "__aiter__"):
            await _send_sse_stream(writer, outcome)
        else:
            await send_json(writer, 200, outcome)
        return True

    await send_json(writer, 405, {"error": "Method not allowed"})
    return True


async def handle_peer_admin_routes(
    server: DashboardServer,
    writer: asyncio.StreamWriter,
    method: str,
    path: str,
    query: dict[str, list[str]],
    data: dict[str, Any],
) -> bool:
    """Serve Dashboard UI APIs for inspecting peer status/reputation and managing A2A federation."""
    if path != "/api/peers" and not path.startswith("/api/peers/"):
        return False

    if method == "GET" and path == "/api/peers":
        await send_json(writer, 200, server._brain.get_status_snapshot()["peer_space"])
        return True

    peers = server._peer_collaboration
    if peers is None:
        await send_json(writer, 503, {"error": "同伴协作服务未就绪"})
        return True

    try:
        if method == "POST" and path == "/api/peers/archive":
            await peers.archive()
            await send_json(writer, 200, {"ok": True, "peer_space": server._brain.get_status_snapshot()["peer_space"]})
            return True

        if method == "GET" and path == "/api/peers/a2a/agents":
            await send_json(writer, 200, {"agents": peers.list_a2a_agents()})
            return True

        if method == "POST" and path == "/api/peers/a2a/agents":
            agent = await peers.upsert_a2a_agent(data)
            await send_json(writer, 200, {
                "agent": agent,
                "peer_space": server._brain.get_status_snapshot()["peer_space"],
            })
            return True

        if path.startswith("/api/peers/a2a/agents/"):
            tail = path.removeprefix("/api/peers/a2a/agents/")
            if method == "POST" and tail.endswith("/discover"):
                agent_id = unquote(tail.removesuffix("/discover")).strip()
                agent = await peers.refresh_a2a_agent(agent_id)
                await send_json(writer, 200, {
                    "agent": agent,
                    "peer_space": server._brain.get_status_snapshot()["peer_space"],
                })
                return True
            if method == "PATCH" and "/" not in tail:
                agent_id = unquote(tail).strip()
                agent = peers.rename_a2a_agent(agent_id, str(data.get("display_name") or ""))
                await send_json(writer, 200, {
                    "agent": agent,
                    "peer_space": server._brain.get_status_snapshot()["peer_space"],
                })
                return True
            if method == "DELETE" and "/" not in tail:
                agent_id = unquote(tail).strip()
                deleted = peers.delete_a2a_agent(agent_id)
                if not deleted:
                    await send_json(writer, 404, {"error": "未找到指定的外部 A2A 同伴"})
                else:
                    await send_json(writer, 200, {
                        "ok": True,
                        "peer_space": server._brain.get_status_snapshot()["peer_space"],
                    })
                return True

        if path == "/api/peers/a2a/pair/start" and method == "POST":
            session = await peers.initiate_a2a_pairing(
                str(data.get("agent_id") or "").strip(),
                url=str(data.get("url") or "").strip(),
            )
            await send_json(writer, 200, {
                "pairing": session,
                "peer_space": server._brain.get_status_snapshot()["peer_space"],
            })
            return True

        if path.startswith("/api/peers/a2a/pair/outgoing/") and method == "POST":
            tail = path.removeprefix("/api/peers/a2a/pair/outgoing/")
            if tail.endswith("/confirm"):
                pair_id = unquote(tail.removesuffix("/confirm")).strip()
                session = await peers.confirm_outbound_pairing(pair_id)
                await send_json(writer, 200, {
                    "pairing": session,
                    "peer_space": server._brain.get_status_snapshot()["peer_space"],
                })
                return True
            if tail.endswith("/cancel"):
                pair_id = unquote(tail.removesuffix("/cancel")).strip()
                await peers.cancel_outbound_pairing(pair_id)
                await send_json(writer, 200, {
                    "ok": True,
                    "peer_space": server._brain.get_status_snapshot()["peer_space"],
                })
                return True

        if path.startswith("/api/peers/a2a/pair/incoming/") and method == "POST":
            tail = path.removeprefix("/api/peers/a2a/pair/incoming/")
            if tail.endswith("/approve"):
                pair_id = unquote(tail.removesuffix("/approve")).strip()
                session = peers.approve_inbound_pairing(pair_id)
                await send_json(writer, 200, {
                    "pairing": session,
                    "peer_space": server._brain.get_status_snapshot()["peer_space"],
                })
                return True
            if tail.endswith("/reject"):
                pair_id = unquote(tail.removesuffix("/reject")).strip()
                session = peers.reject_inbound_pairing(pair_id)
                await send_json(writer, 200, {
                    "pairing": session,
                    "peer_space": server._brain.get_status_snapshot()["peer_space"],
                })
                return True

        if path == "/api/peers/share/files":
            if method == "GET":
                await send_json(writer, 200, peers.list_shared_files())
                return True
            if method == "POST":
                saved = peers.upload_shared_file(
                    str(data.get("name") or ""),
                    str(data.get("content_base64") or ""),
                )
                await send_json(writer, 201, {
                    "file": saved,
                    "peer_space": server._brain.get_status_snapshot()["peer_space"],
                })
                return True

        if path.startswith("/api/peers/share/files/") and method == "DELETE":
            filename = unquote(path.removeprefix("/api/peers/share/files/")).strip()
            deleted = peers.delete_shared_file(filename)
            if not deleted:
                await send_json(writer, 404, {"error": "共享文件不存在"})
            else:
                await send_json(writer, 200, {
                    "ok": True,
                    "peer_space": server._brain.get_status_snapshot()["peer_space"],
                })
            return True

        if path.startswith("/api/peers/a2a/consultations/") and method == "POST":
            tail = path.removeprefix("/api/peers/a2a/consultations/")
            if tail.endswith("/approve"):
                task_id = unquote(tail.removesuffix("/approve")).strip()
                item = peers.resolve_inbound_consultation(task_id, approved=True)
                await send_json(writer, 200, {
                    "consultation": item,
                    "peer_space": server._brain.get_status_snapshot()["peer_space"],
                })
                return True
            if tail.endswith("/reject"):
                task_id = unquote(tail.removesuffix("/reject")).strip()
                item = peers.resolve_inbound_consultation(task_id, approved=False)
                await send_json(writer, 200, {
                    "consultation": item,
                    "peer_space": server._brain.get_status_snapshot()["peer_space"],
                })
                return True

        if path == "/api/peers/a2a/server":
            if method == "GET":
                reveal = query.get("reveal_token", ["0"])[0] == "1"
                await send_json(writer, 200, {"server": peers.get_a2a_server_config(include_token=reveal)})
                return True
            if method in {"PATCH", "POST"}:
                updated = peers.update_a2a_server_config(data)
                if hasattr(peers, "sync_a2a_advertisement"):
                    await peers.sync_a2a_advertisement()
                await send_json(writer, 200, {
                    "server": updated,
                    "peer_space": server._brain.get_status_snapshot()["peer_space"],
                })
                return True
    except KeyError as exc:
        await send_json(writer, 404, {"error": str(exc.args[0] if exc.args else "未找到资源")})
        return True
    except ValueError as exc:
        await send_json(writer, 400, {"error": str(exc)})
        return True

    await send_json(writer, 404, {"error": "not found"})
    return True
