"""Contracts for Stage 3 personal assistant features: user cron, memory markdown, and IM gateway."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal
from urllib.parse import urlparse

MemoryFileKind = Literal["user", "memory"]
IMChannelKind = Literal["feishu", "telegram"]
SECRET_MASK = "******"


def _mask_webhook_url(url: str) -> str:
    raw = url.strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        return SECRET_MASK
    parts = [p for p in parsed.path.split("/") if p]
    if not parts:
        return f"{parsed.scheme}://{parsed.netloc}/"
    masked_tail = (parts[-1][:4] + "****") if len(parts[-1]) > 4 else SECRET_MASK
    prefix = "/".join(parts[:-1])
    path = f"/{prefix}/{masked_tail}" if prefix else f"/{masked_tail}"
    return f"{parsed.scheme}://{parsed.netloc}{path}"


@dataclass(slots=True)
class UserScheduleSpec:
    """User-defined recurring cron task stored durably and executed through NerveBus."""

    schedule_id: str
    name: str
    prompt: str
    cron_expr: str
    timezone: str = "Asia/Shanghai"
    session_id: str | None = None
    enabled: bool = True
    deliver_to_im: bool = False
    created_at: str = ""
    updated_at: str = ""
    last_run_at: str | None = None
    last_status: str | None = None
    last_error: str | None = None
    run_count: int = 0
    next_run_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> UserScheduleSpec:
        return cls(
            schedule_id=str(raw.get("schedule_id") or "").strip(),
            name=str(raw.get("name") or "").strip(),
            prompt=str(raw.get("prompt") or "").strip(),
            cron_expr=str(raw.get("cron_expr") or "").strip(),
            timezone=str(raw.get("timezone") or "Asia/Shanghai").strip(),
            session_id=str(raw["session_id"]).strip() if raw.get("session_id") else None,
            enabled=bool(raw.get("enabled", True)),
            deliver_to_im=bool(raw.get("deliver_to_im", False)),
            created_at=str(raw.get("created_at") or ""),
            updated_at=str(raw.get("updated_at") or ""),
            last_run_at=str(raw["last_run_at"]) if raw.get("last_run_at") else None,
            last_status=str(raw["last_status"]) if raw.get("last_status") else None,
            last_error=str(raw["last_error"]) if raw.get("last_error") else None,
            run_count=int(raw.get("run_count") or 0),
            next_run_at=str(raw["next_run_at"]) if raw.get("next_run_at") else None,
        )


@dataclass(slots=True)
class MemoryMarkdownDocument:
    """Human-editable USER.md or MEMORY.md document snapshot."""

    kind: MemoryFileKind
    path: str
    content: str
    updated_at: str
    synced_facts: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class MemorySyncResult:
    """Result returned after bidirectional Markdown <-> Unified Memory Graph sync."""

    kind: MemoryFileKind
    path: str
    imported_count: int
    exported_count: int
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class IMChannelConfig:
    """Configured Feishu or Telegram webhook/bot gateway channel."""

    channel_id: str
    kind: IMChannelKind
    display_name: str
    enabled: bool = True
    webhook_url: str = ""
    bot_token: str = ""
    verification_token: str = ""
    signing_secret: str = ""
    default_chat_id: str = ""
    allowed_sender_ids: list[str] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    bot_mention_id: str = ""

    def to_dict(self, *, mask_secrets: bool = False) -> dict[str, Any]:
        payload = asdict(self)
        if mask_secrets:
            for field_name in ("bot_token", "verification_token", "signing_secret"):
                if payload[field_name]:
                    payload[field_name] = SECRET_MASK
            if payload["webhook_url"]:
                payload["webhook_url"] = _mask_webhook_url(str(payload["webhook_url"]))
        return payload

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> IMChannelConfig:
        kind_raw = str(raw.get("kind") or "feishu").strip().lower()
        kind: IMChannelKind = "telegram" if kind_raw == "telegram" else "feishu"
        senders = [
            str(item).strip()
            for item in (raw.get("allowed_sender_ids") or [])
            if str(item).strip()
        ]
        return cls(
            channel_id=str(raw.get("channel_id") or "").strip(),
            kind=kind,
            display_name=str(raw.get("display_name") or "").strip(),
            enabled=bool(raw.get("enabled", True)),
            webhook_url=str(raw.get("webhook_url") or "").strip(),
            bot_token=str(raw.get("bot_token") or "").strip(),
            verification_token=str(raw.get("verification_token") or "").strip(),
            signing_secret=str(raw.get("signing_secret") or "").strip(),
            default_chat_id=str(raw.get("default_chat_id") or "").strip(),
            allowed_sender_ids=list(dict.fromkeys(senders)),
            created_at=str(raw.get("created_at") or ""),
            updated_at=str(raw.get("updated_at") or ""),
            bot_mention_id=str(raw.get("bot_mention_id") or "").strip().lstrip("@")[:120],
        )


@dataclass(slots=True)
class IMInboundMessage:
    """Normalized inbound message accepted from an external IM webhook."""

    channel_id: str
    kind: IMChannelKind
    sender_id: str
    chat_id: str
    message_id: str
    text: str
    session_id: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
