"""Derive executable task outcomes from the runtime's tool messages."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from typing import NamedTuple

from langchain_core.messages import BaseMessage, ToolMessage

from human_agent.contracts import is_test_command
from human_agent.core.acceptance import empty_test_run, test_evidence

from .targets import matches_command

_RUN_TESTS = re.compile(
    r"(?:运行|跑(?:一[遍下次])?|执行)[^\n。；，]{0,22}(?:测试|单测|用例|unittest|pytest)|"
    r"\b(?:run|execute)\b[^\n.!?]{0,28}\b(?:tests?|unittest|pytest)\b", re.I,
)
_RUN_COMMAND = re.compile(
    r"(?:运行|执行)[^\n。；，]{0,20}(?:脚本|命令)|\b(?:run|execute)\b[^\n.!?]{0,28}\b(?:script|command)\b", re.I,
)
_NOT_REQUESTED = re.compile(
    r"(?:不(?:要|用|需要|必|允许)?|无需|禁止|是否|有没有)(?:再|实际)?(?:运行|执行|跑)|"
    r"\b(?:don't|do not|without|whether)\b", re.I,
)


def resolve_expected_result(expected: str, user_request: str) -> str:
    instructions = [line for line in re.split(r"[\n。；，,;！？!?]", user_request) if not _NOT_REQUESTED.search(line)]
    if any(_RUN_TESTS.search(line) for line in instructions):
        return "tests"
    if expected == "inspect" and any(_RUN_COMMAND.search(line) for line in instructions):
        return "command"
    return expected


class CommandOutcome(NamedTuple):
    success: bool | None
    display_text: str
    receipt: str
    exit_code: int = -1
    digest: str = ""
    verified: bool = False


def command_outcome(expected: str, messages: Sequence[BaseMessage], user_request: str) -> CommandOutcome:
    verdicts: dict[str, CommandOutcome] = {}
    refusal = ""
    for message in reversed(messages):
        if not isinstance(message, ToolMessage) or message.name != "run_workspace_command":
            continue
        artifact = message.artifact
        if not isinstance(artifact, dict):
            continue
        command = artifact.get("command")
        if (not isinstance(command, str) or command in verdicts or not matches_command(command, user_request)
                or (expected == "tests" and not is_test_command(command))):
            continue
        if artifact.get("executed") is not True:
            refusal = refusal or message.text.strip()
            continue
        code = artifact.get("exit_code")
        if type(code) is not int:
            verdicts[command] = CommandOutcome(
                None, f"已启动「{command}」，未取得可核对的退出码。", "未取得可核对的退出码。",
            )
            continue
        stdout = message.text.partition("\n")[2].strip()
        if expected == "tests" and code == 0 and re.search(r"\bRan 0 tests?\b", stdout):
            verdicts[command] = CommandOutcome(None, f"已运行「{command}」，没有发现可执行的测试。",
                                                "没有发现可执行的测试。", code)
            continue
        label = "测试" if expected == "tests" else "命令"
        summary = f"已运行「{command}」，退出码 {code}。"
        if stdout:
            summary += f"\n\n{stdout[:560]}"
        receipt = CommandOutcome(
            code == 0, summary, f"{label}退出码 {code}。", code, hashlib.sha256(command.strip().encode()).hexdigest(),
            expected == "tests" and code == 0 and test_evidence(command, stdout),
        )
        if expected == "command":
            return receipt
        verdicts[command] = receipt
    for desired in (False, None, True):
        for verdict in verdicts.values():
            if verdict.success is desired:
                return verdict
    missing = "这次没有拿到可核对的测试结果。" if expected == "tests" else "这次没有拿到可核对的命令执行结果。"
    return CommandOutcome(None, refusal[:560] or missing, missing)


def code_change_verification(messages: Sequence[BaseMessage]) -> tuple[str, CommandOutcome | None]:
    """Extract the latest passing verified test command executed AFTER the last successful file write."""
    last_write_idx = -1
    for idx, message in enumerate(messages):
        if (
            isinstance(message, ToolMessage)
            and message.name in {"apply_patch", "write_workspace_file"}
            and message.status == "success"
        ):
            last_write_idx = idx
    search_start = last_write_idx + 1 if last_write_idx >= 0 else 0
    saw_failed_test = False
    for message in reversed(messages[search_start:]):
        if not isinstance(message, ToolMessage) or message.name != "run_workspace_command":
            continue
        artifact = message.artifact
        if not isinstance(artifact, dict) or artifact.get("executed") is not True:
            continue
        command = artifact.get("command")
        if not isinstance(command, str) or not command.strip() or not is_test_command(command):
            continue
        code = artifact.get("exit_code")
        stdout = message.text.partition("\n")[2].strip()
        if code != 0:
            saw_failed_test = True
            continue
        if saw_failed_test:
            # A later test failed after this earlier pass (or same pass); keep scanning won't help since we go newest->oldest.
            return "", None
        if empty_test_run(stdout) or not test_evidence(command, stdout):
            continue
        summary = f"已运行「{command}」，退出码 0。"
        if stdout:
            summary += f"\n\n{stdout[:560]}"
        receipt = CommandOutcome(
            True, summary, "测试退出码 0。", 0, hashlib.sha256(command.strip().encode()).hexdigest(), True,
        )
        return command.strip(), receipt
    return "", None
