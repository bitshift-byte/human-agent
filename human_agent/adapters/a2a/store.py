"""Atomic JSON store for A2A client peer configurations and local A2A server settings."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Any
from urllib.parse import urlsplit

from human_agent.contracts import (
    SECRET_MASK,
    A2APeerConfig,
    A2AServerConfig,
    is_valid_peer_capability,
    utc_now_iso,
)

_AGENT_FIRST = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")
_AGENT_REST = _AGENT_FIRST | frozenset("_.-")
_HEADER_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-")


def _is_valid_agent_id(value: str) -> bool:
    return 1 <= len(value) <= 48 and value[0] in _AGENT_FIRST and all(ch in _AGENT_REST for ch in value[1:])


def _is_valid_header_name(value: str) -> bool:
    return 1 <= len(value) <= 64 and all(ch in _HEADER_CHARS for ch in value)


def validate_http_url(value: str, *, field_name: str = "地址", allow_empty: bool = False) -> str:
    cleaned = value.strip()
    if not cleaned:
        if allow_empty:
            return ""
        raise ValueError(f"{field_name}不能为空。")
    if len(cleaned) > 2048 or any(ord(ch) < 32 or ch.isspace() for ch in cleaned):
        raise ValueError(f"{field_name}包含无效字符或空白。")
    parsed = urlsplit(cleaned)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.port == 0
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ValueError(f"{field_name}必须是有效的 http:// 或 https:// 地址。")
    return cleaned.rstrip("/")


def normalize_agent_id(raw_id: str, fallback_seed: str) -> str:
    chars: list[str] = []
    prev_dash = False
    for ch in raw_id.strip().lower():
        if ch in _AGENT_REST:
            chars.append(ch)
            prev_dash = False
        elif not prev_dash:
            chars.append("-")
            prev_dash = True
    candidate = "".join(chars).strip("-.")[:48]
    if _is_valid_agent_id(candidate):
        return candidate
    digest = hashlib.sha256(fallback_seed.encode("utf-8")).hexdigest()[:12]
    return f"a2a-{digest}"


class A2AConfigStore:
    """Persist A2A remote peer directory and local A2A server exposure settings."""

    def __init__(self, path: Path, *, default_server_name: str = "Human Agent") -> None:
        self._path = Path(path)
        self._default_server_name = default_server_name.strip()[:192] or "Human Agent"
        self._lock = RLock()

    def _read_raw(self) -> dict[str, Any]:
        if self._path.is_symlink():
            raise ValueError("A2A 配置文件不能是符号链接。")
        if not self._path.is_file():
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_raw(self, payload: dict[str, Any]) -> None:
        if self._path.is_symlink():
            raise ValueError("A2A 配置文件不能是符号链接。")
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", dir=self._path.parent, encoding="utf-8", delete=False) as stream:
            tmp = Path(stream.name)
            try:
                json.dump(payload, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
                os.chmod(tmp, 0o600)
                stream.close()
                os.replace(tmp, self._path)
            finally:
                tmp.unlink(missing_ok=True)

    def get_server_config(self) -> A2AServerConfig:
        with self._lock:
            raw = self._read_raw()
            server_raw = raw.get("server")
            if isinstance(server_raw, dict):
                cfg = A2AServerConfig.from_dict(server_raw)
                if not str(server_raw.get("name") or "").strip():
                    cfg.name = self._default_server_name
                return cfg
            return A2AServerConfig(name=self._default_server_name)

    def update_server_config(self, changes: dict[str, Any]) -> A2AServerConfig:
        if not isinstance(changes, dict):
            raise ValueError("A2A 服务配置必须是 JSON 对象。")
        with self._lock:
            raw = self._read_raw()
            current = self.get_server_config()
            enabled = bool(changes["enabled"]) if "enabled" in changes else current.enabled
            name = str(changes["name"]).strip()[:192] if "name" in changes else current.name
            if not name:
                name = self._default_server_name
            description = (
                str(changes["description"]).strip()[:600]
                if "description" in changes
                else current.description
            )
            public_url = (
                validate_http_url(str(changes["public_url"]), field_name="对外访问地址", allow_empty=True)
                if "public_url" in changes
                else current.public_url
            )
            require_auth = bool(changes["require_auth"]) if "require_auth" in changes else current.require_auth

            if changes.get("regenerate_token") is True:
                auth_token = secrets.token_urlsafe(24)
            elif "auth_token" in changes and isinstance(changes["auth_token"], str):
                provided = changes["auth_token"].strip()
                if provided == SECRET_MASK:
                    auth_token = current.auth_token
                elif provided and (len(provided) < 8 or len(provided) > 256 or any(ord(c) < 33 for c in provided)):
                    raise ValueError("鉴权令牌长度须在 8 到 256 之间且不含空白字符。")
                else:
                    auth_token = provided
            else:
                auth_token = current.auth_token

            if enabled and require_auth and not auth_token:
                auth_token = secrets.token_urlsafe(24)

            if "capabilities" in changes:
                raw_caps = changes["capabilities"]
                if not isinstance(raw_caps, list):
                    raise ValueError("暴露能力列表必须是数组。")
                capabilities = [
                    str(item).strip()
                    for item in raw_caps
                    if isinstance(item, str) and is_valid_peer_capability(item.strip())
                ]
                capabilities = list(dict.fromkeys(capabilities)) or ["research"]
            else:
                capabilities = list(current.capabilities)

            if "inbound_mode" in changes:
                raw_mode = str(changes["inbound_mode"] or "auto").strip().lower()
                if raw_mode not in {"auto", "approve"}:
                    raise ValueError("入站模式仅支持 auto 或 approve。")
                inbound_mode = raw_mode
            else:
                inbound_mode = current.inbound_mode

            updated = A2AServerConfig(
                enabled=enabled,
                name=name,
                description=description,
                public_url=public_url,
                require_auth=require_auth,
                auth_token=auth_token,
                capabilities=capabilities,
                paired_tokens=dict(current.paired_tokens),
                inbound_mode=inbound_mode,  # type: ignore[arg-type]
            )
            raw["server"] = updated.to_dict(mask_secrets=False)
            self._write_raw(raw)
            return updated

    def issue_paired_token(self, peer_agent_id: str) -> str:
        """Issue and persist a dedicated Bearer token for one paired peer."""
        peer_key = normalize_agent_id(peer_agent_id, peer_agent_id)
        token = secrets.token_urlsafe(24)
        with self._lock:
            raw = self._read_raw()
            current = self.get_server_config()
            current.paired_tokens[peer_key] = token
            raw["server"] = current.to_dict(mask_secrets=False)
            self._write_raw(raw)
        return token

    def revoke_paired_token(self, peer_agent_id: str) -> bool:
        with self._lock:
            raw = self._read_raw()
            current = self.get_server_config()
            if peer_agent_id not in current.paired_tokens:
                return False
            current.paired_tokens.pop(peer_agent_id, None)
            raw["server"] = current.to_dict(mask_secrets=False)
            self._write_raw(raw)
            return True

    def list_agents(self) -> list[A2APeerConfig]:
        with self._lock:
            raw = self._read_raw()
            agents_raw = raw.get("agents")
            if not isinstance(agents_raw, dict):
                return []
            items = [A2APeerConfig.from_dict(item) for item in agents_raw.values() if isinstance(item, dict)]
        items.sort(key=lambda item: item.agent_id)
        return items

    def get_agent(self, agent_id: str) -> A2APeerConfig | None:
        with self._lock:
            raw = self._read_raw()
            agents_raw = raw.get("agents")
            if not isinstance(agents_raw, dict):
                return None
            item = agents_raw.get(agent_id)
            return A2APeerConfig.from_dict(item) if isinstance(item, dict) else None

    def upsert_agent(self, payload: dict[str, Any]) -> A2APeerConfig:
        if not isinstance(payload, dict):
            raise ValueError("A2A 同伴配置必须是 JSON 对象。")
        url = validate_http_url(str(payload.get("url") or ""), field_name="A2A Agent 地址")
        card_url = validate_http_url(str(payload.get("card_url") or ""), field_name="AgentCard 地址", allow_empty=True)
        raw_id = str(payload.get("agent_id") or "").strip()
        agent_id = normalize_agent_id(raw_id, url)

        auth_type = str(payload.get("auth_type") or "none").strip().lower()
        if auth_type not in {"none", "bearer", "api_key"}:
            raise ValueError("鉴权方式仅支持 none、bearer 或 api_key。")
        auth_header = str(payload.get("auth_header") or "X-API-Key").strip() or "X-API-Key"
        if not _is_valid_header_name(auth_header):
            raise ValueError("自定义鉴权 Header 名称无效。")
        timeout_sec = float(payload.get("timeout_sec", 60.0) or 60.0)
        if not 3.0 <= timeout_sec <= 300.0:
            raise ValueError("请求超时时间必须在 3 到 300 秒之间。")

        now = utc_now_iso()
        with self._lock:
            raw = self._read_raw()
            agents_raw = raw.get("agents") if isinstance(raw.get("agents"), dict) else {}
            existing_raw = agents_raw.get(agent_id)
            existing = A2APeerConfig.from_dict(existing_raw) if isinstance(existing_raw, dict) else None

            if payload.get("clear_auth_secret") is True:
                secret = ""
            elif "auth_secret" in payload and isinstance(payload["auth_secret"], str):
                provided = payload["auth_secret"].strip()
                if provided == SECRET_MASK:
                    secret = existing.auth_secret if existing else ""
                elif provided:
                    if len(provided) > 4096 or any(ord(c) < 32 for c in provided):
                        raise ValueError("鉴权密钥包含无效字符。")
                    secret = provided
                else:
                    secret = existing.auth_secret if existing else ""
            else:
                secret = existing.auth_secret if existing else ""

            if auth_type == "none":
                secret = ""

            display_name = str(payload.get("display_name") or "").strip()[:192]
            if not display_name and existing:
                display_name = existing.display_name

            enabled = bool(payload.get("enabled", existing.enabled if existing else True))
            cached_card = (
                dict(payload["cached_card"])
                if isinstance(payload.get("cached_card"), dict)
                else (existing.cached_card if existing else None)
            )
            last_synced_at = str(payload.get("last_synced_at") or (existing.last_synced_at if existing else ""))
            last_error = str(payload.get("last_error") if "last_error" in payload else (existing.last_error if existing else ""))

            stored = A2APeerConfig(
                agent_id=agent_id,
                url=url,
                card_url=card_url,
                display_name=display_name,
                enabled=enabled,
                auth_type=auth_type,  # type: ignore[arg-type]
                auth_header=auth_header,
                auth_secret=secret,
                timeout_sec=timeout_sec,
                cached_card=cached_card,
                last_synced_at=last_synced_at,
                last_error=last_error,
                created_at=existing.created_at if existing and existing.created_at else now,
                updated_at=now,
            )
            agents_raw[agent_id] = stored.to_dict(mask_secrets=False)
            raw["agents"] = agents_raw
            self._write_raw(raw)
            return stored

    def save_sync_result(
        self, agent_id: str, *, cached_card: dict[str, Any] | None, display_name: str = "", error: str = "",
    ) -> A2APeerConfig | None:
        now = utc_now_iso()
        with self._lock:
            raw = self._read_raw()
            agents_raw = raw.get("agents")
            if not isinstance(agents_raw, dict) or agent_id not in agents_raw:
                return None
            current = A2APeerConfig.from_dict(agents_raw[agent_id])
            if cached_card is not None:
                current.cached_card = cached_card
                current.last_synced_at = now
                if not current.display_name and display_name:
                    current.display_name = display_name[:192]
            current.last_error = error[:400]
            current.updated_at = now
            agents_raw[agent_id] = current.to_dict(mask_secrets=False)
            raw["agents"] = agents_raw
            self._write_raw(raw)
            return current

    def rename_agent(self, agent_id: str, display_name: str) -> A2APeerConfig:
        clean_name = display_name.strip()[:120]
        if not clean_name:
            raise ValueError("备注名不能为空。")
        with self._lock:
            raw = self._read_raw()
            agents_raw = raw.get("agents")
            if not isinstance(agents_raw, dict) or agent_id not in agents_raw:
                raise KeyError(f"未找到指定的外部 A2A 同伴：{agent_id}")
            item = A2APeerConfig.from_dict(agents_raw[agent_id])
            item.display_name = clean_name
            item.updated_at = utc_now_iso()
            agents_raw[agent_id] = item.to_dict(mask_secrets=False)
            raw["agents"] = agents_raw
            self._write_raw(raw)
            return item

    def delete_agent(self, agent_id: str) -> bool:
        with self._lock:
            raw = self._read_raw()
            agents_raw = raw.get("agents")
            if not isinstance(agents_raw, dict) or agent_id not in agents_raw:
                return False
            del agents_raw[agent_id]
            raw["agents"] = agents_raw
            self._write_raw(raw)
            return True
