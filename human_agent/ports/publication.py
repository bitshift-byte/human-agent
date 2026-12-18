"""Port for isolating a single text output and conditionally publishing it."""
from contextlib import AbstractContextManager
from typing import Callable, Protocol

from human_agent.contracts import VerifiedFile

Readback = Callable[[], VerifiedFile | None]


class PublicationPort(Protocol):
    def pin(self, spec: dict) -> None: ...
    def scope(self, spec: dict) -> AbstractContextManager: ...
    def candidate(self, receipt: Readback) -> str: ...
    def publish(self, receipt: Readback, text: str) -> Readback: ...
