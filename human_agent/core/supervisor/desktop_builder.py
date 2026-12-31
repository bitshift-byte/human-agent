"""Minimalist 4-item desktop assembler (clears stale context before every turn)."""

from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import asdict, replace
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Any
from uuid import uuid4

from human_agent.contracts import (
    ActivatedNode,
    ActiveTaskItem,
    DesktopSnapshot,
    NeuronType,
    PeerCandidate,
    RecalledContextItem,
    RecallRequest,
    TopicRouteDecision,
    TopicSummary,
    conversation_keywords,
    is_substantive_exchange,
)
from human_agent.ports import OrganPlugin

DEFAULT_BASELINE_RULES = (
    "用自然、简洁的语言回复：先给核心结论，需要补充信息时只问具体缺什么。"
    "涉及工作区文件、代码修改或命令执行时交给专员处理；未验证的事实不臆测，记住用户明确提出的长期偏好。"
)
_GREETING_WORDS = frozenset({"你好", "您好", "嗨", "hi", "hello"})
_TOPIC_SWITCH_PREFIXES = ("换个话题", "说件别的", "另一个问题", "另外我想问", "new topic", "another question")
_GOAL_CHANGE_TERMS = ("改成", "改为", "修改目标", "换个目标", "重新开始", "不做了", "算了")
_MATERIAL_PREFIXES = ("在", "路径", "文件在", "原文", "以下是", "补充材料")
_FOLLOWUP_PREFIXES = (
    "继续", "刚才", "刚刚", "前面", "上面", "上次", "按之前", "沿用",
    "这里", "这个", "那个", "它", "再", "那", "同样", "详细", "展开", "解释详细",
    "对，", "对,", "对。", "不对", "yes", "no", "that", "same", "continue",
)
_FOLLOWUP_CONTAINS = (
    "刚才", "刚刚", "详细一点", "展开说说", "解释详细", "画图", "html 图", "html图",
    "举个例子", "具体说说", "怎么理解", "忘记了吗", "忘了吗",
)
_MAX_TOPICS = 12
_MAX_RECALLED_NOTES = 3
_MAX_RECALLED_CHARS = 600
_MAX_RECALLED_ARTIFACTS = 5


def _is_greeting(text: str) -> bool:
    return text.strip().rstrip("！!。.?？ \t\n").casefold() in _GREETING_WORDS


def _is_topic_switch(text: str) -> bool:
    lowered = text.strip().casefold()
    return any(lowered.startswith(prefix) for prefix in _TOPIC_SWITCH_PREFIXES)


def _is_followup(text: str) -> bool:
    cleaned = text.strip()
    if not cleaned:
        return False
    lowered = cleaned.casefold()
    for prefix in _FOLLOWUP_PREFIXES:
        if lowered.startswith(prefix):
            if prefix.isascii():
                end = len(prefix)
                if end == len(lowered) or not lowered[end].isalnum():
                    return True
            else:
                return True
    if any(cue in lowered for cue in _FOLLOWUP_CONTAINS):
        return True
    if "画" in cleaned and "图" in cleaned[cleaned.find("画") + 1:cleaned.find("画") + 26]:
        return True
    return False


def _has_goal_change(text: str) -> bool:
    return any(term in text for term in _GOAL_CHANGE_TERMS)


def _looks_like_material_followup(text: str) -> bool:
    cleaned = text.strip()
    if not cleaned:
        return False
    lowered = cleaned.casefold()
    if "http://" in lowered or "https://" in lowered:
        return True
    if any(cleaned.startswith(prefix) for prefix in _MATERIAL_PREFIXES):
        return True
    for token in cleaned.split():
        stem, dot, ext = token.strip("()[]<>\"'`,，。；;：:").rpartition(".")
        if dot and stem and 2 <= len(ext) <= 5 and ext.isascii() and ext.isalpha():
            return True
    return False


def _one_line(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit]


def _recall_rows(history: deque[dict[str, str]]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    by_request: dict[str, dict[str, str]] = {}
    legacy_row = None
    for message in history:
        content = message["content"].strip()
        if not content:
            continue
        request_id = message.get("request_id")
        is_user = message["role"] == "user"
        row = by_request.get(request_id) if request_id else legacy_row
        if row is None or (is_user and not request_id):
            row = {"user_text": "", "assistant_reply_summary": ""}
            rows.append(row)
            if request_id:
                by_request[request_id] = row
                row["request_id"] = request_id
        legacy_row = None if request_id else row
        if is_user:
            row["user_text"] = content
        else:
            row["assistant_reply_summary"] = "\n".join(filter(None, (row["assistant_reply_summary"], content)))
        row["recorded_at"] = message.get("recorded_at", "")
    return [row for row in rows if is_substantive_exchange(row["user_text"], row["assistant_reply_summary"])]


class DesktopBuilder:
    """Assembles the clean 4-item thinking desk on each turn with strict sliding window cap."""

    def __init__(self, baseline_rules: str = DEFAULT_BASELINE_RULES, max_recent_turns: int = 4) -> None:
        self._baseline_rules = baseline_rules
        self._max_messages = max_recent_turns * 2
        self._topics: OrderedDict[str, deque[dict[str, str]]] = OrderedDict()
        self._topic_meta: dict[str, dict[str, str]] = {}
        self._recalled_notes: dict[str, deque[RecalledContextItem]] = {}
        self._anchored_topics: OrderedDict[str, str] = OrderedDict()
        self._topic = ""
        self._needs_input_topic: str | None = None

    def note_missing_input(self, topic_id: str) -> None:
        self._needs_input_topic = topic_id

    def forget_source(self, session_id: str) -> None:
        for notes in self._recalled_notes.values():
            for note in tuple(notes):
                if note.source_session_id == session_id:
                    notes.remove(note)

    def purge_recalled_matching(self, text: str) -> int:
        """Remove pinned recalled notes matching a revoked or replaced rule/fact."""
        needle = " ".join(text.split()).strip().casefold()
        if len(needle) < 4:
            return 0
        removed = 0
        for notes in self._recalled_notes.values():
            for note in tuple(notes):
                summary = " ".join(note.summary.split()).strip().casefold()
                label = " ".join(note.label.split()).strip().casefold()
                if (
                    needle in summary
                    or needle in label
                    or (len(summary) >= 6 and summary in needle)
                ):
                    notes.remove(note)
                    removed += 1
        return removed

    def export_state(self) -> dict[str, Any]:
        return {
            "topic": self._topic,
            "needs_input_topic": self._needs_input_topic,
            "topics": [(topic, list(history)) for topic, history in self._topics.items()],
            "topic_meta": {tid: dict(meta) for tid, meta in self._topic_meta.items() if tid in self._topics},
            "recalled_notes": {tid: [asdict(item) for item in items] for tid, items in self._recalled_notes.items()},
            "anchors": list(self._anchored_topics.items()),
        }

    def restore_state(self, state: dict[str, Any]) -> None:
        has_blank = any(topic == "" for topic, _ in state["topics"]) or state["topic"] == ""
        def _norm(tid: str | None) -> str | None:
            if tid is None:
                return None
            return "topic_legacy" if (has_blank and tid == "") else tid

        self._topic = _norm(state["topic"]) or ""
        self._needs_input_topic = _norm(state["needs_input_topic"])
        self._topics = OrderedDict(
            (_norm(topic) or "topic_legacy", deque(history, maxlen=self._max_messages))
            for topic, history in state["topics"]
        )
        raw_meta = state.get("topic_meta", {})
        self._topic_meta = {
            (_norm(tid) or "topic_legacy"): {"topic": str(meta.get("topic", "")), "goal": str(meta.get("goal", ""))}
            for tid, meta in raw_meta.items()
            if isinstance(meta, dict)
        }
        self._anchored_topics = OrderedDict(
            (concept, _norm(tid) or "topic_legacy") for concept, tid in state["anchors"]
        )
        self._recalled_notes = {}
        for tid, items in state.get("recalled_notes", {}).items():
            key = _norm(tid) or "topic_legacy"
            if key in self._topics:
                self._recalled_notes[key] = deque((
                    replace(RecalledContextItem(**item), source_topic_id=_norm(item["source_topic_id"]),
                            summary=item["summary"][:_MAX_RECALLED_CHARS],
                            artifact_paths=item.get("artifact_paths", [])[:_MAX_RECALLED_ARTIFACTS])
                    for item in items[-_MAX_RECALLED_NOTES:]
                ), maxlen=_MAX_RECALLED_NOTES)

    def switch_to_topic(self, topic_id: str) -> bool:
        if topic_id not in self._topics:
            return False
        previous = self._topic
        if previous not in self._topics:
            self._topic_meta.pop(previous, None)
            for concept, target in self._anchored_topics.items():
                if target == previous:
                    self._anchored_topics[concept] = topic_id
        self._topic = topic_id
        self._topics.move_to_end(topic_id)
        return True

    def _touch_topic(self, topic_id: str) -> deque[dict[str, str]]:
        history = self._topics.setdefault(topic_id, deque(maxlen=self._max_messages))
        self._topics.move_to_end(topic_id)
        if len(self._topics) > _MAX_TOPICS:
            evicted = next(tid for tid in self._topics if tid not in (self._topic, topic_id))
            del self._topics[evicted]
            self._topic_meta.pop(evicted, None)
            self._recalled_notes.pop(evicted, None)
        return history

    def pin_recalled_note(
        self,
        item: RecalledContextItem,
        *,
        topic_id: str | None = None,
        max_chars: int = _MAX_RECALLED_CHARS,
    ) -> None:
        key = self._topic if topic_id is None else topic_id
        if not key or (key != self._topic and key not in self._topics):
            return
        self._touch_topic(key)
        notes = self._recalled_notes.setdefault(key, deque(maxlen=_MAX_RECALLED_NOTES))
        item = replace(
            item, label=_one_line(item.label, 32), summary=item.summary[:max(1, max_chars)],
            artifact_paths=list(dict.fromkeys(item.artifact_paths))[:_MAX_RECALLED_ARTIFACTS],
        )
        for previous in notes:
            if (previous.source_session_id, previous.source_topic_id, previous.label) == (
                item.source_session_id, item.source_topic_id, item.label,
            ):
                notes.remove(previous)
                break
        notes.append(item)

    def append_turn(
        self, role: str, content: str, *, topic_id: str | None = None, request_id: str | None = None,
    ) -> None:
        key = self._topic if topic_id is None else topic_id
        history = self._touch_topic(key)
        turn = {
            "role": role, "content": content[:2400],
            "recorded_at": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
        }
        if request_id:
            turn["request_id"] = request_id
        history.append(turn)
        if role == "assistant" and len(content.strip()) >= 24:
            meta = self._topic_meta.setdefault(key, {"topic": "", "goal": ""})
            if not meta["topic"]:
                first_line = content.strip().splitlines()[0].strip("#* 《》")
                meta["topic"] = _one_line(first_line or content, 24)

    def recall_local(self, request: RecallRequest) -> tuple[str | None, list[dict[str, str]], str]:
        limit = max(1, min(request.recent_n, 6))
        query = (request.query or "").strip().casefold()
        terms = conversation_keywords(query)
        label = "会话近期记录"
        # The active bucket is the same bounded window already on the desktop.
        buckets = {
            tid: _recall_rows(history) for tid, history in reversed(self._topics.items())
            if request.topic_id is not None or tid != self._topic
        }
        ordered = sorted(
            ((tid, row) for tid, rows in buckets.items() for row in reversed(rows)),
            key=lambda item: item[1]["recorded_at"], reverse=True,
        )

        def relevance(row: dict[str, str], title: str = "") -> int:
            user = row["user_text"].casefold()
            answer = row["assistant_reply_summary"].casefold()
            if all(term in user or term in answer for term in terms):
                return 2 + (query in user) + (query in answer)
            return int(bool(title) and all(term in user or term in answer or term in title for term in terms))

        if request.topic_id in buckets:
            ordered = [(tid, row) for tid, row in ordered if tid == request.topic_id]
            if query:
                ordered = [(tid, row) for tid, row in ordered if relevance(row)]
                ordered.sort(key=lambda item: relevance(item[1]), reverse=True)
        elif query:
            ranked = [(
                relevance(row, self._topic_meta.get(tid, {}).get("topic", "").casefold()), tid, row,
            ) for tid, row in ordered]
            ranked.sort(key=lambda item: item[0], reverse=True)
            if ranked and ranked[0][0]:
                best_topic = ranked[0][1]
                ordered = [(tid, row) for score, tid, row in ranked if score and tid == best_topic]
            else:
                ordered = []
        elif request.topic_id is not None:
            ordered = []

        selected = ordered[:limit]
        source_ids = {tid for tid, _ in selected}
        source = next(iter(source_ids)) if len(source_ids) == 1 else None
        if source is not None:
            label = self._topic_meta.get(source, {}).get("topic") or next(
                (row["user_text"] for _, row in selected if row["user_text"]), label,
            )
        return source, [
            {key: row[key] for key in ("user_text", "assistant_reply_summary")} for _, row in selected
        ], _one_line(label, 32)

    def visible_recall_rows(self) -> list[dict[str, str]]:
        """Identify displayed turns so the durable lookup can avoid pinning them again."""
        return _recall_rows(self._topics.get(self._topic, deque()))

    def list_topic_summaries(self) -> list[TopicSummary]:
        summaries: list[TopicSummary] = []
        for tid, history in self._topics.items():
            last_user = next((t["content"] for t in reversed(history) if t["role"] == "user"), "")
            last_asst = next((t["content"] for t in reversed(history) if t["role"] == "assistant"), "")
            meta = self._topic_meta.get(tid, {})
            summaries.append(TopicSummary(
                topic_id=tid,
                is_current=(tid == self._topic),
                topic=meta.get("topic", ""),
                goal=meta.get("goal", ""),
                last_user=last_user,
                last_assistant=last_asst,
                needs_input=(tid == self._needs_input_topic),
            ))
        return summaries

    def should_route_with_llm(self, current_input: str, lit_neurons: list[ActivatedNode]) -> bool:
        if not self._topics:
            return False
        text = current_input.strip()
        if not text or _is_greeting(text) or _is_topic_switch(text):
            return False
        topic = next((
            node.neuron.neuron_id for node in lit_neurons
            if node.neuron.neuron_type in (NeuronType.CONCEPT, NeuronType.PEER) and node.energy >= 0.65
        ), None)
        if (self._needs_input_topic is not None and _looks_like_material_followup(text) and not _has_goal_change(text)
                and (topic is None or self._anchored_topics.get(topic) == self._needs_input_topic)):
            return False
        return True

    def _continues_topic(self, text: str) -> bool:
        if len(text.strip()) < 8 or _is_followup(text):
            return True
        previous = next((turn["content"] for turn in reversed(self._topics.get(self._topic, ()))
                         if turn["role"] == "user"), "")
        if not previous:
            return True
        overlap = SequenceMatcher(None, text[:400].casefold(), previous[:400].casefold(), autojunk=False)
        return overlap.find_longest_match().size >= 3

    def build(
        self,
        current_input: str,
        active_tasks: list[ActiveTaskItem],
        lit_neurons: list[ActivatedNode],
        organs: dict[str, OrganPlugin],
        available_peers: list[PeerCandidate] | None = None,
        route: TopicRouteDecision | None = None,
    ) -> DesktopSnapshot:
        topic = next((
            node.neuron.neuron_id for node in lit_neurons
            if node.neuron.neuron_type in (NeuronType.CONCEPT, NeuronType.PEER) and node.energy >= 0.65
        ), None)
        switched = _is_topic_switch(current_input)
        supplements = False
        if route is not None:
            if route.relation == "new" or route.target_topic_id not in self._topics:
                self._topic = uuid4().hex
                if topic is not None:
                    self._anchored_topics[topic] = self._topic
                    self._anchored_topics.move_to_end(topic)
                    if len(self._anchored_topics) > _MAX_TOPICS:
                        self._anchored_topics.popitem(last=False)
            else:
                assert route.target_topic_id is not None
                self.switch_to_topic(route.target_topic_id)
                if self._topic == self._needs_input_topic and (
                    route.relation == "revise_goal" or _looks_like_material_followup(current_input)
                ):
                    self._needs_input_topic = None
                    supplements = route.relation != "revise_goal"
                if route.relation == "revise_goal":
                    self._recalled_notes.pop(self._topic, None)
                    history = self._topics[self._topic]
                    if len(history) > 2:
                        self._topics[self._topic] = deque(list(history)[-2:], maxlen=self._max_messages)
            meta = self._topic_meta.setdefault(self._topic, {"topic": "", "goal": ""})
            if route.topic:
                meta["topic"] = route.topic
            if route.relation == "revise_goal":
                meta["goal"] = route.goal or _one_line(current_input, 160)
                meta["topic"] = route.topic or _one_line(meta["goal"], 32)
            elif route.goal and not meta["goal"]:
                meta["goal"] = route.goal
        elif (not switched and self._needs_input_topic is not None and _looks_like_material_followup(current_input)
                and not _has_goal_change(current_input)
                and (topic is None or self._anchored_topics.get(topic) == self._needs_input_topic)):
            self._topic, self._needs_input_topic = self._needs_input_topic, None
            supplements = True
        elif not switched and self._topics.get(self._topic) and _is_followup(current_input):
            self._topics.move_to_end(self._topic)
        elif topic is not None:
            self._topic = uuid4().hex if switched else self._anchored_topics.get(topic, topic)
            self._anchored_topics[topic] = self._topic
            self._anchored_topics.move_to_end(topic)
            if len(self._anchored_topics) > _MAX_TOPICS:
                self._anchored_topics.popitem(last=False)
        elif switched or not self._topic or not self._continues_topic(current_input):
            self._topic = uuid4().hex
        if route is None and current_input.strip() and not _is_greeting(current_input):
            meta = self._topic_meta.setdefault(self._topic, {"topic": "", "goal": ""})
            if not meta["goal"]:
                meta["goal"] = _one_line(current_input, 160)
        organ_catalog = [
            {
                "organ_id": org.organ_id,
                "display_name": org.display_name,
                "core_summary": org.core_summary,
            }
            for org in organs.values()
        ]
        return self.refresh_topic(DesktopSnapshot(
            baseline_rules=self._baseline_rules,
            task_board=active_tasks[-8:],
            lit_neurons=list(lit_neurons),
            recent_turns=[],
            current_input=current_input,
            available_organs=organ_catalog,
            topic_id=self._topic,
            available_peers=available_peers or [],
            is_material_followup=supplements,
        ))

    def refresh_topic(self, desktop: DesktopSnapshot) -> DesktopSnapshot:
        """Refresh topic context after recall, without routing the user's input again."""
        meta = self._topic_meta.get(self._topic, {})
        directory = [
            TopicSummary(
                item.topic_id, is_current=False,
                topic=_one_line(item.topic or item.last_user or item.last_assistant, 32),
                last_assistant=_one_line(item.last_assistant or item.last_user, 40),
            )
            for item in reversed(self.list_topic_summaries())
            if not item.is_current and (item.last_user.strip() or item.last_assistant.strip())
        ][:5]
        return replace(
            desktop,
            topic_id=self._topic,
            topic_title=meta.get("topic", ""),
            current_goal=meta.get("goal", ""),
            is_material_followup=desktop.is_material_followup and desktop.topic_id == self._topic,
            recent_turns=[
                {"role": turn["role"], "content": turn["content"]} for turn in self._topics.get(self._topic, ())
            ],
            other_topics=directory,
            recalled_notes=list(self._recalled_notes.get(self._topic, ())),
        )
