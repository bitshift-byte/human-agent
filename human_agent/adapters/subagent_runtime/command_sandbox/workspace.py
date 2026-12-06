"""Workspace boundaries shared by file tools and command snapshots."""

from __future__ import annotations

import os
import stat
import unicodedata
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO
from uuid import uuid4

_PRIVATE_NAMES = {
    ".git", ".env", ".envrc", ".venv", ".ssh", ".aws", ".docker", ".netrc", ".npmrc", ".pypirc",
    "__pycache__", "node_modules", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".sleep_cursor", "supervisor.log", "neural_events.jsonl", "dashboard_process.log",
    ".human-agent", ".human-agent-worktrees", ".cli-state",
}
_PRIVATE_LOG_DIRECTORIES = {"conversation_acceptance", "native_supervisor_acceptance"}
_DATABASE_SUFFIXES = ("", "-wal", "-shm", "-journal")
_MAX_SNAPSHOT_ENTRIES = 5000
_MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
_WRITE_TEMP_PREFIX = ".human-agent-write-"
_SNAPSHOT_TEMP_PREFIX = "human-agent-workspace-"


class WorkspaceBoundaryError(ValueError):
    """Requested input is outside the file tool's permitted workspace."""


def _ordinary_file(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _normalized_parts(path: Path) -> tuple[str, ...]:
    return tuple(unicodedata.normalize("NFC", part).casefold() for part in path.parts)


class WorkspaceFiles:
    def __init__(
        self, root: Path, protected_paths: Collection[Path] = (), *, write_roots: Collection[Path] | None = None,
    ) -> None:
        self.root = root.resolve()
        self._write_roots: set[tuple[str, ...]] | None = None
        if write_roots is not None:
            self._write_roots = set()
            for entry in write_roots:
                path = Path(os.path.abspath(self.root / entry))
                if path.is_relative_to(self.root):
                    self._write_roots.add(_normalized_parts(path.relative_to(self.root)))
                elif self.root.is_relative_to(path):
                    self._write_roots.add(())
        self._private_paths: set[tuple[str, ...]] = set()
        for path in (Path("data/brain.db"), *protected_paths):
            absolute = Path(os.path.abspath(self.root / path))
            for candidate in {absolute, absolute.resolve()}:
                if candidate.is_relative_to(self.root) and candidate != self.root:
                    parts = _normalized_parts(candidate.relative_to(self.root))
                    for suffix in _DATABASE_SUFFIXES:
                        self._private_paths.add((*parts[:-1], parts[-1] + suffix))

    def relative_path(self, value: str) -> Path:
        path = Path(value.lstrip("/"))
        if not self._allowed(path):
            raise WorkspaceBoundaryError("这个工作区路径受保护或超出工作区范围。")
        return path

    def _allowed(self, path: Path) -> bool:
        if path.is_absolute():
            return False
        parts = _normalized_parts(path)
        if any(
            part == ".." or "\0" in part or part in _PRIVATE_NAMES
            or part.startswith((".env.", _WRITE_TEMP_PREFIX, _SNAPSHOT_TEMP_PREFIX))
            or part.endswith(("_react_trace.json", "_cli.jsonl", "_changes.patch"))
            for part in parts
        ):
            return False
        if parts[:2] == ("data", "logs") and len(parts) > 2:
            if parts[2] in _PRIVATE_LOG_DIRECTORIES or parts[2].startswith("dashboard_session_"):
                return False
        return not any(parts[:len(private)] == private for private in self._private_paths)

    @contextmanager
    def _directory(self, relative: Path, *, create: bool = False) -> Iterator[int]:
        if not self._allowed(relative):
            raise WorkspaceBoundaryError("这个工作区路径受保护或超出工作区范围。")
        # Open each component relative to the already validated parent directory.
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(self.root, flags)
        try:
            for part in relative.parts:
                if create:
                    try:
                        os.mkdir(part, dir_fd=fd)
                    except FileExistsError:
                        pass
                subdirectory = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = subdirectory
            yield fd
        finally:
            os.close(fd)

    def entries(self, relative: Path) -> list[tuple[Path, os.stat_result]]:
        visible = []
        with self._directory(relative) as fd, os.scandir(fd) as items:
            for entry in items:
                path = relative / entry.name
                if not self._allowed(path):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(info.st_mode) or _ordinary_file(info):
                    visible.append((path, info))
        return sorted(visible, key=lambda item: item[0])

    @contextmanager
    def open_file(self, relative: Path) -> Iterator[BinaryIO]:
        if not relative.parts or not self._allowed(relative):
            raise WorkspaceBoundaryError("这个工作区路径受保护或超出工作区范围。")
        with self._directory(relative.parent) as parent_fd:
            info = os.stat(relative.name, dir_fd=parent_fd, follow_symlinks=False)
            if not _ordinary_file(info):
                raise WorkspaceBoundaryError("只能访问工作区内无链接的常规文件。")
            fd = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
            with os.fdopen(fd, "rb") as stream:
                if not _ordinary_file(os.fstat(stream.fileno())):
                    raise WorkspaceBoundaryError("只能访问工作区内无链接的常规文件。")
                yield stream

    def write_text(self, relative: Path, content: str) -> None:
        if not relative.parts or not self._allowed(relative):
            raise WorkspaceBoundaryError("这个工作区路径受保护或超出工作区范围。")
        parts = _normalized_parts(relative)
        if self._write_roots is not None and not any(parts[:len(root)] == root for root in self._write_roots):
            raise WorkspaceBoundaryError("当前工作区包含正在运行的应用。文件可以保存到 data/artifacts/。")
        with self._directory(relative.parent, create=True) as parent_fd:
            try:
                existing = os.stat(relative.name, dir_fd=parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                existing = None
            if existing is not None and not _ordinary_file(existing):
                raise WorkspaceBoundaryError("只能写入工作区内无链接的常规文件。")

            temporary = _WRITE_TEMP_PREFIX + uuid4().hex
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            fd = os.open(temporary, flags, 0o666, dir_fd=parent_fd)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    if existing is not None:
                        os.fchmod(stream.fileno(), existing.st_mode & 0o777)
                    stream.write(content)
                os.replace(temporary, relative.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            finally:
                try:
                    os.unlink(temporary, dir_fd=parent_fd)
                except FileNotFoundError:
                    pass

    @contextmanager
    def snapshot(self, relative: Path = Path(".")) -> Iterator[Path]:
        """Copy permitted regular files into a private, bounded staging directory."""
        with TemporaryDirectory(prefix=_SNAPSHOT_TEMP_PREFIX) as temp:
            root = Path(temp).resolve() / "workspace"
            root.mkdir()
            root.chmod(0o755)
            pending = [relative]
            entry_count = 0
            remaining = _MAX_SNAPSHOT_BYTES
            try:
                files = self.entries(relative)
            except NotADirectoryError:
                # Preserve the relative path for searching a single regular file.
                (root / relative).parent.mkdir(parents=True, exist_ok=True)
                self._copy_file(relative, root / relative, remaining)
                yield root
                return
            while pending:
                directory = pending.pop()
                (root / directory).mkdir(parents=True, exist_ok=True)
                (root / directory).chmod(0o755)
                entries = files if directory == relative else self.entries(directory)
                entry_count += len(entries)
                if entry_count > _MAX_SNAPSHOT_ENTRIES:
                    raise WorkspaceBoundaryError("工作区快照包含过多文件，请缩小工作区范围。")
                for path, info in entries:
                    if stat.S_ISDIR(info.st_mode):
                        pending.append(path)
                    else:
                        remaining -= self._copy_file(path, root / path, remaining)
            yield root

    def _copy_file(self, relative: Path, destination: Path, remaining: int) -> int:
        with self.open_file(relative) as source:
            info = os.fstat(source.fileno())
            if info.st_size > remaining:
                raise WorkspaceBoundaryError("工作区快照超出 64 MiB，请缩小工作区范围。")
            copied = 0
            with destination.open("wb") as target:
                while chunk := source.read(min(256 * 1024, remaining - copied + 1)):
                    copied += len(chunk)
                    if copied > remaining:
                        raise WorkspaceBoundaryError("工作区快照超出 64 MiB，请缩小工作区范围。")
                    target.write(chunk)
            destination.chmod(0o644 | (info.st_mode & 0o111))
        return copied
