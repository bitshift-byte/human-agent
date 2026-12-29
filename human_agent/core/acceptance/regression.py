"""Grade structured execution receipts. Never interpret a specialist's message as a run."""

from hashlib import sha256
import logging

from human_agent.contracts import OrganResult

logger = logging.getLogger(__name__)

_HEX_LOWER = frozenset("0123456789abcdef")
_GRADING_EXACT = frozenset({
    "test", "tests", "__tests__", "conftest.py", "pytest.ini", "tox.ini",
    "pyproject.toml", "setup.py", "setup.cfg", ".github",
})


def _is_git_sha(value: object) -> bool:
    return isinstance(value, str) and len(value) in (40, 64) and all(ch in _HEX_LOWER for ch in value)


def _is_image_digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and value.startswith("sha256:")
        and len(value) == 71
        and all(ch in _HEX_LOWER for ch in value[7:])
    )


def _is_grading_path(path: str) -> bool:
    for segment in path.split("/"):
        low = segment.casefold()
        if (
            low in _GRADING_EXACT
            or low.startswith("test_")
            or low.endswith("_test.py")
            or low.startswith("requirements")
        ):
            return True
    return False


def _run(run: dict, snapshot: str) -> bool:
    if not isinstance(run, dict) or run.get("snapshot") != snapshot:
        return False
    if any(not isinstance(run.get(key), str) or not run[key].strip() for key in ("command", "assertion")):
        return False
    if any(type(run.get(key)) is not int for key in ("count", "skipped", "exit_code", "duration_ms", "process_exit_code")):
        return False
    # The host checks returned values. A process failure can never reproduce an assertion.
    failures = run.get("failures")
    return (run["process_exit_code"] == 0 and run["count"] > 0 and run["skipped"] == 0
            and run["duration_ms"] >= 0 and isinstance(failures, list)
            and all(type(i) is int and 0 <= i < run["count"] for i in failures)
            and len(set(failures)) == len(failures) and run["exit_code"] == int(bool(failures)))


def _grade(spec: dict, result: OrganResult, receipt: dict) -> tuple:
    base, candidate = receipt["base"], receipt["candidate"]
    if (not all(_is_git_sha(v) for v in (base, candidate))
            or base == candidate or candidate != result.commit_sha or spec.get("base", base) != base):
        return None, "基线或候选版本与执行回执不符，请在同一快照重新复验。"
    if (any(receipt[k] is not True for k in ("isolated", "network_disabled", "grading_unchanged",
                                             "dependencies_unchanged"))
            or not _is_image_digest(receipt["image"])):
        return None, "请确认隔离可用、网络已关闭，并固定运行镜像、依赖和评分脚本。"
    files = receipt["changed_files"]
    if not spec.get("scope"):
        return None, "缺少已确认的修改范围。"
    if (not isinstance(files, list) or set(files) != set(spec["scope"]) or set(files) != set(result.changed_files)
            or any(_is_grading_path(path) or "\\" in path or set(path.split("/")) & {"", ".", ".."}
                   for path in files)):
        return False, "候选改动含评分文件或与已批准范围不符。"
    before = receipt["before"]
    if (not isinstance(before, list) or len(before) != 2
            or any(not _run(r, base) or r["exit_code"] != 1 for r in before)
            or before[0]["failures"] != before[1]["failures"]):
        return None, "原版本需在相同环境连续两次复现目标断言失败。"
    after, suite, hidden = receipt["after"], receipt["regression"], receipt["hidden"]
    if not all(_run(r, candidate) for r in (after, suite, hidden)):
        return None, "候选版本的目标断言、回归或隐藏用例未运行完整，可能发生跳过或快照不一致。"
    if any(r[k] != after[k] for k in ("command", "assertion", "count") for r in before):
        return None, "修订前后必须运行同一命令、用例数量和目标断言。"
    if len({(r["command"], r["assertion"]) for r in (after, suite, hidden)}) != 3:
        return None, "需分别执行目标用例、相关回归及独立反例。"
    metadata = dict(base=base, candidate=candidate, image=receipt["image"][:160], changed_files=files, runs=[])
    for name, run in zip(("before", "repeat", "after", "regression", "hidden"), [*before, after, suite, hidden]):
        metadata["runs"].append(dict(stage=name, assertion=run["assertion"][:160],
                                     command_digest=sha256(run["command"].encode()).hexdigest(),
                                     count=run["count"], skipped=run["skipped"], exit_code=run["exit_code"],
                                     process_exit_code=run["process_exit_code"], failures=run["failures"],
                                     duration_ms=run["duration_ms"]))
    if any(r["exit_code"] != 0 for r in (after, suite, hidden)):
        return False, "候选版本未通过目标断言、相关回归或独立反例。", metadata
    return True, (f"原版本两次复现同一断言，候选通过目标用例 {after['count']} 项、"
                  f"回归 {suite['count']} 项、独立反例 {hidden['count']} 项，均未跳过。"), metadata


def regression_checks(spec: dict, result: OrganResult | None) -> list[dict]:
    """Only the isolation adapter supplies the callback, which is never serialized as input."""
    readback = getattr(result, "regression_readback", None)
    if not spec.get("regression_required") and readback is None:
        return []
    missing = dict(key="regression", status="unknown", detail="缺少可信的隔离复现与修复后复验回执。")
    if (not callable(readback) or result.approval_denied or result.spinal_violation or result.needs_input
            or result.baseline_approved is False):
        return [missing]
    try:
        receipt = readback()
    except Exception:
        logger.warning("Failed to read isolated regression receipt", exc_info=True)
        return [dict(missing, detail="无法回读隔离测试回执，请重新复验。")]
    if not isinstance(receipt, dict):
        return [missing]
    try:
        passed, detail, *extra = _grade(spec, result, receipt)
    except (KeyError, TypeError, ValueError):
        return [missing]
    status = "unknown" if passed is None else "passed" if passed else "failed"
    return [dict(key="regression", status=status, detail=detail, **(extra[0] if extra else {}))]
