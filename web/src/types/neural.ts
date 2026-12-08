export type NeuronType = "concept" | "habit" | "organ" | "peer";
export type SynapseStatus = "trial" | "active" | "expired";
export type SignalLamp = "red" | "yellow" | "green";

export type EventKind =
  | "user_message"
  | "neuron_activated"
  | "desktop_assembled"
  | "llm_trace"
  | "brain_reply"
  | "brain_reply_delta"
  | "organ_dispatch"
  | "organ_progress"
  | "organ_stream"
  | "organ_result"
  | "spinal_hold"
  | "spinal_released"
  | "approval_resolved"
  | "synapse_updated"
  | "sleep_report"
  | "cron_tick";

export interface Neuron {
  neuron_id: string;
  neuron_type: NeuronType;
  title: string;
  trigger_cues: string[];
  core_summary: string;
  doc_path: string | null;
  topic_key: string | null;
  activation_count: number;
  last_activated_at: string | null;
}

export interface Synapse {
  edge_id: string;
  from_id: string;
  to_id: string;
  weight: number;
  status: SynapseStatus;
  success_streak: number;
  valid_from: string;
  valid_until: string | null;
  last_fired_at: string | null;
}

export interface ActivatedNode {
  neuron: Neuron;
  energy: number;
  via_edges: string[];
}

export interface ActivationTrace {
  cue_text: string;
  seed_ids: string[];
  top_nodes: ActivatedNode[];
  traversed_edges: string[];
  elapsed_ms: number;
  synapses?: Synapse[];
}

export type TaskStepStatus =
  | "pending"
  | "running"
  | "completed"
  | "failed"
  | "needs_input"
  | "interrupted";

export interface TaskStep {
  step_id: string;
  organ_name: string;
  status: TaskStepStatus;
  scope_paths: string[];
  detail: string;
  milestone: string;
  attempt: number;
  artifact_paths: string[];
  updated_at?: string;
}

export interface TaskFeedItem {
  id: string;
  kind: "tool";
  tool: string;
  title: string;
  detail: string;
  status: "running" | "done" | "error";
  ts: string;
  step_id?: string;
  organ_name?: string;
}

export type OrganStreamPayload = {
  task_id: string;
  session_id: string;
  request_id: string;
  step_id?: string;
} & (
  | { kind: "tool_start" | "tool_end"; feed_item: TaskFeedItem }
  | { kind: "text_delta"; delta: string; reset?: boolean }
  | { kind: "message"; text: string }
);

export type OrganLifecycle = "active" | "trial" | "dormant" | "retired";
export type OrganOrigin = "builtin" | "manual" | "brain_generated";

export interface ManagedOrgan {
  organ_id: string;
  display_name: string;
  core_summary: string;
  trigger_cues: string[];
  origin: OrganOrigin;
  status: OrganLifecycle;
  capability_profile?: "research_readonly" | "workspace_inspect" | "engineering_sandbox" | "cli_delegate";
  pinned: boolean;
  weight: number | null;
  total_passed: number;
  total_failed: number;
  available?: boolean;
}

export interface OrganAttempt {
  round: number;
  organ_id: string;
  organ_name: string;
  status: string;
  instruction?: string;
  summary?: string;
  review?: "deliver" | "ask_user" | "followup_same_organ" | "handoff_other_organ";
  reason?: string;
  updated_at: string;
}

export interface ActiveTaskItem {
  task_id: string;
  organ_id: string;
  organ_name: string;
  one_line_status: string;
  started_at?: string;
  request?: string;
  status:
    | "running"
    | "held"
    | "completed"
    | "failed"
    | "cancelled"
    | "needs_input"
    | "interrupted"
    | "rejected"
    | string;
  activity: string[];
  artifact_paths: string[];
  step_details?: TaskStep[];
  feed?: TaskFeedItem[];
  final_text?: string;
  step_outputs?: Record<string, string>;
  followup_timeline?: OrganAttempt[];
  organ_status?: OrganLifecycle;
  organ_origin?: OrganOrigin;
}

export interface DesktopSnapshot {
  baseline_rules: string;
  task_board: ActiveTaskItem[];
  lit_neurons: ActivatedNode[];
  recent_turns: Array<{ role: string; content: string }>;
  current_input: string;
  topic_title?: string;
  current_goal?: string;
  recalled_notes?: Array<{
    source_topic_id?: string | null;
    source_session_id?: string | null;
    label: string;
    summary: string;
    artifact_paths?: string[];
  }>;
  recent_sessions?: Array<{
    session_id: string;
    title: string;
    updated_at: string;
    last_summary: string;
    artifact_paths?: string[];
  }>;
  other_topics?: Array<{
    topic_id: string;
    topic: string;
    summary: string;
  }>;
  available_organs: Array<{
    organ_id: string;
    display_name: string;
    core_summary: string;
  }>;
}

export type ApprovalStatus = "pending" | "approved" | "rejected" | "interrupted";

export interface HeldApproval {
  task_id: string;
  parent_task_id?: string | null;
  organ_id?: string;
  organ_name?: string;
  user_request: string;
  instruction: string;
  reason: string;
  matched_rule?: string;
  status?: ApprovalStatus;
  resolved?: "approved" | "rejected" | "interrupted" | null;
}

export interface RegisteredOrgan {
  organ_id: string;
  display_name: string;
  core_summary: string;
  skill_doc_path: string | null;
  available?: boolean;
  availability_detail?: string;
}

export interface StatusSnapshot {
  llm_provider: string;
  focus_dnd_mode: boolean;
  active_tasks: ActiveTaskItem[];
  recent_tasks: ActiveTaskItem[];
  held_approvals: HeldApproval[];
  deferred_yellow: string[];
  registered_organs: RegisteredOrgan[];
}

export interface NeuralEvent {
  event_id: string;
  kind: EventKind;
  lamp: SignalLamp;
  source: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface FullStateSnapshot {
  neurons: Neuron[];
  synapses: Synapse[];
  status: StatusSnapshot;
  recent_events: NeuralEvent[];
  conversation: NeuralEvent[];
}

export interface SleepReport {
  merged_count: number;
  decayed_count: number;
  pruned_count: number;
  distilled_count: number;
  summary: string;
  organ_lifecycle_changes?: string[];
}

export interface PlasticityNotice {
  id: string;
  reason:
    | "habit_encoded"
    | "habit_forgotten"
    | "user_correction"
    | "task_success"
    | "task_failure"
    | "approval_rejected"
    | string;
  newNeuron?: Neuron;
  forgottenNeuron?: Neuron;
  newSynapses?: Synapse[];
  expiredSynapses?: Synapse[];
  updatedSynapses?: Synapse[];
  createdAt: string;
}

export interface WorkspaceSession {
  session_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  pending_approvals: number;
}

export interface WorkspaceReply {
  event_id: string;
  text: string;
  preview_text?: string;
  created_at: string;
  lamp: SignalLamp;
  task_id: string | null;
  approval_id: string | null;
}

export interface WorkspaceApproval {
  task_id: string;
  parent_task_id: string | null;
  organ_name: string;
  user_request: string;
  instruction: string;
  reason: string;
  status: ApprovalStatus;
}

export interface WorkspaceTurn {
  sequence: number;
  session_id: string;
  request_id: string;
  user_text: string;
  created_at: string;
  status: "pending" | "replied" | "failed" | "interrupted";
  error: string | null;
  activation: ActivationTrace | null;
  replies: WorkspaceReply[];
  tasks: ActiveTaskItem[];
  approvals: WorkspaceApproval[];
}

export interface WorkspaceSnapshot {
  session: WorkspaceSession | null;
  sessions: WorkspaceSession[];
  turns: WorkspaceTurn[];
  before: number | null;
  neurons: Neuron[];
  synapses: Synapse[];
  task_drafts?: Record<string, Record<string, string>>;
  reply_drafts?: Record<string, string>;
  storage_error: string | null;
}

export interface WorkspacePage {
  session: WorkspaceSession;
  turns: WorkspaceTurn[];
  before: number | null;
}

export interface ConversationTurn {
  id: string;
  sequence?: number;
  sessionId?: string;
  requestId?: string;
  userText?: string;
  userCreatedAt?: string;
  replyText?: string;
  replyPreviewText?: string;
  replyTaskId?: string | null;
  streamingText?: string;
  replyLamp?: SignalLamp;
  replyCreatedAt?: string;
  extraReplies?: WorkspaceReply[];
  pending?: boolean;
  error?: string | null;
  trace?: ActivationTrace;
  desktop?: DesktopSnapshot;
  plasticity?: PlasticityNotice[];
  dispatchedTaskId?: string;
  tasks?: ActiveTaskItem[];
  heldApproval?: HeldApproval;
  approvals?: HeldApproval[];
}
