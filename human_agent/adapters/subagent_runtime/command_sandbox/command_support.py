"""Bounded command input and shared receipt formatting."""

from human_agent.contracts import CommandArtifact

MAX_CAPTURE_BYTES = 16 * 1024


def command_refusal(command: str, message: str) -> tuple[str, CommandArtifact]:
    return message, {"executed": False, "exit_code": None, "command": command}


def invalid_request(command: str, timeout_s: int) -> bool:
    return not command.strip() or "\0" in command or len(command) > 8000 or not 1 <= timeout_s <= 120


def command_receipt(
    backend: str, command: str, output: str, exit_code: int | None, *, timed_out: bool = False,
) -> tuple[str, CommandArtifact]:
    header = "命令超时，已终止隔离进程。" if timed_out else f"[exit_code={exit_code}]"
    return f"{header}\n{output.strip()[:3500]}", {
        "executed": True, "exit_code": exit_code, "command": command, "backend": backend, "timed_out": timed_out,
    }
