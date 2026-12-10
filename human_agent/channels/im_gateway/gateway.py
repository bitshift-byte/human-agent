"""Omnichannel IM gateway for Feishu and Telegram webhooks & outbound notifications."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import time
from collections import deque
from collections.abc import Callable, Mapping
from typing import Any
from uuid import uuid4

import httpx

from human_agent.contracts import (
    ChatTurn,
    EventKind,
    IMChannelConfig,
    NeuralEvent,
    SignalLamp,
)
from human_agent.core.bus import NerveBus
from human_agent.ports import ConversationStore

from .store import JSONIMChannelStore

_LOG = logging.getLogger(__name__)
_MAX_OUTBOUND_CHARS = 3500


def compute_feishu_signature(secret: str, timestamp: str) -> str:
    """Compute Feishu custom bot webhook HMAC-SHA256 Base64 signature."""
    string_to_sign = f"{timestamp}\n{secret}".encode("utf-8")
    digest = hmac.new(string_to_sign, digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


class IMChannelGateway:
    """Bridges inbound Feishu/Telegram messages to NerveBus and relays BRAIN_REPLY/SPINAL_HOLD outbound."""

    def __init__(
        self,
        *,
        store: JSONIMChannelStore,
        bus: NerveBus,
        conversations: ConversationStore | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._store = store
        self._bus = bus
        self._conversations = conversations
        self._http_transport = http_transport
        self._seen_messages: deque[str] = deque(maxlen=512)
        self._session_targets: dict[str, tuple[str, str]] = {}
        self._broadcast_sessions: set[str] = set()
        self._unsub_tap: Callable[[], None] | None = None
        self._outbound_tasks: set[asyncio.Task[Any]] = set()
        self._stopping = False

    def start(self) -> None:
        if self._unsub_tap is not None:
            return
        self._stopping = False
        self._unsub_tap = self._bus.tap(self._on_bus_event)

    async def stop(self) -> None:
        self._stopping = True
        if self._unsub_tap is not None:
            self._unsub_tap()
            self._unsub_tap = None
        if self._outbound_tasks:
            tasks = list(self._outbound_tasks)
            await asyncio.gather(*tasks, return_exceptions=True)

    def list_channels(self, *, mask_secrets: bool = True) -> list[dict[str, Any]]:
        return [ch.to_dict(mask_secrets=mask_secrets) for ch in self._store.list_channels()]

    def upsert_channel(self, config: IMChannelConfig) -> IMChannelConfig:
        return self._store.upsert_channel(config)

    def delete_channel(self, channel_id: str) -> bool:
        return self._store.delete_channel(channel_id)

    def _spawn(self, coro: Any) -> None:
        if self._stopping:
            coro.close()
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return
        task = loop.create_task(coro)
        self._outbound_tasks.add(task)
        task.add_done_callback(self._outbound_tasks.discard)

    def _on_bus_event(self, event: NeuralEvent) -> None:
        payload = event.payload
        if event.kind == EventKind.USER_MESSAGE:
            if payload.get("deliver_to_im") and payload.get("session_id"):
                self._broadcast_sessions.add(str(payload["session_id"]))
            return

        session_id = str(payload.get("session_id") or "")
        if not session_id:
            return

        if event.kind == EventKind.BRAIN_REPLY:
            text = str(payload.get("text") or "").strip()
            if not text:
                return
            target = self._session_targets.get(session_id)
            if target is not None:
                channel_id, chat_id = target
                self._spawn(self.send_message(channel_id, text, chat_id=chat_id))
            elif session_id in self._broadcast_sessions:
                for ch in self._store.list_channels():
                    if ch.enabled and (ch.webhook_url or ch.default_chat_id):
                        self._spawn(self.send_message(ch.channel_id, text))
        elif event.kind == EventKind.SPINAL_HOLD:
            target = self._session_targets.get(session_id)
            if target is not None:
                channel_id, chat_id = target
                organ_name = str(payload.get("organ_name") or payload.get("organ_id") or "专员")
                reason = str(payload.get("reason") or "高风险操作待批准")
                alert = f"[需要审批] {organ_name} 触发安全拦截：{reason}。请前往 Human Agent 工作台确认批准或拒绝。"
                self._spawn(self.send_message(channel_id, alert, chat_id=chat_id))

    @staticmethod
    def _parse_feishu_inbound(payload: dict[str, Any]) -> tuple[str, str, str, str]:
        event = payload.get("event") if isinstance(payload.get("event"), dict) else {}
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        sender = event.get("sender") if isinstance(event.get("sender"), dict) else {}
        sender_ids = sender.get("sender_id") if isinstance(sender.get("sender_id"), dict) else {}

        sender_id = str(
            sender_ids.get("open_id")
            or sender_ids.get("user_id")
            or sender_ids.get("union_id")
            or ""
        ).strip()
        chat_id = str(message.get("chat_id") or "").strip()
        message_id = str(message.get("message_id") or "").strip()
        raw_content = message.get("content")
        text = ""
        if isinstance(raw_content, dict):
            text = str(raw_content.get("text") or "").strip()
        elif isinstance(raw_content, str):
            stripped = raw_content.strip()
            if stripped.startswith("{"):
                try:
                    parsed = json.loads(stripped)
                    if isinstance(parsed, dict):
                        text = str(parsed.get("text") or "").strip()
                except json.JSONDecodeError:
                    text = stripped
            else:
                text = stripped
        return sender_id, chat_id, message_id, text

    @staticmethod
    def _parse_telegram_inbound(payload: dict[str, Any]) -> tuple[str, str, str, str]:
        msg = payload.get("message") if isinstance(payload.get("message"), dict) else {}
        if not msg:
            msg = payload.get("edited_message") if isinstance(payload.get("edited_message"), dict) else {}
        sender = msg.get("from") if isinstance(msg.get("from"), dict) else {}
        chat = msg.get("chat") if isinstance(msg.get("chat"), dict) else {}
        sender_id = str(sender.get("id") or "").strip()
        chat_id = str(chat.get("id") or "").strip()
        message_id = str(msg.get("message_id") or "").strip()
        text = str(msg.get("text") or "").strip()
        return sender_id, chat_id, message_id, text

    async def handle_webhook(
        self,
        channel_id: str,
        headers: Mapping[str, str],
        payload: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        channel = self._store.get_channel(channel_id)
        if channel is None:
            return 404, {"error": f"找不到 IM 渠道：{channel_id}"}
        if not channel.enabled:
            return 403, {"error": "该 IM 渠道当前已停用。"}

        norm_headers = {str(k).lower(): str(v) for k, v in headers.items()}

        if channel.kind == "feishu":
            header_obj = payload.get("header") if isinstance(payload.get("header"), dict) else {}
            supplied_token = str(payload.get("token") or header_obj.get("token") or "")
            if channel.verification_token and not hmac.compare_digest(supplied_token, channel.verification_token):
                return 403, {"error": "飞书校验令牌验证失败。"}
            if payload.get("type") == "url_verification":
                return 200, {"challenge": str(payload.get("challenge") or "")}
            sender_id, chat_id, message_id, text = self._parse_feishu_inbound(payload)
        else:
            supplied_secret = norm_headers.get("x-telegram-bot-api-secret-token", "")
            if channel.verification_token and not hmac.compare_digest(supplied_secret, channel.verification_token):
                return 403, {"error": "Telegram Secret Token 验证失败。"}
            sender_id, chat_id, message_id, text = self._parse_telegram_inbound(payload)

        if not text:
            return 200, {"ok": True, "ignored": "empty_text"}

        if channel.allowed_sender_ids and sender_id not in channel.allowed_sender_ids:
            return 403, {"error": "发送者不在渠道白名单中，消息已拦截。"}

        dedup_key = f"{channel.channel_id}:{message_id}" if message_id else ""
        if dedup_key:
            if dedup_key in self._seen_messages:
                return 200, {"ok": True, "duplicate": True}
            self._seen_messages.append(dedup_key)

        target_chat = chat_id or sender_id or channel.default_chat_id
        session_digest = hashlib.sha256(f"{channel.channel_id}:{target_chat}".encode("utf-8")).hexdigest()[:12]
        session_id = f"im_{channel.kind}_{session_digest}"
        request_id = f"im_{uuid4().hex[:10]}"
        self._session_targets[session_id] = (channel.channel_id, target_chat)

        if self._conversations is not None:
            self._conversations.create_session(session_id, f"{channel.display_name} ({target_chat})")
            self._conversations.add_turn(ChatTurn(session_id, request_id, text))

        await self._bus.publish(NeuralEvent(
            kind=EventKind.USER_MESSAGE,
            lamp=SignalLamp.YELLOW,
            source=f"im_{channel.kind}",
            payload={
                "text": text,
                "session_id": session_id,
                "request_id": request_id,
                "channel_id": channel.channel_id,
                "sender_id": sender_id,
                "chat_id": target_chat,
            },
        ))
        return 200, {"ok": True, "session_id": session_id, "message_id": message_id or request_id}

    async def send_message(self, channel_id: str, text: str, *, chat_id: str | None = None) -> bool:
        channel = self._store.get_channel(channel_id)
        if channel is None or not channel.enabled:
            return False
        body_text = text.strip()[:_MAX_OUTBOUND_CHARS]
        if not body_text:
            return False

        async with httpx.AsyncClient(
            trust_env=False,
            timeout=15.0,
            transport=self._http_transport,
            headers={"User-Agent": "HumanAgent-IMGateway/2.0"},
        ) as client:
            if channel.kind == "feishu":
                if not channel.webhook_url:
                    return False
                payload: dict[str, Any] = {
                    "msg_type": "text",
                    "content": {"text": body_text},
                }
                if channel.signing_secret:
                    ts = str(int(time.time()))
                    payload["timestamp"] = ts
                    payload["sign"] = compute_feishu_signature(channel.signing_secret, ts)
                resp = await client.post(channel.webhook_url, json=payload)
                return 200 <= resp.status_code < 300

            target_chat = (chat_id or channel.default_chat_id).strip()
            if not channel.bot_token or not target_chat:
                return False
            url = f"https://api.telegram.org/bot{channel.bot_token}/sendMessage"
            resp = await client.post(url, json={"chat_id": target_chat, "text": body_text})
            return 200 <= resp.status_code < 300
