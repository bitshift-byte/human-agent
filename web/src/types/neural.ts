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
  | "board_updated"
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
  kind: "tool" | "note";
  tool: string;
  title: string;
  detail: string;
  text?: string;
  status: "running" | "done" | "error";
  ts: string;
  input?: string;
  output?: string;
  duration_ms?: number;
  step_id?: string;
  organ_name?: string;
}

export type OrganStreamPayload = {
  task_id: string;
  session_id: string;
  request_id: string;
  step_id?: string;
} & (
  | { kind: "tool_start" | "tool_end" | "note"; feed_item: TaskFeedItem }
  | { kind: "text_delta"; delta: string; reset?: boolean }
  | { kind: "thinking_delta"; delta: string; reset?: boolean }
  | { kind: "message"; text: string }
);

export type OrganLifecycle = "active" | "trial" | "dormant" | "retired";
export type OrganOrigin = "builtin" | "manual" | "brain_generated";
export type OrganCapabilityProfile = "research_readonly" | "workspace_inspect" | "engineering_sandbox" | "cli_delegate";
export type OrganBindingMode = "inherit_all" | "scoped" | "none";

export interface SkillBindingConfig {
  mode: OrganBindingMode;
  preload_skills: string[];
  allowed_skills: string[];
  preload_char_budget: number;
}

export interface McpBindingConfig {
  mode: OrganBindingMode;
  allowed_servers: string[];
  allowed_tools: Record<string, string[]>;
  read_only_only: boolean;
}

export interface MemoryBindingConfig {
  inherit_user_profile: boolean;
  inherit_project_context: boolean;
  private_memory: boolean;
  shared_namespaces: string[];
  recall_mode: "inject_only" | "on_demand_tool";
  write_policy: "none" | "nightly_distill" | "private_direct";
  context_token_budget: number;
}

export interface ModelOverrideConfig {
  provider_profile: string | null;
  model: string | null;
  temperature: number | null;
  reasoning_effort: "low" | "medium" | "high" | null;
}

export interface ExecutionPolicyConfig {
  max_steps: number | null;
  timeout_sec: number | null;
  disallowed_tools: string[];
  extra_approval_tools: string[];
  default_scope_paths: string[];
  allow_web_search: boolean | null;
  pinned_reference_files: string[];
  default_verify_command: string | null;
  output_style_hint: string;
  cli_model: string | null;
  cli_extra_args: string[];
}

export interface OrganRuntimeConfig {
  schema_version: number;
  skills: SkillBindingConfig;
  mcp: McpBindingConfig;
  memory: MemoryBindingConfig;
  model: ModelOverrideConfig;
  execution: ExecutionPolicyConfig;
  extra: Record<string, unknown>;
}

export type OrganRuntimeConfigPatch = {
  schema_version?: number;
  skills?: Partial<SkillBindingConfig>;
  mcp?: Partial<McpBindingConfig>;
  memory?: Partial<MemoryBindingConfig>;
  model?: Partial<ModelOverrideConfig>;
  execution?: Partial<ExecutionPolicyConfig>;
  extra?: Record<string, unknown>;
};

export interface OrganMcpServerOption {
  server_id: string;
  display_name: string;
  enabled: boolean;
  tools: { name: string; description: string; read_only: boolean }[];
}

export interface OrganEditorOptions {
  skills: { skill_id: string; name: string; description: string }[];
  mcp_servers: OrganMcpServerOption[];
  model_profiles: { id: string; label: string; model: string; available: boolean }[];
  profile_tools: Record<OrganCapabilityProfile, string[]>;
  cli_backends: string[];
}

export interface ManagedOrgan {
  organ_id: string;
  display_name: string;
  core_summary: string;
  trigger_cues: string[];
  origin: OrganOrigin;
  status: OrganLifecycle;
  capability_profile?: OrganCapabilityProfile;
  runtime_backend?: string;
  allowed_tools?: string[];
  config?: OrganRuntimeConfig;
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

export interface TaskRollbackSummary {
  available: boolean;
  rolled_back: boolean;
  rolled_back_at?: string | null;
  files: string[];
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
  thinking_text?: string;
  step_thinking?: Record<string, string>;
  followup_timeline?: OrganAttempt[];
  organ_status?: OrganLifecycle;
  organ_origin?: OrganOrigin;
  rollback?: TaskRollbackSummary;
}

export interface WorkingStateDecision {
  text: string;
  episode_id?: string;
}

export interface WorkingStateMilestone {
  summary: string;
  episode_ids: string[];
}

export interface WorkingStateCard {
  topic_id: string;
  project_key: string;
  title: string;
  goal: string;
  constraints: string[];
  decisions: WorkingStateDecision[];
  rejected_options: string[];
  open_questions: string[];
  key_artifacts: string[];
  compacted_milestones: WorkingStateMilestone[];
  excluded_episode_ids: string[];
  last_compacted_seq: number;
  updated_at: string;
}

export interface RecalledEpisode {
  episode_id: string;
  session_id: string;
  topic_id: string;
  title: string;
  summary: string;
  artifact_paths: string[];
  created_at: string;
  score: number;
  age_hours: number;
  reason: string;
}

export interface BiTemporalEdge {
  edge_id: string;
  src_id: string;
  relation: string;
  dst_id: string;
  fact_text: string;
  source_episode_id: string | null;
  confidence: number;
  weight: number;
  valid_from: string;
  valid_until: string | null;
  superseded_by: string | null;
  recorded_at: string;
}

export interface ContextTokenBudget {
  total_limit: number;
  zone_a_tokens: number;
  zone_b_tokens: number;
  zone_c_tokens: number;
  zone_d_tokens: number;
  zone_e_tokens: number;
  used_total: number;
}

export interface OmittedIndexItem {
  episode_id: string;
  label?: string;
  title?: string;
  summary?: string;
  artifact_paths?: string[];
  created_at?: string;
  age_hours?: number;
  reason?: string;
}

export interface ContextWindowSummary {
  model_window: number;
  base_budget: number;
  high_water: number;
}

export interface ContextEpochSnapshot {
  epoch_id: string;
  topic_id: string;
  epoch_event: string;
  estimated_tokens: number;
  base_budget: number;
  high_water: number;
  anchor_tokens?: number;
  anchor_episode_ids?: string[];
  folded_episode_ids?: string[];
  omitted_index?: OmittedIndexItem[];
  created_at?: string;
}

export interface DesktopContextDirectory {
  other_topics: Array<{ topic_id: string; topic: string; summary: string }>;
  recent_sessions: Array<{
    session_id: string;
    title: string;
    updated_at: string;
    last_summary: string;
    artifact_paths?: string[];
  }>;
  recalled_notes: Array<{
    source_topic_id?: string | null;
    source_session_id?: string | null;
    label: string;
    summary: string;
    artifact_paths?: string[];
  }>;
}

export interface NightlyOccurrence {
  night: string;
  scheduled_at: string;
  state: string;
  attempts: number;
  updated_at: string;
  detail?: string | null;
}

export interface NightlyJobStatus {
  enabled: boolean;
  schedule_time: string;
  timezone: string;
  next_run_at: string | null;
  last_occurrence: NightlyOccurrence | null;
}

export interface NightlySleepStatus extends NightlyJobStatus {
  peer_archive?: NightlyJobStatus | null;
}

export interface PeerProfileItem {
  peer_id: string;
  name: string;
  title: string;
  capabilities: string[];
  updated_at?: string;
}

export interface PeerSpaceDetail {
  enabled: boolean;
  connected?: boolean;
  state?: string;
  mode?: string;
  instance_id?: string;
  space_name?: string;
  name?: string;
  title?: string;
  capabilities?: string[];
  peer_count?: number;
  observation_count?: number;
  detail?: string | null;
  online_peers?: PeerProfileItem[];
}

export interface TrustTierDescriptor {
  tier: string;
  label: string;
  summary: string;
  require_approval: boolean;
  operations: string[];
}

export interface PrecompilerStatus {
  compiled: boolean;
  compiled_at: string | null;
  map: string | null;
  rules: string | null;
  pitfalls: string | null;
  digest: string | null;
}

export interface MemoryContextBundle {
  topic_id: string;
  project_key: string;
  working_state: WorkingStateCard;
  recent_episodes: RecalledEpisode[];
  active_facts: BiTemporalEdge[];
  historical_facts: BiTemporalEdge[];
  hot_turns: Array<{ role: string; content: string }>;
  budget: ContextTokenBudget;
  assembly_ms: number;
  context_epoch?: ContextEpochSnapshot | null;
  context_epoch_mode?: string;
  context_window?: ContextWindowSummary | null;
  omitted_index?: OmittedIndexItem[];
  folded_episode_ids?: string[];
  funnel?: Record<string, number>;
  desktop_context?: DesktopContextDirectory | null;
}

export interface MemoryEpisodeDetail {
  episode_id: string;
  session_id: string;
  topic_id: string;
  project_key: string;
  sequence: number;
  user_text: string;
  assistant_text: string;
  summary: string;
  artifact_paths: string[];
  importance: number;
  stability_hours: number;
  access_count: number;
  created_at: string;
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
  memory_context?: MemoryContextBundle | null;
  context_epoch?: ContextEpochSnapshot | null;
  omitted_index?: OmittedIndexItem[];
}

export type ApprovalStatus = "pending" | "approved" | "rejected" | "interrupted";
export type ApprovalKind = "generic" | "merge" | "git_baseline" | "peer" | "command";

export interface TurnAttachment {
  attachment_id: string;
  name: string;
  rel_path: string;
  mime: string;
  size: number;
}

export interface TurnMetrics {
  input_tokens?: number;
  output_tokens?: number;
  cached_tokens?: number;
  total_tokens?: number;
  specialist_tokens?: number;
  review_tokens?: number;
  elapsed_ms?: number;
  end_to_end_ms?: number;
  model?: string;
}

export interface EnvironmentSummary {
  workspace_name: string;
  workspace_path: string;
  git_branch: string | null;
  git_dirty_count: number;
  sandbox_mode: string;
}

export interface SessionSearchResult {
  session_id: string;
  title: string;
  updated_at: string;
  pinned?: boolean;
  snippet: string;
  sequence?: number;
  match_type: "title" | "message";
}

export interface WorkspaceFileItem {
  path: string;
  name: string;
}

export interface HeldApproval {
  task_id: string;
  parent_task_id?: string | null;
  organ_id?: string;
  organ_name?: string;
  user_request: string;
  instruction: string;
  reason: string;
  matched_rule?: string;
  approval_kind?: ApprovalKind;
  allow_session_grant?: boolean;
  decision_feedback?: string | null;
  grant_scope?: "once" | "session_rule" | null;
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

export type ApprovalMode = "untrusted" | "on-request" | "workspace-auto" | "never";

export interface StatusSnapshot {
  llm_provider: string;
  focus_dnd_mode: boolean;
  approval_mode?: ApprovalMode;
  active_tasks: ActiveTaskItem[];
  recent_tasks: ActiveTaskItem[];
  held_approvals: HeldApproval[];
  deferred_yellow: string[];
  registered_organs: RegisteredOrgan[];
  environment?: EnvironmentSummary;
  pre_dispatch_intuition_enabled?: boolean;
  shadow_observer_enabled?: boolean;
  shadow_observation_count?: number;
  fast_review_skip?: boolean;
  latest_memory_funnel?: Record<string, number>;
  model_tiers?: Record<string, string>;
  nightly_sleep?: NightlySleepStatus | null;
  peer_space?: PeerSpaceDetail | null;
  context_epoch_mode?: string;
  context_window?: ContextWindowSummary | null;
  semantic_retrieval_enabled?: boolean;
  precompiler?: PrecompilerStatus | null;
  trust_tiers?: TrustTierDescriptor[];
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
  pinned?: boolean;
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
  matched_rule?: string;
  approval_kind?: ApprovalKind;
  allow_session_grant?: boolean;
  decision_feedback?: string | null;
  grant_scope?: "once" | "session_rule" | null;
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
  attachments?: TurnAttachment[];
  metrics?: TurnMetrics;
  thinking_text?: string;
}

export interface MCPToolDescriptorItem {
  server_id: string;
  name: string;
  description: string;
  input_schema: Record<string, unknown>;
  read_only: boolean;
  destructive: boolean;
}

export interface MCPServerConfigItem {
  server_id: string;
  display_name: string;
  transport: "stdio" | "streamable_http";
  enabled: boolean;
  command: string;
  args: string[];
  env: Record<string, string>;
  url: string;
  headers: Record<string, string>;
  read_only_tools: string[];
  timeout_sec: number;
  created_at: string;
  updated_at: string;
}

export interface MCPServerStatusItem {
  server_id: string;
  display_name: string;
  transport: "stdio" | "streamable_http";
  enabled: boolean;
  connected: boolean;
  tool_count: number;
  tools: MCPToolDescriptorItem[];
  last_error: string | null;
}

export interface ExternalSkillItem {
  skill_id: string;
  name: string;
  description: string;
  source: "workspace" | "user_home" | "custom";
  skill_dir: string;
  skill_md_path: string;
  has_scripts: boolean;
  has_references: boolean;
  has_assets: boolean;
  allowed_tools: string[];
  reference_files: string[];
  script_files: string[];
}

export interface ExternalSkillDocument {
  metadata: ExternalSkillItem;
  body_markdown: string;
  frontmatter: Record<string, unknown>;
}

export interface SkillDraftProposalItem {
  draft_id: string;
  fingerprint: string;
  kind: "new_skill" | "refine_patch";
  skill_id: string;
  name: string;
  description: string;
  skill_markdown: string;
  diff_preview: string;
  target_skill_path: string | null;
  source_traces: string[];
  evidence_summary: string;
  confidence: number;
  status: "pending" | "approved" | "rejected";
  created_at: string;
  decided_at: string | null;
  decision_note: string | null;
  applied_path: string | null;
}

export interface UserScheduleItem {
  schedule_id: string;
  name: string;
  prompt: string;
  cron_expr: string;
  timezone: string;
  session_id: string | null;
  enabled: boolean;
  deliver_to_im: boolean;
  created_at: string;
  updated_at: string;
  last_run_at: string | null;
  last_status: string | null;
  last_error: string | null;
  run_count: number;
  next_run_at: string | null;
}

export interface MemoryMarkdownDocItem {
  kind: "user" | "memory";
  path: string;
  content: string;
  updated_at: string;
  synced_facts: number;
}

export interface IMChannelItem {
  channel_id: string;
  kind: "feishu" | "telegram";
  display_name: string;
  enabled: boolean;
  webhook_url: string;
  bot_token: string;
  verification_token: string;
  signing_secret: string;
  default_chat_id: string;
  bot_mention_id?: string;
  allowed_sender_ids: string[];
  created_at: string;
  updated_at: string;
}

export interface WorkspaceSnapshot {
  session: WorkspaceSession | null;
  sessions: WorkspaceSession[];
  turns: WorkspaceTurn[];
  before: number | null;
  neurons: Neuron[];
  synapses: Synapse[];
  task_drafts?: Record<string, Record<string, string>>;
  task_thinking?: Record<string, Record<string, string>>;
  reply_drafts?: Record<string, string>;
  storage_error: string | null;
}

export interface WorkspacePage {
  session: WorkspaceSession;
  turns: WorkspaceTurn[];
  before: number | null;
}

export interface BoardNoteRecord {
  seq: number;
  plan_id: string;
  organ_id: string;
  note: string;
  created_at: string;
}

export interface PlanBoardSummary {
  plan_id: string;
  status: string;
  user_request: string;
  session_id: string | null;
  request_id: string | null;
  step_count: number;
  completed_count: number;
  running_count: number;
  note_count: number;
  board_bytes: number;
  updated_at: string;
}

export interface PlanStepSpec {
  step_id: string;
  organ_id: string;
  organ_name: string;
  instruction: string;
  depends_on: string[];
  scope_paths: string[];
  expected_result: "inspect" | "file" | "code_change" | "verify" | string;
  source_needed?: string | null;
  verify_command: string | null;
  on_failure_retry_step: string | null;
  max_retries: number;
  read_only: boolean;
}

export interface PlanStepRecord {
  plan_id: string;
  step_id: string;
  organ_id: string;
  organ_name: string;
  status: TaskStepStatus | string;
  worktree_path: string | null;
  branch_name: string | null;
  scope_paths: string[];
  milestone_note: string;
  updated_at: string;
  attempt: number;
  detail: string;
  artifact_paths: string[];
}

export interface PlanBoardSnapshot {
  plan_id: string;
  status: string;
  updated_at: string;
  user_request: string;
  session_id: string | null;
  request_id: string | null;
  require_merge_approval: boolean;
  verify_command: string | null;
  step_specs: PlanStepSpec[];
  steps: PlanStepRecord[];
  notes: BoardNoteRecord[];
  board_path: string;
  board_markdown: string;
  board_bytes: number;
  board_in_sync: boolean;
}

export interface BoardUpdateEvent {
  plan_id: string;
  reason: string;
  step_id?: string | null;
  board: PlanBoardSnapshot | null;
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
  streamingThinking?: string;
  thinkingText?: string;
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
  attachments?: TurnAttachment[];
  metrics?: TurnMetrics;
}

export interface SystemProviderSetting {
  provider_id: string;
  label: string;
  description: string;
  model: string;
  base_url: string;
  api_key_configured: boolean;
  api_key_masked: string;
  supports_empty_fallback: boolean;
}

export interface SystemAgentPolicySetting {
  sandbox: "auto" | "native" | "docker" | "microvm" | string;
  worktree_backend: "auto" | "git" | "snapshot" | string;
  auto_spawn: "auto" | "off" | string;
  spinal_guard_enforced: boolean;
  trial_promotion_threshold: number;
  skills_dirs: string;
  fast_review_skip?: boolean;
  pre_dispatch_intuition?: boolean;
}

export interface SystemSettingsSnapshot {
  desktop_mode: boolean;
  active_provider: string;
  providers: SystemProviderSetting[];
  agent_policy: SystemAgentPolicySetting;
  restart_required?: boolean;
}

export interface SystemConnectionTestResult {
  ok: boolean;
  latency_ms: number;
  status_code: number | null;
  detail: string;
}
