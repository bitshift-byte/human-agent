"""SupervisorBrain microkernel loop: non-blocking dispatch, spinal reflex, and attention lamps."""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections import deque
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from human_agent.contracts import (
    ActionType,
    ActiveTaskItem,
    BrainDecision,
    CLI_ORGAN_LABELS,
    DesktopSnapshot,
    EventKind,
    HabitContextItem,
    HandoffPacket,
    LEGACY_PLAN_FEEDBACK_LIMIT,
    LimbPlan,
    LimbStatusRecord,
    LimbStepSpec,
    NeuralEvent,
    Neuron,
    NeuronType,
    OrganResult,
    OrganTicket,
    PEER_CAPABILITY_LABELS,
    RecalledContextItem,
    RecallRequest,
    SignalLamp,
    SynapseStatus,
    TaskContextPack,
    WorktreeSpec,
    cjk_fts_tokens,
    conversation_keywords,
    conversation_literal_patterns,
    conversation_numbered_references,
    explicit_organ_preference,
    organ_task_tags,
    restore_legacy_plan_feedback,
    utc_now_iso,
)
from human_agent.core.activation import SpreadingActivator
from human_agent.core.bus import NerveBus
from human_agent.core.orchestration import CerebellumOrchestrator, PlanOrgan
from human_agent.core.plasticity import SynapticPlasticity, execution_record
from human_agent.core.spinal_guard import SpinalGuard
from human_agent.ports import ConversationStore, GraphStore, LLMClient, OrganPlugin, OrganRecordStore, PeerCollaboration, TopicRouter

from .desktop_builder import DesktopBuilder

_CORRECTION = re.compile(r"^(?:刚才(?:那个|的结果)?[，, ]*)?(?:不对|搞错了|做错了|别这样)(?:$|[。！!，,：:\s])")
_EXPLICIT_LOOKUP = re.compile(
    r"^(?:那[，, ]*)?(?:(?:请|麻烦|帮我|你|能不能|能否|可以|能|再|先)[，, ]*)*"
    r"(?:(?:去|在|到|从)[^。！？?，,；;\n]{0,24}?)?"
    r"(?:找一下|查一下|搜一下|翻一下|找一找|查一查|搜一搜|翻一翻|看看[^。！？?，,；;\n]{0,24}(?:文件|日志))",
)
_AFTER_LOOKUP_ACTION = re.compile(
    r"(?:然后|之后|接着|查到后|找到后|查完后|再|并|顺便)\s*(?:直接|马上|把[^。！？?；;\n]{0,32}?)?"
    r"(?:修改|改掉|改代码|生成|运行|执行|更新|写入|写文件|删除|提交|部署)",
)
_RECENT_QUESTION = re.compile(r"(?:刚才|刚刚|上次|前面|之前)[^。！？?\n]{0,50}(?:记得|想起|忘了|是什么|是哪)")
MAX_RECALL_STEPS = 2
logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _ToolApproval:
    parent_task_id: str
    action: str
    decision: asyncio.Future[bool]


@dataclass(slots=True)
class _ConversationContext:
    desktop: DesktopBuilder = field(default_factory=DesktopBuilder)
    last_topic: str = ""
    last_used_edges: list[str] = field(default_factory=list)
    pending_peer_topics: dict[str, tuple[str, str]] = field(default_factory=dict)
    pending_cli_topics: dict[str, OrganTicket] = field(default_factory=dict)


def _scope(session_id: str | None, request_id: str | None) -> dict[str, str]:
    return {"session_id": session_id, "request_id": request_id} if session_id and request_id else {}


def _recall_excerpt(text: str, limit: int, query: str) -> str:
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


def _summarize_recall(turns: list[dict[str, Any]], query: str, limit: int = 600) -> str:
    budget = limit // len(turns) - 1
    excerpts = []
    for turn in turns:
        user = turn["user_text"]
        answer = turn["assistant_reply_summary"]
        if user and answer:
            question = _recall_excerpt(user, min(120, budget // 3), query)
            prefix = f"用户 {question}\n答复 "
            response = _recall_excerpt(answer, budget - len(prefix), query)
            excerpts.append(prefix + response)
        else:
            excerpts.append(_recall_excerpt(answer or user, budget, query))
    return "\n".join(excerpts)


def _recall_artifacts(turns: list[dict[str, Any]]) -> list[str]:
    return list(dict.fromkeys(path for turn in turns for path in turn.get("artifact_paths", [])))[:5]


def _undisplayed_turns(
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


def _build_context_pack(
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
            habits.append(HabitContextItem(neuron.title, neuron.core_summary, neuron.doc_path))
    if new_habit is not None and new_habit.neuron_id not in seen_habits:
        habits.append(HabitContextItem(new_habit.title, new_habit.core_summary, new_habit.doc_path))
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


class SupervisorBrain:
    """Central brain orchestrator communicating strictly through abstract ports and NerveBus."""

    def __init__(
        self,
        bus: NerveBus,
        store: GraphStore,
        llm: LLMClient,
        activator: SpreadingActivator | None = None,
        plasticity: SynapticPlasticity | None = None,
        spinal_guard: SpinalGuard | None = None,
        desktop_builder: DesktopBuilder | None = None,
        conversations: ConversationStore | None = None,
        organ_records: OrganRecordStore | None = None,
    ) -> None:
        self._bus = bus
        self._store = store
        self._llm = llm
        self._activator = activator or SpreadingActivator()
        self._plasticity = plasticity or SynapticPlasticity()
        self._spinal = spinal_guard or SpinalGuard()
        self._conversations = conversations
        self._organ_records = organ_records
        self._default_context = _ConversationContext(desktop_builder or DesktopBuilder())
        self._contexts: dict[str, _ConversationContext] = {}

        self._organs: dict[str, OrganPlugin] = {}
        self._plan_organ: PlanOrgan | None = None
        self._plan_children: dict[str, OrganTicket] = {}
        self._peers: PeerCollaboration | None = None
        self._held_organs: dict[str, OrganPlugin] = {}
        self._active_tasks: dict[str, ActiveTaskItem] = {}
        self._recent_tasks: deque[ActiveTaskItem] = deque(maxlen=12)
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._answering = False
        self._tool_approvals: dict[str, _ToolApproval] = {}
        self._rejected_actions: set[tuple[str, str]] = set()
        self._focus_dnd_mode: bool = False
        self._deferred_yellow_notices: list[tuple[str, dict[str, Any]]] = []

        self._bus.subscribe(EventKind.USER_MESSAGE, self._on_user_message, conversation=True)
        self._bus.subscribe(EventKind.ORGAN_RESULT, self._on_organ_result)
        self._bus.subscribe(EventKind.APPROVAL_RESOLVED, self._on_approval_resolved)
        self._bus.subscribe(EventKind.CRON_TICK, self._on_cron_tick)

    @property
    def focus_dnd_mode(self) -> bool:
        return self._focus_dnd_mode

    def set_focus_dnd_mode(self, enabled: bool) -> list[str]:
        """Toggle 'read-the-room' DND mode; flushing deferred yellow notices when disabled."""
        self._focus_dnd_mode = enabled
        return self._flush_notices_if_idle()

    def is_idle(self) -> bool:
        return not (self._answering or self._bus.waiting_for_conversation or self._active_tasks)

    def set_peer_collaboration(self, peers: PeerCollaboration) -> None:
        self._peers = peers

    def set_orchestration(self, orchestrator: CerebellumOrchestrator) -> None:
        self._plan_organ = PlanOrgan(orchestrator)

    async def execute_plan_step(self, ticket: OrganTicket) -> OrganResult:
        organ = self._organs.get(ticket.organ_id)
        if organ is None:
            return OrganResult(ticket.task_id, ticket.organ_id, False, "此专员不可用。", exit_code=-1)
        self._plan_children[ticket.task_id] = ticket
        try:
            result = await organ.execute(ticket)
            item = self._active_tasks.get(ticket.plan_id) if ticket.plan_id else None
            if item is not None and ticket.step_id and (not result.success or ticket.step_id not in item.step_outputs):
                item.step_outputs[ticket.step_id] = result.one_line_summary
            return result
        finally:
            self._plan_children.pop(ticket.task_id, None)

    def report_plan_step(self, record: LimbStatusRecord) -> None:
        item = self._active_tasks.get(record.plan_id)
        if item is None:
            return
        organ = self._organs.get(record.organ_id)
        detail = {
            "step_id": record.step_id, "organ_name": organ.display_name if organ else record.organ_id,
            "status": record.status, "scope_paths": list(record.scope_paths), "detail": record.detail,
            "milestone": record.milestone_note, "attempt": record.attempt, "artifact_paths": record.artifact_paths,
            "updated_at": record.updated_at,
        }
        for index, step in enumerate(item.step_details):
            if step["step_id"] == record.step_id:
                if record.status == "pending" or (record.status == "running" and record.attempt > step["attempt"]):
                    item.step_outputs.pop(record.step_id, None)
                item.step_details[index] = detail
                break
        else:
            item.step_details.append(detail)
        if record.status in {"failed", "needs_input", "interrupted"} and record.detail:
            previous = item.step_outputs.get(record.step_id, "")
            if not previous.startswith(record.detail):
                item.step_outputs[record.step_id] = record.detail
        if record.status in {"completed", "failed", "needs_input", "interrupted"}:
            for entry in item.feed:
                if entry.get("step_id") == record.step_id and entry["status"] == "running":
                    entry["status"] = "error"
        item.artifact_paths = list(dict.fromkeys([*item.artifact_paths, *record.artifact_paths]))
        if item.status != "held":
            completed = sum(step["status"] == "completed" for step in item.step_details)
            item.one_line_status = f"正在执行编排，已完成 {completed} 个步骤"
        item.activity.append(f"{record.step_id} · {record.detail}")
        del item.activity[:-24]
        self._emit_task_progress(item)

    def report_task_artifacts(self, task_id: str, paths: list[str]) -> None:
        item = self._active_tasks.get(task_id)
        if item is not None and paths:
            item.artifact_paths = list(dict.fromkeys([*item.artifact_paths, *paths]))
            self._emit_task_progress(item)

    def register_organ(self, organ: OrganPlugin) -> None:
        """Hot-plug a body organ and ensure its motor neuron exists in the graph."""
        self._organs[organ.organ_id] = organ
        existing = self._store.get_neuron(organ.organ_id)
        if organ.organ_id in CLI_ORGAN_LABELS and isinstance(existing, Neuron):
            return
        organ_neuron = Neuron(
            neuron_id=organ.organ_id,
            neuron_type=NeuronType.ORGAN,
            title=organ.display_name,
            trigger_cues=list(organ.trigger_cues),
            core_summary=organ.core_summary,
            doc_path=organ.skill_doc_path,
            activation_count=existing.activation_count if existing else 0,
            last_activated_at=existing.last_activated_at if existing else None,
        )
        self._store.upsert_neuron(organ_neuron)

    def sync_organ_profiles(self) -> None:
        if self._organ_records is None:
            return
        for organ_id in CLI_ORGAN_LABELS.keys() & self._organs.keys():
            path = self._organs[organ_id].skill_doc_path
            if path:
                self._organ_records.sync_skill(organ_id, path)

    def _organ_summary(self, organ: OrganPlugin) -> str:
        if organ.organ_id in CLI_ORGAN_LABELS:
            node = self._store.get_neuron(organ.organ_id)
            if isinstance(node, Neuron):
                return node.core_summary
        return organ.core_summary

    def get_status_snapshot(self) -> dict[str, Any]:
        return {
            "llm_provider": self._llm.provider_name,
            "focus_dnd_mode": self._focus_dnd_mode,
            "active_tasks": [t.to_dict() for t in self._active_tasks.values()],
            "recent_tasks": [t.to_dict() for t in self._recent_tasks],
            "held_approvals": [
                {
                    **hold,
                    "organ_name": self._approval_organ_name(hold),
                    **self._parent_task(hold["task_id"]),
                }
                for hold in self._spinal.list_held()
            ],
            "deferred_yellow": [text for text, _ in self._deferred_yellow_notices],
            "registered_organs": [
                {
                    "organ_id": o.organ_id,
                    "display_name": o.display_name,
                    "core_summary": self._organ_summary(o),
                    "skill_doc_path": o.skill_doc_path,
                    **self._organ_availability(o),
                }
                for o in self._organs.values()
            ],
            "peer_space": self._peers.status() if self._peers else {"enabled": False},
        }

    @staticmethod
    def _organ_availability(organ: OrganPlugin) -> dict[str, Any]:
        check = getattr(type(organ), "availability", None)
        if check is None:
            return {"available": True}
        available, detail = check(organ)
        return {"available": available, "availability_detail": detail}

    def _approval_organ_name(self, hold: dict[str, str]) -> str:
        if self._plan_organ and hold["organ_id"] == self._plan_organ.organ_id:
            return self._plan_organ.display_name
        organ = self._held_organs.get(hold["task_id"]) or self._organs.get(hold["organ_id"])
        return organ.display_name if organ else "同伴"

    def report_task_progress(self, task_id: str, organ_id: str, text: str) -> None:
        child = self._plan_children.get(task_id)
        if child and child.organ_id == organ_id and child.plan_id and child.step_id and self._plan_organ:
            self._plan_organ.cerebellum.report_progress(child.plan_id, child.step_id, text)
            return
        item = self._active_tasks.get(task_id)
        if item is None or item.organ_id != organ_id or item.status == "held" or item.one_line_status == text:
            return
        item.one_line_status = text
        item.activity.append(text)
        del item.activity[:-24]
        self._emit_task_progress(item)

    def report_task_stream(self, task_id: str, organ_id: str, entry: dict[str, Any]) -> None:
        child = self._plan_children.get(task_id)
        step_id: str | None = None
        target_id = task_id
        organ = self._organs.get(organ_id)
        organ_name = organ.display_name if organ else organ_id
        if child and child.organ_id == organ_id and child.plan_id:
            target_id = child.plan_id
            step_id = child.step_id
        item = self._active_tasks.get(target_id)
        if item is None or (step_id is None and item.organ_id != organ_id):
            return

        kind = entry.get("kind")
        payload: dict[str, Any] = {
            "kind": kind,
            "task_id": target_id,
            "organ_id": organ_id,
            "organ_name": organ_name,
            **({"step_id": step_id} if step_id else {}),
            **_scope(item.session_id, item.request_id),
        }

        if kind in {"tool_start", "tool_end"}:
            entry_id = entry.get("id")
            if not isinstance(entry_id, str) or not entry_id:
                return
            feed_item = {
                "id": entry_id,
                "kind": "tool",
                "tool": str(entry.get("tool", "action")),
                "title": str(entry.get("title", "")),
                "detail": str(entry.get("detail", ""))[:240],
                "status": "running" if kind == "tool_start" else "error" if entry.get("status") == "error" else "done",
                "ts": utc_now_iso(),
                **({"step_id": step_id, "organ_name": organ_name} if step_id else {}),
            }
            payload["feed_item"] = item.upsert_tool_step(feed_item)
        elif kind == "message":
            text = str(entry.get("text", "")).strip()
            if not text:
                return
            if step_id is None:
                item.final_text = text
            else:
                item.step_outputs[step_id] = text
            payload["text"] = text
        elif kind == "text_delta":
            delta = entry.get("delta", "")
            reset = entry.get("reset") is True
            if not delta and not reset:
                return
            payload["delta"] = delta
            if reset:
                payload["reset"] = True
        else:
            return

        self._bus.emit_nowait(NeuralEvent(
            EventKind.ORGAN_STREAM, SignalLamp.GREEN, organ_id, payload,
        ))

    def _emit_task_progress(self, item: ActiveTaskItem) -> None:
        self._bus.emit_nowait(NeuralEvent(
            EventKind.ORGAN_PROGRESS, SignalLamp.GREEN, item.organ_id,
            {"task": item.to_dict(), **_scope(item.session_id, item.request_id)},
        ))

    def get_task_artifact(self, task_id: str, index: int) -> str | None:
        for task in (*self._active_tasks.values(), *self._recent_tasks):
            if task.task_id == task_id and 0 <= index < len(task.artifact_paths):
                return task.artifact_paths[index]
        return None

    def _parent_task(self, approval_id: str) -> dict[str, str]:
        pending = self._tool_approvals.get(approval_id)
        if pending is None:
            return {}
        parent = self._active_tasks[pending.parent_task_id]
        return {"parent_task_id": pending.parent_task_id, "user_request": parent.request}

    async def authorize_tool_action(
        self, task_id: str, organ_id: str, instruction: str, *, rule: str | None = None,
    ) -> bool:
        """Inspect the actual tool arguments before letting the suspended call run."""
        child = self._plan_children.get(task_id)
        if child and child.organ_id == organ_id and child.plan_id and self._plan_organ:
            instruction = f"{child.step_id} · {organ_id}\n{instruction}"
            task_id, organ_id = child.plan_id, self._plan_organ.organ_id
        task = self._active_tasks.get(task_id)
        if task is None or task.organ_id != organ_id or (task_id, instruction) in self._rejected_actions:
            return False
        if any(p.parent_task_id == task_id and p.action == instruction for p in self._tool_approvals.values()):
            return False
        scope = _scope(task.session_id, task.request_id)
        ticket = OrganTicket(f"approval_{uuid.uuid4().hex[:12]}", organ_id, instruction, **scope)
        verdict = self._spinal.check_or_hold(ticket, rule=rule)
        if verdict.allowed:
            return True
        decision = asyncio.get_running_loop().create_future()
        self._tool_approvals[ticket.task_id] = _ToolApproval(task_id, instruction, decision)
        task.status = "held"
        task.one_line_status = "等待工具审批"
        task.activity.append(task.one_line_status)
        del task.activity[:-24]
        self._emit_task_progress(task)
        self._bus.emit_nowait(NeuralEvent(
            EventKind.SPINAL_HOLD, SignalLamp.RED, "spinal_guard",
            {
                "task_id": ticket.task_id, "parent_task_id": task_id, "organ_id": organ_id,
                "organ_name": task.organ_name, "user_request": task.request,
                "instruction": instruction, "reason": verdict.reason, "matched_rule": verdict.matched_rule,
                **scope,
            },
        ))
        self._emit_reply(
            "专员要执行一项需要批准的操作。",
            SignalLamp.RED, extra={"held_task_id": ticket.task_id, **scope},
        )
        try:
            return await decision
        finally:
            if self._tool_approvals.pop(ticket.task_id, None) is not None:
                self._spinal.pop_held_ticket(ticket.task_id)
                self._bus.emit_nowait(NeuralEvent(
                    EventKind.SPINAL_RELEASED, SignalLamp.GREEN, "spinal_guard",
                    {"task_id": ticket.task_id, "parent_task_id": task_id, "approved": False,
                     "interrupted": True, **scope},
                ))

    async def stop(self) -> None:
        tasks = tuple(self._bg_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _on_user_message(self, event: NeuralEvent) -> None:
        self._answering = True
        try:
            await self._process_user_message(event)
            self._save_context(event.payload.get("session_id"))
        except Exception:
            logger.exception("Failed to process conversation turn %s", event.event_id)
            self._emit_reply("处理这条消息时遇到错误，请重试。", SignalLamp.RED, extra={
                **_scope(event.payload.get("session_id"), event.payload.get("request_id")),
                "reply_to": event.payload.get("request_id") or event.event_id,
                "failed": True,
            })
        finally:
            self._answering = False
            self._flush_notices_if_idle()

    def _flush_notices_if_idle(self) -> list[str]:
        if (
            self._focus_dnd_mode or self._answering or self._bus.waiting_for_conversation
            or not self._deferred_yellow_notices
        ):
            return []
        notices = list(self._deferred_yellow_notices)
        self._deferred_yellow_notices.clear()
        unscoped = []
        for text, scope in notices:
            if scope.get("session_id"):
                self._emit_reply(text, SignalLamp.YELLOW, extra={**scope, "deferred_flush": True})
            else:
                unscoped.append(text)
        if unscoped:
            self._emit_reply("\n\n".join(unscoped), SignalLamp.YELLOW, extra={"deferred_flush": True})
        return [text for text, _ in notices]

    def _context(self, session_id: str | None) -> _ConversationContext:
        if session_id is None:
            return self._default_context
        cached = self._contexts.get(session_id)
        if cached is not None:
            return cached
        context = _ConversationContext()
        saved = self._conversations.get_context(session_id) if self._conversations is not None else None
        if saved is not None:
            self._restore_completed_plan_feedback(session_id, saved["desktop"])
            context.desktop.restore_state(saved["desktop"])
            context.last_topic = saved["last_topic"]
            context.last_used_edges = saved["last_used_edges"]
            context.pending_peer_topics = {
                topic: (item[0], item[1]) for topic, item in saved.get("pending_peer_topics", {}).items()
            }
            for topic, item in saved.get("pending_cli_topics", {}).items():
                raw_plan = item.get("limb_plan")
                context.pending_cli_topics[topic] = OrganTicket(
                    **{
                        **item,
                        "worktree": WorktreeSpec(**item["worktree"]) if item.get("worktree") else None,
                        "handoff_packets": [HandoffPacket(**packet) for packet in item.get("handoff_packets", [])],
                        "context_pack": TaskContextPack.from_dict(item.get("context_pack")),
                        "limb_plan": None if not isinstance(raw_plan, dict) else LimbPlan(
                            **{
                                **raw_plan,
                                "steps": [LimbStepSpec(**s) for s in raw_plan.get("steps", [])],
                                "context_pack": TaskContextPack.from_dict(raw_plan.get("context_pack")),
                            }
                        ),
                    },
                )
        self._contexts[session_id] = context
        return context

    def _restore_completed_plan_feedback(self, session_id: str, desktop: dict[str, Any]) -> None:
        assert self._conversations is not None
        for _, history in desktop.get("topics", ()):
            for message in history:
                text = message.get("content", "")
                request_id = message.get("request_id")
                if message.get("role") != "assistant" or len(text) != LEGACY_PLAN_FEEDBACK_LIMIT or not request_id:
                    continue
                try:
                    turn = self._conversations.get_turn(session_id, request_id)
                except Exception:
                    logger.warning("Could not load a historical turn for plan feedback in session %s", session_id, exc_info=True)
                    continue
                if turn is None:
                    continue
                result_ids = {reply.task_id for reply in turn.replies if reply.text == text and not reply.approval_id}
                for task in turn.tasks:
                    if task.task_id in result_ids and (feedback := restore_legacy_plan_feedback(task, text)):
                        message["content"] = feedback
                        break

    def _save_context(self, session_id: str | None) -> None:
        if session_id is None or self._conversations is None or session_id not in self._contexts:
            return
        context = self._contexts[session_id]
        try:
            self._conversations.save_context(session_id, {
                "desktop": context.desktop.export_state(),
                "last_topic": context.last_topic,
                "last_used_edges": context.last_used_edges,
                "pending_peer_topics": context.pending_peer_topics,
                "pending_cli_topics": {topic: asdict(ticket) for topic, ticket in context.pending_cli_topics.items()},
            })
        except Exception:
            logger.exception("Failed to save conversation context for %s", session_id)

    def _emit_desktop(self, desktop: DesktopSnapshot, scope: dict[str, str], recall_outcome: str = "") -> None:
        self._bus.emit_nowait(NeuralEvent(
            EventKind.DESKTOP_ASSEMBLED, SignalLamp.GREEN, "desktop_builder",
            {**desktop.to_dict(), **scope, "recall_outcome": recall_outcome},
        ))

    async def _recall_workspace(
        self, builder: DesktopBuilder, desktop: DesktopSnapshot, session_id: str | None,
        request: RecallRequest, query: str, limit: int, *, allow_recent_hint: bool = False,
    ) -> tuple[DesktopSnapshot, str, str]:
        if self._conversations is None or session_id is None:
            return desktop, "unavailable", "当前无法读取工作区的会话历史。"
        used_recent_hint = False
        try:
            turns = await asyncio.to_thread(
                self._conversations.search_workspace_turns, exclude_session_id=session_id,
                target_session_id=request.session_id, query=query or None, limit=limit,
            )
            if not turns and allow_recent_hint and not await asyncio.to_thread(
                self._conversations.search_session_turns, session_id, limit=1,
            ):
                turns = await asyncio.to_thread(
                    self._conversations.search_workspace_turns, exclude_session_id=session_id, limit=min(2, limit),
                )
                used_recent_hint = bool(turns)
        except Exception:
            logger.exception("Failed to recall workspace history for session %s", session_id)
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
            paths = _recall_artifacts(matches)
            prefix = f"记录时间 {first['created_at']}\n"
            suffix = "\n" + _recall_excerpt(f"关联产物 {'、'.join(paths)}", 120, "") if paths else ""
            summary = _summarize_recall(matches, query, 600 - len(prefix) - len(suffix))
            notes.append(RecalledContextItem(
                None, label, prefix + summary + suffix, source_session_id=source_id, artifact_paths=paths,
            ))
        if used_recent_hint:
            return (replace(desktop, recalled_notes=notes), "recent_hint",
                    "关键词未命中。已附近期会话记录供核对；可用来源会话 ID 或更具体的关键词再次回查。")
        for note in notes:
            builder.pin_recalled_note(note)
        return builder.refresh_topic(desktop), "pin_note", "已回查到其他会话的记录，相关摘录和文件路径已挂载。"

    async def _recall_context(
        self, builder: DesktopBuilder, desktop: DesktopSnapshot, request: RecallRequest, session_id: str | None,
    ) -> tuple[DesktopSnapshot, str, str]:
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
            return await self._recall_workspace(builder, desktop, session_id, request, query, limit)

        should_switch = request.mode == "switch_topic" or (request.mode == "auto" and not desktop.recent_turns)
        source, turns, label = builder.recall_local(request)
        searched_store = not turns and self._conversations is not None and session_id is not None
        store_failed = False
        visible = builder.visible_recall_rows() if request.topic_id is None else []
        already_visible = False
        if searched_store:
            try:
                found = await asyncio.to_thread(
                    self._conversations.search_session_turns, session_id, query=query or None,
                    limit=limit + len(visible),
                )
                turns = _undisplayed_turns(found, visible, query)[:limit]
                already_visible = bool(found and not turns)
            except Exception:
                logger.exception("Failed to recall stored turns for session %s", session_id)
                store_failed = True
            label = query or "会话近期记录"

        if source is not None and should_switch and builder.switch_to_topic(source):
            return builder.refresh_topic(desktop), "switch_topic", "已找回原话题的近期对话。"
        if should_switch and request.topic_id and builder.switch_to_topic(request.topic_id):
            if turns:
                builder.pin_recalled_note(RecalledContextItem(
                    None, label, _summarize_recall(turns, query), artifact_paths=_recall_artifacts(turns),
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
                and _RECENT_QUESTION.search(desktop.current_input) and not _EXPLICIT_LOOKUP.match(desktop.current_input)
                and not conversation_literal_patterns(query) and not conversation_literal_patterns(desktop.current_input)
            )
            return await self._recall_workspace(
                builder, desktop, session_id, request, query, limit, allow_recent_hint=allow_recent_hint,
            )
        if not turns:
            location = "本会话的话题和持久化历史" if searched_store else "当前可查的话题"
            return desktop, "miss", f"已检索{location}，未找到相关记录。请确认用户指的是哪项内容。"

        builder.pin_recalled_note(RecalledContextItem(
            source, label, _summarize_recall(turns, query), artifact_paths=_recall_artifacts(turns),
        ))
        return builder.refresh_topic(desktop), "pin_note", "已回查到记录，相关摘录在挂载的背景上下文中。"

    async def _decide_with_recall(
        self, builder: DesktopBuilder, desktop: DesktopSnapshot, session_id: str | None, scope: dict[str, str],
    ) -> tuple[BrainDecision, DesktopSnapshot, bool]:
        desktop = replace(desktop, **scope)
        decision = await self._llm.decide(desktop)
        seen: set[tuple[str | None, str | None, str, str]] = set()
        missing_context = False
        outcome = ""
        while decision.action == ActionType.RECALL_CONVERSATION and desktop.recall_available:
            if outcome == "recent_hint":
                desktop = builder.refresh_topic(desktop)
            request = decision.recall_request or RecallRequest()
            key = (request.topic_id, request.session_id, request.scope, (request.query or "").strip().casefold())
            if key in seen:
                outcome, notice = "duplicate", "同一项历史已查过。"
            else:
                seen.add(key)
                desktop, outcome, notice = await self._recall_context(builder, desktop, request, session_id)
                missing_context = outcome in {"miss", "unavailable", "recent_hint"}
            can_recall = outcome in {"switch_topic", "pin_note", "recent_hint"} and len(seen) < MAX_RECALL_STEPS
            desktop = replace(desktop, recall_available=can_recall, recall_notice=notice)
            self._emit_desktop(desktop, scope, outcome)
            decision = await self._llm.decide(desktop)
        changes_habits = bool(decision.learned_habit or decision.forgotten_habit_id)
        read_only_search = bool(
            missing_context and decision.action == ActionType.DISPATCH_ORGAN and decision.expected_result == "inspect"
            and decision.target_organ == "organ_search_eyes" and not changes_habits and not decision.verify_command
            and _EXPLICIT_LOOKUP.match(desktop.current_input) and not _AFTER_LOOKUP_ACTION.search(desktop.current_input)
        )
        if decision.action == ActionType.RECALL_CONVERSATION or (missing_context and (
            (decision.action != ActionType.REPLY_NOW and not read_only_search) or changes_habits
        )):
            decision = BrainDecision(ActionType.REPLY_NOW, "你指的是哪项内容？给我一个标题或关键词，我可以接着查。")
        return decision, desktop, read_only_search

    async def _process_user_message(self, event: NeuralEvent) -> None:
        text = str(event.payload.get("text", "")).strip()
        if not text:
            return
        reply_to = str(event.payload.get("request_id") or event.event_id)
        session_id = event.payload.get("session_id")
        scope = _scope(session_id, reply_to)
        context = self._context(session_id)
        self.sync_organ_profiles()

        # Step 1: Millisecond spreading activation (HippoRAG 2 style)
        trace = await asyncio.to_thread(self._activator.activate, self._store, text, top_k=3)
        self._bus.emit_nowait(
            NeuralEvent(
                kind=EventKind.NEURON_ACTIVATED,
                lamp=SignalLamp.GREEN,
                source="activator",
                payload={**trace.to_dict(), **scope},
            )
        )

        # Step 2: Assemble clean 4-item desktop (zero stale prefix bloat)
        route = None
        if isinstance(self._llm, TopicRouter) and context.desktop.should_route_with_llm(text, trace.top_nodes):
            route = await self._llm.route_topic(text, context.desktop.list_topic_summaries())
        desktop = context.desktop.build(
            current_input=text,
            active_tasks=[task for task in self._active_tasks.values() if task.session_id == session_id],
            lit_neurons=trace.top_nodes,
            organs=self._organs,
            available_peers=self._peers.candidates(text) if self._peers else None,
            route=route,
        )
        if self._conversations is not None and session_id:
            try:
                desktop.recent_sessions = await asyncio.to_thread(
                    self._conversations.list_recent_session_summaries, exclude_session_id=session_id, limit=3,
                )
            except Exception:
                logger.exception("Failed to read the workspace session directory for %s", session_id)
        if self._plan_organ:
            desktop.plan_organ_ids = sorted(self._plan_organ.cerebellum.organ_ids)
        desktop.active_combo_ids = [
            active.neuron.neuron_id for active in desktop.lit_neurons
            if (active.neuron.topic_key or "").startswith("cli_combo_") and any(
                edge.status == SynapseStatus.ACTIVE and edge.edge_id.startswith("cli_combo:")
                for edge in self._store.get_adjacent_synapses([active.neuron.neuron_id], limit_per_direction=12)
            )
        ]
        for candidate in desktop.available_organs:
            if candidate["organ_id"] in CLI_ORGAN_LABELS:
                candidate["core_summary"] = self._organ_summary(self._organs[candidate["organ_id"]])
        if self._peers and desktop.is_material_followup and desktop.topic_id in context.pending_peer_topics:
            peer_id, capability = context.pending_peer_topics[desktop.topic_id]
            desktop.available_peers = [
                peer for peer in self._peers.candidates(f"{peer_id} {PEER_CAPABILITY_LABELS[capability]}")
                if peer.peer_id == peer_id and peer.capability == capability
            ]
        self._emit_desktop(desktop, scope)

        preference = explicit_organ_preference(text) if self._organ_records is not None else None
        if preference and preference[0] in self._organs:
            self._organ_records.set_user_profile(preference[0], text, preference[1])
            response = f"记住了。{text.strip()}"
            context.desktop.append_turn("user", text, topic_id=desktop.topic_id, request_id=reply_to)
            context.desktop.append_turn("assistant", response, topic_id=desktop.topic_id, request_id=reply_to)
            self._bus.emit_nowait(NeuralEvent(
                EventKind.SYNAPSE_UPDATED, SignalLamp.GREEN, "organ_profiles",
                {"reason": "organ_profile_preference", "organ_id": preference[0], **scope},
            ))
            self._emit_reply(response, SignalLamp.YELLOW, extra={"reply_to": reply_to, **scope})
            return

        continuation = context.pending_cli_topics.get(desktop.topic_id) if desktop.is_material_followup else None
        if continuation is not None and (cli_organ := self._organs.get(continuation.organ_id)) is not None:
            context.desktop.append_turn("user", text, topic_id=desktop.topic_id, request_id=reply_to)
            ticket = replace(
                continuation, task_id=f"task_{uuid.uuid4().hex[:16]}", session_id=session_id, request_id=reply_to,
                instruction=f"{continuation.instruction}\n\n用户补充的材料\n{text}",
                user_request=f"{continuation.user_request}\n\n{text}",
            )
            context.pending_cli_topics.pop(desktop.topic_id)
            self._dispatch_or_hold(cli_organ, ticket, f"已把补充材料交给{cli_organ.display_name}。", "", reply_to)
            return

        # Immediate negative feedback reflex if user corrects previous turn
        if _CORRECTION.match(text) and context.last_used_edges and desktop.topic_id == context.last_topic:
            penalized = self._plasticity.apply_outcome(self._store, context.last_used_edges, success=False)
            if penalized:
                self._bus.emit_nowait(
                    NeuralEvent(
                        kind=EventKind.SYNAPSE_UPDATED,
                        lamp=SignalLamp.YELLOW,
                        source="plasticity",
                        payload={
                            "reason": "user_correction",
                            "updated_synapses": [s.to_dict() for s in penalized],
                        },
                    )
                )

        # Step 3: Lightweight LLM decision
        decision, desktop, read_only_search = await self._decide_with_recall(context.desktop, desktop, session_id, scope)
        used_edges = decision.used_edge_ids
        context.last_used_edges = list(used_edges)
        context.last_topic = desktop.topic_id

        # Optional: Encode newly taught habit & expire old conflicting habit (Graphiti temporal lock)
        saved_habit_summary = ""
        new_neuron: Neuron | None = None
        if decision.learned_habit is not None:
            anchor_id = next(
                (node.neuron.neuron_id for node in trace.top_nodes if node.neuron.neuron_type == NeuronType.CONCEPT),
                None,
            )
            new_neuron, new_syns, expired_syns = self._plasticity.encode_new_habit(
                self._store, decision.learned_habit, anchor_concept_id=anchor_id
            )
            saved_habit_summary = new_neuron.core_summary
            self._bus.emit_nowait(
                NeuralEvent(
                    kind=EventKind.SYNAPSE_UPDATED,
                    lamp=SignalLamp.YELLOW,
                    source="plasticity",
                    payload={
                        "reason": "habit_encoded",
                        "new_neuron": new_neuron.to_dict(),
                        "new_synapses": [s.to_dict() for s in new_syns],
                        "expired_synapses": [s.to_dict() for s in expired_syns],
                    },
                )
            )

        reply_text = decision.reply_text
        if decision.forgotten_habit_id is not None:
            forgotten, expired = self._store.forget_habit(decision.forgotten_habit_id, utc_now_iso())
            if forgotten is None:
                reply_text = "这条偏好已经停用，或当前找不到。"
            else:
                reply_text = f"已停用「{forgotten.title}」。"
                self._bus.emit_nowait(NeuralEvent(
                    EventKind.SYNAPSE_UPDATED, SignalLamp.YELLOW, "plasticity",
                    {"reason": "habit_forgotten", "neuron": forgotten.to_dict(),
                     "expired_synapses": [synapse.to_dict() for synapse in expired]},
                ))

        context.desktop.append_turn("user", text, topic_id=desktop.topic_id, request_id=reply_to)

        # Step 4: Execute decision (fast reply vs non-blocking organ dispatch)
        known_tasks = (*self._active_tasks.values(), *self._recent_tasks)
        if decision.action == ActionType.DISPATCH_PLAN and self._plan_organ and decision.plan_steps:
            plan_id = f"plan_{uuid.uuid4().hex[:16]}"
            instructions = "\n".join(
                f"{step.step_id} · {step.organ_id}\n{step.instruction}\n{step.verify_command or ''}"
                for step in decision.plan_steps
            )
            context_pack = _build_context_pack(desktop, decision, new_neuron, known_tasks, session_id, "")
            plan = LimbPlan(
                plan_id, text, decision.plan_steps, topic_id=desktop.topic_id,
                verify_command=decision.verify_command, context_pack=context_pack, **scope,
            )
            ticket = OrganTicket(
                plan_id, self._plan_organ.organ_id, f"{instructions}\n{plan.verify_command or ''}",
                user_request=text, used_edge_ids=list(used_edges), topic_id=desktop.topic_id, limb_plan=plan,
                session_id=session_id, request_id=reply_to, context_pack=context_pack,
            )
            self._dispatch_or_hold(self._plan_organ, ticket, reply_text, saved_habit_summary, reply_to)
            return
        organ = None
        peer_capability = None
        if decision.action == ActionType.DISPATCH_ORGAN and decision.target_organ:
            organ = self._organs.get(decision.target_organ)
            if self._organ_records is not None and decision.expected_result in {"file", "code_change"} and not any(
                label.casefold() in text.casefold() for label in CLI_ORGAN_LABELS.values()
            ):
                for tag in organ_task_tags(text):
                    preferred = self._organs.get(self._organ_records.preferred_organ(tag) or "")
                    if preferred and self._organ_availability(preferred)["available"]:
                        organ = preferred
                        reply_text = f"交给{organ.display_name}处理。"
                        break
        elif decision.action == ActionType.ASK_PEER:
            peer_capability = decision.peer_capability or "research"
            if self._peers and decision.target_organ and decision.organ_instruction:
                organ = self._peers.organ(decision.target_organ, peer_capability)
            if organ is None:
                reply_text = "这位同伴目前不可用。"
        if organ is not None:
            instruction = decision.organ_instruction or text
            context_pack = (
                None if peer_capability
                else _build_context_pack(desktop, decision, new_neuron, known_tasks, session_id, instruction)
            )
            ticket = OrganTicket(
                task_id=f"task_{uuid.uuid4().hex[:16]}",
                organ_id=organ.organ_id,
                instruction=instruction,
                user_request=text,
                used_edge_ids=list(used_edges),
                skill_doc_path=organ.skill_doc_path,
                source_needed=decision.source_needed,
                expected_result=decision.expected_result,
                verify_command=decision.verify_command,
                scope_paths=list(decision.scope_paths),
                topic_id=desktop.topic_id,
                peer_capability=peer_capability,
                peer_id=decision.target_organ if peer_capability else None,
                session_id=session_id,
                request_id=reply_to,
                read_only=read_only_search,
                context_pack=context_pack,
            )
            self._dispatch_or_hold(organ, ticket, reply_text, saved_habit_summary, reply_to)
        else:
            context.desktop.append_turn("assistant", reply_text, topic_id=desktop.topic_id, request_id=reply_to)
            self._emit_reply(reply_text, SignalLamp.YELLOW, extra={
                "reply_to": reply_to, **scope,
            })

    def _dispatch_or_hold(
        self, organ: OrganPlugin, ticket: OrganTicket, ack_text: str,
        saved_habit_summary: str, reply_to: str,
    ) -> None:
        verdict = self._spinal.check_or_hold(ticket)
        if not verdict.allowed:
            self._held_organs[ticket.task_id] = organ
            hold_msg = f"这项操作需要你的批准。{verdict.reason}"
            if saved_habit_summary:
                hold_msg += f"\n记住了。{saved_habit_summary}"
            self._context(ticket.session_id).desktop.append_turn(
                "assistant", hold_msg, topic_id=ticket.topic_id, request_id=ticket.request_id,
            )
            scope = _scope(ticket.session_id, ticket.request_id)
            self._bus.emit_nowait(
                NeuralEvent(
                    kind=EventKind.SPINAL_HOLD,
                    lamp=SignalLamp.RED,
                    source="spinal_guard",
                    payload={
                        "task_id": ticket.task_id,
                        "organ_id": organ.organ_id,
                        "organ_name": organ.display_name,
                        "user_request": ticket.user_request,
                        "instruction": ticket.approval_instruction,
                        "reason": verdict.reason,
                        "matched_rule": verdict.matched_rule,
                        **scope,
                    },
                )
            )
            self._emit_reply(hold_msg, SignalLamp.RED, extra={
                "held_task_id": ticket.task_id, "reply_to": reply_to, **scope,
            })
            return

        self._start_task(organ, ticket, ack_text, reply_to)

    def _start_task(
        self, organ: OrganPlugin, ticket: OrganTicket, ack_text: str, reply_to: str | None = None,
    ) -> None:
        item = ActiveTaskItem(
            task_id=ticket.task_id,
            organ_id=organ.organ_id,
            organ_name=organ.display_name,
            one_line_status="已接单",
            request=ticket.user_request or ticket.instruction,
            activity=["已接单"],
            session_id=ticket.session_id,
            request_id=ticket.request_id,
            topic_id=ticket.topic_id,
        )
        self._active_tasks[ticket.task_id] = item
        self._context(ticket.session_id).desktop.append_turn(
            "assistant", ack_text, topic_id=ticket.topic_id, request_id=ticket.request_id,
        )
        self._bus.emit_nowait(NeuralEvent(
            EventKind.ORGAN_DISPATCH, SignalLamp.GREEN, "supervisor", item.to_dict(),
        ))
        self._emit_reply(ack_text, SignalLamp.YELLOW, extra={
            "dispatched_task_id": ticket.task_id,
            "reply_to": reply_to or ticket.request_id,
            **_scope(ticket.session_id, ticket.request_id),
        })

        bg = asyncio.create_task(self._execute_organ_isolated(organ, ticket), name=f"organ-{ticket.task_id}")
        self._bg_tasks.add(bg)
        bg.add_done_callback(self._bg_tasks.discard)

    async def _execute_organ_isolated(self, organ: OrganPlugin, ticket: OrganTicket) -> None:
        try:
            result = await organ.execute(ticket)
            if not result.used_edge_ids:
                result.used_edge_ids = list(ticket.used_edge_ids)
        except Exception:
            logger.exception("Organ task failed: %s", ticket.task_id)
            result = OrganResult(
                task_id=ticket.task_id,
                organ_id=organ.organ_id,
                success=False,
                one_line_summary=f"{organ.display_name}运行失败。你可以让我再试一次。",
                lamp=SignalLamp.RED,
                used_edge_ids=list(ticket.used_edge_ids),
            )
        task = self._active_tasks.pop(ticket.task_id)
        if self._organ_records is not None and (record := execution_record(ticket, result)):
            try:
                self._organ_records.save_execution_record(record)
            except Exception:
                logger.exception("Could not persist organ execution receipt: %s", ticket.task_id)
        self._rejected_actions = {key for key in self._rejected_actions if key[0] != ticket.task_id}
        task.status = (
            "needs_input" if result.needs_input else "completed" if result.success
            else "cancelled" if result.baseline_approved is False
            else "rejected" if result.merge_approved is False else "failed"
        )
        task.one_line_status = result.one_line_summary
        if not result.success or not task.final_text:
            task.final_text = result.one_line_summary
        for feed_item in task.feed:
            if feed_item.get("status") == "running":
                feed_item["status"] = "error"
        task.artifact_paths = list(dict.fromkeys([*task.artifact_paths, *result.artifact_paths]))
        self._recent_tasks.appendleft(task)
        if result.needs_input and result.cli_session_id:
            context = self._context(ticket.session_id)
            context.pending_cli_topics[ticket.topic_id] = replace(
                ticket, cli_session_id=result.cli_session_id, worktree=result.worktree,
                worktree_key=ticket.worktree_key or ticket.task_id,
            )
            if len(context.pending_cli_topics) > 8:
                context.pending_cli_topics.pop(next(iter(context.pending_cli_topics)))
        self._bus.emit_nowait(
            NeuralEvent(
                kind=EventKind.ORGAN_RESULT,
                lamp=result.lamp,
                source=organ.organ_id,
                payload={
                    "result": result,
                    "topic_id": ticket.topic_id,
                    "learning_outcome": result.learning_outcome,
                    "task_id": result.task_id,
                    "organ_id": result.organ_id,
                    "task": task.to_dict(),
                    "needs_input": result.needs_input,
                    "success": result.success,
                    "expected_result": ticket.expected_result,
                    "peer_id": ticket.peer_id,
                    "peer_capability": ticket.peer_capability,
                    "one_line_summary": result.one_line_summary,
                    "detail_file_path": result.detail_file_path,
                    **_scope(ticket.session_id, ticket.request_id),
                },
            )
        )

    async def _on_organ_result(self, event: NeuralEvent) -> None:
        result: OrganResult = event.payload["result"]
        updated = (
            [] if result.learning_outcome is None
            else self._plasticity.apply_outcome(self._store, result.used_edge_ids, success=result.learning_outcome)
        )
        if updated:
            self._bus.emit_nowait(
                NeuralEvent(
                    kind=EventKind.SYNAPSE_UPDATED,
                    lamp=SignalLamp.GREEN,
                    source="plasticity",
                    payload={
                        "reason": "task_success" if result.learning_outcome else "task_failure",
                        "updated_synapses": [s.to_dict() for s in updated],
                    },
                )
            )

        msg = result.one_line_summary
        context = self._context(event.payload.get("session_id"))
        topic = event.payload.get("topic_id")
        request_id = event.payload.get("request_id") or event.payload.get("task", {}).get("request_id")
        context.desktop.append_turn("assistant", msg, topic_id=topic, request_id=request_id)
        if result.needs_input and isinstance(topic, str):
            context.desktop.note_missing_input(topic)
        if isinstance(topic, str) and (peer_id := event.payload.get("peer_id")):
            if result.needs_input:
                context.pending_peer_topics[topic] = (peer_id, event.payload["peer_capability"])
                if len(context.pending_peer_topics) > 8:
                    context.pending_peer_topics.pop(next(iter(context.pending_peer_topics)))
            else:
                context.pending_peer_topics.pop(topic, None)
        self._save_context(event.payload.get("session_id"))
        extra = {"task_id": result.task_id, **_scope(event.payload.get("session_id"), event.payload.get("request_id"))}
        busy = self._answering or self._bus.waiting_for_conversation
        if result.lamp == SignalLamp.YELLOW and (self._focus_dnd_mode or busy) and not result.needs_input:
            self._deferred_yellow_notices.append((msg, extra))
        elif result.lamp != SignalLamp.GREEN or result.needs_input:
            self._emit_reply(msg, result.lamp, extra=extra)

    async def _on_approval_resolved(self, event: NeuralEvent) -> None:
        task_id = str(event.payload.get("task_id", ""))
        approved = event.payload.get("approved") is True
        popped = self._spinal.pop_held_ticket(task_id)
        if popped is None:
            return

        ticket, _ = popped
        pending = self._tool_approvals.pop(task_id, None)
        scope = _scope(ticket.session_id, ticket.request_id)
        release = {"task_id": task_id, "approved": approved, **scope}
        if pending:
            release["parent_task_id"] = pending.parent_task_id
        self._bus.emit_nowait(NeuralEvent(EventKind.SPINAL_RELEASED, SignalLamp.GREEN, "spinal_guard", release))
        if pending is not None:
            parent_id = pending.parent_task_id
            if not approved:
                self._rejected_actions.add((parent_id, pending.action))
            task = self._active_tasks.get(parent_id)
            if task and not any(p.parent_task_id == parent_id for p in self._tool_approvals.values()):
                task.status = "running"
                step = "工具已获批准" if approved else "工具已拒绝，正在检查可行操作"
                self.report_task_progress(parent_id, task.organ_id, step)
            if not pending.decision.done():
                pending.decision.set_result(approved)
            return

        organ = self._held_organs.pop(task_id, None) or self._organs.get(ticket.organ_id)
        if approved and organ is not None:
            self._start_task(organ, ticket, f"已批准，{organ.display_name}开始处理。")
            self._save_context(ticket.session_id)
        else:
            item = ActiveTaskItem(
                task_id=ticket.task_id,
                organ_id=ticket.organ_id,
                organ_name=organ.display_name if organ else "专员",
                one_line_status="已取消",
                request=ticket.user_request or ticket.instruction,
                status="cancelled",
                activity=["等待审批", "已取消"],
                session_id=ticket.session_id,
                request_id=ticket.request_id,
                topic_id=ticket.topic_id,
            )
            self._recent_tasks.appendleft(item)
            self._emit_task_progress(item)
            self._emit_reply("好的，任务已取消。", SignalLamp.YELLOW, extra={"task_id": task_id, **scope})

    async def _on_cron_tick(self, event: NeuralEvent) -> None:
        check_name = str(event.payload.get("check_name", "日常健康巡检"))
        anomaly = bool(event.payload.get("anomaly", False))
        detail = str(event.payload.get("detail", "一切指标正常"))
        if anomaly:
            self._emit_reply(f"{check_name}发现异常。{detail}", SignalLamp.RED)
        # Routine normal cron check stays GREEN & silent on the bus (zero user disturbance).

    def _emit_reply(self, text: str, lamp: SignalLamp, extra: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"text": text}
        if extra:
            payload.update(extra)
        self._bus.emit_nowait(
            NeuralEvent(
                kind=EventKind.BRAIN_REPLY,
                lamp=lamp,
                source="supervisor",
                payload=payload,
            )
        )
