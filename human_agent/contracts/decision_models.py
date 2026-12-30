"""Decision, minimalist 4-item desktop, organ ticket/result, and spinal verdict models."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from enum import Enum, StrEnum
from typing import Any, Literal

from .acceptance import CriterionSpec
from .dynamic_organ_models import OrganRuntimeConfig, SpecialistProposal
from .event_models import SignalLamp
from .graph_models import ActivatedNode, utc_now_iso
from .orchestration_models import (
    HabitContextItem, HandoffPacket, LimbPlan, LimbStepSpec, TaskContextPack, WorktreeSpec,
)
from .peer_models import PeerCandidate, peer_capability_label
from .proactive_models import ProspectiveIntention
from .sandbox_models import ExecutionScope


class ApprovalMode(StrEnum):
    """Codex-style user-controlled approval granularity."""

    UNTRUSTED = "untrusted"
    ON_REQUEST = "on-request"
    WORKSPACE_AUTO = "workspace-auto"
    NEVER = "never"


class ActionType(str, Enum):
    REPLY_NOW = "reply_now"
    RECALL_CONVERSATION = "recall_conversation"
    FETCH_MEMORY = "fetch_memory"
    MANAGE_SCHEDULE = "manage_schedule"
    DISPATCH_ORGAN = "dispatch_organ"
    DISPATCH_PLAN = "dispatch_plan"
    ASK_PEER = "ask_peer"
    SILENT_LOG = "silent_log"


@dataclass(slots=True)
class ActiveTaskItem:
    task_id: str
    organ_id: str
    organ_name: str
    one_line_status: str
    started_at: str = field(default_factory=utc_now_iso)
    request: str = ""
    status: str = "running"
    activity: list[str] = field(default_factory=list)
    artifact_paths: list[str] = field(default_factory=list)
    session_id: str | None = None
    request_id: str | None = None
    step_details: list[dict[str, Any]] = field(default_factory=list)
    topic_id: str = ""
    feed: list[dict[str, Any]] = field(default_factory=list)
    final_text: str = ""
    step_outputs: dict[str, str] = field(default_factory=dict)
    followup_timeline: list[dict[str, Any]] = field(default_factory=list)
    organ_status: str = "active"
    organ_origin: str = "builtin"
    last_progress_at: str | None = None
    routing: dict[str, Any] = field(default_factory=dict)
    goal_check: str = ""
    acceptance: dict[str, Any] = field(default_factory=dict)
    skill_match: dict[str, Any] = field(default_factory=dict)
    specialist_tokens: int | None = None
    thinking_text: str = ""
    step_thinking: dict[str, str] = field(default_factory=dict)
    trace_id: str = ""
    span_id: str = ""
    parent_span_id: str = ""
    execution_scope: ExecutionScope | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def upsert_tool_step(self, entry: dict[str, Any]) -> dict[str, Any]:
        for index, previous in enumerate(self.feed):
            if previous["id"] == entry["id"]:
                merged = {
                    **entry,
                    "ts": previous["ts"],
                    "detail": entry["detail"] or previous["detail"],
                }
                kept_input = entry.get("input") or previous.get("input")
                kept_output = entry.get("output") or previous.get("output")
                kept_text = entry.get("text") or previous.get("text")
                kept_duration = entry.get("duration_ms") if "duration_ms" in entry else previous.get("duration_ms")
                if kept_input:
                    merged["input"] = kept_input
                if kept_output:
                    merged["output"] = kept_output
                if kept_text:
                    merged["text"] = kept_text
                if isinstance(kept_duration, int) and not isinstance(kept_duration, bool) and kept_duration >= 0:
                    merged["duration_ms"] = kept_duration
                self.feed[index] = merged
                return merged
        self.feed.append(entry)
        del self.feed[:-60]
        return entry


TopicRelation = Literal["continue", "revise_goal", "return", "new"]


@dataclass(slots=True)
class TopicSummary:
    topic_id: str
    is_current: bool
    topic: str = ""
    goal: str = ""
    last_user: str = ""
    last_assistant: str = ""
    needs_input: bool = False


@dataclass(slots=True)
class TopicRouteDecision:
    relation: TopicRelation
    target_topic_id: str | None = None
    topic: str = ""
    goal: str = ""


@dataclass(slots=True)
class SessionSummary:
    session_id: str
    title: str
    updated_at: str
    last_summary: str = ""
    artifact_paths: list[str] = field(default_factory=list)


@dataclass(slots=True)
class RecalledContextItem:
    source_topic_id: str | None
    label: str
    summary: str
    recalled_at: str = field(default_factory=utc_now_iso)
    source_session_id: str | None = None
    artifact_paths: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ScheduleActionRequest:
    """Structured cron schedule operation requested natively by the supervisor brain."""

    operation: Literal["create", "list", "pause", "resume", "delete"]
    schedule_id: str | None = None
    name: str | None = None
    cron_expr: str | None = None
    prompt: str | None = None
    timezone: str = "Asia/Shanghai"
    deliver_to_im: bool = False


@dataclass(slots=True)
class RecallRequest:
    topic_id: str | None = None
    query: str | None = None
    recent_n: int = 3
    mode: Literal["auto", "switch_topic", "pin_note"] = "auto"
    session_id: str | None = None
    scope: Literal["auto", "session", "workspace"] = "auto"


@dataclass(slots=True)
class DesktopSnapshot:
    """Supervisor's clean 4-item desk assembled fresh on every turn (zero stale bloat)."""

    baseline_rules: str
    task_board: list[ActiveTaskItem]
    lit_neurons: list[ActivatedNode]
    recent_turns: list[dict[str, str]]
    current_input: str
    available_organs: list[dict[str, str]] = field(default_factory=list)
    topic_id: str = ""
    available_peers: list[PeerCandidate] = field(default_factory=list)
    is_material_followup: bool = False
    topic_title: str = ""
    current_goal: str = ""
    plan_organ_ids: list[str] = field(default_factory=list)
    active_combo_ids: list[str] = field(default_factory=list)
    other_topics: list[TopicSummary] = field(default_factory=list)
    recalled_notes: list[RecalledContextItem] = field(default_factory=list)
    recall_available: bool = True
    recall_notice: str = ""
    session_id: str | None = None
    request_id: str | None = None
    recent_sessions: list[SessionSummary] = field(default_factory=list)
    manual_specialist_available: bool = False
    specialist_gap: bool = False
    allow_auto_cli: bool = False
    memory_context: dict[str, Any] | None = None
    memory_fetch_available: bool = False
    pinned_user_profile: str = ""
    schedules_available: bool = False
    prospective_available: bool = False
    protected_project: bool = False
    consciousness_frame: dict[str, Any] | None = None
    # Original activation for a same-turn topic change. Not part of the model payload.
    unscoped_neurons: list[ActivatedNode] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "baseline_rules": self.baseline_rules,
            "task_board": [t.to_dict() for t in self.task_board],
            "lit_neurons": [n.to_dict() for n in self.lit_neurons],
            "recent_turns": list(self.recent_turns),
            "current_input": self.current_input,
            "available_organs": list(self.available_organs),
            "topic_id": self.topic_id,
            "available_peers": [asdict(peer) for peer in self.available_peers],
            "topic_title": self.topic_title,
            "current_goal": self.current_goal,
            "plan_organ_ids": list(self.plan_organ_ids),
            "protected_project": self.protected_project,
            "active_combo_ids": list(self.active_combo_ids),
            "other_topics": [
                {"topic_id": item.topic_id, "topic": item.topic, "summary": item.last_assistant}
                for item in self.other_topics
            ],
            "recalled_notes": [asdict(item) for item in self.recalled_notes],
            "recent_sessions": [asdict(item) for item in self.recent_sessions],
            "recall_available": self.recall_available,
            "recall_notice": self.recall_notice,
            "specialist_gap": self.specialist_gap,
            **({"memory_context": self.memory_context} if self.memory_context is not None else {}),
            **({"memory_fetch_available": True} if self.memory_fetch_available else {}),
            **({"pinned_user_profile": self.pinned_user_profile} if self.pinned_user_profile else {}),
            **({"schedules_available": True} if self.schedules_available else {}),
            **({"consciousness_frame": self.consciousness_frame} if self.consciousness_frame is not None else {}),
        }


@dataclass(slots=True)
class LearnedHabitSpec:
    """Optional new habit extracted when user teaches a rule or replaces an old habit."""

    topic_key: str
    title: str
    trigger_cues: list[str]
    core_summary: str
    linked_organ_id: str | None = None


@dataclass(slots=True)
class BrainDecision:
    action: ActionType
    reply_text: str
    target_organ: str | None = None
    organ_instruction: str | None = None
    used_edge_ids: list[str] = field(default_factory=list)
    learned_habit: LearnedHabitSpec | None = None
    source_needed: str | None = None
    expected_result: str = "inspect"
    forgotten_habit_id: str | None = None
    peer_capability: str | None = None
    verify_command: str | None = None
    scope_paths: list[str] = field(default_factory=list)
    plan_steps: list[LimbStepSpec] = field(default_factory=list)
    recall_request: RecallRequest | None = None
    applied_habit_ids: list[str] = field(default_factory=list)
    spawn_specialist: SpecialistProposal | None = None
    create_specialist: SpecialistProposal | None = None
    spawn_rejected: bool = False
    memory_uri: str | None = None
    schedule_action: ScheduleActionRequest | None = None
    prospective_intention: ProspectiveIntention | None = None
    # The model's own line for a dispatch. Empty when reply_text uses the fixed wording.
    dispatch_note: str = ""
    acceptance_criteria: list[CriterionSpec] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action.value,
            "reply_text": self.reply_text,
            "target_organ": self.target_organ,
            "organ_instruction": self.organ_instruction,
            "used_edge_ids": list(self.used_edge_ids),
            "learned_habit": asdict(self.learned_habit) if self.learned_habit else None,
            "source_needed": self.source_needed,
            "expected_result": self.expected_result,
            "forgotten_habit_id": self.forgotten_habit_id,
            "peer_capability": self.peer_capability,
            "verify_command": self.verify_command,
            "scope_paths": list(self.scope_paths),
            "plan_steps": [asdict(step) for step in self.plan_steps],
            "recall_request": asdict(self.recall_request) if self.recall_request else None,
            "applied_habit_ids": list(self.applied_habit_ids),
            "spawn_specialist": self.spawn_specialist is not None,
            "create_specialist": self.create_specialist is not None,
            **({"dispatch_note": self.dispatch_note} if self.dispatch_note else {}),
            **({"acceptance_criteria": [c.to_dict() for c in self.acceptance_criteria]} if self.acceptance_criteria else {}),
            **({"memory_uri": self.memory_uri} if self.memory_uri is not None else {}),
            **({"schedule_action": asdict(self.schedule_action)} if self.schedule_action is not None else {}),
        }


@dataclass(slots=True)
class OrganTicket:
    task_id: str
    organ_id: str
    instruction: str
    used_edge_ids: list[str] = field(default_factory=list)
    skill_doc_path: str | None = None
    user_request: str = ""
    source_needed: str | None = None
    expected_result: str = "inspect"
    topic_id: str = ""
    peer_capability: str | None = None
    peer_id: str | None = None
    session_id: str | None = None
    request_id: str | None = None
    worktree_base_ref: str | None = None
    scope_paths: list[str] = field(default_factory=list)
    collab_board_path: str | None = None
    handoff_packets: list[HandoffPacket] = field(default_factory=list)
    verify_command: str | None = None
    cli_session_id: str | None = None
    defer_merge_approval: bool = False
    worktree: WorktreeSpec | None = None
    worktree_key: str | None = None
    worktree_branch: str | None = None
    notes_path: str | None = None
    read_only: bool = False
    limb_plan: LimbPlan | None = None
    plan_id: str | None = None
    step_id: str | None = None
    context_pack: TaskContextPack | None = None
    followup_round: int = 0
    max_followup_rounds: int = 2
    previous_attempt_summary: str = ""
    previous_failure_fingerprint: str = ""
    root_task_id: str | None = None
    restricted_tools: list[str] | None = None
    require_isolated_write: bool = False
    organ_config: OrganRuntimeConfig | None = None
    goal_step: bool = False
    requirements: dict[str, Any] = field(default_factory=dict)
    acceptance_criteria: list[CriterionSpec] = field(default_factory=list)
    method_card_title: str = ""
    acceptance_generation: str = ""
    stage_file: bool = False
    proactive: bool = False
    proactive_observation_id: str | None = None
    max_steps: int | None = None
    timeout_sec: float | None = None
    approved_command: str | None = None
    routing: dict[str, Any] = field(default_factory=dict)
    document_step: bool = False
    review_paths: tuple[str, ...] = ()
    revision_feedback: str = ""
    prior_attempts: list[dict[str, Any]] = field(default_factory=list)
    activated_concepts: list[str] = field(default_factory=list)
    trace_id: str = ""
    span_id: str = ""
    parent_span_id: str = ""
    execution_scope: ExecutionScope | None = None

    @property
    def approval_instruction(self) -> str:
        if self.peer_capability is None:
            return self.instruction
        label = peer_capability_label(self.peer_capability)
        text = f"{self.instruction}\n\n目标实例　{self.peer_id}\n协作类别　{label}"
        if self.source_needed:
            text += f"\n需要核对的共享资料　{self.source_needed}"
        return text


@dataclass(frozen=True, slots=True)
class VerifiedFile:
    """Transient data from the authorized writer. Only the digest is persisted."""

    path: str
    digest: str
    lines: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HabitFeedback:
    root_task_id: str
    task_id: str
    habit_id: str
    verdict: Literal["met", "violated", "unknown", "not_applicable"]
    evidence_kind: str
    artifact_digest: str
    created_at: str
    project_key: str = "default"
    verification: Literal["passed", "failed", "unknown"] = "unknown"


@dataclass(frozen=True, slots=True)
class HabitExperience:
    """Totals for a live rule revision, plus the requested or most recent receipt."""

    habit_id: str
    title: str
    summary: str
    origin: str
    met: int
    violated: int
    accepted: int
    corrected: int
    passed: int
    failed: int
    verified_met: int
    last_root_task_id: str
    last_task_id: str
    last_verdict: str
    last_outcome: str
    verification: str
    evidence_kind: str
    artifact_digest: str
    updated_at: str

    @property
    def score(self) -> int:
        """Ranking evidence, not a probability or a causal estimate.

        A direct review supersedes the proxy on the same root. A correction
        offsets two successful uses, so one new pass cannot erase it.
        """
        return self.accepted + self.verified_met - 2 * self.corrected

    @property
    def status(self) -> str:
        if self.origin != "inferred":
            return "protected"
        if self.corrected >= 2 and self.score <= -2:
            return "disabled"
        if self.score < 0:
            return "demoted"
        return "active" if self.score >= 2 else "trial"

    @property
    def reviewable(self) -> bool:
        return (not self.last_outcome and self.last_verdict != "not_applicable"
                and self.verification != "failed" and self.status != "disabled")


@dataclass(frozen=True, slots=True)
class DocumentReview:
    verdict: Literal["pass", "revise", "blocked"]
    summary: str
    fix_paths: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()


RuntimeFailure = Literal["", "retrieval_loop", "tool_loop", "runtime_error"]


@dataclass(slots=True)
class OrganResult:
    task_id: str
    organ_id: str
    success: bool
    one_line_summary: str
    detail_file_path: str | None = None
    lamp: SignalLamp = SignalLamp.YELLOW
    used_edge_ids: list[str] = field(default_factory=list)
    needs_input: bool = False
    artifact_paths: list[str] = field(default_factory=list)
    learning_outcome: bool | None = None
    branch_name: str | None = None
    commit_sha: str | None = None
    changed_files: list[str] = field(default_factory=list)
    cli_session_id: str | None = None
    exit_code: int = 0
    verification_passed: bool | None = None
    merge_approved: bool | None = None
    worktree: WorktreeSpec | None = None
    verification_exit_code: int | None = None
    duration_ms: int = 0
    verification_message: str = ""
    baseline_approved: bool | None = None
    structured_findings: str = ""
    command_summary: str = ""
    spinal_violation: bool = False
    approval_denied: bool = False
    deliverable_text: str = ""
    steps_taken: int = 0
    prepared_repair: Callable[[], tuple[str, str, float]] | None = field(default=None, repr=False, compare=False)
    regression_readback: Callable[[], dict | None] | None = field(default=None, repr=False, compare=False)
    file_readback: Callable[[], VerifiedFile | None] | None = field(default=None, repr=False, compare=False)
    document_review: DocumentReview | None = None
    document_readbacks: tuple[Callable[[], VerifiedFile | None], ...] = field(default=(), repr=False, compare=False)
    command_digest: str = ""
    acceptance_outcome: str = ""
    source_group: str = ""
    bundle_checks: list[dict] = field(default_factory=list)
    initial_checks: list[dict] = field(default_factory=list)
    repair_count: int = 0
    runtime_failure: RuntimeFailure = ""
    # Transient projection, populated by the supervisor from the accepted audit.
    # None distinguishes historic caller fixtures from a live review with no habit evidence.
    reviewed_habits: dict[str, str] | None = field(default=None, repr=False, compare=False)


class BrainReviewAction(str, Enum):
    DELIVER = "deliver"
    FOLLOWUP_SAME_ORGAN = "followup_same_organ"
    HANDOFF_OTHER_ORGAN = "handoff_other_organ"
    ASK_USER = "ask_user"


@dataclass(slots=True)
class BrainReviewDecision:
    action: BrainReviewAction
    user_reply: str = ""
    followup_instruction: str | None = None
    target_organ: str | None = None
    gap_reason: str = ""
    spawn_specialist: SpecialistProposal | None = None
    review_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class OrganReportPacket:
    user_request: str
    current_goal: str
    organ_id: str
    organ_name: str
    followup_round: int
    one_line_summary: str
    structured_findings: str
    success: bool
    exit_code: int
    verification_passed: bool | None
    merge_approved: bool | None
    changed_files: tuple[str, ...]
    artifact_paths: tuple[str, ...]
    needs_input: bool
    baseline_approved: bool | None = None
    stop_reason: str = ""
    expected_result: str = "inspect"
    followup_instruction: str = ""
    allow_specialist_spawn: bool = False
    merge_completed: bool = False
    verification_exit_code: int | None = None
    deliverable_text: str = ""
    user_style_hint: str = ""
    runtime_failure: RuntimeFailure = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class SubAgentRunOutput:
    success: bool
    one_line_summary: str
    trace_file_path: str | None = None
    steps_taken: int = 0
    needs_input: bool = False
    artifact_paths: list[str] = field(default_factory=list)
    learning_outcome: bool | None = None
    branch_name: str | None = None
    commit_sha: str | None = None
    changed_files: list[str] = field(default_factory=list)
    cli_session_id: str | None = None
    exit_code: int = 0
    verification_passed: bool | None = None
    merge_approved: bool | None = None
    worktree: WorktreeSpec | None = None
    verification_exit_code: int | None = None
    duration_ms: int = 0
    verification_message: str = ""
    baseline_approved: bool | None = None
    structured_findings: str = ""
    command_summary: str = ""
    spinal_violation: bool = False
    approval_denied: bool = False
    deliverable_text: str = ""
    regression_readback: Callable[[], dict | None] | None = field(default=None, repr=False, compare=False)
    file_readback: Callable[[], VerifiedFile | None] | None = field(default=None, repr=False, compare=False)
    document_review: DocumentReview | None = None
    document_readbacks: tuple[Callable[[], VerifiedFile | None], ...] = field(default=(), repr=False, compare=False)
    command_digest: str = ""
    verified_command: str = ""
    runtime_failure: RuntimeFailure = ""


@dataclass(slots=True)
class SafetyVerdict:
    allowed: bool
    reason: str = ""
    matched_rule: str = ""
