"""Port protocols for Stage 3 user cron schedules, memory markdown sync, and IM gateway."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from human_agent.contracts import (
    IMChannelConfig,
    MemoryFileKind,
    MemoryMarkdownDocument,
    MemorySyncResult,
    UserScheduleSpec,
)


class UserSchedulePort(Protocol):
    """CRUD and manual-trigger interface for user-configured cron schedules."""

    def list_schedules(self) -> list[UserScheduleSpec]: ...

    def get_schedule(self, schedule_id: str) -> UserScheduleSpec | None: ...

    def upsert_schedule(self, spec: UserScheduleSpec) -> UserScheduleSpec: ...

    def set_enabled(self, schedule_id: str, enabled: bool) -> UserScheduleSpec: ...

    def delete_schedule(self, schedule_id: str) -> bool: ...

    async def trigger_now(self, schedule_id: str) -> UserScheduleSpec: ...


class MemoryMarkdownPort(Protocol):
    """Bidirectional USER.md / MEMORY.md <-> Unified Memory Graph sync port."""

    def read_document(self, kind: MemoryFileKind) -> MemoryMarkdownDocument: ...

    def write_and_sync(self, kind: MemoryFileKind, content: str) -> MemorySyncResult: ...

    def export_from_memory(self, kind: MemoryFileKind) -> MemorySyncResult: ...


class IMGatewayPort(Protocol):
    """Omnichannel Feishu/Telegram webhook & outbound reply bridge port."""

    def discard_session(self, session_id: str) -> None: ...

    def list_channels(self, *, mask_secrets: bool = True) -> list[dict[str, Any]]: ...

    def upsert_channel(self, config: IMChannelConfig) -> IMChannelConfig: ...

    def delete_channel(self, channel_id: str) -> bool: ...

    async def handle_webhook(
        self,
        channel_id: str,
        headers: Mapping[str, str],
        payload: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]: ...

    async def send_message(self, channel_id: str, text: str, *, chat_id: str | None = None) -> bool: ...

    def approval_destination(self, channel_id: str) -> tuple[str, str] | None: ...

    async def send_approved(self, channel_id: str, revision: str, text: str) -> bool: ...
