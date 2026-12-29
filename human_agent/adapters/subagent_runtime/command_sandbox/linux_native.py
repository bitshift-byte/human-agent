"""Launch the Linux command backend under strict Bubblewrap namespaces."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import sysconfig
from collections.abc import Collection, Iterator
from pathlib import Path
from tempfile import TemporaryDirectory

from human_agent.contracts import MountSpec

_PACKAGED_BWRAP = Path(__file__).resolve().parents[3] / "bin" / "bwrap"
_SYSTEM_BWRAP = tuple(map(Path, ("/usr/bin/bwrap", "/bin/bwrap", "/usr/local/bin/bwrap")))
_SYSTEM_RUNTIME = (
    "/bin", "/usr/bin", "/lib", "/lib32", "/lib64", "/usr/lib", "/usr/lib32", "/usr/lib64",
    "/usr/share/zoneinfo", "/usr/share/locale", "/etc/ld.so.cache",
)
_PYTHON_ROOT = Path("/opt/human-agent-python")
_SCRATCH_SIZE = str(32 * 1024 * 1024)


def _root_owned(directory: Path) -> bool:
    try:
        meta = directory.stat()
    except OSError:
        return False
    return meta.st_uid == 0 and not meta.st_mode & 0o022


def _trusted_bwraps() -> Iterator[Path]:
    seen: set[Path] = set()
    for candidate in (_PACKAGED_BWRAP, *_SYSTEM_BWRAP):
        try:
            binary = candidate.resolve(strict=True)
            metadata = binary.stat()
        except (OSError, RuntimeError):
            continue
        # Bubblewrap's strict user namespace flags require a non-setuid build.
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & (stat.S_ISUID | stat.S_ISGID):
            continue
        if candidate == _PACKAGED_BWRAP:
            trusted = binary.is_relative_to(candidate.parent.resolve())
        else:
            trusted = (
                binary.name == "bwrap" and metadata.st_uid == 0
                and binary.parent in {path.parent.resolve() for path in _SYSTEM_BWRAP}
                and all(_root_owned(directory) for directory in binary.parents)
            )
        if trusted and binary not in seen and not metadata.st_mode & 0o022 and os.access(binary, os.X_OK):
            seen.add(binary)
            yield binary


def _python_mounts(scratch: Path) -> list[str]:
    # Mount the selected interpreter and its standard library at a fixed path.
    # This supports a bundled standalone Python without mounting the app or user home.
    interpreter = Path(sys._base_executable).resolve()
    stdlib = Path(sysconfig.get_path("stdlib")).resolve()
    if not interpreter.is_file() or not stdlib.is_dir():
        raise OSError("无法找到命令沙箱的 Python 解释器或标准库。")
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    bind_dir = _PYTHON_ROOT / sys.platlibdir / version
    flags = [
        "--ro-bind", str(interpreter), str(_PYTHON_ROOT / "bin" / "python3"),
        "--symlink", "python3", str(_PYTHON_ROOT / "bin" / "python"),
        "--symlink", "python3", str(_PYTHON_ROOT / "bin" / version),
        "--ro-bind", str(stdlib), str(bind_dir),
    ]
    if (stdlib / "site-packages").is_dir():
        flags.extend(("--ro-bind", str(scratch), str(bind_dir / "site-packages")))
    lib_dir = sysconfig.get_config_var("LIBDIR")
    sonames = {sysconfig.get_config_var("LDLIBRARY"), sysconfig.get_config_var("INSTSONAME")}
    if lib_dir:
        for soname in sorted(name for name in sonames if name and ".so" in name):
            source = Path(lib_dir) / soname
            if source.is_file():
                flags.extend(("--ro-bind", str(source.resolve()), str(_PYTHON_ROOT / "lib" / soname)))
    return flags


def command_line(
    binary: Path, snapshot: Path, scratch: Path, shell_args: list[str], *, allow_write: bool,
    mounts: Collection[MountSpec] = (),
) -> list[str]:
    system_mounts = [arg for path in _SYSTEM_RUNTIME if Path(path).exists() for arg in ("--ro-bind", path, path)]
    extra_binds: list[str] = []
    for mount in mounts:
        src = Path(mount.path).resolve()
        if not src.exists():
            continue
        alias = (mount.alias or src.name).strip("/")
        flag = "--bind" if mount.mode == "rw" else "--ro-bind"
        extra_binds.extend((flag, str(src), f"/mounts/{alias}"))
    return [
        str(binary), "--unshare-user", "--disable-userns", "--unshare-ipc", "--unshare-pid",
        "--unshare-net", "--unshare-uts", "--cap-drop", "ALL", "--die-with-parent", "--new-session",
        "--clearenv",
        "--setenv", "PATH", f"{_PYTHON_ROOT}/bin:/usr/bin:/bin", "--setenv", "HOME", "/tmp",
        "--setenv", "TMPDIR", "/tmp", "--setenv", "PWD", "/workspace", "--setenv", "LANG", "C.UTF-8",
        "--setenv", "PYTHONNOUSERSITE", "1", "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
        *system_mounts, *_python_mounts(scratch), "--proc", "/proc", "--remount-ro", "/proc",
        "--dir", "/dev", "--dev-bind", "/dev/null", "/dev/null",
        "--dev-bind", "/dev/urandom", "/dev/urandom", "--dev-bind", "/dev/zero", "/dev/zero",
        "--perms", "0700", "--size", _SCRATCH_SIZE, "--tmpfs", "/tmp",
        "--bind" if allow_write else "--ro-bind", str(snapshot), "/workspace",
        *extra_binds,
        "--remount-ro", "/", "--chdir", "/workspace", "--", *shell_args,
    ]


def select_bwrap() -> tuple[Path | None, str]:
    if sys.platform != "linux":
        return None, "Bubblewrap 原生沙箱只适用于 Linux。"
    if os.geteuid() == 0:
        return None, "请用普通用户启动 Human Agent，以启用 Linux 原生沙箱。"
    candidates = tuple(_trusted_bwraps())
    if not candidates:
        return None, "未找到可信的 Bubblewrap。请安装发行版的 bubblewrap 软件包。"
    details: list[str] = []
    try:
        with TemporaryDirectory(prefix="human-agent-bwrap-probe-") as directory:
            snapshot = Path(directory) / "workspace"
            scratch = Path(directory) / "scratch"
            snapshot.mkdir()
            scratch.mkdir()
            for binary in candidates:
                try:
                    invocation = command_line(
                        binary, snapshot, scratch, ["python3", "-I", "-c", "import pathlib"], allow_write=False,
                    )
                    probe = subprocess.run(
                        invocation, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                        env={}, timeout=4, check=False,
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    details.append(str(exc)[:200])
                    continue
                if not probe.returncode:
                    return binary, "Linux Bubblewrap"
                details.append(probe.stderr.decode("utf-8", errors="replace").strip()[:200])
    except OSError as exc:
        details.append(str(exc)[:200])
    details_text = " ".join(filter(None, details))
    return None, f"Bubblewrap 隔离不可用。请检查用户命名空间和 Bubblewrap 版本。{details_text}"


def availability() -> tuple[bool, str]:
    binary, detail = select_bwrap()
    return binary is not None, detail
