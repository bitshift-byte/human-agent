"""Explicit runtime state containers for SupervisorBrain."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from human_agent.contracts import (
    ActiveTaskItem,
    ApprovalMode,
    ConsciousnessFramePolicy,
    DynamicOrganSpec,
    ExecutionScope,
    OrganResult,
    OrganTicket,
    WorktreeSpec,
)
from human_agent.core.orchestration import PlanOrgan
from human_agent.ports import OrganPlugin, WorkspaceScopeResolverPort

from .approval_helpers import DeferredOrganNotice, SpawnApproval, ToolApproval

if TYPE_CHECKING:
    from .brain_loop import _ConversationContext


@dataclass(slots=True)
class TaskRuntimeState:
    """In-flight and recent task execution state."""

    active_tasks: dict[str, ActiveTaskItem] = field(default_factory=dict)
    recent_tasks: deque[ActiveTaskItem] = field(default_factory=lambda: deque(maxlen=12))
    running_tickets: dict[str, OrganTicket] = field(default_factory=dict)
    cancelled_tasks: set[str] = field(default_factory=set)
    bg_tasks: set[asyncio.Task[None]] = field(default_factory=set)
    bg_tasks_by_id: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    plan_children: dict[str, OrganTicket] = field(default_factory=dict)
    reviews: set[str] = field(default_factory=set)
    incomplete_attempts: dict[str, dict[str, tuple[OrganTicket, OrganResult]]] = field(default_factory=dict)
    active_turn_tasks: dict[tuple[str, str], asyncio.Task[None]] = field(default_factory=dict)
    held_followups: dict[str, ActiveTaskItem] = field(default_factory=dict)
    held_organs: dict[str, OrganPlugin] = field(default_factory=dict)
    spinal_violations: set[str] = field(default_factory=set)


@dataclass(slots=True)
class ApprovalPolicyState:
    """Approval modes, holds, DND policy, and review-skip switches."""

    approval_mode: ApprovalMode = ApprovalMode.ON_REQUEST
    session_approved_rules: dict[str, set[str]] = field(default_factory=dict)
    spawn_approvals: dict[str, SpawnApproval] = field(default_factory=dict)
    tool_approvals: dict[str, ToolApproval] = field(default_factory=dict)
    rejected_actions: set[tuple[str, str]] = field(default_factory=set)
    focus_dnd_mode: bool = False
    deferred_yellow_notices: list[DeferredOrganNotice] = field(default_factory=list)
    fast_review_skip: bool = False
    pre_dispatch_intuition_enabled: bool = True
    session_path_grants: dict[str, set[str]] = field(default_factory=dict)
    session_last_external_scope: dict[str, ExecutionScope] = field(default_factory=dict)
    pending_scope_approvals: dict[str, tuple[str, ExecutionScope]] = field(default_factory=dict)


@dataclass(slots=True)
class OrganRegistryState:
    """Registered builtin/dynamic organs and cerebellum plan binding."""

    organs: dict[str, OrganPlugin] = field(default_factory=dict)
    dynamic_specs: dict[str, DynamicOrganSpec] = field(default_factory=dict)
    all_dynamic_specs: dict[str, DynamicOrganSpec] = field(default_factory=dict)
    dynamic_factory: Callable[[DynamicOrganSpec], OrganPlugin] | None = None
    plan_organ: PlanOrgan | None = None
    release_review_checkout: Callable[[WorktreeSpec], Awaitable[None]] | None = None
    scope_resolver: WorkspaceScopeResolverPort | None = None


@dataclass(slots=True)
class MemorySessionState:
    """Per-session conversation contexts, memory metadata, and V3.0 consciousness frame policy."""

    default_context: _ConversationContext
    frame_policy: ConsciousnessFramePolicy
    contexts: dict[str, _ConversationContext] = field(default_factory=dict)
    latest_memory_meta: dict[str, tuple[str, str]] = field(default_factory=dict)
    latest_funnel: dict[str, dict[str, int]] = field(default_factory=dict)
    memory_writes: dict[asyncio.Task[None], str] = field(default_factory=dict)
    brain_mode: str = "associative_v3"


def _state_alias(container_attr: str, field_name: str) -> property:
    """Create a backward-compatible property delegating to a state container field."""

    def _get(self: Any) -> Any:
        return getattr(getattr(self, container_attr), field_name)

    def _set(self: Any, value: Any) -> None:
        setattr(getattr(self, container_attr), field_name, value)

    return property(_get, _set)


class SupervisorStateMixin:
    """Backward-compatible private attribute aliases backed by explicit state containers."""

    _task_state: TaskRuntimeState
    _policy_state: ApprovalPolicyState
    _organ_state: OrganRegistryState
    _session_state: MemorySessionState

    # TaskRuntimeState aliases
    _active_tasks = _state_alias("_task_state", "active_tasks")
    _recent_tasks = _state_alias("_task_state", "recent_tasks")
    _running_tickets = _state_alias("_task_state", "running_tickets")
    _cancelled_tasks = _state_alias("_task_state", "cancelled_tasks")
    _bg_tasks = _state_alias("_task_state", "bg_tasks")
    _bg_tasks_by_id = _state_alias("_task_state", "bg_tasks_by_id")
    _plan_children = _state_alias("_task_state", "plan_children")
    _reviews = _state_alias("_task_state", "reviews")
    _incomplete_attempts = _state_alias("_task_state", "incomplete_attempts")
    _active_turn_tasks = _state_alias("_task_state", "active_turn_tasks")
    _held_followups = _state_alias("_task_state", "held_followups")
    _held_organs = _state_alias("_task_state", "held_organs")
    _spinal_violations = _state_alias("_task_state", "spinal_violations")

    # ApprovalPolicyState aliases
    _approval_mode = _state_alias("_policy_state", "approval_mode")
    _session_approved_rules = _state_alias("_policy_state", "session_approved_rules")
    _spawn_approvals = _state_alias("_policy_state", "spawn_approvals")
    _tool_approvals = _state_alias("_policy_state", "tool_approvals")
    _rejected_actions = _state_alias("_policy_state", "rejected_actions")
    _focus_dnd_mode = _state_alias("_policy_state", "focus_dnd_mode")
    _deferred_yellow_notices = _state_alias("_policy_state", "deferred_yellow_notices")
    _fast_review_skip = _state_alias("_policy_state", "fast_review_skip")
    _pre_dispatch_intuition_enabled = _state_alias("_policy_state", "pre_dispatch_intuition_enabled")

    # OrganRegistryState aliases
    _organs = _state_alias("_organ_state", "organs")
    _dynamic_specs = _state_alias("_organ_state", "dynamic_specs")
    _all_dynamic_specs = _state_alias("_organ_state", "all_dynamic_specs")
    _dynamic_factory = _state_alias("_organ_state", "dynamic_factory")
    _plan_organ = _state_alias("_organ_state", "plan_organ")
    _release_review_checkout = _state_alias("_organ_state", "release_review_checkout")

    # MemorySessionState aliases
    _default_context = _state_alias("_session_state", "default_context")
    _contexts = _state_alias("_session_state", "contexts")
    _latest_memory_meta = _state_alias("_session_state", "latest_memory_meta")
    _latest_funnel = _state_alias("_session_state", "latest_funnel")
    _memory_writes = _state_alias("_session_state", "memory_writes")
    _frame_policy = _state_alias("_session_state", "frame_policy")
    _brain_mode = _state_alias("_session_state", "brain_mode")
