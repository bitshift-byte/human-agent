"""Derive executable task outcomes from the runtime's tool messages."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import NamedTuple

from langchain_core.messages import BaseMessage, ToolMessage

from .targets import arguments, matches_command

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


def _is_test_command(command: str) -> bool:
    if re.search(r"[;&|<>\n`]|\$\(", command):
        return False
    parts = arguments(command)
    if parts[:2] == ["uv", "run"]:
        parts = parts[2:]
    if not parts or any(p in {"-h", "--help", "--version", "--collect-only", "--co", "--list", "--listTests"}
                        for p in parts):
        return False
    return (
        parts[0] == "pytest"
        or (re.fullmatch(r"python(?:3(?:\.\d+)?)?", parts[0]) is not None
            and parts[1:3] in (["-m", "unittest"], ["-m", "pytest"]))
        or parts[:2] in (["npm", "test"], ["pnpm", "test"], ["yarn", "test"], ["go", "test"], ["cargo", "test"])
    )


class CommandOutcome(NamedTuple):
    success: bool | None
    display_text: str
    receipt: str
    exit_code: int = -1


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
                or (expected == "tests" and not _is_test_command(command))):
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
        receipt = CommandOutcome(code == 0, summary, f"{label}退出码 {code}。", code)
        if expected == "command":
            return receipt
        verdicts[command] = receipt
    for desired in (False, None, True):
        for verdict in verdicts.values():
            if verdict.success is desired:
                return verdict
    missing = "这次没有拿到可核对的测试结果。" if expected == "tests" else "这次没有拿到可核对的命令执行结果。"
    return CommandOutcome(None, refusal[:560] or missing, missing)
