"""Offline trials are tied to one predeclared image, script and attempt."""

from collections.abc import Callable
from typing import Protocol


class TrialRunner(Protocol):
    def environment(self) -> dict: ...
    def run(self, trial: dict, inputs: dict, authorized: Callable[[], bool]) -> dict: ...
    def cleanup(self, trial: dict) -> bool: ...
