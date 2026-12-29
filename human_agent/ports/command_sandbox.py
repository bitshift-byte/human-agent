"""Command isolation port shared by workspace tools and worktree verification."""

from __future__ import annotations

from collections.abc import Collection
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol

from human_agent.contracts import CommandArtifact, MountSpec


class CommandWorkspace(Protocol):
    root: Path

    def snapshot(self, relative: Path = Path(".")) -> AbstractContextManager[Path]: ...


class CommandSandboxPort(Protocol):
    def is_available(self) -> tuple[bool, str]: ...

    def execute(
        self, workspace: CommandWorkspace, command: str, *, allow_write: bool = False, timeout_s: int = 15,
        mounts: Collection[MountSpec] = (),
    ) -> tuple[str, CommandArtifact]: ...
