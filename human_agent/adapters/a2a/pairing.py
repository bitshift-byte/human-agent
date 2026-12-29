"""Two-sided 6-digit confirmation code pairing for zero-token-copy LAN A2A federation."""

from __future__ import annotations

import hmac
import secrets
import time
from dataclasses import dataclass, field
from threading import RLock
from typing import Any, Literal
from uuid import uuid4

from human_agent.contracts import utc_now_iso

_PAIRING_TTL_SEC = 120.0
_MAX_SESSIONS = 16

PairingState = Literal["pending", "approved", "rejected", "claimed", "expired", "canceled"]


def _new_code() -> str:
    value = secrets.randbelow(1_000_000)
    return f"{value // 1000:03d} {value % 1000:03d}"


@dataclass(slots=True)
class InboundPairingSession:
    pair_id: str
    code: str
    poll_secret: str
    requester_agent_id: str
    requester_name: str
    requester_url: str
    created_at: str
    expires_monotonic: float
    expires_at_epoch: float
    state: PairingState = "pending"
    issued_token: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        remaining = max(0, int(self.expires_monotonic - time.monotonic()))
        return {
            "pair_id": self.pair_id,
            "direction": "incoming",
            "code": self.code,
            "peer_agent_id": self.requester_agent_id,
            "peer_name": self.requester_name,
            "peer_url": self.requester_url,
            "state": self.state,
            "expires_in_sec": remaining,
            "created_at": self.created_at,
        }


@dataclass(slots=True)
class OutboundPairingSession:
    pair_id: str
    code: str
    poll_secret: str
    target_agent_id: str
    target_name: str
    target_url: str
    target_card_url: str
    created_at: str
    expires_monotonic: float
    expires_at_epoch: float
    local_confirmed: bool = False
    remote_state: PairingState = "pending"
    completed: bool = False
    error: str = ""

    def to_public_dict(self) -> dict[str, Any]:
        remaining = max(0, int(self.expires_monotonic - time.monotonic()))
        return {
            "pair_id": self.pair_id,
            "direction": "outgoing",
            "code": self.code,
            "peer_agent_id": self.target_agent_id,
            "peer_name": self.target_name,
            "peer_url": self.target_url,
            "local_confirmed": self.local_confirmed,
            "remote_state": self.remote_state,
            "completed": self.completed,
            "error": self.error,
            "expires_in_sec": remaining,
            "created_at": self.created_at,
        }


class A2APairingManager:
    """Manage short-lived 6-digit numeric comparison pairing sessions on both sides."""

    def __init__(self, *, ttl_sec: float = _PAIRING_TTL_SEC) -> None:
        self._ttl = ttl_sec
        self._lock = RLock()
        self._inbound: dict[str, InboundPairingSession] = {}
        self._outbound: dict[str, OutboundPairingSession] = {}

    def _prune(self) -> None:
        now = time.monotonic()
        for store in (self._inbound, self._outbound):
            expired = [
                pid for pid, sess in store.items()
                if sess.expires_monotonic <= now
            ]
            for pid in expired:
                store.pop(pid, None)

    def create_inbound(
        self,
        *,
        requester_agent_id: str,
        requester_name: str,
        requester_url: str,
    ) -> InboundPairingSession:
        with self._lock:
            self._prune()
            # Replace any stale pending session from the same requester so re-clicking Pair is clean.
            for pid, existing in list(self._inbound.items()):
                if existing.requester_agent_id == requester_agent_id and existing.state == "pending":
                    self._inbound.pop(pid, None)
            if len(self._inbound) >= _MAX_SESSIONS:
                raise ValueError("待确认配对请求过多，请稍后再试。")
            now_mono = time.monotonic()
            session = InboundPairingSession(
                pair_id=f"pair_{uuid4().hex[:16]}",
                code=_new_code(),
                poll_secret=secrets.token_urlsafe(24),
                requester_agent_id=requester_agent_id[:64],
                requester_name=(requester_name.strip() or requester_agent_id)[:128],
                requester_url=requester_url.strip()[:512],
                created_at=utc_now_iso(),
                expires_monotonic=now_mono + self._ttl,
                expires_at_epoch=time.time() + self._ttl,
            )
            self._inbound[session.pair_id] = session
            return session

    def approve_inbound(self, pair_id: str, issued_token: str) -> InboundPairingSession:
        with self._lock:
            self._prune()
            session = self._inbound.get(pair_id)
            if session is None:
                raise KeyError("配对请求不存在或已过期。")
            if session.state != "pending":
                raise ValueError("该配对请求已处理。")
            session.state = "approved"
            session.issued_token = issued_token
            return session

    def reject_inbound(self, pair_id: str) -> InboundPairingSession:
        with self._lock:
            self._prune()
            session = self._inbound.get(pair_id)
            if session is None:
                raise KeyError("配对请求不存在或已过期。")
            session.state = "rejected"
            session.issued_token = ""
            return session

    def cancel_inbound(self, pair_id: str, poll_secret: str) -> bool:
        with self._lock:
            self._prune()
            session = self._inbound.get(pair_id)
            if session is None or not hmac.compare_digest(session.poll_secret, poll_secret):
                return False
            self._inbound.pop(pair_id, None)
            return True

    def poll_inbound(self, pair_id: str, poll_secret: str) -> dict[str, Any] | None:
        with self._lock:
            self._prune()
            session = self._inbound.get(pair_id)
            if session is None or not hmac.compare_digest(session.poll_secret, poll_secret):
                return None
            return {
                "pair_id": session.pair_id,
                "state": session.state,
                "expires_in_sec": max(0, int(session.expires_monotonic - time.monotonic())),
            }

    def claim_inbound(self, pair_id: str, poll_secret: str) -> tuple[InboundPairingSession, str] | None:
        """One-time atomic claim of the issued Bearer token after remote approval."""
        with self._lock:
            self._prune()
            session = self._inbound.get(pair_id)
            if session is None or not hmac.compare_digest(session.poll_secret, poll_secret):
                return None
            if session.state != "approved" or not session.issued_token:
                return None
            token = session.issued_token
            session.issued_token = ""
            session.state = "claimed"
            self._inbound.pop(pair_id, None)
            return session, token

    def list_inbound(self) -> list[dict[str, Any]]:
        with self._lock:
            self._prune()
            return [
                sess.to_public_dict()
                for sess in self._inbound.values()
                if sess.state in {"pending", "approved"}
            ]

    def register_outbound(
        self,
        *,
        pair_id: str,
        code: str,
        poll_secret: str,
        target_agent_id: str,
        target_name: str,
        target_url: str,
        target_card_url: str,
        expires_in_sec: float | None = None,
    ) -> OutboundPairingSession:
        with self._lock:
            self._prune()
            for pid, existing in list(self._outbound.items()):
                if existing.target_agent_id == target_agent_id:
                    self._outbound.pop(pid, None)
            ttl = min(self._ttl, float(expires_in_sec or self._ttl))
            now_mono = time.monotonic()
            session = OutboundPairingSession(
                pair_id=pair_id,
                code=code,
                poll_secret=poll_secret,
                target_agent_id=target_agent_id,
                target_name=target_name,
                target_url=target_url,
                target_card_url=target_card_url,
                created_at=utc_now_iso(),
                expires_monotonic=now_mono + ttl,
                expires_at_epoch=time.time() + ttl,
            )
            self._outbound[pair_id] = session
            return session

    def get_outbound(self, pair_id: str) -> OutboundPairingSession | None:
        with self._lock:
            self._prune()
            return self._outbound.get(pair_id)

    def confirm_outbound(self, pair_id: str) -> OutboundPairingSession:
        with self._lock:
            self._prune()
            session = self._outbound.get(pair_id)
            if session is None:
                raise KeyError("配对会话不存在或已过期。")
            session.local_confirmed = True
            return session

    def remove_outbound(self, pair_id: str) -> OutboundPairingSession | None:
        with self._lock:
            self._prune()
            return self._outbound.pop(pair_id, None)

    def list_outbound_sessions(self) -> list[OutboundPairingSession]:
        with self._lock:
            self._prune()
            return list(self._outbound.values())

    def list_outbound(self) -> list[dict[str, Any]]:
        with self._lock:
            self._prune()
            return [sess.to_public_dict() for sess in self._outbound.values() if not sess.completed]
