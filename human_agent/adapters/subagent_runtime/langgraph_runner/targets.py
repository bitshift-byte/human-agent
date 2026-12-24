"""Extract concrete user-supplied paths and commands for objective checks."""

from __future__ import annotations

import re
import shlex
from collections.abc import Collection
from pathlib import PurePosixPath

_FILES = r"pdf|docx?|xlsx?|md|txt|csv|json|parquet|ics|ya?ml|log|py|sh|js|ts|go|rs|java|toml|sql|sqlite|db"
_KNOWN_PATH = rf"[\w./~-]+\.(?:{_FILES})"
_QUALIFIED_PATH = r"[\w.~-]*/(?:[\w.-]+/)*[\w.-]+\.[a-z][a-z0-9_-]*"
_FILE = re.compile(rf"(?<![\w:/])({_KNOWN_PATH})(?![\w.])", re.I)
_SOURCE_FILE = re.compile(rf"(?<![\w:/])({_QUALIFIED_PATH}|{_KNOWN_PATH})(?![\w.])", re.I)
_QUOTED_SOURCE_FILE = re.compile(r"[\w. /~-]+\.[a-z][a-z0-9_-]*", re.I)
_QUOTED = re.compile(r"[《「『`\"“]([^\n》」』`\"”]+)[》」』`\"”]")
_OUTPUT = re.compile(
    rf"(?:写入|写出(?=[：: \t])|保存(?:到|为)?|输出到|存到|"
    rf"(?:write|save|create|generate|output|export)\s+(?:[\w.-]+\s+){{0,5}}(?:to|in|into|at|as|called|named)\s+|"
    rf"(?:write|save|create|generate|output|export)\s+(?:[\w.-]+\s+){{0,4}}(?=[`\"']?(?:/[\w./-]+|[\w.-]+\.(?:{_FILES})))|"
    rf"生成(?:[\u4e00-\u9fff]{{0,12}}(?:备忘录|报告|简报|清单|摘要))?文件(?=[：: \t]))"
    r"[：: \t]*([^。；，,\n]+)", re.I,
)
_SOURCE_AFTER_OUTPUT = re.compile(
    r"(?:然后|之后|后再?|并|再)(?:参考|核对|读取|查阅)|\b(?:after\s+(?:reading|checking)|based\s+on|using)\s+", re.I,
)
_SOURCE_SUFFIX = re.compile(r"(?:原文|原始文件|全文|文件内容|文档|文件|材料|相关条款)+$")
_FILE_PREFIX = re.compile(r"^(?:请|先|再|阅读|读取|查找|打开|查看|核对|分析|执行|运行|位于|中的|的)+")
_URL = re.compile(r"https?://[^\s<>\"'（）()【】《》]+")
_DIR_REF = re.compile(r"(?<![\w:/])((?:[\w.-]+/)+)(?![\w.-])")
_BROAD_SCOPE_HINT = re.compile(
    r"(?:工作区|目录|近\s*\d+\s*天|本周|研发记录|开发记录|交付物|项目资料|会话记录|任务记录|任务回执|git\s*log|日志|文档|等(?:\)|）|$)|、)",
    re.I,
)
_BARE_COMMAND = re.compile(
    r"(?:运行|执行)(?:一下|以下|这条)?(?:命令|脚本)?[：:\s]*([a-zA-Z./][^。；，,！!\n]*)|"
    r"\b(?:run|execute)(?: the command)?[ :]+([a-zA-Z./][^,;!\n]*)", re.I,
)
_TRAILING_REQUEST = re.compile(r"\s*(?:并且|并把|并告诉|然后|即可|只返回|的结果).*$")
_SCRIPT_RUNNER = re.compile(r"(?:python(?:3(?:\.\d+)?)?|bash|sh|zsh|node|tsx|ruby|perl|pytest)")
_VERBATIM_COMMAND = re.compile(r"(?:只(?:能)?(?:运行|执行)|原样(?:运行|执行)|run (?:only|exactly)|execute (?:only|exactly))", re.I)


def file_references(text: str, *, include_explicit_paths: bool = False) -> set[str]:
    candidates: set[str] = set()
    for quoted in _QUOTED.findall(text):
        name = quoted.strip()
        explicit = include_explicit_paths and _QUOTED_SOURCE_FILE.fullmatch(name)
        if ((explicit or re.fullmatch(rf"[^\n]+\.(?:{_FILES})", name, re.I)) and not name.startswith("http")
                and not re.match(r"(?:python\S*|pytest|node|bash|sh)\s", name)):
            candidates.add(name)
            text = text.replace(quoted, "")
    pattern = _SOURCE_FILE if include_explicit_paths else _FILE
    candidates.update(_FILE_PREFIX.sub("", name) for name in pattern.findall(_URL.sub("", text)))
    return candidates


def web_references(text: str) -> set[str]:
    return {url.rstrip("、。，：；！？.,;!") for url in _URL.findall(text)}


def path_is(candidate: str, target: str) -> bool:
    actual = PurePosixPath(candidate.lstrip("/"))
    wanted = PurePosixPath(target.lstrip("/"))
    return actual == wanted or (len(wanted.parts) == 1 and actual.name == wanted.name)


def output_paths(request: str) -> set[str]:
    return {path for phrase in _OUTPUT.findall(request) for path in file_references(re.sub(r"\.(?=\s|$)", "", phrase))}


def arguments(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:
        return []


def _quoted_commands(user_request: str) -> list[str]:
    return [
        fragment for fragment in re.findall(r"`([^`\n]+)`", user_request)
        if len(arguments(fragment)) >= 2 and fragment not in file_references(f"《{fragment}》")
    ]


def requested_verbatim_command(user_request: str) -> str | None:
    if not _VERBATIM_COMMAND.search(user_request):
        return None
    commands = _quoted_commands(user_request)
    if not commands:
        literals = re.findall(r"`([^`\n]+)`", user_request)
        if len(literals) == 1 and arguments(literals[0]):
            commands = literals
    return commands[0].strip() if len(commands) == 1 else None


def matches_command(command: str, user_request: str) -> bool:
    verbatim = requested_verbatim_command(user_request)
    if verbatim:
        return command.strip() == verbatim
    actual = arguments(command)
    quoted_commands = _quoted_commands(user_request)
    if quoted_commands:
        return any(actual == arguments(fragment) for fragment in quoted_commands)
    bare_commands = [
        arguments(_TRAILING_REQUEST.sub("", command))
        for group in _BARE_COMMAND.findall(user_request) for command in group if command
    ]
    if bare_commands:
        return actual in bare_commands
    references = file_references(_OUTPUT.sub("", user_request))
    if not references:
        return bool(actual) and ("脚本" not in user_request or _SCRIPT_RUNNER.fullmatch(actual[0]) is not None)
    if not actual:
        return False
    if len(references) == 1 and path_is(actual[0], next(iter(references))):
        return True
    runner = _SCRIPT_RUNNER.fullmatch(actual[0]) or actual[0] in {"npm", "pnpm", "yarn", "go", "cargo", "uv"}
    return bool(runner) and all(any(path_is(arg, path) for arg in actual[1:]) for path in references)


def _source_clause_after_output(match: re.Match[str]) -> str:
    phrase = match[1]
    unquoted = _QUOTED.sub(lambda quoted: " " * len(quoted[0]), phrase)
    source = _SOURCE_AFTER_OUTPUT.search(unquoted)
    return phrase[source.start():] if source else ""


_EXAMPLE_PAREN = re.compile(
    r"[（(]\s*(?:e\.g\.|for example|such as|like|例如|如|比如)[^）)\n]*[）)]",
    re.I,
)


def required_sources(label: str, request: str) -> set[str]:
    input_request = _EXAMPLE_PAREN.sub("", _OUTPUT.sub(_source_clause_after_output, request))
    clean_label = _EXAMPLE_PAREN.sub("", label)
    explicit = file_references(input_request, include_explicit_paths=True) | web_references(request)
    return explicit or file_references(clean_label, include_explicit_paths=True) | web_references(clean_label)


def source_matches(source: str, target: str) -> bool:
    if source.startswith(("http://", "https://")) or target.startswith(("http://", "https://")):
        return source == target
    return path_is(source, target)


_BOILERPLATE_FILENAMES = frozenset({
    "readme.md", "agents.md", "handoff.md",
    "supervisor.log", "neural_events.jsonl", "dashboard_process.log",
})
_HEADING_DECORATION = re.compile(r"^[#*\s>`【《「『]+|[*\s`】》」』]+$")
_TITLE_PREFIX = re.compile(r"^(?:title|标题)\s*[：:]\s*", re.I)


def _source_identity_candidates(label: str) -> list[str]:
    candidates: list[str] = []
    title = re.split(r"(?:以及|和|或|及|中的|的)", label, maxsplit=1)[0]
    first = _SOURCE_SUFFIX.sub("", title.strip("《》「」『』 `"))
    if len(first) >= 2:
        candidates.append(first)
    for quoted in re.findall(r"[《「『]([^\n》」』]+)[》」』]", label):
        cleaned = _SOURCE_SUFFIX.sub("", quoted.strip(" `"))
        if len(cleaned) >= 2 and cleaned not in candidates:
            candidates.append(cleaned)
    return candidates


def has_source_identity(source: str, label: str, excerpts: Collection[str] = ()) -> bool:
    candidates = _source_identity_candidates(label)
    if not candidates:
        return False
    name = PurePosixPath(source).stem.casefold()
    if any(candidate.casefold() in name for candidate in candidates):
        return True
    if not excerpts or PurePosixPath(source).name.casefold() in _BOILERPLATE_FILENAMES:
        return False
    for excerpt in excerpts:
        nonempty_lines = [line.strip() for line in excerpt.splitlines() if line.strip()][:5]
        for raw_line in nonempty_lines:
            cleaned = _TITLE_PREFIX.sub("", _HEADING_DECORATION.sub("", raw_line)).strip().casefold()
            if not cleaned:
                continue
            if any(candidate.casefold() in cleaned for candidate in candidates):
                return True
    return False


def directory_references(text: str) -> set[str]:
    return {
        m.lstrip("/")
        for m in _DIR_REF.findall(_URL.sub("", text))
        if m and not m.startswith("http")
    }


def source_in_directories(source: str, directories: Collection[str]) -> bool:
    src = source.lstrip("/")
    return any(
        src.startswith(d.lstrip("/").rstrip("/") + "/")
        for d in directories
        if d and d.strip("/")
    )


def is_broad_source_scope(label: str) -> bool:
    cleaned = label.strip()
    if not cleaned:
        return False
    return bool(directory_references(cleaned) or _BROAD_SCOPE_HINT.search(cleaned))
