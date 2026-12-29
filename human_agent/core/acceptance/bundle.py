"""Shared deterministic acceptance receipt and test-evidence helpers."""

from __future__ import annotations

import hashlib
import json
import shlex

_ASCII_IDENT_START = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
_ASCII_IDENT_REST = _ASCII_IDENT_START | frozenset("0123456789")
_SHELL_META = frozenset(";&|`$<>")
_NONZERO_DIGITS = frozenset("123456789")


def source_group(digests):
    """Preserve the contract hash for sets of distinct source digests."""
    unique = sorted(set(filter(None, digests)))
    return hashlib.sha256(json.dumps(unique).encode()).hexdigest() if unique else ""


def check(key, status, detail):
    return dict(key=key, status=status, detail=detail)


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _starts_with_word(text: str, prefix: str) -> bool:
    if not text.startswith(prefix):
        return False
    end = len(prefix)
    return end == len(text) or not _is_word_char(text[end])


def _is_env_assignment(token: str) -> bool:
    name, sep, value = token.partition("=")
    if not sep or not name or name[0] not in _ASCII_IDENT_START:
        return False
    if not all(ch in _ASCII_IDENT_REST for ch in name[1:]):
        return False
    return not any(ch.isspace() or ch in _SHELL_META for ch in value)


def _is_python_executable(token: str) -> bool:
    if token in ("python", "python3"):
        return True
    if token.startswith("python3."):
        minor = token[8:]
        return bool(minor) and minor.isascii() and minor.isdigit()
    return False


def _read_ascii_digits(text: str, start: int) -> tuple[str, int]:
    pos = start
    end = len(text)
    while pos < end and text[pos].isascii() and text[pos].isdigit():
        pos += 1
    return text[start:pos], pos


def _has_positive_word_count(output: str, label: str) -> bool:
    needle = " " + label
    start = 0
    nlen = len(needle)
    olen = len(output)
    while True:
        idx = output.find(needle, start)
        if idx == -1:
            return False
        after = idx + nlen
        if after == olen or not _is_word_char(output[after]):
            dig_start = idx
            while dig_start > 0 and output[dig_start - 1].isascii() and output[dig_start - 1].isdigit():
                dig_start -= 1
            if (
                dig_start < idx
                and output[dig_start] in _NONZERO_DIGITS
                and (dig_start == 0 or not _is_word_char(output[dig_start - 1]))
            ):
                return True
        start = idx + 1


def _has_tap_positive(output: str, label: str) -> bool:
    needle = f"# {label} "
    start = 0
    nlen = len(needle)
    olen = len(output)
    while True:
        idx = output.find(needle, start)
        if idx == -1:
            return False
        digits, after = _read_ascii_digits(output, idx + nlen)
        if digits and digits[0] in _NONZERO_DIGITS and (after == olen or not _is_word_char(output[after])):
            return True
        start = idx + 1


def _unittest_ran_count(output: str) -> int | None:
    for line in output.splitlines():
        if not line.startswith("Ran "):
            continue
        digits, pos = _read_ascii_digits(line, 4)
        if not digits:
            continue
        rest = line[pos:]
        if _starts_with_word(rest, " tests") or _starts_with_word(rest, " test"):
            return int(digits)
    return None


def _unittest_skipped_count(output: str) -> int:
    start = 0
    while True:
        idx = output.find("skipped=", start)
        if idx == -1:
            return 0
        if idx == 0 or not _is_word_char(output[idx - 1]):
            digits, _ = _read_ascii_digits(output, idx + 8)
            if digits:
                return int(digits)
        start = idx + 1


def _unittest_status_matches(output: str, *, failed: bool) -> bool:
    for line in output.splitlines():
        if failed:
            if not line.startswith("FAILED ("):
                continue
            for marker in ("failures=", "errors="):
                idx = line.find(marker)
                if idx != -1 and idx + len(marker) < len(line) and line[idx + len(marker)] in _NONZERO_DIGITS:
                    return True
        else:
            if line == "OK" or (line.startswith("OK") and line[2].isspace()):
                return True
    return False


def empty_test_run(output):
    for line in output.splitlines():
        cleaned = line.lstrip()
        if cleaned.startswith("="):
            cleaned = cleaned.lstrip("=").lstrip()
        lower = cleaned.casefold()
        for phrase in (
            "ran 0 tests",
            "ran 0 test",
            "no tests ran",
            "no tests found",
            "no tests collected",
            "collected 0 items",
            "0 passing",
        ):
            if _starts_with_word(lower, phrase):
                return True
        if lower.startswith("tests:"):
            rest = lower[6:]
            stripped = rest.lstrip()
            if len(stripped) < len(rest) and _starts_with_word(stripped, "0 total"):
                return True
    return False


def test_evidence(command, output, *, failed=False):
    """Recognize actual test results, not arbitrary process exit codes."""
    if not command or not output or empty_test_run(output):
        return False
    try:
        argv = shlex.split(command)
    except ValueError:
        return False
    if not argv or any(c in command for c in ";&|\n`$<>"):
        return False
    if argv[0] == "env":
        argv = argv[1:]
    while argv and _is_env_assignment(argv[0]):
        argv = argv[1:]
    if not argv:
        return False
    if _is_python_executable(argv[0]) and argv[1:2] == ["-m"]:
        argv = argv[2:]
    if not argv:
        return False
    if argv[0] == "unittest":
        count = _unittest_ran_count(output)
        if count is None:
            return False
        skipped = _unittest_skipped_count(output)
        return count > skipped and _unittest_status_matches(output, failed=failed)
    if failed and (argv[0] in {"pytest", "vitest", "jest"} or argv[:2] in (["npm", "test"], ["node", "--test"])):
        return _has_positive_word_count(output, "failed") or _has_tap_positive(output, "fail")
    if argv[0] == "pytest":
        return _has_positive_word_count(output, "passed")
    if argv[:2] in (["npm", "test"], ["node", "--test"]) or argv[0] in {"vitest", "jest"}:
        return _has_positive_word_count(output, "passed") or _has_tap_positive(output, "pass")
    return False
