"""Compile bounded, explicit rules before dispatch. Never infer a value from the output."""

import re

from .metrics import configure_metrics
from .documents import configure_document, document_type

# Preserve the complete path token. In particular, never salvage the basename of
# an absolute path, URL, shell fragment or traversal as a workspace source.
_PATH = r"[\w.-]+(?:/[\w.-]+)*\.(?:txt|md|csv|json|log)"
_SOURCE_PATH = _PATH[:-1] + "|py|ts|js|go|java|rs)"
_CUE = r"从|读取|参考|参照|查看|提取|对照|核对|依据|根据|输入|来源|原文|引用|材料|记录|基于|来自|使用|按|以|用"
_REFERENCE = re.compile(
    rf"(?:^|[\s，,、；;。‘“「《`\"'(（：:])(?P<path>{_PATH})(?![a-zA-Z0-9_./-])", re.I,
)
_CODE_REFERENCE = re.compile(_REFERENCE.pattern.replace(_PATH, _SOURCE_PATH), re.I)
_PREFIX = re.compile(rf"(?:{_CUE}|\b(?:from|read|source)\b)(?:文件)?[\s：:‘“「《`\"'(（]*$", re.I)
_COMPACT = re.compile(rf"^(?:请)?(?:{_CUE})(?=[A-Za-z0-9_])")
_NEGATED = re.compile(r"不要|不用|无需|禁止|不得|忽略|排除|别读|不读|不能|不许|不准|不可|严禁|勿读|不看|do not|never|exclude|ignore|without|don.t read", re.I)
_TITLE = re.compile(
    r"(?:第一行|第1行|首行|标题)[ \t]*(?:必须|务必)?(?:固定)?(?:只|仅)?"
    r"(写成|写为|写入|写|是|为|使用|用|[：:])?[ \t]*"
    r"(?:[「“《`\"]([^」”》`\"\n]{1,120})[」”》`\"]|([^\s，。；、！？,;!?「」“”《》`\"]{1,80}))"
)
_DATE_ONLY = re.compile(r"(?:只|仅)(?:需要|保留|输出|给出?|写|要|含|有|显示)?(?:一行)?(?:活动)?日期|(?:活动)?日期一行")
_COUNT = re.compile(r"(?<![第首\d])([一二两三四五六七八九十]|\d{1,4})行(?!数)")
_NUMERALS = dict(zip("一二三四五六七八九十", range(1, 11))) | {"两": 2}
_DEFECT = re.compile(
    r"修复|修正|修补|修好|纠正|纠错|改正|改错|缺陷|故障|错误|异常|不正确|回归|复现|"
    r"(?<![a-z])(?:bug(?:fix)?|fix(?:es|ed)?|regression|defect|incorrect|wrong|error)(?![a-z])", re.I,
)
_FIX = r"修复|修正|修补|修好|纠正|纠错|改正|改错|\bfix\b"
_FILE_STEM = r"(?<![a-zA-Z0-9_./-])[a-zA-Z0-9_./-]+\."
_CODE_FILE = _FILE_STEM + r"(?:py|ts|tsx|js|jsx|go|java|rs|cpp|c|cs|kt|swift)(?![a-zA-Z0-9_./-])"
_AMBIGUOUS_SCOPE = re.compile(r"示例|举例|例如|假设|如果|仅分析|只读|请勿|[?？]|(?:相关|其他|其它|任意)文件|\bor\b", re.I)
_DIRECT_TARGET = re.compile(
    rf"(?:^|[，,。；;\n])\s*(?:请(?:帮我)?|帮我|please\s+)?(?:只|仅)?(?:允许)?(?:修改|{_FIX})"
    rf"\s*(?:文件\s*)?[`「“\"']?({_CODE_FILE})(?=$|[\s，,。；;、`」”\"'一-龥])", re.I,
)


def _repair_scope(instruction: str) -> list[str]:
    """Only a direct target in the request can authorize the regression candidate."""
    if _NEGATED.search(instruction) or _AMBIGUOUS_SCOPE.search(instruction):
        return []
    candidates = set(re.findall(_FILE_STEM + r"[a-zA-Z][a-zA-Z0-9]*", instruction))
    targets = set(_DIRECT_TARGET.findall(instruction))
    if len(targets) != 1 or targets != candidates:
        return []
    path = targets.pop()
    return [] if any(not part or part.startswith(".") for part in path.split("/")) else [path]


def authorized_sources(text: str, artifact: str, *, code: bool = False) -> list[str]:
    paths = []
    excluded = set()
    for clause in re.split(r"[，,；;。\n]", text):
        if _NEGATED.search(clause):
            excluded.update(re.findall(r"[a-zA-Z0-9_./-]+\.(?:txt|md|csv|json|log|py|ts|js|go|java|rs)", clause, re.I))
            excluded.update(m["path"] for m in (_CODE_REFERENCE if code else _REFERENCE).finditer(clause))
            continue
        if "://" in clause or "../" in clause or "\\" in clause:
            continue
        previous = None
        for match in (_CODE_REFERENCE if code else _REFERENCE).finditer(clause):
            name = match["path"]
            before = clause[:match.start("path")]
            after = clause[match.end("path"):].lstrip(" 」”》`\"'")
            if re.search(r"示例|举例|标题|例如", before):
                continue
            if not _PREFIX.search(before):
                compact = _COMPACT.sub("", name) if not before.strip() else name
                joiner = clause[previous:match.start("path")].strip() if previous is not None else ""
                continuation = joiner in {"和", "与", "、", "以及"}
                if name == compact and not continuation and not after.startswith(("为准", "中的", "中提取", "原文")):
                    continue
                name = compact
            if (name != artifact and not any(p.startswith(".") for p in name.split("/"))
                    and name not in paths):
                paths.append(name)
                previous = match.end("path")
    return [p for p in paths if p not in excluded]


def _named(text: str, label: str) -> list[str]:
    return list(dict.fromkeys(re.findall(
        rf"(?:{label})\s*(?:为|是|[：:])?\s*[「“《`\"]([^」”》`\"\n]{{1,80}})[」”》`\"]", text,
    )))


def _sheet_rules(spec: dict, text: str) -> None:
    required = spec["required"]
    for label, key in (("工作表|sheet", "sheet"), ("主键", "primary_key")):
        names = _named(text, label)
        if names or re.search(label, text, re.I):
            spec[key] = names[0] if len(names) == 1 else ""
            required.append(key)
    rows = re.findall(r"(?:数据)?行数\s*(?:为|是|[：:=])?\s*(\d{1,6})|(?<!\d)(\d{1,6})\s*行数据", text)
    if rows or "行数" in text:
        values = {int(a or b) for a, b in rows}
        spec["rows"] = next(iter(values)) if len(values) == 1 else None
        required.append("rows")
    formulas = re.findall(r"\b([A-Z]{1,3}[1-9]\d{0,5})\s*(?:的?公式(?:为|是)?)?\s*=\s*([^\s，。；;」”`]+)", text, re.I)
    if formulas or "公式" in text:
        spec["formulas"] = [[cell.upper(), expr.upper()] for cell, expr in formulas]
        required.append("formula")
    if re.search(r"合计|汇总值|总和", text):
        values = set(re.findall(r"(?:合计|汇总值|总和)\s*(?:为|是|[：:=])?\s*(-?\d+(?:\.\d+)?)", text))
        spec["total"] = next(iter(values)) if len(values) == 1 else ""
        required.append("total")


def compile_requirements(instruction: str, artifact: str, contains: str, acceptance: str, *,
                         enhanced: bool = False) -> dict:
    text = instruction + "\n" + acceptance
    profile = document_type(text) if enhanced and artifact.lower().endswith((".md", ".txt")) else ""
    direct_fix = enhanced and not artifact and _DEFECT.search(instruction) and re.search(
        rf"{_FIX}|{_CODE_FILE}", instruction, re.I,
    )
    required = ["path"] if artifact else []
    spec = dict(version=1, artifact=artifact, contains=contains, title="", line_count=0, date_line=0,
                sources=[], required=required, kind="file" if artifact else "review")
    if enhanced:
        spec["enhanced"] = True
    if artifact.lower().endswith((".xlsx", ".csv")):
        spec["kind"] = "spreadsheet"
        _sheet_rules(spec, text)
        if enhanced and artifact.lower().endswith(".xlsx"):
            spec["sources"] = [dict(path=p, digest="") for p in authorized_sources(text, artifact)]
            if not set(required) - {"path"}:
                required.append("review")
            required.append("workbook")
            if spec["sources"]:
                required.append("cells")
    elif direct_fix or not profile and re.search(r"运行测试|跑测试|单元测试|单测|测试通过|pytest|unittest|只修改|仅修改", text, re.I):
        spec["kind"] = "code"
        scope = re.findall(r"(?:只|仅)(?:允许)?修改\s*[`「“\"]?([a-zA-Z0-9_./-]+\.[a-zA-Z0-9]+)", text)
        regression = enhanced and bool(_DEFECT.search(text))
        spec["scope"] = _repair_scope(instruction) if regression else list(dict.fromkeys(scope))
        required.extend(["version", "tests"])
        if regression or scope or re.search(r"改动范围|修改范围|只修改|仅修改", text):
            required.append("scope")
        if regression:
            spec["regression_required"] = True
            required.append("regression")
    elif artifact:
        positions = re.findall(r"(第[二2]行|第[一1]行|首行)[^，。；,;\n行]{0,28}?日期", text)
        if positions:
            requested = {2 if p in {"第二行", "第2行"} else 1 for p in positions}
            if len(requested) == 1:
                spec["date_line"] = requested.pop()
            else:
                required.append("review")
        elif _DATE_ONLY.search(text):
            spec["date_line"] = 1
        counts = {_NUMERALS[c] if c in _NUMERALS else int(c) for c in _COUNT.findall(text)}
        if spec["date_line"] == 1 and _DATE_ONLY.search(text):
            counts.add(1)
        if counts:
            spec["line_count"] = next(iter(counts)) if len(counts) == 1 else 0
            required.append("structure")
        titles = {quoted or bare for verb, quoted, bare in _TITLE.findall(text)
                  if quoted or ((verb or bare == contains) and not re.search(
                      r"日期|指定标题|上次|之前|偏好|原文|包含|一致|相符|符合要求", bare))}
        if titles or (spec["date_line"] == 2 and re.search(r"首行|第一行|第1行|标题", text)):
            spec["title"] = next(iter(titles)) if len(titles) == 1 else ""
            required.append("title")
        sections = _named(text, "章节|小节")
        if sections or "章节" in text:
            spec["sections"] = sections
            required.append("section")
        if "引用" in text or "引文" in text:
            pattern = _SOURCE_PATH if profile == "technical" else _PATH
            spec["citations"] = list(dict.fromkeys(re.findall(rf"({pattern}:[Ll]?\d+)", text)))
            required.append("citation")
        if "日期" in text:
            spec["event_date"] = "活动日期" in text
            spec["iso_date"] = "YYYY-MM-DD" in text.upper()
            required.append("date")
        if re.search(r"数字|数值|金额|预算|人数", text):
            required.append("number")
        if any(k in required for k in ("date", "number", "citation")):
            spec["kind"] = "card" if spec["date_line"] else "document"
            spec["sources"] = [dict(path=p, digest="") for p in authorized_sources(text, artifact)]
        elif sections:
            spec["kind"] = "document"
    if profile:
        configure_document(spec, text, profile)
        spec["sources"] = [dict(path=p, digest="") for p in authorized_sources(text, artifact, code=profile == "technical")]
    elif artifact.lower().endswith((".txt", ".md", ".csv")) and spec["kind"] not in {"code", "card"}:
        if configure_metrics(spec, text + "\n" + contains):
            spec["version"] = 5
            spec["sources"] = [dict(path=p, digest="") for p in authorized_sources(text, artifact)]
    if contains and contains not in spec["title"]:
        required.append("contains")
    subjective = re.search(r"充分|流畅|主观|人工确认|用户确认|是否合理|说服力|可读性|语气|文风|专业性", text)
    if "review" not in required and (not set(required) - {"path"} or subjective):
        required.append("review")
    spec["repairable"] = (spec["kind"] == "card" or bool(spec.get("metric"))) and "review" not in required
    return spec


def compile_contract_from_text(instruction: str, artifact: str, acceptance: str = ""):
    """Deterministically compile explicit JSON/CSV/Python-AST requirements into a VerificationContract."""
    from hashlib import sha256
    from human_agent.contracts import AssertionRule, VerificationContract

    text = f"{instruction}\n{acceptance}"
    lower = artifact.lower()
    rules: list[AssertionRule] = []
    if lower.endswith(".json"):
        m = re.search(r"(?:包含|必须有|必填)(?:键|字段)[：:\s]*([^\n。；;]+)", text)
        if m:
            keys = [k.strip(" `\"'「」“”") for k in re.split(r"[,，、/\s]+", m.group(1)) if k.strip(" `\"'「」“”")]
            keys = [k for k in keys if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", k)]
            if keys:
                rules.append(AssertionRule(key="json_keys", kind="json_keys", expected=list(dict.fromkeys(keys))))
    elif lower.endswith(".csv"):
        m = re.search(r"(?:包含|必须有|表头)(?:列|表头|字段)[：:\s]*([^\n。；;]+)", text)
        if m:
            cols = [c.strip(" `\"'「」“”") for c in re.split(r"[,，、/\s]+", m.group(1)) if c.strip(" `\"'「」“”")]
            cols = [c for c in cols if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}", c)]
            if cols:
                rules.append(
                    AssertionRule(key="csv_schema", kind="csv_schema", expected={"columns": list(dict.fromkeys(cols))})
                )
    elif lower.endswith(".py"):
        m = re.search(r"(?:定义|包含)(?:函数|类|符号|函数或类)[：:\s]*([^\n。；;]+)", text)
        if m:
            syms = [s.strip(" `\"'「」“”()") for s in re.split(r"[,，、/\s]+", m.group(1)) if s.strip(" `\"'「」“”()")]
            syms = [s for s in syms if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", s)]
            if syms:
                rules.append(
                    AssertionRule(key="python_ast_symbols", kind="python_ast_symbols", expected=list(dict.fromkeys(syms)))
                )
    if not rules:
        return None
    cid = "vc_" + sha256(f"{artifact}\n{text}".encode("utf-8")).hexdigest()[:12]
    return VerificationContract(contract_id=cid, version=1, artifact=artifact, rules=tuple(rules))
