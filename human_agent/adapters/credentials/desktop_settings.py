"""Validate and persist desktop options, keeping credentials in the OS store."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from typing import Any
from urllib.parse import urlsplit

from human_agent.contracts import DesktopRuntimeConfig
from human_agent.ports import CredentialStore, CredentialStoreError

_FIELDS = frozenset(DesktopRuntimeConfig.__dataclass_fields__)
_SECRETS = {"api_key", "room_code"}
_LOCAL = {"localhost", "127.0.0.1", "::1"}
_ROOM_CODE_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
)


def _is_valid_room_code(room: str) -> bool:
    return 6 <= len(room) <= 64 and all(ch in _ROOM_CODE_CHARS for ch in room)


def _url(value: str, *, relay: bool = False) -> str:
    url = urlsplit(value)
    tls, local_scheme = ("wss", "ws") if relay else ("https", "http")
    if ((url.scheme != tls and not (url.scheme == local_scheme and url.hostname in _LOCAL))
            or not url.hostname or url.port == 0 or url.username is not None or url.password is not None
            or url.query or url.fragment):
        label = "中继地址" if relay else "模型网关"
        raise ValueError(f"{label}需要安全协议地址。明文连接仅支持本机回环地址。")
    return value.rstrip("/")


def _credential_slot(label: str, address: str) -> str:
    url = urlsplit(address)
    port = url.port or (443 if url.scheme in {"https", "wss"} else 80)
    origin = json.dumps([url.scheme, url.hostname, port], separators=(",", ":")).encode()
    return f"{label}:{hashlib.sha256(origin).hexdigest()[:32]}"


class RuntimeSettingsStore:
    def __init__(self, path: Path, credentials: CredentialStore, *, installed_app: Path | None = None) -> None:
        self._path = path
        self._credentials = credentials
        self._installed_app = installed_app.resolve() if installed_app is not None else None
        self._lock = RLock()

    def _config(self) -> DesktopRuntimeConfig:
        if self._path.is_symlink():
            raise ValueError("桌面配置文件不能是符号链接。")
        if not self._path.is_file():
            return DesktopRuntimeConfig(model="")
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError
            fields = {name: value for name, value in data.items() if name in _FIELDS}
            if not all(isinstance(value, str) for value in fields.values()):
                raise ValueError
            return DesktopRuntimeConfig(**fields)
        except (OSError, ValueError) as exc:
            raise ValueError("桌面配置无法读取，请检查应用数据目录中的 settings.json。") from exc

    def _get_secret(self, key: str) -> str | None:
        try:
            return self._credentials.get(key)
        except CredentialStoreError:
            return None

    def active(self) -> tuple[DesktopRuntimeConfig, str | None, str | None]:
        with self._lock:
            config = self._config()
            key = self._get_secret(_credential_slot("api-key", config.base_url)) if config.model else None
            room = self._get_secret(_credential_slot("room-code", config.relay_url)) if config.relay_url else None
            return config, key, room

    @staticmethod
    def is_local_model(config: DesktopRuntimeConfig) -> bool:
        return bool(config.model) and urlsplit(config.base_url).hostname in _LOCAL

    def read_public(self) -> dict[str, Any]:
        config, key, room = self.active()
        return {
            **asdict(config), "configured": self.configured_workspace(config) is not None,
            "api_key_configured": bool(key), "api_key_masked": "••••••••" if key else "",
            "room_code_configured": bool(room),
        }

    def configured_workspace(self, config: DesktopRuntimeConfig) -> Path | None:
        try:
            return self._workspace(config.workspace)
        except (OSError, ValueError):
            return None

    def _workspace(self, value: str) -> Path:
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError("请选择存在的工作区文件夹。")
        workspace = path.resolve()
        if not workspace.is_dir():
            raise ValueError("请选择存在的工作区文件夹。")
        protected = [self._path.parent.resolve()]
        if self._installed_app:
            protected.append(self._installed_app)
        if any(folder.is_relative_to(workspace) or workspace.is_relative_to(folder) for folder in protected):
            raise ValueError("请选择与程序数据和安装目录分开的项目文件夹。")
        return workspace

    def _write_config(self, config: DesktopRuntimeConfig) -> None:
        with NamedTemporaryFile(mode="w", dir=self._path.parent, encoding="utf-8", delete=False) as stream:
            temp = Path(stream.name)
            try:
                json.dump(asdict(config), stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
                stream.close()
                os.replace(temp, self._path)
            finally:
                temp.unlink(missing_ok=True)

    def save(self, changes: dict[str, Any]) -> dict[str, Any]:
        if set(changes) - (_FIELDS | _SECRETS | {"clear_api_key"}):
            raise ValueError("存在未识别的设置字段。")
        clear_key = changes.get("clear_api_key", False)
        if type(clear_key) is not bool:
            raise ValueError("API Key 清除选项无效。")
        with self._lock:
            before = self._config()
            fields = asdict(before)
            # Workspace-only setup leaves the model empty and any keyring entries untouched.
            configure_model = clear_key or not {"base_url", "model", "api_key"}.isdisjoint(changes)
            if configure_model and not before.model:
                fields["model"] = DesktopRuntimeConfig().model
            for name in _FIELDS & changes.keys():
                value = changes[name]
                if not isinstance(value, str) or len(value) > 4096 or any(ord(char) < 32 for char in value):
                    raise ValueError("设置字段包含无效文本。")
                fields[name] = value.strip()
            fields["base_url"] = _url(fields["base_url"])
            fields["workspace"] = str(self._workspace(fields["workspace"]))
            if configure_model and (not fields["model"] or len(fields["model"]) > 192):
                raise ValueError("请输入有效的模型名称。")
            if fields["sandbox"] not in {"auto", "native", "microvm", "docker"}:
                raise ValueError("请选择有效的沙箱模式。")
            if fields["peer_mode"] not in {"disabled", "lan", "relay"}:
                raise ValueError("桌面协作模式请选择关闭、局域网或中继。")
            if fields["relay_url"] or fields["peer_mode"] == "relay":
                fields["relay_url"] = _url(fields["relay_url"], relay=True)

            previous: dict[str, str | None] = {}
            secrets = {}
            for field in _SECRETS & changes.keys():
                value = changes[field]
                if (not isinstance(value, str) or len(value) > 8192
                        or any(ord(char) < 33 or ord(char) == 127 for char in value)):
                    raise ValueError("凭据包含无效字符。")
                if value:
                    secrets[field] = value
            config = DesktopRuntimeConfig(**fields)
            updates: dict[str, str | None] = {}
            if configure_model:
                before_slot = _credential_slot("api-key", before.base_url)
                key_slot = _credential_slot("api-key", config.base_url)
                if clear_key:
                    updates[before_slot] = updates[key_slot] = None
                elif "api_key" in secrets:
                    updates[key_slot] = secrets["api_key"]
                else:
                    if before.model and key_slot != before_slot and self._get_secret(before_slot):
                        raise ValueError("模型服务地址已变更，请输入对应密钥或清除旧密钥。")
                    if not self.is_local_model(config) and not (before.model and self._get_secret(key_slot)):
                        raise ValueError("云端模型需要 API Key。")
            if config.peer_mode == "relay":
                room_slot = _credential_slot("room-code", config.relay_url)
                if "room_code" in secrets:
                    updates[room_slot] = secrets["room_code"]
                room = updates.get(room_slot) or self._get_secret(room_slot) or ""
                if not _is_valid_room_code(room):
                    raise ValueError("请输入 6 至 64 位的中继房间码。")

            applied = []
            try:
                for name, value in updates.items():
                    previous[name] = self._credentials.get(name)
                    self._credentials.set(name, value)
                    applied.append(name)
                self._write_config(config)
            except (OSError, CredentialStoreError):
                for name in reversed(applied):
                    self._credentials.set(name, previous[name])
                raise
            return {**self.read_public(), "restart_required": True}
