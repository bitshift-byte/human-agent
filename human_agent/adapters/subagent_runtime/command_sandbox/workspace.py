"""Workspace boundaries shared by file tools and command snapshots."""

from __future__ import annotations

import os
import shutil
import stat
import sys
import unicodedata
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from ctypes import CDLL, c_char_p, c_int, c_uint32
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from typing import BinaryIO
from uuid import uuid4

from .file_access import PinnedDirectory, is_reparse_point, open_directory

_FICLONE = 0x40049409
_FCLONEFILEAT = None
if sys.platform == "darwin":
    _libc = CDLL(None, use_errno=True)
    _candidate = getattr(_libc, "fclonefileat", None)
    if _candidate is not None:
        _candidate.argtypes = (c_int, c_int, c_char_p, c_uint32)
        _candidate.restype = c_int
        _FCLONEFILEAT = _candidate


def clone_fd_cow(source_fd: int, destination: Path) -> bool:
    """Create an independent Copy-on-Write clone of source_fd at destination (st_nlink == 1)."""
    if sys.platform == "darwin" and _FCLONEFILEAT is not None:
        try:
            dir_fd = os.open(destination.parent, os.O_RDONLY)
        except OSError:
            return False
        try:
            return _FCLONEFILEAT(source_fd, dir_fd, os.fsencode(destination.name), 0) == 0
        finally:
            os.close(dir_fd)
    if sys.platform == "linux":
        import fcntl
        try:
            dst_fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError:
            return False
        try:
            fcntl.ioctl(dst_fd, _FICLONE, source_fd)
            return True
        except OSError:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                return False
            return False
        finally:
            os.close(dst_fd)
    return False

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
    "target", "dist", "build", "out", "output", "coverage", ".angular", "__pypackages__", "storybook-static",
    ".alma-snapshots",
}
_SNAPSHOT_EXCLUDED_PATHS = {
    ("desktop", "src-tauri", "target"),
    ("desktop", "src-tauri", "engine"),
    ("desktop", "src-tauri", "binaries"),
}
_PRIVATE_LOG_DIRECTORIES = {"conversation_acceptance", "native_supervisor_acceptance"}
_DATABASE_SUFFIXES = ("", "-wal", "-shm", "-journal")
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
        alias_roots: Collection[Path] = (),
        allowed_files: Collection[Path] | None = None,
    ) -> None:
        self.root = root.resolve()
        self._alias_roots = tuple(Path(p).resolve() for p in alias_roots)
        self._allowed_files: set[tuple[str, ...]] | None = None
        self._allowed_prefixes: set[tuple[str, ...]] = set()
        if allowed_files is not None:
            self._allowed_files = set()
            self._allowed_prefixes.add(())
            for entry in allowed_files:
                path = Path(entry)
                if path.is_absolute():
                    resolved = path.resolve()
                    if not resolved.is_relative_to(self.root):
                        continue
                    rel = resolved.relative_to(self.root)
                else:
                    rel = path
                parts = _normalized_parts(rel)
                if not parts or any(part in ("", ".", "..") for part in parts):
                    continue
                self._allowed_files.add(parts)
                for idx in range(1, len(parts)):
                    self._allowed_prefixes.add(parts[:idx])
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
        raw = Path(value)
        if raw.is_absolute():
            # Resolve symlink aliases (e.g. /var -> /private/var on macOS) and worktree/main roots.
            resolved = raw.resolve()
            matched_root = next((r for r in (self.root, *self._alias_roots) if resolved.is_relative_to(r)), None)
            if matched_root is not None:
                path = resolved.relative_to(matched_root)
            elif len(raw.parts) == 2 and not resolved.exists():
                # Preserve existing leading-slash workspace-root shorthand (e.g. "/周报.md").
                path = Path(value.lstrip("/"))
            else:
                raise WorkspaceBoundaryError("这个工作区路径受保护或超出工作区范围。")
        else:
            path = raw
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
        if any(parts[:len(private)] == private for private in self._private_paths):
            return False
        if self._allowed_files is not None:
            return parts in self._allowed_files or parts in self._allowed_prefixes
        return True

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
        """Copy permitted regular files into a private staging directory (preferring OS CoW clones)."""
        ext_set = {ext.lower().lstrip(".") for ext in extensions if ext}
        with TemporaryDirectory(prefix=_SNAPSHOT_TEMP_PREFIX) as temp:
            root = Path(temp).resolve() / "workspace"
            root.mkdir()
            root.chmod(0o755)
            pending = [relative]
            try:
                files = self.entries(relative)
            except NotADirectoryError:
                # Preserve the relative path for searching a single regular file.
                if (
                    (not ext_set or relative.suffix.lower().lstrip(".") in ext_set)
                    and (max_file_bytes is None or self.open_stat_size(relative) <= max_file_bytes)
                ):
                    (root / relative).parent.mkdir(parents=True, exist_ok=True)
                    self._copy_file(relative, root / relative, preserve_mode=preserve_mode)
                yield root
                return
            while pending:
                directory = pending.pop()
                (root / directory).mkdir(parents=True, exist_ok=True)
                (root / directory).chmod(0o755)
                entries = files if directory == relative else self.entries(directory)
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
                        self._copy_file(path, root / path, preserve_mode=preserve_mode)
            yield root

    def open_stat_size(self, relative: Path) -> int:
        with self.open_file(relative) as source:
            return os.fstat(source.fileno()).st_size

    def _copy_file(self, relative: Path, destination: Path, *, preserve_mode: bool) -> int:
        with self.open_file(relative) as source:
            info = os.fstat(source.fileno())
            if not clone_fd_cow(source.fileno(), destination):
                with destination.open("wb") as target:
                    shutil.copyfileobj(source, target, length=1024 * 1024)
            destination.chmod((info.st_mode & 0o777) if preserve_mode else 0o644 | (info.st_mode & 0o111))
            return info.st_size
