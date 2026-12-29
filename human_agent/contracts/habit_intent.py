"""Recognize explicitly authorized preference edits in the user's message."""

from __future__ import annotations

_FORGET_CN_PREFIXES = ("从现在起", "麻烦", "帮我", "给我", "以后", "请")
_FORGET_DIRECT_VERBS = (
    "不再使用", "不再沿用", "不再记住", "不要再用", "不要再记住",
    "忘掉", "忘记", "停用", "移除",
)
_FORGET_TARGET_NOUNS = ("规则", "习惯", "偏好", "记忆")
_FORGET_BA_VERBS = ("忘掉", "停用", "移除")

_TEACH_CN_PREFIXES = ("麻烦", "帮我", "给我", "请", "你")
_TEACH_CN_VERBS = ("记录这个偏好", "长期记下", "记住", "记下", "规定")
_FUTURE_PREFIXES = ("从现在起", "以后", "今后")
_FUTURE_RULE_CUES = ("改成", "改为", "一律", "统一", "必须", "沿用", "都用", "都按", "按")
_TEACHING_QUESTION_PREFIXES = ("了没有", "了吗", "没有", "过吗", "吗", "么", "没")

_CN_CONNECTORS = ("另外", "然后", "同时", "并且", "再", "并", "也")
_CN_SEQ_CONNECTORS = ("另外", "帮我", "然后", "再", "请")
_CN_POLITE_REQUEST = ("请你", "帮我", "给我", "请")
_CN_ACTION_VERBS = ("运行", "执行", "生成", "整理", "查找", "查看", "写入", "派单", "处理")
_EN_CONNECTORS = ("and please", "then", "also")
_EN_ACTION_VERBS = ("execute", "create", "write", "find", "run")

_UNRESOLVED_RULES: frozenset[str] = frozenset(
    {
        f"{demo}{cl}{noun}"
        for demo in ("这", "那")
        for cl in ("", "个", "条", "项", "种", "一条")
        for noun in ("", "格式", "习惯", "规则", "偏好", "写法", "要求")
    }
    | {
        f"{demo}{suffix}"
        for demo in ("this", "that")
        for suffix in ("", " format", " rule", " preference")
    }
)


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _strip_cn_prefixes(text: str, prefixes: tuple[str, ...]) -> str:
    pos = 0
    n = len(text)
    while pos < n:
        matched = False
        for prefix in prefixes:
            if text.startswith(prefix, pos):
                pos += len(prefix)
                while pos < n and (text[pos] in "，," or text[pos].isspace()):
                    pos += 1
                matched = True
                break
        if not matched:
            break
    return text[pos:]


def _match_en_phrase_prefix(text: str, phrases: tuple[str, ...]) -> tuple[bool, str]:
    pos = 0
    n = len(text)
    if text[pos : pos + 6].lower() == "please":
        after_please = pos + 6
        if after_please < n and text[after_please].isspace():
            while after_please < n and text[after_please].isspace():
                after_please += 1
            pos = after_please
    for phrase in phrases:
        end = pos + len(phrase)
        if end <= n and text[pos:end].lower() == phrase:
            if end == n or not _is_word_char(text[end]):
                return True, text[end:]
    return False, text


def _strip_teaching_prefix(text: str) -> tuple[bool, str]:
    rem = _strip_cn_prefixes(text, _TEACH_CN_PREFIXES)
    for verb in _TEACH_CN_VERBS:
        if rem.startswith(verb):
            return True, rem[len(verb) :]
    return _match_en_phrase_prefix(text, ("make it a rule", "remember"))


def _is_teaching_question(text: str) -> bool:
    for prefix in _TEACHING_QUESTION_PREFIXES:
        if text.startswith(prefix):
            rest = text[len(prefix) :]
            if not rest or rest[0] in "？?。！!" or rest[0].isspace():
                return True
    return False


def _skip_ws(text: str, pos: int) -> int:
    n = len(text)
    while pos < n and text[pos].isspace():
        pos += 1
    return pos


def _matches_next_action_at(body: str, pos: int) -> bool:
    n = len(body)
    ch = body[pos]
    if ch in "。；;\n":
        cur = _skip_ws(body, pos + 1)
        count = 0
        while cur < n:
            matched = False
            for token in _CN_SEQ_CONNECTORS:
                if body.startswith(token, cur):
                    cur = _skip_ws(body, cur + len(token))
                    count += 1
                    matched = True
                    break
            if not matched:
                break
        if count > 0 and any(body.startswith(verb, cur) for verb in _CN_ACTION_VERBS):
            return True
    if ch in "，,":
        cur = _skip_ws(body, pos + 1)
        for conn in _CN_CONNECTORS:
            if body.startswith(conn, cur):
                cur = _skip_ws(body, cur + len(conn))
                break
        for req in _CN_POLITE_REQUEST:
            if body.startswith(req, cur):
                cur = _skip_ws(body, cur + len(req))
                if any(body.startswith(verb, cur) for verb in _CN_ACTION_VERBS):
                    return True
                break
    if ch in ".;":
        cur = _skip_ws(body, pos + 1)
        for conn in _EN_CONNECTORS:
            end_conn = cur + len(conn)
            if end_conn < n and body[cur:end_conn].lower() == conn and body[end_conn].isspace():
                after = _skip_ws(body, end_conn)
                for verb in _EN_ACTION_VERBS:
                    end_verb = after + len(verb)
                    if end_verb <= n and body[after:end_verb].lower() == verb:
                        if end_verb == n or not _is_word_char(body[end_verb]):
                            return True
                break
    return False


def _split_before_next_action(body: str) -> str:
    for idx, ch in enumerate(body):
        if ch in "。；;\n，,." and _matches_next_action_at(body, idx):
            return body[:idx]
    return body


def _first_clause(text: str) -> str:
    for idx, ch in enumerate(text):
        if ch in "，,。；;\n":
            return text[:idx].strip()
    return text.strip()


def is_forget_request(text: str) -> bool:
    s = text.strip()
    if not s:
        return False
    if _match_en_phrase_prefix(s, ("stop remembering", "stop using", "forget"))[0]:
        return True
    rem = _strip_cn_prefixes(s, _FORGET_CN_PREFIXES)
    if rem.startswith(_FORGET_DIRECT_VERBS):
        return True
    if rem.startswith(("删除", "取消")):
        line = rem[2:].split("\n", 1)[0]
        return any(0 <= line.find(noun) <= 50 for noun in _FORGET_TARGET_NOUNS)
    if rem.startswith("把"):
        seg = rem[1:].split("\n", 1)[0].split("。", 1)[0]
        return any(1 <= seg.find(verb) <= 60 for verb in _FORGET_BA_VERBS)
    return False


def is_remember_request(text: str) -> bool:
    s = text.strip()
    if not s or is_forget_request(s):
        return False
    matched_teach, after_teach = _strip_teaching_prefix(s)
    if matched_teach:
        return not _is_teaching_question(after_teach.strip())
    matched_future = _match_en_phrase_prefix(s, ("from now on",))[0]
    if not matched_future:
        for prefix in _FUTURE_PREFIXES:
            if s.startswith(prefix):
                rest = s[len(prefix) :]
                end = len(rest)
                for stop in "。？?\n":
                    pos = rest.find(stop)
                    if 0 <= pos < end:
                        end = pos
                seg = rest[:end]
                if any(0 <= seg.find(cue) <= 45 for cue in _FUTURE_RULE_CUES):
                    matched_future = True
                break
    return matched_future and not _is_teaching_question(s)


def explicit_habit_rule(text: str) -> str | None:
    if not is_remember_request(text):
        return None
    _, body = _strip_teaching_prefix(text.strip())
    rule = _split_before_next_action(body).strip(" ：:，,。;；!！\r\n\t")
    lead_clause = _first_clause(rule)
    return rule if rule and lead_clause.casefold() not in _UNRESOLVED_RULES else None
