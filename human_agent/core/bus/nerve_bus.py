"""Priority Actor mailbox & read-only EEG tap bus."""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections import defaultdict
from typing import Awaitable, Callable

from human_agent.contracts import EventKind, NeuralEvent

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
        self._control: Mailbox = asyncio.PriorityQueue(maxsize=max_queue_size)
        self._conversation: Mailbox = asyncio.PriorityQueue(maxsize=max_queue_size)
        self._observations: Mailbox = asyncio.PriorityQueue(maxsize=max_queue_size)
        self._conversational_kinds: set[EventKind] = set()
        self._pending = 0
        self._idle = asyncio.Event()
        self._idle.set()
        self._seq = itertools.count(1)
        self._handlers: dict[EventKind, list[AsyncHandler]] = defaultdict(list)
        self._taps: list[TapCallback] = []
        self._workers: list[asyncio.Task[None]] = []

    def subscribe(self, kind: EventKind, handler: AsyncHandler, *, conversation: bool = False) -> None:
        self._handlers[kind].append(handler)
        if conversation:
            self._conversational_kinds.add(kind)

    @property
    def waiting_for_conversation(self) -> bool:
        return not self._conversation.empty()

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
            if event.kind == EventKind.OBSERVATION_RECEIVED:
                queue = self._observations
            else:
                queue = self._conversation if event.kind in self._conversational_kinds else self._control
            queue.put_nowait((int(event.lamp), next(self._seq), event))
            self._pending += 1
            self._idle.clear()

        for tap_cb in list(self._taps):
            try:
                tap_cb(event)
            except Exception:
                # Observer errors must never propagate into the brain microkernel.
                pass

    async def publish(self, event: NeuralEvent) -> None:
        self.emit_nowait(event)

    async def drain_until_idle(self, timeout: float = 5.0) -> None:
        """Wait until all currently queued neural impulses finish processing."""
        await asyncio.wait_for(self._idle.wait(), timeout=timeout)

    def start(self) -> None:
        if not self._workers:
            self._workers = [
                asyncio.create_task(self._loop(self._control), name="nerve-bus-control"),
                asyncio.create_task(self._loop(self._conversation), name="nerve-bus-conversation"),
                asyncio.create_task(self._loop(self._observations), name="nerve-bus-observations"),
            ]

    async def stop(self) -> None:
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        for queue in (self._control, self._conversation, self._observations):
            while not queue.empty():
                queue.get_nowait()
                queue.task_done()
        self._pending = 0
        self._idle.set()

    async def _loop(self, queue: Mailbox) -> None:
        while True:
            _, _, event = await queue.get()
            try:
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
