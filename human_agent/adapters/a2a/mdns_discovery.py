"""Zero-configuration LAN mDNS announcer and browser for A2A AgentCards."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import ifaddr
from zeroconf import Error as ZeroconfError
from zeroconf import IPVersion, ServiceStateChange, Zeroconf
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

from human_agent.contracts import A2APeerConfig, PeerSkill, utc_now_iso

from .client import A2AClientAdapter
from .store import normalize_agent_id

logger = logging.getLogger(__name__)

A2A_MDNS_SERVICE = "_human-agent-a2a._tcp.local."
_ALLOWED_CARD_PATHS = frozenset({"/.well-known/agent-card.json", "/.well-known/agent.json"})
_MAX_LOOKUPS = 16
_MAX_DISCOVERED = 64
_LOCAL_RANGES = tuple(
    map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16"))
)


@dataclass(frozen=True, slots=True)
class DiscoveredA2APeer:
    agent_id: str
    service_name: str
    name: str
    description: str
    url: str
    card_url: str
    rpc_url: str
    streaming: bool
    skills: tuple[PeerSkill, ...]
    requires_auth: bool
    cached_card: dict[str, Any]
    discovered_at: str
    space: str


def local_ipv4_interfaces() -> tuple[ipaddress.IPv4Interface, ...]:
    """Return local loopback and private IPv4 interfaces eligible for LAN discovery."""
    found: set[ipaddress.IPv4Interface] = set()
    for adapter in ifaddr.get_adapters():
        for assigned in adapter.ips:
            if not isinstance(assigned.ip, str) or not assigned.network_prefix:
                continue
            try:
                iface = ipaddress.IPv4Interface((assigned.ip, assigned.network_prefix))
            except ValueError:
                continue
            if iface.ip.is_loopback or any(iface.ip in net for net in _LOCAL_RANGES):
                found.add(iface)
    return tuple(sorted(found))


def is_allowed_lan_target(address: str, interfaces: tuple[ipaddress.IPv4Interface, ...]) -> bool:
    """Prevent SSRF by accepting only loopback or same-subnet private IPv4 addresses."""
    try:
        ip = ipaddress.IPv4Address(address)
    except ValueError:
        return False
    if ip.is_loopback:
        return True
    if not any(ip in net for net in _LOCAL_RANGES):
        return False
    return any(
        not iface.ip.is_loopback
        and ip in iface.network
        and ip not in {iface.network.network_address, iface.network.broadcast_address}
        for iface in interfaces
    )


def _select_advertise_addresses(
    bind_host: str,
    interfaces: tuple[ipaddress.IPv4Interface, ...],
) -> list[str]:
    host = bind_host.strip().lower()
    if host in {"127.0.0.1", "localhost", "::1"}:
        return ["127.0.0.1"]
    if host not in {"", "0.0.0.0", "::"}:
        try:
            explicit = ipaddress.IPv4Address(host)
            if explicit.is_loopback or any(explicit in net for net in _LOCAL_RANGES):
                return [str(explicit)]
        except ValueError:
            pass
    private = [str(iface.ip) for iface in interfaces if not iface.ip.is_loopback]
    return private or ["127.0.0.1"]


def _instance_agent_id(workspace_key: str) -> str:
    digest = hashlib.sha256(f"human-agent:a2a-lan:{workspace_key}".encode("utf-8")).hexdigest()[:12]
    return f"a2a-lan-{digest}"


class A2AMdnsDiscovery:
    """Advertise the local A2A AgentCard over DNS-SD and discover same-LAN A2A peers."""

    def __init__(
        self,
        *,
        workspace_key: str,
        client: A2AClientAdapter,
        space_name: str = "office",
        enabled: bool | None = None,
        interfaces_provider: Callable[[], tuple[ipaddress.IPv4Interface, ...]] = local_ipv4_interfaces,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        env_flag = os.getenv("HUMAN_AGENT_A2A_MDNS", "1").strip().lower()
        self._enabled = (env_flag not in {"0", "false", "no", "off"}) if enabled is None else enabled
        self._space = space_name.strip() or "office"
        self._agent_id = _instance_agent_id(workspace_key)
        self._service_name = f"{self._agent_id}.{A2A_MDNS_SERVICE}"
        self._client = client
        self._interfaces_provider = interfaces_provider
        self._on_change = on_change

        self._zeroconf: AsyncZeroconf | None = None
        self._browser: AsyncServiceBrowser | None = None
        self._registered: AsyncServiceInfo | None = None
        self._interfaces: tuple[ipaddress.IPv4Interface, ...] = ()
        self._lookups: dict[str, asyncio.Task[None]] = {}
        self._discovered: dict[str, DiscoveredA2APeer] = {}
        self._started = False
        self._error = ""
        self._ad_lock = asyncio.Lock()
        self._last_ad: tuple[bool, int, str, str, bool] = (False, 0, "127.0.0.1", "Human Agent", True)

    @property
    def agent_id(self) -> str:
        return self._agent_id

    @property
    def space_name(self) -> str:
        return self._space

    def discovered_peers(self) -> list[DiscoveredA2APeer]:
        return sorted(self._discovered.values(), key=lambda item: item.agent_id)

    def get_discovered(self, agent_id: str) -> DiscoveredA2APeer | None:
        return self._discovered.get(agent_id)

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled,
            "active": self._started and self._browser is not None,
            "advertising": self._registered is not None,
            "space": self._space,
            "local_agent_id": self._agent_id,
            "discovered_count": len(self._discovered),
            "detail": self._error,
        }

    async def start(self) -> None:
        if not self._enabled or self._started:
            return
        self._interfaces = self._interfaces_provider()
        if not self._interfaces:
            self._error = "未找到可用的本地 IPv4 接口，A2A 局域网发现未激活。"
            return
        zeroconf_ips = [str(iface.ip) for iface in self._interfaces if not iface.ip.is_loopback]
        if not zeroconf_ips:
            zeroconf_ips = ["127.0.0.1"]
        try:
            self._zeroconf = AsyncZeroconf(interfaces=zeroconf_ips, ip_version=IPVersion.V4Only)
            self._browser = AsyncServiceBrowser(
                self._zeroconf.zeroconf, A2A_MDNS_SERVICE, handlers=[self._service_changed],
            )
            self._started = True
            self._error = ""
        except (OSError, RuntimeError, ZeroconfError) as exc:
            logger.info("A2A LAN mDNS discovery unavailable: %s", type(exc).__name__)
            self._error = "局域网 mDNS 发现暂不可用（不影响手动添加 A2A 地址）。"
            await self.stop()
            return
        if self._last_ad[0] and self._last_ad[1] > 0:
            await self.update_advertisement(
                enabled=self._last_ad[0],
                port=self._last_ad[1],
                host=self._last_ad[2],
                name=self._last_ad[3],
                require_auth=self._last_ad[4],
            )

    async def update_advertisement(
        self,
        *,
        enabled: bool,
        port: int,
        host: str,
        name: str,
        require_auth: bool,
    ) -> None:
        async with self._ad_lock:
            self._last_ad = (enabled, port, host, name, require_auth)
            if not self._started or self._zeroconf is None:
                return
            if not enabled or not 1 <= port <= 65_535:
                await self._unregister()
                return

            addresses = _select_advertise_addresses(host, self._interfaces)
            properties = {
                "agent_id": self._agent_id,
                "name": (name.strip() or "Human Agent")[:128],
                "card_path": "/.well-known/agent-card.json",
                "auth": "required" if require_auth else "none",
                "space": self._space[:64],
                "proto": "a2a/1.0",
            }
            info = AsyncServiceInfo(
                A2A_MDNS_SERVICE,
                self._service_name,
                port=port,
                parsed_addresses=addresses,
                properties=properties,
                server=f"{self._agent_id}.local.",
                host_ttl=30,
                other_ttl=30,
            )
            try:
                if self._registered is not None:
                    await (await self._zeroconf.async_update_service(info))
                else:
                    await (await self._zeroconf.async_register_service(info))
                self._registered = info
            except (OSError, ZeroconfError) as exc:
                logger.warning("Could not advertise A2A mDNS service: %s", type(exc).__name__)
                self._error = "无法广播本机 A2A 服务（不影响直接 URL 访问）。"

    async def _unregister(self) -> None:
        if self._zeroconf is not None and self._registered is not None:
            info, self._registered = self._registered, None
            try:
                await (await self._zeroconf.async_unregister_service(info))
            except (OSError, ZeroconfError) as exc:
                logger.warning("A2A mDNS unregister warning: %s", type(exc).__name__)

    async def stop(self) -> None:
        self._started = False
        pending = tuple(self._lookups.values())
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._lookups.clear()
        if self._browser is not None:
            browser, self._browser = self._browser, None
            try:
                await browser.async_cancel()
            except (OSError, ZeroconfError):
                logger.debug("Ignoring mDNS browser cancel error")
        await self._unregister()
        if self._zeroconf is not None:
            zc, self._zeroconf = self._zeroconf, None
            try:
                await zc.async_close()
            except (OSError, ZeroconfError):
                logger.debug("Ignoring mDNS close error")
        self._discovered.clear()

    def _remove_by_service_name(self, service_name: str) -> None:
        stale = [aid for aid, peer in self._discovered.items() if peer.service_name == service_name]
        for aid in stale:
            self._discovered.pop(aid, None)
        if stale and self._on_change is not None:
            self._on_change()

    def _service_changed(
        self,
        zeroconf: Zeroconf,
        service_type: str,
        name: str,
        state_change: ServiceStateChange,
    ) -> None:
        if service_type != A2A_MDNS_SERVICE or name == self._service_name:
            return
        if state_change is ServiceStateChange.Removed:
            if lookup := self._lookups.pop(name, None):
                lookup.cancel()
            self._remove_by_service_name(name)
        elif len(self._lookups) < _MAX_LOOKUPS:
            existing = self._lookups.get(name)
            if existing is not None and not existing.done():
                existing.cancel()
            self._lookups[name] = asyncio.create_task(self._resolve(name), name="ha-a2a-mdns-resolve")

    async def _resolve(self, service_name: str) -> None:
        try:
            if self._zeroconf is None:
                return
            info = await self._zeroconf.async_get_service_info(A2A_MDNS_SERVICE, service_name, timeout=2_500)
            if info is None or not 1 <= info.port <= 65_535:
                self._remove_by_service_name(service_name)
                return
            props = info.decoded_properties
            if (props.get("space") or "office") != self._space:
                return
            raw_id = str(props.get("agent_id") or "").strip()
            if not raw_id or raw_id == self._agent_id:
                return
            agent_id = normalize_agent_id(raw_id, service_name)
            if agent_id not in self._discovered and len(self._discovered) >= _MAX_DISCOVERED:
                return
            card_path = str(props.get("card_path") or "/.well-known/agent-card.json").strip()
            if card_path not in _ALLOWED_CARD_PATHS:
                return
            requires_auth = str(props.get("auth") or "required").strip().lower() != "none"

            addresses = [
                addr for addr in info.parsed_addresses(IPVersion.V4Only)[:4]
                if is_allowed_lan_target(addr, self._interfaces)
            ]
            for addr in addresses:
                peer = await self.probe_candidate(
                    agent_id=agent_id,
                    service_name=service_name,
                    address=addr,
                    port=info.port,
                    card_path=card_path,
                    requires_auth=requires_auth,
                )
                if peer is not None:
                    self._discovered[peer.agent_id] = peer
                    if self._on_change is not None:
                        self._on_change()
                    return
            self._remove_by_service_name(service_name)
        except (OSError, ValueError, ZeroconfError):
            logger.debug("Ignoring unusable A2A mDNS advertisement %s", service_name)
        finally:
            if self._lookups.get(service_name) is asyncio.current_task():
                self._lookups.pop(service_name, None)

    async def probe_candidate(
        self,
        *,
        agent_id: str,
        service_name: str,
        address: str,
        port: int,
        card_path: str = "/.well-known/agent-card.json",
        requires_auth: bool = True,
    ) -> DiscoveredA2APeer | None:
        """Fetch and verify an advertised LAN A2A AgentCard over HTTP."""
        interfaces = self._interfaces or self._interfaces_provider()
        if not is_allowed_lan_target(address, interfaces):
            return None
        if card_path not in _ALLOWED_CARD_PATHS or not 1 <= port <= 65_535:
            return None
        base_url = f"http://{address}:{port}"
        card_url = f"{base_url}{card_path}"
        probe_cfg = A2APeerConfig(
            agent_id=agent_id,
            url=base_url,
            card_url=card_url,
            timeout_sec=5.0,
        )
        try:
            raw_card, parsed = await self._client.discover(probe_cfg)
        except ValueError:
            return None
        card_requires_auth = requires_auth or bool(raw_card.get("security") or raw_card.get("securitySchemes"))
        return DiscoveredA2APeer(
            agent_id=agent_id,
            service_name=service_name,
            name=parsed.name,
            description=parsed.description,
            url=base_url,
            card_url=card_url,
            rpc_url=parsed.rpc_url,
            streaming=parsed.streaming,
            skills=parsed.skills,
            requires_auth=card_requires_auth,
            cached_card=raw_card,
            discovered_at=utc_now_iso(),
            space=self._space,
        )
