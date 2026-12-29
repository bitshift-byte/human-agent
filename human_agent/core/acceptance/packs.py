"""Verification-as-Code deterministic engine, domain verifier pack registry, and non-regression patching."""

from __future__ import annotations

import ast
import csv
import fnmatch
import io
import json
import math
from collections.abc import Sequence
from typing import Any

from human_agent.contracts import (
    AssertionRule,
    OrganResult,
    TargetedReplacement,
    VerificationContract,
)
from human_agent.ports import DomainVerifierPack


def _match_text_spec(spec: str, text: str) -> bool:
    """Match a literal substring or line-oriented glob pattern without regex."""
    if not spec:
        return False
    if "*" in spec or "?" in spec:
        return any(fnmatch.fnmatchcase(line, spec) for line in text.splitlines()) or fnmatch.fnmatchcase(text, spec)
    return spec in text


def _extract_labeled_numbers(label: str, text: str) -> list[str]:
    """Find numbers immediately following `label` (optional colon/space separator)."""
    found: list[str] = []
    start = 0
    while True:
        idx = text.find(label, start)
        if idx == -1:
            break
        pos = idx + len(label)
        while pos < len(text) and text[pos] in " \t:：=¥￥$":
            pos += 1
        num_start = pos
        if pos < len(text) and text[pos] in "+-":
            pos += 1
        has_digit = False
        while pos < len(text) and (text[pos].isdigit() or text[pos] in ",."):
            if text[pos].isdigit():
                has_digit = True
            pos += 1
        if has_digit:
            found.append(text[num_start:pos].rstrip(".,"))
        start = idx + len(label)
    return found


def _eval_rule(
    rule: AssertionRule,
    *,
    text: str | None,
    sources: dict[str, str] | None,
    result: OrganResult | None,
) -> tuple[bool | None, str]:
    kind = rule.kind
    if kind == "command_exit_zero":
        if result is None:
            return None, "缺少命令执行回执。"
        if result.verification_passed is False or result.exit_code != 0 or not result.success:
            return False, f"命令退出码或核验状态未通过（exit_code={result.exit_code}）。"
        return True, "命令退出码为 0 且核验未失败。"

    if text is None:
        return None, "缺少可核对的产物文本。"

    if kind == "file_nonempty":
        ok = bool(text.strip())
        return ok, "产物非空。" if ok else "产物为空。"

    if kind == "line_count":
        count = len(text.splitlines())
        expected = rule.expected
        if isinstance(expected, int) and not isinstance(expected, bool):
            return count == expected, f"要求 {expected} 行，实际 {count} 行。"
        if isinstance(expected, dict):
            min_lines = expected.get("min")
            max_lines = expected.get("max")
            ok = True
            if isinstance(min_lines, int) and count < min_lines:
                ok = False
            if isinstance(max_lines, int) and count > max_lines:
                ok = False
            return ok, f"行数范围检查（实际 {count} 行，期望 {expected}）。"
        return None, "line_count 规则缺少有效 expected。"

    if kind in ("text_contains", "regex_match"):
        spec = rule.pattern or (str(rule.expected) if rule.expected is not None else "")
        if not spec:
            return None, f"{kind} 规则缺少匹配目标。"
        hit = _match_text_spec(spec, text)
        return hit, "已命中要求内容。" if hit else f"未命中要求内容：{spec}"

    if kind in ("text_forbid", "regex_forbid"):
        spec = rule.pattern or (str(rule.expected) if rule.expected is not None else "")
        if not spec:
            return None, f"{kind} 规则缺少禁用目标。"
        hit = _match_text_spec(spec, text)
        return not hit, "未发现禁用内容。" if not hit else f"命中了禁用内容：{spec}"

    if kind == "json_keys":
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            return False, f"不是合法 JSON：{exc.msg}"
        if not isinstance(payload, dict):
            return False, "JSON 根节点必须是对象。"
        expected_keys = rule.expected if isinstance(rule.expected, (list, tuple)) else []
        if not expected_keys:
            return True, "JSON 格式合法。"
        missing = [k for k in expected_keys if k not in payload]
        if missing:
            return False, f"JSON 缺少必填键：{', '.join(map(str, missing))}"
        return True, f"JSON 包含全部 {len(expected_keys)} 个必填键。"

    if kind == "csv_schema":
        try:
            reader = csv.reader(io.StringIO(text))
            rows = list(reader)
        except csv.Error as exc:
            return False, f"不是合法 CSV：{exc}"
        if not rows:
            return False, "CSV 为空，缺少表头。"
        header = [h.strip() for h in rows[0]]
        data_rows = rows[1:]
        spec = rule.expected if isinstance(rule.expected, dict) else {}
        required_cols = [str(c).strip() for c in (spec.get("columns") or ())]
        missing_cols = [c for c in required_cols if c not in header]
        if missing_cols:
            return False, f"CSV 缺少表头列：{', '.join(missing_cols)}"
        if isinstance(spec.get("exact_rows"), int) and len(data_rows) != spec["exact_rows"]:
            return False, f"CSV 数据行数不符：要求 {spec['exact_rows']}，实际 {len(data_rows)}。"
        if isinstance(spec.get("min_rows"), int) and len(data_rows) < spec["min_rows"]:
            return False, f"CSV 数据行数不足：要求至少 {spec['min_rows']}，实际 {len(data_rows)}。"
        return True, f"CSV 结构符合要求（{len(header)} 列，{len(data_rows)} 行数据）。"

    if kind == "python_ast_symbols":
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError) as exc:
            return False, f"Python 语法解析失败：{exc}"
        defined = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        }
        expected_syms = [str(s) for s in (rule.expected or ())]
        missing_syms = [s for s in expected_syms if s not in defined]
        if missing_syms:
            return False, f"AST 缺少指定符号：{', '.join(missing_syms)}"
        return True, f"Python AST 合法并包含全部 {len(expected_syms)} 个符号。"

    if kind == "numeric_tolerance":
        if not rule.pattern or rule.expected is None:
            return None, "numeric_tolerance 规则缺少定位标签或 expected。"
        matches = _extract_labeled_numbers(rule.pattern, text)
        if len(matches) != 1:
            return None, f"数值定位不唯一（命中 {len(matches)} 处）。"
        raw = matches[0]
        try:
            actual = float(str(raw).replace(",", "").strip())
            expected_val = float(rule.expected)
        except (TypeError, ValueError):
            return False, f"无法解析数值：{raw!r}"
        if not (math.isfinite(actual) and math.isfinite(expected_val)):
            return False, "数值非有限数。"
        tol = 1e-6 if rule.tolerance is None else abs(float(rule.tolerance))
        ok = abs(actual - expected_val) <= tol
        return ok, f"实测 {actual}，期望 {expected_val}（容差 {tol}）。"

    if kind == "source_contains":
        if not sources or rule.target not in sources:
            return None, f"缺少授权来源：{rule.target or '未指定'}"
        needle = str(rule.expected or rule.pattern or "")
        if not needle:
            return None, "source_contains 缺少 expected。"
        ok = needle in text and needle in sources[rule.target]
        return ok, "产物与授权来源均包含指定内容。" if ok else f"产物或来源 {rule.target} 缺少：{needle}"

    return None, f"未知断言类型：{kind}"


def evaluate_contract(
    contract: VerificationContract,
    *,
    text: str | None = None,
    sources: dict[str, str] | None = None,
    result: OrganResult | None = None,
) -> list[dict[str, Any]]:
    """Execute every rule in a VerificationContract deterministically with zero eval/exec."""
    output: list[dict[str, Any]] = []
    for rule in contract.rules:
        passed, detail = _eval_rule(rule, text=text, sources=sources, result=result)
        status = "unknown" if passed is None else "passed" if passed else "failed"
        output.append(
            {
                "key": rule.key,
                "status": status,
                "detail": detail,
                "contract_id": contract.contract_id,
                "required": rule.required,
            }
        )
    return output


class VerifierPackRegistry:
    """Thread-safe-by-convention registry for pluggable DomainVerifierPack adapters."""

    def __init__(self) -> None:
        self._packs: dict[str, DomainVerifierPack] = {}

    def register(self, pack: DomainVerifierPack) -> None:
        if not getattr(pack, "pack_id", "").strip():
            raise ValueError("DomainVerifierPack 必须提供非空 pack_id。")
        self._packs[pack.pack_id] = pack

    def unregister(self, pack_id: str) -> None:
        self._packs.pop(pack_id, None)

    def pack_ids(self) -> tuple[str, ...]:
        return tuple(self._packs)

    def evaluate_packs(
        self,
        spec: dict[str, Any],
        *,
        text: str | None = None,
        sources: dict[str, str] | None = None,
        result: OrganResult | None = None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for pack in self._packs.values():
            if not pack.supports(spec):
                continue
            verdicts = pack.evaluate(spec, text=text, sources=sources, result=result)
            for key, (passed, detail) in verdicts.items():
                status = "unknown" if passed is None else "passed" if passed else "failed"
                rows.append({"key": key, "status": status, "detail": detail, "pack_id": pack.pack_id})
        return rows


def apply_targeted_patch(
    original_text: str,
    replacements: Sequence[TargetedReplacement],
) -> str | None:
    """Apply exact single-occurrence replacements. Reject if any target is missing or ambiguous."""
    if not replacements:
        return None
    spans: list[tuple[int, int, str]] = []
    for rep in replacements:
        if not rep.old:
            return None
        needle = f"{rep.anchor_before}{rep.old}{rep.anchor_after}"
        if original_text.count(needle) != 1:
            return None
        start = original_text.index(needle) + len(rep.anchor_before)
        end = start + len(rep.old)
        spans.append((start, end, rep.new))

    spans.sort(key=lambda item: item[0])
    for (s1, e1, _), (s2, _, _) in zip(spans, spans[1:]):
        if e1 > s2:
            return None

    updated = original_text
    for start, end, new_val in reversed(spans):
        updated = updated[:start] + new_val + updated[end:]
    return updated


def verify_non_regression_patch(
    contract: VerificationContract,
    original_text: str,
    candidate_text: str,
    *,
    sources: dict[str, str] | None = None,
    result: OrganResult | None = None,
) -> tuple[bool, list[dict[str, Any]], list[str]]:
    """Reject any revision that regresses a previously passing assertion (prevents A6-style drops)."""
    before = {
        row["key"]: row["status"]
        for row in evaluate_contract(contract, text=original_text, sources=sources, result=result)
    }
    after_rows = evaluate_contract(contract, text=candidate_text, sources=sources, result=result)
    regressed = [
        row["key"]
        for row in after_rows
        if before.get(row["key"]) == "passed" and row["status"] != "passed"
    ]
    all_passed = all(row["status"] == "passed" for row in after_rows)
    return (not regressed and all_passed), after_rows, regressed
