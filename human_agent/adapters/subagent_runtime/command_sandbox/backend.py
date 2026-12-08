"""Choose an explicitly configured isolated command backend."""

from __future__ import annotations

from human_agent.contracts import CommandArtifact
from human_agent.ports import CommandSandboxPort, CommandWorkspace

from .command_support import command_refusal, invalid_request
from .docker import DockerSandboxBackend
from .micro_vm import MicroVmSandboxBackend, compute_script
from .native_os import NativeOsSandboxBackend


class SandboxRouter:
    def __init__(self, mode: str = "auto") -> None:
        if mode not in {"auto", "native", "microvm", "docker"}:
            raise ValueError("HUMAN_AGENT_SANDBOX 请选择 auto、native、microvm 或 docker。")
        self._mode = mode
        self._microvm = MicroVmSandboxBackend()
        self._native = NativeOsSandboxBackend()
        self._docker = DockerSandboxBackend() if mode == "docker" else None

    def is_available(self) -> tuple[bool, str]:
        if self._docker is not None:
            return self._docker.is_available()
        if self._mode == "microvm":
            return self._microvm.is_available()
        native = self._native.is_available()
        if self._mode == "auto" and not native[0] and self._microvm.is_available()[0]:
            return True, "Monty 计算隔离可用。系统命令需要原生隔离。"
        return native

    def execute(
        self, workspace: CommandWorkspace, command: str, *, allow_write: bool = False, timeout_s: int = 15,
    ) -> tuple[str, CommandArtifact]:
        if invalid_request(command, timeout_s):
            return command_refusal(command, "命令或超时参数无效。")
        backend: CommandSandboxPort
        if self._docker is not None:
            backend = self._docker
        elif self._mode == "microvm" or (
            self._mode == "auto" and compute_script(command) is not None and self._microvm.is_available()[0]
        ):
            backend = self._microvm
        else:
            backend = self._native
        return backend.execute(workspace, command, allow_write=allow_write, timeout_s=timeout_s)


def build_command_sandbox(mode: str = "auto") -> CommandSandboxPort:
    return SandboxRouter(mode)
