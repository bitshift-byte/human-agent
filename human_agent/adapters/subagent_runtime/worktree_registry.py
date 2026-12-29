"""Thread-safe per-workspace WorktreeManager registry."""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path
from threading import RLock

from human_agent.ports import WorktreeManagerPort

from .worktree import build_worktree_manager


class WorktreeRegistry:
    """Cache WorktreeManagerPort instances keyed by resolved workspace path."""

    def __init__(
        self,
        default_workspace: Path,
        default_worktrees: WorktreeManagerPort,
        *,
        managed_paths: Collection[Path] = (),
        backend: str = "auto",
    ) -> None:
        self._default_workspace = default_workspace.resolve(strict=False)
        self._default_worktrees = default_worktrees
        self._managed_paths = tuple(managed_paths)
        self._backend = backend
        self._lock = RLock()
        self._cache: dict[Path, WorktreeManagerPort] = {self._default_workspace: default_worktrees}

    def for_workspace(self, workspace: Path) -> WorktreeManagerPort:
        resolved = workspace.resolve(strict=False)
        if resolved == self._default_workspace:
            return self._default_worktrees
        with self._lock:
            existing = self._cache.get(resolved)
            if existing is not None:
                return existing
            manager = build_worktree_manager(
                resolved, managed_paths=self._managed_paths, backend=self._backend,
            )
            self._cache[resolved] = manager
            return manager
