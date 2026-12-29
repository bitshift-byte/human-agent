"""Atomic JSON store for Feishu/Telegram IM gateway channels."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any
from urllib.parse import urlparse

from human_agent.contracts import SECRET_MASK, IMChannelConfig, utc_now_iso

_CHANNEL_ID_FIRST = frozenset("abcdefghijklmnopqrstuvwxyz0123456789")
_CHANNEL_ID_REST = _CHANNEL_ID_FIRST | frozenset("_-")


def _is_valid_channel_id(value: str) -> bool:
    return (
        1 <= len(value) <= 48
        and value[0] in _CHANNEL_ID_FIRST
        and all(ch in _CHANNEL_ID_REST for ch in value[1:])
    )


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete_on_close=False,
    ) as tmp:
        tmp.write(text)
        tmp.flush()
        os.fsync(tmp.fileno())
        tmp.close()
        os.replace(tmp.name, path)


class JSONIMChannelStore:
    """Thread-safe JSON config store for configured IM channels."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.RLock()

    def _load(self) -> dict[str, Any]:
        if not self._path.is_file():
            return {"version": 1, "channels": []}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            return {"version": 1, "channels": []}
        if not isinstance(raw, dict):
            return {"version": 1, "channels": []}
        return {"version": 1, "channels": list(raw.get("channels") or [])}

    def list_channels(self) -> list[IMChannelConfig]:
        with self._lock:
            state = self._load()
            out: list[IMChannelConfig] = []
            for raw in state["channels"]:
                if not isinstance(raw, dict):
                    continue
                try:
                    item = IMChannelConfig.from_dict(raw)
                    if item.channel_id:
                        out.append(item)
                except (TypeError, ValueError):
                    continue
            out.sort(key=lambda c: c.channel_id)
            return out

    def get_channel(self, channel_id: str) -> IMChannelConfig | None:
        clean = channel_id.strip()
        for ch in self.list_channels():
            if ch.channel_id == clean:
                return ch
        return None

    def upsert_channel(self, config: IMChannelConfig) -> IMChannelConfig:
        cid = config.channel_id.strip().lower()
        if not _is_valid_channel_id(cid):
            raise ValueError("IM 渠道编号仅支持 1-48 位小写字母、数字、下划线或连字符，且须以字母或数字开头。")
        name = config.display_name.strip()[:80] or cid
        if config.webhook_url:
            parsed = urlparse(config.webhook_url)
            if parsed.scheme not in ("https", "http") or not parsed.netloc:
                raise ValueError("Webhook URL 必须是有效的 http(s) 地址。")

        now = utc_now_iso()
        with self._lock:
            state = self._load()
            prev: IMChannelConfig | None = None
            remaining: list[dict[str, Any]] = []
            for raw in state["channels"]:
                if isinstance(raw, dict) and raw.get("channel_id") == cid:
                    prev = IMChannelConfig.from_dict(raw)
                else:
                    remaining.append(raw)

            bot_token = prev.bot_token if (prev and config.bot_token == SECRET_MASK) else config.bot_token
            verif = prev.verification_token if (prev and config.verification_token == SECRET_MASK) else config.verification_token
            secret = prev.signing_secret if (prev and config.signing_secret == SECRET_MASK) else config.signing_secret
            webhook = prev.webhook_url if (prev and config.webhook_url.endswith("****")) else config.webhook_url

            saved = IMChannelConfig(
                channel_id=cid,
                bot_mention_id=config.bot_mention_id,
                kind=config.kind,
                display_name=name,
                enabled=bool(config.enabled),
                webhook_url=webhook,
                bot_token=bot_token,
                verification_token=verif,
                signing_secret=secret,
                default_chat_id=config.default_chat_id.strip(),
                allowed_sender_ids=list(config.allowed_sender_ids),
                created_at=prev.created_at if (prev and prev.created_at) else now,
                updated_at=now,
            )
            remaining.append(saved.to_dict(mask_secrets=False))
            state["channels"] = remaining
            _atomic_write_json(self._path, state)
            return saved

    def delete_channel(self, channel_id: str) -> bool:
        clean = channel_id.strip()
        with self._lock:
            state = self._load()
            before = len(state["channels"])
            state["channels"] = [
                raw for raw in state["channels"]
                if not (isinstance(raw, dict) and raw.get("channel_id") == clean)
            ]
            if len(state["channels"]) == before:
                return False
            _atomic_write_json(self._path, state)
            return True
