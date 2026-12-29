"""Persist the immutable diff that accompanies a merge approval."""

from __future__ import annotations

import os
import string
from pathlib import Path

from human_agent.contracts import WorktreeSpec
from human_agent.ports import WorktreeManagerPort

_TASK_ID_CHARS = frozenset(string.ascii_letters + string.digits + "_-")


def _is_valid_task_id(value: str) -> bool:
    return 1 <= len(value) <= 96 and all(ch in _TASK_ID_CHARS for ch in value)


def save_worktree_patch(
    worktrees: WorktreeManagerPort, workspace: Path, logs_dir: Path, task_id: str,
    spec: WorktreeSpec, base_ref: str, commit_sha: str, *, logical_log_prefix: str | None = None,
) -> str | None:
    if not _is_valid_task_id(task_id):
        raise ValueError("任务标识无效。")
    patch = worktrees.diff(spec, base_ref, head_ref=commit_sha)
    patch_path = logs_dir / f"{task_id}_changes.patch"
    fd = os.open(patch_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace") as stream:
        stream.write(patch)
    if logical_log_prefix:
        return f"{logical_log_prefix}/{patch_path.name}"
    return patch_path.relative_to(workspace).as_posix() if patch_path.is_relative_to(workspace) else None
