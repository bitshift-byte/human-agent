"""Derive executable task outcomes from the runtime's tool messages."""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from typing import NamedTuple

from langchain_core.messages import BaseMessage, ToolMessage

from human_agent.contracts import is_test_command
from human_agent.core.acceptance import empty_test_run, test_evidence

from .targets import matches_command

_CLAUSE_SEPARATORS = frozenset("\n。；，,;！？!?")
_ZH_STOP_CHARS = frozenset("\n。；，")
_EN_STOP_CHARS = frozenset("\n.!?")
_ZH_TEST_VERBS = ("运行", "跑一遍", "跑一下", "跑一次", "跑", "执行")
_ZH_TEST_NOUNS = ("测试", "单测", "用例", "unittest", "pytest")
_ZH_CMD_VERBS = ("运行", "执行")
_ZH_CMD_NOUNS = ("脚本", "命令")
_EN_VERBS = ("run", "execute")
_EN_TEST_NOUNS = ("test", "tests", "unittest", "pytest")
_EN_CMD_NOUNS = ("script", "command")
_ZH_NOT_REQUESTED = tuple(
    prefix + middle + verb
    for prefix in ("不要", "不用", "不需要", "不必", "不允许", "不", "无需", "禁止", "是否", "有没有")
    for middle in ("", "再", "实际")
    for verb in ("运行", "执行", "跑")
)
_EN_NOT_REQUESTED = ("don't", "do not", "without", "whether")


def _is_word_char(ch: str) -> bool:
    return ch == "_" or ch.isalnum()


def _find_word(text: str, word: str, start: int = 0) -> int:
    pos = start
    wlen = len(word)
    n = len(text)
    while True:
        idx = text.find(word, pos)
        if idx < 0:
            return -1
        before_ok = idx == 0 or not _is_word_char(text[idx - 1])
        after_ok = idx + wlen >= n or not _is_word_char(text[idx + wlen])
        if before_ok and after_ok:
            return idx
        pos = idx + 1


def _split_clauses(text: str) -> list[str]:
    clauses: list[str] = []
    start = 0
    for idx, ch in enumerate(text):
        if ch in _CLAUSE_SEPARATORS:
            clauses.append(text[start:idx])
            start = idx + 1
    clauses.append(text[start:])
    return clauses


def _is_not_requested(clause: str) -> bool:
    if any(phrase in clause for phrase in _ZH_NOT_REQUESTED):
        return True
    lower = clause.lower()
    return any(_find_word(lower, phrase) >= 0 for phrase in _EN_NOT_REQUESTED)


def _has_zh_verb_noun(clause_lower: str, verbs: tuple[str, ...], nouns: tuple[str, ...], max_gap: int) -> bool:
    n = len(clause_lower)
    for verb in verbs:
        pos = 0
        vlen = len(verb)
        while (idx := clause_lower.find(verb, pos)) >= 0:
            after = idx + vlen
            limit = min(n, after + max_gap)
            stop = after
            while stop < limit and clause_lower[stop] not in _ZH_STOP_CHARS:
                stop += 1
            for noun in nouns:
                nidx = clause_lower.find(noun, after)
                if nidx >= 0 and nidx <= stop:
                    return True
            pos = idx + 1
    return False


def _has_en_verb_noun(clause_lower: str, verbs: tuple[str, ...], nouns: tuple[str, ...], max_gap: int) -> bool:
    n = len(clause_lower)
    for verb in verbs:
        pos = 0
        vlen = len(verb)
        while (idx := _find_word(clause_lower, verb, pos)) >= 0:
            after = idx + vlen
            limit = min(n, after + max_gap)
            stop = after
            while stop < limit and clause_lower[stop] not in _EN_STOP_CHARS:
                stop += 1
            for noun in nouns:
                nidx = _find_word(clause_lower, noun, after)
                if nidx >= 0 and nidx <= stop:
                    return True
            pos = idx + 1
    return False


def _requests_tests(clause: str) -> bool:
    lower = clause.lower()
    return (
        _has_zh_verb_noun(lower, _ZH_TEST_VERBS, _ZH_TEST_NOUNS, 22)
        or _has_en_verb_noun(lower, _EN_VERBS, _EN_TEST_NOUNS, 28)
    )


def _requests_command(clause: str) -> bool:
    lower = clause.lower()
    return (
        _has_zh_verb_noun(lower, _ZH_CMD_VERBS, _ZH_CMD_NOUNS, 20)
        or _has_en_verb_noun(lower, _EN_VERBS, _EN_CMD_NOUNS, 28)
    )


def _has_ran_zero_tests(stdout: str) -> bool:
    return _find_word(stdout, "Ran 0 test") >= 0 or _find_word(stdout, "Ran 0 tests") >= 0


def resolve_expected_result(expected: str, user_request: str) -> str:
    instructions = [line for line in _split_clauses(user_request) if not _is_not_requested(line)]
    if any(_requests_tests(line) for line in instructions):
        return "tests"
    if expected == "inspect" and any(_requests_command(line) for line in instructions):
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
        if expected == "tests" and code == 0 and _has_ran_zero_tests(stdout):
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


def greenfield_script_verification(messages: Sequence[BaseMessage]) -> tuple[str, CommandOutcome | None]:
    """Fallback self-check receipt ONLY for greenfield workspaces with no pre-existing test suite.

    Requires a passing python verification command executed AFTER the last file write with no
    subsequent failing command.
    """
    last_write_idx = -1
    for idx, message in enumerate(messages):
        if (
            isinstance(message, ToolMessage)
            and message.name in {"apply_patch", "write_workspace_file"}
            and message.status == "success"
        ):
            last_write_idx = idx
    if last_write_idx < 0:
        return "", None
    for message in reversed(messages[last_write_idx + 1 :]):
        if not isinstance(message, ToolMessage) or message.name != "run_workspace_command":
            continue
        artifact = message.artifact
        if not isinstance(artifact, dict) or artifact.get("executed") is not True:
            continue
        code = artifact.get("exit_code")
        if code != 0:
            return "", None
        command = str(artifact.get("command") or "").strip()
        first = command.split()[0] if command else ""
        if first.endswith(("python", "python3")):
            stdout = message.text.partition("\n")[2].strip()
            summary = f"已运行空白工作区自检命令，退出码 0。"
            if stdout:
                summary += f"\n\n{stdout[:560]}"
            receipt = CommandOutcome(
                True, summary, "自检退出码 0。", 0, hashlib.sha256(command.encode()).hexdigest(), True,
            )
            return command, receipt
    return "", None
