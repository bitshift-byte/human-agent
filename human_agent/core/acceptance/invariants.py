"""Layer 1: universal, zero-keyword-guessing physical and execution invariants."""

from __future__ import annotations

import ast
import csv
import io
import json
from collections.abc import Callable, Mapping
from hashlib import sha256

from human_agent.contracts import CriterionVerdict, OrganResult, OrganTicket

from .bundle import empty_test_run, test_evidence
from .regression import regression_checks

_HEX_LOWER = frozenset("0123456789abcdef")
_HEX_ANY = frozenset("0123456789abcdefABCDEF")


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(ch in _HEX_LOWER for ch in value)


def _is_commit_sha(value: object) -> bool:
    return isinstance(value, str) and 7 <= len(value) <= 64 and all(ch in _HEX_ANY for ch in value)


def _syntax_check(path: str, data: bytes) -> CriterionVerdict | None:
    """Zero-assumption extension syntax verification for common structured formats."""
    lower = path.lower()
    if not lower.endswith((".json", ".csv", ".py")):
        return None
    if b"\0" in data:
        return CriterionVerdict(f"syntax:{path}", "facts", "failed", "hard", f"产物 {path} 包含二进制空字节，无法按文本解析。")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError as exc:
        return CriterionVerdict(
            f"syntax:{path}", "facts", "failed", "hard",
            f"产物 {path} 不是有效 UTF-8 文本。", evidence=str(exc), fix_hint="以 UTF-8 编码重新写入。",
        )
    if lower.endswith(".json"):
        try:
            json.loads(text)
        except json.JSONDecodeError as exc:
            return CriterionVerdict(
                f"syntax:{path}", "facts", "failed", "hard",
                f"JSON 语法无效（{path}）。",
                evidence=f"line {exc.lineno}, col {exc.colno}: {exc.msg}",
                fix_hint="修复 JSON 语法错误并确保整体为单个合法 JSON 文档。",
            )
        return CriterionVerdict(f"syntax:{path}", "facts", "passed", "hard", f"JSON 语法合法（{path}）。")
    if lower.endswith(".csv"):
        try:
            rows = list(csv.reader(io.StringIO(text)))
        except csv.Error as exc:
            return CriterionVerdict(
                f"syntax:{path}", "facts", "failed", "hard",
                f"CSV 语法无效（{path}）。", evidence=str(exc), fix_hint="修复 CSV 引号与分隔符。",
            )
        if not rows or not any(any(cell.strip() for cell in row) for row in rows):
            return CriterionVerdict(
                f"syntax:{path}", "facts", "failed", "hard",
                f"CSV 内容为空（{path}）。", evidence="0 行有效数据", fix_hint="写入表头及有效数据行。",
            )
        return CriterionVerdict(f"syntax:{path}", "facts", "passed", "hard", f"CSV 可解析（{path}，共 {len(rows)} 行）。")
    if lower.endswith(".py"):
        try:
            ast.parse(text, filename=path)
        except SyntaxError as exc:
            return CriterionVerdict(
                f"syntax:{path}", "facts", "failed", "hard",
                f"Python 语法无效（{path}）。",
                evidence=f"line {exc.lineno}: {exc.msg}",
                fix_hint="修复 Python 语法错误后再交付。",
            )
        return CriterionVerdict(f"syntax:{path}", "facts", "passed", "hard", f"Python 语法合法（{path}）。")
    return None


def _readback_digests(result: OrganResult) -> dict[str, str]:
    callbacks = result.document_readbacks or ((result.file_readback,) if result.file_readback else ())
    verified: dict[str, str] = {}
    for cb in callbacks:
        try:
            item = cb()
        except Exception:
            continue
        if item and item.path and _is_sha256(item.digest or ""):
            verified[item.path] = item.digest
    return verified


def _evaluate_file_invariants(
    ticket: OrganTicket,
    result: OrganResult,
    *,
    read_bytes: Callable[[str], bytes | None],
    source_digests: Mapping[str, str] | None,
) -> tuple[list[CriterionVerdict], list[dict[str, str]]]:
    verdicts: list[CriterionVerdict] = []
    manifest: list[dict[str, str]] = []

    if source_digests:
        for src_path, expected_digest in source_digests.items():
            if not expected_digest:
                continue
            src_data = read_bytes(src_path)
            if src_data is None or sha256(src_data).hexdigest() != expected_digest:
                verdicts.append(CriterionVerdict(
                    f"source:{src_path}", "facts", "failed", "hard",
                    f"输入材料 {src_path} 缺失或执行期间发生变化。",
                    evidence="SHA-256 不一致或无法读取",
                    fix_hint="恢复原输入材料后重新核对执行。",
                ))

    paths = list(dict.fromkeys(p for p in (result.artifact_paths or ()) if p))
    if not paths:
        verdicts.append(CriterionVerdict(
            "artifact_exists", "facts", "failed", "hard",
            "未收到任何交付文件路径。",
            evidence="artifact_paths 为空",
            fix_hint="确认已将交付物真实写入目标路径。",
        ))
        return verdicts, manifest

    readbacks = _readback_digests(result)
    for path in paths:
        data = read_bytes(path)
        if data is None:
            verdicts.append(CriterionVerdict(
                f"artifact:{path}", "facts", "failed", "hard",
                f"交付文件 {path} 不存在或无法读取。",
                evidence="磁盘回读为空",
                fix_hint=f"确保 {path} 已写入磁盘且位于工作区或产物目录内。",
            ))
            continue
        if len(data) == 0:
            verdicts.append(CriterionVerdict(
                f"artifact:{path}", "facts", "failed", "hard",
                f"交付文件 {path} 为空文件。",
                evidence="size=0 bytes",
                fix_hint=f"向 {path} 写入完整交付内容。",
            ))
            continue
        actual_digest = sha256(data).hexdigest()
        rb_digest = readbacks.get(path)
        if rb_digest is not None and rb_digest != actual_digest:
            verdicts.append(CriterionVerdict(
                f"artifact:{path}", "facts", "failed", "hard",
                f"交付文件 {path} 的磁盘内容与写入回执不一致。",
                evidence=f"receipt={rb_digest[:12]} vs disk={actual_digest[:12]}",
                fix_hint="重新写入并确认文件未被并发修改。",
            ))
            continue
        manifest.append({"path": path, "digest": actual_digest})
        verdicts.append(CriterionVerdict(
            f"artifact:{path}", "facts", "passed", "hard",
            f"已落盘且哈希一致（{path}，{len(data)} 字节）。",
            evidence=f"sha256={actual_digest[:12]}",
        ))
        syntax = _syntax_check(path, data)
        if syntax is not None:
            verdicts.append(syntax)

    return verdicts, manifest


def _evaluate_code_invariants(ticket: OrganTicket, result: OrganResult) -> list[CriterionVerdict]:
    verdicts: list[CriterionVerdict] = []
    if result.commit_sha and _is_commit_sha(result.commit_sha):
        verdicts.append(CriterionVerdict(
            "version", "facts", "passed", "hard",
            f"已记录变更提交 {result.commit_sha[:12]}。",
            evidence=result.commit_sha[:12],
        ))
    elif not result.changed_files:
        verdicts.append(CriterionVerdict(
            "version", "facts", "failed", "hard",
            "未检测到代码提交或文件变更。",
            evidence="commit_sha 与 changed_files 均为空",
        ))

    if ticket.scope_paths and result.changed_files:
        allowed = [p.strip().lstrip("/") for p in ticket.scope_paths if p.strip()]
        out_of_scope = [
            f for f in result.changed_files
            if not any(f == a or (a.endswith("/") and f.startswith(a)) or f.startswith(a.rstrip("/") + "/") for a in allowed)
        ]
        if out_of_scope:
            verdicts.append(CriterionVerdict(
                "scope", "facts", "failed", "hard",
                f"改动超出允许范围：{', '.join(out_of_scope[:6])}",
                evidence=f"allowed={allowed}",
                fix_hint="仅修改工单授权范围内的文件。",
            ))
        else:
            verdicts.append(CriterionVerdict(
                "scope", "facts", "passed", "hard",
                f"全部 {len(result.changed_files)} 个变更文件均在允许范围内。",
            ))

    code = result.verification_exit_code
    if (
        not result.success
        or result.exit_code != 0
        or result.verification_passed is False
        or (type(code) is int and code != 0)
    ):
        verdicts.append(CriterionVerdict(
            "tests", "facts", "failed", "hard",
            "测试或验证命令未通过。",
            evidence=f"exit_code={result.exit_code}, verification_exit_code={code}",
        ))
    elif result.verification_passed is True and type(code) is int and code == 0:
        if empty_test_run(result.verification_message or ""):
            verdicts.append(CriterionVerdict(
                "tests", "facts", "failed", "hard",
                "测试命令未实际执行任何测试用例（空跑）。",
                evidence=(result.verification_message or "")[:200],
            ))
        else:
            has_ev = not ticket.verify_command or test_evidence(ticket.verify_command, result.verification_message or "")
            verdicts.append(CriterionVerdict(
                "tests", "facts", "passed" if has_ev else "unknown", "hard",
                "隔离验证测试通过，退出码为 0。" if has_ev else "退出码为 0，但缺少可确认的测试执行摘要。",
            ))
    else:
        verdicts.append(CriterionVerdict(
            "tests", "facts", "unknown", "soft",
            "未提供隔离测试运行回执。",
        ))

    if ticket.requirements.get("regression_required"):
        for item in regression_checks(ticket.requirements, result):
            verdicts.append(CriterionVerdict(
                item["key"], "facts", item["status"], "hard", item["detail"],
            ))
    return verdicts


def evaluate_invariants(
    ticket: OrganTicket,
    result: OrganResult,
    *,
    read_bytes: Callable[[str], bytes | None],
    source_digests: Mapping[str, str] | None = None,
) -> tuple[list[CriterionVerdict], list[dict[str, str]]]:
    """Run universal, business-agnostic objective checks (Layer 1)."""
    if ticket.expected_result == "file":
        return _evaluate_file_invariants(ticket, result, read_bytes=read_bytes, source_digests=source_digests)
    if ticket.expected_result == "code_change":
        return _evaluate_code_invariants(ticket, result), []
    if ticket.expected_result in {"tests", "command"}:
        ok = result.success and result.exit_code == 0 and result.verification_passed is not False
        return [CriterionVerdict(
            "execution", "facts", "passed" if ok else "failed", "hard",
            "命令执行成功，退出码为 0。" if ok else f"命令执行未通过（退出码 {result.exit_code}）。",
            evidence=f"exit_code={result.exit_code}",
        )], []
    ok = result.success
    return [CriterionVerdict(
        "execution", "facts", "passed" if ok else "failed", "hard",
        "只读检查已完成。" if ok else (result.one_line_summary[:200] or "检查未完成。"),
    )], []
