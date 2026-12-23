"""Durable records for the local conversation workspace."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from .decision_models import ActiveTaskItem
from .graph_models import utc_now_iso

DEFAULT_SESSION_ID = "default"
_KEYWORD_BOUNDARY = re.compile(
    r"[\s，,、；;：:\"'“”‘’「」`]+|(?<=[A-Za-z])(?=[\u3400-\u9fff])|(?<=[\u3400-\u9fff])(?=[A-Za-z])",
)
_CJK = re.compile(r"[\u3400-\u9fff]")
_NUMBERED_REFERENCE = re.compile(r"第\s*\d+\s*[页条项步]")
_DATE_REFERENCE = re.compile(r"(?<!\d)\d{4}-\d{1,2}-\d{1,2}(?!\d)")
_GREETING = re.compile(r"(?:你好[呀啊]?|您好[呀啊]?|嗨|哈喽|谢谢[你啦]?|早安|晚安|hi|hello|hey|thanks)[！!。.?？\s]*", re.I)
_EMPTY_RECALL = re.compile(
    r"^(?:(?:很?抱歉|对不起|我这边|我这里|我|目前|暂时|刚才|当前会话|在(?:当前|本)会话(?:里|中)?)[，,。！!\s]*)*"
    r"(?:确实|实在|依然|还是|也|都)?(?:你指的是哪(?:项|个|一项|份)|"
    r"(?:(?:没有|没|未|无法)(?:能)?(?:查到|找到|看到|检索到|匹配到|检索|查阅)|(?:查|找|看|搜|检索)不到)"
    r"[^。！？!?\n]{0,40}(?:历史|记录|对话|上下文|刚才|刚刚|之前|此前|上次))",
)
_SYSTEM_FAILURE = re.compile(
    r"^(?:处理这条消息时遇到错误，请重试[。！!]?|[^。！？!?\n]{1,24}运行失败[。，,]\s*你可以让我再试一次[。！!]?)$",
)
_HISTORY_MISSING = re.compile(
    r"^(?:很?抱歉[，,。\s]*)?(?:我(?:这边|这里|目前|现在)?[，,\s]*)?(?:当前|目前|现在|好像|似乎|确实|实在)?"
    r"(?:没(?:有)?(?:看到|找到|收到|查到)|(?:看|找|查)不到|无法(?:查看|看到|访问|查到)|不记得)"
    r"[^。！？\n]{0,24}(?:之前|刚才|刚刚|前面|上面|历史|上一[轮条次]|先前|上文)"
    r"[^。！？\n]{0,24}(?:对话|内容|话题|上下文|记录|消息)|"
    r"^(?:sorry[, ]+)?i (?:can't|cannot|don't) (?:see|access|remember) (?:the |our |your )?"
    r"(?:previous|earlier|prior) (?:conversation|context|messages?)",
    re.IGNORECASE,
)
_PLAIN_WORD = re.compile(r"[a-z\u00c0-\u024f_]+")


def cjk_fts_tokens(text: str) -> list[str]:
    """Segment Chinese bigrams and alphanumeric words for SQLite FTS5."""
    tokens: list[str] = []
    for chunk in re.findall(r"[\u4e00-\u9fff]+|[^\W_\u4e00-\u9fff]+", text.lower()):
        if len(chunk) > 1 and "\u4e00" <= chunk[0] <= "\u9fff":
            tokens.extend(chunk[i : i + 2] for i in range(len(chunk) - 1))
        else:
            tokens.append(chunk)
    return tokens


def conversation_keywords(query: str) -> list[str]:
    """Split a recall query into literal terms, preserving identifier punctuation."""
    value = _NUMBERED_REFERENCE.sub(lambda match: "".join(match[0].split()), query.strip().casefold())
    terms = list(dict.fromkeys(filter(None, _KEYWORD_BOUNDARY.split(value))))
    return terms or ([value] if value else [])


def conversation_numbered_references(text: str) -> list[str]:
    return list(dict.fromkeys("".join(ref.split()) for ref in _NUMBERED_REFERENCE.findall(text)))


def _word_boundary_pattern(term: str) -> str:
    return rf"(?<![^\W\u3400-\u9fff]){re.escape(term)}(?![^\W\u3400-\u9fff])"


def conversation_literal_patterns(query: str) -> list[re.Pattern[str]]:
    """Preserve numbered references, dates and code/symbol identifiers after FTS lookup."""
    numbered = [rf"第\s*{ref[1:-1]}\s*{ref[-1]}" for ref in conversation_numbered_references(query)]
    dates = set(_DATE_REFERENCE.findall(query))
    terms = [
        term for term in conversation_keywords(query)
        if not _CJK.search(term) and not _PLAIN_WORD.fullmatch(term)
    ]
    terms.extend(date for date in dates if date not in terms)
    bounded = (_word_boundary_pattern(term) for term in terms)
    return [re.compile(pattern) for pattern in dict.fromkeys([*numbered, *bounded])]


def conversation_word_patterns(query: str) -> list[re.Pattern[str]]:
    """Whole-word patterns for plain Latin/underscore query terms."""
    words = [
        term for term in conversation_keywords(query)
        if not _CJK.search(term) and _PLAIN_WORD.fullmatch(term)
    ]
    return [re.compile(_word_boundary_pattern(word)) for word in dict.fromkeys(words)]


def missing_history_prefix(text: str) -> str | None:
    if match := _HISTORY_MISSING.match(text.strip()):
        return match[0]
    return None


def is_substantive_exchange(user_text: str, reply_text: str) -> bool:
    """Identify answered exchanges worth recalling without task evidence."""
    reply = reply_text.strip()
    return bool(
        reply and not _GREETING.fullmatch(user_text.strip()) and not _GREETING.fullmatch(reply)
        and not _EMPTY_RECALL.match(reply) and not _SYSTEM_FAILURE.match(reply) and not missing_history_prefix(reply)
    )


@dataclass(slots=True)
class ChatSession:
    session_id: str
    title: str
    created_at: str
    updated_at: str
    pending_approvals: int = 0
    pinned: bool = False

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
