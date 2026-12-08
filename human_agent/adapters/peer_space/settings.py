from __future__ import annotations

import hashlib
import ipaddress
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from human_agent.contracts import PEER_CAPABILITIES


_IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")


def valid_id(value: object, limit: int = 64) -> bool:
    return isinstance(value, str) and len(value) <= limit and _IDENTIFIER.fullmatch(value) is not None


def valid_text(value: object, limit: int) -> bool:
    if not isinstance(value, str) or len(value) > limit:
        return False
    try:
        return len(value.encode("utf-8")) <= limit
    except UnicodeEncodeError:
        return False


@dataclass(frozen=True, slots=True)
class PeerSpaceSettings:
    url: str = field(default="", repr=False)
    instance_id: str = ""
    space_name: str = "office"
    instance_name: str = ""
    instance_title: str = ""
    instance_capabilities: tuple[str, ...] = ()
    request_timeout: float = 120
    mode: Literal["disabled", "lan", "relay", "redis"] = "redis"
    room_code: str = field(default="", repr=False)
    relay_url: str = field(default="", repr=False)
    identity_key_path: Path | None = None
    lan_interfaces: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.mode not in {"disabled", "lan", "relay", "redis"}:
            raise ValueError("HUMAN_AGENT_SPACE_MODE 请选择 disabled、lan、relay 或 redis。")
        if self.mode == "redis":
            try:
                parsed = urlsplit(self.url)
                valid_url = (
                    parsed.scheme in {"redis", "rediss"} and bool(parsed.hostname) and parsed.port != 0
                ) or (parsed.scheme == "unix" and bool(parsed.path))
            except ValueError:
                valid_url = False
            if not valid_url:
                raise ValueError("HUMAN_AGENT_SPACE_URL 必须是有效的 Redis URL。")
        if self.mode == "relay":
            endpoint = urlsplit(self.relay_url)
            if (endpoint.scheme not in {"ws", "wss"} or not endpoint.hostname or endpoint.port == 0
                    or endpoint.username is not None or endpoint.password is not None or endpoint.query or endpoint.fragment
                    or (endpoint.scheme == "ws" and endpoint.hostname not in {"127.0.0.1", "::1"})):
                raise ValueError("远程协作中继需要 WSS 地址。本机测试可用回环 WS。")
            if not re.fullmatch(r"[a-zA-Z0-9_-]{6,64}", self.room_code):
                raise ValueError("协作房间码需要 6 至 64 个字母、数字或连接符。")
        if not valid_id(self.space_name) or (self.instance_id and not valid_id(self.instance_id)):
            raise ValueError("共享空间名称和实例 ID 必须使用至多 64 个字母、数字、点、下划线或连字符。")
        if self.mode == "redis" and not self.instance_id:
            raise ValueError("Redis 协作需要 HUMAN_AGENT_INSTANCE_ID。")
        for address in self.lan_interfaces:
            ipaddress.IPv4Address(address)
        name = self.instance_name or self.instance_id or "Human Agent"
        if not valid_text(name, 192) or not valid_text(self.instance_title, 192):
            raise ValueError("实例显示名和头衔必须是至多 192 字节的 UTF-8 文本。")
        if any(capability not in PEER_CAPABILITIES for capability in self.instance_capabilities):
            raise ValueError("HUMAN_AGENT_INSTANCE_CAPABILITIES 包含未定义的能力类别。")
        if not math.isfinite(self.request_timeout) or not 0.05 <= self.request_timeout <= 300:
            raise ValueError("协作请求时限必须在 0.05 到 300 秒之间。")
        object.__setattr__(self, "instance_name", name)
        object.__setattr__(self, "instance_capabilities", tuple(dict.fromkeys(self.instance_capabilities)))

    @property
    def room_hash(self) -> str:
        parts = (self.mode, self.space_name, self.room_code if self.mode == "relay" else "")
        return hashlib.sha256(("human-agent:mesh:v1:" + ":".join(parts)).encode()).hexdigest()

    @classmethod
    def from_env(cls) -> PeerSpaceSettings | None:
        url = os.getenv("HUMAN_AGENT_SPACE_URL", "").strip()
        desktop = os.getenv("HUMAN_AGENT_DESKTOP") == "1"
        mode = os.getenv("HUMAN_AGENT_SPACE_MODE", "").strip() or ("redis" if url else "lan" if desktop else "disabled")
        if mode == "disabled":
            return None
        identity = os.getenv("HUMAN_AGENT_SPACE_IDENTITY_PATH", "").strip()
        return cls(
            url=url,
            mode=mode,
            room_code=os.getenv("HUMAN_AGENT_SPACE_ROOM_CODE", "").strip(),
            relay_url=os.getenv("HUMAN_AGENT_SPACE_RELAY_URL", "").strip(),
            identity_key_path=Path(identity).expanduser() if identity else None,
            lan_interfaces=tuple(
                value.strip() for value in os.getenv("HUMAN_AGENT_LAN_INTERFACES", "").split(",") if value.strip()
            ),
            request_timeout=float(os.getenv("HUMAN_AGENT_SPACE_TIMEOUT", "120")),
            instance_id=os.getenv("HUMAN_AGENT_INSTANCE_ID", "").strip(),
            space_name=os.getenv("HUMAN_AGENT_SPACE_NAME", "").strip() or "office",
            instance_name=os.getenv("HUMAN_AGENT_INSTANCE_NAME", "").strip(),
            instance_title=os.getenv("HUMAN_AGENT_INSTANCE_TITLE", "").strip(),
            instance_capabilities=tuple(
                capability.strip()
                for capability in os.getenv("HUMAN_AGENT_INSTANCE_CAPABILITIES", "").split(",")
                if capability.strip()
            ),
        )
