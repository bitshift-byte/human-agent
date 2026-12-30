"""SupervisorBrain microkernel loop: non-blocking dispatch, spinal reflex, and attention lamps."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

from human_agent.contracts import (
    ActionType,
    ActiveTaskItem,
    ApprovalMode,
    ActivatedNode,
    AppraisalDecision,
    AppraisalLevel,
    BrainDecision,
    BrainState,
    BrainReviewAction,
    BrainReviewDecision,
    ConsciousnessFramePolicy,
    DynamicOrganSpec,
    OrganCapabilityProfile,
    OrganOrigin,
    ROUTABLE_ORGAN_STATUSES,
    OrganReportPacket,
    OrganOutcome,
    ReflectionKind,
    SpecialistProposal,
    CLI_ORGAN_LABELS,
    DesktopSnapshot,
    EventKind,
    HandoffPacket,
    LEGACY_PLAN_FEEDBACK_LIMIT,
    LimbPlan,
    LimbStatusRecord,
    LimbStepSpec,
    NeuralEvent,
    Neuron,
    NeuronType,
    ObservationAdmission,
    ObservationEvent,
    ObservationSourceKind,
    ProactiveBudgetPolicy,
    ProactiveMode,
    ProspectiveIntention,
    OrganResult,
    OrganTicket,
    PEER_CAPABILITY_LABELS,
    RecallRequest,
    ScheduleActionRequest,
    SignalLamp,
    SalienceVerdict,
    SynapseStatus,
    TaskContextPack,
    UserScheduleSpec,
    WorktreeSpec,
    estimate_text_tokens,
    explicit_organ_preference,
    organ_task_tags,
    observation_text,
    restore_legacy_plan_feedback,
    utc_now_iso,
)
from human_agent.core.activation import SpreadingActivator
from human_agent.core.bus import NerveBus
from human_agent.core.dynamic_organs import (
    WRITE_RESULTS, DynamicOrganManager, OrganPlasticityEngine, explicit_specialist_creation,
    has_specialist_gap, objective_memory_lesson,
)
from human_agent.core.goals import GoalManager, BudgetStop
from human_agent.core.memory import AsyncMemoryEncoder, HippocampalMemoryEngine, StructuredFactProposal, strip_synced_section
from human_agent.core.cognition import (
    GlobalDelivery,
    PreDispatchIntuitionCompiler,
    ShadowDeliveryObserver,
    TrustPolicyEngine,
    UnifiedKnowledgeIndex,
)
from human_agent.core.orchestration import CerebellumOrchestrator, PlanOrgan
from human_agent.core.plasticity import SynapticPlasticity, execution_record
from human_agent.core.proactive import ProspectiveTracker, ReflectionEngine, SalienceGate
from human_agent.core.spinal_guard import SpinalGuard
from human_agent.ports import (
    ConversationStore, GraphStore, IMGatewayPort, LLMClient, MemoryMarkdownPort, OrganPlugin, OrganRecordStore,
    ObservationAppraiser, ObservationEvidenceReader, OrganResultReviewer, PeerCollaboration, ProactiveStore,
    ShadowObservationStore, SkillEvolutionPort, TopicRouter, UserSchedulePort, WorkspaceScopeResolverPort,
)

from .approval_helpers import (
    SESSION_GRANTABLE_RULES,
    DeferredOrganNotice,
    SpawnApproval,
    ToolApproval,
)
from .context_coordinator import ContextCoordinator
from .cognitive_loop import CognitiveLoop
from .desktop_builder import DesktopBuilder
from .dispatch_coordinator import DispatchCoordinator
from .reflection_state import ReflectionState
from .proactive_coordinator import ProactiveCoordinator
from .review_coordinator import ReviewCoordinator
from .state import (
    ApprovalPolicyState,
    MemorySessionState,
    OrganRegistryState,
    SupervisorStateMixin,
    TaskRuntimeState,
)
from .turn_coordinator import TurnCoordinator
from .specialist_helpers import (
    credit_dynamic as _credit_dynamic_helper,
    record_assignment as _record_assignment_helper,
    record_plan_specialists as _record_plan_specialists_helper,
    remember_failed_attempt as _remember_failed_attempt_helper,
    settle_dynamic_attempts as _settle_dynamic_attempts_helper,
)

_GENERAL_ORGANS = frozenset({*CLI_ORGAN_LABELS, "organ_acp", "organ_search_eyes", "organ_code_hands"})
_ENGINEERING_RESULTS = WRITE_RESULTS | {"command", "tests", "verify"}
logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _ConversationContext:
    desktop: DesktopBuilder = field(default_factory=DesktopBuilder)
    memory_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    superseded_tasks: set[str] = field(default_factory=set)
    reflections: ReflectionState = field(default_factory=ReflectionState)
    focus: BrainState | None = None
    last_topic: str = ""
    last_used_edges: list[str] = field(default_factory=list)
    pending_peer_topics: dict[str, tuple[str, str]] = field(default_factory=dict)
    pending_cli_topics: dict[str, OrganTicket] = field(default_factory=dict)
    last_dynamic_pass: dict[str, tuple[str, str]] = field(default_factory=dict)


def _scope(session_id: str | None, request_id: str | None) -> dict[str, str]:
    return {"session_id": session_id, "request_id": request_id} if session_id and request_id else {}


class SupervisorBrain(SupervisorStateMixin):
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
        memory_engine: HippocampalMemoryEngine | None = None,
        project_key: str = "default",
        proactive_store: ProactiveStore | None = None,
        learning_scope: str | None = None,
        fast_review_skip: bool = False,
        shadow_store: ShadowObservationStore | None = None,
        frame_policy: ConsciousnessFramePolicy | None = None,
        memory_encoder: AsyncMemoryEncoder | None = None,
    ) -> None:
        self._bus = bus
        self._store = store
        self._llm = llm
        self._activator = activator or SpreadingActivator()
        self._plasticity = plasticity or SynapticPlasticity()
        self._spinal = spinal_guard or SpinalGuard()
        initial_mode: ApprovalMode = ApprovalMode.ON_REQUEST
        persisted_mode = None
        if proactive_store is not None and hasattr(proactive_store, "approval_mode"):
            try:
                persisted_mode = proactive_store.approval_mode()
            except ValueError:
                persisted_mode = None
        if persisted_mode is not None:
            initial_mode = ApprovalMode(persisted_mode)
        else:
            env_mode = os.getenv("HUMAN_AGENT_APPROVAL_MODE", "").strip().lower().replace("_", "-")
            if env_mode:
                try:
                    initial_mode = ApprovalMode(env_mode)
                except ValueError:
                    pass
        self._spinal.approval_mode = initial_mode
        self._conversations = conversations
        self._organ_records = organ_records
        self._memory_engine = memory_engine
        self._memory_encoder = memory_encoder
        self._project_key = project_key or "default"
        self._learning_scope = learning_scope or self._project_key
        self._proactive = proactive_store
        self._salience_gate = SalienceGate()
        self._prospective = ProspectiveTracker()
        self._reflection = ReflectionEngine()
        self.skill_evolution: SkillEvolutionPort | None = None
        self.goals: GoalManager | None = None
        self.delivery: GlobalDelivery | None = None
        self.acceptance_pipeline: Any = None
        self._evidence_readers: dict[ObservationSourceKind, ObservationEvidenceReader] = {}
        self._observation_appraisals: dict[str, asyncio.Task[None]] = {}
        self._proactive_im: IMGatewayPort | None = None
        self._stopping = False
        self._user_schedules: UserSchedulePort | None = None
        self._memory_markdown: MemoryMarkdownPort | None = None
        if frame_policy is not None:
            resolved_frame_policy = frame_policy
        else:
            raw_win = os.getenv("HUMAN_AGENT_MODEL_CONTEXT_WINDOW", "").strip()
            try:
                model_window = max(4000, int(raw_win)) if raw_win else 32000
            except ValueError:
                model_window = 32000
            resolved_frame_policy = ConsciousnessFramePolicy(model_window=model_window)
        default_context = _ConversationContext(desktop_builder or DesktopBuilder())

        self._task_state = TaskRuntimeState()
        self._policy_state = ApprovalPolicyState(
            approval_mode=initial_mode,
            fast_review_skip=fast_review_skip,
            pre_dispatch_intuition_enabled=os.getenv("HUMAN_AGENT_PRE_DISPATCH_INTUITION", "1") != "0",
        )
        self._organ_state = OrganRegistryState()
        self._session_state = MemorySessionState(
            default_context=default_context,
            frame_policy=resolved_frame_policy,
        )
        self.dynamic_organs: DynamicOrganManager | None = None
        self._peers: PeerCollaboration | None = None
        self._trust_policy = TrustPolicyEngine()
        self._intuition_compiler = PreDispatchIntuitionCompiler()
        self._shadow_observer = ShadowDeliveryObserver(
            enabled=os.getenv("HUMAN_AGENT_SHADOW_OBSERVER", "1") != "0",
            policy=self._trust_policy,
            store=shadow_store,
        )
        self._proactive_coord = ProactiveCoordinator(self)
        self._review_coord = ReviewCoordinator(self)
        self._context_coord = ContextCoordinator(self)
        self._dispatch_coord = DispatchCoordinator(self)
        self._turn_coord = TurnCoordinator(self)
        self._loop = CognitiveLoop(self)

        self._bus.subscribe(EventKind.USER_MESSAGE, self._on_user_message, conversation=True)
        self._bus.subscribe(EventKind.ORGAN_RESULT, self._on_organ_result)
        self._bus.subscribe(EventKind.APPROVAL_RESOLVED, self._on_approval_resolved)
        self._bus.subscribe(EventKind.CRON_TICK, self._on_cron_tick)
        self._bus.subscribe(EventKind.OBSERVATION_RECEIVED, self._on_observation)

    @property
    def focus_dnd_mode(self) -> bool:
        return self._policy_state.focus_dnd_mode

    @property
    def memory_engine(self) -> HippocampalMemoryEngine | None:
        return self._memory_engine

    def set_fast_review_skip(self, enabled: bool) -> None:
        self._policy_state.fast_review_skip = bool(enabled)

    def set_pre_dispatch_intuition_enabled(self, enabled: bool) -> None:
        self._policy_state.pre_dispatch_intuition_enabled = bool(enabled)

    def get_latest_funnel(self, session_id: str | None = None) -> dict[str, int]:
        return self._context_coord.get_latest_funnel(session_id)

    def get_latest_memory_context(self, session_id: str | None = None) -> dict[str, Any] | None:
        return self._context_coord.get_latest_memory_context(session_id)

    def _schedule_memory_ingest(
        self,
        *,
        session_id: str | None,
        topic_id: str,
        user_text: str,
        assistant_text: str,
        artifact_paths: list[str] | None = None,
        episode_id: str | None = None,
        source_kind: str = "chat",
        actor_id: str | None = None,
        objective_success: bool | None = None,
        co_activated_ids: list[str] | None = None,
    ) -> None:
        self._context_coord.schedule_memory_ingest(
            session_id=session_id,
            topic_id=topic_id,
            user_text=user_text,
            assistant_text=assistant_text,
            artifact_paths=artifact_paths,
            episode_id=episode_id,
            source_kind=source_kind,
            actor_id=actor_id,
            objective_success=objective_success,
            co_activated_ids=co_activated_ids,
        )

    async def wait_for_memory_writes(self, session_id: str | None = None) -> None:
        await self._context_coord.wait_for_memory_writes(session_id)

    def session_busy(self, session_id: str) -> bool:
        return (
            self._conversation_busy(session_id)
            or any(task.session_id == session_id for task in self._task_state.active_tasks.values())
            or any(hold.get("session_id") == session_id and not hold.get("proactive_observation_id")
                   for hold in self._spinal.list_held())
        )

    def discard_session(self, session_id: str) -> None:
        self._session_state.contexts.pop(session_id, None)
        self._session_state.latest_funnel.pop(session_id, None)
        for context in (self._session_state.default_context, *self._session_state.contexts.values()):
            context.desktop.forget_source(session_id)
        self._session_state.latest_memory_meta.pop(session_id, None)
        self._policy_state.session_approved_rules.pop(session_id, None)
        self._policy_state.deferred_yellow_notices[:] = [
            notice for notice in self._policy_state.deferred_yellow_notices if notice.scope.get("session_id") != session_id
        ]
        self._task_state.recent_tasks = deque(
            (task for task in self._task_state.recent_tasks if task.session_id != session_id), maxlen=self._task_state.recent_tasks.maxlen,
        )

    def propagate_invalidation(self, *, reason: str, retired_text: str = "") -> dict[str, int]:
        return self._context_coord.propagate_invalidation(reason=reason, retired_text=retired_text)

    def set_focus_dnd_mode(self, enabled: bool) -> list[str]:
        """Toggle 'read-the-room' DND mode; flushing deferred yellow notices when disabled."""
        self._policy_state.focus_dnd_mode = enabled
        return self._flush_notices_if_idle()

    def set_proactive_adapters(
        self, readers: dict[ObservationSourceKind, ObservationEvidenceReader], im: IMGatewayPort,
    ) -> None:
        self._evidence_readers = readers
        self._proactive_im = im

    def proactive_tasks(self) -> list[ActiveTaskItem]:
        return [*self._task_state.active_tasks.values(), *self._task_state.recent_tasks]

    def observations_enabled(self) -> bool:
        return self._proactive is not None and self._proactive.mode() != ProactiveMode.OFF

    @property
    def proactive_budget_policy(self) -> ProactiveBudgetPolicy:
        return self._salience_gate.budget.policy

    def set_proactive_mode(self, mode: ProactiveMode) -> None:
        if self._proactive is not None:
            self._proactive.set_mode(mode)
            self.refresh_proactive_eligibility()

    def refresh_proactive_eligibility(self) -> None:
        self._proactive_coord.refresh_proactive_eligibility()

    def recover_proactive(self) -> None:
        self._proactive_coord.recover_proactive()

    @property
    def _answering(self) -> bool:
        return bool(self._task_state.active_turn_tasks)

    def is_idle(self) -> bool:
        return not (self._answering or self._bus.waiting_for_conversation or self._task_state.active_tasks)

    def busy_organ_ids(self) -> set[str]:
        return {
            *(task.organ_id for task in self._task_state.active_tasks.values()),
            *(ticket.organ_id for ticket in self._task_state.plan_children.values()),
            *(organ.organ_id for organ in self._task_state.held_organs.values()),
        }

    def set_peer_collaboration(self, peers: PeerCollaboration) -> None:
        self._peers = peers

    def set_user_schedules(self, user_schedules: UserSchedulePort) -> None:
        self._user_schedules = user_schedules

    def set_memory_markdown(self, memory_markdown: MemoryMarkdownPort) -> None:
        self._memory_markdown = memory_markdown

    def _read_pinned_user_profile(self) -> str:
        return self._context_coord.read_pinned_user_profile()

    def _execute_schedule_action(self, req: ScheduleActionRequest, session_id: str | None) -> str:
        return self._turn_coord.execute_schedule_action(req, session_id)

    def set_orchestration(self, orchestrator: CerebellumOrchestrator) -> None:
        self._organ_state.plan_organ = PlanOrgan(orchestrator)

    async def execute_plan_step(self, ticket: OrganTicket) -> OrganResult:
        return await self._dispatch_coord.execute_plan_step(ticket)

    def report_plan_step(self, record: LimbStatusRecord) -> None:
        coord = self._dispatch_coord if isinstance(self._dispatch_coord, DispatchCoordinator) else DispatchCoordinator(self)
        coord.report_plan_step(record)

    def report_task_artifacts(self, task_id: str, paths: list[str]) -> None:
        self._dispatch_coord.report_task_artifacts(task_id, paths)

    def report_board_updated(self, plan_id: str, reason: str, step_id: str | None = None) -> None:
        item = self._task_state.active_tasks.get(plan_id)
        scope = _scope(item.session_id, item.request_id) if item is not None else {}
        self._bus.emit_nowait(NeuralEvent(
            EventKind.BOARD_UPDATED,
            SignalLamp.GREEN,
            "cerebellum",
            {"plan_id": plan_id, "reason": reason, "step_id": step_id, **scope},
        ))

    def register_organ(self, organ: OrganPlugin) -> None:
        """Hot-plug a body organ and ensure its motor neuron exists in the graph."""
        self._organ_state.organs[organ.organ_id] = organ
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

    def set_review_cleanup(self, release: Callable[[WorktreeSpec], Awaitable[None]]) -> None:
        self._organ_state.release_review_checkout = release

    def set_workspace_scope_resolver(self, resolver: WorkspaceScopeResolverPort) -> None:
        self._organ_state.scope_resolver = resolver

    def _cleanup_review_checkout(self, result: OrganResult) -> None:
        if result.worktree and result.worktree.read_only and self._organ_state.release_review_checkout:
            bg = asyncio.create_task(self._organ_state.release_review_checkout(result.worktree))
            self._task_state.bg_tasks.add(bg)
            bg.add_done_callback(self._task_state.bg_tasks.discard)

    def set_dynamic_organs(
        self, manager: DynamicOrganManager, factory: Callable[[DynamicOrganSpec], OrganPlugin],
    ) -> None:
        self.dynamic_organs = manager
        self._organ_state.dynamic_factory = factory
        self.refresh_dynamic_organs()

    def unregister_organ(self, organ_id: str) -> None:
        self._organ_state.organs.pop(organ_id, None)
        if self._organ_state.plan_organ:
            self._organ_state.plan_organ.cerebellum.unregister_organ(organ_id)

    def refresh_dynamic_organs(self) -> None:
        if self.dynamic_organs is None or self._organ_state.dynamic_factory is None:
            return
        self._organ_state.all_dynamic_specs = {spec.organ_id: spec for spec in self.dynamic_organs.store.list_specs()}
        specs = {organ_id: spec for organ_id, spec in self._organ_state.all_dynamic_specs.items() if spec.status in ROUTABLE_ORGAN_STATUSES}
        for organ_id in self._organ_state.dynamic_specs.keys() - specs.keys():
            self.unregister_organ(organ_id)
        for organ_id, spec in specs.items():
            if spec != self._organ_state.dynamic_specs.get(organ_id) or organ_id not in self._organ_state.organs:
                # The registry already wrote the neuron and synapse in its transaction.
                self._organ_state.organs[organ_id] = self._organ_state.dynamic_factory(spec)
            if self._organ_state.plan_organ:
                if self._organ_availability(self._organ_state.organs[organ_id])["available"]:
                    self._organ_state.plan_organ.cerebellum.register_organ(
                        organ_id, allows_writes=spec.capability_profile in {
                            OrganCapabilityProfile.ENGINEERING_SANDBOX, OrganCapabilityProfile.CLI_DELEGATE,
                        },
                    )
                else:
                    self._organ_state.plan_organ.cerebellum.unregister_organ(organ_id)
        self._organ_state.dynamic_specs = specs

    def list_managed_organs(self) -> list[dict[str, Any]]:
        dynamic = self.dynamic_organs.store.list_specs() if self.dynamic_organs is not None else []
        return [
            {
                "organ_id": organ.organ_id, "display_name": organ.display_name,
                "core_summary": self._organ_summary(organ), "trigger_cues": list(organ.trigger_cues),
                "origin": OrganOrigin.BUILTIN.value, "status": "active", "weight": None, "pinned": True,
                "total_passed": 0, "total_failed": 0, **self._organ_availability(organ),
            }
            for organ in self._organ_state.organs.values() if organ.organ_id not in self._organ_state.dynamic_specs
        ] + [spec.to_dict() for spec in dynamic]

    def _describe_candidate(self, organ: OrganPlugin) -> dict[str, str]:
        spec = self._organ_state.dynamic_specs.get(organ.organ_id)
        return {
            "organ_id": organ.organ_id, "display_name": organ.display_name, "core_summary": self._organ_summary(organ),
            "origin": spec.origin.value if spec else OrganOrigin.BUILTIN.value,
            "status": spec.status.value if spec else "active",
            **({"capability_profile": spec.capability_profile.value} if spec else {}),
        }

    def sync_organ_profiles(self) -> None:
        if self._organ_records is not None:
            for organ_id in CLI_ORGAN_LABELS.keys() & self._organ_state.organs.keys():
                path = self._organ_state.organs[organ_id].skill_doc_path
                if path:
                    self._organ_records.sync_skill(organ_id, path)
        if self._memory_engine is not None:
            for organ in self._organ_state.organs.values():
                self._memory_engine.register_actor_node(
                    actor_id=organ.organ_id,
                    actor_role="organ",
                    title=organ.display_name,
                    summary=self._organ_summary(organ),
                    capabilities=[organ.organ_id],
                    trigger_cues=list(getattr(organ, "trigger_cues", ())),
                    credit_weight=0.85,
                    pointer_uri=str(organ.skill_doc_path or ""),
                )

    def _organ_summary(self, organ: OrganPlugin) -> str:
        if organ.organ_id in CLI_ORGAN_LABELS:
            node = self._store.get_neuron(organ.organ_id)
            if isinstance(node, Neuron):
                return node.core_summary
        return organ.core_summary

    @property
    def approval_mode(self) -> ApprovalMode:
        return self._policy_state.approval_mode

    def set_approval_mode(self, mode: ApprovalMode | str) -> ApprovalMode:
        resolved = ApprovalMode(mode)
        self._policy_state.approval_mode = resolved
        self._spinal.approval_mode = resolved
        if self._proactive is not None and hasattr(self._proactive, "set_approval_mode"):
            self._proactive.set_approval_mode(resolved)
        self._bus.emit_nowait(NeuralEvent(
            EventKind.SYNAPSE_UPDATED, SignalLamp.GREEN, "spinal_guard",
            {"reason": "approval_mode_changed", "approval_mode": resolved.value},
        ))
        return resolved

    def _auto_approve_by_mode(self, ticket: OrganTicket, verdict: Any) -> bool:
        if not self._spinal.should_auto_approve(verdict.matched_rule, self._policy_state.approval_mode):
            return False
        self._spinal.pop_held_ticket(ticket.task_id)
        self._bus.emit_nowait(NeuralEvent(
            EventKind.SYNAPSE_UPDATED, SignalLamp.GREEN, "spinal_guard",
            {
                "reason": "approval_auto_skipped",
                "approval_mode": self._policy_state.approval_mode.value,
                "matched_rule": verdict.matched_rule,
                "task_id": ticket.task_id,
            },
        ))
        return True

    def get_shadow_snapshot(self, *, limit: int = 50, min_samples: int = 3) -> dict[str, Any]:
        return self._shadow_observer.snapshot(limit=limit, min_samples=min_samples)

    def purge_shadow_observations(
        self, *, session_id: str | None = None, root_task_id: str | None = None,
    ) -> int:
        return self._shadow_observer.purge(session_id=session_id, root_task_id=root_task_id)

    def record_structured_fact(
        self, proposal: StructuredFactProposal, *, session_id: str = "", source_episode_id: str | None = None,
    ) -> tuple[bool, str]:
        if self._memory_engine is None:
            return False, "记忆引擎未启用。"
        return self._memory_engine.apply_structured_fact(
            proposal, session_id=session_id, source_episode_id=source_episode_id, project_key=self._project_key,
        )

    def get_status_snapshot(self, session_id: str | None = None) -> dict[str, Any]:
        return {
            "brain_state": self._loop.snapshot(session_id),
            "llm_provider": self._llm.provider_name,
            "available_plan_organs": sorted(self._organ_state.plan_organ.cerebellum.organ_ids) if self._organ_state.plan_organ else [],
            "focus_dnd_mode": self._policy_state.focus_dnd_mode,
            "approval_mode": self._policy_state.approval_mode.value,
            "active_tasks": [t.to_dict() for t in self._task_state.active_tasks.values()],
            "recent_tasks": [t.to_dict() for t in self._task_state.recent_tasks],
            "held_approvals": [
                {
                    **hold,
                    "organ_name": self._approval_organ_name(hold),
                    **self._parent_task(hold["task_id"]),
                }
                for hold in self._spinal.list_held()
            ],
            "deferred_yellow": [notice.message for notice in self._policy_state.deferred_yellow_notices],
            "registered_organs": [
                {
                    "organ_id": o.organ_id,
                    "display_name": o.display_name,
                    "core_summary": self._organ_summary(o),
                    "skill_doc_path": o.skill_doc_path,
                    **self._organ_availability(o),
                }
                for o in self._organ_state.organs.values()
            ],
            "peer_space": self._peers.status() if self._peers else {"enabled": False},
            "fast_review_skip": self._policy_state.fast_review_skip,
            "pre_dispatch_intuition_enabled": self._policy_state.pre_dispatch_intuition_enabled,
            "shadow_observer_enabled": self._shadow_observer.enabled,
            "shadow_observation_count": len(self._shadow_observer.records),
            "latest_memory_funnel": self.get_latest_funnel(session_id),
            "brain_mode": self._session_state.brain_mode,
            "frame_policy": self._session_state.frame_policy.to_dict(),
            "unified_graph": (
                self._memory_engine.unified_graph_stats()
                if self._memory_engine else None
            ),
            "semantic_retrieval_enabled": bool(self._memory_engine and self._memory_engine.has_semantic_embedder),
            "precompiler": (
                self._memory_engine.get_workspace_brief_summary(self._project_key)
                if self._memory_engine else None
            ),
            "trust_tiers": TrustPolicyEngine.describe_tiers(),
            "health": self._health_snapshot(),
            **(
                {"model_tiers": dict(tiers)}
                if isinstance((tiers := getattr(self._llm, "model_tiers", None)), dict)
                else {}
            ),
        }

    def _health_snapshot(self) -> dict[str, Any]:
        mem_health = (
            self._memory_engine.health_status()
            if self._memory_engine is not None and hasattr(self._memory_engine, "health_status")
            else {"degraded_errors": 0, "last_degraded_error": "", "embedder": {}, "local_semantic_enabled": False}
        )
        embedder_info = mem_health.get("embedder") if isinstance(mem_health.get("embedder"), dict) else {}
        return {
            "embedding_backend": embedder_info.get("backend", "unknown"),
            "embedding_model": embedder_info.get("model", ""),
            "embedding_degraded": bool(embedder_info.get("degraded", True)),
            "embedding_degraded_reason": str(embedder_info.get("degraded_reason", "")),
            "embedding_fallback_count": int(embedder_info.get("fallback_count", 0) or 0),
            "memory_degraded_errors": int(mem_health.get("degraded_errors", 0) or 0),
            "frozen_subsystems_enabled": {
                "peer_space": bool(self._peers is not None and self._peers.status().get("enabled")),
                "im_gateway": bool(self._proactive_im is not None),
                "cognition_decisions": bool(self.goals is not None and getattr(self.goals, "decisions", None) is not None),
            },
        }

    @staticmethod
    def _organ_availability(organ: OrganPlugin) -> dict[str, Any]:
        check = getattr(type(organ), "availability", None)
        if check is None:
            return {"available": True}
        available, detail = check(organ)
        return {"available": available, "availability_detail": detail}

    def _approval_organ_name(self, hold: dict[str, str]) -> str:
        if hold["organ_id"] in {"proactive_manual", "proactive_im"}:
            return "主动建议"
        if self._organ_state.plan_organ and hold["organ_id"] == self._organ_state.plan_organ.organ_id:
            return self._organ_state.plan_organ.display_name
        organ = self._task_state.held_organs.get(hold["task_id"]) or self._organ_state.organs.get(hold["organ_id"])
        return organ.display_name if organ else "同伴"

    def proactive_approvals(self, session_id: str | None) -> list[dict[str, Any]]:
        approvals = []
        for hold in self._spinal.list_held():
            row: dict[str, Any] = {**hold, **self._parent_task(hold["task_id"])}
            if row.get("proactive_observation_id") and row.get("session_id") in (None, session_id):
                parent = self._task_state.active_tasks.get(row.get("parent_task_id", ""))
                if parent and row["matched_rule"] == "merge_worktree_changes":
                    patch = next((index for index, rel in enumerate(parent.artifact_paths)
                                  if rel.rsplit("/", 1)[-1] == f"{parent.task_id}_changes.patch"), None)
                    if patch is not None:
                        row["patch_index"] = patch
                approvals.append({**row, "organ_name": self._approval_organ_name(row)})
        return approvals

    def report_task_progress(self, task_id: str, organ_id: str, text: str) -> None:
        self._dispatch_coord.report_task_progress(task_id, organ_id, text)

    def report_task_stream(self, task_id: str, organ_id: str, entry: dict[str, Any]) -> None:
        self._dispatch_coord.report_task_stream(task_id, organ_id, entry)

    def _emit_task_progress(self, item: ActiveTaskItem) -> None:
        self._dispatch_coord.emit_task_progress(item)

    def get_task_artifact(self, task_id: str, index: int) -> str | None:
        return self._dispatch_coord.get_task_artifact(task_id, index)

    def _parent_task(self, approval_id: str) -> dict[str, str]:
        return self._dispatch_coord.parent_task(approval_id)

    async def authorize_tool_action(
        self, task_id: str, organ_id: str, instruction: str, *, rule: str | None = None,
    ) -> bool:
        return await self._dispatch_coord.authorize_tool_action(task_id, organ_id, instruction, rule=rule)

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        return self._dispatch_coord.cancel_task(task_id)

    def stop_goal_request(self, session: str, request: str) -> None:
        """Only cancel tickets belonging to this confirmed goal, including held approvals."""
        if not request.startswith("goal_"):
            raise ValueError("无法确认目标任务。")
        self.cancel_turn(request, session)
        tickets=list(self._task_state.running_tickets.values())
        for task_id in list(self._task_state.held_organs):
            if held:=self._spinal.get_held_ticket(task_id):
                tickets.append(held[0])
        for ticket in tickets:
            if ticket.goal_step and ticket.request_id==request and ticket.session_id==session:
                self.cancel_task(ticket.task_id)

    def cancel_turn(self, request_id: str, session_id: str | None = None) -> dict[str, Any]:
        """Interrupt an in-flight supervisor reply generation."""
        if session_id is None:
            matches = self._bus.queued_sessions(request_id)
            matches.update(sid for sid, rid in self._task_state.active_turn_tasks if rid == request_id)
            if len(matches) > 1:
                return {"ok": False, "status": "ambiguous", "error": "多个会话使用这个请求编号，请指定会话。"}
            session_id = next(iter(matches), "")
        task = self._task_state.active_turn_tasks.get((session_id, request_id))
        if task is not None and not task.done():
            task.cancel()
            return {"ok": True, "request_id": request_id, "status": "cancelling"}
        if self._bus.cancel_queued_turn(session_id, request_id):
            self._emit_reply("已停止本次生成。", SignalLamp.YELLOW, extra={
                **_scope(session_id, request_id), "reply_to": request_id, "interrupted": True,
            })
            return {"ok": True, "request_id": request_id, "status": "cancelling"}
        return {"ok": True, "request_id": request_id, "status": "idle"}

    async def stop(self) -> None:
        self._stopping = True
        tasks = (*self._task_state.bg_tasks, *self._task_state.active_turn_tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self.wait_for_memory_writes()

    async def _on_user_message(self, event: NeuralEvent) -> None:
        if self._stopping:
            return
        request_id = str(event.payload.get("request_id") or event.event_id)
        key = (str(event.payload.get("session_id") or ""), request_id)
        turn = asyncio.create_task(self._process_user_message(event))
        self._task_state.active_turn_tasks[key] = turn
        try:
            await turn
        except asyncio.CancelledError:
            # Only a user stop targets the child. Shutdown cancels the consumer itself.
            consumer = asyncio.current_task()
            if self._stopping or (consumer is not None and consumer.cancelling()):
                raise
            self._emit_reply("已停止本次生成。", SignalLamp.YELLOW, extra={
                **_scope(event.payload.get("session_id"), event.payload.get("request_id")),
                "reply_to": request_id,
                "interrupted": True,
            })
        except Exception:
            logger.exception("Failed to process conversation turn %s", event.event_id)
            self._emit_reply("处理这条消息时遇到错误，请重试。", SignalLamp.RED, extra={
                **_scope(event.payload.get("session_id"), event.payload.get("request_id")),
                "reply_to": request_id,
                "failed": True,
            })
        finally:
            self._save_context(event.payload.get("session_id"))
            self._task_state.active_turn_tasks.pop(key, None)
            self._flush_notices_if_idle()

    def _conversation_busy(self, session_id: str | None) -> bool:
        if not session_id:
            return self._answering or self._bus.waiting_for_conversation
        return self._bus.waiting_in_session(session_id) or any(sid == session_id for sid, _ in self._task_state.active_turn_tasks)

    def _flush_notices_if_idle(self) -> list[str]:
        if self._policy_state.focus_dnd_mode or self._stopping or not self._policy_state.deferred_yellow_notices:
            return []
        notices = list(self._policy_state.deferred_yellow_notices)
        self._policy_state.deferred_yellow_notices.clear()
        unscoped = []
        delivered = []
        for notice in notices:
            if self._conversation_busy(notice.scope.get("session_id")):
                self._policy_state.deferred_yellow_notices.append(notice)
                continue
            if "proactive_observation_id" in notice.scope:
                if self._send_proactive_notice(notice.message, SignalLamp.YELLOW, notice.scope):
                    delivered.append(notice.message)
                continue
            self._note_visible_organ_result(notice.scope.get("session_id"), notice.topic_id, notice.credit)
            if notice.scope.get("session_id"):
                self._emit_reply(notice.message, SignalLamp.YELLOW, extra={**notice.scope, "deferred_flush": True})
            else:
                unscoped.append(notice.message)
            delivered.append(notice.message)
        if unscoped:
            self._emit_reply("\n\n".join(unscoped), SignalLamp.YELLOW, extra={"deferred_flush": True})
        return delivered

    def _context(self, session_id: str | None) -> _ConversationContext:
        return self._context_coord.context(session_id, _ConversationContext)

    def _restore_completed_plan_feedback(self, session_id: str, desktop: dict[str, Any]) -> None:
        self._context_coord.restore_completed_plan_feedback(session_id, desktop)

    def _save_context(self, session_id: str | None) -> None:
        self._context_coord.save_context(session_id)

    def _emit_desktop(self, desktop: DesktopSnapshot, scope: dict[str, str], recall_outcome: str = "") -> None:
        self._context_coord.emit_desktop(desktop, scope, recall_outcome)

    async def _with_memory_context(
        self,
        desktop: DesktopSnapshot,
        session_id: str | None,
        *,
        context: _ConversationContext | None = None,
        route_relation: str | None = None,
    ) -> DesktopSnapshot:
        return await self._context_coord.with_memory_context(
            desktop, session_id, context=context, route_relation=route_relation,
        )

    def _card_context(self, desktop: DesktopSnapshot, session: str | None) -> DesktopSnapshot:
        return self._context_coord.card_context(desktop, session)

    async def _decide_with_recall(
        self, builder: DesktopBuilder, desktop: DesktopSnapshot, session_id: str | None, scope: dict[str, str],
    ) -> tuple[BrainDecision, DesktopSnapshot, bool]:
        return await self._context_coord.decide_with_recall(builder, desktop, session_id, scope)

    async def _process_user_message(self, event: NeuralEvent) -> None:
        await self._turn_coord.process_user_message(event)

    def _note_spawn_rejected(self, reason: str, scope: dict[str, str]) -> None:
        self._bus.emit_nowait(NeuralEvent(
            EventKind.SYNAPSE_UPDATED, SignalLamp.GREEN, "dynamic_organs",
            {"reason": "trial_proposal_rejected", "detail": reason, **scope},
        ))

    def _fallback_organ(self, expected_result: str, read_only: bool) -> OrganPlugin | None:
        organ_id = "organ_code_hands" if expected_result in _ENGINEERING_RESULTS and not read_only else "organ_search_eyes"
        return self._organ_state.organs.get(organ_id)

    def _supports_expected_result(self, organ: OrganPlugin, expected_result: str) -> bool:
        if expected_result not in _ENGINEERING_RESULTS:
            return True
        spec = self._organ_state.dynamic_specs.get(organ.organ_id)
        return (
            organ.organ_id in _GENERAL_ORGANS - {"organ_search_eyes"}
            or (spec is not None and spec.capability_profile in {
                OrganCapabilityProfile.ENGINEERING_SANDBOX, OrganCapabilityProfile.CLI_DELEGATE,
            })
        )

    def _dispatch_trial(
        self, proposal: SpecialistProposal, ticket: OrganTicket, fallback: OrganPlugin | None,
        *, existing: ActiveTaskItem | None = None, approved: bool = False,
    ) -> bool:
        return self._dispatch_coord.dispatch_trial(proposal, ticket, fallback, existing=existing, approved=approved)

    def _mark_dynamic_use(self, organ_id: str) -> None:
        if self.dynamic_organs is not None and organ_id in self._organ_state.dynamic_specs:
            try:
                self.dynamic_organs.mark_used(organ_id)
            except Exception:
                logger.exception("Could not record specialist use: %s", organ_id)

    def _dispatch_or_hold(
        self, organ: OrganPlugin, ticket: OrganTicket, ack_text: str,
        saved_habit_summary: str, reply_to: str | None, *, existing: ActiveTaskItem | None = None,
    ) -> None:
        self._dispatch_coord.dispatch_or_hold(organ, ticket, ack_text, saved_habit_summary, reply_to, existing=existing)

    def _start_task(
        self, organ: OrganPlugin, ticket: OrganTicket, ack_text: str, reply_to: str | None = None,
        *, existing: ActiveTaskItem | None = None,
    ) -> None:
        self._dispatch_coord.start_task(organ, ticket, ack_text, reply_to, existing=existing)

    def _track_task(self, task_id: str, bg: asyncio.Task[None]) -> None:
        self._dispatch_coord.track_task(task_id, bg)

    async def _execute_organ_isolated(self, organ: OrganPlugin, ticket: OrganTicket) -> None:
        await self._dispatch_coord.execute_organ_isolated(organ, ticket)

    async def _on_organ_result(self, event: NeuralEvent) -> None:
        await self._dispatch_coord.on_organ_result(event)

    async def _review_and_finish(
        self, ticket: OrganTicket, result: OrganResult, task: ActiveTaskItem,
    ) -> None:
        await self._review_coord.review_and_finish(ticket, result, task)

    @staticmethod
    def _set_attempt_row(task: ActiveTaskItem, ticket: OrganTicket, row: dict[str, Any]) -> None:
        entry = {
            "round": ticket.followup_round, "organ_id": ticket.organ_id, "organ_name": task.organ_name,
            "updated_at": utc_now_iso(), **row,
        }
        if task.followup_timeline and task.followup_timeline[-1]["round"] == ticket.followup_round:
            task.followup_timeline[-1] = {**task.followup_timeline[-1], **entry}
        else:
            task.followup_timeline.append(entry)

    async def review_organ_result(
        self, packet: OrganReportPacket, allowed: frozenset[BrainReviewAction],
    ) -> BrainReviewDecision:
        return await self._review_coord.review_organ_result(packet, allowed)

    def _continue_organ_review(
        self, ticket: OrganTicket, result: OrganResult, task: ActiveTaskItem, packet: OrganReportPacket,
        decision: BrainReviewDecision,
    ) -> bool:
        return self._review_coord.continue_organ_review(ticket, result, task, packet, decision)

    def _remember_failed_attempt(self, ticket: OrganTicket, result: OrganResult) -> None:
        _remember_failed_attempt_helper(self.dynamic_organs, self._task_state.incomplete_attempts, ticket, result)

    def _record_assignment(
        self, ticket: OrganTicket, result: OrganResult, task: ActiveTaskItem, allow_success: bool,
    ) -> bool:
        return _record_assignment_helper(self.dynamic_organs, ticket, result, task, allow_success)

    def _settle_dynamic_attempts(
        self, ticket: OrganTicket, result: OrganResult, task: ActiveTaskItem, *, allow_success: bool,
    ) -> tuple[str, str] | None:
        return _settle_dynamic_attempts_helper(
            self.dynamic_organs, self._organ_state.all_dynamic_specs, self._task_state.incomplete_attempts, self._task_state.running_tickets,
            ticket, result, task, allow_success=allow_success,
        )

    def _credit_dynamic(self, ticket: OrganTicket, result: OrganResult, success: bool) -> bool:
        return _credit_dynamic_helper(self.dynamic_organs, self._organ_state.all_dynamic_specs, ticket, result, success)

    def record_plan_specialists(
        self, plan_id: str, evidence: list[tuple[OrganTicket, OrganResult]], result: OrganResult,
    ) -> None:
        _record_plan_specialists_helper(self.dynamic_organs, self._organ_state.all_dynamic_specs, plan_id, evidence, result)

    def _rank_experience(self, nodes: list[ActivatedNode]) -> list[ActivatedNode]:
        try:
            return self._plasticity.rank_habits(self._store, nodes, project_key=self._learning_scope)
        except Exception:
            logger.exception("Could not rank project experience")
            # Do not resurrect a disabled inference if its status could not be read.
            return [item for item in nodes if item.neuron.habit_origin != "inferred"]

    def task_experience(self, root_task_id: str) -> list[dict[str, Any]]:
        rows = self._plasticity.habit_experience(
            self._store, project_key=self._learning_scope, root_task_id=root_task_id,
        )
        visible = ("habit_id", "title", "summary", "status", "met", "violated", "accepted", "corrected",
                   "passed", "failed", "last_verdict", "last_outcome", "reviewable", "verification")
        return [{key: row[key] for key in visible} for row in rows]

    def review_habit(self, root_task_id: str, habit_id: str, outcome: str) -> bool:
        if outcome not in ("accepted", "corrected"):
            raise ValueError("请选择采用或纠正。")
        saved = self._plasticity.record_habit_outcome(
            self._store, project_key=self._learning_scope, root_task_id=root_task_id, habit_id=habit_id,
            outcome=outcome,
        )

        if saved and outcome == "corrected" and self.goals:
            self.goals.revoke(root_task_id)
        return saved

    def _learn_organ_result(
        self, ticket: OrganTicket, result: OrganResult, *, acceptance_audit: dict | None = None,
    ) -> None:
        self._review_coord.learn_organ_result(ticket, result, acceptance_audit=acceptance_audit)

    def _finish_review(
        self, ticket: OrganTicket, result: OrganResult, task: ActiveTaskItem, decision: BrainReviewDecision,
        packet: OrganReportPacket,
    ) -> None:
        self._review_coord.finish_review(ticket, result, task, decision, packet)

    def _note_visible_organ_result(
        self, session_id: str | None, topic_id: str | None, credit: tuple[str, str] | None,
    ) -> None:
        self._review_coord.note_visible_organ_result(session_id, topic_id, credit)

    def _deliver_organ_result(
        self, payload: dict[str, Any], result: OrganResult, message: str, *, safe_history: str | None = None,
        credit: tuple[str, str] | None = None,
    ) -> None:
        self._review_coord.deliver_organ_result(payload, result, message, safe_history=safe_history, credit=credit)

    async def _on_approval_resolved(self, event: NeuralEvent) -> None:
        await self._dispatch_coord.on_approval_resolved(event)

    def _reflect_choices(
        self, session: str | None, topic: str, request: str, text: str, *,
        revised: bool = False, answered: bool = False,
    ) -> None:
        self._turn_coord.reflect_choices(session, topic, request, text, revised=revised, answered=answered)

    def _reflect_result(self, ticket: OrganTicket, result: OrganResult, *, ask: bool) -> None:
        self._turn_coord.reflect_result(ticket, result, ask=ask)

    def reflect_pending_goals(self) -> None:
        self._turn_coord.reflect_pending_goals()

    def _reflect_snapshot(self, session: str, state: ReflectionState) -> None:
        self._turn_coord._reflect_snapshot(session, state)

    async def _on_cron_tick(self, event: NeuralEvent) -> None:
        await self._proactive_coord.on_cron_tick(event)

    async def _on_observation(self, event: NeuralEvent) -> None:
        await self._proactive_coord.on_observation(event)

    def _screen_observation(
        self, observation: ObservationEvent,
    ) -> tuple[bool, ObservationEvent, list[ActivatedNode], list[ProspectiveIntention]]:
        return self._proactive_coord.screen_observation(observation)

    async def _appraise_observation(
        self, observation: ObservationEvent, lit_nodes: list[ActivatedNode], matched: list[ProspectiveIntention],
    ) -> None:
        await self._proactive_coord.appraise_observation(observation, lit_nodes, matched)

    async def _call_observation_appraiser(
        self, observation: ObservationEvent, lit_nodes: list[ActivatedNode],
        matched: list[ProspectiveIntention], evidence: str = "",
    ) -> AppraisalDecision:
        return await self._proactive_coord.call_observation_appraiser(observation, lit_nodes, matched, evidence)

    async def _observation_evidence(self, observation: ObservationEvent) -> str:
        return await self._proactive_coord.observation_evidence(observation)

    async def _investigate_observation(self, observation: ObservationEvent, decision: AppraisalDecision) -> str:
        return await self._proactive_coord.investigate_observation(observation, decision)

    def _record_intention(self, proposed: ProspectiveIntention, session_id: str | None, topic: str = "") -> bool:
        return self._proactive_coord.record_intention(proposed, session_id, topic)

    def _settle_observation(
        self, observation: ObservationEvent, decision: AppraisalDecision, *, evidence: str = "",
    ) -> None:
        self._proactive_coord.settle_observation(observation, decision, evidence=evidence)

    def _bind_proactive_proposal(self, decision: AppraisalDecision) -> AppraisalDecision:
        return self._proactive_coord.bind_proactive_proposal(decision)

    def _hold_proactive_ticket(self, ticket: OrganTicket) -> None:
        self._proactive_coord.hold_proactive_ticket(ticket)

    def _resolve_proactive_proposal(self, ticket: OrganTicket, approved: bool, feedback: str) -> None:
        self._proactive_coord.resolve_proactive_proposal(ticket, approved, feedback)

    async def _perform_proactive_send(self, observation_id: str) -> None:
        await self._proactive_coord.perform_proactive_send(observation_id)

    def _finish_proactive_task(self, ticket: OrganTicket, result: OrganResult, item: ActiveTaskItem) -> None:
        self._proactive_coord.finish_proactive_task(ticket, result, item)

    def _emit_proactive_thought(self, observation_id: str, stage: str) -> None:
        self._proactive_coord.emit_proactive_thought(observation_id, stage)

    def _send_proactive_notice(self, notice: str, lamp: SignalLamp, scope: dict[str, Any]) -> bool:
        return self._proactive_coord.send_proactive_notice(notice, lamp, scope)

    def _proactive_session_exists(self, session_id: str | None) -> bool:
        return self._proactive_coord.proactive_session_exists(session_id)

    def _emit_reply(self, text: str, lamp: SignalLamp, extra: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {"text": text}
        if extra:
            payload.update(extra)
        self._loop.reply(payload)
        self._bus.emit_nowait(
            NeuralEvent(
                kind=EventKind.BRAIN_REPLY,
                lamp=lamp,
                source="supervisor",
                payload=payload,
            )
        )
