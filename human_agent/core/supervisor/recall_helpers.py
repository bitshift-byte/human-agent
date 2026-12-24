"""Context recall, context-pack assembly, and HCME memory pointer helpers for SupervisorBrain."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from human_agent.contracts import (
    ActiveTaskItem,
    BrainDecision,
    DesktopSnapshot,
    HabitContextItem,
    MemoryEpisode,
    Neuron,
    NeuronType,
    RecalledContextItem,
    RecallRequest,
    TaskContextPack,
    cjk_fts_tokens,
    conversation_keywords,
    conversation_literal_patterns,
    conversation_numbered_references,
)
from human_agent.core.memory import HippocampalMemoryEngine
from human_agent.ports import ConversationStore

from .desktop_builder import DesktopBuilder

MAX_RECALL_STEPS = 2

EXPLICIT_LOOKUP = re.compile(
    r"^(?:那[，, ]*)?(?:(?:请|麻烦|帮我|你|能不能|能否|可以|能|再|先)[，, ]*)*"
    r"(?:(?:去|在|到|从)[^。！？?，,；;\n]{0,24}?)?"
    r"(?:找一下|查一下|搜一下|翻一下|找一找|查一查|搜一搜|翻一翻|看看[^。！？?，,；;\n]{0,24}(?:文件|日志))",
)
AFTER_LOOKUP_ACTION = re.compile(
    r"(?:然后|之后|接着|查到后|找到后|查完后|再|并|顺便)\s*(?:直接|马上|把[^。！？?；;\n]{0,32}?)?"
    r"(?:修改|改掉|改代码|生成|运行|执行|更新|写入|写文件|删除|提交|部署)",
)
RECENT_QUESTION = re.compile(r"(?:刚才|刚刚|上次|前面|之前)[^。！？?\n]{0,50}(?:记得|想起|忘了|是什么|是哪)")

_BRAIN_LOGGER = logging.getLogger("human_agent.core.supervisor.brain_loop")


def recall_excerpt(text: str, limit: int, query: str) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    folded = text.casefold()
    match = folded.find(query.casefold()) if query else -1
    if match < 0 and query:
        terms = sorted(conversation_keywords(query), key=len, reverse=True) + cjk_fts_tokens(query)
        match = next((folded.index(term) for term in terms if term in folded), -1)
    if match >= limit // 2:
        start = max(0, min(match - limit // 3, len(text) - limit + 1))
        excerpt = text[start:start + limit - 2]
        return ("…" if start else "") + excerpt + ("…" if start + len(excerpt) < len(text) else "")
    return text[:limit - 1] + "…"


def summarize_recall(turns: list[dict[str, Any]], query: str, limit: int = 600) -> str:
    budget = limit // len(turns) - 1
    excerpts = []
    for turn in turns:
        user = turn["user_text"]
        answer = turn["assistant_reply_summary"]
        if user and answer:
            question = recall_excerpt(user, min(120, budget // 3), query)
            prefix = f"用户 {question}\n答复 "
            response = recall_excerpt(answer, budget - len(prefix), query)
            excerpts.append(prefix + response)
        else:
            excerpts.append(recall_excerpt(answer or user, budget, query))
    return "\n".join(excerpts)


def recall_artifacts(turns: list[dict[str, Any]]) -> list[str]:
    return list(dict.fromkeys(path for turn in turns for path in turn.get("artifact_paths", [])))[:5]


def undisplayed_turns(
    turns: list[dict[str, Any]], visible: list[dict[str, str]], query: str,
) -> list[dict[str, Any]]:
    by_request = {row["request_id"]: row for row in visible if "request_id" in row}
    fields = ("user_text", "assistant_reply_summary")
    legacy = {(row[fields[0]], row[fields[1]]) for row in visible if "request_id" not in row}
    unseen = []
    for turn in turns:
        shown = by_request.get(turn.get("request_id"))
        if shown is None:
            if (turn[fields[0]], turn[fields[1]]) not in legacy:
                unseen.append(turn)
        elif query and (
            any(turn[field].strip() not in shown[field] for field in fields)
            or any(path not in shown[fields[0]] and path not in shown[fields[1]]
                   for path in turn.get("artifact_paths", []))
        ):
            # A query can target content beyond the visible excerpt of this same request.
            unseen.append(turn)
    return unseen


def build_context_pack(
    desktop: DesktopSnapshot,
    decision: BrainDecision,
    new_habit: Neuron | None,
    tasks: Iterable[ActiveTaskItem],
    session_id: str | None,
    instruction: str,
) -> TaskContextPack | None:
    lit_habits = {
        node.neuron.neuron_id: node.neuron for node in desktop.lit_neurons
        if node.neuron.neuron_type == NeuronType.HABIT and node.neuron.retired_at is None
    }
    habits: list[HabitContextItem] = []
    seen_habits: set[str] = set()
    for hid in decision.applied_habit_ids:
        neuron = lit_habits.get(hid)
        if neuron is not None and hid not in seen_habits:
            seen_habits.add(hid)
            habits.append(HabitContextItem(neuron.title, neuron.core_summary, neuron.doc_path, neuron.neuron_id))
    if new_habit is not None and new_habit.neuron_id not in seen_habits:
        habits.append(HabitContextItem(new_habit.title, new_habit.core_summary, new_habit.doc_path, new_habit.neuron_id))
    habits = habits[:3]

    paths = [path for note in reversed(desktop.recalled_notes) for path in note.artifact_paths]
    for item in tasks:
        if item.session_id != session_id:
            continue
        if desktop.topic_id and item.topic_id and item.topic_id != desktop.topic_id:
            continue
        paths.extend(item.artifact_paths)
    artifacts = list(dict.fromkeys(path for path in paths if path))[:5]

    digest_lines: list[str] = []
    for note in list(reversed(desktop.recalled_notes))[:2]:
        summary = " ".join(note.summary.split())[:150]
        if summary:
            digest_lines.append(f"回查[{note.label}]：{summary}")
    for turn in desktop.recent_turns[-4:]:
        role = "用户" if turn.get("role") == "user" else "助手"
        content = " ".join(str(turn.get("content", "")).split())[:140]
        if content:
            digest_lines.append(f"{role}：{content}")
    recent_context = "\n".join(digest_lines)[:450]

    pack = TaskContextPack(
        user_request=desktop.current_input.strip()[:300],
        topic_goal=desktop.current_goal.strip()[:160],
        applied_habits=habits,
        recent_artifacts=artifacts,
        recent_context=recent_context,
    )
    return pack if pack.render(instruction) else None


def has_memory_pointers(memory_context: dict[str, Any] | None) -> bool:
    if not isinstance(memory_context, dict):
        return False
    ws = memory_context.get("working_state") or {}
    if any(isinstance(d, dict) and str(d.get("episode_id", "")).strip() for d in ws.get("decisions") or ()):
        return True
    if any(
        isinstance(m, dict) and any(str(eid).strip() for eid in m.get("episode_ids") or ())
        for m in ws.get("compacted_milestones") or ()
    ):
        return True
    return any(
        isinstance(ep, dict) and str(ep.get("episode_id", "")).strip()
        for ep in memory_context.get("recent_episodes") or ()
    )


def format_memory_episode(episode: MemoryEpisode, *, max_chars: int = 2400) -> str:
    parts = [f"记录时间 {episode.created_at}"]
    if episode.user_text.strip():
        parts.append(f"用户：{episode.user_text.strip()}")
    if episode.assistant_text.strip():
        parts.append(f"助手：{episode.assistant_text.strip()}")
    if episode.artifact_paths:
        parts.append("关联产物：" + "、".join(episode.artifact_paths))
    return "\n".join(parts)[:max_chars]


async def recall_workspace(
    conversations: ConversationStore | None,
    builder: DesktopBuilder,
    desktop: DesktopSnapshot,
    session_id: str | None,
    request: RecallRequest,
    query: str,
    limit: int,
    *,
    allow_recent_hint: bool = False,
    memory_engine: HippocampalMemoryEngine | None = None,
    project_key: str | None = None,
    log: logging.Logger | None = None,
) -> tuple[DesktopSnapshot, str, str]:
    active_logger = log or _BRAIN_LOGGER
    if conversations is None or session_id is None:
        return desktop, "unavailable", "当前无法读取工作区的会话历史。"
    used_recent_hint = False
    try:
        turns = await asyncio.to_thread(
            conversations.search_workspace_turns, exclude_session_id=session_id,
            target_session_id=request.session_id, query=query or None, limit=limit,
        )
        if not turns and memory_engine is not None and query.strip():
            # Fall back to HCME v2 episodes (memory.db) when workspace_turns is empty or misses.
            mem_eps = await asyncio.to_thread(
                memory_engine.search_episodes, query, project_key=project_key, limit=min(limit, 4),
            )
            if mem_eps:
                for ep in reversed(mem_eps):
                    excerpt = memory_engine.query_focused_excerpt(ep, query, max_chars=560)
                    label = f"记忆[{ep.episode_id[:12]}]"
                    builder.pin_recalled_note(RecalledContextItem(
                        None,
                        label,
                        f"记录时间 {ep.created_at}\n{excerpt}\n指针：mem://ep/{ep.episode_id}",
                        source_session_id=ep.session_id,
                        artifact_paths=list(ep.artifact_paths),
                    ))
                return builder.refresh_topic(desktop), "pin_note", "已从跨会话记忆中检索到相关记录，摘录和指针已挂载。"
        if not turns and allow_recent_hint and not await asyncio.to_thread(
            conversations.search_session_turns, session_id, limit=1,
        ):
            turns = await asyncio.to_thread(
                conversations.search_workspace_turns, exclude_session_id=session_id, limit=min(2, limit),
            )
            used_recent_hint = bool(turns)
    except Exception:
        active_logger.exception("Failed to recall workspace history for session %s", session_id)
        return desktop, "unavailable", "工作区历史暂时无法读取。"
    if not turns:
        return desktop, "miss", "已检索工作区的会话历史，未找到相关记录。请确认用户指的是哪项内容。"

    by_session: dict[str, list[dict[str, Any]]] = {}
    for turn in turns:
        by_session.setdefault(turn["session_id"], []).append(turn)
    # Write the best matches last so FIFO eviction leaves them mounted.
    notes = []
    for source_id, matches in reversed(list(by_session.items())[:3]):
        first = matches[0]
        title = first["session_title"] or source_id
        label_prefix = f"跨会话[{first['sequence']} · "
        label = f"{label_prefix}{title[:31 - len(label_prefix)]}]"
        paths = recall_artifacts(matches)
        prefix = f"记录时间 {first['created_at']}\n"
        suffix = "\n" + recall_excerpt(f"关联产物 {'、'.join(paths)}", 120, "") if paths else ""
        summary = summarize_recall(matches, query, 600 - len(prefix) - len(suffix))
        notes.append(RecalledContextItem(
            None, label, prefix + summary + suffix, source_session_id=source_id, artifact_paths=paths,
        ))
    if used_recent_hint:
        return (replace(desktop, recalled_notes=notes), "recent_hint",
                "关键词未命中。已附近期会话记录供核对；可用来源会话 ID 或更具体的关键词再次回查。")
    for note in notes:
        builder.pin_recalled_note(note)
    return builder.refresh_topic(desktop), "pin_note", "已回查到其他会话的记录，相关摘录和文件路径已挂载。"


async def recall_context(
    conversations: ConversationStore | None,
    builder: DesktopBuilder,
    desktop: DesktopSnapshot,
    request: RecallRequest,
    session_id: str | None,
    *,
    memory_engine: HippocampalMemoryEngine | None = None,
    project_key: str | None = None,
    log: logging.Logger | None = None,
) -> tuple[DesktopSnapshot, str, str]:
    active_logger = log or _BRAIN_LOGGER
    query = (request.query or "").strip()
    specified = conversation_numbered_references(query)
    additional = [ref for ref in conversation_numbered_references(desktop.current_input) if ref not in specified]
    if additional:
        query = " ".join(filter(None, (query, *additional)))
        request = replace(request, query=query)
    limit = max(1, min(request.recent_n, 6))
    other_session = request.session_id is not None and request.session_id != session_id
    if request.scope == "session" and other_session:
        return desktop, "miss", "本会话回查范围和指定的来源会话不一致。"
    if request.scope == "workspace" or other_session:
        return await recall_workspace(
            conversations, builder, desktop, session_id, request, query, limit,
            memory_engine=memory_engine, project_key=project_key, log=active_logger,
        )

    should_switch = request.mode == "switch_topic" or (request.mode == "auto" and not desktop.recent_turns)
    source, turns, label = builder.recall_local(request)
    searched_store = not turns and conversations is not None and session_id is not None
    store_failed = False
    visible = builder.visible_recall_rows() if request.topic_id is None else []
    already_visible = False
    if searched_store:
        assert conversations is not None and session_id is not None
        try:
            found = await asyncio.to_thread(
                conversations.search_session_turns, session_id, query=query or None,
                limit=limit + len(visible),
            )
            turns = undisplayed_turns(found, visible, query)[:limit]
            already_visible = bool(found and not turns)
        except Exception:
            active_logger.exception("Failed to recall stored turns for session %s", session_id)
            store_failed = True
        label = query or "会话近期记录"

    if source is not None and should_switch and builder.switch_to_topic(source):
        return builder.refresh_topic(desktop), "switch_topic", "已找回原话题的近期对话。"
    if should_switch and request.topic_id and builder.switch_to_topic(request.topic_id):
        if turns:
            builder.pin_recalled_note(RecalledContextItem(
                None, label, summarize_recall(turns, query), artifact_paths=recall_artifacts(turns),
            ))
            notice = "已切回指定话题，并附上会话持久化历史中符合关键词的摘录。"
        elif store_failed:
            notice = "已切回指定话题。持久化历史暂时无法读取。"
        else:
            notice = "已切回指定话题。未命中关键词，请根据已有对话回答，仍缺少细节时向用户确认。"
        return builder.refresh_topic(desktop), "switch_topic", notice

    if store_failed:
        return desktop, "unavailable", "本会话的话题未命中，持久化历史暂时无法读取。"
    if already_visible:
        return desktop, "already_visible", "匹配的记录已在本话题的近期对话中。"
    if not turns and searched_store and request.scope == "auto" and request.topic_id is None and request.session_id is None:
        allow_recent_hint = bool(
            query and desktop.recent_sessions and not visible and not desktop.recalled_notes
            and RECENT_QUESTION.search(desktop.current_input) and not EXPLICIT_LOOKUP.match(desktop.current_input)
            and not conversation_literal_patterns(query) and not conversation_literal_patterns(desktop.current_input)
        )
        return await recall_workspace(
            conversations, builder, desktop, session_id, request, query, limit,
            allow_recent_hint=allow_recent_hint, memory_engine=memory_engine, project_key=project_key, log=active_logger,
        )
    if not turns:
        location = "本会话的话题和持久化历史" if searched_store else "当前可查的话题"
        return desktop, "miss", f"已检索{location}，未找到相关记录。请确认用户指的是哪项内容。"

    builder.pin_recalled_note(RecalledContextItem(
        source, label, summarize_recall(turns, query), artifact_paths=recall_artifacts(turns),
    ))
    return builder.refresh_topic(desktop), "pin_note", "已回查到记录，相关摘录在挂载的背景上下文中。"


async def fetch_memory_episode(
    memory_engine: HippocampalMemoryEngine | None,
    latest_memory_meta: dict[str, tuple[str, str]],
    builder: DesktopBuilder,
    desktop: DesktopSnapshot,
    uri: str,
    session_id: str | None,
    *,
    log: logging.Logger | None = None,
) -> tuple[DesktopSnapshot, str, str]:
    active_logger = log or _BRAIN_LOGGER
    if memory_engine is None:
        return desktop, "unavailable", "记忆引擎未启用，暂时无法读取记忆指针。"
    clean_id = uri.removeprefix("mem://ep/").strip()
    if not clean_id:
        return desktop, "miss", f"未找到记忆指针 {uri} 对应的可用原始记录，请勿编造细节。"
    ws = (desktop.memory_context or {}).get("working_state") or {}
    excluded = {str(item).removeprefix("mem://ep/").strip() for item in ws.get("excluded_episode_ids") or ()}
    sid = session_id or "default"
    scoped_topic = (latest_memory_meta.get(sid) or (f"{sid}::{desktop.topic_id or sid}", ""))[0]
    try:
        if clean_id in excluded or await asyncio.to_thread(
            memory_engine.is_episode_excluded, scoped_topic, clean_id,
        ):
            return desktop, "miss", f"未找到记忆指针 {uri} 对应的可用原始记录，请勿编造细节。"
        ep = await asyncio.to_thread(memory_engine.fetch_episode, uri)
        if ep is None or ep.episode_id in excluded or await asyncio.to_thread(
            memory_engine.is_episode_excluded, ep.topic_id, ep.episode_id,
        ):
            return desktop, "miss", f"未找到记忆指针 {uri} 对应的可用原始记录，请勿编造细节。"
    except Exception:
        active_logger.exception("Failed to fetch HCME episode %s for session %s", uri, session_id)
        return desktop, "unavailable", "记忆指针暂时无法读取。"

    builder.pin_recalled_note(
        RecalledContextItem(
            None,
            f"记忆原文[{ep.episode_id[:12]}]",
            format_memory_episode(ep),
            source_session_id=ep.session_id,
            artifact_paths=list(ep.artifact_paths),
        ),
        max_chars=2400,
    )
    return builder.refresh_topic(desktop), "memory_fetch", f"已按指针 {uri} 调取原始记录，请据此直接答复。"
