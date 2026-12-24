"""Workspace boundaries shared by file tools and command snapshots."""

from __future__ import annotations

import os
import stat
import unicodedata
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import BinaryIO
from uuid import uuid4

from .file_access import PinnedDirectory, is_reparse_point, open_directory

_PRIVATE_NAMES = {
    ".git", ".env", ".envrc", ".venv", "venv", ".ssh", ".aws", ".docker", ".netrc", ".npmrc", ".pypirc",
    "keychains", "brain.db", "brain.db-wal", "brain.db-shm", "brain.db-journal",
    "memory.db", "memory.db-wal", "memory.db-shm", "memory.db-journal",
    "shadow.db", "shadow.db-wal", "shadow.db-shm", "shadow.db-journal",
    "__pycache__", "node_modules", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".tox", ".nox", ".eggs", ".hypothesis", ".cache", ".vite", ".turbo", ".parcel-cache",
    ".next", ".nuxt", ".svelte-kit", ".gradle", "htmlcov", "pods", "deriveddata",
    ".sleep_cursor", "supervisor.log", "neural_events.jsonl", "dashboard_process.log",
    ".human-agent", ".human-agent-worktrees", ".cli-state",
}
_SNAPSHOT_EXCLUDED_DIR_NAMES = {
    "target", "dist", "build", "out", "coverage", ".angular", "__pypackages__", "storybook-static", ".alma-snapshots",
}
_SNAPSHOT_EXCLUDED_PATHS = {
    ("desktop", "src-tauri", "target"),
    ("desktop", "src-tauri", "engine"),
    ("desktop", "src-tauri", "binaries"),
}
_PRIVATE_LOG_DIRECTORIES = {"conversation_acceptance", "native_supervisor_acceptance"}
_DATABASE_SUFFIXES = ("", "-wal", "-shm", "-journal")
_MAX_SNAPSHOT_ENTRIES = 5000
_MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024
_WRITE_TEMP_PREFIX = ".human-agent-write-"
_SNAPSHOT_TEMP_PREFIX = "human-agent-workspace-"
_UNCHECKED = object()


class WorkspaceBoundaryError(ValueError):
    """Requested input is outside the file tool's permitted workspace."""


def _ordinary_file(info: os.stat_result) -> bool:
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not is_reparse_point(info)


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
        if os.name == "nt" and any(
            part.rstrip(". ") != part or ":" in part or PureWindowsPath(part).is_reserved() for part in parts
        ):
            return False
        if any(
            part == ".." or "\0" in part or part in _PRIVATE_NAMES
            or part.startswith((".env.", _WRITE_TEMP_PREFIX, _SNAPSHOT_TEMP_PREFIX))
            or part.endswith(("_react_trace.json", "_cli.jsonl", "_changes.patch", "_verification.log"))
            for part in parts
        ):
            return False
        if parts[:2] == ("data", "logs") and len(parts) > 2:
            if parts[2] in _PRIVATE_LOG_DIRECTORIES or parts[2].startswith("dashboard_session_"):
                return False
        return not any(parts[:len(private)] == private for private in self._private_paths)

    @contextmanager
    def _directory(self, relative: Path, *, create: bool = False) -> Iterator[PinnedDirectory]:
        if not self._allowed(relative):
            raise WorkspaceBoundaryError("这个工作区路径受保护或超出工作区范围。")
        with open_directory(self.root, relative, create=create) as directory:
            yield directory

    def entries(self, relative: Path) -> list[tuple[Path, os.stat_result]]:
        visible = []
        with self._directory(relative) as directory, directory.scan() as items:
            for entry in items:
                path = relative / entry.name
                if not self._allowed(path):
                    continue
                try:
                    info = directory.info(entry.name)
                except FileNotFoundError:
                    continue
                if (stat.S_ISDIR(info.st_mode) and not is_reparse_point(info)) or _ordinary_file(info):
                    visible.append((path, info))
        return sorted(visible, key=lambda item: item[0])

    @contextmanager
    def open_file(self, relative: Path) -> Iterator[BinaryIO]:
        if not relative.parts or not self._allowed(relative):
            raise WorkspaceBoundaryError("这个工作区路径受保护或超出工作区范围。")
        with self._directory(relative.parent) as directory:
            info = directory.info(relative.name)
            if not _ordinary_file(info):
                raise WorkspaceBoundaryError("只能访问工作区内无链接的常规文件。")
            fd = directory.read(relative.name)
            with os.fdopen(fd, "rb") as stream:
                if not _ordinary_file(os.fstat(stream.fileno())):
                    raise WorkspaceBoundaryError("只能访问工作区内无链接的常规文件。")
                yield stream

    def write_text(self, relative: Path, content: str) -> None:
        self.replace_file(relative, content.encode("utf-8"))

    def replace_file(
        self, relative: Path, content: bytes | None, *, expected: bytes | None | object = _UNCHECKED,
        mode: int | None = None,
    ) -> None:
        """Atomically replace a regular file after optionally checking its expected content."""
        if not relative.parts or not self._allowed(relative):
            raise WorkspaceBoundaryError("这个工作区路径受保护或超出工作区范围。")
        parts = _normalized_parts(relative)
        if self._write_roots is not None and not any(parts[:len(root)] == root for root in self._write_roots):
            raise WorkspaceBoundaryError("指定文件超出当前可写范围。")
        create = content is not None and (expected is None or expected is _UNCHECKED)
        with self._directory(relative.parent, create=create) as directory:
            try:
                existing = directory.info(relative.name)
            except FileNotFoundError:
                existing = None
            if existing is not None and not _ordinary_file(existing):
                raise WorkspaceBoundaryError("只能写入工作区内无链接的常规文件。")
            if expected is None and existing is not None:
                raise WorkspaceBoundaryError("文件已存在，不能创建。")
            if isinstance(expected, bytes):
                if existing is None:
                    raise WorkspaceBoundaryError("原文件已不存在。")
                fd = directory.read(relative.name)
                with os.fdopen(fd, "rb") as original:
                    present = os.fstat(original.fileno())
                    if not _ordinary_file(present) or not os.path.samestat(present, existing):
                        raise WorkspaceBoundaryError("原文件已变化。")
                    if original.read(len(expected) + 1) != expected:
                        raise WorkspaceBoundaryError("原文件内容已变化。")
            if content is None:
                directory.unlink(relative.name)
                return

            temporary = _WRITE_TEMP_PREFIX + uuid4().hex
            fd = directory.create(temporary)
            try:
                with os.fdopen(fd, "wb") as stream:
                    if mode is not None or existing is not None:
                        directory.chmod(stream.fileno(), temporary, mode if mode is not None else existing.st_mode & 0o777)
                    stream.write(content)
                directory.replace(temporary, relative.name)
            finally:
                try:
                    directory.unlink(temporary)
                except FileNotFoundError:
                    pass

    @contextmanager
    def snapshot(
        self,
        relative: Path = Path("."),
        *,
        preserve_mode: bool = False,
        extensions: Collection[str] = (),
        max_file_bytes: int | None = None,
    ) -> Iterator[Path]:
        """Copy permitted regular files into a private, bounded staging directory."""
        ext_set = {ext.lower().lstrip(".") for ext in extensions if ext}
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
                if (
                    (not ext_set or relative.suffix.lower().lstrip(".") in ext_set)
                    and (max_file_bytes is None or self.open_stat_size(relative) <= max_file_bytes)
                ):
                    (root / relative).parent.mkdir(parents=True, exist_ok=True)
                    self._copy_file(relative, root / relative, remaining, preserve_mode=preserve_mode)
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
                        parts = _normalized_parts(path)
                        if (
                            parts[-1] in _SNAPSHOT_EXCLUDED_DIR_NAMES
                            or any(parts[:len(prefix)] == prefix for prefix in _SNAPSHOT_EXCLUDED_PATHS)
                        ):
                            continue
                        pending.append(path)
                    else:
                        if ext_set and path.suffix.lower().lstrip(".") not in ext_set:
                            continue
                        if max_file_bytes is not None and info.st_size > max_file_bytes:
                            continue
                        remaining -= self._copy_file(path, root / path, remaining, preserve_mode=preserve_mode)
            yield root

    def open_stat_size(self, relative: Path) -> int:
        with self.open_file(relative) as source:
            return os.fstat(source.fileno()).st_size

    def _copy_file(self, relative: Path, destination: Path, remaining: int, *, preserve_mode: bool) -> int:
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
            destination.chmod((info.st_mode & 0o777) if preserve_mode else 0o644 | (info.st_mode & 0o111))
        return copied
