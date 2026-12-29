"""Cohesive coordinator for per-turn decision orchestration, schedule actions, and reflective goal checks."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import nullcontext
from dataclasses import asdict, replace
from typing import TYPE_CHECKING, Any

from human_agent.contracts import (
    ActionType,
    BrainDecision,
    BrainState,
    CLI_ORGAN_LABELS,
    DesktopSnapshot,
    EventKind,
    LimbPlan,
    NeuralEvent,
    Neuron,
    NeuronType,
    OrganResult,
    OrganTicket,
    peer_capability_label,
    ReflectionKind,
    ScheduleActionRequest,
    SignalLamp,
    SynapseStatus,
    UserScheduleSpec,
    current_trace,
    explicit_organ_preference,
    observation_text,
    organ_task_tags,
    trace_span,
    utc_now_iso,
)
from human_agent.core.dynamic_organs import explicit_specialist_creation, has_specialist_gap
from human_agent.core.goals import BudgetStop
from human_agent.ports import OrganPlugin, TopicRouter

from .recall_helpers import build_context_pack
from .reflection_state import ReflectionState

if TYPE_CHECKING:
    from .brain_loop import SupervisorBrain, _ConversationContext

_CORRECTION_PREFIXES = ("不对", "搞错了", "做错了", "别这样")
_CORRECTION_LEADERS = ("刚才那个", "刚才的结果", "刚才")
_GENERAL_ORGANS = frozenset({*CLI_ORGAN_LABELS, "organ_acp", "organ_search_eyes", "organ_code_hands"})
logger = logging.getLogger(__name__)


def _is_direct_correction(text: str) -> bool:
    cleaned = text.strip()
    for leader in _CORRECTION_LEADERS:
        if cleaned.startswith(leader):
            cleaned = cleaned[len(leader):].lstrip("，, ")
            break
    for prefix in _CORRECTION_PREFIXES:
        if cleaned == prefix or (cleaned.startswith(prefix) and cleaned[len(prefix)] in "。！!，,：: \t\n"):
            return True
    return False


def _scope(session_id: str | None, request_id: str | None) -> dict[str, str]:
    return {"session_id": session_id, "request_id": request_id} if session_id and request_id else {}


class TurnCoordinator:
    """Encapsulates the user-message turn pipeline, schedule tool actions, and reflective goal checks."""

    def __init__(self, brain: SupervisorBrain) -> None:
        self._brain = brain

    def execute_schedule_action(self, req: ScheduleActionRequest, session_id: str | None) -> str:
        b = self._brain
        if b._user_schedules is None:
            return "定时任务管理当前未启用。"
        op = req.operation
        try:
            if op == "list":
                items = b._user_schedules.list_schedules()
                if not items:
                    return "当前还没有配置定时任务。"
                lines = [
                    f"- [{item.schedule_id}] {item.name}（`{item.cron_expr}` · {'运行中' if item.enabled else '已暂停'} · 已执行 {item.run_count} 次）"
                    for item in items[:20]
                ]
                return "当前定时任务列表：\n" + "\n".join(lines)
            if op == "create":
                saved = b._user_schedules.upsert_schedule(UserScheduleSpec(
                    schedule_id=(req.schedule_id or "").strip(),
                    name=(req.name or "").strip(),
                    prompt=(req.prompt or "").strip(),
                    cron_expr=(req.cron_expr or "").strip(),
                    timezone=(req.timezone or "Asia/Shanghai").strip(),
                    session_id=session_id,
                    enabled=True,
                    deliver_to_im=bool(req.deliver_to_im),
                ))
                return (
                    f"已创建定时任务「{saved.name}」（ID: `{saved.schedule_id}`，Cron: `{saved.cron_expr}` · {saved.timezone}）。"
                    f"到点会自动执行，敏感操作仍需你在工作台审批。"
                )
            if op in ("pause", "resume"):
                sid = (req.schedule_id or "").strip()
                updated = b._user_schedules.set_enabled(sid, op == "resume")
                return f"已{'恢复' if updated.enabled else '暂停'}定时任务「{updated.name}」（`{updated.schedule_id}`）。"
            if op == "delete":
                sid = (req.schedule_id or "").strip()
                if b._user_schedules.delete_schedule(sid):
                    return f"已删除定时任务 `{sid}`。"
                return f"找不到定时任务 `{sid}`。"
            return f"不支持的定时任务操作：{op}。"
        except (KeyError, ValueError) as exc:
            return f"未能完成定时任务操作：{exc}"

    async def process_user_message(self, event: NeuralEvent) -> None:
        b = self._brain
        text = str(event.payload.get("text", "")).strip()
        if not text:
            return
        reply_to = str(event.payload.get("request_id") or event.event_id)
        session_id = event.payload.get("session_id")
        scope = _scope(session_id, reply_to)
        context = b._context(session_id)
        context.focus = BrainState(reply_to, "", text[:160], "deciding")
        b.sync_organ_profiles()
        b.refresh_dynamic_organs()
        goal_step = event.source == "goal_step"
        wake_message = ""
        if b.dynamic_organs and not goal_step:
            try:
                revived = b.dynamic_organs.wake_named(text)
                if revived and revived[1]:
                    wake_message = f"已恢复「{revived[0].display_name}」。"
            except ValueError as exc:
                wake_message = str(exc)

        with trace_span():
            trace, desktop, vertical_ids = await self._activate_and_build_desktop(
                text=text, session_id=session_id, reply_to=reply_to, scope=scope,
                context=context, goal_step=goal_step,
            )
        if context.focus and context.focus.request_id == reply_to:
            b._loop.focus(desktop, session_id, reply_to)
        if self._handle_fast_turn_intercepts(
            text=text, session_id=session_id, reply_to=reply_to, scope=scope,
            context=context, desktop=desktop, goal_step=goal_step, wake_message=wake_message,
        ):
            return

        # Step 3: Lightweight LLM decision
        try:
            with trace_span(), (b.goals.account(session_id, reply_to) if b.goals and goal_step else nullcontext()):
                decision, desktop, read_only_search = await b._decide_with_recall(
                    context.desktop, desktop, session_id, scope,
                )
        except BudgetStop as exc:
            b._emit_reply(str(exc), SignalLamp.YELLOW, extra={"reply_to": reply_to, "failed": True, **scope})
            return

        if goal_step:
            # Confirming a plan is scoped to its visible steps, never to durable settings.
            if decision.action not in (ActionType.REPLY_NOW, ActionType.DISPATCH_ORGAN, ActionType.DISPATCH_PLAN):
                b._emit_reply(
                    "此步骤需要单独发起，目标计划已停止。", SignalLamp.YELLOW,
                    extra={"reply_to": reply_to, "failed": True, **scope},
                )
                return
            decision = replace(
                decision, learned_habit=None, forgotten_habit_id=None, prospective_intention=None,
                schedule_action=None, create_specialist=None, spawn_specialist=None,
            )

        if context.focus and context.focus.request_id == reply_to:
            b._loop.focus(desktop, session_id, reply_to)
            context.focus = replace(context.focus, action=decision.action.value)
        await self._execute_decision(
            decision=decision, trace=trace, desktop=desktop, context=context,
            text=text, session_id=session_id, reply_to=reply_to, scope=scope,
            goal_step=goal_step, read_only_search=read_only_search, vertical_ids=vertical_ids,
        )

    async def _activate_and_build_desktop(
        self, *, text: str, session_id: str | None, reply_to: str,
        scope: dict[str, str], context: _ConversationContext, goal_step: bool,
    ) -> tuple[Any, DesktopSnapshot, set[str]]:
        b = self._brain
        # Step 1: Millisecond spreading activation (HippoRAG 2 style)
        trace = await asyncio.to_thread(
            b._activator.activate, b._store, text, top_k=3, rank_candidates=b._rank_experience,
            **({"organ_specs": b._organ_state.all_dynamic_specs} if b._organ_state.all_dynamic_specs else {}),
        )
        # Step 2: Assemble clean 4-item desktop (zero stale prefix bloat)
        route = None
        if not goal_step and isinstance(b._llm, TopicRouter) and context.desktop.should_route_with_llm(text, trace.top_nodes):
            route = await b._llm.route_topic(text, context.desktop.list_topic_summaries())
        if route and route.relation == "revise_goal":
            await b.wait_for_memory_writes(session_id or "default")
        desktop = context.desktop.build(
            current_input=text,
            active_tasks=[
                task for task in b._task_state.active_tasks.values()
                if task.session_id == session_id and task.task_id not in context.superseded_tasks
            ],
            lit_neurons=trace.top_nodes,
            organs=b._organ_state.organs,
            available_peers=b._peers.candidates(text) if b._peers else None,
            route=route,
        )
        if (b.delivery and session_id and not goal_step and not (route and route.relation == "revise_goal")
                and any(n.neuron.neuron_type == NeuronType.CONCEPT for n in trace.top_nodes)):
            try:
                links = await asyncio.to_thread(b.delivery.associations, session_id, desktop.topic_id)
                if links:
                    trace = await asyncio.to_thread(
                        b._activator.associate, b._store, trace, links, rank_candidates=b._rank_experience,
                    )
                    desktop = replace(desktop, unscoped_neurons=desktop.lit_neurons,
                                      lit_neurons=list(trace.top_nodes))
            except Exception:
                logger.exception("Could not apply scoped associations, retaining original activation")
        b._bus.emit_nowait(NeuralEvent(
            EventKind.NEURON_ACTIVATED, SignalLamp.GREEN, "activator", {**trace.to_dict(), **scope},
        ))
        if not goal_step:
            self.reflect_choices(
                session_id, desktop.topic_id, reply_to, text,
                revised=bool(route and route.relation == "revise_goal"),
                answered=desktop.is_material_followup,
            )
        if route and route.relation == "revise_goal":
            topic = desktop.topic_id
            if b.delivery:
                b.delivery.revise_topic(session_id, topic, reply_to)
            context.epoch.invalidate_topic(topic)
            context.pending_cli_topics.pop(topic, None)
            context.pending_peer_topics.pop(topic, None)
            known = (*b._task_state.active_tasks.values(), *b._task_state.recent_tasks)
            context.superseded_tasks.intersection_update(task.task_id for task in known)
            context.superseded_tasks.update(
                task.task_id for task in known
                if task.session_id == session_id and task.topic_id == topic
            )
            desktop.task_board = [task for task in desktop.task_board if task.task_id not in context.superseded_tasks]
            if b._memory_engine is not None:
                sid = session_id or "default"
                async with context.memory_lock:
                    revision = asyncio.create_task(asyncio.to_thread(
                        b._memory_engine.revise_goal, f"{sid}::{topic or sid}", desktop.current_goal,
                        project_key=b._project_key,
                    ))
                    try:
                        await asyncio.shield(revision)
                    except asyncio.CancelledError:
                        # The SQLite worker cannot be cancelled. Finish this edit before releasing its lock.
                        await revision
                        b._save_context(session_id)
                        raise
            # A user may cancel generation while the model is still answering.
            b._save_context(session_id)
        if b._conversations is not None and session_id:
            try:
                desktop.recent_sessions = await asyncio.to_thread(
                    b._conversations.list_recent_session_summaries, exclude_session_id=session_id, limit=3,
                )
            except Exception:
                logger.exception("Failed to read the workspace session directory for %s", session_id)
        if b._organ_state.plan_organ:
            desktop.plan_organ_ids = sorted(b._organ_state.plan_organ.cerebellum.organ_ids)
            desktop.protected_project = b._organ_state.plan_organ.cerebellum.protected_project
        desktop.active_combo_ids = [
            active.neuron.neuron_id for active in desktop.lit_neurons
            if (active.neuron.topic_key or "").startswith("cli_combo_") and any(
                edge.status == SynapseStatus.ACTIVE and edge.edge_id.startswith("cli_combo:")
                for edge in b._store.get_adjacent_synapses([active.neuron.neuron_id], limit_per_direction=12)
            )
        ]
        desktop.available_organs = [
            b._describe_candidate(organ) for organ in b._organ_state.organs.values()
            if b._organ_availability(organ)["available"]
        ]
        desktop.manual_specialist_available = b.dynamic_organs is not None and explicit_specialist_creation(text)
        vertical_ids = {
            organ.organ_id for organ in b._organ_state.organs.values()
            if organ.organ_id not in _GENERAL_ORGANS and b._organ_availability(organ)["available"]
        }
        if b.dynamic_organs is not None:
            desktop.allow_auto_cli = b.dynamic_organs.auto_spawn_cli
            desktop.specialist_gap = (
                b.dynamic_organs.auto_spawn != "off" and not desktop.manual_specialist_available
                and has_specialist_gap(text, trace.organ_energies, vertical_ids)
            )
        if b._peers and desktop.is_material_followup and desktop.topic_id in context.pending_peer_topics:
            peer_id, capability = context.pending_peer_topics[desktop.topic_id]
            desktop.available_peers = [
                peer for peer in b._peers.candidates(f"{peer_id} {peer_capability_label(capability)}")
                if peer.peer_id == peer_id and peer.capability == capability
            ]
        desktop = await b._with_memory_context(
            desktop, session_id, context=context, route_relation=(route.relation if route else None),
        )
        pinned_profile = b._read_pinned_user_profile()
        if pinned_profile or b._user_schedules is not None:
            desktop = replace(
                desktop,
                pinned_user_profile=pinned_profile,
                schedules_available=b._user_schedules is not None,
            )
        if b.observations_enabled():
            desktop = replace(desktop, prospective_available=True)
        if goal_step:
            desktop = replace(
                desktop, manual_specialist_available=False, specialist_gap=False,
                schedules_available=False, prospective_available=False, available_peers=[],
            )
        b._emit_desktop(desktop, scope)
        return trace, desktop, vertical_ids

    def _dispatch_line(self, decision: BrainDecision, organ: OrganPlugin) -> str:
        """Keep the model's line unless it names a specialist that routing has replaced."""
        proposed = self._brain._organ_state.organs.get(decision.target_organ or "")
        renamed = proposed is not None and proposed is not organ and proposed.display_name in decision.dispatch_note
        return decision.reply_text if decision.dispatch_note and not renamed else f"交给{organ.display_name}处理。"

    def _handle_fast_turn_intercepts(
        self, *, text: str, session_id: str | None, reply_to: str, scope: dict[str, str],
        context: _ConversationContext, desktop: DesktopSnapshot, goal_step: bool, wake_message: str,
    ) -> bool:
        b = self._brain
        if wake_message:
            context.last_dynamic_pass.pop(desktop.topic_id, None)
            context.desktop.append_turn("user", text, topic_id=desktop.topic_id, request_id=reply_to)
            context.desktop.append_turn("assistant", wake_message, topic_id=desktop.topic_id, request_id=reply_to)
            b._emit_reply(wake_message, SignalLamp.YELLOW, extra={"reply_to": reply_to, **scope})
            return True

        preference = explicit_organ_preference(text) if b._organ_records is not None and not goal_step else None
        if preference and preference[0] in b._organ_state.organs:
            context.last_dynamic_pass.pop(desktop.topic_id, None)
            b._organ_records.set_user_profile(preference[0], text, preference[1])
            response = f"记住了。{text.strip()}"
            context.desktop.append_turn("user", text, topic_id=desktop.topic_id, request_id=reply_to)
            context.desktop.append_turn("assistant", response, topic_id=desktop.topic_id, request_id=reply_to)
            b._bus.emit_nowait(NeuralEvent(
                EventKind.SYNAPSE_UPDATED, SignalLamp.GREEN, "organ_profiles",
                {"reason": "organ_profile_preference", "organ_id": preference[0], **scope},
            ))
            b._emit_reply(response, SignalLamp.YELLOW, extra={"reply_to": reply_to, **scope})
            return True

        continuation = context.pending_cli_topics.get(desktop.topic_id) if desktop.is_material_followup else None
        if not goal_step and continuation is not None and (cli_organ := b._organ_state.organs.get(continuation.organ_id)) is not None:
            context.last_dynamic_pass.pop(desktop.topic_id, None)
            context.desktop.append_turn("user", text, topic_id=desktop.topic_id, request_id=reply_to)
            pack = continuation.context_pack
            if pack:
                pack = replace(pack, intuition_prompt="")
            plan = continuation.limb_plan
            suffix = continuation.routing.get("delivery", {}).get("hint_suffix", "")
            if plan:
                plan = replace(plan, context_pack=replace(plan.context_pack, intuition_prompt="") if plan.context_pack else None,
                               steps=[replace(s, instruction=s.instruction.removesuffix(suffix)) for s in plan.steps])
            routing = {k: v for k, v in continuation.routing.items()
                       if k not in {"delivery", "experience", "intuition_item_ids", "intuition_prompt", "intuition_chars"}}
            ticket = replace(
                continuation, task_id=f"task_{uuid.uuid4().hex[:16]}", session_id=session_id, request_id=reply_to,
                instruction=f"{continuation.instruction.removesuffix(suffix)}\n\n用户补充的材料\n{text}",
                user_request=f"{continuation.user_request}\n\n{text}",
                root_task_id=None, followup_round=0, previous_failure_fingerprint="",
                context_pack=pack, limb_plan=plan, routing=routing, prior_attempts=[], activated_concepts=[],
            )
            context.pending_cli_topics.pop(desktop.topic_id)
            b._dispatch_or_hold(cli_organ, ticket, f"已把补充材料交给{cli_organ.display_name}。", "", reply_to)
            return True

        # Immediate negative feedback reflex if user corrects previous turn
        credited = context.last_dynamic_pass.pop(desktop.topic_id, None)
        if not goal_step and credited and _is_direct_correction(text) and b.dynamic_organs:
            b.dynamic_organs.correct_outcome(*credited)
            if b.goals:
                b.goals.revoke(credited[1])
        return False

    async def _execute_decision(
        self, *, decision: Any, trace: Any, desktop: DesktopSnapshot, context: _ConversationContext,
        text: str, session_id: str | None, reply_to: str, scope: dict[str, str],
        goal_step: bool, read_only_search: bool, vertical_ids: set[str],
    ) -> None:
        b = self._brain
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
            new_neuron, new_syns, expired_syns = b._plasticity.encode_new_habit(
                b._store, decision.learned_habit, anchor_concept_id=anchor_id,
            )
            saved_habit_summary = new_neuron.core_summary
            invalidation = (
                b.propagate_invalidation(reason="habit_replaced")
                if expired_syns else {"invalidated_summaries": 0, "purged_notes": 0}
            )
            b._bus.emit_nowait(
                NeuralEvent(
                    kind=EventKind.SYNAPSE_UPDATED,
                    lamp=SignalLamp.YELLOW,
                    source="plasticity",
                    payload={
                        "reason": "habit_encoded",
                        "new_neuron": new_neuron.to_dict(),
                        "new_synapses": [s.to_dict() for s in new_syns],
                        "expired_synapses": [s.to_dict() for s in expired_syns],
                        "invalidation": invalidation,
                    },
                )
            )

        reply_text = decision.reply_text
        if decision.prospective_intention and desktop.prospective_available:
            saved = b._record_intention(decision.prospective_intention, session_id, desktop.topic_id)
            title = observation_text(decision.prospective_intention.title, 100)
            reply_text = f"已把「{title}」加入挂心清单，关注 72 小时。" if saved else "这条关注暂时没有保存，请检查挂心清单。"
        if decision.forgotten_habit_id is not None:
            forgotten, expired = b._store.forget_habit(decision.forgotten_habit_id, utc_now_iso())
            if forgotten is None:
                reply_text = "这条偏好已经停用，或当前找不到。"
            else:
                reply_text = f"已停用「{forgotten.title}」。"
                invalidation = b.propagate_invalidation(
                    reason="habit_forgotten", retired_text=forgotten.core_summary,
                )
                b._bus.emit_nowait(NeuralEvent(
                    EventKind.SYNAPSE_UPDATED, SignalLamp.YELLOW, "plasticity",
                    {"reason": "habit_forgotten", "neuron": forgotten.to_dict(),
                     "expired_synapses": [synapse.to_dict() for synapse in expired],
                     "invalidation": invalidation},
                ))

        context.desktop.append_turn("user", text, topic_id=desktop.topic_id, request_id=reply_to)

        if desktop.manual_specialist_available and b.dynamic_organs is not None and decision.create_specialist:
            raw = asdict(decision.create_specialist)
            raw.pop("anchor_concept_id")
            raw.pop("rationale")
            try:
                created = b.dynamic_organs.create_manual(raw)
                reply_text = f"已创建「{created.display_name}」，现在可以交给它处理相关任务。"
            except (OSError, ValueError) as exc:
                logger.warning("Could not create a manual specialist: %s", exc)
                reply_text = f"专员未创建。{exc}" if isinstance(exc, ValueError) else "暂时无法保存专员，请重试。"
            context.desktop.append_turn("assistant", reply_text, topic_id=desktop.topic_id, request_id=reply_to)
            b._emit_reply(reply_text, SignalLamp.YELLOW, extra={"reply_to": reply_to, **scope})
            return

        if decision.action == ActionType.MANAGE_SCHEDULE and decision.schedule_action is not None:
            reply_text = self.execute_schedule_action(decision.schedule_action, session_id)
            context.desktop.append_turn("assistant", reply_text, topic_id=desktop.topic_id, request_id=reply_to)
            if b._session_state.context_epoch_mode == "on" and not goal_step:
                context.epoch.append_exchange(desktop.topic_id, text, reply_text, request_id=reply_to)
            b._schedule_memory_ingest(
                session_id=session_id,
                topic_id=desktop.topic_id,
                user_text="" if goal_step else text,
                assistant_text=reply_text,
                episode_id=f"ep_{reply_to}",
            )
            b._emit_reply(reply_text, SignalLamp.GREEN, extra={"reply_to": reply_to, **scope})
            return

        # Step 4: Execute decision (fast reply vs non-blocking organ dispatch)
        known_tasks = [
            task for task in (*b._task_state.active_tasks.values(), *b._task_state.recent_tasks)
            if task.task_id not in context.superseded_tasks
        ]
        if decision.action == ActionType.DISPATCH_PLAN and b._organ_state.plan_organ and decision.plan_steps:
            plan_id = f"plan_{uuid.uuid4().hex[:16]}"
            instructions = "\n".join(
                f"{step.step_id} · {step.organ_id}\n{step.instruction}\n{step.verify_command or ''}"
                for step in decision.plan_steps
            )
            context_pack = build_context_pack(desktop, decision, new_neuron, known_tasks, session_id, "")
            _ctx = current_trace()
            plan = LimbPlan(
                plan_id, text, decision.plan_steps, topic_id=desktop.topic_id,
                verify_command=decision.verify_command, context_pack=context_pack,
                trace_id=_ctx.trace_id if _ctx else "", parent_span_id=_ctx.span_id if _ctx else "", **scope,
            )
            ticket = OrganTicket(
                plan_id, b._organ_state.plan_organ.organ_id, f"{instructions}\n{plan.verify_command or ''}",
                user_request=text, used_edge_ids=list(used_edges), topic_id=desktop.topic_id, limb_plan=plan,
                session_id=session_id, request_id=reply_to, context_pack=context_pack, verify_command=plan.verify_command,
                goal_step=goal_step,
                expected_result="file" if plan.document_plan else (
                    "code_change" if any(step.expected_result == "code_change" for step in plan.steps) else "inspect"
                ),
                acceptance_criteria=list(decision.acceptance_criteria),
            )
            b._schedule_memory_ingest(
                session_id=session_id,
                topic_id=desktop.topic_id,
                user_text="" if goal_step else text,
                assistant_text=reply_text,
                episode_id=f"ep_{reply_to}",
            )
            if b._session_state.context_epoch_mode == "on" and not goal_step:
                context.epoch.append_exchange(desktop.topic_id, text, reply_text, request_id=reply_to)
            b._dispatch_or_hold(b._organ_state.plan_organ, ticket, reply_text, saved_habit_summary, reply_to)
            return

        organ = None
        peer_capability = None
        named = any(label and label.casefold() in text.casefold() for label in (
            "代码专员", "检索专员", "Claude", "ACP", *b._organ_state.organs, *CLI_ORGAN_LABELS.values(),
            *(o.display_name for o in b._organ_state.organs.values()),
        ))
        locked = named or bool(decision.spawn_specialist or decision.spawn_rejected)
        if decision.action == ActionType.DISPATCH_ORGAN:
            organ = b._organ_state.organs.get(decision.target_organ or "")
            if decision.spawn_specialist or decision.spawn_rejected:
                organ = b._fallback_organ(decision.expected_result, read_only_search)
                matched = [
                    key for key in vertical_ids
                    if trace.organ_energies.get(key, 0.0) >= 0.45 and key in b._organ_state.organs
                    and b._supports_expected_result(b._organ_state.organs[key], decision.expected_result)
                ]
                if matched:
                    organ = b._organ_state.organs[max(matched, key=lambda key: (trace.organ_energies[key], key))]
                if not desktop.specialist_gap or decision.spawn_rejected:
                    b._note_spawn_rejected("现有专员可覆盖，或提议未通过校验。", scope)
                    decision.spawn_specialist = None
                if organ:
                    reply_text = self._dispatch_line(decision, organ)
            if (
                b._organ_records is not None and decision.spawn_specialist is None and not decision.spawn_rejected
                and decision.expected_result in {"file", "code_change"} and not named
            ):
                for tag in organ_task_tags(text):
                    preferred = b._organ_state.organs.get(b._organ_records.preferred_organ(tag) or "")
                    if preferred and b._organ_availability(preferred)["available"]:
                        organ = preferred
                        locked = True
                        reply_text = self._dispatch_line(decision, organ)
                        break
            if organ is None or not b._organ_availability(organ)["available"]:
                reply_text = "这位专员目前不可用。"
                organ = None
        elif decision.action == ActionType.ASK_PEER:
            peer_capability = decision.peer_capability or "research"
            if b._peers and decision.target_organ and decision.organ_instruction:
                organ = b._peers.organ(decision.target_organ, peer_capability)
            if organ is None:
                reply_text = "这位同伴目前不可用。"

        if organ is not None:
            instruction = decision.organ_instruction or text
            context_pack = (
                None if peer_capability
                else build_context_pack(desktop, decision, new_neuron, known_tasks, session_id, instruction)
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
                read_only=read_only_search, goal_step=goal_step,
                context_pack=context_pack,
                acceptance_criteria=list(decision.acceptance_criteria),
            )
            if decision.spawn_specialist and b._dispatch_trial(decision.spawn_specialist, ticket, organ):
                return
            if b.dynamic_organs and not peer_capability:
                available = {
                    key for key, plugin in b._organ_state.organs.items()
                    if b._organ_availability(plugin)["available"]
                    and (key == ticket.organ_id or b._supports_expected_result(plugin, ticket.expected_result))
                }
                route = b.dynamic_organs.routing.select(
                    ticket, available_ids=available, specs=b._organ_state.dynamic_specs,
                    energies=trace.organ_energies, locked=locked,
                )
                ticket.routing = route.to_dict()
                for row in ticket.routing["candidates"]:
                    row["name"] = b._organ_state.organs[row["organ_id"]].display_name
                if route.organ_id != ticket.organ_id and route.organ_id in available:
                    organ = b._organ_state.organs[route.organ_id]
                    ticket = replace(ticket, organ_id=organ.organ_id, skill_doc_path=organ.skill_doc_path)
                    reply_text = self._dispatch_line(decision, organ)
            b._schedule_memory_ingest(
                session_id=session_id,
                topic_id=desktop.topic_id,
                user_text="" if goal_step else text,
                assistant_text=reply_text,
                episode_id=f"ep_{reply_to}",
            )
            if b._session_state.context_epoch_mode == "on" and not goal_step:
                context.epoch.append_exchange(desktop.topic_id, text, reply_text, request_id=reply_to)
            if b.delivery and not locked and not goal_step and ticket.expected_result == "file":
                ticket.routing["allow_document_preference"] = True
            b._dispatch_or_hold(organ, ticket, reply_text, saved_habit_summary, reply_to)
        else:
            context.desktop.append_turn("assistant", reply_text, topic_id=desktop.topic_id, request_id=reply_to)
            if b._session_state.context_epoch_mode == "on" and not goal_step:
                context.epoch.append_exchange(desktop.topic_id, text, reply_text, request_id=reply_to)
            b._schedule_memory_ingest(
                session_id=session_id,
                topic_id=desktop.topic_id,
                user_text="" if goal_step else text,
                assistant_text=reply_text,
                episode_id=f"ep_{reply_to}",
            )
            b._emit_reply(reply_text, SignalLamp.YELLOW, extra={
                "reply_to": reply_to, **scope,
            })

    def reflect_choices(
        self, session: str | None, topic: str, request: str, text: str, *,
        revised: bool = False, answered: bool = False,
    ) -> None:
        b = self._brain
        if not session:
            return
        try:
            state = b._context(session).reflections
            before = len(state.facts)
            if answered:
                state.facts = [f for f in state.facts if not (
                    f.kind == ReflectionKind.OPEN_GOAL and f.group_key == topic
                )]
            enabled = b.observations_enabled()
            changed = state.choices(
                b._learning_scope, session, topic, request, text if enabled else "", time.time(), revised=revised,
            )
            if changed or before != len(state.facts):
                self._reflect_snapshot(session, state)
        except Exception:
            logger.exception("Could not check pending decisions for session %s", session)

    def reflect_result(self, ticket: OrganTicket, result: OrganResult, *, ask: bool) -> None:
        b = self._brain
        if not ticket.session_id:
            return
        try:
            enabled = b.observations_enabled()
            state = b._context(ticket.session_id).reflections
            changed = (
                enabled and result.acceptance_outcome not in {"failed", "unknown"}
                and state.result(b._learning_scope, ticket, result, ask, time.time())
            )
            if changed:
                self._reflect_snapshot(ticket.session_id, state)
            if b.skill_evolution and not ask:
                b.skill_evolution.observe_result(ticket, result, state.facts if enabled else [])
        except Exception:
            logger.exception("Could not check task receipts for %s", ticket.task_id)

    def reflect_pending_goals(self) -> None:
        """Revisit only open questions on the existing watchlist clock."""
        b = self._brain
        now = time.time()
        for session, context in tuple(b._session_state.contexts.items()):
            state = context.reflections
            if not state.pending:
                continue
            due = {
                f.evidence_id for f in state.facts
                if f.kind == ReflectionKind.OPEN_GOAL
                and now - f.occurred_at >= b._reflection.GOAL_GRACE_SECONDS
            } - state.checked_goals
            if due:
                try:
                    self._reflect_snapshot(session, state)
                    state.checked_goals.update(due)
                    b._save_context(session)
                except Exception:
                    logger.exception("Could not revisit pending goals for session %s", session)

    def _reflect_snapshot(self, session: str, state: ReflectionState) -> None:
        b = self._brain
        now = time.time()
        state.expire(now)
        b._save_context(session)
        store = b._proactive
        if store is None or not b.observations_enabled() or not b._proactive_session_exists(session):
            return
        events = b._reflection.discover(state.facts, project_key=b._learning_scope, session_id=session, now=now)
        b._reflection.reconcile(store, events, project_key=b._learning_scope, session_id=session)
        b.refresh_proactive_eligibility()
        for event in events:
            decision = b._reflection.record(store, event, now=now, policy=b.proactive_budget_policy)
            if decision is not None:
                b._settle_observation(event, decision)
            elif store.observation(event.observation_id) is not None:
                b._emit_proactive_thought(event.observation_id, "recorded")
