"""Persist the immutable diff that accompanies a merge approval."""

from __future__ import annotations

import os
import re
from pathlib import Path

from human_agent.contracts import WorktreeSpec
from human_agent.ports import WorktreeManagerPort


def save_worktree_patch(
    worktrees: WorktreeManagerPort, workspace: Path, logs_dir: Path, task_id: str,
    spec: WorktreeSpec, base_ref: str, commit_sha: str, *, logical_log_prefix: str | None = None,
) -> str | None:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", task_id):
        raise ValueError("任务标识无效。")
    patch = worktrees.diff(spec, base_ref, head_ref=commit_sha)
    patch_path = logs_dir / f"{task_id}_changes.patch"
    fd = os.open(patch_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace") as stream:
        stream.write(patch)
    if logical_log_prefix:
        return f"{logical_log_prefix}/{patch_path.name}"
    return patch_path.relative_to(workspace).as_posix() if patch_path.is_relative_to(workspace) else None
