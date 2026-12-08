"""Keep one Human Agent process in charge of each workspace and SQLite database."""

from __future__ import annotations

import errno
import os
import stat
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


def _open_lock(path: Path) -> int:
    if os.name != "nt":
        return os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    flags = os.O_RDWR | os.O_BINARY
    try:
        return os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        previous = path.lstat()
        if not stat.S_ISREG(previous.st_mode) or previous.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PermissionError("工作区锁必须是当前目录中的普通文件。") from None
        fd = os.open(path, flags)
        if not os.path.samestat(previous, os.fstat(fd)):
            os.close(fd)
            raise PermissionError("工作区锁在打开期间发生变化。") from None
        return fd


def _try_lock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def workspace_run_lock(workspace: Path, db_path: str | Path) -> Iterator[None]:
    """Hold nonblocking workspace and database locks for the lifetime of the process."""
    with ExitStack() as resources:
        for path in workspace_run_lock_paths(workspace, db_path):
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = _open_lock(path)
            resources.callback(os.close, fd)
            try:
                _try_lock(fd)
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK}:
                    raise
                raise WorkspaceAlreadyRunningError(
                    f"另一个 Human Agent 进程正在使用此工作区或数据库（{path}）。"
                ) from None
        # Keep the lock file in place so future contenders open the same inode.
        yield
