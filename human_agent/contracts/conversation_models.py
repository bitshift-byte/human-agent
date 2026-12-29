"""Durable records for the local conversation workspace."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from .decision_models import ActiveTaskItem
from .graph_models import utc_now_iso

DEFAULT_SESSION_ID = "default"
_KEYWORD_SEPS = frozenset("，,、；;：:\"'“”‘’「」`")
_NUMBERED_UNITS = frozenset("页条项步")
_GREETINGS = frozenset({
    "你好", "你好呀", "你好啊", "您好", "您好呀", "您好啊", "嗨", "哈喽",
    "谢谢", "谢谢你", "谢谢啦", "早安", "晚安", "hi", "hello", "hey", "thanks",
})
_GREETING_TAIL = frozenset("！!。.?？")
_EMPTY_RECALL_PREFIXES = (
    "在当前会话里", "在当前会话中", "在当前会话", "在本会话里", "在本会话中", "在本会话",
    "当前会话", "很抱歉", "对不起", "我这边", "我这里", "抱歉", "目前", "暂时", "刚才", "我",
)
_EMPTY_RECALL_ADV = ("确实", "实在", "依然", "还是", "也", "都")
_EMPTY_RECALL_WHICH = ("你指的是哪一项", "你指的是哪项", "你指的是哪个", "你指的是哪份")
_EMPTY_RECALL_VERBS = tuple(
    sorted(
        {
            f"{neg}{opt}{verb}"
            for neg in ("没有", "没", "未", "无法")
            for opt in ("能", "")
            for verb in ("检索到", "匹配到", "查到", "找到", "看到", "检索", "查阅")
        }
        | {"检索不到", "查不到", "找不到", "看不到", "搜不到"},
        key=len,
        reverse=True,
    )
)
_EMPTY_RECALL_NOUNS = ("历史", "记录", "对话", "上下文", "刚才", "刚刚", "之前", "此前", "上次")
_HISTORY_MODIFIERS = ("当前", "目前", "现在", "好像", "似乎", "确实", "实在")
_HISTORY_VERBS = (
    "没有看到", "没有找到", "没有收到", "没有查到",
    "无法查看", "无法看到", "无法访问", "无法查到",
    "没看到", "没找到", "没收到", "没查到",
    "看不到", "找不到", "查不到", "不记得",
)
_HISTORY_TIME = ("上一轮", "上一条", "上一次", "之前", "刚才", "刚刚", "前面", "上面", "历史", "先前", "上文")
_HISTORY_NOUNS = ("上下文", "对话", "内容", "话题", "记录", "消息")
_EN_CANT = ("cannot", "can't", "don't")
_EN_SEE = ("remember", "access", "see")
_EN_DET = ("the ", "our ", "your ", "")
_EN_PREV = ("previous", "earlier", "prior")
_EN_CONV = ("conversation", "messages", "message", "context")
_SYSTEM_FAILURE_EXACT = frozenset({
    "处理这条消息时遇到错误，请重试",
    "处理这条消息时遇到错误，请重试。",
    "处理这条消息时遇到错误，请重试！",
    "处理这条消息时遇到错误，请重试!",
})


def _is_cjk(ch: str) -> bool:
    return "\u3400" <= ch <= "\u9fff"


def _is_ascii_alpha(ch: str) -> bool:
    return ("a" <= ch <= "z") or ("A" <= ch <= "Z")


def _is_non_cjk_word_char(ch: str) -> bool:
    return (ch.isalnum() or ch == "_") and not _is_cjk(ch)


def _is_plain_word(term: str) -> bool:
    return bool(term) and all(
        ("a" <= ch <= "z") or ("\u00c0" <= ch <= "\u024f") or ch == "_"
        for ch in term
    )


def _has_cjk(term: str) -> bool:
    return any(_is_cjk(ch) for ch in term)


@dataclass(frozen=True, slots=True)
class TextMatcher:
    """Zero-regex literal/boundary/numbered-reference text matcher."""

    kind: Literal["word_boundary", "numbered_ref"]
    term: str
    unit: str = ""

    def search(self, text: str) -> str | None:
        if self.kind == "numbered_ref":
            n = len(text)
            start = 0
            while True:
                idx = text.find("第", start)
                if idx < 0:
                    return None
                pos = idx + 1
                while pos < n and text[pos].isspace():
                    pos += 1
                if text.startswith(self.term, pos):
                    end = pos + len(self.term)
                    while end < n and text[end].isspace():
                        end += 1
                    if end < n and text[end] == self.unit:
                        return text[idx : end + 1]
                start = idx + 1

        needle = self.term
        needle_len = len(needle)
        if not needle_len:
            return ""
        n = len(text)
        start = 0
        while True:
            idx = text.find(needle, start)
            if idx < 0:
                return None
            left_ok = idx == 0 or not _is_non_cjk_word_char(text[idx - 1])
            end = idx + needle_len
            right_ok = end == n or not _is_non_cjk_word_char(text[end])
            if left_ok and right_ok:
                return needle
            start = idx + 1


def _find_numbered_spans(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "第":
            pos = i + 1
            while pos < n and text[pos].isspace():
                pos += 1
            d_start = pos
            while pos < n and text[pos].isdecimal():
                pos += 1
            d_end = pos
            if d_end > d_start:
                while pos < n and text[pos].isspace():
                    pos += 1
                if pos < n and text[pos] in _NUMBERED_UNITS:
                    spans.append((i, pos + 1, f"第{text[d_start:d_end]}{text[pos]}"))
                    i = pos + 1
                    continue
        i += 1
    return spans


def _find_date_references(text: str) -> list[str]:
    dates: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i].isdecimal() and (i == 0 or not text[i - 1].isdecimal()):
            if i + 4 <= n and text[i : i + 4].isdecimal() and i + 4 < n and text[i + 4] == "-":
                pos = i + 5
                m_start = pos
                while pos < n and pos - m_start < 2 and text[pos].isdecimal():
                    pos += 1
                m_len = pos - m_start
                if m_len in (1, 2) and pos < n and text[pos] == "-":
                    pos += 1
                    d_start = pos
                    while pos < n and pos - d_start < 2 and text[pos].isdecimal():
                        pos += 1
                    d_len = pos - d_start
                    if d_len in (1, 2) and (pos == n or not text[pos].isdecimal()):
                        dates.append(text[i:pos])
                        i = pos
                        continue
        i += 1
    return dates


def cjk_fts_tokens(text: str) -> list[str]:
    """Segment Chinese bigrams and alphanumeric words for SQLite FTS5."""
    lower = text.lower()
    tokens: list[str] = []
    n = len(lower)
    i = 0
    while i < n:
        ch = lower[i]
        if "\u4e00" <= ch <= "\u9fff":
            j = i + 1
            while j < n and "\u4e00" <= lower[j] <= "\u9fff":
                j += 1
            chunk = lower[i:j]
            if len(chunk) > 1:
                tokens.extend(chunk[k : k + 2] for k in range(len(chunk) - 1))
            else:
                tokens.append(chunk)
            i = j
        elif ch.isalnum():
            j = i + 1
            while j < n and lower[j].isalnum() and not ("\u4e00" <= lower[j] <= "\u9fff"):
                j += 1
            tokens.append(lower[i:j])
            i = j
        else:
            i += 1
    return tokens


def conversation_keywords(query: str) -> list[str]:
    """Split a recall query into literal terms, preserving identifier punctuation."""
    folded = query.strip().casefold()
    spans = _find_numbered_spans(folded)
    if spans:
        parts: list[str] = []
        cursor = 0
        for start, end, compact in spans:
            parts.append(folded[cursor:start])
            parts.append(compact)
            cursor = end
        parts.append(folded[cursor:])
        value = "".join(parts)
    else:
        value = folded

    terms_raw: list[str] = []
    buf: list[str] = []
    for ch in value:
        if ch.isspace() or ch in _KEYWORD_SEPS:
            if buf:
                terms_raw.append("".join(buf))
                buf.clear()
            continue
        if buf:
            prev = buf[-1]
            if (_is_ascii_alpha(prev) and _is_cjk(ch)) or (_is_cjk(prev) and _is_ascii_alpha(ch)):
                terms_raw.append("".join(buf))
                buf.clear()
        buf.append(ch)
    if buf:
        terms_raw.append("".join(buf))

    terms = list(dict.fromkeys(terms_raw))
    return terms or ([value] if value else [])


def conversation_numbered_references(text: str) -> list[str]:
    return list(dict.fromkeys(compact for _, _, compact in _find_numbered_spans(text)))


def conversation_literal_patterns(query: str) -> list[TextMatcher]:
    """Preserve numbered references, dates and code/symbol identifiers after FTS lookup."""
    numbered = [
        TextMatcher("numbered_ref", ref[1:-1], ref[-1])
        for ref in conversation_numbered_references(query)
    ]
    dates = set(_find_date_references(query))
    terms = [
        term for term in conversation_keywords(query)
        if not _has_cjk(term) and not _is_plain_word(term)
    ]
    terms.extend(date for date in dates if date not in terms)
    bounded = (TextMatcher("word_boundary", term) for term in terms)
    return list(dict.fromkeys([*numbered, *bounded]))


def conversation_word_patterns(query: str) -> list[TextMatcher]:
    """Whole-word matchers for plain Latin/underscore query terms."""
    words = [
        term for term in conversation_keywords(query)
        if not _has_cjk(term) and _is_plain_word(term)
    ]
    return list(dict.fromkeys(TextMatcher("word_boundary", word) for word in words))


def _is_greeting(text: str) -> bool:
    s = text.strip()
    while s and (s[-1] in _GREETING_TAIL or s[-1].isspace()):
        s = s[:-1]
    return s.casefold() in _GREETINGS


def _matches_empty_recall(text: str) -> bool:
    pos = 0
    n = len(text)
    while pos < n:
        matched = False
        for prefix in _EMPTY_RECALL_PREFIXES:
            if text.startswith(prefix, pos):
                pos += len(prefix)
                while pos < n and (text[pos] in "，,。！!" or text[pos].isspace()):
                    pos += 1
                matched = True
                break
        if not matched:
            break
    for adv in _EMPTY_RECALL_ADV:
        if text.startswith(adv, pos):
            pos += len(adv)
            break
    if text.startswith(_EMPTY_RECALL_WHICH, pos):
        return True
    for verb in _EMPTY_RECALL_VERBS:
        if text.startswith(verb, pos):
            rest = text[pos + len(verb) :]
            stop = len(rest)
            for mark in "。！？!?\n":
                idx = rest.find(mark)
                if 0 <= idx < stop:
                    stop = idx
            seg = rest[:stop]
            return any(0 <= seg.find(noun) <= 40 for noun in _EMPTY_RECALL_NOUNS)
    return False


def _matches_system_failure(text: str) -> bool:
    if text in _SYSTEM_FAILURE_EXACT:
        return True
    idx = text.find("运行失败")
    if 1 <= idx <= 24 and not any(ch in "。！？!?\n" for ch in text[:idx]):
        pos = idx + 4
        if pos < len(text) and text[pos] in "。，,":
            pos += 1
            while pos < len(text) and text[pos].isspace():
                pos += 1
            tail = text[pos:]
            return tail in {
                "你可以让我再试一次",
                "你可以让我再试一次。",
                "你可以让我再试一次！",
                "你可以让我再试一次!",
            }
    return False


def missing_history_prefix(text: str) -> str | None:
    s = text.strip()
    if not s:
        return None
    n = len(s)

    # English branch (case-insensitive)
    en_pos = 0
    if s[:5].lower() == "sorry":
        en_pos = 5
        while en_pos < n and s[en_pos] in ", ":
            en_pos += 1
    if s[en_pos : en_pos + 2].lower() == "i ":
        cur = en_pos + 2
        for cant in _EN_CANT:
            if s[cur : cur + len(cant)].lower() == cant and cur + len(cant) < n and s[cur + len(cant)] == " ":
                c2 = cur + len(cant) + 1
                for see in _EN_SEE:
                    if s[c2 : c2 + len(see)].lower() == see and c2 + len(see) < n and s[c2 + len(see)] == " ":
                        c3 = c2 + len(see) + 1
                        for det in _EN_DET:
                            if det and s[c3 : c3 + len(det)].lower() == det:
                                c3 += len(det)
                                break
                        for prev in _EN_PREV:
                            if s[c3 : c3 + len(prev)].lower() == prev and c3 + len(prev) < n and s[c3 + len(prev)] == " ":
                                c4 = c3 + len(prev) + 1
                                for conv in _EN_CONV:
                                    if s[c4 : c4 + len(conv)].lower() == conv:
                                        return s[: c4 + len(conv)]
                                break
                        break
                break

    # Chinese branch
    pos = 0
    if s.startswith("很抱歉"):
        pos = 3
        while pos < n and (s[pos] in "，,。" or s[pos].isspace()):
            pos += 1
    elif s.startswith("抱歉"):
        pos = 2
        while pos < n and (s[pos] in "，,。" or s[pos].isspace()):
            pos += 1
    for who in ("我这边", "我这里", "我目前", "我现在", "我"):
        if s.startswith(who, pos):
            pos += len(who)
            while pos < n and (s[pos] in "，," or s[pos].isspace()):
                pos += 1
            break
    for mod in _HISTORY_MODIFIERS:
        if s.startswith(mod, pos):
            pos += len(mod)
            break
    for verb in _HISTORY_VERBS:
        if s.startswith(verb, pos):
            after_verb = pos + len(verb)
            stop1 = n
            for mark in "。！？\n":
                idx = s.find(mark, after_verb)
                if 0 <= idx < stop1:
                    stop1 = idx
            seg1 = s[after_verb:stop1]
            for time_word in _HISTORY_TIME:
                t_idx = seg1.find(time_word)
                if 0 <= t_idx <= 24:
                    after_time = after_verb + t_idx + len(time_word)
                    stop2 = stop1
                    seg2 = s[after_time:stop2]
                    for noun in _HISTORY_NOUNS:
                        n_idx = seg2.find(noun)
                        if 0 <= n_idx <= 24:
                            return s[: after_time + n_idx + len(noun)]
            break
    return None


def is_substantive_exchange(user_text: str, reply_text: str) -> bool:
    """Identify answered exchanges worth recalling without task evidence."""
    reply = reply_text.strip()
    return bool(
        reply and not _is_greeting(user_text) and not _is_greeting(reply)
        and not _matches_empty_recall(reply) and not _matches_system_failure(reply) and not missing_history_prefix(reply)
    )


@dataclass(slots=True)
class ChatSession:
    session_id: str
    title: str
    created_at: str
    updated_at: str
    pending_approvals: int = 0
    pinned: bool = False
    workspace_root: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ChatReply:
    event_id: str
    text: str
    created_at: str
    lamp: str
    task_id: str | None = None
    approval_id: str | None = None
    # Set on the line shown when a task starts, which is not an answer worth recalling.
    dispatched_task_id: str | None = None
    trace_id: str = ""
    span_id: str = ""


@dataclass(slots=True)
class ChatApproval:
    task_id: str
    organ_name: str
    user_request: str
    instruction: str
    reason: str
    created_at: str
    parent_task_id: str | None = None
    status: Literal["pending", "approved", "rejected", "interrupted"] = "pending"
    matched_rule: str = ""
    approval_kind: Literal["generic", "merge", "git_baseline", "peer", "command"] = "generic"
    allow_session_grant: bool = False
    decision_feedback: str | None = None
    grant_scope: Literal["once", "session_rule"] | None = None
    resolved_at: str | None = None
    trace_id: str = ""
    span_id: str = ""


@dataclass(slots=True)
class ChatTurn:
    session_id: str
    request_id: str
    user_text: str
    created_at: str = field(default_factory=utc_now_iso)
    sequence: int = 0
    status: Literal["pending", "replied", "failed", "interrupted"] = "pending"
    error: str | None = None
    activation: dict[str, Any] | None = None
    replies: list[ChatReply] = field(default_factory=list)
    tasks: list[ActiveTaskItem] = field(default_factory=list)
    approvals: list[ChatApproval] = field(default_factory=list)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    thinking_text: str = ""
    trace_id: str = ""
    root_span_id: str = ""

    @property
    def effective_text(self) -> str:
        if not self.attachments:
            return self.user_text
        files = "\n".join(f"- {item['name']} ({item['rel_path']})" for item in self.attachments)
        return f"{self.user_text}\n\n[附带文件]\n{files}"

    @property
    def pending_approvals(self) -> int:
        return sum(approval.status == "pending" for approval in self.approvals)

    @property
    def incomplete(self) -> bool:
        return self.status == "pending" or bool(self.pending_approvals) or any(
            task.status in ("running", "held") for task in self.tasks
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ChatTurn:
        for obsolete in ("topic_id", "topic_anchor", "used_edges"):
            raw.pop(obsolete, None)
        return cls(**{
            **raw,
            "replies": [ChatReply(**item) for item in raw["replies"]],
            "tasks": [ActiveTaskItem(**item) for item in raw["tasks"]],
            "approvals": [ChatApproval(**item) for item in raw["approvals"]],
        })
