"""Workspace revision operations for isolated execution and approved integration."""

from __future__ import annotations

from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol

from human_agent.contracts import WorktreeSpec


class WorktreeError(RuntimeError):
    """A worktree operation failed without permission to modify the main checkout."""


class WorktreeManagerPort(Protocol):
    def is_git_repo(self) -> bool: ...

    def has_baseline(self) -> bool: ...

    def inspect_baseline_bootstrap(self) -> str | None: ...

    def bootstrap_baseline(self) -> tuple[str, str]: ...

    def current_target(self) -> tuple[str, str]: ...

    def create_worktree(
        self, task_id: str, branch_name: str, base_ref: str | None = None, read_only: bool = False,
    ) -> WorktreeSpec: ...

    def inspect_changes(
        self, spec: WorktreeSpec, *, scope_paths: list[str] | None = None,
    ) -> tuple[str | None, list[str], str]: ...

    def summarize(self, spec: WorktreeSpec, base_ref: str, *, head_ref: str = "HEAD") -> tuple[str, list[str], str]: ...

    def diff(self, spec: WorktreeSpec, base_ref: str, *, head_ref: str = "HEAD") -> str: ...

    def snapshot_commit(self, commit_sha: str) -> AbstractContextManager[Path]: ...

    def merge_branches_into_integration(
        self, plan_id: str, branches: list[str], base_ref: str | None = None,
    ) -> tuple[WorktreeSpec, list[str]]: ...

    def integrate_branch(self, spec: WorktreeSpec, branch: str) -> list[str]: ...

    def merge_to_main(
        self, branch_name: str, commit_message: str, *, expected_commit: str, expected_target: tuple[str, str],
    ) -> bool: ...

    def cleanup_worktree(self, spec: WorktreeSpec, delete_branch: bool = False) -> None: ...


class WorktreeRegistryPort(Protocol):
    def for_workspace(self, workspace: Path) -> WorktreeManagerPort: ...
