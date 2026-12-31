"""Native OS command isolation with bounded receipts and private snapshots."""

from __future__ import annotations

import json
import os
import selectors
import signal
import subprocess
import sys
import time
from collections.abc import Collection
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from human_agent.contracts import CommandArtifact, MountSpec
from human_agent.ports import CommandWorkspace

from .command_support import MAX_CAPTURE_BYTES, command_receipt, command_refusal, invalid_request
from .workspace import WorkspaceBoundaryError

_MAC_MEMORY_KIB = 512 * 1024
_SEATBELT = Path("/usr/bin/sandbox-exec")
_SHELL_ENTRY = 'printf "%s\\n" "$1"; exec /bin/sh -c "$2"'
_SHELL_ENTRY_MAC = 'printf "%s\\n" "$1"; exec /bin/zsh --emulate sh -c "$2"'
_MAC_RUNTIME = (
    "/System/Library", "/usr/lib", "/usr/libexec", "/usr/share", "/usr/bin", "/usr/sbin",
    "/bin", "/sbin", "/Library/Apple", "/Library/Developer/CommandLineTools",
    "/private/var/db/timezone", "/private/etc/ssl",
)
_HARD_LIMITS = """
import os
import resource
import sys

cpu = int(sys.argv[1]) + 1
process_limit = int(sys.argv[2])
for kind, limit in (
    (resource.RLIMIT_CPU, cpu),
    (resource.RLIMIT_FSIZE, 32 * 1024 * 1024), (resource.RLIMIT_NOFILE, 256),
    (resource.RLIMIT_CORE, 0), (resource.RLIMIT_NPROC, process_limit),
):
    _, ceiling = resource.getrlimit(kind)
    hard = min(ceiling, limit) if ceiling != resource.RLIM_INFINITY else limit
    resource.setrlimit(kind, (hard, hard))
if sys.platform == "linux":
    _, ceiling = resource.getrlimit(resource.RLIMIT_AS)
    address_limit = min(ceiling, 1024**3) if ceiling != resource.RLIM_INFINITY else 1024**3
    resource.setrlimit(resource.RLIMIT_AS, (address_limit, address_limit))
os.execv(sys.argv[3], sys.argv[3:])
"""


def _quoted(path: Path | str) -> str:
    return json.dumps(os.fspath(path), ensure_ascii=False)


def _resolve_sandbox_python(target_root: Path | None = None) -> tuple[Path, list[Path]]:
    """Resolve optional read-only HUMAN_AGENT_SANDBOX_PYTHON or target project .venv interpreter."""
    candidates: list[Path] = []
    configured = os.environ.get("HUMAN_AGENT_SANDBOX_PYTHON", "").strip()
    if configured:
        candidates.append(Path(configured))
    if target_root is not None:
        for venv_name in (".venv", "venv"):
            candidates.append(target_root / venv_name / "bin" / "python3")
            candidates.append(target_root / venv_name / "bin" / "python")
    for candidate in candidates:
        try:
            if not candidate.is_file() or not os.access(candidate, os.X_OK):
                continue
        except OSError:
            continue
        extra: list[Path] = []
        venv_root = candidate.parent.parent
        if venv_root != Path("/") and venv_root != Path.home():
            extra.append(venv_root.resolve())
        resolved = candidate.resolve()
        base_root = resolved.parent.parent
        if base_root != Path("/") and base_root != Path.home() and base_root not in extra:
            extra.append(base_root)
        return candidate, extra
    return Path(sys._base_executable).resolve(), []


def _mac_profile(
    snapshot: Path,
    scratch: Path,
    *,
    allow_write: bool,
    extra_reads: Collection[Path] = (),
    mounts: Collection[MountSpec] = (),
    extra_denies: Collection[Path] = (),
) -> str:
    python = Path(sys._base_executable).resolve()
    base = Path(sys.base_prefix).resolve()
    runtime = base if base.parent != base and base != Path.home() and not base.is_relative_to(snapshot) else python.parent
    filtered_extra = [p.resolve() for p in extra_reads if p != Path("/") and not p.resolve().is_relative_to(snapshot)]
    mount_reads = [Path(m.path).resolve() for m in mounts if Path(m.path).exists()]
    mount_writes = [Path(m.path).resolve() for m in mounts if m.mode == "rw" and Path(m.path).exists()]
    readable = (*map(Path, _MAC_RUNTIME), runtime, *filtered_extra, *mount_reads, snapshot, scratch)
    reads = " ".join(f"(subpath {_quoted(path)})" for path in readable)
    parents = sorted({str(parent) for path in (*readable, *extra_reads, *mount_reads) for parent in path.parents})
    metadata = " ".join(f"(literal {_quoted(path)})" for path in parents)
    tmp_alias = ' (literal "/tmp") (literal "/private/tmp")' if any(
        str(p).startswith("/private/tmp/") or str(p).startswith("/tmp/") for p in (*extra_reads, *mount_reads)
    ) else ""
    writes = " ".join(f"(subpath {_quoted(path)})" for path in (scratch, *mount_writes))
    if allow_write:
        writes += f" (subpath {_quoted(snapshot)})"
    deny_extra = ""
    if extra_denies:
        deny_filters = " ".join(f"(subpath {_quoted(p)})" for p in sorted(set(extra_denies)))
        deny_extra = f"\n        (deny file-read* file-write* {deny_filters})"
    return f"""
        (version 1)
        (deny default)
        (allow process-exec)
        (allow process-fork)
        (allow sysctl-read)
        (allow signal (target same-sandbox))
        (allow signal (target self))
        (allow file-read-metadata {metadata} (literal "/private/var/select/developer_dir") (literal "/var/select/developer_dir"){tmp_alias})
        (allow file-read* {reads}{tmp_alias}
            (literal "/") (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random")
            (literal "/private/etc/localtime") (literal "/private/etc/hosts")
            (literal "/private/var/select/sh") (literal "/private/var/select")
            (literal "/private/var/select/developer_dir") (literal "/var/select/developer_dir")
            (literal "/System/Volumes/Data"))
        (allow file-write* {writes} (literal "/dev/null"))
        (deny network*)
        (deny file-read* file-write* (regex #"/(\\.git|\\.env[^/]*|\\.ssh|\\.aws|\\.docker|\\.netrc|\\.npmrc|[Kk]eychains|brain\\.db[^/]*|memory\\.db[^/]*|shadow\\.db[^/]*)(/|$)")){deny_extra}
    """


def _process_budget() -> int:
    # RLIMIT_NPROC counts the invoking real UID, including the user's unrelated processes.
    # On Linux it counts threads (LWPs), not just processes.
    user_id = os.getuid()
    existing = 0
    if sys.platform == "linux":
        try:
            ps = subprocess.run(["/bin/ps", "-eLo", "ruid="], capture_output=True, check=True, timeout=2)
            existing = sum(line.strip() == str(user_id).encode() for line in ps.stdout.splitlines())
        except (OSError, subprocess.SubprocessError):
            try:
                proc_root = Path("/proc")
                for entry in proc_root.iterdir():
                    if not entry.name.isdigit():
                        continue
                    try:
                        status_text = (entry / "status").read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        continue
                    ruid = None
                    threads = 1
                    for line in status_text.splitlines():
                        if line.startswith("Uid:"):
                            parts = line.split()
                            if len(parts) >= 2 and parts[1].isdigit():
                                ruid = int(parts[1])
                        elif line.startswith("Threads:"):
                            parts = line.split()
                            if len(parts) >= 2 and parts[1].isdigit():
                                threads = int(parts[1])
                    if ruid == user_id:
                        existing += threads
            except OSError:
                return 128
        return max(128, existing + 64)
    try:
        ps = subprocess.run(["/bin/ps", "-axo", "ruid="], capture_output=True, check=True, timeout=2)
        existing = sum(line.strip() == str(user_id).encode() for line in ps.stdout.splitlines())
    except (OSError, subprocess.SubprocessError):
        return 96
    return max(96, existing + 48)


def _memory_exceeded(pgid: int) -> bool:
    process_info = subprocess.run(
        ["/bin/ps", "-axo", "pgid=,rss="], capture_output=True, timeout=0.5, check=True, text=True,
    )
    kib = sum(int(rss) for group, rss in (line.split() for line in process_info.stdout.splitlines() if line.strip())
              if int(group) == pgid)
    return kib > _MAC_MEMORY_KIB


def _kill_process_tree(root_pid: int) -> None:
    """Terminate the sandbox process group and any descendant that detached via setsid."""
    targets: set[int] = set()
    try:
        ps = subprocess.run(
            ["/bin/ps", "-axo", "pid=,ppid=,pgid="],
            capture_output=True, text=True, timeout=0.8, check=True,
        )
        children: dict[int, list[int]] = {}
        for line in ps.stdout.splitlines():
            parts = line.split()
            if len(parts) != 3:
                continue
            try:
                pid, ppid, pgid = int(parts[0]), int(parts[1]), int(parts[2])
            except ValueError:
                continue
            children.setdefault(ppid, []).append(pid)
            if pgid == root_pid:
                targets.add(pid)
        stack = [root_pid]
        while stack:
            current = stack.pop()
            for child in children.get(current, ()):
                if child not in targets:
                    targets.add(child)
                    stack.append(child)
    except (OSError, subprocess.SubprocessError):
        targets.add(root_pid)
    with suppress(ProcessLookupError):
        os.killpg(root_pid, signal.SIGKILL)
    for pid in targets:
        if pid != os.getpid():
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)


def _run_posix(
    launch: list[str], cwd: Path, env: dict[str, str], timeout_s: int,
) -> tuple[bytes, int | None, str | None]:
    args = [str(Path(sys.executable).resolve()), "-I", "-c", _HARD_LIMITS,
            str(timeout_s), str(_process_budget()), *launch]
    until = time.monotonic() + timeout_s
    captured = bytearray()
    status = None
    stopped = None
    poll_memory = sys.platform == "darwin"
    sample_at = time.monotonic() + 0.12
    with subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, start_new_session=True) as process:
        try:
            assert process.stdout is not None
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while (now := time.monotonic()) < until:
                    if poll_memory and now >= sample_at:
                        if _memory_exceeded(process.pid):
                            stopped = "memory"
                            break
                        sample_at = now + 0.12
                    wait = min(until - now, max(0, sample_at - now)) if poll_memory else until - now
                    if not selector.select(wait):
                        continue
                    data = os.read(process.stdout.fileno(), 8192)
                    if not data:
                        status = process.wait(timeout=max(0.001, until - time.monotonic()))
                        break
                    captured.extend(data[:MAX_CAPTURE_BYTES - len(captured)])
                if status is None and stopped is None:
                    stopped = "timeout"
        except subprocess.TimeoutExpired:
            stopped = "timeout"
        finally:
            _kill_process_tree(process.pid)
    return bytes(captured), status, stopped


def _looks_like_offline_failure(command: str, status: int | None, stdout: str) -> bool:
    if status in (0, None):
        return False
    if any(
        marker in stdout
        for marker in (
            "Could not resolve host",
            "nodename nor servname",
            "Name or service not known",
            "Temporary failure in name resolution",
        )
    ):
        return True
    return status == 6 and command.lstrip().startswith(("curl ", "curl\t"))


class NativeOsSandboxBackend:
    def is_available(self) -> tuple[bool, str]:
        if sys.platform == "darwin":
            return (True, "macOS Seatbelt") if _SEATBELT.is_file() else (False, "当前系统没有 sandbox-exec。")
        if sys.platform == "linux":
            from .linux_native import availability
            return availability()
        if sys.platform == "win32":
            from .windows_native import availability
            return availability()
        return False, "当前系统没有受支持的原生命令隔离。"

    def execute(
        self, workspace: CommandWorkspace, command: str, *, allow_write: bool = False, timeout_s: int = 15,
        mounts: Collection[MountSpec] = (),
    ) -> tuple[str, CommandArtifact]:
        if invalid_request(command, timeout_s):
            return command_refusal(command, "命令或超时参数无效。")
        bwrap = None
        if sys.platform == "linux":
            from .linux_native import select_bwrap
            bwrap, detail = select_bwrap()
            available = bwrap is not None
        else:
            available, detail = self.is_available()
        if not available:
            return command_refusal(command, detail)
        from contextlib import nullcontext
        use_direct_ro = (
            sys.platform == "darwin"
            and not allow_write
            and getattr(workspace, "_allowed_files", None) is None
            and hasattr(workspace, "root")
            and Path(workspace.root).is_dir()
        )
        root_ctx = nullcontext(Path(workspace.root).resolve()) if use_direct_ro else workspace.snapshot()
        extra_denies: list[Path] = []
        if use_direct_ro:
            private_parts = getattr(workspace, "_private_paths", ()) or ()
            ws_root = Path(workspace.root).resolve()
            for parts in private_parts:
                if parts:
                    candidate = ws_root.joinpath(*parts)
                    extra_denies.append(candidate)
        try:
            with root_ctx as snapshot, TemporaryDirectory(prefix="human-agent-command-") as temporary:
                scratch = Path(temporary).resolve()
                if sys.platform == "win32":
                    from .windows_native import run
                    return run(snapshot, scratch, command, allow_write=allow_write, timeout_s=timeout_s, mounts=mounts)
                marker = "human-agent-started-" + uuid4().hex
                use_mac_zsh = sys.platform == "darwin" and Path("/bin/zsh").is_file()
                if use_mac_zsh:
                    shell = ["/bin/zsh", "--emulate", "sh", "-c", _SHELL_ENTRY_MAC, "human-agent", marker, command]
                else:
                    shell = ["/bin/sh", "-c", _SHELL_ENTRY, "human-agent", marker, command]
                sandbox_python, extra_reads = _resolve_sandbox_python(Path(workspace.root).resolve())
                if sys.platform == "darwin":
                    launch = [
                        str(_SEATBELT), "-p",
                        _mac_profile(
                            snapshot, scratch, allow_write=allow_write,
                            extra_reads=extra_reads, mounts=mounts, extra_denies=extra_denies,
                        ),
                        *shell,
                    ]
                else:
                    from .linux_native import command_line
                    assert bwrap is not None
                    launch = command_line(bwrap, snapshot, scratch, shell, allow_write=allow_write, mounts=mounts)
                python = Path(sys._base_executable).resolve()
                path_entries = [str(sandbox_python.parent)]
                if str(python.parent) not in path_entries:
                    path_entries.append(str(python.parent))
                path_entries.extend(["/usr/bin", "/bin"])
                env = {
                    "PATH": ":".join(path_entries), "HOME": str(scratch), "TMPDIR": str(scratch),
                    "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", "LANG": "C",
                    "PYTEST_ADDOPTS": f"-o cache_dir={scratch / 'pytest_cache'}",
                }
                if use_mac_zsh:
                    env["TMPPREFIX"] = str(scratch / "zsh")
                venv_dir = sandbox_python.parent.parent
                if (venv_dir / "pyvenv.cfg").is_file():
                    env["VIRTUAL_ENV"] = str(venv_dir)
                if sys.platform == "darwin" and Path("/Library/Developer/CommandLineTools").is_dir():
                    env["DEVELOPER_DIR"] = "/Library/Developer/CommandLineTools"
                env["GIT_CONFIG_NOSYSTEM"] = "1"
                env["GIT_CONFIG_GLOBAL"] = os.devnull
                raw, status, stopped = _run_posix(launch, snapshot, env, timeout_s)
        except (OSError, subprocess.SubprocessError, WorkspaceBoundaryError) as exc:
            return command_refusal(command, f"无法启动原生命令隔离。{exc}")
        text = raw.decode("utf-8", errors="replace")
        _, started, stdout = text.partition(marker + "\n")
        if not started:
            return command_refusal(command, f"原生命令隔离启动失败。{text[:320]}")
        if stopped == "memory":
            return command_receipt("native", command, "达到原生隔离内存上限，已终止进程组。", -signal.SIGKILL)
        if _looks_like_offline_failure(command, status, stdout):
            stdout += (
                "\n[提示：命令沙箱默认断网、环境变量已清空且 HOME 为临时目录，无法访问外网或读取宿主机真实代理/配置。"
                "请勿反复重试联网命令；如需宿主机网络或环境变量输出，请调用 request_missing_input 请用户在宿主机执行并粘贴结果。]"
            )
        return command_receipt("native", command, stdout, status, timed_out=stopped == "timeout")
