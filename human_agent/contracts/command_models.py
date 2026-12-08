"""A command receipt from a sandbox, independent of execution backend."""

from typing import NotRequired, TypedDict


class CommandArtifact(TypedDict):
    executed: bool
    exit_code: int | None
    command: str
    backend: NotRequired[str]
    timed_out: NotRequired[bool]
