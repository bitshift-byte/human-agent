"""Contracts for external MCP server configuration, tool discovery, and status."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from .graph_models import utc_now_iso

MCPTransportKind = Literal["stdio", "streamable_http"]
_SENSITIVE_KEY_TOKENS = ("authorization", "token", "key", "secret", "password", "cookie")


def _is_sensitive_name(name: str) -> bool:
    folded = name.casefold()
    return any(tok in folded for tok in _SENSITIVE_KEY_TOKENS)


def _mask_mapping(values: dict[str, str]) -> dict[str, str]:
    masked: dict[str, str] = {}
    for k, v in values.items():
        if _is_sensitive_name(k) and v:
            masked[k] = "******"
        else:
            masked[k] = v
    return masked


@dataclass(slots=True)
class MCPServerConfig:
    server_id: str
    display_name: str
    transport: MCPTransportKind = "stdio"
    enabled: bool = True
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    read_only_tools: list[str] = field(default_factory=list)
    timeout_sec: float = 30.0
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)

    def to_dict(self, *, mask_secrets: bool = False) -> dict[str, Any]:
        data = asdict(self)
        if mask_secrets:
            data["headers"] = _mask_mapping(self.headers)
            data["env"] = _mask_mapping(self.env)
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> MCPServerConfig:
        now = utc_now_iso()
        return cls(
            server_id=str(raw.get("server_id", "")).strip(),
            display_name=str(raw.get("display_name", "")).strip() or str(raw.get("server_id", "")).strip(),
            transport="streamable_http" if raw.get("transport") == "streamable_http" else "stdio",
            enabled=bool(raw.get("enabled", True)),
            command=str(raw.get("command", "")).strip(),
            args=[str(x) for x in raw.get("args", ()) if str(x)],
            env={str(k): str(v) for k, v in dict(raw.get("env") or {}).items()},
            url=str(raw.get("url", "")).strip(),
            headers={str(k): str(v) for k, v in dict(raw.get("headers") or {}).items()},
            read_only_tools=[str(x).strip() for x in raw.get("read_only_tools", ()) if str(x).strip()],
            timeout_sec=max(2.0, min(120.0, float(raw.get("timeout_sec", 30.0)))),
            created_at=str(raw.get("created_at") or now),
            updated_at=str(raw.get("updated_at") or now),
        )


@dataclass(slots=True)
class MCPToolDescriptor:
    server_id: str
    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    read_only: bool = False
    destructive: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MCPServerStatus:
    server_id: str
    display_name: str
    transport: MCPTransportKind
    enabled: bool
    connected: bool
    tool_count: int
    tools: list[MCPToolDescriptor] = field(default_factory=list)
    last_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "server_id": self.server_id,
            "display_name": self.display_name,
            "transport": self.transport,
            "enabled": self.enabled,
            "connected": self.connected,
            "tool_count": self.tool_count,
            "tools": [tool.to_dict() for tool in self.tools],
            "last_error": self.last_error,
        }
