"""Discover local Human Agent peers using DNS-SD and send signed envelopes directly."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import json
import logging
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

import ifaddr
from websockets.asyncio.client import connect
from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import WebSocketException
from websockets.http11 import Request, Response
from zeroconf import IPVersion, ServiceStateChange, Zeroconf
from zeroconf import Error as ZeroconfError
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

from .settings import PeerSpaceSettings, valid_id, valid_text

_LOG = logging.getLogger(__name__)
_SERVICE = "_human-agent._tcp.local."
_PATH = "/peer/v1"
_FRAME_BYTES = 65_536
_MAX_LOOKUPS = 16
_MAX_PEERS = 128
_NETWORK_DEADLINE = 4.0
_INTERFACE_CHECK = 5.0
_LOCAL_RANGES = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")))

CardHandler = Callable[[dict[str, Any]], str | None]
EnvelopeHandler = Callable[[dict[str, Any]], Awaitable[bool]]


@dataclass(frozen=True, slots=True)
class _Route:
    service: str
    peer_id: str
    fingerprint: str
    address: str
    source: str
    port: int


def _interfaces(configured: tuple[str, ...]) -> tuple[ipaddress.IPv4Interface, ...]:
    addresses: set[ipaddress.IPv4Interface] = set()
    for adapter in ifaddr.get_adapters():
        for assigned in adapter.ips:
            if not isinstance(assigned.ip, str) or not assigned.network_prefix:
                continue
            interface = ipaddress.IPv4Interface((assigned.ip, assigned.network_prefix))
            if interface.ip.is_loopback or any(interface.ip in network for network in _LOCAL_RANGES):
                addresses.add(interface)
    if configured:
        selected = {interface for interface in addresses if str(interface.ip) in configured}
        if {str(interface.ip) for interface in selected} != set(configured):
            raise OSError("局域网协作所选 IPv4 地址未绑定在本机的受支持网段。")
        return tuple(sorted(selected))
    private = {interface for interface in addresses if not interface.ip.is_loopback}
    return tuple(sorted(private or addresses))


def _service_label(room: str, peer_id: str) -> str:
    identity = hashlib.sha256(f"{room}:{peer_id}".encode()).hexdigest()[:48]
    return "ha-" + identity


def _fingerprint(key: object) -> str:
    if not isinstance(key, str) or len(key) not in {43, 44, 64}:
        raise ValueError("invalid public key")
    key_bytes = bytes.fromhex(key) if len(key) == 64 else base64.b64decode(
        key + "=" * (-len(key) % 4), altchars=b"-_", validate=True,
    )
    if len(key_bytes) != 32:
        raise ValueError("invalid public key")
    return hashlib.sha256(key_bytes).hexdigest()


def _encode(data: dict[str, Any]) -> str:
    message = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    if not valid_text(message, _FRAME_BYTES):
        raise ValueError("peer frame exceeds the LAN limit")
    return message


def _decode(message: str | bytes) -> dict[str, Any]:
    if not valid_text(message, _FRAME_BYTES):
        raise ValueError("invalid peer frame")
    result = json.loads(message)
    if not isinstance(result, dict):
        raise ValueError("invalid peer frame")
    return result


class LanMdnsWire:
    """Serve a transport-only WebSocket on the selected IPv4 subnets."""

    def __init__(self, settings: PeerSpaceSettings) -> None:
        self._settings = settings
        self._zeroconf: AsyncZeroconf | None = None
        self._browser: AsyncServiceBrowser | None = None
        self._server: Server | None = None
        self._addresses: tuple[ipaddress.IPv4Interface, ...] = ()
        self._routes: dict[str, _Route] = {}
        self._lookups: dict[str, asyncio.Task[None]] = {}
        self._card: dict[str, Any] = {}
        self._room = ""
        self._service_name = ""
        self._on_card: CardHandler | None = None
        self._on_envelope: EnvelopeHandler | None = None
        self._incoming = 0
        self._network_watch: asyncio.Task[None] | None = None
        self._properties: dict[str, str] = {}

    async def start(self, card: dict[str, Any], on_card: CardHandler, on_envelope: EnvelopeHandler) -> None:
        if self._server is not None:
            raise RuntimeError("LAN wire is already running")
        profile = card["profile"]
        peer_id = profile["peer_id"]
        room = card["room"]
        capabilities = ",".join(profile["capabilities"])
        if (not valid_id(peer_id) or not valid_text(room, 128) or not room
                or not valid_text(profile["name"], 192) or not valid_text(capabilities, 192)):
            raise ValueError("局域网协作名片字段超出范围。")
        label = _service_label(room, peer_id)
        self._service_name = f"{label}.{_SERVICE}"
        self._room = room
        self._card, self._on_card, self._on_envelope = card, on_card, on_envelope
        self._addresses = _interfaces(self._settings.lan_interfaces)
        if not self._addresses:
            raise OSError("未找到支持局域网发现的 IPv4 接口。")
        self._properties = {
            "instance_id": peer_id,
            "display_name": profile["name"],
            "capabilities": capabilities,
            "pub_key_fpr": _fingerprint(card["signing_key"]),
            "room": room,
        }
        try:
            self._server = await serve(
                self._handle, host="0.0.0.0", port=0, origins=[None], process_request=self._check_request,
                open_timeout=2, close_timeout=1, compression=None, ping_interval=None,
                max_size=_FRAME_BYTES, max_queue=2, server_header=None,
            )
            await self._advertise()
            self._network_watch = asyncio.create_task(self._watch_interfaces(), name="ha-lan-interfaces")
        except BaseException:
            await self.close()
            raise

    async def _advertise(self) -> None:
        assert self._server is not None
        addresses = [str(interface.ip) for interface in self._addresses]
        port = self._server.sockets[0].getsockname()[1]
        self._zeroconf = AsyncZeroconf(interfaces=addresses, ip_version=IPVersion.V4Only)
        label = self._service_name.partition(".")[0]
        info = AsyncServiceInfo(
            _SERVICE, self._service_name, port=port, parsed_addresses=addresses, properties=self._properties,
            server=f"{label}.local.", host_ttl=30, other_ttl=30,
        )
        await (await self._zeroconf.async_register_service(info))
        self._browser = AsyncServiceBrowser(self._zeroconf.zeroconf, _SERVICE, handlers=[self._service_changed])

    async def _watch_interfaces(self) -> None:
        while True:
            await asyncio.sleep(_INTERFACE_CHECK)
            try:
                current = _interfaces(self._settings.lan_interfaces)
            except OSError:
                current = ()
            if current == self._addresses and self._browser is not None:
                continue
            await self._stop_discovery()
            self._addresses = current
            if not current:
                continue
            try:
                await self._advertise()
            except (OSError, ZeroconfError):
                _LOG.warning("LAN discovery will retry after the local interface changed")

    def connected(self) -> bool:
        return self._browser is not None and self._server is not None and self._server.is_serving()

    def online(self) -> tuple[str, ...]:
        return tuple(sorted(self._routes))

    async def _stop_discovery(self) -> None:
        if self._browser is not None:
            browser, self._browser = self._browser, None
            await browser.async_cancel()
        pending = tuple(self._lookups.values())
        for lookup in pending:
            lookup.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        self._lookups.clear()
        self._routes.clear()
        if self._zeroconf is not None:
            zeroconf, self._zeroconf = self._zeroconf, None
            await zeroconf.async_close()

    async def close(self) -> None:
        try:
            if self._network_watch is not None:
                watch, self._network_watch = self._network_watch, None
                watch.cancel()
                await asyncio.gather(watch, return_exceptions=True)
            await self._stop_discovery()
        finally:
            if self._server is not None:
                server, self._server = self._server, None
                server.close()
                await server.wait_closed()

    def _local_sources(self, address: ipaddress.IPv4Address) -> tuple[str, ...]:
        if address.is_loopback:
            return tuple(str(interface.ip) for interface in self._addresses if interface.ip == address)
        if not any(address in network for network in _LOCAL_RANGES):
            return ()
        return tuple(
            str(interface.ip) for interface in self._addresses
            if address in interface.network and address not in {interface.network.network_address,
                                                                interface.network.broadcast_address}
        )

    def _check_request(self, connection: ServerConnection, request: Request) -> Response | None:
        remote, local = connection.remote_address, connection.local_address
        if (request.path != _PATH or remote is None or local is None
                or local[0] not in self._local_sources(ipaddress.IPv4Address(remote[0]))):
            return connection.respond(HTTPStatus.NOT_FOUND, "Peer endpoint unavailable\n")
        if self._incoming >= _MAX_LOOKUPS:
            return connection.respond(HTTPStatus.SERVICE_UNAVAILABLE, "Peer endpoint busy\n")
        return None

    async def _handle(self, connection: ServerConnection) -> None:
        if self._incoming >= _MAX_LOOKUPS:
            await connection.close(code=1013)
            return
        self._incoming += 1
        try:
            async with asyncio.timeout(_NETWORK_DEADLINE):
                if _decode(await connection.recv()) != {"type": "card"}:
                    return
                await connection.send(_encode({"type": "card", "card": self._card}))
                message = _decode(await connection.recv())
                if message.get("type") != "envelope" or set(message) != {"type", "card", "envelope"}:
                    return
                envelope, card = message["envelope"], message["card"]
                if not isinstance(envelope, dict) or not isinstance(card, dict) or card.get("room") != self._room:
                    return
                if self._on_card is None or self._on_card(card) is None or self._on_envelope is None:
                    return
                delivered = await self._on_envelope(envelope)
                await connection.send(_encode({"type": "ack", "accepted": delivered is True}))
        except (TimeoutError, WebSocketException, ValueError, RecursionError):
            return
        finally:
            self._incoming -= 1

    def _service_changed(
        self, zeroconf: Zeroconf, service_type: str, name: str, state_change: ServiceStateChange,
    ) -> None:
        if service_type != _SERVICE or name == self._service_name:
            return
        if state_change is ServiceStateChange.Removed:
            if lookup := self._lookups.pop(name, None):
                lookup.cancel()
            stale = [peer for peer, route in self._routes.items() if route.service == name]
            for peer in stale:
                del self._routes[peer]
        elif name not in self._lookups and len(self._lookups) < _MAX_LOOKUPS:
            lookup = asyncio.create_task(self._resolve(name), name="ha-lan-discovery")
            self._lookups[name] = lookup

    async def _resolve(self, name: str) -> None:
        try:
            if self._zeroconf is None:
                return
            info = await self._zeroconf.async_get_service_info(_SERVICE, name, timeout=2_000)
            if info is None or not 1 <= info.port <= 65_535:
                return
            properties = info.decoded_properties
            peer_id = properties.get("instance_id")
            fingerprint = properties.get("pub_key_fpr")
            if (properties.get("room") != self._room or not valid_id(peer_id)
                    or name != f"{_service_label(self._room, peer_id)}.{_SERVICE}"
                    or not isinstance(fingerprint, str) or len(fingerprint) != 64
                    or (peer_id not in self._routes and len(self._routes) >= _MAX_PEERS)):
                return
            for discovered in info.parsed_addresses(IPVersion.V4Only)[:4]:
                for source in self._local_sources(ipaddress.IPv4Address(discovered)):
                    route = _Route(name, peer_id, fingerprint, discovered, source, info.port)
                    if await self._exchange(route):
                        self._routes[peer_id] = route
                        return
        except (OSError, ValueError, RecursionError):
            _LOG.debug("Ignoring unusable LAN DNS-SD advertisement")
        finally:
            if self._lookups.get(name) is asyncio.current_task():
                self._lookups.pop(name, None)

    async def _exchange(self, route: _Route, envelope: dict[str, Any] | None = None) -> bool:
        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            client.setblocking(False)
            client.bind((route.source, 0))
            async with asyncio.timeout(_NETWORK_DEADLINE):
                await asyncio.get_running_loop().sock_connect(client, (route.address, route.port))
                # An already-connected socket also disables WebSocket redirect following.
                async with connect(
                    f"ws://{route.address}:{route.port}{_PATH}", sock=client, proxy=None, open_timeout=2,
                    close_timeout=1, max_size=_FRAME_BYTES, max_queue=2, compression=None,
                    ping_interval=None, user_agent_header=None,
                ) as connection:
                    await connection.send(_encode({"type": "card"}))
                    response = _decode(await connection.recv())
                    card = response.get("card")
                    if (response.get("type") != "card" or not isinstance(card, dict) or card.get("room") != self._room
                            or _fingerprint(card.get("signing_key")) != route.fingerprint
                            or self._on_card is None or self._on_card(card) != route.peer_id):
                        return False
                    if envelope is None:
                        return True
                    await connection.send(_encode({"type": "envelope", "card": self._card, "envelope": envelope}))
                    return _decode(await connection.recv()) == {"type": "ack", "accepted": True}
        except (OSError, WebSocketException, ValueError, RecursionError):
            return False
        finally:
            client.close()

    async def send(self, peer_id: str, envelope: dict[str, Any]) -> bool:
        route = self._routes.get(peer_id)
        return route is not None and await self._exchange(route, envelope)
