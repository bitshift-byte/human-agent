"""Keep one Human Agent process in charge of each workspace and SQLite database."""

from __future__ import annotations

import errno
import fcntl
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path


class WorkspaceAlreadyRunningError(RuntimeError):
    """Another Human Agent process owns one of the requested resources."""


def workspace_run_lock_paths(workspace: Path, db_path: str | Path) -> tuple[Path, ...]:
    workspace_lock = workspace.resolve() / ".human-agent-workspace.lock"
    if str(db_path) == ":memory:":
        return (workspace_lock,)
    database = Path(db_path).resolve()
    database_lock = database.with_name(f".{database.name}.human-agent-db.lock")
    return workspace_lock, database_lock


@contextmanager
def workspace_run_lock(workspace: Path, db_path: str | Path) -> Iterator[None]:
    """Hold both nonblocking POSIX locks until the application stops or exits."""
    with ExitStack() as resources:
        for path in workspace_run_lock_paths(workspace, db_path):
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            resources.callback(os.close, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
                    raise
                raise WorkspaceAlreadyRunningError(
                    f"另一个 Human Agent 进程正在使用此工作区或数据库（{path}）。"
                ) from None
        # Keep the lock file in place so future contenders open the same inode.
        yield
