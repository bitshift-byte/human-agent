"""Cohesive coordinator for memory assembly, sawtooth context epochs, recall loops, and session context persistence."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import asdict, replace
from typing import TYPE_CHECKING, Any

from human_agent.contracts import (
    ActionType,
    BrainDecision,
    BrainState,
    DesktopSnapshot,
    EventKind,
    HandoffPacket,
    LEGACY_PLAN_FEEDBACK_LIMIT,
    LimbPlan,
    LimbStepSpec,
    NeuralEvent,
    OrganTicket,
    RecallRequest,
    SignalLamp,
    TaskContextPack,
    WorktreeSpec,
    estimate_text_tokens,
    restore_legacy_plan_feedback,
)
from human_agent.core.memory import strip_synced_section

from .context_epoch import ContextEpochManager
from .desktop_builder import DesktopBuilder
from .recall_helpers import (
    MAX_RECALL_STEPS,
    fetch_memory_episode,
    has_memory_pointers,
    recall_context,
)
from .reflection_state import ReflectionState

if TYPE_CHECKING:
    from .brain_loop import SupervisorBrain, _ConversationContext

logger = logging.getLogger("human_agent.core.supervisor.brain_loop")


_POST_LOOKUP_SEQ = ("然后", "之后", "接着", "查到后", "找到后", "查完后", "再", "并", "顺便")
_MUTATING_ACTION_VERBS = ("修改", "改掉", "改代码", "生成", "运行", "执行", "更新", "写入", "写文件", "删除", "提交", "部署")


def _has_post_lookup_mutation(text: str) -> bool:
    for connector in _POST_LOOKUP_SEQ:
        idx = text.find(connector)
        while idx != -1:
            tail = text[idx + len(connector):idx + len(connector) + 40]
            if any(verb in tail for verb in _MUTATING_ACTION_VERBS):
                return True
            idx = text.find(connector, idx + len(connector))
    return False


class ContextCoordinator:
    """Encapsulates conversation context lifecycle, memory assembly, epoch switching, and recall loops."""

    def __init__(self, brain: SupervisorBrain) -> None:
        self._brain = brain

    def get_latest_funnel(self, session_id: str | None = None) -> dict[str, int]:
        b = self._brain
        if session_id:
            funnel = b._session_state.latest_funnel.get(session_id)
            if funnel:
                return dict(funnel)
        default_funnel = b._session_state.latest_funnel.get("default")
        if default_funnel:
            return dict(default_funnel)
        for value in reversed(list(b._session_state.latest_funnel.values())):
            if value:
                return dict(value)
        return {}

    def get_latest_memory_context(self, session_id: str | None = None) -> dict[str, Any] | None:
        b = self._brain
        if b._memory_engine is None:
            return None
        key = session_id or "default"
        if b._conversations is not None and b._conversations.get_session(key) is None:
            return None
        saved = b._conversations.get_context(key) if b._conversations else None
        saved_desktop = saved.get("desktop") if isinstance(saved, dict) and isinstance(saved.get("desktop"), dict) else {}
        if key in b._session_state.latest_memory_meta:
            scoped_topic, last_query = b._session_state.latest_memory_meta[key]
            topic_id = scoped_topic.split("::", 1)[1] if "::" in scoped_topic else scoped_topic
        else:
            topic_id = saved_desktop.get("topic") or saved_desktop.get("topic_id") or key
            scoped_topic, last_query = f"{key}::{topic_id}", ""
        if b._session_state.context_epoch_mode == "on":
            bundle = b._memory_engine.select_epoch_context(
                session_id=key, topic_id=scoped_topic, project_key=b._project_key, query=last_query,
                policy=b._session_state.window_policy, persist_new_topic=True,
            )
        else:
            bundle = b._memory_engine.assemble_context(
                session_id=key, topic_id=scoped_topic, project_key=b._project_key, query=last_query,
            )
        result = bundle.to_dict()

        ctx = b._session_state.default_context if key == "default" else b._session_state.contexts.get(key)
        epoch_dict: dict[str, Any] | None = None
        if ctx is not None:
            epoch_state = ctx.epoch.get_epoch(topic_id)
            if epoch_state is not None:
                epoch_dict = epoch_state.to_dict()
        if epoch_dict is None and isinstance(saved, dict):
            raw_epoch = saved.get("context_epoch")
            if isinstance(raw_epoch, dict) and isinstance(raw_epoch.get("epochs"), dict):
                candidate = raw_epoch["epochs"].get(topic_id)
                if isinstance(candidate, dict):
                    epoch_dict = dict(candidate)
        if epoch_dict is None and b._session_state.context_epoch_mode == "on":
            epoch_dict = {
                "epoch_id": "",
                "topic_id": topic_id,
                "epoch_event": "cold_start",
                "estimated_tokens": bundle.budget.used_total,
                "base_budget": b._session_state.window_policy.base_budget,
                "high_water": b._session_state.window_policy.high_water,
                "folded_episode_ids": list(bundle.folded_episode_ids),
                "omitted_index": [item.to_dict() for item in bundle.omitted_index],
            }

        result["context_epoch"] = epoch_dict
        result["context_epoch_mode"] = b._session_state.context_epoch_mode
        result["context_window"] = {
            "model_window": b._session_state.window_policy.model_window,
            "base_budget": b._session_state.window_policy.base_budget,
            "high_water": b._session_state.window_policy.high_water,
        }
        result["omitted_index"] = (
            list(epoch_dict.get("omitted_index") or []) if isinstance(epoch_dict, dict) else []
        ) or list(result.get("omitted_index") or [])
        result["folded_episode_ids"] = (
            list(epoch_dict.get("folded_episode_ids") or []) if isinstance(epoch_dict, dict) else []
        ) or list(result.get("folded_episode_ids") or [])
        merged_funnel = dict(result.get("funnel") or {})
        merged_funnel.update(b._session_state.latest_funnel.get(key) or {})
        result["funnel"] = merged_funnel
        result["desktop_context"] = {
            "other_topics": list(saved_desktop.get("other_topics") or []) if isinstance(saved_desktop.get("other_topics"), list) else [],
            "recent_sessions": list(saved_desktop.get("recent_sessions") or []) if isinstance(saved_desktop.get("recent_sessions"), list) else [],
            "recalled_notes": list(saved_desktop.get("recalled_notes") or []) if isinstance(saved_desktop.get("recalled_notes"), list) else [],
        }
        return result

    def schedule_memory_ingest(
        self,
        *,
        session_id: str | None,
        topic_id: str,
        user_text: str,
        assistant_text: str,
        artifact_paths: list[str] | None = None,
        episode_id: str | None = None,
    ) -> None:
        b = self._brain
        if b._stopping or b._memory_engine is None or not user_text.strip():
            return
        sid = session_id or "default"
        scoped_topic = f"{sid}::{topic_id or sid}"
        safe_sid = "".join(ch if (ch.isascii() and ch.isalnum()) or ch in "_-" else "_" for ch in sid)
        scoped_episode_id = f"{episode_id}__{safe_sid}" if episode_id else None
        if episode_id and (
            "__" in episode_id or "__" in safe_sid or episode_id.endswith("_")
            or safe_sid.startswith("_") or safe_sid != sid
        ):
            # Legacy IDs are readable but ambiguous when the separator can occur in either component.
            key = json.dumps([episode_id, sid], ensure_ascii=False).encode()
            scoped_episode_id = "ep_pair_" + hashlib.sha256(key).hexdigest()[:32]
        lock = b._context(session_id).memory_lock
        engine = b._memory_engine

        async def _run() -> None:
            try:
                async with lock:
                    await asyncio.to_thread(
                        engine.ingest_episode, session_id=sid, topic_id=scoped_topic,
                        project_key=b._project_key, user_text=user_text, assistant_text=assistant_text,
                        artifact_paths=artifact_paths, episode_id=scoped_episode_id,
                        skip_milestone_compaction=(b._session_state.context_epoch_mode == "on"),
                    )
            except Exception:
                logger.exception("Async HCME v2 memory ingestion failed for %s", sid)

        task = asyncio.create_task(_run(), name=f"hcme-ingest-{sid}-{scoped_episode_id}")
        b._session_state.memory_writes[task] = sid
        task.add_done_callback(b._session_state.memory_writes.pop)

    async def wait_for_memory_writes(self, session_id: str | None = None) -> None:
        b = self._brain
        # Cancelling a to_thread awaiter would leave the SQLite writer running.
        while pending := [
            task for task, sid in b._session_state.memory_writes.items()
            if not task.done() and (session_id is None or sid == session_id)
        ]:
            await asyncio.wait(pending)

    def propagate_invalidation(self, *, reason: str, retired_text: str = "") -> dict[str, int]:
        """Invalidate precompiled workspace summaries and purge matching recalled notes across sessions."""
        b = self._brain
        invalidated = 0
        if b._memory_engine is not None:
            try:
                invalidated = b._memory_engine.invalidate_workspace_summaries(
                    project_key=b._project_key, reason=reason,
                )
            except Exception:
                logger.exception("Failed to invalidate workspace summaries for reason=%s", reason)
        purged = 0
        if retired_text.strip():
            for ctx in (b._session_state.default_context, *b._session_state.contexts.values()):
                purged += ctx.desktop.purge_recalled_matching(retired_text)
        return {"invalidated_summaries": invalidated, "purged_notes": purged}

    def read_pinned_user_profile(self) -> str:
        b = self._brain
        if b._memory_markdown is None:
            return ""
        try:
            doc = b._memory_markdown.read_document("user")
            stripped = strip_synced_section(doc.content)
            return stripped[:1800].strip()
        except Exception as exc:
            logger.warning("Failed to read pinned user profile (%s)", type(exc).__name__, exc_info=True)
            return ""

    def context(self, session_id: str | None, context_cls: type[_ConversationContext]) -> _ConversationContext:
        b = self._brain
        if session_id is None:
            return b._session_state.default_context
        cached = b._session_state.contexts.get(session_id)
        if cached is not None:
            return cached
        context = context_cls(epoch=ContextEpochManager(b._session_state.window_policy))
        saved = b._conversations.get_context(session_id) if b._conversations is not None else None
        if saved is not None:
            self.restore_completed_plan_feedback(session_id, saved["desktop"])
            context.desktop.restore_state(saved["desktop"])
            context.epoch.restore_state(saved.get("context_epoch"))
            try:
                context.reflections = ReflectionState.restore(saved, b._learning_scope, session_id)
            except (ValueError, TypeError, KeyError, AttributeError):
                logger.warning("Invalid reflection state for session %s", session_id, exc_info=True)
            if isinstance(saved.get("brain_state"), dict):
                try:
                    state = BrainState(**saved["brain_state"])
                    if state.phase in {"deciding", "held", "running", "reviewing"}:
                        state = replace(state, phase="interrupted", outcome="unknown", first_pass=None)
                    context.focus = state
                except (TypeError, ValueError):
                    logger.warning("Discarding invalid focus metadata")
            context.last_topic = saved["last_topic"]
            context.last_used_edges = saved["last_used_edges"]
            context.pending_peer_topics = {
                topic: (item[0], item[1]) for topic, item in saved.get("pending_peer_topics", {}).items()
            }
            context.last_dynamic_pass = {
                topic: (item[0], item[1]) for topic, item in saved.get("last_dynamic_pass", {}).items()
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
        b._session_state.contexts[session_id] = context
        return context

    def restore_completed_plan_feedback(self, session_id: str, desktop: dict[str, Any]) -> None:
        b = self._brain
        assert b._conversations is not None
        for _, history in desktop.get("topics", ()):
            for message in history:
                text = message.get("content", "")
                request_id = message.get("request_id")
                if message.get("role") != "assistant" or len(text) != LEGACY_PLAN_FEEDBACK_LIMIT or not request_id:
                    continue
                try:
                    turn = b._conversations.get_turn(session_id, request_id)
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

    def save_context(self, session_id: str | None) -> None:
        b = self._brain
        if session_id is None or b._conversations is None or session_id not in b._session_state.contexts:
            return
        context = b._session_state.contexts[session_id]
        try:
            b._conversations.save_context(session_id, {
                "desktop": context.desktop.export_state(),
                "context_epoch": context.epoch.export_state(),
                **context.reflections.export(),
                "brain_state": asdict(context.focus) if context.focus else None,
                "last_topic": context.last_topic,
                "last_used_edges": context.last_used_edges,
                "pending_peer_topics": context.pending_peer_topics,
                "pending_cli_topics": {topic: asdict(ticket) for topic, ticket in context.pending_cli_topics.items()},
                "last_dynamic_pass": context.last_dynamic_pass,
            })
        except Exception:
            logger.exception("Failed to save conversation context for %s", session_id)

    def emit_desktop(self, desktop: DesktopSnapshot, scope: dict[str, str], recall_outcome: str = "") -> None:
        b = self._brain
        funnel = desktop.memory_context.get("funnel") if isinstance(desktop.memory_context, dict) else None
        extra: dict[str, Any] = {"memory_funnel": dict(funnel)} if isinstance(funnel, dict) and funnel else {}
        if isinstance(desktop.context_epoch, dict):
            extra["context_epoch"] = {
                "epoch_id": desktop.context_epoch.get("epoch_id", ""),
                "epoch_event": desktop.context_epoch.get("epoch_event", ""),
                "estimated_tokens": desktop.context_epoch.get("estimated_tokens", 0),
                "base_budget": desktop.context_epoch.get("base_budget", 0),
                "high_water": desktop.context_epoch.get("high_water", 0),
                "omitted_count": len(desktop.omitted_index),
                "folded_count": len(desktop.context_epoch.get("folded_episode_ids") or ()),
            }
        b._bus.emit_nowait(NeuralEvent(
            EventKind.DESKTOP_ASSEMBLED, SignalLamp.GREEN, "desktop_builder",
            {**desktop.to_dict(), **scope, "recall_outcome": recall_outcome, **extra},
        ))

    async def with_memory_context(
        self,
        desktop: DesktopSnapshot,
        session_id: str | None,
        *,
        context: _ConversationContext | None = None,
        route_relation: str | None = None,
    ) -> DesktopSnapshot:
        b = self._brain
        if b._memory_engine is None:
            return desktop
        sid = session_id or "default"
        scoped_topic = f"{sid}::{desktop.topic_id or sid}"
        b._session_state.latest_memory_meta[sid] = (scoped_topic, desktop.current_input)

        if b._session_state.context_epoch_mode == "on":
            ctx = context or b._context(session_id)
            action = ctx.epoch.decide_action(
                desktop.topic_id,
                route_relation=route_relation,
                incoming_tokens=estimate_text_tokens(desktop.current_input),
            )
            if action != "append":
                await b.wait_for_memory_writes(sid)
                try:
                    bundle = await asyncio.to_thread(
                        b._memory_engine.select_epoch_context,
                        session_id=sid,
                        topic_id=scoped_topic,
                        project_key=b._project_key,
                        query=desktop.current_input,
                        policy=b._session_state.window_policy,
                        recent_turns_fallback=desktop.recent_turns,
                        persist_new_topic=False,
                    )
                except Exception:
                    logger.exception("Sawtooth epoch context selection failed")
                    return replace(desktop, memory_context=None, memory_fetch_available=False)
                anchor_ids = [item.episode_id for item in bundle.recent_episodes]
                omitted_dicts = [item.to_dict() for item in bundle.omitted_index]
                pinned_tokens = bundle.budget.zone_b_tokens + bundle.budget.zone_d_tokens
                epoch_state = ctx.epoch.begin_epoch(
                    desktop.topic_id,
                    event=action,
                    anchor_turns=bundle.hot_turns,
                    anchor_episode_ids=anchor_ids,
                    folded_episode_ids=bundle.folded_episode_ids,
                    omitted_index=omitted_dicts,
                    pinned_tokens=pinned_tokens,
                )
                bundle.epoch_event = action
                mc = bundle.to_dict()
                mc["context_epoch"] = epoch_state.to_dict()
                b._session_state.latest_funnel[sid] = dict(bundle.funnel)
                return replace(
                    desktop,
                    memory_context=mc,
                    memory_fetch_available=bool(has_memory_pointers(mc) or omitted_dicts or bundle.folded_episode_ids),
                    recent_turns=ctx.epoch.active_turns(desktop.topic_id),
                    context_epoch=epoch_state.to_dict(),
                    omitted_index=omitted_dicts,
                )
            # Append-only fast path: refresh pinned card/facts without altering prior history prefix.
            try:
                bundle = await asyncio.to_thread(
                    b._memory_engine.assemble_context,
                    session_id=sid,
                    topic_id=scoped_topic,
                    project_key=b._project_key,
                    query=desktop.current_input,
                    recent_turns_fallback=desktop.recent_turns,
                    persist_new_topic=False,
                )
            except Exception:
                logger.exception("HCME v2 fast-path context assembly failed")
                return replace(desktop, memory_context=None, memory_fetch_available=False)
            pinned_tokens = bundle.budget.zone_b_tokens + bundle.budget.zone_d_tokens
            epoch_state = ctx.epoch.mark_append_turn(desktop.topic_id, pinned_tokens=pinned_tokens)
            assert epoch_state is not None
            bundle.epoch_event = "append"
            mc = bundle.to_dict()
            omitted_dicts = list(epoch_state.omitted_index)
            mc["omitted_index"] = omitted_dicts
            mc["folded_episode_ids"] = list(epoch_state.folded_episode_ids)
            mc["context_epoch"] = epoch_state.to_dict()
            b._session_state.latest_funnel[sid] = dict(bundle.funnel)
            return replace(
                desktop,
                memory_context=mc,
                memory_fetch_available=bool(has_memory_pointers(mc) or omitted_dicts or epoch_state.folded_episode_ids),
                recent_turns=ctx.epoch.active_turns(desktop.topic_id),
                context_epoch=epoch_state.to_dict(),
                omitted_index=omitted_dicts,
            )

        try:
            bundle = await asyncio.to_thread(
                b._memory_engine.assemble_context,
                session_id=sid, topic_id=scoped_topic, project_key=b._project_key,
                query=desktop.current_input, recent_turns_fallback=desktop.recent_turns,
                # The worker thread may outlive a cancelled turn. Ingest persists the card.
                persist_new_topic=False,
            )
        except Exception:
            logger.exception("HCME v2 fast-path context assembly failed")
            return replace(desktop, memory_context=None, memory_fetch_available=False)
        mc = bundle.to_dict()
        if b._session_state.context_epoch_mode == "shadow":
            try:
                shadow_bundle = await asyncio.to_thread(
                    b._memory_engine.select_epoch_context,
                    session_id=sid,
                    topic_id=scoped_topic,
                    project_key=b._project_key,
                    query=desktop.current_input,
                    policy=b._session_state.window_policy,
                    recent_turns_fallback=desktop.recent_turns,
                    persist_new_topic=False,
                )
                mc["funnel"]["shadow_epoch_tokens"] = shadow_bundle.budget.used_total
                mc["funnel"]["shadow_omitted_count"] = len(shadow_bundle.omitted_index)
                mc["funnel"]["shadow_folded_count"] = len(shadow_bundle.folded_episode_ids)
            except Exception:
                logger.debug("Shadow epoch context calculation skipped", exc_info=True)
        b._session_state.latest_funnel[sid] = dict(mc["funnel"])
        turns = bundle.hot_turns
        if not bundle.working_state.goal_after_seq and len(turns) < len(desktop.recent_turns):
            turns = desktop.recent_turns
        return replace(desktop, memory_context=mc, memory_fetch_available=has_memory_pointers(mc), recent_turns=turns)

    def card_context(self, desktop: DesktopSnapshot, session: str | None) -> DesktopSnapshot:
        b = self._brain
        text = desktop.current_input
        if (
            not session or not b.goals or not b.goals.review or not b.skill_evolution
            or not hasattr(b.skill_evolution, "prepare_ticket")
            or not any(word in text for word in ("样式", "模板", "格式", "已启用的方法"))
            or any(word in text for word in ("上次的内容", "上一份内容", "对比", "回忆", "另一个", "上次的材料"))
        ):
            return desktop
        # Check existence only. This is not a grant, and the actual specialist is checked again.
        probe = OrganTicket(
            "preview", "organ_search_eyes", text, session_id=session,
            user_request=text, expected_result="file",
        )
        try:
            probe = b.skill_evolution.prepare_ticket(probe)
            if not probe.method_card_title:
                return desktop
            spec = b.goals.review.prepare(probe, None).requirements
            sources = spec.get("sources", [])
            if (
                len(sources) != 1 or not sources[0].get("digest") or spec.get("kind") != "card"
                or spec.get("title") != probe.method_card_title or spec.get("date_line") != 2
            ):
                return desktop
        except (OSError, ValueError):
            return desktop
        return replace(
            desktop, recall_available=False, memory_fetch_available=False,
            memory_context=None, recalled_notes=[], recent_turns=[], other_topics=[],
            recall_notice="本对话已有获批的两行日期模板。本次材料和输出文件均已指定，"
                          "直接按用户原话派发文件工单。由专员加载当前获批版本，勿套用其他对话的格式或日期。",
        )

    async def decide_with_recall(
        self, builder: DesktopBuilder, desktop: DesktopSnapshot, session_id: str | None, scope: dict[str, str],
    ) -> tuple[BrainDecision, DesktopSnapshot, bool]:
        b = self._brain
        desktop = self.card_context(replace(desktop, **scope), session_id)
        decision = await b._llm.decide(desktop)
        seen: set[tuple[str | None, str | None, str, str]] = set()
        missing_context = False
        outcome = ""
        while (
            (decision.action == ActionType.RECALL_CONVERSATION and desktop.recall_available)
            or (decision.action == ActionType.FETCH_MEMORY and desktop.memory_fetch_available)
        ):
            if decision.action == ActionType.FETCH_MEMORY:
                uri = (decision.memory_uri or "").strip()
                key = ("memory_fetch", None, "memory", uri.casefold())
                if key in seen:
                    outcome, notice = "duplicate", "同一条记忆指针已查过。"
                    can_fetch = False
                else:
                    seen.add(key)
                    desktop, outcome, notice = await fetch_memory_episode(
                        b._memory_engine, b._session_state.latest_memory_meta, builder, desktop, uri, session_id, log=logger,
                    )
                    missing_context = outcome in {"miss", "unavailable"}
                    can_fetch = outcome == "memory_fetch" and len(seen) < MAX_RECALL_STEPS
                can_recall = desktop.recall_available and len(seen) < MAX_RECALL_STEPS
                desktop = replace(
                    desktop,
                    recall_available=can_recall,
                    memory_fetch_available=can_fetch,
                    recall_notice=notice,
                )
            else:
                if outcome == "recent_hint":
                    desktop = builder.refresh_topic(desktop)
                request = decision.recall_request or RecallRequest()
                key = (request.topic_id, request.session_id, request.scope, (request.query or "").strip().casefold())
                if key in seen:
                    outcome, notice = "duplicate", "同一项历史已查过。"
                else:
                    seen.add(key)
                    desktop, outcome, notice = await recall_context(
                        b._conversations, builder, desktop, request, session_id,
                        memory_engine=b._memory_engine, project_key=b._project_key, log=logger,
                    )
                    if outcome == "switch_topic":
                        if desktop.unscoped_neurons is not None:
                            desktop = replace(desktop, lit_neurons=desktop.unscoped_neurons, unscoped_neurons=None)
                        desktop = await b._with_memory_context(desktop, session_id, route_relation="return")
                    missing_context = outcome in {"miss", "unavailable", "recent_hint"}
                can_recall = outcome in {"switch_topic", "pin_note", "recent_hint"} and len(seen) < MAX_RECALL_STEPS
                can_fetch = desktop.memory_fetch_available and len(seen) < MAX_RECALL_STEPS
                desktop = replace(
                    desktop,
                    recall_available=can_recall,
                    memory_fetch_available=can_fetch,
                    recall_notice=notice,
                )
            b._emit_desktop(desktop, scope, outcome)
            decision = await b._llm.decide(desktop)
        changes_habits = bool(decision.learned_habit or decision.forgotten_habit_id)
        read_only_search = bool(
            missing_context and decision.action == ActionType.DISPATCH_ORGAN and decision.expected_result == "inspect"
            and decision.target_organ == "organ_search_eyes" and not changes_habits and not decision.verify_command
            and not _has_post_lookup_mutation(desktop.current_input)
        )
        if decision.action in {ActionType.RECALL_CONVERSATION, ActionType.FETCH_MEMORY} or (missing_context and (
            (decision.action != ActionType.REPLY_NOW and not read_only_search) or changes_habits
        )):
            decision = BrainDecision(ActionType.REPLY_NOW, "你指的是哪项内容？给我一个标题或关键词，我可以接着查。")
        return decision, desktop, read_only_search
