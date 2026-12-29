"""Priority Actor mailbox & read-only EEG tap bus."""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections import defaultdict
from contextlib import nullcontext
from typing import Awaitable, Callable

from human_agent.contracts import EventKind, NeuralEvent, bind_trace

AsyncHandler = Callable[[NeuralEvent], Awaitable[None]]
TapCallback = Callable[[NeuralEvent], None]
Mailbox = asyncio.PriorityQueue[tuple[int, int, NeuralEvent]]
logger = logging.getLogger(__name__)


class NerveBus:
    """Central nervous event backbone.

    - Orders queued events by SignalLamp (RED=1 > YELLOW=2 > GREEN=3) then FIFO sequence.
    - Isolates read-only EEG taps (e.g. Web Dashboard) so observer errors never affect the brain.
    """

    def __init__(self, max_queue_size: int = 512) -> None:
        self._max_queue_size = max_queue_size
        self._control: Mailbox = asyncio.PriorityQueue(maxsize=max_queue_size)
        self._conversations: dict[str, Mailbox] = {}
        self._queued_turns: dict[str, tuple[str, str]] = {}
        self._conversation_slots = asyncio.Semaphore(4)
        self._waiting_turns = 0
        self._observations: Mailbox = asyncio.PriorityQueue(maxsize=max_queue_size)
        self._conversational_kinds: set[EventKind] = set()
        self._pending = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._seq = itertools.count(1)
        self._handlers: dict[EventKind, list[AsyncHandler]] = defaultdict(list)
        self._taps: list[TapCallback] = []
        self._workers: set[asyncio.Task[None]] = set()

    def subscribe(self, kind: EventKind, handler: AsyncHandler, *, conversation: bool = False) -> None:
        self._handlers[kind].append(handler)
        if conversation:
            self._conversational_kinds.add(kind)

    @property
    def waiting_for_conversation(self) -> bool:
        return self._waiting_turns > 0

    def waiting_in_session(self, session_id: str) -> bool:
        return any(sid == session_id for sid, _ in self._queued_turns.values())

    def queued_sessions(self, request_id: str) -> set[str]:
        return {sid for sid, rid in self._queued_turns.values() if rid == request_id}

    def cancel_queued_turn(self, session_id: str, request_id: str) -> bool:
        for event_id, key in self._queued_turns.items():
            if key == (session_id, request_id):
                del self._queued_turns[event_id]
                return True
        return False

    def tap(self, callback: TapCallback) -> Callable[[], None]:
        """Attach a read-only observer (EEG monitor). Returns an unsubscribe function."""
        self._taps.append(callback)

        def _unsub() -> None:
            if callback in self._taps:
                self._taps.remove(callback)

        return _unsub

    def emit_nowait(self, event: NeuralEvent) -> None:
        """Non-blocking fire-and-forget emission onto the priority nerve bus."""
        if self._handlers.get(event.kind):
            new_session = None
            if event.kind in self._conversational_kinds:
                # Keep the backlog bounded across all sessions, including those waiting for a slot.
                if 0 < self._max_queue_size <= self._waiting_turns:
                    raise asyncio.QueueFull
                session = str(event.payload.get("session_id") or "")
                if session not in self._conversations:
                    new_session = session
                    self._conversations[session] = asyncio.PriorityQueue()
                queue = self._conversations[session]
                self._waiting_turns += 1
                self._queued_turns[event.event_id] = (session, str(event.payload.get("request_id") or event.event_id))
            else:
                queue = self._observations if event.kind == EventKind.OBSERVATION_RECEIVED else self._control
            queue.put_nowait((int(event.lamp), next(self._seq), event))
            self._pending += 1
            self._idle.clear()
            if new_session is not None and self._workers:
                self._start_session(new_session)

        for tap_cb in list(self._taps):
            try:
                tap_cb(event)
            except Exception:
                # Observer errors must never propagate into the brain microkernel.
                logger.warning("NerveBus tap observer failed for %s", event.kind.value, exc_info=True)

    async def publish(self, event: NeuralEvent) -> None:
        self.emit_nowait(event)

    async def drain_until_idle(self, timeout: float = 5.0) -> None:
        """Wait until all currently queued neural impulses finish processing."""
        await asyncio.wait_for(self._idle.wait(), timeout=timeout)

    def start(self) -> None:
        if not self._workers:
            self._workers = {
                asyncio.create_task(self._loop(self._control), name="nerve-bus-control"),
                asyncio.create_task(self._loop(self._observations), name="nerve-bus-observations"),
            }
            for session in self._conversations:
                self._start_session(session)

    def _start_session(self, session: str) -> None:
        task = asyncio.create_task(self._serve_session(session), name="nerve-bus-conversation")
        self._workers.add(task)
        task.add_done_callback(self._workers.discard)

    async def _serve_session(self, session: str) -> None:
        # One consumer per nonempty session preserves ordering even when a model call stalls.
        queue = self._conversations[session]
        try:
            while not queue.empty():
                async with self._conversation_slots:
                    self._waiting_turns -= 1
                    await self._consume(queue)
        finally:
            self._conversations.pop(session, None)

    async def stop(self) -> None:
        workers = tuple(self._workers)
        self._workers.clear()
        for worker in workers:
            worker.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
        self._conversations.clear()
        self._queued_turns.clear()
        self._waiting_turns = 0
        for queue in (self._control, self._observations):
            while not queue.empty():
                queue.get_nowait()
                queue.task_done()
        self._pending = 0
        self._idle.set()

    async def _loop(self, queue: Mailbox) -> None:
        while True:
            await self._consume(queue)

    async def _consume(self, queue: Mailbox) -> None:
        _, _, event = await queue.get()
        try:
            if event.kind in self._conversational_kinds and self._queued_turns.pop(event.event_id, None) is None:
                return  # Already interrupted while waiting in this session or for a global slot.
            with bind_trace(event.trace_id, event.span_id, event.parent_span_id) if event.trace_id else nullcontext():
                for handler in list(self._handlers.get(event.kind, [])):
                    try:
                        await handler(event)
                    except Exception:
                        logger.exception("Failed to handle %s", event.kind.value)
        finally:
            queue.task_done()
            self._pending -= 1
            if not self._pending:
                self._idle.set()
