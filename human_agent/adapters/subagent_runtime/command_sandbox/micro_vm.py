"""Bounded Python computation through the bundled Monty worker."""

from __future__ import annotations

import ast
import importlib.util
import os
import re
import shlex
import sys
from pathlib import Path

from human_agent.contracts import CommandArtifact
from human_agent.ports import CommandWorkspace

from .command_support import MAX_CAPTURE_BYTES, command_receipt, command_refusal, invalid_request
from .workspace import WorkspaceBoundaryError

_COMPUTE = re.compile(r"""python3[ \t]+-c[ \t]+(?:'[^']*'|"[^"$`]*")[ \t]*""", re.S)
_SAFE_MODULES = {"json", "math", "collections", "itertools", "re", "pathlib"}


def compute_script(command: str) -> str | None:
    if not _COMPUTE.fullmatch(command.strip(" \t")):
        return None
    try:
        arguments = shlex.split(command)
        if len(arguments) != 3:
            return None
        script = arguments[2]
        tree = ast.parse(script)
    except (SyntaxError, ValueError, RecursionError):
        return None
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(name.name not in _SAFE_MODULES for name in node.names):
            return None
        if isinstance(node, ast.ImportFrom) and (node.module not in _SAFE_MODULES or node.level):
            return None
    return script


class MicroVmSandboxBackend:
    @staticmethod
    def _binary() -> Path:
        suffix = ".exe" if os.name == "nt" else ""
        return Path(sys.executable).parent / f"monty{suffix}"

    def is_available(self) -> tuple[bool, str]:
        available = self._binary().is_file() and importlib.util.find_spec("pydantic_monty") is not None
        if available:
            return True, "Monty Python"
        return False, "缺少 Monty 组件，可安装 Human Agent 的 microvm 可选依赖。"

    def execute(
        self, workspace: CommandWorkspace, command: str, *, allow_write: bool = False, timeout_s: int = 15,
    ) -> tuple[str, CommandArtifact]:
        if invalid_request(command, timeout_s):
            return command_refusal(command, "命令或超时参数无效。")
        script = compute_script(command)
        if script is None:
            return command_refusal(command, "Monty 模式面向单条带引号的 Python 计算命令。项目测试请使用原生隔离。")
        available, detail = self.is_available()
        if not available:
            return command_refusal(command, detail)
        from pydantic_monty import Monty, MontyRuntimeError, MountDir

        printed = bytearray()

        def capture(_stream: str, chunk: str) -> None:
            printed.extend(chunk.encode("utf-8", errors="replace")[:MAX_CAPTURE_BYTES - len(printed)])

        started = False
        try:
            with workspace.snapshot() as snapshot:
                mount = MountDir(host_path=str(snapshot), virtual_path="/",
                                 mode="overlay" if allow_write else "read-only", write_bytes_limit=8 * 1024 * 1024)
                with Monty(binary_path=self._binary(), max_processes=1, request_timeout=timeout_s + 2) as pool:
                    with pool.checkout(limits={
                        "max_memory": 16 * 1024 * 1024, "max_duration_secs": float(timeout_s),
                        "max_recursion_depth": 100, "max_suspensions": 512,
                    }) as session:
                        started = True
                        session.feed_run(script, mount=mount, print_callback=capture)
        except MontyRuntimeError as exc:
            detail = exc.display(format="type-msg")
            return command_receipt("microvm", command, detail, 1, timed_out="TimeoutError" in detail)
        except TimeoutError:
            if started:
                return command_receipt("microvm", command, "", None, timed_out=True)
            return command_refusal(command, "Monty 启动超时。")
        except (OSError, ValueError, WorkspaceBoundaryError) as exc:
            return command_refusal(command, f"无法执行 Monty 计算。{str(exc)[:240]}")
        return command_receipt("microvm", command, printed.decode("utf-8", errors="replace"), 0)
