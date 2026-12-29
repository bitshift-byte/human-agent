"""Run a single shell command in a short-lived, isolated Linux container."""

from __future__ import annotations

import os
import selectors
import shutil
import subprocess
import time
from collections.abc import Collection
from pathlib import Path
from uuid import uuid4

from human_agent.contracts import CommandArtifact, MountSpec
from human_agent.ports import CommandWorkspace

from .command_support import command_refusal, invalid_request
from .workspace import WorkspaceBoundaryError

IMAGE = "docker.io/library/python:3.13-slim"
NAME_PREFIX = "human-agent-command-"
COMMAND_TIMEOUT = 15
_DOCKER_TIMEOUT = 5
_MAX_CAPTURE_BYTES = 16 * 1024
_DOCKER_FEATURES = (
    "{{.OSType}} {{.MemoryLimit}} {{.SwapLimit}} {{.CPUCfsQuota}} {{.PidsLimit}} {{json .SecurityOptions}}"
)
_PROXY_VARIABLES = tuple(
    name for key in ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "ALL_PROXY", "NO_PROXY")
    for name in (key, key.lower())
)
# Keep command diagnostics after the start marker even when Docker multiplexes stderr first.
_ENTRYPOINT = 'exec 2>&1; printf "%s\n" "$1"; exec /usr/bin/timeout -k 1s "${2}s" /bin/sh -c "$3"'


_HEX_LOWER = frozenset("0123456789abcdef")


def _is_sha256_digest(value: str) -> bool:
    return (
        len(value) == 71
        and value.startswith("sha256:")
        and all(ch in _HEX_LOWER for ch in value[7:])
    )


def _docker_query(docker: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [docker, *arguments], stdin=subprocess.DEVNULL, capture_output=True,
        text=True, errors="replace", timeout=_DOCKER_TIMEOUT,
    )


def _docker_ready(docker: str) -> bool:
    endpoint = os.environ.get("DOCKER_HOST", "") if not os.environ.get("DOCKER_CONTEXT") else ""
    if not endpoint:
        context = _docker_query(docker, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
        if context.returncode:
            return False
        endpoint = context.stdout.strip()
    if not endpoint.startswith("unix:///"):
        return False
    info = _docker_query(docker, "info", "--format", _DOCKER_FEATURES)
    if info.returncode or not info.stdout.startswith("linux true true true true "):
        return False
    if '"name=seccomp,profile=builtin"' not in info.stdout:
        return False
    return _docker_query(docker, "image", "inspect", "--format", "{{.Id}}", IMAGE).returncode == 0


def _invocation(
    docker: str, name: str, snapshot: Path, marker: str, command: str, timeout_s: int,
    image: str = IMAGE, mounts: Collection[MountSpec] = (),
) -> list[str]:
    extra_mounts: list[str] = []
    for mount in mounts:
        src = Path(mount.path).resolve()
        if not src.exists():
            continue
        alias = (mount.alias or src.name).strip("/")
        ro = ",readonly" if mount.mode != "rw" else ""
        extra_mounts.extend(("--mount", f"type=bind,source={src},target=/mounts/{alias}{ro}"))
    return [
        docker, "run", "--rm", "--name", name, "--pull=never", "--init",
        "--network=none", "--ipc=none", "--cgroupns=private", "--read-only", "--user=65534:65534",
        "--cap-drop=ALL", "--security-opt=no-new-privileges=true", "--no-healthcheck",
        "--cpus=1", "--memory=256m", "--memory-swap=256m", "--pids-limit=64",
        "--ulimit", "nofile=256:256", "--ulimit", "core=0:0", "--log-driver=none",
        "--tmpfs", "/tmp:rw,nodev,nosuid,noexec,size=32m,mode=1777",
        "--mount", f"type=bind,source={snapshot},target=/workspace,readonly",
        *extra_mounts,
        "--workdir=/workspace", "--env", "HOME=/tmp", "--env", "PYTHONDONTWRITEBYTECODE=1",
        # Docker's client otherwise injects proxy credentials from its configuration.
        *(arg for key in _PROXY_VARIABLES for arg in ("--env", f"{key}=")),
        "--entrypoint=/bin/sh", image, "-c", _ENTRYPOINT, "human-agent", marker, str(timeout_s), command,
    ]


def _read_output(arguments: list[str], timeout_s: int) -> tuple[int | None, bytes]:
    deadline = time.monotonic() + timeout_s + _DOCKER_TIMEOUT
    output = bytearray()
    exit_code: int | None = None
    with subprocess.Popen(
        arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
    ) as proc:
        try:
            assert proc.stdout is not None
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while (remaining := deadline - time.monotonic()) > 0 and selector.select(remaining):
                    chunk = os.read(proc.stdout.fileno(), 8192)
                    if not chunk:
                        exit_code = proc.wait(timeout=max(0, deadline - time.monotonic()))
                        break
                    output.extend(chunk[:_MAX_CAPTURE_BYTES - len(output)])
        except subprocess.TimeoutExpired:
            pass
        finally:
            if proc.poll() is None:
                proc.kill()
    return exit_code, bytes(output)


def _remove_container(docker: str, name: str) -> bool:
    for _ in range(2):
        try:
            result = _docker_query(docker, "rm", "--force", "--volumes", name)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0 or "no such container" in result.stderr.casefold():
            return True
    return False


def execute_workspace_command(
    workspace: CommandWorkspace, command: str, *, timeout_s: int | None = None, pin_image: bool = False,
    mounts: Collection[MountSpec] = (),
) -> tuple[str, CommandArtifact]:
    timeout_s = COMMAND_TIMEOUT if timeout_s is None else timeout_s
    if invalid_request(command, timeout_s):
        return command_refusal(command, "命令为空、包含无效字符或超过长度限制。")

    docker = shutil.which("docker")
    unavailable = "Docker 隔离不可用。请检查本机 Linux Docker 引擎和 python:3.13-slim 镜像。"
    if docker is None or Path(docker).resolve().is_relative_to(workspace.root):
        return command_refusal(command, unavailable)
    try:
        if not _docker_ready(docker):
            return command_refusal(command, unavailable)
        image=IMAGE
        if pin_image:
            image = _docker_query(docker, "image", "inspect", "--format", "{{.Id}}", IMAGE).stdout.strip()
            if not _is_sha256_digest(image):
                return command_refusal(command, unavailable)
    except (OSError, subprocess.TimeoutExpired):
        return command_refusal(command, unavailable)

    run_id = uuid4().hex
    name = NAME_PREFIX + run_id
    marker = f"human-agent-started-{run_id}"
    try:
        with workspace.snapshot() as snapshot:
            try:
                exit_code, raw = _read_output(
                    _invocation(docker, name, snapshot, marker, command, timeout_s, image, mounts=mounts), timeout_s,
                )
            finally:
                removed = _remove_container(docker, name)
    except WorkspaceBoundaryError as exc:
        return command_refusal(command, str(exc))
    except OSError:
        return command_refusal(command, "无法准备工作区快照或启动 Docker 隔离。")

    output = raw.decode("utf-8", errors="replace")
    _, started, stdout = output.partition(marker + "\n")
    if not removed:
        return f"Docker 未确认清理容器 {name}。", {"executed": bool(started), "exit_code": None, "command": command}
    if not started:
        return command_refusal(command, unavailable)
    artifact: CommandArtifact = {"executed": True, "exit_code": exit_code, "command": command}
    if pin_image:
        artifact["image"]=image
    if exit_code is None:
        return "容器命令超时，已清理容器。", artifact
    return f"[exit_code={exit_code}]\n{stdout.strip()[:3500]}", artifact


class DockerSandboxBackend:
    def is_available(self) -> tuple[bool, str]:
        docker = shutil.which("docker")
        try:
            if docker and _docker_ready(docker):
                return True, "本机 Docker 沙箱"
        except (OSError, subprocess.TimeoutExpired):
            pass
        return False, "Docker 隔离不可用。请检查本机 Linux Docker 引擎和 python:3.13-slim 镜像。"

    def execute(
        self, workspace: CommandWorkspace, command: str, *, allow_write: bool = False, timeout_s: int = 15,
        mounts: Collection[MountSpec] = (),
    ) -> tuple[str, CommandArtifact]:
        if allow_write:
            return command_refusal(command, "Docker 兼容模式仅用于只读验收。")
        return execute_workspace_command(workspace, command, timeout_s=timeout_s, mounts=mounts)
