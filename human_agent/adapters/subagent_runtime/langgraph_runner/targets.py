"""Extract concrete user-supplied paths and commands for objective checks."""

from __future__ import annotations

import shlex
from collections.abc import Collection
from pathlib import PurePosixPath

_KNOWN_EXTENSIONS = frozenset({
    "pdf", "doc", "docx", "xls", "xlsx", "md", "txt", "csv", "json", "parquet",
    "ics", "yml", "yaml", "log", "py", "sh", "js", "ts", "go", "rs", "java",
    "toml", "sql", "sqlite", "db",
})
_URL_STOP = frozenset("<>\"'（）()【】《》")
_QUOTE_OPEN = frozenset("《「『`\"“")
_QUOTE_CLOSE = frozenset("》」』`\"”")
_BOOK_OPEN = frozenset("《「『")
_BOOK_CLOSE = frozenset("》」』")
_PATH_EXTRA = frozenset("./~-")
_QUOTED_PATH_EXTRA = frozenset(". /~-")
_SEGMENT_EXTRA = frozenset(".-")
_FIRST_SEG_EXTRA = frozenset(".~-")
_DIR_TOKEN_EXTRA = frozenset("./-")
_OUTPUT_DELIMS = frozenset("。；，,\n")
_OUTPUT_COLON_SPACE = frozenset("：: \t")
_EN_OUTPUT_VERBS = ("write", "save", "create", "generate", "output", "export")
_EN_OUTPUT_PREPS = frozenset({"to", "in", "into", "at", "as", "called", "named"})
_ZH_OUTPUT_DIRECT = ("写入", "保存到", "保存为", "保存", "输出到", "存到")
_ZH_DOC_NOUNS = ("备忘录", "报告", "简报", "清单", "摘要")
_ZH_SOURCE_AFTER = tuple(
    lead + verb
    for lead in ("然后", "之后", "后再", "后", "并", "再")
    for verb in ("参考", "核对", "读取", "查阅")
)
_SOURCE_SUFFIXES = ("原文", "原始文件", "全文", "文件内容", "文档", "文件", "材料", "相关条款")
_FILE_PREFIXES = ("请", "先", "再", "阅读", "读取", "查找", "打开", "查看", "核对", "分析", "执行", "运行", "位于", "中的", "的")
_EXAMPLE_LEADS = ("e.g.", "for example", "such as", "like", "例如", "如", "比如")
_BROAD_SCOPE_KEYWORDS = (
    "工作区", "目录", "本周", "研发记录", "开发记录", "交付物",
    "项目资料", "会话记录", "任务记录", "任务回执", "日志", "文档", "、",
)
_TRAILING_REQUEST_MARKERS = ("并且", "并把", "并告诉", "然后", "即可", "只返回", "的结果")
_SCRIPT_RUNNERS = frozenset({"bash", "sh", "zsh", "node", "tsx", "ruby", "perl", "pytest", "python", "python3"})
_ZH_VERBATIM_PHRASES = ("只运行", "只执行", "只能运行", "只能执行", "原样运行", "原样执行")
_EN_VERBATIM_PHRASES = ("run only", "run exactly", "execute only", "execute exactly")
_IDENTITY_SPLITTERS = ("以及", "和", "或", "及", "中的", "的")
_BOILERPLATE_FILENAMES = frozenset({
    "readme.md", "agents.md", "handoff.md",
    "supervisor.log", "neural_events.jsonl", "dashboard_process.log",
})
_HEADING_LEAD_STRIP = "#*>`【《「『 \t\r\n\f\v"
_HEADING_TRAIL_STRIP = "*`】》」』 \t\r\n\f\v"


def _is_word_char(ch: str) -> bool:
    return ch == "_" or ch.isalnum()


def _is_path_char(ch: str) -> bool:
    return _is_word_char(ch) or ch in _PATH_EXTRA


def _is_seg_char(ch: str) -> bool:
    return _is_word_char(ch) or ch in _SEGMENT_EXTRA


def _is_generic_ext(ext: str) -> bool:
    return (
        bool(ext)
        and ext[0].isascii()
        and ext[0].isalpha()
        and all(ch.isascii() and (ch.isalnum() or ch in "_-") for ch in ext[1:])
    )


def _has_known_ext(name: str) -> bool:
    dot = name.rfind(".")
    return dot >= 1 and name[dot + 1:].lower() in _KNOWN_EXTENSIONS


def _is_quoted_source_file(name: str) -> bool:
    dot = name.rfind(".")
    if dot < 1:
        return False
    return (
        all(_is_word_char(ch) or ch in _QUOTED_PATH_EXTRA for ch in name[:dot])
        and _is_generic_ext(name[dot + 1:])
    )


def _starts_with_runner_command(name: str) -> bool:
    if not name:
        return False
    end = 0
    n = len(name)
    while end < n and not name[end].isspace():
        end += 1
    if end == 0 or end >= n:
        return False
    first = name[:end]
    return first in {"pytest", "node", "bash", "sh"} or first.startswith("python")


def _find_urls(text: str) -> list[tuple[int, int, str]]:
    found: list[tuple[int, int, str]] = []
    pos = 0
    n = len(text)
    while pos < n:
        i1 = text.find("http://", pos)
        i2 = text.find("https://", pos)
        starts = [i for i in (i1, i2) if i != -1]
        if not starts:
            break
        start = min(starts)
        scheme_len = 8 if start == i2 else 7
        end = start + scheme_len
        while end < n and not text[end].isspace() and text[end] not in _URL_STOP:
            end += 1
        if end > start + scheme_len:
            found.append((start, end, text[start:end]))
        pos = end
    return found


def _remove_urls(text: str) -> str:
    urls = _find_urls(text)
    if not urls:
        return text
    out: list[str] = []
    prev = 0
    for start, end, _ in urls:
        out.append(text[prev:start])
        prev = end
    out.append(text[prev:])
    return "".join(out)


def _iter_quoted_spans(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    pos = 0
    n = len(text)
    while pos < n:
        if text[pos] in _QUOTE_OPEN:
            end = pos + 1
            while end < n and text[end] != "\n" and text[end] not in _QUOTE_CLOSE:
                end += 1
            if end < n and text[end] in _QUOTE_CLOSE and end > pos + 1:
                spans.append((pos, end + 1, text[pos + 1 : end]))
                pos = end + 1
                continue
        pos += 1
    return spans


def _matches_qualified_path(token: str) -> bool:
    if "/" not in token:
        return False
    parts = token.split("/")
    if not all(_is_word_char(ch) or ch in _FIRST_SEG_EXTRA for ch in parts[0]):
        return False
    for middle in parts[1:-1]:
        if not middle or not all(_is_seg_char(ch) for ch in middle):
            return False
    last = parts[-1]
    dot = last.rfind(".")
    if dot < 1:
        return False
    return all(_is_seg_char(ch) for ch in last[:dot]) and _is_generic_ext(last[dot + 1:])


def _matches_file_token(token: str, include_explicit_paths: bool) -> bool:
    if include_explicit_paths and _matches_qualified_path(token):
        return True
    return _has_known_ext(token)


def _strip_file_prefix(name: str) -> str:
    changed = True
    while changed:
        changed = False
        for prefix in _FILE_PREFIXES:
            if name.startswith(prefix):
                name = name[len(prefix):]
                changed = True
                break
    return name


def _find_file_tokens(text: str, include_explicit_paths: bool) -> list[str]:
    found: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        if not _is_path_char(text[pos]):
            pos += 1
            continue
        start = pos
        while pos < n and _is_path_char(text[pos]):
            pos += 1
        end = pos
        if start > 0 and text[start - 1] == ":":
            continue
        token = text[start:end]
        if _matches_file_token(token, include_explicit_paths):
            found.append(token)
            continue
        # Handle trailing non-word/non-dot path punctuation like "foo.py-" or "foo.py/".
        trim = len(token)
        while trim > 0:
            if token[trim - 1] in "-~/":
                candidate = token[: trim - 1]
                if candidate and _matches_file_token(candidate, include_explicit_paths):
                    found.append(candidate)
                    break
            trim -= 1
    return found


def file_references(text: str, *, include_explicit_paths: bool = False) -> set[str]:
    candidates: set[str] = set()
    for _, _, quoted in _iter_quoted_spans(text):
        name = quoted.strip()
        explicit = include_explicit_paths and _is_quoted_source_file(name)
        if ((explicit or _has_known_ext(name)) and not name.startswith("http")
                and not _starts_with_runner_command(name)):
            candidates.add(name)
            text = text.replace(quoted, "")
    for name in _find_file_tokens(_remove_urls(text), include_explicit_paths):
        candidates.add(_strip_file_prefix(name))
    return candidates


def web_references(text: str) -> set[str]:
    return {url.rstrip("、。，：；！？.,;!") for _, _, url in _find_urls(text)}


def path_is(candidate: str, target: str) -> bool:
    actual = PurePosixPath(candidate.lstrip("/"))
    wanted = PurePosixPath(target.lstrip("/"))
    return actual == wanted or (len(wanted.parts) == 1 and actual.name == wanted.name)


def _looks_like_output_path_ahead(text: str, pos: int) -> bool:
    n = len(text)
    cur = pos
    if cur < n and text[cur] in "`\"'":
        cur += 1
    if cur >= n:
        return False
    if text[cur] == "/":
        end = cur + 1
        while end < n and (_is_word_char(text[end]) or text[end] in "./-"):
            end += 1
        return end > cur + 1
    end = cur
    while end < n and _is_seg_char(text[end]):
        end += 1
    return end > cur and _has_known_ext(text[cur:end])


def _match_en_output_trigger(text: str, lower: str, pos: int) -> int:
    n = len(text)
    matched_verb = ""
    for verb in _EN_OUTPUT_VERBS:
        if lower.startswith(verb, pos):
            matched_verb = verb
            break
    if not matched_verb:
        return -1
    after_verb = pos + len(matched_verb)
    ws = after_verb
    while ws < n and text[ws].isspace():
        ws += 1
    if ws == after_verb:
        return -1

    # Branch 2: verb <ws> (word <ws>){0,5} (to|in|into|at|as|called|named) <ws>
    cur = ws
    for _ in range(6):
        word_end = cur
        while word_end < n and _is_seg_char(text[word_end]):
            word_end += 1
        if word_end == cur:
            break
        word = lower[cur:word_end]
        next_ws = word_end
        while next_ws < n and text[next_ws].isspace():
            next_ws += 1
        if next_ws == word_end:
            break
        if word in _EN_OUTPUT_PREPS:
            return next_ws
        cur = next_ws

    # Branch 3: verb <ws> (word <ws>){0,4} (?=[`"']?(?:/[\w./-]+|[\w.-]+\.(?:{_FILES})))
    cur = ws
    for step in range(5):
        if _looks_like_output_path_ahead(text, cur):
            return cur
        if step == 4:
            break
        word_end = cur
        while word_end < n and _is_seg_char(text[word_end]):
            word_end += 1
        if word_end == cur:
            break
        next_ws = word_end
        while next_ws < n and text[next_ws].isspace():
            next_ws += 1
        if next_ws == word_end:
            break
        cur = next_ws
    return -1


def _match_zh_generate_file_trigger(text: str, pos: int) -> int:
    if not text.startswith("生成", pos):
        return -1
    n = len(text)
    cur = pos + 2
    # "生成文件" followed by [：: \t]
    if text.startswith("文件", cur):
        after = cur + 2
        if after < n and text[after] in _OUTPUT_COLON_SPACE:
            return after
    # "生成" + 0..12 CJK chars + (备忘录|报告|简报|清单|摘要) + "文件" followed by [：: \t]
    cjk_end = cur
    limit = min(n, cur + 12)
    while cjk_end < limit and "\u4e00" <= text[cjk_end] <= "\u9fff":
        cjk_end += 1
    for mid in range(cur, cjk_end + 1):
        for noun in _ZH_DOC_NOUNS:
            if text.startswith(noun + "文件", mid):
                after = mid + len(noun) + 2
                if after < n and text[after] in _OUTPUT_COLON_SPACE:
                    return after
    return -1


def _match_output_trigger(text: str, lower: str, pos: int) -> int:
    n = len(text)
    for verb in _ZH_OUTPUT_DIRECT:
        if text.startswith(verb, pos):
            return pos + len(verb)
    if text.startswith("写出", pos):
        after = pos + 2
        if after < n and text[after] in _OUTPUT_COLON_SPACE:
            return after
    en_end = _match_en_output_trigger(text, lower, pos)
    if en_end >= 0:
        return en_end
    return _match_zh_generate_file_trigger(text, pos)


def _find_output_matches(text: str) -> list[tuple[int, int, str]]:
    lower = text.lower()
    n = len(text)
    matches: list[tuple[int, int, str]] = []
    pos = 0
    while pos < n:
        trig_end = _match_output_trigger(text, lower, pos)
        if trig_end >= 0:
            cur = trig_end
            while cur < n and text[cur] in _OUTPUT_COLON_SPACE:
                cur += 1
            phrase_start = cur
            while cur < n and text[cur] not in _OUTPUT_DELIMS:
                cur += 1
            if cur > phrase_start:
                matches.append((pos, cur, text[phrase_start:cur]))
                pos = cur
                continue
        pos += 1
    return matches


def _strip_sentence_dots(phrase: str) -> str:
    n = len(phrase)
    return "".join(
        ch for idx, ch in enumerate(phrase)
        if not (ch == "." and (idx + 1 == n or phrase[idx + 1].isspace()))
    )


def output_paths(request: str) -> set[str]:
    return {
        path
        for _, _, phrase in _find_output_matches(request)
        for path in file_references(_strip_sentence_dots(phrase))
    }


def arguments(command: str) -> list[str]:
    try:
        return shlex.split(command)
    except ValueError:
        return []


def _backtick_spans(text: str) -> list[str]:
    found: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        start = text.find("`", pos)
        if start < 0:
            break
        end = start + 1
        while end < n and text[end] != "`" and text[end] != "\n":
            end += 1
        if end < n and text[end] == "`" and end > start + 1:
            found.append(text[start + 1 : end])
            pos = end + 1
        else:
            pos = start + 1
    return found


def _quoted_commands(user_request: str) -> list[str]:
    return [
        fragment for fragment in _backtick_spans(user_request)
        if len(arguments(fragment)) >= 2 and fragment not in file_references(f"《{fragment}》")
    ]


def _is_verbatim_command_request(text: str) -> bool:
    if any(phrase in text for phrase in _ZH_VERBATIM_PHRASES):
        return True
    lower = text.lower()
    return any(phrase in lower for phrase in _EN_VERBATIM_PHRASES)


def requested_verbatim_command(user_request: str) -> str | None:
    if not _is_verbatim_command_request(user_request):
        return None
    commands = _quoted_commands(user_request)
    if not commands:
        literals = _backtick_spans(user_request)
        if len(literals) == 1 and arguments(literals[0]):
            commands = literals
    return commands[0].strip() if len(commands) == 1 else None


def _is_script_runner(token: str) -> bool:
    if token in _SCRIPT_RUNNERS:
        return True
    return token.startswith("python3.") and len(token) > 8 and token[8:].isascii() and token[8:].isdigit()


def _strip_trailing_request(cmd: str) -> str:
    cut = len(cmd)
    for marker in _TRAILING_REQUEST_MARKERS:
        idx = cmd.find(marker)
        if idx >= 0 and idx < cut:
            cut = idx
    return cmd[:cut].rstrip()


def _extract_bare_commands(text: str) -> list[str]:
    lower = text.lower()
    n = len(text)
    found: list[str] = []
    pos = 0
    while pos < n:
        # Chinese: (运行|执行)(一下|以下|这条)?(命令|脚本)?[：:\s]*([a-zA-Z./][^。；，,！!\n]*)
        if text.startswith(("运行", "执行"), pos):
            cur = pos + 2
            for opt in ("一下", "以下", "这条"):
                if text.startswith(opt, cur):
                    cur += len(opt)
                    break
            for noun in ("命令", "脚本"):
                if text.startswith(noun, cur):
                    cur += len(noun)
                    break
            while cur < n and (text[cur] in "：:" or text[cur].isspace()):
                cur += 1
            if cur < n and ((text[cur].isascii() and text[cur].isalpha()) or text[cur] in "./"):
                end = cur + 1
                while end < n and text[end] not in "。；，,！!\n":
                    end += 1
                found.append(text[cur:end])
                pos = end
                continue
        # English: \b(run|execute)( the command)?[ :]+([a-zA-Z./][^,;!\n]*)
        if pos == 0 or not _is_word_char(text[pos - 1]):
            verb = ""
            if lower.startswith("execute", pos):
                verb = "execute"
            elif lower.startswith("run", pos):
                verb = "run"
            if verb:
                cur = pos + len(verb)
                if lower.startswith(" the command", cur):
                    cur += len(" the command")
                sep_start = cur
                while cur < n and text[cur] in " :":
                    cur += 1
                if cur > sep_start and cur < n and ((text[cur].isascii() and text[cur].isalpha()) or text[cur] in "./"):
                    end = cur + 1
                    while end < n and text[end] not in ",;!\n":
                        end += 1
                    found.append(text[cur:end])
                    pos = end
                    continue
        pos += 1
    return found


def _remove_output_matches(text: str) -> str:
    matches = _find_output_matches(text)
    if not matches:
        return text
    out: list[str] = []
    prev = 0
    for start, end, _ in matches:
        out.append(text[prev:start])
        prev = end
    out.append(text[prev:])
    return "".join(out)


def matches_command(command: str, user_request: str) -> bool:
    verbatim = requested_verbatim_command(user_request)
    if verbatim:
        return command.strip() == verbatim
    actual = arguments(command)
    quoted_commands = _quoted_commands(user_request)
    if quoted_commands:
        return any(actual == arguments(fragment) for fragment in quoted_commands)
    bare_commands = [arguments(_strip_trailing_request(cmd)) for cmd in _extract_bare_commands(user_request)]
    if bare_commands:
        return actual in bare_commands
    references = file_references(_remove_output_matches(user_request))
    if not references:
        return bool(actual) and ("脚本" not in user_request or _is_script_runner(actual[0]))
    if not actual:
        return False
    if len(references) == 1 and path_is(actual[0], next(iter(references))):
        return True
    runner = _is_script_runner(actual[0]) or actual[0] in {"npm", "pnpm", "yarn", "go", "cargo", "uv"}
    return bool(runner) and all(any(path_is(arg, path) for arg in actual[1:]) for path in references)


def _find_en_source_after_output(unquoted: str) -> int:
    lower = unquoted.lower()
    n = len(lower)
    best = -1
    for idx in range(n):
        if idx > 0 and _is_word_char(lower[idx - 1]):
            continue
        if lower.startswith("using", idx):
            end = idx + 5
            if end < n and lower[end].isspace():
                best = idx
                break
        elif lower.startswith("based", idx):
            ws = idx + 5
            while ws < n and lower[ws].isspace():
                ws += 1
            if ws > idx + 5 and lower.startswith("on", ws):
                end = ws + 2
                if end < n and lower[end].isspace():
                    best = idx
                    break
        elif lower.startswith("after", idx):
            ws = idx + 5
            while ws < n and lower[ws].isspace():
                ws += 1
            if ws > idx + 5:
                for kw in ("reading", "checking"):
                    if lower.startswith(kw, ws):
                        end = ws + len(kw)
                        if end < n and lower[end].isspace():
                            best = idx
                            break
                if best >= 0:
                    break
    return best


def _source_clause_after_output(phrase: str) -> str:
    chars = list(phrase)
    for start, end, _ in _iter_quoted_spans(phrase):
        for i in range(start, end):
            chars[i] = " "
    unquoted = "".join(chars)
    best = len(unquoted) + 1
    for marker in _ZH_SOURCE_AFTER:
        idx = unquoted.find(marker)
        if idx >= 0 and idx < best:
            best = idx
    en_idx = _find_en_source_after_output(unquoted)
    if en_idx >= 0 and en_idx < best:
        best = en_idx
    return phrase[best:] if best <= len(unquoted) else ""


def _replace_outputs_with_sources(request: str) -> str:
    matches = _find_output_matches(request)
    if not matches:
        return request
    out: list[str] = []
    prev = 0
    for start, end, phrase in matches:
        out.append(request[prev:start])
        out.append(_source_clause_after_output(phrase))
        prev = end
    out.append(request[prev:])
    return "".join(out)


def _strip_example_parens(text: str) -> str:
    lower = text.lower()
    n = len(text)
    out: list[str] = []
    pos = 0
    while pos < n:
        if text[pos] in "（(":
            cur = pos + 1
            while cur < n and text[cur].isspace():
                cur += 1
            if any(lower.startswith(lead, cur) for lead in _EXAMPLE_LEADS):
                end = cur
                while end < n and text[end] not in "）)\n":
                    end += 1
                if end < n and text[end] in "）)":
                    pos = end + 1
                    continue
        out.append(text[pos])
        pos += 1
    return "".join(out)


def required_sources(label: str, request: str) -> set[str]:
    input_request = _strip_example_parens(_replace_outputs_with_sources(request))
    clean_label = _strip_example_parens(label)
    explicit = file_references(input_request, include_explicit_paths=True) | web_references(request)
    return explicit or file_references(clean_label, include_explicit_paths=True) | web_references(clean_label)


def source_matches(source: str, target: str) -> bool:
    if source.startswith(("http://", "https://")) or target.startswith(("http://", "https://")):
        return source == target
    return path_is(source, target)


def _strip_source_suffix(text: str) -> str:
    changed = True
    while changed:
        changed = False
        for suffix in _SOURCE_SUFFIXES:
            if text.endswith(suffix):
                text = text[: -len(suffix)]
                changed = True
                break
    return text


def _split_first_connector(label: str) -> str:
    cut = len(label)
    for sep in _IDENTITY_SPLITTERS:
        idx = label.find(sep)
        if idx >= 0 and idx < cut:
            cut = idx
    return label[:cut]


def _extract_book_quoted(label: str) -> list[str]:
    found: list[str] = []
    pos = 0
    n = len(label)
    while pos < n:
        if label[pos] in _BOOK_OPEN:
            end = pos + 1
            while end < n and label[end] != "\n" and label[end] not in _BOOK_CLOSE:
                end += 1
            if end < n and label[end] in _BOOK_CLOSE and end > pos + 1:
                found.append(label[pos + 1 : end])
                pos = end + 1
                continue
        pos += 1
    return found


def _strip_title_prefix(text: str) -> str:
    lower = text.lower()
    if lower.startswith("title"):
        rest = text[5:].lstrip()
    elif text.startswith("标题"):
        rest = text[2:].lstrip()
    else:
        return text
    if rest.startswith((":", "：")):
        return rest[1:].lstrip()
    return text


def _source_identity_candidates(label: str) -> list[str]:
    candidates: list[str] = []
    title = _split_first_connector(label)
    first = _strip_source_suffix(title.strip("《》「」『』 `"))
    if len(first) >= 2:
        candidates.append(first)
    for quoted in _extract_book_quoted(label):
        cleaned = _strip_source_suffix(quoted.strip(" `"))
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
            decorated = raw_line.lstrip(_HEADING_LEAD_STRIP).rstrip(_HEADING_TRAIL_STRIP)
            cleaned = _strip_title_prefix(decorated).strip().casefold()
            if not cleaned:
                continue
            if any(candidate.casefold() in cleaned for candidate in candidates):
                return True
    return False


def directory_references(text: str) -> set[str]:
    cleaned = _remove_urls(text)
    found: set[str] = set()
    pos = 0
    n = len(cleaned)
    while pos < n:
        if not (_is_word_char(cleaned[pos]) or cleaned[pos] in _DIR_TOKEN_EXTRA):
            pos += 1
            continue
        start = pos
        while pos < n and (_is_word_char(cleaned[pos]) or cleaned[pos] in _DIR_TOKEN_EXTRA):
            pos += 1
        end = pos
        if start > 0 and cleaned[start - 1] == ":":
            continue
        token = cleaned[start:end]
        if not token.endswith("/") or token.startswith("/"):
            continue
        segments = token[:-1].split("/")
        if segments and all(seg and all(_is_seg_char(ch) for ch in seg) for seg in segments):
            cand = token.lstrip("/")
            if cand and not cand.startswith("http"):
                found.add(cand)
    return found


def source_in_directories(source: str, directories: Collection[str]) -> bool:
    src = source.lstrip("/")
    return any(
        src.startswith(d.lstrip("/").rstrip("/") + "/")
        for d in directories
        if d and d.strip("/")
    )


def _has_broad_scope_hint(text: str) -> bool:
    if any(kw in text for kw in _BROAD_SCOPE_KEYWORDS):
        return True
    n = len(text)
    # 近\s*\d+\s*天
    pos = 0
    while (idx := text.find("近", pos)) >= 0:
        cur = idx + 1
        while cur < n and text[cur].isspace():
            cur += 1
        digits_start = cur
        while cur < n and text[cur].isascii() and text[cur].isdigit():
            cur += 1
        if cur > digits_start:
            while cur < n and text[cur].isspace():
                cur += 1
            if cur < n and text[cur] == "天":
                return True
        pos = idx + 1
    # git\s*log (case-insensitive)
    lower = text.lower()
    pos = 0
    while (idx := lower.find("git", pos)) >= 0:
        cur = idx + 3
        while cur < n and lower[cur].isspace():
            cur += 1
        if lower.startswith("log", cur):
            return True
        pos = idx + 1
    # 等(?:\)|）|$)
    pos = 0
    while (idx := text.find("等", pos)) >= 0:
        after = idx + 1
        if after == n or text[after] in ")）":
            return True
        pos = idx + 1
    return False


def is_broad_source_scope(label: str) -> bool:
    cleaned = label.strip()
    if not cleaned:
        return False
    return bool(directory_references(cleaned) or _has_broad_scope_hint(cleaned))
