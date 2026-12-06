from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from functools import partial
from typing import Any
from uuid import uuid4

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError, ResponseError

from human_agent.contracts import PEER_CAPABILITIES, PeerObservation, PeerProfile, PeerReply, PeerRequest

from . import scripts
from .settings import PeerSpaceSettings, valid_id, valid_text


RequestHandler = Callable[[PeerRequest], Awaitable[PeerReply]]
ProgressCallback = Callable[[str], Awaitable[None] | None]

_GROUP = "recipient"
_LEASE_MS = 8_000
_REFRESH_SECONDS = 2
_BLOCK_MS = 500
_CLAIM_IDLE_MS = 1_000
_DIRECTORY_TTL_MS = 48 * 60 * 60 * 1_000
_DIALOG_RETENTION_MS = 5 * 60 * 1_000
_DIRECTORY_LIMIT = 128
_OBSERVATION_LIMIT = 128
_INBOX_LIMIT = 128
_HANDLER_LIMIT = 4
_MAX_INSTRUCTION = 16_384
_MAX_SOURCE = 2_048
_MAX_REPLY = 8_192
_TIMEOUT = PeerReply(False, "协作请求已到期。")
_RUNNING_TIMEOUT = PeerReply(False, _TIMEOUT.text, verified=False)
_UNAVAILABLE = PeerReply(False, "协作空间暂不可用。")
_INTERRUPTED = PeerReply(False, "同伴进程中断，执行结果未知。", verified=False)
_HANDLER_FAILURE = PeerReply(False, "同伴执行协作请求时出错。")


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _stream_entries(response: Any, stream: str) -> list[tuple[str, dict[str, str]]]:
    # redis-py returns a list of stream pairs for RESP2 and a map for RESP3.
    if isinstance(response, dict):
        entries = response.get(stream, [])
        return entries[0] if entries and isinstance(entries[0], list) else entries
    return response[0][1] if response else []


def _reply_json(reply: PeerReply) -> str:
    return _json(asdict(reply))


def _reply_from_json(raw: str) -> PeerReply:
    try:
        fields = json.loads(raw) if valid_text(raw, _MAX_REPLY * 6 + 128) else None
    except (ValueError, RecursionError):
        fields = None
    if isinstance(fields, dict):
        success = fields.get("success")
        text = fields.get("text")
        verified = fields.get("verified")
        needs_input = fields.get("needs_input", False)
        if (type(success) is bool and valid_text(text, _MAX_REPLY)
                and (verified is None or type(verified) is bool) and type(needs_input) is bool):
            return PeerReply(success, text, verified, needs_input)
    return PeerReply(False, "同伴返回了无效的协作结果。")


def _checked_reply(reply: PeerReply) -> PeerReply:
    if (not isinstance(reply, PeerReply) or type(reply.success) is not bool
            or type(reply.needs_input) is not bool or not isinstance(reply.text, str)
            or (reply.verified is not None and type(reply.verified) is not bool)):
        return _HANDLER_FAILURE
    raw = reply.text.encode("utf-8")
    if len(raw) <= _MAX_REPLY:
        return reply
    bounded = raw[:_MAX_REPLY - 3].decode("utf-8", errors="ignore") + "…"
    return PeerReply(reply.success, bounded, reply.verified, reply.needs_input)


def _profile_from_json(peer_id: str, raw: str) -> PeerProfile | None:
    try:
        fields = json.loads(raw) if valid_text(raw, 2_500) else None
    except (ValueError, RecursionError):
        return None
    if not isinstance(fields, dict):
        return None
    name, title, capabilities = fields.get("name"), fields.get("title"), fields.get("capabilities")
    if (valid_text(name, 192) and bool(name) and valid_text(title, 192)
            and isinstance(capabilities, list) and len(capabilities) <= len(PEER_CAPABILITIES)
            and all(capability in PEER_CAPABILITIES for capability in capabilities)):
        return PeerProfile(peer_id, name, title, tuple(capabilities))
    return None


def _valid_dialog(peer_id: str, request_id: str, instruction: str, capability: str, source: str | None) -> bool:
    return (
        valid_id(peer_id) and valid_id(request_id, 128) and capability in PEER_CAPABILITIES
        and valid_text(instruction, _MAX_INSTRUCTION) and bool(instruction.strip())
        and (source is None or valid_text(source, _MAX_SOURCE))
    )


class RedisPeerSpace:
    """A leased identity, private inbox, and read-only shared observation feed."""

    def __init__(self, settings: PeerSpaceSettings) -> None:
        self.settings = settings
        self._namespace = f"human-agent:space:v1:{{{settings.space_name}}}"
        self._directory = f"{self._namespace}:directory"
        self._lease = self._lease_key(settings.instance_id)
        self._inbox = self._inbox_key(settings.instance_id)
        self._observation_stream = f"{self._namespace}:observations"
        self._redis: Redis | None = None
        self._worker: asyncio.Task[None] | None = None
        self._inbound: dict[str, asyncio.Task[None]] = {}
        self._peers: tuple[PeerProfile, ...] = ()
        self._known: tuple[tuple[PeerProfile, float], ...] = ()
        self._observations: OrderedDict[tuple[str, str], PeerObservation] = OrderedDict()
        self._observation_cursor: str | None = None
        self._state = "closed"
        self._ready = asyncio.Event()
        self._lease_until = 0.0
        self._delivery_errors = 0
        self._progress_errors = 0

    def _lease_key(self, peer_id: str) -> str:
        return f"{self._namespace}:lease:{peer_id}"

    def _profile_key(self, peer_id: str) -> str:
        return f"{self._namespace}:profile:{peer_id}"

    def _inbox_key(self, peer_id: str) -> str:
        return f"{self._namespace}:inbox:{peer_id}"

    def _dialog_key(self, requester_id: str, request_id: str) -> str:
        return f"{self._namespace}:dialog:{requester_id}:{request_id}"

    def _online(self) -> bool:
        return self._state == "online" and time.monotonic() < self._lease_until

    async def start(self, handler: RequestHandler) -> None:
        if self._worker is not None:
            return
        redis = Redis.from_url(
            self.settings.url, decode_responses=True,
            socket_connect_timeout=0.7, socket_timeout=1.5, retry=Retry(NoBackoff(), 0),
        )
        self._redis = redis
        self._token = uuid4().hex
        self._renew_presence = redis.register_script(scripts.RENEW_PRESENCE)
        self._release_presence = redis.register_script(scripts.RELEASE_PRESENCE)
        self._enqueue = redis.register_script(scripts.ENQUEUE)
        self._update_delivery = redis.register_script(scripts.UPDATE_DELIVERY)
        self._publish_observation = redis.register_script(scripts.PUBLISH_OBSERVATION)
        self._handler = handler
        self._state = "starting"
        self._worker = asyncio.create_task(self._work(redis), name=f"peer-space:{self.settings.instance_id}")

    async def wait_until_connected(self, timeout: float) -> bool:
        """Wait for the lease and initial discovery cache within the caller's time budget."""
        try:
            async with asyncio.timeout(timeout):
                while not self._online():
                    self._ready.clear()
                    await self._ready.wait()
        except TimeoutError:
            return False
        return True

    async def close(self) -> None:
        if self._worker is None or self._redis is None:
            return
        redis = self._redis
        self._state = "closed"
        self._ready.clear()
        self._lease_until = 0
        self._peers = ()
        self._worker.cancel()
        await asyncio.gather(self._worker, return_exceptions=True)
        await self._cancel_inbound()
        try:
            await self._release_presence(keys=[self._lease], args=[self._token])
        except RedisError:
            pass  # A broker outage leaves the lease to expire on Redis.
        finally:
            await redis.aclose()
            self._redis = None
            self._worker = None

    def peers(self) -> tuple[PeerProfile, ...]:
        return self._peers if self._online() else ()

    def known_peers(self) -> tuple[PeerProfile, ...]:
        now = time.monotonic()
        return tuple(profile for profile, expires in self._known if expires > now)

    def observations(self) -> tuple[PeerObservation, ...]:
        return tuple(self._observations.values())

    def status(self) -> dict[str, object]:
        connected = self._online()
        return {
            "enabled": True,
            "connected": connected,
            "state": self._state if self._state != "online" or connected else "unavailable",
            "space_name": self.settings.space_name,
            "instance_id": self.settings.instance_id,
            "name": self.settings.instance_name,
            "title": self.settings.instance_title,
            "capabilities": self.settings.instance_capabilities,
            "peer_count": len(self.peers()),
            "observation_count": len(self._observations),
            "delivery_errors": self._delivery_errors,
            "progress_callback_errors": self._progress_errors,
        }

    async def publish_observation(self, observation_id: str, capability: str) -> bool:
        if not self._online() or not valid_id(observation_id, 128) or capability not in PEER_CAPABILITIES:
            return False
        try:
            return bool(await self._publish_observation(
                keys=[self._lease, self._observation_stream, f"{self._observation_stream}:ids"],
                args=[self._token, self.settings.instance_id, observation_id,
                      capability, _OBSERVATION_LIMIT, _DIRECTORY_TTL_MS],
            ))
        except RedisError:
            return False

    async def delegate(
        self,
        peer_id: str,
        request_id: str,
        instruction: str,
        capability: str,
        source_needed: str | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> PeerReply:
        redis = self._redis
        if redis is None or not self._online():
            return _UNAVAILABLE
        if peer_id == self.settings.instance_id or not _valid_dialog(
            peer_id, request_id, instruction, capability, source_needed
        ):
            return PeerReply(False, "协作请求的目标、编号、能力或文本超出允许范围。")
        source = source_needed or ""
        fingerprint = hashlib.sha256(_json([peer_id, instruction, capability, source]).encode()).hexdigest()
        dialog = self._dialog_key(self.settings.instance_id, request_id)
        timeout_ms = int(self.settings.request_timeout * 1_000)
        try:
            state, remaining = await self._enqueue(
                keys=[self._lease, self._lease_key(peer_id), self._inbox_key(peer_id), dialog],
                args=[self._token, self.settings.instance_id, peer_id, request_id,
                      instruction, capability, source, fingerprint, timeout_ms,
                      timeout_ms + _DIALOG_RETENTION_MS, _INBOX_LIMIT],
            )
        except RedisError:
            return PeerReply(False, "协作空间暂不可用，提交状态未知。")
        if state != "queued":
            failures = {
                "offline": "目标同伴当前不在线。",
                "conflict": "该协作编号已用于另一份请求。",
                "busy": "目标同伴的协作队列已满。",
            }
            return PeerReply(False, failures.get(state, _UNAVAILABLE.text))
        return await self._await_result(redis, dialog, time.monotonic() + remaining / 1_000, on_progress)

    async def _await_result(
        self, redis: Redis, dialog: str, deadline: float, on_progress: ProgressCallback | None
    ) -> PeerReply:
        cursor = "0-0"
        while self._redis is redis and self._state != "closed":
            remaining = deadline - time.monotonic()
            try:
                if remaining <= 0:
                    latest = await redis.xrevrange(dialog, count=1)
                    fields = latest[0][1] if latest else {}
                    if fields.get("stage") == "finished":
                        return _reply_from_json(fields.get("reply", ""))
                    return _RUNNING_TIMEOUT if fields.get("stage") == "running" else _TIMEOUT
                batches = await redis.xread(
                    {dialog: cursor}, count=3, block=max(1, min(int(remaining * 1_000), _BLOCK_MS)),
                )
            except RedisError:
                if remaining > 0:
                    await asyncio.sleep(min(remaining, _BLOCK_MS / 1_000))
                    continue
                return _TIMEOUT
            for cursor, fields in _stream_entries(batches, dialog):
                stage = fields.get("stage")
                if stage == "finished":
                    return _reply_from_json(fields.get("reply", ""))
                if on_progress is not None and stage in {"queued", "running"}:
                    await self._notify_progress(on_progress, stage)
        return _UNAVAILABLE

    async def _notify_progress(self, callback: ProgressCallback, stage: str) -> None:
        try:
            result = callback(stage)
            if inspect.isawaitable(result):
                async with asyncio.timeout(1):
                    await asyncio.ensure_future(result)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
            self._progress_errors += 1
        except Exception:
            self._progress_errors += 1

    async def _work(self, redis: Redis) -> None:
        peer_id = self.settings.instance_id
        profile = _json({
            "name": self.settings.instance_name,
            "title": self.settings.instance_title,
            "capabilities": self.settings.instance_capabilities,
        })
        refresh_at = recovery_at = 0.0
        recovery_cursor = "0-0"
        group_ready = False
        while True:
            try:
                now = time.monotonic()
                if now >= refresh_at:
                    broker_now = await self._renew_presence(
                        keys=[self._lease, self._profile_key(peer_id), self._directory],
                        args=[self._token, peer_id, profile, _LEASE_MS, _DIRECTORY_TTL_MS],
                    )
                    if not broker_now:
                        await self._offline("duplicate_id")
                        await asyncio.sleep(1)
                        continue
                    self._lease_until = now + _LEASE_MS / 1_000
                    await self._refresh_directory(redis, broker_now)
                    await self._refresh_observations(redis)
                    refresh_at = now + _REFRESH_SECONDS
                if not group_ready:
                    try:
                        await redis.xgroup_create(self._inbox, _GROUP, id="0-0", mkstream=True)
                    except ResponseError as exc:
                        if not str(exc).startswith("BUSYGROUP"):
                            raise
                    await redis.pexpire(self._inbox, _DIALOG_RETENTION_MS + 300_000)
                    group_ready = True
                self._state = "online"
                if self._online():
                    self._ready.set()
                capacity = _HANDLER_LIMIT - len(self._inbound)
                if capacity <= 0:
                    await asyncio.wait(tuple(self._inbound.values()), timeout=_BLOCK_MS / 1_000,
                                       return_when=asyncio.FIRST_COMPLETED)
                    continue
                if now >= recovery_at:
                    recovery_cursor, claimed, _ = await redis.xautoclaim(
                        self._inbox, _GROUP, peer_id, _CLAIM_IDLE_MS, recovery_cursor, count=capacity,
                    )
                    self._schedule(claimed)
                    recovery_at = now + (_REFRESH_SECONDS if recovery_cursor == "0-0" else 0)
                    if claimed:
                        continue
                batches = await redis.xreadgroup(
                    _GROUP, peer_id, {self._inbox: ">"}, count=capacity, block=_BLOCK_MS,
                )
                self._schedule(_stream_entries(batches, self._inbox))
            except RedisError as exc:
                group_ready = False
                recovery_at, recovery_cursor = 0.0, "0-0"
                if isinstance(exc, ResponseError) and str(exc).startswith("NOGROUP"):
                    continue
                refresh_at = 0.0
                await self._offline("unavailable")
                await asyncio.sleep(1)

    async def _offline(self, state: str) -> None:
        self._state = state
        self._ready.clear()
        self._lease_until = 0
        self._peers = ()
        await self._cancel_inbound()

    async def _cancel_inbound(self) -> None:
        tasks = tuple(self._inbound.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _refresh_directory(self, redis: Redis, broker_now: int) -> None:
        indexed = await redis.zrevrange(self._directory, 0, _DIRECTORY_LIMIT - 1, withscores=True)
        others = [(peer_id, seen) for peer_id, seen in indexed
                  if peer_id != self.settings.instance_id and valid_id(peer_id)]
        peers: list[PeerProfile] = []
        known: list[tuple[PeerProfile, float]] = []
        if others:
            keys = [key for peer_id, _ in others for key in (self._profile_key(peer_id), self._lease_key(peer_id))]
            values = await redis.mget(keys)
            now = time.monotonic()
            for (peer_id, seen), raw, lease in zip(others, values[::2], values[1::2], strict=True):
                profile = _profile_from_json(peer_id, raw) if raw else None
                if profile is not None:
                    known.append((profile, now + (seen + _DIRECTORY_TTL_MS - broker_now) / 1_000))
                    if lease:
                        peers.append(profile)
        self._known = tuple(known)
        self._peers = tuple(sorted(peers, key=lambda profile: profile.peer_id))

    async def _refresh_observations(self, redis: Redis) -> None:
        if self._observation_cursor is None:
            entries = reversed(await redis.xrevrange(self._observation_stream, count=_OBSERVATION_LIMIT))
        else:
            entries = await redis.xrange(self._observation_stream, min=f"({self._observation_cursor}",
                                        count=_OBSERVATION_LIMIT)
        for entry_id, fields in entries:
            self._observation_cursor = entry_id
            peer_id, observation_id, capability = (
                fields.get("peer_id", ""), fields.get("observation_id", ""), fields.get("capability", "")
            )
            if (peer_id != self.settings.instance_id and valid_id(peer_id)
                    and valid_id(observation_id, 128) and capability in PEER_CAPABILITIES):
                try:
                    observed_at = datetime.fromtimestamp(int(entry_id.split("-")[0]) / 1_000, UTC).isoformat()
                except (ValueError, OSError, OverflowError):
                    continue
                identity = peer_id, observation_id
                self._observations[identity] = PeerObservation(peer_id, observation_id, capability, observed_at)
                self._observations.move_to_end(identity)
                if len(self._observations) > _OBSERVATION_LIMIT:
                    self._observations.popitem(last=False)

    def _schedule(self, entries: list[tuple[str, dict[str, str]]]) -> None:
        for entry_id, fields in entries:
            if entry_id not in self._inbound:
                task = asyncio.create_task(self._receive(entry_id, fields))
                self._inbound[entry_id] = task
                task.add_done_callback(partial(self._delivery_done, entry_id))

    def _delivery_done(self, entry_id: str, task: asyncio.Task[None]) -> None:
        self._inbound.pop(entry_id, None)
        if not task.cancelled() and task.exception() is not None:
            self._delivery_errors += 1

    async def _receive(self, entry_id: str, fields: dict[str, str]) -> None:
        requester_id = fields.get("requester_id", "")
        peer_id = fields.get("peer_id", "")
        request_id = fields.get("request_id", "")
        instruction = fields.get("instruction", "")
        capability = fields.get("capability", "")
        source = fields.get("source_needed") or None
        if (not valid_id(requester_id) or requester_id == self.settings.instance_id
                or peer_id != self.settings.instance_id
                or not _valid_dialog(peer_id, request_id, instruction, capability, source)):
            await self._transition(entry_id, self._inbox, "discard")
            return
        dialog = self._dialog_key(requester_id, request_id)
        loop = asyncio.get_running_loop()
        began = loop.time()
        transition = await self._transition(entry_id, dialog, "begin")
        if transition[0] != "running" or not self._online():
            return
        _, deadline, remaining_ms = transition
        request = PeerRequest(request_id, requester_id, peer_id, instruction, capability, deadline / 1_000, source)
        stop_at = began + remaining_ms / 1_000
        if loop.time() >= stop_at:
            await self._transition(entry_id, dialog, "finish", _RUNNING_TIMEOUT)
            return
        try:
            async with asyncio.timeout_at(stop_at):
                reply = _checked_reply(await self._handler(request))
        except TimeoutError:
            reply = _RUNNING_TIMEOUT
        except Exception:
            reply = _HANDLER_FAILURE
        await self._transition(entry_id, dialog, "finish", reply)

    async def _transition(
        self, entry_id: str, dialog: str, action: str, reply: PeerReply = _HANDLER_FAILURE
    ) -> list:
        return await self._update_delivery(
            keys=[self._lease, self._inbox, dialog],
            args=[self._token, _GROUP, entry_id, action, _reply_json(reply),
                  _reply_json(_TIMEOUT), _reply_json(_RUNNING_TIMEOUT), _reply_json(_INTERRUPTED)],
        )
