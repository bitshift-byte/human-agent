"""Pure, deterministic checks over one immutable version of each input."""

from __future__ import annotations

from datetime import date
from hashlib import sha256
import re

from human_agent.contracts import OrganResult, SheetEvidence, VerificationContract

from .metrics import metric_checks
from .documents import document_checks
from .packs import VerifierPackRegistry, evaluate_contract
from .records import CITATION
from .regression import regression_checks
from .sheets import check_sheet


_DATE = re.compile(r"(?<!\d)(\d{4})([-/.年])(\d{1,2})([-/.月])(\d{1,2})(日?)(?!\d)")
_NUMBER = re.compile(
    r"(?<![\d.])[-+]?(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.\d+)?(?![\d.])"
    r"(?:[ \t]*(?:[%％]|(?:万亿|千万|百万|十万|亿|万|千|百)?(?:美元|人民币|欧元|元|人|件|个|吨|公斤|千克|公里|米|小时|天)|万亿|千万|百万|十万|亿|万|千|百))?"
)
_UNKNOWN = (None, "缺少可复核的证据，请确认。")


def _dates(text: str) -> list[str] | None:
    values = []
    for m in _DATE.finditer(text):
        if (m[2] == "年" and (m[4] != "月" or not m[6])) or (m[2] != "年" and m[2] != m[4]):
            return None
        try:
            date(int(m[1]), int(m[3]), int(m[5]))
        except ValueError:
            return None
        values.append(m[0])
    return values


def unique_date(spec: dict, sources: dict[str, str] | None) -> str | None:
    if not sources or len(sources) != 1:
        return None
    text = next(iter(sources.values()))
    values = _dates(text)
    if not values or len(values) != 1:
        return None
    if spec.get("iso_date") and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", values[0]):
        return None
    if re.search(r"\d{1,2}\s*月\s*\d{1,2}\s*日|(?:或|改为|、)\s*\d{1,2}\s*日", _DATE.sub("", text)):
        return None
    if re.search(r"待定|待确认|尚未确定|未确定|暂定|原定|已?取消|改期|延期|作废|或者?|另选|备选", text):
        return None
    if re.search(r"(?<!\d)\d{1,2}[-/.]\d{1,2}(?!\d)", _DATE.sub("", text)):
        return None
    if spec.get("event_date") and text.strip() != values[0]:
        prefix = text.partition(values[0])[0]
        if not re.search(r"(?:活动日期|活动时间|活动定于|活动将于|活动于|举办日期|举行日期)\s*(?:是|为|在|定于)?\s*[：:]?\s*$", prefix):
            return None
    return values[0]


def _numbers(text: str) -> list[str]:
    return [re.sub(r"[ \t,，]", "", token) for token in _NUMBER.findall(_DATE.sub("", CITATION.sub("", text)))]


def _document_checks(spec: dict, text: str, sources: dict[str, str] | None) -> dict:
    checks = {}
    if sections := spec.get("sections"):
        headings = set(re.findall(r"^#{1,6}[ \t]+(.+?)[ \t]*$", text, re.M))
        checks["section"] = (all(name in headings for name in sections), "按 Markdown 标题逐项核对指定章节。")
    if not sources:
        return checks
    claims = [(text, "\n".join(sources.values()))]
    if "citation" in spec["required"]:
        refs = {p: value.splitlines() for p, value in sources.items()}
        expected = {re.sub(r":[Ll]", ":", s) for s in spec["citations"]}
        for ref in expected:
            path, number = ref.rsplit(":", 1)
            if (path not in refs or len(number) > 6 or not 1 <= int(number) <= len(refs[path])
                    or not refs[path][int(number) - 1].strip()):
                # The approved location itself is missing. An agent cannot fix missing input.
                checks["citation"] = (None, "指定原文行缺失，请补充材料。")
                return checks
        claims = []
        cited = set()
        valid = True
        for line in text.splitlines():
            used = []
            for path, number in CITATION.findall(line):
                index = int(number) - 1
                cited.add(f"{path}:{number}")
                if path not in refs or index >= len(refs[path]) or not refs[path][index].strip():
                    valid = False
                else:
                    used.append(refs[path][index])
            if used or _numbers(line) or _DATE.search(line):
                claims.append((line, "\n".join(used)))
        checks["citation"] = (bool(cited) and valid and expected <= cited, "核对引用文件和原文行号。")
    if "number" in spec["required"] and not spec.get("metric"):
        numbers = [(_numbers(claim), _numbers(source)) for claim, source in claims if _numbers(claim)]
        if any("销售额" in source or "结存量" in source for source in sources.values()):
            # Old specifications have no frozen entity or period. A bag of numbers is
            # never sufficient evidence to accept or repair a labelled sales record.
            checks["number"] = (None, "请先确认要核对的对象、期间和指标。")
        elif any(_numbers(source) for _, source in claims):
            valid = bool(numbers) and all(set(actual) <= set(available) for actual, available in numbers)
            checks["number"] = (valid, "逐行核对所引原文中的数字、数量级及单位。")
    if "date" in spec["required"] and not spec["date_line"]:
        dated = [(claim, _dates(source)) for claim, source in claims if _DATE.search(claim) or _DATE.search(source)]
        if dated and all(dates and len(dates) == 1 for _, dates in dated):
            checks["date"] = (all(_dates(claim) == dates for claim, dates in dated), "日期与指定来源逐字比对。")
    return checks


def _code_checks(spec: dict, result: OrganResult | None) -> dict:
    checks = {}
    if spec.get("regression_required") and not spec.get("scope"):
        checks["scope"] = None, "请明确授权修复一个工作区文件，例如「只修改 number.py」。"
    if not result:
        return checks
    if result.approval_denied or result.spinal_violation or result.needs_input or result.baseline_approved is False:
        return checks
    if result.commit_sha and re.fullmatch(r"[0-9a-fA-F]{7,64}", result.commit_sha):
        checks["version"] = (True, f"变更版本 {result.commit_sha[:12]}。")
    if result.changed_files and spec["scope"]:
        checks["scope"] = (set(result.changed_files) == set(spec["scope"]), "逐项核对实际变更文件与批准范围。")
    code = result.verification_exit_code
    if (not result.success or result.exit_code != 0 or result.verification_passed is False
            or type(code) is int and code != 0):
        checks["tests"] = (False, "测试未通过。")
    elif result.verification_passed is True and type(code) is int and code == 0:
        checks["tests"] = (True, "验证回执显示测试通过，退出码为 0。")
    return checks


def evaluate(spec: dict, *, path: tuple[bool | None, str] = _UNKNOWN, text: str | None = None,
             sources: dict[str, str] | None = None, sheet: SheetEvidence | None = None,
             result: OrganResult | None = None, packs: VerifierPackRegistry | None = None) -> list[dict]:
    checks = {"path": path}
    regression = []
    if spec["kind"] == "code":
        checks.update(_code_checks(spec, result))
        regression = regression_checks(spec, result)
        if regression and checks.get("tests", _UNKNOWN)[0] and regression[0]["status"] != "passed":
            checks["tests"] = (False if regression[0]["status"] == "failed" else None, regression[0]["detail"])
    if sheet is not None:
        checks.update(check_sheet(spec, sheet, sources))
    if text is not None:
        lines = text.splitlines()
        if count := spec["line_count"]:
            checks["structure"] = (len(lines) == count, f"要求 {count} 行，实际 {len(lines)} 行。")
        if spec["title"]:
            checks["title"] = (bool(lines) and lines[0] == spec["title"], "第一行与指定标题逐字比对。")
        if spec["contains"]:
            checks["contains"] = (any(spec["contains"] in s for s in lines[:2]), "在首两行查找指定短语。")
        checks.update(_document_checks(spec, text, sources))
        if spec.get("profile"):
            checks.update(document_checks(spec, text, sources))
        if spec.get("metric"):
            checks.update(metric_checks(spec, text, sources))
        if position := spec["date_line"]:
            expected = unique_date(spec, sources)
            if expected:
                actual = lines[position - 1] if len(lines) >= position else ""
                label = actual if _DATE.fullmatch(actual) else "非指定日期格式"
                checks["date"] = (actual == expected, f"第 {position} 行为{label}，原文为 {expected}。")
            else:
                checks["date"] = (None, "请确认原文是否可用、版本是否一致，以及唯一的活动日期。")
    output = []
    for key in spec["required"]:
        if key == "regression":
            continue
        passed, detail, *metadata = checks.get(key, _UNKNOWN)
        status = "unknown" if passed is None else "passed" if passed else "failed"
        output.append(dict(key=key, status=status, detail=detail, **(metadata[0] if metadata else {})))
    extra: list[dict] = []
    if spec.get("contract"):
        contract_data = spec["contract"]
        contract = (
            contract_data
            if isinstance(contract_data, VerificationContract)
            else VerificationContract.from_dict(contract_data)
        )
        extra.extend(evaluate_contract(contract, text=text, sources=sources, result=result))
    if packs is not None:
        extra.extend(packs.evaluate_packs(spec, text=text, sources=sources, result=result))
    return output + regression + extra


def _patches(spec: dict, text: str, checks: list[dict]) -> list[dict]:
    """All replacements must be uniquely located on the same business record."""
    if (not spec.get("repairable") or len(spec.get("sources", [])) != 1
            or [c["key"] for c in checks] != spec["required"]):
        return []
    errors = [c for c in checks if c["status"] != "passed"]
    if not 1 <= len(errors) <= 3 or len(errors) != len({c["key"] for c in errors}):
        return []
    if len(errors) > 1 and not spec["artifact"].lower().endswith((".md", ".csv")):
        return []
    body = text.removeprefix("\ufeff")
    context = sha256(body.encode()).hexdigest()
    patches = []
    for error in errors:
        patch = error.get("repair")
        if (error["status"] != "failed" or not patch or error["key"] not in {"number", "mom", "yoy"}
                or patch["field"] != error["key"] or patch["context"] != context
                or not patch["entity"] or not patch["period"] or not patch["source"]
                or not 0 <= patch["start"] < patch["end"] <= len(body)
                or body[patch["start"]:patch["end"]] != patch["old"]):
            return []
        patches.append(patch)
    if len({(p["entity"], p["period"], p["source"]) for p in patches}) != 1:
        return []
    patches.sort(key=lambda p: p["start"])
    if any(a["end"] > b["start"] for a, b in zip(patches, patches[1:])):
        return []
    return patches


def _replace(text: str, patches: list[dict]) -> str:
    # Offsets refer to decoded content, excluding the optional UTF-8 signature.
    offset = int(text.startswith("\ufeff"))
    for patch in reversed(patches):
        text = text[:offset + patch["start"]] + patch["value"] + text[offset + patch["end"]:]
    return text


def repair_preview(spec: dict, text: str, checks: list[dict], candidate: str) -> list[dict]:
    """Check prepared (possibly asynchronously reviewed) bytes against the original scope."""
    patches = _patches(spec, text, checks)
    return patches if patches and _replace(text, patches).encode() == candidate.encode() else []


def repair_field(spec: dict, text: str, checks: list[dict]) -> str | None:
    """Classify eligibility before attempting a repair so failures remain measurable."""
    keys = set(spec["required"])
    if spec.get("metric") and spec.get("repairable"):
        if spec.get("enhanced"):
            return "+".join(p["field"] for p in _patches(spec, text, checks)) or None
        if [c["key"] for c in checks] != spec["required"]:
            return None
        errors = [c for c in checks if c["status"] != "passed"]
        if len(errors) != 1 or errors[0]["status"] != "failed" or not errors[0].get("repair"):
            return None
        patch = errors[0]["repair"]
        body = text.removeprefix("\ufeff")
        if (errors[0]["key"] in {"number", "mom", "yoy"}
                and patch["context"] == sha256(body.encode()).hexdigest()
                and body[patch["start"]:patch["end"]] == patch["old"]):
            return errors[0]["key"]
        return None
    if (spec["kind"] != "card" or len(text) > 512 or len(checks) != len(keys)
            or any(c["status"] == "unknown" for c in checks)):
        return None
    failed = [c["key"] for c in checks if c["status"] == "failed"]
    if len(failed) != 1 or failed[0] not in {"title", "date"}:
        return None
    if not (keys == {"path", "structure", "title", "date"} and spec["line_count"] == spec["date_line"] == 2
            or keys == {"path", "structure", "date"} and spec["line_count"] == spec["date_line"] == 1):
        return None
    lines = text.splitlines(keepends=True)
    if len(lines) != spec["line_count"]:
        return None
    if failed[0] == "date" and not _DATE.fullmatch(lines[spec["date_line"] - 1].rstrip("\r\n")):
        return None
    return failed[0]


def suggest_repair(spec: dict, text: str, sources: dict[str, str] | None, checks: list[dict]) -> str | None:
    """Independently derive replacements again. Preserve line endings and all other bytes."""
    field = repair_field(spec, text, checks)
    if not field:
        return None
    if spec.get("metric"):
        body = text.removeprefix("\ufeff")
        if spec.get("enhanced"):
            patches = _patches(spec, text, checks)
            current = metric_checks(spec, body, sources)
            for patch in patches:
                item = current.get(patch["field"])
                if not item or len(item) != 3 or item[2].get("repair") != patch:
                    return None
            return _replace(text, patches)
        current = metric_checks(spec, body, sources).get(field)
        failed = next(c for c in checks if c["key"] == field)
        if not current or len(current) != 3 or current[2].get("repair") != failed["repair"]:
            return None
        patch = current[2]["repair"]
        prefix = text[:len(text)-len(body)]
        return prefix + body[:patch["start"]] + patch["value"] + body[patch["end"]:]
    lines = text.splitlines(keepends=True)
    idx = 0 if field == "title" else spec["date_line"] - 1
    expected = spec["title"] if field == "title" else unique_date(spec, sources)
    if not expected or any(c in text for c in "\x00\v\f\x1c\x1d\x1e\x85\u2028\u2029"):
        return None
    old = lines[idx].rstrip("\r\n")
    lines[idx] = expected + lines[idx][len(old):]
    return "".join(lines)
