"""Choose an explicitly configured or tiered isolated command backend."""

from __future__ import annotations

import os
import time
from collections.abc import Collection

from human_agent.contracts import CommandArtifact, MountSpec
from human_agent.ports import CommandSandboxPort, CommandWorkspace

from .command_support import command_refusal, invalid_request
from .docker import DockerSandboxBackend
from .micro_vm import MicroVmSandboxBackend, compute_script
from .native_os import NativeOsSandboxBackend

_DOCKER_PROBE_TTL_S = 30.0


class SandboxRouter:
    def __init__(self, mode: str = "auto") -> None:
        if mode not in {"auto", "native", "microvm", "docker"}:
            raise ValueError("HUMAN_AGENT_SANDBOX 请选择 auto、native、microvm 或 docker。")
        self._mode = mode
        self._microvm = MicroVmSandboxBackend()
        self._native = NativeOsSandboxBackend()
        self._docker = DockerSandboxBackend() if mode in {"docker", "auto"} else None
        self._docker_probe_cache: tuple[float, tuple[bool, str]] | None = None

    def _docker_status(self) -> tuple[bool, str]:
        if self._docker is None:
            return False, "Docker 隔离未启用。"
        now = time.monotonic()
        if self._docker_probe_cache is not None and (now - self._docker_probe_cache[0]) < _DOCKER_PROBE_TTL_S:
            return self._docker_probe_cache[1]
        status = self._docker.is_available()
        self._docker_probe_cache = (now, status)
        return status

    def is_available(self) -> tuple[bool, str]:
        if self._mode == "docker":
            assert self._docker is not None
            return self._docker.is_available()
        if self._mode == "microvm":
            return self._microvm.is_available()
        native = self._native.is_available()
        if self._mode == "auto" and not native[0]:
            docker_ok, docker_msg = self._docker_status()
            if docker_ok:
                return True, docker_msg
            if self._microvm.is_available()[0]:
                return True, "Monty 计算隔离可用。系统命令需要原生隔离或 Docker。"
        return native

    def execute(
        self, workspace: CommandWorkspace, command: str, *, allow_write: bool = False, timeout_s: int = 15,
        mounts: Collection[MountSpec] = (),
    ) -> tuple[str, CommandArtifact]:
        if invalid_request(command, timeout_s):
            return command_refusal(command, "命令或超时参数无效。")
        backend: CommandSandboxPort
        if self._mode == "docker":
            assert self._docker is not None
            backend = self._docker
        elif self._mode == "microvm":
            backend = self._microvm
        elif self._mode == "native":
            backend = self._native
        else:
            prefer_docker = os.environ.get("HUMAN_AGENT_SANDBOX_PREFER_DOCKER", "0") == "1"
            if not mounts and compute_script(command) is not None and self._microvm.is_available()[0]:
                backend = self._microvm
            elif prefer_docker and not allow_write and self._docker_status()[0]:
                assert self._docker is not None
                backend = self._docker
            elif self._native.is_available()[0]:
                backend = self._native
            elif not allow_write and self._docker_status()[0]:
                assert self._docker is not None
                backend = self._docker
            else:
                backend = self._native
        result = backend.execute(workspace, command, allow_write=allow_write, timeout_s=timeout_s, mounts=mounts)
        if (
            self._mode == "auto"
            and backend is self._native
            and not allow_write
            and not result[1].get("executed")
            and "sandbox_apply: Operation not permitted" in result[0]
            and self._docker_status()[0]
        ):
            assert self._docker is not None
            return self._docker.execute(workspace, command, allow_write=False, timeout_s=timeout_s, mounts=mounts)
        return result


def build_command_sandbox(mode: str = "auto") -> CommandSandboxPort:
    return SandboxRouter(mode)
