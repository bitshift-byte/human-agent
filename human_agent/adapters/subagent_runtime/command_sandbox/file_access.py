"""Pinned-directory operations for workspace file tools."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from functools import cache
from pathlib import Path

_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def is_reparse_point(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_file_attributes", 0) & _REPARSE)


class PinnedDirectory:
    def __init__(self, path: Path, descriptor: int | None = None) -> None:
        self.path = path
        self.fd = descriptor

    def scan(self):
        return os.scandir(self.path if self.fd is None else self.fd)

    def info(self, name: str) -> os.stat_result:
        if self.fd is None:
            return (self.path / name).lstat()
        return os.stat(name, dir_fd=self.fd, follow_symlinks=False)

    def read(self, name: str) -> int:
        if self.fd is None:
            # _windows_open rejects all reparse points before the file is read.
            import msvcrt
            handle = _windows_open(self.path / name, is_directory=False)
            try:
                return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
            except BaseException:
                _windows_api()[1](handle)
                raise
        return os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.fd)

    def create(self, name: str) -> int:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if self.fd is None:
            return os.open(self.path / name, flags | os.O_BINARY, 0o666)
        return os.open(name, flags | os.O_NOFOLLOW, 0o666, dir_fd=self.fd)

    def chmod(self, fd: int, name: str, mode: int) -> None:
        if self.fd is None:
            os.chmod(self.path / name, mode)
        else:
            os.fchmod(fd, mode)

    def replace(self, source: str, target: str) -> None:
        if self.fd is None:
            os.replace(self.path / source, self.path / target)
        else:
            os.replace(source, target, src_dir_fd=self.fd, dst_dir_fd=self.fd)

    def unlink(self, name: str) -> None:
        if self.fd is None:
            (self.path / name).unlink()
        else:
            os.unlink(name, dir_fd=self.fd)


@cache
def _windows_api():
    from ctypes import WinDLL, wintypes
    kernel = WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    info = kernel.GetFileInformationByHandleEx
    info.argtypes = (wintypes.HANDLE, wintypes.INT, wintypes.LPVOID, wintypes.DWORD)
    info.restype = wintypes.BOOL
    return create, close, info


def _windows_open(path: Path, *, is_directory: bool) -> int:
    from ctypes import WinError, byref, c_void_p, get_last_error, sizeof, wintypes
    create, close, info = _windows_api()
    # ACCESS_READ_ATTRIBUTES (directories) or GENERIC_READ (leaves). Share reads and
    # writes, but hold a handle without FILE_SHARE_DELETE until the operation ends.
    access = 0x80 if is_directory else 0x80000000
    flags = 0x00200000 | (0x02000000 if is_directory else 0)
    handle = create(str(path), access, 0x3, None, 3, flags, None)
    if handle == c_void_p(-1).value:
        raise WinError(get_last_error())
    try:
        attributes = (wintypes.DWORD * 2)()
        if not info(handle, 9, byref(attributes), sizeof(attributes)):  # FileAttributeTagInfo
            raise WinError(get_last_error())
        if attributes[0] & _REPARSE:
            raise PermissionError(f"工作区路径包含重解析点。{path.name}")
        if bool(attributes[0] & stat.FILE_ATTRIBUTE_DIRECTORY) != is_directory:
            if is_directory:
                raise NotADirectoryError(str(path))
            raise IsADirectoryError(str(path))
        return handle
    except BaseException:
        close(handle)
        raise


@contextmanager
def open_directory(root: Path, relative: Path, *, create: bool) -> Iterator[PinnedDirectory]:
    if os.name == "nt":
        close = _windows_api()[1]
        # Pin all components of the selected root too. Renaming an unpinned
        # ancestor could otherwise redirect path-based Windows file operations.
        anchor = Path(root.anchor)
        with ExitStack() as handles:
            path = anchor
            for part in root.relative_to(anchor).parts:
                path /= part
                handles.callback(close, _windows_open(path, is_directory=True))
            for part in relative.parts:
                path /= part
                if create:
                    path.mkdir(exist_ok=True)
                handles.callback(close, _windows_open(path, is_directory=True))
            yield PinnedDirectory(path)
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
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
        yield PinnedDirectory(root / relative, fd)
    finally:
        os.close(fd)
