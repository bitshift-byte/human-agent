"""Conservative line-bound verification. Unrecognized prose goes to a human reviewer."""

import ast
import re

from .records import CITATION


_TECHNICAL = {
    "endpoint": "接口路径|接口|路由|endpoint",
    "version": "版本号|版本|version",
    "parameter": "请求参数|参数|parameter",
    "symbol": "代码符号|符号|函数|symbol",
    "test": "对应测试|单元测试|测试用例|测试|test",
}
_RESEARCH = {
    "sample": "样本量|样本|受试者",
    "condition": "实验条件|条件|实验环境",
    "indicator": "指标|测量结果|实验结果",
    "limitations": "局限性|局限|限制条件|限定条件|限制|仅限",
}
_CAUSAL = re.compile("导致|带动|引起|促使|造成|得益于|源于|带来|驱动|归因于|因而|证明了")
_SCOPE = re.compile("兼容|所有|全部|普遍|必然|任何|全国|全球|均有效|推广至|适用于一切|总是|一定")
_DENIAL = re.compile("无法证明|不能推断|尚无证据|尚待核实|无法判断|不能确定")
_METHOD = r"GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS"
_PATH = r"/[a-zA-Z0-9_./{}:-]+"
_ID = r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*"
_VALUE = {
    "endpoint": rf"(?:(?:{_METHOD})\s+)?{_PATH}",
    "version": r"v?\d+(?:\.\d+){0,3}(?:-[a-zA-Z0-9.]+)?",
    "parameter": _ID, "symbol": _ID, "test": _ID,
}
_VERSION_DECLARATION = re.compile(
    r"""\s*["']?(?:VERSION|__version__|API_VERSION|版本(?:号|声明)?)["']?"""
    r"""(?:\s*:\s*str)?(?:\s*(?:[:：=]|是|为)\s*|\s+)(["']?)"""
    rf"""({_VALUE['version']})\1\s*[,;。]?\s*(?:#.*)?""", re.I,
)
_SPLIT = re.compile(r"[，,。；;、]")
_EXPERIMENT = re.compile(r"[。！？]|[，,；;、]\s*(?=样本量?|受试者)")


def document_type(text: str) -> str:
    if re.search("研究报告|研究摘要|论文摘要|实验报告|研究综述|样本量|实验条件", text):
        return "research"
    if re.search("技术文档|接口文档|API 文档|接口路径|代码符号|API documentation", text, re.I):
        return "technical"
    return ""


def configure_document(spec: dict, text: str, profile: str) -> None:
    fields = _TECHNICAL if profile == "technical" else _RESEARCH
    spec.update(kind="document", profile=profile)
    required = spec["required"]
    if "citation" not in required:
        spec["citations"] = []
        required.append("citation")
    requested = [k for k, pattern in fields.items() if re.search(pattern, text, re.I)]
    # A generic document request still needs the key context of the source.
    if not requested or profile == "technical" and requested == ["endpoint"] and "接口文档" in text:
        requested = list(fields)
    required.extend([*requested, "assertions", "causality"])


def logic_proposal(text: str) -> dict:
    for number, line in enumerate(text.splitlines(), 1):
        for part in _SPLIT.split(CITATION.sub("", line)):
            if _CAUSAL.search(part) and not _DENIAL.search(part):
                refs = " ".join(m[0] for m in CITATION.finditer(line))
                suggestion = "原因尚待核实。"
                if "促销" in part:
                    suggestion = "促销与销售变化之间的关系尚待核实。"
                return dict(line=number, original=line[:240], suggestion=(suggestion + " " + refs[:160]).strip(),
                            review_required=True)
    return {}


def _technical_value(field: str, clause: str, evidence: str) -> bool | None:
    match = re.fullmatch(rf"(?:{_TECHNICAL[field]})?\s*(?:是|为|[:：=])?\s*({_VALUE[field]})",
                         clause, re.I)
    if not match:
        return None
    value = match[1]
    if field == "endpoint":
        method, _, path = value.rpartition(" ")
        route = re.search(rf"(?<![\w/]){re.escape(path)}(?![a-zA-Z0-9_./{{}}:-])", evidence)
        if not route or not method:
            return bool(route)
        return bool(re.search(rf"\b{method}\s*(?:\(\s*['\"])?\s*{re.escape(path)}(?![\w/.-])", evidence, re.I))
    if field == "version":
        declaration = _VERSION_DECLARATION.fullmatch(evidence)
        if not declaration:
            return None
        return value.lstrip("vV") == declaration[2].lstrip("vV")
    if field == "parameter" and "def " in evidence:
        signature = re.search(r"\bdef\s+\w+\(([^)]*)\)", evidence)
        return bool(signature and re.search(rf"(?:^|,)\s*{re.escape(value)}\s*(?=[:,=]|$)", signature[1]))
    if field in ("symbol", "test") and "def " in evidence:
        return bool(re.search(rf"\bdef\s+{re.escape(value)}\(", evidence)
                    and (field != "test" or value.startswith("test")))
    return bool(re.search(rf"(?<![\w.]){re.escape(value)}(?![\w.])", evidence))


def _handler_matches(source: str, locations: dict[str, set[int]]) -> bool:
    """Check the link from a Python route decorator to its handler and named test."""
    if len(source) > 65536:
        return False
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return False
    if locations["version"]:
        # An unrelated constant, local variable, comment or competing assignment
        # cannot establish the version of the implementation shown by the route.
        declarations = []
        for node in tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(isinstance(t, ast.Name) and t.id.lower() in {"version", "__version__", "api_version"}
                       for t in targets):
                    declarations.append(node)
        if (len(declarations) != 1 or locations["version"] != {declarations[0].lineno}
                or not isinstance(declarations[0].value, ast.Constant)):
            return False
        if not any(lines for field, lines in locations.items() if field != "version"):
            return True
    functions = {node.lineno: node for node in ast.walk(tree)
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    matches = []
    for function in functions.values():
        routes = {d.lineno for d in function.decorator_list
                  if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                  and d.func.attr.upper() in _METHOD.split("|")}
        if (locations["endpoint"] <= routes and locations["symbol"] <= {function.lineno}
                and locations["parameter"] <= {function.lineno}):
            matches.append(function)
    if len(matches) != 1:
        return False
    name = matches[0].name
    # This establishes the corresponding test entry, not its execution or outcome.
    for line in locations["test"]:
        test = functions.get(line)
        if not test or not test.name.startswith("test_"):
            return False
        if test.name != f"test_{name}" and not any(
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name
            for node in ast.walk(test)
        ):
            return False
    return True


def _unbound_claims(technical: bool, claims: dict, sources: dict[str, str],
                    experiments: set[tuple[str, int]] | None) -> set[str]:
    """A matching phrase alone cannot transfer an experiment result or an API parameter."""
    references = {field: {loc["source"] for answer, loc in items if answer is True}
                  for field, items in claims.items()}
    active = {field for field, refs in references.items() if refs}
    if not technical:
        # The cited line can describe several cohorts with shared qualifiers.
        return active if experiments is not None and len(experiments) != 1 else set()
    if len(active) < 2 and "version" not in active:
        return set()
    refs = set().union(*(references[key] for key in active))
    paths = {ref.rsplit(":L", 1)[0] for ref in refs}
    if len(paths) != 1:
        return active
    path = paths.pop()
    if not path.lower().endswith(".py"):
        return active if len(refs) > 1 else set()
    lines = {key: {int(ref.rsplit(":L", 1)[1]) for ref in refs} for key, refs in references.items()}
    return set() if _handler_matches(sources[path], lines) else active


def document_checks(spec: dict, text: str, sources: dict[str, str] | None) -> dict:
    if not sources or len(sources) > 8 or len(text) > 65536:
        return {}
    technical = spec["profile"] == "technical"
    fields = _TECHNICAL if technical else _RESEARCH
    claims = {key: [] for key in fields}
    experiments = None
    unsupported = set()
    refs = {path: body.splitlines() for path, body in sources.items()}
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = CITATION.sub("", raw).strip().strip("-* `")
        if not line or re.fullmatch(r"#{1,6}\s+[^\d]+", line) and not (_CAUSAL.search(line) or _SCOPE.search(line)):
            continue
        cited = CITATION.findall(raw)
        evidence, ref = "", ""
        if len(cited) == 1:
            path, number = cited[0]
            if path in refs and int(number) <= len(refs[path]):
                evidence = refs[path][int(number) - 1].replace("`", "")
                ref = f"{path}:L{number}"
        if not evidence or len(evidence) > 8192 or _SCOPE.search(line):
            unsupported.add(lineno)
            evidence = ""
        if not technical:
            records = [{v.strip() for v in _SPLIT.split(part)} for part in _EXPERIMENT.split(evidence)]
        for clause in _SPLIT.split(line.replace("`", "")):
            clause = clause.strip()
            if not clause:
                continue
            field = next((k for k, p in fields.items() if re.match(p, clause, re.I)), "")
            if technical and re.match(rf"(?:{_METHOD})\s+/", clause, re.I):
                field = "endpoint"
            answer = None
            if evidence:
                if technical and field:
                    answer = _technical_value(field, clause, evidence)
                elif not technical:
                    candidates = {(ref, i) for i, record in enumerate(records) if clause in record}
                    answer = bool(candidates)
                    if candidates:
                        experiments = candidates if experiments is None else experiments & candidates
            if answer is not True:
                unsupported.add(lineno)
            if field:
                claims[field].append((answer, dict(line=lineno, source=ref)))
    checks = {}
    unbound = _unbound_claims(technical, claims, sources, experiments)
    reason = ("引文未能证明版本、接口、处理函数、参数和对应测试属于同一实现。"
              if technical else "引文未能证明样本、条件、指标与局限属于同一实验。")
    for field, observations in claims.items():
        label = fields[field].split("|")[0]
        if not observations:
            checks[field] = False, f"缺少必答项「{label}」，请补充同一版本的原文位置。"
            continue
        values = [v for v, _ in observations]
        status = False if False in values else None if None in values else True
        detail = "逐条匹配引用位置。" if status else "与引文不符或证据不足，请核对。"
        if field in unbound and status is True:
            status, detail = None, reason
            unsupported.update(loc["line"] for _, loc in observations)
        checks[field] = status, label + detail, dict(locations=[r for _, r in observations][:32])
    if unsupported:
        positions = sorted(unsupported)[:12]
        detail = reason if unbound else "以下行有无依据的新增主张、范围外推或引文不明确，请逐条复核。"
        checks["assertions"] = None, detail, dict(lines=positions)
    else:
        checks["assertions"] = True, "未发现引文范围以外的主张。"
    proposal = logic_proposal(text)
    checks["causality"] = ((None, "缺少因果依据，请核准建议措辞。", dict(proposal=proposal)) if proposal
                            else (True, "未发现需要额外依据的因果断言。"))
    return checks
