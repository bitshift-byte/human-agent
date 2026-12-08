"""Signed peer collaboration and durable receipts shared by LAN and relay links."""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import sqlite3
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from human_agent.contracts import PEER_CAPABILITIES, PeerObservation, PeerProfile, PeerReply, PeerRequest
from human_agent.ports import PeerMeshWire, ProgressCallback, RequestHandler

from .identity_crypto import PeerIdentity, VerifiedPeer, verify_card
from .settings import PeerSpaceSettings, valid_id, valid_text

_LOG = logging.getLogger(__name__)
_RETENTION = 48 * 60 * 60
_DIALOG_RETENTION = 5 * 60
_QUEUE_LIMIT = 128
_ACTIVE_LIMIT = 4
_TIMEOUT = PeerReply(False, "协作请求已到期。")
_UNAVAILABLE = PeerReply(False, "协作空间暂不可用。")
_INTERRUPTED = PeerReply(False, "同伴进程中断，执行结果未知。")
_HANDLER_FAILURE = PeerReply(False, "同伴执行协作请求时出错。")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS mesh_peers (
    peer TEXT PRIMARY KEY, card TEXT NOT NULL, seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS mesh_observations (
    peer TEXT NOT NULL, observation_id TEXT NOT NULL, capability TEXT NOT NULL, seen REAL NOT NULL,
    envelope TEXT NOT NULL, PRIMARY KEY (peer, observation_id)
);
CREATE TABLE IF NOT EXISTS mesh_outgoing (
    request_id TEXT PRIMARY KEY, peer TEXT NOT NULL, fingerprint TEXT NOT NULL,
    expires REAL NOT NULL, envelope TEXT NOT NULL, running INTEGER NOT NULL DEFAULT 0, reply TEXT
);
CREATE TABLE IF NOT EXISTS mesh_incoming (
    peer TEXT NOT NULL, request_id TEXT NOT NULL, expires REAL NOT NULL, envelope TEXT NOT NULL,
    state TEXT NOT NULL, reply TEXT, acknowledged INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (peer, request_id)
);
"""


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _reply_payload(reply: PeerReply, request_id: str) -> dict[str, Any]:
    text = reply.text.encode("utf-8")[:8192].decode("utf-8", errors="ignore")
    return {
        "request_id": request_id, "success": reply.success, "text": text,
        "verified": reply.verified, "needs_input": reply.needs_input,
    }


def _parse_reply(payload: dict[str, Any]) -> PeerReply | None:
    success, text, verified, needs = (payload.get(key) for key in ("success", "text", "verified", "needs_input"))
    if (type(success) is bool and valid_text(text, 8192) and (verified is None or type(verified) is bool)
            and type(needs) is bool):
        return PeerReply(success, text, verified, needs)
    return None


class MeshPeerTransport:
    def __init__(self, settings: PeerSpaceSettings, wire: PeerMeshWire, state: Path) -> None:
        self.settings = settings
        self._wire = wire
        self._room = settings.room_hash
        self._identity = PeerIdentity.load(settings.identity_key_path or state / "identity.key")
        self._card = self._identity.card(
            self._room, settings.instance_name, settings.instance_title, settings.instance_capabilities,
        )
        db_path = state / f"{self._room}.sqlite"
        if db_path.is_symlink():
            raise ValueError("协作回执数据库不能是符号链接。")
        self._db = sqlite3.connect(db_path)
        self._db.row_factory = sqlite3.Row
        with self._db:
            self._db.executescript(_SCHEMA)
            self._db.execute("UPDATE mesh_incoming SET state='interrupted' WHERE state='running'")
        self._known: dict[str, VerifiedPeer] = {}
        for row in self._db.execute("SELECT card FROM mesh_peers WHERE seen>=? LIMIT ?", (time.time() - _RETENTION, _QUEUE_LIMIT)):
            try:
                known = verify_card(json.loads(row["card"]), self._room)
                self._known[known.profile.peer_id] = known
            except ValueError:
                continue
        self._worker: asyncio.Task[None] | None = None
        self._replay: asyncio.Task[None] | None = None
        self._handler: RequestHandler | None = None
        self._active: set[asyncio.Task[None]] = set()
        self._sending: dict[tuple[str, str], float] = {}
        self._wake = asyncio.Event()
        self._closed = False
        self._error = ""
        self._pruned = 0.0
        self._published = 0.0
        self._last_online: set[str] = set()

    async def start(self, handler: RequestHandler) -> None:
        if self._worker is not None:
            return
        self._handler = handler
        try:
            await self._wire.start(self._card, self._see_card, self._receive)
        except (OSError, RuntimeError) as exc:
            # Losing LAN access must not take the local agent offline.
            _LOG.info("Could not start %s peer wire: %s", self.settings.mode, type(exc).__name__)
            self._error = "协作网络暂不可用。请检查本机网络与协作设置。"
            return
        self._worker = asyncio.create_task(self._run(), name=f"peer-{self.settings.mode}")

    async def wait_until_connected(self, timeout: float) -> bool:
        try:
            async with asyncio.timeout(timeout):
                while not self._closed and not self._wire.connected() and not self._error:
                    await asyncio.sleep(0.05)
        except TimeoutError:
            return False
        return not self._closed and self._wire.connected()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        stopping = [*self._active]
        if self._worker is not None:
            stopping.append(self._worker)
        if self._replay is not None:
            stopping.append(self._replay)
        for task in stopping:
            task.cancel()
        await asyncio.gather(*stopping, return_exceptions=True)
        try:
            await self._wire.close()
        finally:
            self._db.close()

    def _see_card(self, card: dict[str, Any]) -> str | None:
        if self._closed:
            return None
        try:
            peer = verify_card(card, self._room)
        except ValueError:
            return None
        key = peer.profile.peer_id
        if key == self._identity.peer_id:
            return None
        if key not in self._known and len(self._known) >= _QUEUE_LIMIT:
            return None
        with self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO mesh_peers(peer, card, seen) VALUES(?, ?, ?)", (key, _json(card), time.time()),
            )
        self._known[key] = peer
        self._wake.set()
        return key

    def peers(self) -> tuple[PeerProfile, ...]:
        if self._closed:
            return ()
        return tuple(self._known[key].profile for key in self._wire.online() if key in self._known)

    def known_peers(self) -> tuple[PeerProfile, ...]:
        return tuple(peer.profile for peer in self._known.values())

    def observations(self) -> tuple[PeerObservation, ...]:
        if self._closed:
            return ()
        items = self._db.execute(
            "SELECT peer, observation_id, capability, seen FROM mesh_observations WHERE peer<>? AND seen>=? "
            "ORDER BY seen DESC LIMIT ?", (self._identity.peer_id, time.time() - _RETENTION, _QUEUE_LIMIT),
        )
        return tuple(PeerObservation(row["peer"], row["observation_id"], row["capability"],
                                     datetime.fromtimestamp(row["seen"], UTC).isoformat()) for row in items)

    def status(self) -> dict[str, object]:
        connected = not self._closed and self._wire.connected()
        return {
            "enabled": True, "connected": connected, "state": "online" if connected else "unavailable",
            "mode": self.settings.mode, "instance_id": self._identity.peer_id,
            "space_name": self.settings.space_name, "name": self.settings.instance_name,
            "title": self.settings.instance_title, "capabilities": self.settings.instance_capabilities,
            "peer_count": len(self.peers()), "observation_count": len(self.observations()),
            "detail": self._error,
        }

    async def publish_observation(self, observation_id: str, capability: str) -> bool:
        if self._closed or not valid_id(observation_id, 128) or capability not in PEER_CAPABILITIES:
            return False
        payload = {"observation_id": observation_id, "capability": capability}
        frame = self._identity.seal(self._room, None, "observation", uuid4().hex, payload)
        self._store_observation(self._identity.peer_id, frame, payload)
        self._published = 0.0
        self._wake.set()
        return True

    def _store_observation(self, sender: str, frame: dict, payload: dict) -> None:
        with self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO mesh_observations VALUES(?, ?, ?, ?, ?)",
                (sender, payload["observation_id"], payload["capability"], frame["issued_at"], _json(frame)),
            )
            self._db.execute(
                "DELETE FROM mesh_observations WHERE peer=? AND rowid NOT IN "
                "(SELECT rowid FROM mesh_observations WHERE peer=? ORDER BY seen DESC LIMIT ?)",
                (sender, sender, _QUEUE_LIMIT),
            )

    async def _notify(self, callback: ProgressCallback | None, stage: str) -> None:
        if callback is not None:
            try:
                result = callback(stage)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                _LOG.exception("Peer progress callback failed")

    async def delegate(
        self, peer_id: str, request_id: str, instruction: str, capability: str,
        source_needed: str | None = None, on_progress: ProgressCallback | None = None,
    ) -> PeerReply:
        if self._closed:
            return _UNAVAILABLE
        peer = self._known.get(peer_id)
        if (peer is None or not valid_id(request_id, 128) or capability not in PEER_CAPABILITIES
                or not valid_text(instruction, 16_384) or not instruction.strip()
                or (source_needed is not None and not valid_text(source_needed, 2_048))):
            return PeerReply(False, "协作请求的目标或文本无效。")
        fields = {"request_id": request_id, "instruction": instruction, "capability": capability,
                  "source_needed": source_needed}
        fingerprint = hashlib.sha256(_json([peer_id, fields]).encode()).hexdigest()
        existing = self._outgoing(request_id)
        if existing and existing["fingerprint"] != fingerprint:
            return PeerReply(False, "该协作编号已用于另一份请求。")
        if existing and existing["reply"]:
            return _parse_reply(json.loads(existing["reply"])) or _HANDLER_FAILURE
        if existing is None:
            now = time.time()
            if self._db.execute("SELECT COUNT(*) FROM mesh_outgoing WHERE expires>? AND reply IS NULL",
                                (now,)).fetchone()[0] >= _QUEUE_LIMIT:
                return PeerReply(False, "本地协作投递队列已满。")
            deadline = now + self.settings.request_timeout
            frame = self._identity.seal(self._room, peer, "request", uuid4().hex, {**fields, "deadline": deadline})
            with self._db:
                self._db.execute(
                    "INSERT INTO mesh_outgoing(request_id,peer,fingerprint,expires,envelope) VALUES(?,?,?,?,?)",
                    (request_id, peer_id, fingerprint, deadline, _json(frame)),
                )
        else:
            deadline = existing["expires"]
        self._wake.set()
        await self._notify(on_progress, "queued")
        running = False
        while not self._closed and time.time() < deadline:
            row = self._outgoing(request_id)
            if row and row["running"] and not running:
                await self._notify(on_progress, "running")
                running = True
            if row and row["reply"]:
                return _parse_reply(json.loads(row["reply"])) or _HANDLER_FAILURE
            await asyncio.sleep(0.15)
        return _UNAVAILABLE if self._closed else _TIMEOUT

    def _outgoing(self, request_id: str) -> sqlite3.Row | None:
        return self._db.execute("SELECT * FROM mesh_outgoing WHERE request_id=?", (request_id,)).fetchone()

    async def _receive(self, frame: dict[str, Any]) -> bool:
        if self._closed:
            return False
        sender, kind, issued = frame.get("sender"), frame.get("kind"), frame.get("issued_at")
        if not isinstance(sender, str) or (peer := self._known.get(sender)) is None or type(issued) is not int:
            return False
        now = time.time()
        lifetime = _RETENTION if kind == "observation" else 360
        if issued < now - lifetime or issued > now + 30:
            return False
        try:
            payload = self._identity.open(frame, self._room, peer)
        except ValueError:
            return False
        if kind == "observation":
            self._store_observation(sender, frame, payload)
            return True
        request_id = payload.get("request_id")
        if not valid_id(request_id, 128):
            return False
        if kind == "request":
            return await self._accept_request(peer, request_id, frame, payload)
        if kind == "reply":
            row = self._outgoing(request_id)
            if row is None or row["peer"] != sender or row["expires"] < now or _parse_reply(payload) is None:
                return False
            with self._db:
                self._db.execute("UPDATE mesh_outgoing SET reply=? WHERE request_id=? AND reply IS NULL",
                                 (_json(payload), request_id))
            await self._ack(peer, request_id, frame["id"])
            return True
        if kind == "ack":
            frame_id = payload.get("message_id")
            row = self._outgoing(request_id)
            if row and row["peer"] == sender and json.loads(row["envelope"])["id"] == frame_id:
                with self._db:
                    self._db.execute("UPDATE mesh_outgoing SET running=1 WHERE request_id=?", (request_id,))
                return True
            inbound = self._incoming(sender, request_id)
            if inbound and inbound["reply"] and json.loads(inbound["reply"])["id"] == frame_id:
                with self._db:
                    self._db.execute("UPDATE mesh_incoming SET acknowledged=1 WHERE peer=? AND request_id=?",
                                     (sender, request_id))
                return True
        return False

    def _incoming(self, peer_id: str, request_id: str) -> sqlite3.Row | None:
        return self._db.execute("SELECT * FROM mesh_incoming WHERE peer=? AND request_id=?", (peer_id, request_id)).fetchone()

    @staticmethod
    def _valid_request(payload: dict[str, Any]) -> bool:
        instruction, deadline, source = (payload.get(key) for key in ("instruction", "deadline", "source_needed"))
        now = time.time()
        return (
            valid_text(instruction, 16_384) and bool(instruction.strip())
            and (source is None or valid_text(source, 2_048))
            and payload.get("capability") in PEER_CAPABILITIES
            and type(deadline) in {int, float} and now < deadline <= now + 330
        )

    async def _accept_request(self, peer: VerifiedPeer, request_id: str, frame: dict, payload: dict) -> bool:
        if not self._valid_request(payload):
            return False
        sender = peer.profile.peer_id
        existing = self._incoming(sender, request_id)
        encoded = _json(frame)
        if existing is None:
            now = time.time()
            count = self._db.execute(
                "SELECT COUNT(*) FROM mesh_incoming WHERE expires>? AND state IN ('queued','running')", (now,),
            ).fetchone()[0]
            if count >= _QUEUE_LIMIT:
                return False
            with self._db:
                self._db.execute(
                    "INSERT INTO mesh_incoming(peer,request_id,expires,envelope,state) VALUES(?,?,?,?,'queued')",
                    (sender, request_id, payload["deadline"], encoded),
                )
            self._wake.set()
        elif existing["envelope"] != encoded:
            return False
        elif existing["state"] != "queued":
            await self._ack(peer, request_id, frame["id"])
        return True

    async def _ack(self, peer: VerifiedPeer, request_id: str, frame_id: str) -> None:
        message = self._identity.seal(self._room, peer, "ack", uuid4().hex,
                                      {"request_id": request_id, "message_id": frame_id})
        await self._send(peer.profile.peer_id, message)

    async def _answer(self, row: sqlite3.Row, peer: VerifiedPeer, frame: dict, fields: dict) -> None:
        request_id, deadline = row["request_id"], row["expires"]
        if row["state"] == "interrupted":
            reply = _INTERRUPTED
        else:
            await self._ack(peer, request_id, frame["id"])
            request = PeerRequest(request_id, row["peer"], self._identity.peer_id,
                                  fields["instruction"], fields["capability"], deadline, fields.get("source_needed"))
            try:
                async with asyncio.timeout(max(0, deadline - time.time())):
                    reply = await self._handler(request) if self._handler is not None else _UNAVAILABLE
            except TimeoutError:
                reply = _TIMEOUT
            except Exception:
                _LOG.exception("Peer request failed")
                reply = _HANDLER_FAILURE
        payload = _reply_payload(reply, request_id)
        if _parse_reply(payload) is None:
            payload = _reply_payload(_HANDLER_FAILURE, request_id)
        signed = self._identity.seal(self._room, peer, "reply", uuid4().hex, payload)
        with self._db:
            self._db.execute("UPDATE mesh_incoming SET state='finished',reply=? WHERE peer=? AND request_id=?",
                             (_json(signed), row["peer"], request_id))
        self._wake.set()

    def _start_pending(self, now: float) -> None:
        slots = _ACTIVE_LIMIT - len(self._active)
        if slots <= 0:
            return
        pending = self._db.execute(
            "SELECT * FROM mesh_incoming WHERE expires>? AND state IN ('queued','interrupted') LIMIT ?", (now, slots),
        ).fetchall()
        for row in pending:
            peer = self._known.get(row["peer"])
            if peer is None:
                continue
            frame = json.loads(row["envelope"])
            try:
                fields = self._identity.open(frame, self._room, peer)
            except ValueError:
                continue
            with self._db:
                self._db.execute("UPDATE mesh_incoming SET state='running' WHERE peer=? AND request_id=?",
                                 (row["peer"], row["request_id"]))
            task = asyncio.create_task(self._answer(row, peer, frame, fields), name="peer-consultation")
            self._active.add(task)
            task.add_done_callback(self._finish_answer)

    def _finish_answer(self, task: asyncio.Task[None]) -> None:
        self._active.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            _LOG.error("Could not persist peer consultation receipt", exc_info=error)
        self._wake.set()

    async def _send(self, peer_id: str, frame: dict) -> bool:
        try:
            async with asyncio.timeout(4):
                return await self._wire.send(peer_id, frame)
        except (OSError, TimeoutError):
            return False

    def _prune(self, now: float) -> None:
        with self._db:
            self._db.executemany("UPDATE mesh_peers SET seen=? WHERE peer=?",
                                 [(now, peer) for peer in self._wire.online() if peer in self._known])
            rows = self._db.execute("SELECT peer FROM mesh_peers WHERE seen<?", (now - _RETENTION,)).fetchall()
            for row in rows:
                self._known.pop(row["peer"], None)
            self._db.execute("DELETE FROM mesh_peers WHERE seen<?", (now - _RETENTION,))
            self._db.execute("DELETE FROM mesh_observations WHERE seen<?", (now - _RETENTION,))
            for table in ("mesh_incoming", "mesh_outgoing"):
                self._db.execute(f"DELETE FROM {table} WHERE expires<?", (now - _DIALOG_RETENTION,))
        self._sending = {key: last_at for key, last_at in self._sending.items() if last_at >= now - _DIALOG_RETENTION}
        self._pruned = now

    async def _flush(self, now: float) -> None:
        online = set(self._wire.online())
        if not online:
            self._last_online.clear()
            return
        pending = self._db.execute(
            "SELECT peer, reply AS frame FROM mesh_incoming WHERE expires>? AND reply IS NOT NULL AND acknowledged=0 "
            "UNION ALL SELECT peer, envelope FROM mesh_outgoing WHERE expires>? AND reply IS NULL", (now, now),
        ).fetchall()
        due = []
        for row in pending:
            peer = row["peer"]
            if peer not in online:
                continue
            frame = json.loads(row["frame"])
            last = self._sending.get((peer, frame["id"]), 0)
            if last + 1 <= now:
                due.append((last, peer, frame))
        if due:
            batch = sorted(due, key=lambda item: item[0])[:16]
            await asyncio.gather(*(self._attempt(peer, frame) for _, peer, frame in batch))
        if (self._replay is None or self._replay.done()) and (online != self._last_online or self._published + 30 <= now):
            frames = [json.loads(row["envelope"]) for row in self._db.execute(
                "SELECT envelope FROM mesh_observations WHERE peer=? AND seen>=? ORDER BY seen DESC LIMIT 32",
                (self._identity.peer_id, now - _RETENTION),
            )]
            if frames:
                self._replay = asyncio.create_task(self._replay_public(online, frames), name="peer-public-replay")
                self._replay.add_done_callback(self._finish_answer)
            self._last_online = online
            self._published = now

    async def _attempt(self, peer: str, frame: dict) -> None:
        await self._send(peer, frame)
        self._sending[(peer, frame["id"])] = time.time()

    async def _replay_public(self, online: set[str], frames: list[dict]) -> None:
        slots = asyncio.Semaphore(4)

        async def deliver(peer: str) -> None:
            async with slots:
                for frame in frames:
                    if not await self._send(peer, frame):
                        break

        await asyncio.gather(*(deliver(peer) for peer in online))

    async def _run(self) -> None:
        while True:
            self._wake.clear()
            now = time.time()
            if self._pruned + 30 <= now:
                self._prune(now)
            self._start_pending(now)
            await self._flush(now)
            try:
                async with asyncio.timeout(0.3):
                    await self._wake.wait()
            except TimeoutError:
                pass
