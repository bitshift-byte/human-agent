#!/usr/bin/env python3
"""Human Agent 房间中继。

本机调试或 TLS 反向代理后端：
    python scripts/peer_relay_server.py --host 127.0.0.1 --port 8764

直接提供 WSS 时使用 --cert 和 --key。进程只保存在线连接与公开名片，
应用负责加密、审批和离线投递。
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import ssl
import time
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed

_FRAME_BYTES = 64 * 1024
_MAX_ROOM_MEMBERS = 16
_MAX_CONNECTIONS = 96
_PUBLIC_FIELDS = {"v", "room", "profile", "signing_key", "exchange_key", "signature"}
_PROFILE_FIELDS = {"peer_id", "name", "title", "capabilities"}
_ENVELOPE_FIELDS = {"v", "room", "sender", "recipient", "kind", "id", "issued_at", "body", "signature"}
_CAPABILITIES = {"engineering", "testing", "research", "report", "data_analysis", "legal"}
_DIRECTED_KINDS = {"request", "reply", "ack"}


def _short_text(value: Any, limit: int) -> bool:
    try:
        return isinstance(value, str) and len(value.encode("utf-8")) <= limit
    except UnicodeEncodeError:
        return False


def _identifier(value: Any, limit: int = 64) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= limit and value.isascii()
            and value[0].isalnum() and all(ch.isalnum() or ch in "_.-" for ch in value))


def _encoded(value: Any, limit: int, minimum: int = 1) -> bool:
    return (isinstance(value, str) and max(1, minimum) <= len(value) <= limit and value.isascii()
            and all(ch.isalnum() or ch in "_-" for ch in value))


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":"))


def _decode(raw: str | bytes) -> dict[str, Any] | None:
    if not isinstance(raw, str):
        return None
    try:
        frame = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return frame if isinstance(frame, dict) else None


def _public_card(value: Any) -> tuple[str, str] | None:
    if (
        not isinstance(value, dict) or value.keys() != _PUBLIC_FIELDS
        or type(value["v"]) is not int or value["v"] != 1
        or not isinstance(value["room"], str) or len(value["room"]) != 64
        or any(ch not in "0123456789abcdef" for ch in value["room"])
        or not _encoded(value["signing_key"], 43, 43) or not _encoded(value["exchange_key"], 43, 43)
        or not _encoded(value["signature"], 86, 86)
    ):
        return None
    profile = value["profile"]
    if (
        not isinstance(profile, dict) or profile.keys() != _PROFILE_FIELDS
        or not _identifier(profile["peer_id"]) or not _short_text(profile["name"], 192)
        or not profile["name"] or not _short_text(profile["title"], 192)
    ):
        return None
    capabilities = profile["capabilities"]
    if not isinstance(capabilities, list) or len(capabilities) > len(_CAPABILITIES) or not all(
        isinstance(item, str) and item in _CAPABILITIES for item in capabilities
    ):
        return None
    return value["room"], profile["peer_id"]


def _envelope(value: Any, room: str, sender: str, destination: str) -> bool:
    if (
        not isinstance(value, dict) or not _ENVELOPE_FIELDS <= value.keys()
        or type(value["v"]) is not int or value["v"] != 1 or value["room"] != room or value["sender"] != sender
        or not _identifier(value["id"], 128) or not isinstance(value["kind"], str)
        or not _encoded(value["signature"], 86, 86)
    ):
        return False
    issued = value["issued_at"]
    if type(issued) is not int or not 0 < issued < 1 << 53:
        return False
    if value["kind"] == "observation":
        body = value["body"]
        return (
            value.keys() == _ENVELOPE_FIELDS and value["recipient"] is None and isinstance(body, dict)
            and body.keys() == {"capability", "observation_id"}
            and isinstance(body["capability"], str) and body["capability"] in _CAPABILITIES
            and _identifier(body["observation_id"], 128)
        )
    return (
        value["kind"] in _DIRECTED_KINDS and value.keys() == _ENVELOPE_FIELDS | {"nonce"}
        and value["recipient"] == destination and _encoded(value["nonce"], 16, 16)
        and _encoded(value["body"], _FRAME_BYTES - 1024, 22)
    )


@dataclass(eq=False)
class _Member:
    connection: ServerConnection
    card: dict[str, Any]
    outbox: asyncio.Queue[str] = field(default_factory=lambda: asyncio.Queue(maxsize=24))
    drop: asyncio.Task[None] | None = None

    def offer(self, text: str) -> None:
        if self.drop is not None:
            return
        try:
            self.outbox.put_nowait(text)
        except asyncio.QueueFull:
            self.drop = asyncio.create_task(self.connection.close(1013, "Slow receiver"))

    async def drain(self) -> None:
        while True:
            await self.connection.send(await self.outbox.get())


class _Relay:
    def __init__(self) -> None:
        self.rooms: dict[str, dict[str, _Member]] = {}
        self.connections = 0

    async def handle(self, connection: ServerConnection) -> None:
        if self.connections >= _MAX_CONNECTIONS:
            await connection.close(1013, "Relay full")
            return
        self.connections += 1
        try:
            await self._join(connection)
        except ConnectionClosed:
            pass
        finally:
            self.connections -= 1

    async def _join(self, connection: ServerConnection) -> None:
        try:
            async with asyncio.timeout(5):
                frame = _decode(await connection.recv())
        except TimeoutError:
            await connection.close(1008, "Join required")
            return
        public = frame.get("card") if frame and frame.keys() == {"op", "card"} and frame["op"] == "join" else None
        identity = _public_card(public)
        if identity is None:
            await connection.close(1008, "Invalid card")
            return
        room, sender = identity
        members = self.rooms.setdefault(room, {})
        if sender in members or len(members) >= _MAX_ROOM_MEMBERS:
            await connection.close(1008, "Room full or peer already present")
            return

        member = _Member(connection, public)
        member.offer(_json({"op": "joined"}))
        for other in members.values():
            member.offer(_json({"op": "peer", "card": other.card}))
            other.offer(_json({"op": "peer", "card": public}))
        members[sender] = member
        writer = asyncio.create_task(member.drain())
        try:
            await self._forward(connection, members, room, sender)
        finally:
            members.pop(sender)
            for other in members.values():
                other.offer(_json({"op": "left", "peer_id": sender}))
            if not members:
                self.rooms.pop(room)
            writer.cancel()
            with suppress(asyncio.CancelledError, ConnectionClosed):
                await writer
            if member.drop is not None:
                await member.drop

    async def _forward(
        self, connection: ServerConnection, members: dict[str, _Member], room: str, sender: str,
    ) -> None:
        tokens = 128.0
        last = time.monotonic()
        async for raw in connection:
            now = time.monotonic()
            tokens = min(128.0, tokens + (now - last) * 64) - 1
            last = now
            if tokens < 0:
                await connection.close(1008, "Rate limit")
                return
            frame = _decode(raw)
            if frame is None or frame.keys() != {"op", "to", "envelope"} or frame["op"] != "send":
                await connection.close(1008, "Invalid frame")
                return
            destination = frame["to"]
            envelope = frame["envelope"]
            if not _identifier(destination) or destination == sender or not _envelope(
                envelope, room, sender, destination,
            ):
                await connection.close(1008, "Invalid envelope")
                return
            recipient = members.get(destination)
            if recipient is not None:
                recipient.offer(_json({"op": "receive", "envelope": envelope}))


async def start_relay(host: str, port: int, *, tls: ssl.SSLContext | None = None) -> Server:
    if tls is None:
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise ValueError("非回环监听需要 TLS 证书。")
    return await serve(
        _Relay().handle, host, port, ssl=tls, origins=[None], compression=None, max_size=_FRAME_BYTES,
        max_queue=4, open_timeout=6, close_timeout=2, server_header=None,
    )


async def _serve(host: str, port: int, tls: ssl.SSLContext | None) -> None:
    server = await start_relay(host, port, tls=tls)
    async with server:
        print(f"Human Agent relay listening on {server.sockets[0].getsockname()}", flush=True)
        await server.serve_forever()


def main() -> None:
    parser = argparse.ArgumentParser(description="Human Agent WebSocket 房间中继")
    parser.add_argument("--host", default="127.0.0.1", help="配置 TLS 证书后可以监听非回环地址")
    parser.add_argument("--port", type=int, default=8764)
    parser.add_argument("--cert", help="PEM TLS 证书链文件")
    parser.add_argument("--key", help="PEM TLS 私钥文件")
    args = parser.parse_args()
    if bool(args.cert) != bool(args.key):
        parser.error("--cert 和 --key 需要同时提供")
    tls = None
    if args.cert:
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.load_cert_chain(args.cert, args.key)
    try:
        asyncio.run(_serve(args.host, args.port, tls))
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
