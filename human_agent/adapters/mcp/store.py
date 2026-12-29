"""Atomic JSON store for external MCP server configurations."""

from __future__ import annotations

import json
import os
from pathlib import Path
from threading import RLock
from urllib.parse import urlsplit

from human_agent.contracts import MCPServerConfig, utc_now_iso

_LOWER_ALPHA = frozenset("abcdefghijklmnopqrstuvwxyz")
_SERVER_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_-")


def _is_valid_server_id(sid: str) -> bool:
    return (
        1 <= len(sid) <= 48
        and sid[0] in _LOWER_ALPHA
        and all(ch in _SERVER_ID_CHARS for ch in sid[1:])
    )


def validate_server_config(config: MCPServerConfig) -> MCPServerConfig:
    sid = config.server_id.strip()
    if not _is_valid_server_id(sid):
        raise ValueError("MCP 服务 ID 须以小写字母开头，仅含小写字母、数字、下划线或连字符（1~48 位）。")
    if "\0" in config.display_name or not config.display_name.strip():
        raise ValueError("MCP 服务显示名称不能为空。")
    if config.transport == "stdio":
        if not config.command.strip() or "\0" in config.command:
            raise ValueError("stdio 传输必须提供有效的可执行命令。")
        if any("\0" in arg for arg in config.args):
            raise ValueError("命令参数包含非法空字符。")
    elif config.transport == "streamable_http":
        parsed = urlsplit(config.url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or "\0" in config.url:
            raise ValueError("streamable_http 传输必须提供有效的 http:// 或 https:// 地址。")
    else:
        raise ValueError("不支持的 MCP 传输类型。")
    return config


class JSONMCPConfigStore:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = RLock()

    def _read_raw(self) -> dict[str, dict]:
        if not self._path.is_file():
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        servers = data.get("servers") if isinstance(data, dict) else None
        if not isinstance(servers, dict):
            return {}
        return {str(k): v for k, v in servers.items() if isinstance(v, dict)}

    def _write_raw(self, servers: dict[str, dict]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(".json.tmp")
        payload = json.dumps({"servers": servers}, ensure_ascii=False, indent=2) + "\n"
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self._path)

    def list_servers(self) -> list[MCPServerConfig]:
        with self._lock:
            rows = self._read_raw()
        items = [MCPServerConfig.from_dict(raw) for raw in rows.values()]
        items.sort(key=lambda item: item.server_id)
        return items

    def get_server(self, server_id: str) -> MCPServerConfig | None:
        with self._lock:
            raw = self._read_raw().get(server_id)
        return MCPServerConfig.from_dict(raw) if raw else None

    def upsert_server(self, config: MCPServerConfig) -> MCPServerConfig:
        validated = validate_server_config(config)
        now = utc_now_iso()
        with self._lock:
            rows = self._read_raw()
            existing = rows.get(validated.server_id)
            created_at = str(existing.get("created_at") or now) if existing else (validated.created_at or now)
            stored = MCPServerConfig(
                server_id=validated.server_id,
                display_name=validated.display_name.strip(),
                transport=validated.transport,
                enabled=validated.enabled,
                command=validated.command.strip(),
                args=list(validated.args),
                env=dict(validated.env),
                url=validated.url.strip(),
                headers=dict(validated.headers),
                read_only_tools=list(dict.fromkeys(validated.read_only_tools)),
                timeout_sec=validated.timeout_sec,
                created_at=created_at,
                updated_at=now,
            )
            rows[stored.server_id] = stored.to_dict(mask_secrets=False)
            self._write_raw(rows)
            return stored

    def delete_server(self, server_id: str) -> bool:
        with self._lock:
            rows = self._read_raw()
            if server_id not in rows:
                return False
            del rows[server_id]
            self._write_raw(rows)
            return True
