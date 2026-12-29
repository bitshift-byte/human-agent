"""Windows command isolation using a least-privileged AppContainer and an atomic Job assignment."""

from __future__ import annotations

import ctypes as ct
import logging
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Collection, Iterator
from contextlib import ExitStack, contextmanager
from functools import cache
from pathlib import Path
from uuid import uuid4

from human_agent.contracts import CommandArtifact, MountSpec

from .command_support import MAX_CAPTURE_BYTES, command_receipt, command_refusal, invalid_request
from .file_access import is_reparse_point

_LOG = logging.getLogger(__name__)
_DWORD = ct.c_uint32
_BOOL = ct.c_int32
_HANDLE = ct.c_void_p
_SIZE = ct.c_size_t
_WSTR = ct.c_wchar_p
_DWORD_PTR = ct.POINTER(_DWORD)
_HANDLE_PTR = ct.POINTER(_HANDLE)
_ERROR_INSUFFICIENT_BUFFER = 122
_ERROR_BROKEN_PIPE = 109
_JOB_PROCESS_LIMIT = 32
_JOB_MEMORY_LIMIT = 256 * 1024 * 1024
_PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
_PROC_THREAD_ATTRIBUTE_JOB_LIST = 0x0002000D
_PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY = 0x0002000F
_TOKEN_IS_APP_CONTAINER = 29
_TOKEN_CAPABILITIES = 30
_TOKEN_APP_CONTAINER_SID = 31
_TOKEN_IS_LESS_PRIVILEGED_APP_CONTAINER = 46
_CREATE_NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW


class _StartupInfo(ct.Structure):
    _fields_ = [
        ("cb", _DWORD), ("lpReserved", _WSTR), ("lpDesktop", _WSTR), ("lpTitle", _WSTR),
        ("dwX", _DWORD), ("dwY", _DWORD), ("dwXSize", _DWORD), ("dwYSize", _DWORD),
        ("dwXCountChars", _DWORD), ("dwYCountChars", _DWORD), ("dwFillAttribute", _DWORD), ("dwFlags", _DWORD),
        ("wShowWindow", ct.c_uint16), ("cbReserved2", ct.c_uint16), ("lpReserved2", ct.c_void_p),
        ("hStdInput", _HANDLE), ("hStdOutput", _HANDLE), ("hStdError", _HANDLE),
    ]


class _StartupInfoEx(ct.Structure):
    _fields_ = [("StartupInfo", _StartupInfo), ("lpAttributeList", ct.c_void_p)]


class _ProcessInfo(ct.Structure):
    _fields_ = [("hProcess", _HANDLE), ("hThread", _HANDLE), ("dwProcessId", _DWORD), ("dwThreadId", _DWORD)]


class _SecurityCapabilities(ct.Structure):
    _fields_ = [
        ("AppContainerSid", ct.c_void_p), ("Capabilities", ct.c_void_p),
        ("CapabilityCount", _DWORD), ("Reserved", _DWORD),
    ]


class _BasicLimits(ct.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ct.c_int64), ("PerJobUserTimeLimit", ct.c_int64),
        ("LimitFlags", _DWORD), ("MinimumWorkingSetSize", _SIZE), ("MaximumWorkingSetSize", _SIZE),
        ("ActiveProcessLimit", _DWORD), ("Affinity", _SIZE), ("PriorityClass", _DWORD), ("SchedulingClass", _DWORD),
    ]


class _IoCounters(ct.Structure):
    _fields_ = [(name, ct.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _ExtendedLimits(ct.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits), ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", _SIZE), ("JobMemoryLimit", _SIZE),
        ("PeakProcessMemoryUsed", _SIZE), ("PeakJobMemoryUsed", _SIZE),
    ]


class _BasicAccounting(ct.Structure):
    _fields_ = [
        *((name, ct.c_int64) for name in (
            "TotalUserTime", "TotalKernelTime", "ThisPeriodTotalUserTime", "ThisPeriodTotalKernelTime",
        )),
        *((name, _DWORD) for name in (
            "TotalPageFaultCount", "TotalProcesses", "ActiveProcesses", "TotalTerminatedProcesses",
        )),
    ]


def _binding(library, name: str, arguments: tuple, result):
    function = getattr(library, name)
    function.argtypes = arguments
    function.restype = result
    return function


class _Windows:
    def __init__(self) -> None:
        # Restrict loading to the OS directory, independent of cwd and PATH.
        kernel, advapi, userenv, ole32 = (
            ct.WinDLL(name, use_last_error=True, winmode=0x800)
            for name in ("kernel32.dll", "advapi32.dll", "userenv.dll", "ole32.dll")
        )

        self.system_directory = _binding(kernel, "GetSystemDirectoryW", (_WSTR, _DWORD), _DWORD)
        self.close = _binding(kernel, "CloseHandle", (_HANDLE,), _BOOL)
        self.local_free = _binding(kernel, "LocalFree", (ct.c_void_p,), ct.c_void_p)
        self.task_mem_free = _binding(ole32, "CoTaskMemFree", (ct.c_void_p,), None)
        self.free_sid = _binding(advapi, "FreeSid", (ct.c_void_p,), ct.c_void_p)
        self.create_profile = _binding(
            userenv, "CreateAppContainerProfile", (_WSTR, _WSTR, _WSTR, ct.c_void_p, _DWORD, _HANDLE_PTR), ct.c_int32,
        )
        self.delete_profile = _binding(userenv, "DeleteAppContainerProfile", (_WSTR,), ct.c_int32)
        self.profile_folder = _binding(userenv, "GetAppContainerFolderPath", (_WSTR, _HANDLE_PTR), ct.c_int32)
        self.sid_string = _binding(advapi, "ConvertSidToStringSidW", (ct.c_void_p, _HANDLE_PTR), _BOOL)
        self.equal_sid = _binding(advapi, "EqualSid", (ct.c_void_p, ct.c_void_p), _BOOL)
        self.create_job = _binding(kernel, "CreateJobObjectW", (ct.c_void_p, _WSTR), _HANDLE)
        self.job_limits = _binding(
            kernel, "SetInformationJobObject", (_HANDLE, ct.c_int, ct.c_void_p, _DWORD), _BOOL,
        )
        self.query_job = _binding(
            kernel, "QueryInformationJobObject", (_HANDLE, ct.c_int, ct.c_void_p, _DWORD, _DWORD_PTR), _BOOL,
        )
        self.in_job = _binding(kernel, "IsProcessInJob", (_HANDLE, _HANDLE, ct.POINTER(_BOOL)), _BOOL)
        self.terminate_job = _binding(kernel, "TerminateJobObject", (_HANDLE, _DWORD), _BOOL)
        self.init_attributes = _binding(
            kernel, "InitializeProcThreadAttributeList", (ct.c_void_p, _DWORD, _DWORD, ct.POINTER(_SIZE)), _BOOL,
        )
        self.update_attributes = _binding(
            kernel, "UpdateProcThreadAttribute",
            (ct.c_void_p, _DWORD, _SIZE, ct.c_void_p, _SIZE, ct.c_void_p, ct.c_void_p), _BOOL,
        )
        self.delete_attributes = _binding(kernel, "DeleteProcThreadAttributeList", (ct.c_void_p,), None)
        self.create_process = _binding(
            kernel, "CreateProcessW",
            (_WSTR, _WSTR, ct.c_void_p, ct.c_void_p, _BOOL, _DWORD, ct.c_void_p, _WSTR,
             ct.POINTER(_StartupInfoEx), ct.POINTER(_ProcessInfo)), _BOOL,
        )
        self.process_token = _binding(advapi, "OpenProcessToken", (_HANDLE, _DWORD, _HANDLE_PTR), _BOOL)
        self.token_info = _binding(
            advapi, "GetTokenInformation", (_HANDLE, ct.c_int, ct.c_void_p, _DWORD, _DWORD_PTR), _BOOL,
        )
        self.resume = _binding(kernel, "ResumeThread", (_HANDLE,), _DWORD)
        self.wait = _binding(kernel, "WaitForSingleObject", (_HANDLE, _DWORD), _DWORD)
        self.exit_code = _binding(kernel, "GetExitCodeProcess", (_HANDLE, _DWORD_PTR), _BOOL)
        self.peek_pipe = _binding(
            kernel, "PeekNamedPipe", (_HANDLE, ct.c_void_p, _DWORD, _DWORD_PTR, _DWORD_PTR, _DWORD_PTR), _BOOL,
        )


@cache
def _windows() -> _Windows:
    return _Windows()


def _require(success: int, action: str) -> None:
    if not success:
        raise OSError(f"{action}失败（Win32 {ct.get_last_error()}）")


def _system_directory(api: _Windows) -> Path:
    buffer = ct.create_unicode_buffer(32768)
    count = api.system_directory(buffer, len(buffer))
    _require(0 < count < len(buffer), "定位系统目录")
    return Path(buffer.value)


def availability() -> tuple[bool, str]:
    if sys.platform != "win32" or sys.getwindowsversion().major < 10:
        return False, "Windows 原生沙箱需要 Windows 10 或更高版本。"
    try:
        system = _system_directory(_windows())
        if not all((system / name).is_file() for name in ("cmd.exe", "icacls.exe")):
            return False, "找不到 Windows 系统命令处理器或 ACL 工具。"
    except (OSError, AttributeError):
        return False, "无法加载 Windows AppContainer 或 Job Object。"
    return True, ""


@contextmanager
def _profile(api: _Windows) -> Iterator[tuple[ct.c_void_p, str, Path]]:
    name = f"HumanAgent.Sandbox.{uuid4().hex}"
    sid = ct.c_void_p()
    result = api.create_profile(name, "Human Agent 命令沙箱", "", None, 0, ct.byref(sid))
    if result:
        raise OSError(f"创建隔离配置失败（HRESULT 0x{result & 0xffffffff:08x}）")
    try:
        if not sid.value:
            raise OSError("Windows 未返回隔离配置标识")
        string = ct.c_void_p()
        _require(api.sid_string(sid, ct.byref(string)), "读取隔离配置标识")
        try:
            text = ct.wstring_at(string)
        finally:
            api.local_free(string)
        folder = ct.c_void_p()
        result = api.profile_folder(text, ct.byref(folder))
        if result != 0 or not folder.value:
            raise OSError(f"无法定位隔离用户目录（HRESULT 0x{result & 0xffffffff:08x}）")
        try:
            local_appdata = Path(ct.wstring_at(folder))
        finally:
            api.task_mem_free(folder)
        yield sid, text, local_appdata
    finally:
        if api.delete_profile(name) != 0:
            _LOG.warning("无法删除已退出的 Windows 隔离配置 %s", name)
        if sid.value:
            api.free_sid(sid)


def _acl(system: Path, directory: Path, *arguments: str) -> None:
    try:
        subprocess.run(
            [str(system / "icacls.exe"), str(directory), *arguments, "/Q", "/L"],
            cwd=system, env={"SystemRoot": str(system.parent), "PATH": str(system)},
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=True, timeout=15, creationflags=_CREATE_NO_WINDOW,
        )
    except (subprocess.SubprocessError, OSError) as exc:
        raise OSError("无法应用 Windows 沙箱文件权限") from exc


def _grant(system: Path, directory: Path, sid: str, *, writable: bool, recursive: bool = True) -> None:
    scope = "(OI)(CI)" if recursive else ""
    _acl(system, directory, "/grant:r", f"*{sid}:{scope}{'M' if writable else 'RX'}")
    if writable:
        # The LPAC security token is low-integrity. The explicit label applies
        # only to expendable job paths, with inheritance for newly created files.
        _acl(system, directory, "/setintegritylevel", f"{scope}L", "/T")


def _copy_tree(source: Path, destination: Path, *, excluded: frozenset[str] = frozenset()) -> None:
    info = source.lstat()
    if not stat.S_ISDIR(info.st_mode) or is_reparse_point(info):
        raise OSError("沙箱输入目录需要是普通本地目录")
    destination.mkdir()
    for child in source.iterdir():
        if child.name.casefold() in excluded:
            continue
        info = child.lstat()
        if is_reparse_point(info) or stat.S_ISLNK(info.st_mode):
            raise OSError("沙箱输入包含链接")
        if stat.S_ISDIR(info.st_mode):
            _copy_tree(child, destination / child.name, excluded=excluded)
        elif stat.S_ISREG(info.st_mode):
            shutil.copyfile(child, destination / child.name)
        else:
            raise OSError("沙箱输入包含非常规文件")


def _stage_python(runtime: Path) -> None:
    base = Path(sys.base_prefix).resolve()
    executable = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
    if executable.name.casefold() not in {"python.exe", "python3.exe"}:
        raise OSError("找不到可隔离的 CPython 运行时")
    runtime.mkdir()
    shutil.copyfile(executable, runtime / "python.exe")
    shutil.copyfile(executable, runtime / "python3.exe")

    version = f"{sys.version_info.major}{sys.version_info.minor}"
    for filename in ("python3.dll", f"python{version}.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        for directory in dict.fromkeys((executable.parent, base)):
            source = directory / filename
            if source.is_file() and not is_reparse_point(source.lstat()):
                shutil.copyfile(source, runtime / filename)
                break
    archive = next((directory / f"python{version}.zip" for directory in (base, executable.parent)
                    if (directory / f"python{version}.zip").is_file()), None)
    if archive:
        if is_reparse_point(archive.lstat()):
            raise OSError("CPython 标准库归档包含链接")
        shutil.copyfile(archive, runtime / archive.name)
        # The embeddable Windows distribution places native stdlib modules
        # next to the interpreter instead of using a DLLs subdirectory.
        for pattern in ("*.pyd", "libcrypto-*.dll", "libssl-*.dll", "libffi-*.dll", "sqlite3.dll"):
            for module in archive.parent.glob(pattern):
                if stat.S_ISREG(module.lstat().st_mode) and not is_reparse_point(module.lstat()):
                    shutil.copyfile(module, runtime / module.name)
    elif not (base / "Lib").is_dir():
        raise OSError("找不到 CPython 标准库")
    if (base / "Lib").is_dir():
        _copy_tree(base / "Lib", runtime / "Lib", excluded=frozenset({"site-packages", "__pycache__", "test"}))
    if (base / "DLLs").is_dir():
        _copy_tree(base / "DLLs", runtime / "DLLs")


@contextmanager
def _job(api: _Windows, timeout_s: int) -> Iterator[int]:
    job = api.create_job(None, None)
    _require(job, "创建命令进程组")
    try:
        limits = _ExtendedLimits()
        # Active process count, aggregate committed memory and CPU time, kill on close.
        limits.BasicLimitInformation.LimitFlags = 0x0008 | 0x0200 | 0x0004 | 0x2000
        limits.BasicLimitInformation.ActiveProcessLimit = _JOB_PROCESS_LIMIT
        limits.BasicLimitInformation.PerJobUserTimeLimit = timeout_s * 10_000_000
        limits.JobMemoryLimit = _JOB_MEMORY_LIMIT
        _require(api.job_limits(job, 9, ct.byref(limits), ct.sizeof(limits)), "设置进程组资源上限")
        yield job
    finally:
        api.close(job)


@contextmanager
def _attributes(api: _Windows, attributes: dict[int, ct.Structure | ct.Array | _DWORD]) -> Iterator[ct.Array]:
    size = _SIZE()
    api.init_attributes(None, len(attributes), 0, ct.byref(size))
    _require(size.value > 0 and ct.get_last_error() == _ERROR_INSUFFICIENT_BUFFER, "计算进程启动属性")
    buffer = ct.create_string_buffer(size.value)
    _require(api.init_attributes(buffer, len(attributes), 0, ct.byref(size)), "初始化进程启动属性")
    try:
        for key, value in attributes.items():
            _require(api.update_attributes(buffer, 0, key, ct.byref(value), ct.sizeof(value), None, None),
                     "设置进程启动属性")
        yield buffer
    finally:
        api.delete_attributes(buffer)


def _token_data(api: _Windows, token: ct.c_void_p, info_class: int) -> ct.Array:
    size = _DWORD()
    api.token_info(token, info_class, None, 0, ct.byref(size))
    _require(0 < size.value <= 65536 and ct.get_last_error() == _ERROR_INSUFFICIENT_BUFFER, "检查隔离令牌长度")
    buffer = ct.create_string_buffer(size.value)
    _require(api.token_info(token, info_class, buffer, size, ct.byref(size)), "读取隔离令牌")
    return buffer


def _verify_child(api: _Windows, process: int, job: int, sid: ct.c_void_p) -> None:
    assigned = _BOOL()
    _require(api.in_job(process, job, ct.byref(assigned)) and assigned.value, "确认进程组归属")
    token = ct.c_void_p()
    _require(api.process_token(process, 0x0008, ct.byref(token)), "读取子进程令牌")  # TOKEN_QUERY
    try:
        app_container = _DWORD.from_buffer(_token_data(api, token, _TOKEN_IS_APP_CONTAINER)).value
        restrictions = _DWORD.from_buffer(_token_data(api, token, _TOKEN_IS_LESS_PRIVILEGED_APP_CONTAINER)).value
        capabilities = _DWORD.from_buffer(_token_data(api, token, _TOKEN_CAPABILITIES)).value
        sid_buffer = _token_data(api, token, _TOKEN_APP_CONTAINER_SID)
        child_sid = ct.c_void_p.from_buffer(sid_buffer)
        if (app_container != 1 or restrictions != 1 or capabilities
                or not child_sid.value or not api.equal_sid(sid, child_sid)):
            raise OSError("子进程令牌未满足隔离策略")
    finally:
        api.close(token)


def _environment(system: Path, runtime: Path, scratch: Path, shell: Path, local_appdata: Path) -> ct.Array:
    values = {
        "SystemRoot": str(system.parent),
        "WINDIR": str(system.parent),
        "ComSpec": str(shell),
        "PATH": os.pathsep.join((str(runtime), str(system))),
        "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        "USERPROFILE": str(scratch),
        "HOME": str(scratch),
        "TEMP": str(scratch),
        "TMP": str(scratch),
        "APPDATA": str(scratch),
        "LOCALAPPDATA": str(local_appdata),
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "PYTHONUNBUFFERED": "1",
    }
    return ct.create_unicode_buffer("\0".join(f"{key}={values[key]}" for key in sorted(values, key=str.casefold)) + "\0")


def _drain(api: _Windows, descriptor: int, handle: int, captured: bytearray) -> bool:
    size = _DWORD()
    if not api.peek_pipe(handle, None, 0, None, ct.byref(size), None):
        if ct.get_last_error() == _ERROR_BROKEN_PIPE:
            return False
        _require(False, "读取命令输出")
    if not size.value:
        return False
    chunk = os.read(descriptor, min(size.value, 8192))
    captured.extend(chunk[:MAX_CAPTURE_BYTES - len(captured)])
    return bool(chunk)


def _stop_job(api: _Windows, job: int) -> None:
    counters = _BasicAccounting()
    deadline = time.monotonic() + 2
    api.terminate_job(job, 124)
    while time.monotonic() < deadline:
        _require(api.query_job(job, 1, ct.byref(counters), ct.sizeof(counters), None), "检查命令进程组")
        if not counters.ActiveProcesses:
            return
        time.sleep(0.01)
    raise OSError("Windows 沙箱进程组未能在时限内退出")


def _collect(
    api: _Windows, process: int, job: int, descriptor: int, output_handle: int, timeout_s: int,
) -> tuple[str, int | None, bool]:
    captured = bytearray()
    deadline = time.monotonic() + timeout_s
    code = _DWORD()
    finished = False
    try:
        while time.monotonic() < deadline:
            drained = _drain(api, descriptor, output_handle, captured)
            status = api.wait(process, 0 if drained else 15)
            if status == 0:  # WAIT_OBJECT_0
                _require(api.exit_code(process, ct.byref(code)), "读取命令退出码")
                finished = True
                break
            _require(status == 258, "等待隔离命令")  # WAIT_TIMEOUT
    finally:
        # The shell can exit while background descendants still have the pipe open.
        # Terminate the whole job on every exit path before draining buffered output.
        _stop_job(api, job)
    for _ in range(128):
        if not _drain(api, descriptor, output_handle, captured):
            break
    try:
        output = captured.decode("utf-8").strip()
    except UnicodeDecodeError:
        output = captured.decode("oem", errors="replace").strip()
    return output, code.value if finished else None, not finished


def _launch(
    api: _Windows, system: Path, runtime: Path, scratch: Path, workspace: Path,
    sid: ct.c_void_p, local_appdata: Path, command: str, timeout_s: int,
) -> tuple[str, CommandArtifact]:
    import msvcrt

    shell = system / "cmd.exe"
    arguments = ct.create_unicode_buffer(f'"{shell}" /d /s /c "{command}"')
    environment = _environment(system, runtime, scratch, shell, local_appdata)
    with _job(api, timeout_s) as job, ExitStack() as exits:
        fd_read, fd_write = os.pipe()
        source = exits.enter_context(os.fdopen(fd_read, "rb"))
        sink = exits.enter_context(os.fdopen(fd_write, "wb"))
        fd_in, fd_eof = os.pipe()
        stdin = exits.enter_context(os.fdopen(fd_in, "rb"))
        os.close(fd_eof)
        input_handle, output_handle = msvcrt.get_osfhandle(fd_in), msvcrt.get_osfhandle(fd_write)
        capabilities = _SecurityCapabilities(sid, None, 0, 0)
        attrs = {
            _PROC_THREAD_ATTRIBUTE_HANDLE_LIST: (_HANDLE * 2)(input_handle, output_handle),
            _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES: capabilities,
            _PROC_THREAD_ATTRIBUTE_JOB_LIST: (_HANDLE * 1)(job),
            _PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY: _DWORD(1),
        }
        process = _ProcessInfo()
        with _attributes(api, attrs) as attribute_buffer:
            startup = _StartupInfoEx()
            startup.StartupInfo.cb = ct.sizeof(startup)
            startup.StartupInfo.dwFlags = 0x0100  # STARTF_USESTDHANDLES
            startup.StartupInfo.hStdInput = input_handle
            startup.StartupInfo.hStdOutput = startup.StartupInfo.hStdError = output_handle
            startup.lpAttributeList = ct.addressof(attribute_buffer)
            # No window, extended attributes, a Unicode environment, suspended until verified.
            flags = _CREATE_NO_WINDOW | 0x00080000 | 0x00000400 | 0x00000004
            os.set_handle_inheritable(input_handle, True)
            os.set_handle_inheritable(output_handle, True)
            try:
                _require(api.create_process(
                    str(shell), arguments, None, None, True, flags, environment, str(workspace),
                    ct.byref(startup), ct.byref(process),
                ), "启动 Windows 隔离进程")
            finally:
                stdin.close()
                sink.close()
        exits.callback(api.close, process.hProcess)
        exits.callback(api.close, process.hThread)
        _verify_child(api, process.hProcess, job, sid)
        _require(api.resume(process.hThread) == 1, "启动已验证的隔离进程")
        try:
            output, code, timed_out = _collect(api, process.hProcess, job, source.fileno(),
                                                msvcrt.get_osfhandle(source.fileno()), timeout_s)
        except OSError:
            return command_receipt("native", command, "读取 Windows 隔离命令的运行结果失败。", None)
        return command_receipt("native", command, output, code, timed_out=timed_out)


def run(
    snapshot: Path, scratch: Path, command: str, *, allow_write: bool, timeout_s: int,
    mounts: Collection[MountSpec] = (),
) -> tuple[str, CommandArtifact]:
    if mounts:
        return command_refusal(command, "Windows 原生沙箱暂不支持额外多目录挂载，请切换会话工作区后重试。")
    available, detail = availability()
    if not available:
        return command_refusal(command, detail)
    if invalid_request(command, timeout_s):
        return command_refusal(command, "命令或超时参数无效。")
    api = _windows()
    outcome: tuple[str, CommandArtifact] | None = None
    try:
        if scratch.resolve().is_relative_to(snapshot.resolve()):
            raise OSError("Windows 沙箱需要独立的临时目录")
        system = _system_directory(api)
        with (
            tempfile.TemporaryDirectory(prefix="win-command-", dir=scratch) as directory,
            _profile(api) as (sid, sid_text, local_appdata),
        ):
            staging = Path(directory)
            runtime = staging / "runtime"
            workspace = staging / "workspace"
            private_temp = staging / "tmp"
            private_temp.mkdir()
            _copy_tree(snapshot, workspace)
            _stage_python(runtime)
            _grant(system, staging, sid_text, writable=False, recursive=False)
            _grant(system, workspace, sid_text, writable=allow_write)
            _grant(system, runtime, sid_text, writable=False)
            _grant(system, private_temp, sid_text, writable=True)
            outcome = _launch(api, system, runtime, private_temp, workspace, sid, local_appdata, command, timeout_s)
    except OSError as exc:
        if outcome is not None:
            _LOG.warning("Windows 沙箱临时文件未能清理，系统错误 %s", exc.errno)
            return f"{outcome[0]}\nWindows 沙箱临时文件未能清理。", outcome[1]
        detail = str(exc) if exc.errno is None else f"系统错误 {exc.errno}"
        return command_refusal(command, f"Windows 原生沙箱无法启动。{detail} 请检查本机 AppContainer 和本地目录权限。")
    assert outcome is not None
    return outcome
