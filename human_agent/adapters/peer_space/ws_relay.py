"""Reconnect to a blind WebSocket relay without forwarding through an HTTP proxy."""

from __future__ import annotations

import asyncio
import ipaddress
import json
from collections.abc import Awaitable, Callable
from contextlib import suppress
from copy import deepcopy
from typing import Any
from urllib.parse import urlsplit

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from human_agent.contracts import PEER_CAPABILITIES

from .settings import PeerSpaceSettings, valid_id, valid_text

_MAX_FRAME_BYTES = 64 * 1024
_MAX_PEERS = 15
_B64URL_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
_HEX_LOWER = frozenset("0123456789abcdef")
_CARD_KEYS = {"v", "room", "profile", "signing_key", "exchange_key", "signature"}
_ENVELOPE_KEYS = {"v", "room", "sender", "recipient", "kind", "id", "issued_at", "body", "signature"}
_DIRECTED_KINDS = {"request", "reply", "ack"}


class _DirectConnect(connect):
    def process_redirect(self, exc: Exception) -> Exception:
        return exc


def _decode(raw: str | bytes) -> dict[str, Any] | None:
    if not isinstance(raw, str):
        return None
    try:
        frame = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return frame if isinstance(frame, dict) else None


def _relay_url(url: str) -> tuple[str, dict[str, Any]]:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        raise ValueError("中继地址无效。") from None
    if (
        parsed.scheme not in {"ws", "wss"} or not host or port == 0 or parsed.username is not None
        or parsed.password is not None or parsed.query or parsed.fragment or any(ch.isspace() for ch in url)
    ):
        raise ValueError("中继地址应为 wss:// URL，或用于本机测试的 ws:// 回环地址。")
    if parsed.scheme == "wss":
        return url, {}
    if host.lower() == "localhost":
        return url, {"host": "127.0.0.1"}
    try:
        if ipaddress.ip_address(host).is_loopback:
            return url, {}
    except ValueError:
        pass
    raise ValueError("非回环的中继地址需要 WSS。")


def _encoded(value: Any, minimum: int, maximum: int) -> bool:
    return isinstance(value, str) and minimum <= len(value) <= maximum and all(ch in _B64URL_CHARS for ch in value)


def _valid_outbound_card(card: dict[str, Any]) -> bool:
    if (
        card.keys() != _CARD_KEYS or type(card["v"]) is not int or card["v"] != 1
        or not isinstance(card["room"], str) or len(card["room"]) != 64
        or not all(ch in _HEX_LOWER for ch in card["room"])
        or not _encoded(card["signing_key"], 43, 43) or not _encoded(card["exchange_key"], 43, 43)
        or not _encoded(card["signature"], 86, 86)
    ):
        return False
    profile = card["profile"]
    if not isinstance(profile, dict) or profile.keys() != {"peer_id", "name", "title", "capabilities"}:
        return False
    items = profile["capabilities"]
    return (
        valid_id(profile["peer_id"]) and valid_text(profile["name"], 192) and bool(profile["name"])
        and valid_text(profile["title"], 192) and isinstance(items, list) and len(items) <= len(PEER_CAPABILITIES)
        and all(isinstance(item, str) and item in PEER_CAPABILITIES for item in items)
    )


def _valid_outbound_envelope(envelope: dict[str, Any], card: dict[str, Any], destination: str) -> bool:
    if (
        not _ENVELOPE_KEYS <= envelope.keys() or type(envelope["v"]) is not int or envelope["v"] != 1
        or envelope["room"] != card["room"] or envelope["sender"] != card["profile"]["peer_id"]
        or not valid_id(envelope["id"], 128) or type(envelope["issued_at"]) is not int
        or not 0 < envelope["issued_at"] < 1 << 53 or not _encoded(envelope["signature"], 86, 86)
    ):
        return False
    kind, body = envelope["kind"], envelope["body"]
    if kind == "observation":
        return (
            envelope.keys() == _ENVELOPE_KEYS and envelope["recipient"] is None and isinstance(body, dict)
            and body.keys() == {"capability", "observation_id"} and isinstance(body["capability"], str)
            and body["capability"] in PEER_CAPABILITIES and valid_id(body["observation_id"], 128)
        )
    return (
        isinstance(kind, str) and kind in _DIRECTED_KINDS and envelope["recipient"] == destination
        and envelope.keys() == _ENVELOPE_KEYS | {"nonce"} and _encoded(envelope["nonce"], 16, 16)
        and _encoded(body, 22, _MAX_FRAME_BYTES - 1024)
    )


class WsRelayWire:
    """Transport signed peer cards and already encoded envelopes unchanged."""

    def __init__(self, settings: PeerSpaceSettings) -> None:
        self._url, self._connect_options = _relay_url(settings.relay_url)
        self._task: asyncio.Task[None] | None = None
        self._socket: ClientConnection | None = None
        self._card: dict[str, Any] | None = None
        self._peers: set[str] = set()
        self._sending = asyncio.Lock()

    async def start(
        self, card: dict[str, Any], on_card: Callable[[dict[str, Any]], str | None],
        on_envelope: Callable[[dict[str, Any]], Awaitable[bool]],
    ) -> None:
        if self._task is not None:
            raise RuntimeError("房间中继已启动。")
        if not _valid_outbound_card(card):
            raise ValueError("中继名片包含无效字段。")
        self._card = card = deepcopy(card)
        self._task = asyncio.create_task(self._reconnect(card, on_card, on_envelope), name="peer-relay")

    async def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._card = None

    def connected(self) -> bool:
        return self._socket is not None

    def online(self) -> tuple[str, ...]:
        return tuple(sorted(self._peers))

    async def send(self, peer_id: str, envelope: dict[str, Any]) -> bool:
        async with self._sending:
            connection = self._socket
            card = self._card
            if connection is None or card is None or peer_id not in self._peers:
                return False
            if not _valid_outbound_envelope(envelope, card, peer_id):
                return False
            try:
                data = json.dumps({"op": "send", "to": peer_id, "envelope": envelope}, separators=(",", ":"))
                if len(data.encode("utf-8")) > _MAX_FRAME_BYTES:
                    return False
                async with asyncio.timeout(4):
                    await connection.send(data)
            except (OSError, TimeoutError, WebSocketException, TypeError, ValueError, RecursionError):
                return False
            return True

    async def _reconnect(
        self, card: dict[str, Any], on_card: Callable[[dict[str, Any]], str | None],
        on_envelope: Callable[[dict[str, Any]], Awaitable[bool]],
    ) -> None:
        delay = 0.25
        while True:
            try:
                async with _DirectConnect(
                    self._url, **self._connect_options, proxy=None, compression=None, max_size=_MAX_FRAME_BYTES,
                    max_queue=4, open_timeout=6, close_timeout=2, user_agent_header=None,
                ) as connection:
                    async with asyncio.timeout(5):
                        await connection.send(json.dumps({"op": "join", "card": card}, separators=(",", ":")))
                        ready = _decode(await connection.recv())
                    if ready != {"op": "joined"}:
                        raise ValueError("中继未确认房间加入。")
                    self._socket = connection
                    delay = 0.25
                    async for raw in connection:
                        frame = _decode(raw)
                        if frame is not None:
                            await self._receive(frame, card, on_card, on_envelope)
            except (OSError, TimeoutError, WebSocketException, ValueError):
                pass
            finally:
                self._socket = None
                self._peers.clear()
            await asyncio.sleep(delay)
            delay = min(4, delay * 2)

    async def _receive(
        self, frame: dict[str, Any], own_card: dict[str, Any],
        on_card: Callable[[dict[str, Any]], str | None], on_envelope: Callable[[dict[str, Any]], Awaitable[bool]],
    ) -> None:
        kind = frame.get("op")
        if kind == "peer":
            card = frame.get("card")
            if isinstance(card, dict) and card.get("room") == own_card["room"] and len(self._peers) < _MAX_PEERS:
                identity = on_card(card)
                if isinstance(identity, str) and identity != own_card["profile"]["peer_id"]:
                    self._peers.add(identity)
        elif kind == "left":
            identity = frame.get("peer_id")
            if isinstance(identity, str):
                self._peers.discard(identity)
        elif kind == "receive":
            envelope = frame.get("envelope")
            if not isinstance(envelope, dict) or envelope.get("room") != own_card["room"]:
                return
            sender, recipient = envelope.get("sender"), envelope.get("recipient")
            expected_recipient = None if envelope.get("kind") == "observation" else own_card["profile"]["peer_id"]
            if isinstance(sender, str) and sender in self._peers and recipient == expected_recipient:
                await on_envelope(envelope)
