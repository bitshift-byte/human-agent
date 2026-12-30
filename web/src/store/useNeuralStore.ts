import { isSessionId } from "@/lib/identifiers";
import { create } from "zustand";
import { fetchApi, readDesktopApprovalLink } from "@/lib/desktop";
import { openEventStream, type AppEventStream } from "@/lib/eventStream";
import type {
  ActivationTrace,
  ActiveTaskItem,
  ApprovalMode,
  BoardUpdateEvent,
  FramePolicySummary,
  UnifiedGraphStats,
  ConversationTurn,
  DesktopSnapshot,
  EnvironmentSummary,
  FullStateSnapshot,
  HeldApproval,
  MemoryContextBundle,
  MemoryEpisodeDetail,
  NeuralEvent,
  Neuron,
  NightlySleepStatus,
  OrganStreamPayload,
  PeerSpaceDetail,
  PlanBoardSnapshot,
  PlanBoardSummary,
  PlasticityNotice,
  PrecompilerStatus,
  RegisteredOrgan,
  SessionSearchResult,
  SleepReport,
  Synapse,
  TrustTierDescriptor,
  TurnAttachment,
  WorkingStateCard,
  WorkspaceApproval,
  WorkspaceFileItem,
  WorkspacePage,
  WorkspaceSession,
  WorkspaceSnapshot,
  WorkspaceTurn,
} from "@/types/neural";

type ActivePage = "chat" | "neurons" | "settings";
export type SettingsTab = "api" | "agents" | "skills" | "mcp" | "schedules" | "memory" | "peers" | "im";
const SETTINGS_TABS: readonly SettingsTab[] = ["api", "agents", "skills", "mcp", "schedules", "memory", "peers", "im"];
type ThemeMode = "light" | "dark";
export type RightPanelTab = "activity" | "approvals" | "specialist" | "board" | "memory" | "trace" | "proactive" | "growth";
export interface TraceSelectionTarget {
  traceId?: string;
  sessionId?: string;
  requestId?: string;
}
export type ToastTone = "ok" | "warn" | "danger" | "neutral";
export interface ToastItem {
  id: string;
  message: string;
  tone?: ToastTone;
}
export interface ProactiveSummary {
  mode: string;
  noticeCount: number;
  pendingApprovalCount: number;
}
type TaskDrafts = Record<string, Record<string, string>>;
const toastTimers = new Map<string, number>();
let toastSeq = 0;

const SEEN_EVENT_IDS = new Set<string>();
const NOTIFIED_FAILED_TASK_IDS = new Set<string>();

function readInitialRoute(): {
  sessionId: string | null;
  page: ActivePage;
  node: string | null;
  settingsTab: SettingsTab;
} {
  if (typeof window === "undefined") {
    return { sessionId: null, page: "chat", node: null, settingsTab: "api" };
  }
  const query = new URLSearchParams(window.location.search);
  const approvalLink = readDesktopApprovalLink();
  const rawSession = approvalLink?.sessionId ?? query.get("session");
  const view = query.get("view");
  const rawTab = query.get("tab");
  let page: ActivePage = "chat";
  let settingsTab: SettingsTab = "api";
  if (!approvalLink) {
    if (view === "neurons") {
      page = "neurons";
    } else if (view === "organs") {
      page = "settings";
      settingsTab = "agents";
    } else if (view === "settings") {
      page = "settings";
      if (rawTab && (SETTINGS_TABS as readonly string[]).includes(rawTab)) {
        settingsTab = rawTab as SettingsTab;
      }
    }
  }
  return {
    sessionId:
      rawSession && isSessionId(rawSession) ? rawSession : null,
    page,
    node: query.get("node"),
    settingsTab,
  };
}

function syncRouteUrl(
  sessionId: string | null,
  page: ActivePage,
  node: string | null,
  settingsTab?: SettingsTab,
  push = false
) {
  if (typeof window === "undefined") return;
  const query = new URLSearchParams();
  if (sessionId) query.set("session", sessionId);
  if (page !== "chat") query.set("view", page);
  if (page === "neurons" && node) query.set("node", node);
  if (page === "settings" && settingsTab && settingsTab !== "api") {
    query.set("tab", settingsTab);
  }
  const qs = query.toString();
  const nextUrl = window.location.pathname + (qs ? `?${qs}` : "");
  if (nextUrl !== window.location.pathname + window.location.search) {
    if (push) window.history.pushState(null, "", nextUrl);
    else window.history.replaceState(null, "", nextUrl);
  }
}

function getInitialTheme(): ThemeMode {
  if (typeof window === "undefined") return "dark";
  const saved = window.localStorage.getItem("ha-theme");
  if (saved === "light" || saved === "dark") return saved;
  return window.matchMedia("(prefers-color-scheme: dark)").matches
    ? "dark"
    : "light";
}

function applyThemeClass(theme: ThemeMode) {
  if (typeof document === "undefined") return;
  document.documentElement.classList.toggle("dark", theme === "dark");
  window.localStorage.setItem("ha-theme", theme);
}

const MAIN_SESSION_KEY = "ha-main-session";

/**
 * The main chat is a per-device preference over existing sessions. Without a valid
 * preference, the session the workspace would have opened anyway becomes the main one.
 */
function resolveMainSessionId(sessions: WorkspaceSession[], preferred: string | null): string | null {
  if (preferred && sessions.some((session) => session.session_id === preferred)) return preferred;
  return sessions[0]?.session_id ?? null;
}

function readMainSessionId(): string | null {
  if (typeof window === "undefined") return null;
  const saved = window.localStorage.getItem(MAIN_SESSION_KEY);
  return saved && isSessionId(saved) ? saved : null;
}

function persistMainSessionId(sessionId: string | null) {
  if (typeof window === "undefined") return;
  if (sessionId) window.localStorage.setItem(MAIN_SESSION_KEY, sessionId);
  else window.localStorage.removeItem(MAIN_SESSION_KEY);
}

function getInitialLeftSidebarOpen(): boolean {
  if (typeof window === "undefined") return true;
  return window.innerWidth >= 1024;
}

function getInitialRightInspectorOpen(): boolean {
  if (typeof window === "undefined") return false;
  // Below the desktop breakpoint the inspector is a modal drawer, so it never opens on load.
  if (window.innerWidth < 1024) return false;
  const saved = window.localStorage.getItem("ha-right-inspector");
  if (saved === "1") return true;
  if (saved === "0") return false;
  return window.innerWidth >= 1280;
}

function readDismissedTasks(): Set<string> {
  try {
    const stored: unknown = JSON.parse(window.sessionStorage.getItem("ha-dismissed-specialist-tasks") ?? "[]");
    return new Set(Array.isArray(stored) ? stored.filter((id): id is string => typeof id === "string") : []);
  } catch {
    return new Set();
  }
}

function upsertNeuronList(list: Neuron[], incoming: Neuron): Neuron[] {
  const idx = list.findIndex((n) => n.neuron_id === incoming.neuron_id);
  if (idx === -1) return [...list, incoming];
  const next = [...list];
  next[idx] = { ...next[idx], ...incoming };
  return next;
}

function upsertSynapseList(list: Synapse[], incoming: Synapse[]): Synapse[] {
  if (!incoming.length) return list;
  const map = new Map(list.map((s) => [s.edge_id, s]));
  for (const syn of incoming) {
    map.set(syn.edge_id, { ...(map.get(syn.edge_id) ?? syn), ...syn });
  }
  return Array.from(map.values());
}

function upsertWorkspaceSession(
  sessions: WorkspaceSession[],
  incoming: WorkspaceSession
): WorkspaceSession[] {
  return [
    incoming,
    ...sessions.filter((s) => s.session_id !== incoming.session_id),
  ].sort((a, b) => {
    const pinDiff = Number(Boolean(b.pinned)) - Number(Boolean(a.pinned));
    if (pinDiff !== 0) return pinDiff;
    return b.updated_at.localeCompare(a.updated_at);
  });
}

function toHeldApproval(approval: WorkspaceApproval): HeldApproval {
  return {
    task_id: approval.task_id,
    parent_task_id: approval.parent_task_id,
    organ_name: approval.organ_name,
    user_request: approval.user_request,
    instruction: approval.instruction,
    reason: approval.reason,
    matched_rule: approval.matched_rule,
    approval_kind: approval.approval_kind,
    allow_session_grant: approval.allow_session_grant,
    decision_feedback: approval.decision_feedback,
    grant_scope: approval.grant_scope,
    status: approval.status,
    resolved: approval.status === "pending" ? null : approval.status,
  };
}

function projectWorkspaceTurn(
  turn: WorkspaceTurn,
  existing?: ConversationTurn
): ConversationTurn {
  const firstReply = turn.replies[0];
  const extraReplies = turn.replies.slice(1);
  const approvals = turn.approvals.map(toHeldApproval);
  const isPending = turn.status === "pending" && !firstReply;

  return {
    id: `turn_${turn.session_id}_${turn.sequence}`,
    sequence: turn.sequence,
    sessionId: turn.session_id,
    requestId: turn.request_id,
    userText: turn.user_text,
    userCreatedAt: turn.created_at,
    replyText: firstReply?.text,
    replyPreviewText: firstReply?.preview_text,
    replyTaskId: firstReply?.task_id,
    streamingText: isPending ? existing?.streamingText : undefined,
    streamingThinking: isPending ? existing?.streamingThinking : undefined,
    thinkingText: turn.thinking_text || existing?.thinkingText || existing?.streamingThinking,
    replyLamp: firstReply?.lamp,
    replyCreatedAt: firstReply?.created_at,
    extraReplies: extraReplies.length > 0 ? extraReplies : undefined,
    pending: isPending,
    error: turn.error,
    trace: turn.activation ?? existing?.trace,
    desktop: existing?.desktop,
    plasticity: existing?.plasticity,
    dispatchedTaskId: turn.tasks[0]?.task_id ?? existing?.dispatchedTaskId,
    tasks: turn.tasks,
    heldApproval: approvals[0],
    approvals,
    attachments: turn.attachments ?? existing?.attachments,
    metrics: turn.metrics ?? existing?.metrics,
    traceId: turn.trace_id || existing?.traceId,
    rootSpanId: turn.root_span_id || existing?.rootSpanId,
  };
}

function mergeTurnList(
  current: ConversationTurn[],
  incoming: WorkspaceTurn
): ConversationTurn[] {
  const existingIdx = current.findIndex(
    (item) =>
      (item.sequence !== undefined && item.sequence === incoming.sequence) ||
      (item.requestId !== undefined && item.requestId === incoming.request_id)
  );
  const projected = projectWorkspaceTurn(
    incoming,
    existingIdx !== -1 ? current[existingIdx] : undefined
  );
  if (existingIdx === -1) {
    return [...current, projected].sort(
      (a, b) => (a.sequence ?? Number.MAX_SAFE_INTEGER) - (b.sequence ?? Number.MAX_SAFE_INTEGER)
    );
  }
  const next = [...current];
  next[existingIdx] = projected;
  return next.sort(
    (a, b) => (a.sequence ?? Number.MAX_SAFE_INTEGER) - (b.sequence ?? Number.MAX_SAFE_INTEGER)
  );
}

function collectTasksFromTurns(
  turns: ConversationTurn[],
  base: Record<string, ActiveTaskItem>
): Record<string, ActiveTaskItem> {
  const next = { ...base };
  for (const turn of turns) {
    for (const task of turn.tasks ?? []) {
      next[task.task_id] = task;
    }
  }
  return next;
}

function collectPendingApprovals(turns: ConversationTurn[]): HeldApproval[] {
  const pending: HeldApproval[] = [];
  for (const turn of turns) {
    for (const approval of turn.approvals ?? []) {
      if (!approval.resolved && approval.status === "pending") {
        pending.push(approval);
      }
    }
  }
  return pending;
}

function focusNewRunningTask(state: NeuralStoreState, tasks: ActiveTaskItem[]): Partial<NeuralStoreState> {
  const started = tasks.filter((task) => task.status === "running" && !state.seenRunningTaskIds.has(task.task_id));
  if (!started.length) return {};
  const seenRunningTaskIds = new Set([...state.seenRunningTaskIds, ...started.map((task) => task.task_id)]);
  const task = started.filter((item) => !state.dismissedTaskIds.has(item.task_id)).at(-1);
  // Inline specialist card expands inside the main chat stream; keep the user's current right tab intact.
  return task ? { seenRunningTaskIds, focusedTaskId: task.task_id, focusedArtifactIndex: null } : { seenRunningTaskIds };
}

function retainRunningDrafts(drafts: TaskDrafts, tasks: ActiveTaskItem[]): TaskDrafts {
  const next = { ...drafts };
  let changed = false;
  for (const task of tasks) {
    if (!next[task.task_id]) continue;
    const entries = Object.entries(next[task.task_id]);
    const runningSteps = new Set(task.step_details?.filter((step) => step.status === "running").map((step) => step.step_id));
    const current = task.status === "running" || task.status === "held"
      ? entries.filter(([step]) => !step || runningSteps.has(step))
      : [];
    if (current.length === entries.length) continue;
    if (current.length) next[task.task_id] = Object.fromEntries(current);
    else delete next[task.task_id];
    changed = true;
  }
  return changed ? next : drafts;
}

function resetTaskFocus(state: NeuralStoreState): Partial<NeuralStoreState> {
  const taskBound = state.rightPanelTab === "specialist" || state.rightPanelTab === "board";
  return {
    focusedTaskId: null,
    focusedArtifactIndex: null,
    rightPanelTab: taskBound ? "activity" : state.rightPanelTab,
    tasksById: {},
    taskDrafts: {},
    taskThinking: {},
  };
}

function describeError(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback;
}

export async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetchApi(url, { cache: "no-store", ...init });
  const body = await res.json().catch(() => null);
  if (!res.ok || !body) {
    throw new Error(body?.error || `请求失败 (${res.status})`);
  }
  return body as T;
}

let workspaceEventSource: AppEventStream | null = null;
let workspaceRetryTimer: number | null = null;
let historyAbortController: AbortController | null = null;
let autoSelectedFirstSession = false;

interface NeuralStoreState {
  // Connection & Runtime
  connectionState: "connecting" | "connected" | "reconnecting" | "offline";
  sessionReady: boolean;
  storageError: string | null;
  llmProvider: string;
  environment: EnvironmentSummary | null;
  nightlySleep: NightlySleepStatus | null;
  peerSpace: PeerSpaceDetail | null;
  precompiler: PrecompilerStatus | null;
  semanticRetrievalEnabled: boolean;
  trustTiers: TrustTierDescriptor[];
  brainMode: string;
  framePolicy: FramePolicySummary | null;
  unifiedGraphStats: UnifiedGraphStats | null;
  latestMemoryFunnel: Record<string, number>;
  focusDndMode: boolean;
  approvalMode: ApprovalMode;
  deferredYellow: string[];
  isSleeping: boolean;
  latestSleepReport: SleepReport | null;
  proactiveRevision: number;
  memoryRevision: number;
  errorBanner: string | null;

  // Core Brain & Body Data
  neurons: Neuron[];
  synapses: Synapse[];
  registeredOrgans: RegisteredOrgan[];
  organRegistryRevision: number;
  tasksById: Record<string, ActiveTaskItem>;
  taskDrafts: TaskDrafts;
  taskThinking: TaskDrafts;
  heldApprovals: HeldApproval[];
  recentEvents: NeuralEvent[];
  plasticityFeed: PlasticityNotice[];

  // Live Cognition Context
  latestTrace: ActivationTrace | null;
  latestDesktop: DesktopSnapshot | null;
  memoryContext: MemoryContextBundle | null;

  // Durable Multi-Session Conversation State
  turns: ConversationTurn[];
  sessions: WorkspaceSession[];
  activeSession: WorkspaceSession | null;
  activeSessionId: string | null;
  defaultWorkspace: string;
  mainSessionId: string | null;
  historyBefore: number | null;
  loadingHistory: boolean;
  creatingSession: boolean;

  // Proprioception Board State
  collabPlans: PlanBoardSummary[];
  boardsByPlanId: Record<string, PlanBoardSnapshot>;
  activeBoardPlanId: string | null;
  boardModalOpen: boolean;
  lastBoardPulseStepId: string | null;
  loadingBoard: boolean;

  // UI Shell State
  activePage: ActivePage;
  settingsTab: SettingsTab;
  selectedNeuronId: string | null;
  leftSidebarOpen: boolean;
  rightInspectorOpen: boolean;
  rightPanelTab: RightPanelTab;
  focusedTaskId: string | null;
  focusedArtifactIndex: number | null;
  selectedTraceTarget: TraceSelectionTarget | null;
  dismissedTaskIds: Set<string>;
  seenRunningTaskIds: Set<string>;
  commandPaletteOpen: boolean;
  theme: ThemeMode;
  proactiveSummary: ProactiveSummary;
  toasts: ToastItem[];

  // Actions
  connectSSE: () => () => void;
  refreshState: () => Promise<void>;
  sendMessage: (text: string, attachments?: TurnAttachment[]) => Promise<void>;
  resolveApproval: (
    taskId: string,
    approved: boolean,
    options?: { feedback?: string; grantScope?: "once" | "session_rule" }
  ) => Promise<void>;
  cancelTask: (taskId: string) => Promise<void>;
  rollbackTask: (
    taskId: string,
    force?: boolean
  ) => Promise<{ ok: boolean; conflicts?: string[]; error?: string }>;
  cancelTurn: (requestId: string) => Promise<void>;
  uploadAttachment: (file: File) => Promise<TurnAttachment | null>;
  searchWorkspaceFiles: (query: string) => Promise<WorkspaceFileItem[]>;
  toggleDnd: () => Promise<void>;
  setApprovalMode: (mode: ApprovalMode) => Promise<void>;
  runSleepCycle: () => Promise<SleepReport | null>;
  triggerPatrol: (anomaly?: boolean) => Promise<boolean>;
  dismissSleepReport: () => void;
  clearError: () => void;

  // Session & History Actions
  startNewSession: () => Promise<void>;
  selectSession: (sessionId: string) => void;
  setMainSession: (sessionId: string) => void;
  renameSession: (sessionId: string, title: string) => Promise<void>;
  togglePinSession: (sessionId: string, pinned: boolean) => Promise<void>;
  setSessionWorkspace: (sessionId: string, workspaceRoot: string) => Promise<string | null>;
  deleteSession: (sessionId: string) => Promise<void>;
  searchSessions: (query: string) => Promise<SessionSearchResult[]>;
  loadOlderHistory: () => Promise<void>;

  // V3.0 Unified Memory Graph Controls
  fetchMemoryContext: (sessionId?: string | null) => Promise<void>;
  updateWorkingState: (
    topicId: string,
    patch: Partial<Pick<WorkingStateCard, "goal" | "constraints" | "decisions" | "rejected_options" | "key_artifacts">>
  ) => Promise<void>;
  excludeMemoryEpisode: (topicId: string, episodeId: string) => Promise<void>;
  fetchMemoryEpisode: (episodeId: string) => Promise<MemoryEpisodeDetail | null>;

  // Navigation & UI Actions
  setActivePage: (page: ActivePage) => void;
  setSettingsTab: (tab: SettingsTab) => void;
  openSettingsTab: (tab: SettingsTab) => void;
  selectNeuron: (neuronId: string | null, jumpToAtlas?: boolean) => void;
  setLeftSidebarOpen: (open: boolean | ((prev: boolean) => boolean)) => void;
  setRightInspectorOpen: (open: boolean | ((prev: boolean) => boolean)) => void;
  setRightPanelTab: (tab: RightPanelTab) => void;
  openSpecialistTask: (taskId: string, artifactIndex?: number) => void;
  openTrace: (target: TraceSelectionTarget) => void;
  clearFocusedArtifact: () => void;
  fetchCollabPlans: (sessionId?: string | null) => Promise<void>;
  fetchBoardSnapshot: (planId: string) => Promise<PlanBoardSnapshot | null>;
  selectBoardPlan: (planId: string) => void;
  openBoard: (planId?: string | null, openModal?: boolean) => void;
  setBoardModalOpen: (open: boolean) => void;
  setCommandPaletteOpen: (open: boolean) => void;
  toggleTheme: () => void;
  setProactiveSummary: (summary: ProactiveSummary) => void;
  pushToast: (message: string, tone?: ToastTone) => void;
  dismissToast: (id: string) => void;
}

function adoptMainSession(sessions: WorkspaceSession[], preferred: string | null): string | null {
  const mainSessionId = resolveMainSessionId(sessions, preferred);
  if (mainSessionId !== preferred) persistMainSessionId(mainSessionId);
  return mainSessionId;
}

const initialRoute = readInitialRoute();
const initialTheme = getInitialTheme();
applyThemeClass(initialTheme);

export const useNeuralStore = create<NeuralStoreState>((set, get) => {
  const connectWorkspaceStream = (sessionId: string | null) => {
    if (workspaceRetryTimer !== null) {
      window.clearTimeout(workspaceRetryTimer);
      workspaceRetryTimer = null;
    }
    workspaceEventSource?.close();
    workspaceEventSource = null;
    historyAbortController?.abort();
    historyAbortController = null;

    set({ sessionReady: false, loadingHistory: false });

    const url =
      "/api/workspace/events" +
      (sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "");
    const es = openEventStream(url);
    workspaceEventSource = es;

    const isCurrent = () => workspaceEventSource === es;

    es.addEventListener("proactive", () => {
      if (isCurrent()) set((state) => ({ proactiveRevision: state.proactiveRevision + 1 }));
    });
    es.addEventListener("snapshot", (msg) => {
      if (!isCurrent()) return;
      set((state) => ({ proactiveRevision: state.proactiveRevision + 1 }));
      try {
        const snap = JSON.parse((msg as MessageEvent).data) as WorkspaceSnapshot;
        const mainSessionId = snap.storage_error
          ? get().mainSessionId
          : adoptMainSession(snap.sessions, get().mainSessionId);
        if (
          !autoSelectedFirstSession &&
          !sessionId &&
          !get().creatingSession &&
          snap.sessions.length > 0
        ) {
          autoSelectedFirstSession = true;
          const firstId = mainSessionId ?? snap.sessions[0].session_id;
          syncRouteUrl(firstId, get().activePage, get().selectedNeuronId);
          set({
            sessions: snap.sessions,
            neurons: snap.neurons.length ? snap.neurons : get().neurons,
            synapses: snap.synapses.length ? snap.synapses : get().synapses,
            activeSessionId: firstId,
            mainSessionId,
          });
          connectWorkspaceStream(firstId);
          return;
        }
        autoSelectedFirstSession = true;

        set((prev) => {
          const existingByReq = new Map(
            prev.turns
              .filter((t) => t.requestId)
              .map((t) => [t.requestId!, t])
          );
          const projectedTurns = snap.turns.map((t) => {
            const turn = projectWorkspaceTurn(t, existingByReq.get(t.request_id));
            if (turn.pending && snap.reply_drafts) turn.streamingText = snap.reply_drafts[t.request_id];
            return turn;
          });
          const persistedRequests = new Set(snap.turns.map((turn) => turn.request_id));
          const optimistic = prev.turns.filter((turn) => turn.sessionId === sessionId && turn.sequence === undefined &&
            turn.requestId && !persistedRequests.has(turn.requestId));
          const tasksById = collectTasksFromTurns(projectedTurns, prev.tasksById);
          for (const turn of snap.turns) {
            for (const t of turn.tasks ?? []) {
              if (t.status === "failed" || t.status === "rejected") {
                NOTIFIED_FAILED_TASK_IDS.add(t.task_id);
              }
            }
          }
          const lastTrace =
            [...projectedTurns].reverse().find((t) => t.trace)?.trace ??
            prev.latestTrace;
          const sessionPending = collectPendingApprovals(projectedTurns);

          return {
            ...focusNewRunningTask(prev, snap.turns.flatMap((turn) => turn.tasks)),
            connectionState: snap.storage_error ? "offline" : "connected",
            sessionReady: true,
            storageError: snap.storage_error,
            activeSession: snap.session,
            sessions: snap.sessions,
            defaultWorkspace: (snap as unknown as { default_workspace?: string }).default_workspace ?? prev.defaultWorkspace,
            mainSessionId,
            turns: [...projectedTurns, ...optimistic],
            historyBefore: snap.before,
            neurons: snap.neurons.length ? snap.neurons : prev.neurons,
            synapses: snap.synapses.length ? snap.synapses : prev.synapses,
            tasksById,
            taskDrafts: snap.task_drafts ?? {},
            taskThinking: snap.task_thinking ?? {},
            heldApprovals: sessionPending,
            latestTrace: lastTrace,
          };
        });
      } catch (err) {
        console.error("Failed to parse workspace snapshot", err);
      }
    });

    es.addEventListener("session", (msg) => {
      if (!isCurrent()) return;
      try {
        const incoming = JSON.parse((msg as MessageEvent).data) as WorkspaceSession;
        set((prev) => {
          const sessions = upsertWorkspaceSession(prev.sessions, incoming);
          return {
            activeSession:
              incoming.session_id === prev.activeSessionId
                ? incoming
                : prev.activeSession,
            sessions,
            mainSessionId: adoptMainSession(sessions, prev.mainSessionId),
          };
        });
      } catch {
        // Ignore malformed event
      }
    });

    es.addEventListener("session_deleted", (msg) => {
      if (!isCurrent()) return;
      try {
        const { session_id } = JSON.parse((msg as MessageEvent).data) as { session_id: string };
        removeSession(session_id);
      } catch {
        // Ignore malformed event
      }
    });

    es.addEventListener("turn", (msg) => {
      if (!isCurrent()) return;
      try {
        const incoming = JSON.parse((msg as MessageEvent).data) as WorkspaceTurn;
        if (incoming.session_id !== get().activeSessionId) return;
        const newlyFailed: ActiveTaskItem[] = [];
        const prevTasksById = get().tasksById;
        for (const t of incoming.tasks ?? []) {
          if (
            (t.status === "failed" || t.status === "rejected") &&
            !NOTIFIED_FAILED_TASK_IDS.has(t.task_id) &&
            prevTasksById[t.task_id]?.status !== t.status
          ) {
            NOTIFIED_FAILED_TASK_IDS.add(t.task_id);
            newlyFailed.push(t);
          }
        }
        set((prev) => {
          if (
            prev.historyBefore !== null &&
            incoming.sequence < prev.historyBefore &&
            !prev.turns.some((item) => item.sequence === incoming.sequence)
          ) {
            return prev;
          }
          const turns = mergeTurnList(prev.turns, incoming);
          const tasksById = collectTasksFromTurns(turns, prev.tasksById);
          const latestTrace = incoming.activation ?? prev.latestTrace;
          return {
            ...focusNewRunningTask(prev, incoming.tasks),
            turns,
            tasksById,
            taskDrafts: retainRunningDrafts(prev.taskDrafts, incoming.tasks),
            taskThinking: retainRunningDrafts(prev.taskThinking, incoming.tasks),
            latestTrace,
            heldApprovals: collectPendingApprovals(turns),
          };
        });
        for (const t of newlyFailed) {
          const rawSummary = (t.final_text || t.one_line_status || "任务未能完成").replace(/\s+/g, " ").trim();
          const summary = rawSummary.length > 110 ? `${rawSummary.slice(0, 110)}…` : rawSummary;
          get().pushToast(`${t.organ_name}：${summary}`, "danger");
        }
      } catch {
        // Ignore malformed event
      }
    });

    es.addEventListener("brain_reply_delta", (msg) => {
      if (!isCurrent()) return;
      try {
        const { payload } = JSON.parse((msg as MessageEvent).data) as NeuralEvent;
        if (payload.session_id !== sessionId || typeof payload.request_id !== "string") return;
        const text = typeof payload.text === "string" ? payload.text : "";
        const thinking = typeof payload.thinking === "string" ? payload.thinking : "";
        const reset = payload.reset === true;
        if (!text && !thinking && !reset) return;
        set((state) => {
          const index = state.turns.findIndex((turn) => turn.requestId === payload.request_id && turn.pending);
          if (index < 0) return state;
          const turns = [...state.turns];
          const prevTurn = turns[index];
          turns[index] = {
            ...prevTurn,
            ...(text || reset
              ? { streamingText: reset ? undefined : ((prevTurn.streamingText ?? "") + text).slice(0, 32000) }
              : {}),
            ...(thinking
              ? { streamingThinking: ((prevTurn.streamingThinking ?? "") + thinking).slice(0, 16000) }
              : {}),
          };
          return { turns };
        });
      } catch (err) {
        console.error("Failed to parse workspace reply delta", err);
      }
    });

    es.addEventListener("organ_stream", (msg) => {
      if (!isCurrent()) return;
      try {
        const { payload } = JSON.parse((msg as MessageEvent).data) as { payload: OrganStreamPayload };
        if (payload.session_id !== sessionId) return;
        set((state) => {
          const task = state.tasksById[payload.task_id];
          if (!task || (task.status !== "running" && task.status !== "held")) return state;
          if (payload.kind === "tool_start" || payload.kind === "tool_end" || payload.kind === "note" || payload.kind === "thinking") {
            const entry = payload.feed_item;
            const feed = [...(task.feed ?? [])];
            const index = feed.findIndex((item) => item.id === entry.id);
            if (index < 0) feed.push(entry);
            else feed[index] = entry;
            const updated = { ...task, feed: feed.slice(-60) };
            return {
              tasksById: { ...state.tasksById, [task.task_id]: updated },
              turns: state.turns.map((turn) => turn.requestId === payload.request_id ? {
                ...turn,
                tasks: turn.tasks?.map((item) => item.task_id === task.task_id ? updated : item),
              } : turn),
            };
          }

          if (payload.kind === "thinking_delta") {
            const step = payload.step_id ?? "";
            const thoughts = state.taskThinking[task.task_id] ?? {};
            const prefix = !payload.reset ? thoughts[step] ?? "" : "";
            const text = (prefix + payload.delta).slice(0, 16000);
            const nextThinking = { ...state.taskThinking, [task.task_id]: { ...thoughts, [step]: text } };
            if (!payload.feed_item) {
              return { taskThinking: nextThinking };
            }
            const entry = payload.feed_item;
            const feed = [...(task.feed ?? [])];
            const index = feed.findIndex((item) => item.id === entry.id);
            if (index < 0) feed.push(entry);
            else feed[index] = { ...feed[index], ...entry };
            const updated = { ...task, feed: feed.slice(-60) };
            return {
              taskThinking: nextThinking,
              tasksById: { ...state.tasksById, [task.task_id]: updated },
              turns: state.turns.map((turn) => turn.requestId === payload.request_id ? {
                ...turn,
                tasks: turn.tasks?.map((item) => item.task_id === task.task_id ? updated : item),
              } : turn),
            };
          }
          if (payload.kind !== "message" && payload.kind !== "text_delta") return state;
          const step = payload.step_id ?? "";
          const drafts = state.taskDrafts[task.task_id] ?? {};
          const prefix = payload.kind === "text_delta" && !payload.reset ? drafts[step] ?? "" : "";
          const text = payload.kind === "message" ? payload.text : (prefix + payload.delta).slice(0, 32000);
          return { taskDrafts: { ...state.taskDrafts, [task.task_id]: { ...drafts, [step]: text } } };
        });
      } catch (err) {
        console.error("Failed to parse specialist stream", err);
      }
    });

    es.addEventListener("graph", (msg) => {
      if (!isCurrent()) return;
      try {
        const graph = JSON.parse((msg as MessageEvent).data) as {
          neurons: Neuron[];
          synapses: Synapse[];
        };
        set({ neurons: graph.neurons, synapses: graph.synapses });
      } catch {
        // Ignore malformed event
      }
    });

    es.addEventListener("neurons", (msg) => {
      if (!isCurrent()) return;
      try {
        const { neurons } = JSON.parse((msg as MessageEvent).data) as {
          neurons: Neuron[];
        };
        const changed = new Map(neurons.map((n) => [n.neuron_id, n]));
        set((prev) => ({
          neurons: prev.neurons.map((n) => changed.get(n.neuron_id) ?? n),
        }));
      } catch {
        // Ignore malformed event
      }
    });

    es.addEventListener("storage", (msg) => {
      if (!isCurrent()) return;
      try {
        const { error } = JSON.parse((msg as MessageEvent).data) as {
          error: string;
        };
        set({ storageError: error, connectionState: "offline" });
      } catch {
        // Ignore malformed event
      }
    });

    es.addEventListener("peer_space", (msg) => {
      if (!isCurrent()) return;
      try {
        const peerSpace = JSON.parse((msg as MessageEvent).data) as PeerSpaceDetail;
        set({ peerSpace });
      } catch {
        // Ignore malformed event
      }
    });

    es.addEventListener("board", (msg) => {
      if (!isCurrent()) return;
      try {
        const event = JSON.parse((msg as MessageEvent).data) as BoardUpdateEvent;
        if (!event.plan_id) return;
        set((prev) => {
          const nextBoards = event.board
            ? { ...prev.boardsByPlanId, [event.plan_id]: event.board }
            : prev.boardsByPlanId;
          let nextPlans = prev.collabPlans;
          if (event.board) {
            const b = event.board;
            const summary: PlanBoardSummary = {
              plan_id: b.plan_id,
              status: b.status,
              user_request: b.user_request,
              session_id: b.session_id,
              request_id: b.request_id,
              step_count: b.steps.length || b.step_specs.length,
              completed_count: b.steps.filter((s) => s.status === "completed").length,
              running_count: b.steps.filter((s) => s.status === "running").length,
              note_count: b.notes.length,
              board_bytes: b.board_bytes,
              updated_at: b.updated_at,
            };
            const existing = prev.collabPlans.findIndex((p) => p.plan_id === b.plan_id);
            nextPlans =
              existing >= 0
                ? prev.collabPlans.map((p, idx) => (idx === existing ? summary : p))
                : [summary, ...prev.collabPlans];
          }
          return {
            boardsByPlanId: nextBoards,
            collabPlans: nextPlans,
            activeBoardPlanId: prev.activeBoardPlanId ?? event.plan_id,
            lastBoardPulseStepId: event.reason === "note_added" ? (event.step_id ?? null) : prev.lastBoardPulseStepId,
          };
        });
      } catch {
        // Ignore malformed event
      }
    });

    es.onerror = () => {
      if (!isCurrent()) return;
      set({ connectionState: "reconnecting" });
    };
  };

  // Both the HTTP response and SSE can report the same deletion, in either order.
  const removeSession = (sessionId: string) => {
    const prev = get();
    const sessions = prev.sessions.filter((s) => s.session_id !== sessionId);
    const wasActive = prev.activeSessionId === sessionId;
    if (!wasActive && sessions.length === prev.sessions.length) return;
    const mainSessionId = adoptMainSession(sessions, prev.mainSessionId);
    const cleared = {
      sessions,
      mainSessionId,
      memoryRevision: prev.memoryRevision + 1,
      latestDesktop: null,
      memoryContext: null,
    };
    if (!wasActive) {
      set(cleared);
      return;
    }
    const activeSession = sessions.find((s) => s.session_id === mainSessionId) ?? null;
    const activeSessionId = activeSession?.session_id ?? null;
    syncRouteUrl(activeSessionId, prev.activePage, prev.selectedNeuronId);
    set({
      ...resetTaskFocus(prev),
      ...cleared,
      activeSession,
      activeSessionId,
      latestTrace: null,
      turns: [],
      historyBefore: null,
      heldApprovals: [],
    });
    connectWorkspaceStream(activeSessionId);
  };

  return {
    connectionState: "connecting",
    sessionReady: false,
    storageError: null,
    llmProvider: "连接中...",
    environment: null,
    nightlySleep: null,
    peerSpace: null,
    precompiler: null,
    semanticRetrievalEnabled: false,
    trustTiers: [],
    brainMode: "associative_v3",
    framePolicy: null,
    unifiedGraphStats: null,
    latestMemoryFunnel: {},
    focusDndMode: false,
    approvalMode: "on-request",
    deferredYellow: [],
    isSleeping: false,
    latestSleepReport: null,
    errorBanner: null,

    proactiveRevision: 0,
    memoryRevision: 0,
    neurons: [],
    synapses: [],
    registeredOrgans: [],
    organRegistryRevision: 0,
    tasksById: {},
    taskDrafts: {},
    taskThinking: {},
    heldApprovals: [],
    recentEvents: [],
    plasticityFeed: [],

    latestTrace: null,
    latestDesktop: null,
    memoryContext: null,

    turns: [],
    sessions: [],
    activeSession: null,
    activeSessionId: initialRoute.sessionId,
    defaultWorkspace: "",
    mainSessionId: readMainSessionId(),
    historyBefore: null,
    loadingHistory: false,
    creatingSession: false,

    activePage: initialRoute.page,
    settingsTab: initialRoute.settingsTab,
    selectedNeuronId: initialRoute.node,
    leftSidebarOpen: getInitialLeftSidebarOpen(),
    rightInspectorOpen: getInitialRightInspectorOpen(),
    rightPanelTab: "activity",
    focusedTaskId: null,
    focusedArtifactIndex: null,
    selectedTraceTarget: null,
    collabPlans: [],
    boardsByPlanId: {},
    activeBoardPlanId: null,
    boardModalOpen: false,
    lastBoardPulseStepId: null,
    loadingBoard: false,
    dismissedTaskIds: readDismissedTasks(),
    seenRunningTaskIds: new Set(),
    commandPaletteOpen: false,
    theme: initialTheme,
    proactiveSummary: { mode: "observe_only", noticeCount: 0, pendingApprovalCount: 0 },
    toasts: [],

    connectSSE: () => {
      let disposed = false;
      let es: AppEventStream | null = null;
      let retryTimer: number | null = null;

      // 1. Connect durable workspace session stream
      connectWorkspaceStream(get().activeSessionId);

      // 2. Connect the global nerve bus for runtime status, graph and legacy dashboard events.
      const applyStatusSnapshot = (snap: FullStateSnapshot) => {
        const tasksMap: Record<string, ActiveTaskItem> = {};
        for (const t of snap.status.recent_tasks ?? []) tasksMap[t.task_id] = t;
        for (const t of snap.status.active_tasks ?? []) tasksMap[t.task_id] = t;

        for (const ev of snap.recent_events ?? []) {
          SEEN_EVENT_IDS.add(ev.event_id);
        }

        set((prev) => ({
          connectionState: prev.storageError ? "offline" : "connected",
          neurons: prev.neurons.length ? prev.neurons : snap.neurons ?? [],
          synapses: prev.synapses.length ? prev.synapses : snap.synapses ?? [],
          llmProvider: snap.status.llm_provider,
          environment: snap.status.environment ?? prev.environment,
          nightlySleep: snap.status.nightly_sleep ?? prev.nightlySleep,
          peerSpace: snap.status.peer_space ?? prev.peerSpace,
          precompiler: snap.status.precompiler ?? prev.precompiler,
          semanticRetrievalEnabled: snap.status.semantic_retrieval_enabled ?? prev.semanticRetrievalEnabled,
          trustTiers: snap.status.trust_tiers ?? prev.trustTiers,
          brainMode: snap.status.brain_mode ?? prev.brainMode,
          framePolicy: snap.status.frame_policy ?? prev.framePolicy,
          unifiedGraphStats: snap.status.unified_graph ?? prev.unifiedGraphStats,
          latestMemoryFunnel: snap.status.latest_memory_funnel ?? prev.latestMemoryFunnel,
          focusDndMode: snap.status.focus_dnd_mode,
          approvalMode: snap.status.approval_mode ?? prev.approvalMode,
          deferredYellow: snap.status.deferred_yellow ?? [],
          registeredOrgans: snap.status.registered_organs ?? [],
          tasksById: { ...tasksMap, ...prev.tasksById },
          recentEvents: (snap.recent_events ?? []).slice(-120),
        }));
      };

      const handleLiveEvent = (ev: NeuralEvent) => {
        if (ev.kind === "brain_reply_delta" || ev.kind === "organ_stream") return;
        if (SEEN_EVENT_IDS.has(ev.event_id)) return;
        SEEN_EVENT_IDS.add(ev.event_id);

        set((state) => {
          const recentEvents = [...state.recentEvents, ev].slice(-120);
          const evSession =
            typeof ev.payload.session_id === "string"
              ? ev.payload.session_id
              : null;
          const matchesSession =
            !evSession || evSession === state.activeSessionId;

          if (ev.kind === "desktop_assembled" && matchesSession) {
            const desktop = ev.payload as unknown as DesktopSnapshot;
            const nextTurns = [...state.turns];
            for (let i = nextTurns.length - 1; i >= 0; i--) {
              if (!nextTurns[i].desktop) {
                nextTurns[i] = { ...nextTurns[i], desktop };
                break;
              }
            }
            return {
              recentEvents,
              latestDesktop: desktop,
              memoryContext: desktop.memory_context ?? state.memoryContext,
              turns: nextTurns,
            };
          }

          if (ev.kind === "synapse_updated") {
            if (ev.payload.reason === "dynamic_organs_changed") {
              return { recentEvents, organRegistryRevision: state.organRegistryRevision + 1 };
            }
            let neurons = state.neurons;
            let synapses = state.synapses;
            const newNeuron = ev.payload.new_neuron as Neuron | undefined;
            const forgottenNeuron = ev.payload.forgotten_neuron as
              | Neuron
              | undefined;
            if (newNeuron) neurons = upsertNeuronList(neurons, newNeuron);
            const newSyns = (ev.payload.new_synapses ?? []) as Synapse[];
            const updatedSyns = (ev.payload.updated_synapses ?? []) as Synapse[];
            const expiredSyns = (ev.payload.expired_synapses ?? []) as Synapse[];
            synapses = upsertSynapseList(synapses, [
              ...newSyns,
              ...updatedSyns,
              ...expiredSyns,
            ]);

            const notice: PlasticityNotice = {
              id: ev.event_id,
              reason: String(ev.payload.reason ?? "updated"),
              newNeuron,
              forgottenNeuron,
              newSynapses: newSyns,
              updatedSynapses: updatedSyns,
              expiredSynapses: expiredSyns,
              createdAt: ev.created_at,
            };
            const plasticityFeed = [...state.plasticityFeed, notice].slice(-30);
            const nextTurns = [...state.turns];
            if (nextTurns.length > 0 && matchesSession) {
              const last = nextTurns[nextTurns.length - 1];
              nextTurns[nextTurns.length - 1] = {
                ...last,
                plasticity: [...(last.plasticity ?? []), notice],
              };
            }
            return { recentEvents, neurons, synapses, plasticityFeed, turns: nextTurns };
          }

          if (ev.kind === "sleep_report") {
            const report = ev.payload as unknown as SleepReport;
            void get().refreshState();
            return { recentEvents, latestSleepReport: report };
          }

          return { recentEvents };
        });
      };

      const connectGlobal = () => {
        if (disposed) return;
        es = openEventStream("/api/events");

        es.addEventListener("snapshot", (msg) => {
          try {
            const snap = JSON.parse((msg as MessageEvent).data) as FullStateSnapshot;
            applyStatusSnapshot(snap);
          } catch (err) {
            console.error("Failed to parse global SSE snapshot", err);
          }
        });

        es.onmessage = (msg: MessageEvent<string>) => {
          try {
            const ev = JSON.parse(msg.data) as NeuralEvent;
            handleLiveEvent(ev);
          } catch (err) {
            console.error("Failed to parse global SSE event", err);
          }
        };

        es.onerror = () => {
          es?.close();
          if (disposed) return;
          retryTimer = window.setTimeout(connectGlobal, 2500);
        };
      };

      connectGlobal();

      return () => {
        disposed = true;
        if (retryTimer !== null) window.clearTimeout(retryTimer);
        if (workspaceRetryTimer !== null) window.clearTimeout(workspaceRetryTimer);
        es?.close();
        workspaceEventSource?.close();
        workspaceEventSource = null;
        historyAbortController?.abort();
        historyAbortController = null;
      };
    },

    refreshState: async () => {
      try {
        const sid = get().activeSessionId;
        const url = sid ? `/api/state?session_id=${encodeURIComponent(sid)}` : "/api/state";
        const snap = await fetchJson<FullStateSnapshot>(url);
        const tasksMap: Record<string, ActiveTaskItem> = {};
        for (const t of snap.status.recent_tasks ?? []) tasksMap[t.task_id] = t;
        for (const t of snap.status.active_tasks ?? []) tasksMap[t.task_id] = t;

        set((prev) => ({
          neurons: snap.neurons ?? prev.neurons,
          synapses: snap.synapses ?? prev.synapses,
          llmProvider: snap.status.llm_provider,
          environment: snap.status.environment ?? prev.environment,
          nightlySleep: snap.status.nightly_sleep ?? prev.nightlySleep,
          peerSpace: snap.status.peer_space ?? prev.peerSpace,
          precompiler: snap.status.precompiler ?? prev.precompiler,
          semanticRetrievalEnabled: snap.status.semantic_retrieval_enabled ?? prev.semanticRetrievalEnabled,
          trustTiers: snap.status.trust_tiers ?? prev.trustTiers,
          brainMode: snap.status.brain_mode ?? prev.brainMode,
          framePolicy: snap.status.frame_policy ?? prev.framePolicy,
          unifiedGraphStats: snap.status.unified_graph ?? prev.unifiedGraphStats,
          latestMemoryFunnel: snap.status.latest_memory_funnel ?? prev.latestMemoryFunnel,
          focusDndMode: snap.status.focus_dnd_mode,
          approvalMode: snap.status.approval_mode ?? prev.approvalMode,
          deferredYellow: snap.status.deferred_yellow ?? [],
          registeredOrgans: snap.status.registered_organs ?? [],
          tasksById: { ...tasksMap, ...prev.tasksById },
        }));
      } catch {
        // Gracefully handled by SSE reconnect state
      }
    },

    startNewSession: async () => {
      if (get().creatingSession) return;
      set({ creatingSession: true, errorBanner: null });
      const id = crypto.randomUUID();
      try {
        const { session } = await fetchJson<{ session: WorkspaceSession }>(
          "/api/sessions",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ session_id: id }),
          }
        );
        syncRouteUrl(id, "chat", null);
        const closeMobileDrawer =
          typeof window !== "undefined" && window.innerWidth < 1024;
        set((prev) => ({
          ...resetTaskFocus(prev),
          sessions: upsertWorkspaceSession(prev.sessions, session),
          mainSessionId: adoptMainSession(upsertWorkspaceSession(prev.sessions, session), prev.mainSessionId),
          leftSidebarOpen: closeMobileDrawer ? false : prev.leftSidebarOpen,
          activeSession: session,
          activeSessionId: id,
          turns: [],
          historyBefore: null,
          heldApprovals: [],
          latestTrace: null,
          latestDesktop: null,
          memoryContext: null,
          activePage: "chat",
        }));
        connectWorkspaceStream(id);
      } catch (err) {
        set({ errorBanner: describeError(err, "新建对话失败") });
      } finally {
        set({ creatingSession: false });
      }
    },

    selectSession: (sessionId: string) => {
      const prevId = get().activeSessionId;
      syncRouteUrl(sessionId, "chat", null);
      const closeMobileDrawer =
        typeof window !== "undefined" && window.innerWidth < 1024;
      set((prev) => ({
        ...(prevId !== sessionId ? {
          ...resetTaskFocus(prev),
          activeSession: null,
          turns: [],
          historyBefore: null,
          heldApprovals: [],
          latestTrace: null,
          latestDesktop: null,
          memoryContext: null,
        } : {}),
        activeSessionId: sessionId,
        activePage: "chat",
        errorBanner: null,
        leftSidebarOpen: closeMobileDrawer ? false : prev.leftSidebarOpen,
      }));
      if (prevId !== sessionId) {
        connectWorkspaceStream(sessionId);
      }
    },

    setMainSession: (sessionId: string) => {
      if (!get().sessions.some((session) => session.session_id === sessionId)) return;
      persistMainSessionId(sessionId);
      set({ mainSessionId: sessionId });
      get().pushToast("已设为主对话", "ok");
    },

    loadOlderHistory: async () => {
      const { activeSessionId, historyBefore, loadingHistory } = get();
      if (!activeSessionId || historyBefore === null || loadingHistory) return;
      historyAbortController?.abort();
      const controller = new AbortController();
      historyAbortController = controller;
      set({ loadingHistory: true, errorBanner: null });
      try {
        const page = await fetchJson<WorkspacePage>(
          `/api/sessions/${encodeURIComponent(activeSessionId)}?before=${historyBefore}`,
          { signal: controller.signal }
        );
        if (controller.signal.aborted || get().activeSessionId !== activeSessionId) {
          return;
        }
        set((prev) => {
          const seen = new Set(prev.turns.map((t) => t.sequence));
          const older = page.turns
            .filter((t) => !seen.has(t.sequence))
            .map((t) => projectWorkspaceTurn(t));
          const turns = [...older, ...prev.turns].sort(
            (a, b) => (a.sequence ?? 0) - (b.sequence ?? 0)
          );
          return {
            turns,
            historyBefore: page.before,
            tasksById: collectTasksFromTurns(turns, prev.tasksById),
          };
        });
      } catch (err) {
        if (!controller.signal.aborted) {
          set({ errorBanner: describeError(err, "加载更早消息失败") });
        }
      } finally {
        if (historyAbortController === controller) {
          historyAbortController = null;
          set({ loadingHistory: false });
        }
      }
    },

    sendMessage: async (rawText: string, attachments?: TurnAttachment[]) => {
      const text = rawText.trim();
      if (!text) return;

      const requestId = crypto.randomUUID();
      let sessionId = get().activeSessionId;
      const needsCreate = !sessionId;
      if (!sessionId) {
        sessionId = crypto.randomUUID();
      }

      set((state) => ({
        turns: [
          ...state.turns,
          {
            id: requestId,
            sessionId: sessionId!,
            requestId,
            userText: text,
            userCreatedAt: new Date().toISOString(),
            pending: true,
            attachments: attachments?.length ? attachments : undefined,
          },
        ],
        activePage: "chat",
        errorBanner: null,
      }));

      try {
        if (needsCreate) {
          const { session } = await fetchJson<{ session: WorkspaceSession }>(
            "/api/sessions",
            {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ session_id: sessionId }),
            }
          );
          syncRouteUrl(sessionId, "chat", null);
          set((prev) => ({
            sessions: upsertWorkspaceSession(prev.sessions, session),
            mainSessionId: adoptMainSession(upsertWorkspaceSession(prev.sessions, session), prev.mainSessionId),
            activeSession: session,
            activeSessionId: sessionId,
          }));
          connectWorkspaceStream(sessionId);
        }

        const { turn } = await fetchJson<{ turn: WorkspaceTurn }>("/api/chat", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            session_id: sessionId,
            request_id: requestId,
            text,
            ...(attachments?.length ? { attachments } : {}),
          }),
        });

        set((prev) => {
          if (prev.activeSessionId !== sessionId || prev.turns.some((item) => item.requestId === requestId && item.sequence !== undefined)) {
            return prev;
          }
          return { turns: mergeTurnList(prev.turns, turn) };
        });
      } catch (err) {
        set((state) => ({
          errorBanner: describeError(err, "发送消息失败"),
          turns: state.turns.map((t) =>
            t.requestId === requestId ? { ...t, pending: false } : t
          ),
        }));
      }
    },

    resolveApproval: async (
      taskId: string,
      approved: boolean,
      options?: { feedback?: string; grantScope?: "once" | "session_rule" }
    ) => {
      const sessionId = get().activeSessionId;
      try {
        await fetchJson<{ ok: boolean }>("/api/approve", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            ...(sessionId ? { session_id: sessionId } : {}),
            task_id: taskId,
            approved,
            ...(options?.feedback?.trim() ? { feedback: options.feedback.trim() } : {}),
            ...(options?.grantScope ? { grant_scope: options.grantScope } : {}),
          }),
        });
        get().pushToast(approved ? "已批准并继续执行" : "已拒绝该操作", approved ? "ok" : "neutral");
      } catch (err) {
        set({
          errorBanner: describeError(err, "提交审批决定失败"),
        });
      }
    },

    cancelTask: async (taskId: string) => {
      try {
        await fetchJson<{ ok: boolean }>(`/api/tasks/${encodeURIComponent(taskId)}/cancel`, {
          method: "POST",
        });
      } catch (err) {
        set({ errorBanner: describeError(err, "停止任务失败") });
      }
    },

    rollbackTask: async (taskId: string, force = false) => {
      try {
        const res = await fetchApi(`/api/tasks/${encodeURIComponent(taskId)}/rollback`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ force }),
        });
        const data = (await res.json().catch(() => ({}))) as {
          ok?: boolean;
          error?: string;
          conflicts?: string[];
          restored?: string[];
          deleted?: string[];
          rollback?: ActiveTaskItem["rollback"];
        };
        if (!res.ok) {
          if (res.status === 409 && Array.isArray(data.conflicts)) {
            return { ok: false, conflicts: data.conflicts, error: data.error };
          }
          const message = data.error || "回滚失败";
          get().pushToast(message, "danger");
          return { ok: false, error: message };
        }
        if (data.rollback) {
          set((state) => {
            const current = state.tasksById[taskId];
            const tasksById = current
              ? { ...state.tasksById, [taskId]: { ...current, rollback: data.rollback } }
              : state.tasksById;
            const turns = state.turns.map((turn) =>
              turn.tasks?.some((t) => t.task_id === taskId)
                ? {
                    ...turn,
                    tasks: turn.tasks.map((t) =>
                      t.task_id === taskId ? { ...t, rollback: data.rollback } : t
                    ),
                  }
                : turn
            );
            return { tasksById, turns };
          });
        }
        const total = (data.restored?.length ?? 0) + (data.deleted?.length ?? 0);
        get().pushToast(total > 0 ? `已回滚 ${total} 个文件的改动` : "该任务已回滚", "ok");
        return { ok: true };
      } catch (err) {
        const message = describeError(err, "回滚任务改动失败");
        get().pushToast(message, "danger");
        return { ok: false, error: message };
      }
    },

    cancelTurn: async (requestId: string) => {
      try {
        await fetchJson<{ ok: boolean }>(`/api/turns/${encodeURIComponent(requestId)}/cancel`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session_id: get().activeSessionId }),
        });
      } catch (err) {
        set({ errorBanner: describeError(err, "停止生成失败") });
      }
    },

    uploadAttachment: async (file: File) => {
      let sessionId = get().activeSessionId;
      if (!sessionId) {
        await get().startNewSession();
        sessionId = get().activeSessionId;
      }
      if (!sessionId) return null;
      try {
        const contentBase64 = await new Promise<string>((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result || ""));
          reader.onerror = () => reject(new Error("读取文件失败"));
          reader.readAsDataURL(file);
        });
        const { attachment } = await fetchJson<{ attachment: TurnAttachment }>(
          `/api/sessions/${encodeURIComponent(sessionId)}/attachments`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              name: file.name,
              mime: file.type || "application/octet-stream",
              content_base64: contentBase64,
            }),
          }
        );
        return attachment;
      } catch (err) {
        set({ errorBanner: describeError(err, "上传附件失败") });
        return null;
      }
    },

    searchWorkspaceFiles: async (query: string) => {
      try {
        const sid = get().activeSessionId;
        const suffix = sid ? `&session_id=${encodeURIComponent(sid)}` : "";
        const { files } = await fetchJson<{ files: WorkspaceFileItem[] }>(
          `/api/workspace/files?q=${encodeURIComponent(query)}&limit=25${suffix}`
        );
        return files ?? [];
      } catch {
        return [];
      }
    },

    setSessionWorkspace: async (sessionId: string, workspaceRoot: string) => {
      try {
        const { session } = await fetchJson<{ session: WorkspaceSession }>(
          `/api/sessions/${encodeURIComponent(sessionId)}`,
          {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ workspace_root: workspaceRoot.trim() }),
          }
        );
        set((prev) => ({
          sessions: upsertWorkspaceSession(prev.sessions, session),
          activeSession: prev.activeSessionId === sessionId ? session : prev.activeSession,
        }));
        return null;
      } catch (err) {
        return describeError(err, "切换工作区目录失败");
      }
    },

    renameSession: async (sessionId: string, title: string) => {
      const cleaned = title.trim();
      if (!cleaned) return;
      try {
        const { session } = await fetchJson<{ session: WorkspaceSession }>(
          `/api/sessions/${encodeURIComponent(sessionId)}`,
          {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ title: cleaned }),
          }
        );
        set((prev) => ({
          sessions: upsertWorkspaceSession(prev.sessions, session),
          activeSession: prev.activeSessionId === sessionId ? session : prev.activeSession,
        }));
      } catch (err) {
        set({ errorBanner: describeError(err, "重命名对话失败") });
      }
    },

    togglePinSession: async (sessionId: string, pinned: boolean) => {
      try {
        const { session } = await fetchJson<{ session: WorkspaceSession }>(
          `/api/sessions/${encodeURIComponent(sessionId)}`,
          {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ pinned }),
          }
        );
        set((prev) => ({
          sessions: upsertWorkspaceSession(prev.sessions, session),
          activeSession: prev.activeSessionId === sessionId ? session : prev.activeSession,
        }));
      } catch (err) {
        set({ errorBanner: describeError(err, "更新置顶状态失败") });
      }
    },

    deleteSession: async (sessionId: string) => {
      try {
        await fetchJson<{ ok: boolean }>(`/api/sessions/${encodeURIComponent(sessionId)}`, {
          method: "DELETE",
        });
        removeSession(sessionId);
        get().pushToast("已删除对话", "neutral");
      } catch (err) {
        set({ errorBanner: describeError(err, "删除对话失败") });
      }
    },

    searchSessions: async (query: string) => {
      if (!query.trim()) return [];
      try {
        const { results } = await fetchJson<{ results: SessionSearchResult[] }>(
          `/api/sessions/search?q=${encodeURIComponent(query.trim())}&limit=20`
        );
        return results ?? [];
      } catch {
        return [];
      }
    },

    fetchMemoryContext: async (sessionId?: string | null) => {
      const { activeSessionId, memoryRevision } = get();
      const target = sessionId ?? activeSessionId ?? "default";
      try {
        const { memory_context } = await fetchJson<{ memory_context: MemoryContextBundle | null }>(
          `/api/memory/context?session_id=${encodeURIComponent(target)}`
        );
        const current = get();
        if (memoryRevision === current.memoryRevision && target === (current.activeSessionId ?? "default")) {
          set({ memoryContext: memory_context });
        }
      } catch {
        // Ignore transient lookup errors
      }
    },

    updateWorkingState: async (topicId, patch) => {
      try {
        const { working_state } = await fetchJson<{ working_state: WorkingStateCard }>(
          `/api/memory/topics/${encodeURIComponent(topicId)}/state`,
          {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(patch),
          }
        );
        set((prev) => ({
          memoryContext: prev.memoryContext
            ? { ...prev.memoryContext, working_state }
            : prev.memoryContext,
        }));
      } catch (err) {
        set({ errorBanner: describeError(err, "更新任务记忆卡失败") });
      }
    },

    excludeMemoryEpisode: async (topicId, episodeId) => {
      try {
        const { working_state } = await fetchJson<{ working_state: WorkingStateCard }>(
          `/api/memory/episodes/${encodeURIComponent(episodeId)}/exclude`,
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ topic_id: topicId }),
          }
        );
        set((prev) => ({
          memoryContext: prev.memoryContext
            ? {
                ...prev.memoryContext,
                working_state,
                recent_episodes: prev.memoryContext.recent_episodes.filter(
                  (ep) => ep.episode_id !== episodeId
                ),
              }
            : prev.memoryContext,
        }));
      } catch (err) {
        set({ errorBanner: describeError(err, "屏蔽背景记录失败") });
      }
    },

    fetchMemoryEpisode: async (episodeId) => {
      try {
        const { episode } = await fetchJson<{ episode: MemoryEpisodeDetail }>(
          `/api/memory/episodes/${encodeURIComponent(episodeId)}`
        );
        return episode;
      } catch (err) {
        set({ errorBanner: describeError(err, "读取原始记录失败") });
        return null;
      }
    },

    toggleDnd: async () => {
      const nextEnabled = !get().focusDndMode;
      set({ focusDndMode: nextEnabled });
      try {
        const data = await fetchJson<{ focus_dnd_mode: boolean }>("/api/dnd", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: nextEnabled }),
        });
        set({
          focusDndMode: Boolean(data.focus_dnd_mode),
          deferredYellow: nextEnabled ? get().deferredYellow : [],
        });
        get().pushToast(data.focus_dnd_mode ? "已开启免打扰模式" : "已关闭免打扰模式", "neutral");
      } catch (err) {
        set({
          focusDndMode: !nextEnabled,
          errorBanner: describeError(err, "切换免打扰失败"),
        });
      }
    },

    setApprovalMode: async (mode: ApprovalMode) => {
      const previous = get().approvalMode;
      set({ approvalMode: mode });
      try {
        const data = await fetchJson<{ ok: boolean; mode: ApprovalMode }>("/api/approval-mode", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ mode }),
        });
        set({ approvalMode: data.mode });
        const modeLabels: Record<ApprovalMode, string> = {
          untrusted: "严格审批",
          "on-request": "按风险审批",
          "workspace-auto": "开发免打扰",
          never: "跳过审批",
        };
        get().pushToast(`审批粒度已切换为「${modeLabels[data.mode] ?? data.mode}」`, data.mode === "never" ? "warn" : "ok");
      } catch (err) {
        set({
          approvalMode: previous,
          errorBanner: describeError(err, "切换审批粒度失败"),
        });
      }
    },

    runSleepCycle: async () => {
      if (get().isSleeping) return null;
      set({ isSleeping: true, errorBanner: null });
      get().pushToast("正在整理长期记忆…", "neutral");
      try {
        const data = await fetchJson<{ report: SleepReport }>("/api/sleep", {
          method: "POST",
        });
        await get().refreshState();
        set({ isSleeping: false, latestSleepReport: data.report });
        get().pushToast("记忆整理已完成", "ok");
        return data.report;
      } catch (err) {
        set({
          isSleeping: false,
          errorBanner: describeError(err, "夜间睡眠整理失败"),
        });
        return null;
      }
    },

    triggerPatrol: async (anomaly = false) => {
      try {
        await fetchJson<{ ok: boolean }>("/api/patrol", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ anomaly }),
        });
        set((prev) => ({ proactiveRevision: prev.proactiveRevision + 1 }));
        return true;
      } catch (err) {
        set({ errorBanner: describeError(err, "触发巡检失败") });
        return false;
      }
    },

    dismissSleepReport: () => set({ latestSleepReport: null }),
    clearError: () => set({ errorBanner: null }),

    setActivePage: (page) => {
      const prevPage = get().activePage;
      syncRouteUrl(
        get().activeSessionId,
        page,
        page === "neurons" ? get().selectedNeuronId : null,
        page === "settings" ? get().settingsTab : undefined,
        page !== prevPage
      );
      const closeMobileDrawer =
        typeof window !== "undefined" && window.innerWidth < 1024;
      set((state) => ({
        activePage: page,
        leftSidebarOpen: closeMobileDrawer ? false : state.leftSidebarOpen,
      }));
    },

    setSettingsTab: (tab) => {
      if (get().activePage === "settings") {
        syncRouteUrl(get().activeSessionId, "settings", null, tab);
      }
      set({ settingsTab: tab });
    },

    openSettingsTab: (tab) => {
      const prevPage = get().activePage;
      syncRouteUrl(get().activeSessionId, "settings", null, tab, prevPage !== "settings");
      const closeMobileDrawer =
        typeof window !== "undefined" && window.innerWidth < 1024;
      set((state) => ({
        activePage: "settings",
        settingsTab: tab,
        leftSidebarOpen: closeMobileDrawer ? false : state.leftSidebarOpen,
      }));
    },

    selectNeuron: (neuronId, jumpToAtlas = false) =>
      set((state) => {
        const nextPage = jumpToAtlas ? "neurons" : state.activePage;
        syncRouteUrl(
          state.activeSessionId,
          nextPage,
          nextPage === "neurons" ? neuronId : null,
          undefined,
          jumpToAtlas && state.activePage !== "neurons"
        );
        return { selectedNeuronId: neuronId, activePage: nextPage };
      }),

    setLeftSidebarOpen: (open) =>
      set((state) => ({
        leftSidebarOpen:
          typeof open === "function" ? open(state.leftSidebarOpen) : open,
      })),

    setRightInspectorOpen: (open) =>
      set((state) => {
        const next =
          typeof open === "function" ? open(state.rightInspectorOpen) : open;
        const task = state.focusedTaskId ? state.tasksById[state.focusedTaskId] : undefined;
        const dismissed = !next && task && (task.status === "running" || task.status === "held");
        const dismissedTaskIds = dismissed ? new Set([...state.dismissedTaskIds, task.task_id].slice(-128)) : state.dismissedTaskIds;
        if (typeof window !== "undefined") {
          window.localStorage.setItem("ha-right-inspector", next ? "1" : "0");
          if (dismissed) window.sessionStorage.setItem("ha-dismissed-specialist-tasks", JSON.stringify([...dismissedTaskIds]));
        }
        return { rightInspectorOpen: next, dismissedTaskIds };
      }),

    setRightPanelTab: (tab) => set({ rightPanelTab: tab }),

    openSpecialistTask: (taskId, artifactIndex) => set({
      focusedTaskId: taskId,
      focusedArtifactIndex: artifactIndex ?? null,
      rightPanelTab: "specialist",
      rightInspectorOpen: true,
    }),

    openTrace: (target) => set({
      selectedTraceTarget: target,
      rightPanelTab: "trace",
      rightInspectorOpen: true,
    }),

    clearFocusedArtifact: () => set({ focusedArtifactIndex: null }),

    fetchCollabPlans: async (sessionId) => {
      try {
        const target = sessionId === undefined ? get().activeSessionId : sessionId;
        const qs = target ? `?session_id=${encodeURIComponent(target)}&limit=20` : "?limit=20";
        const data = await fetchJson<{ plans: PlanBoardSummary[] }>(`/api/collab/plans${qs}`);
        let plans = data.plans ?? [];
        if (plans.length === 0 && target) {
          const globalData = await fetchJson<{ plans: PlanBoardSummary[] }>("/api/collab/plans?limit=20");
          plans = globalData.plans ?? [];
        }
        set((prev) => {
          const validCurrent = prev.activeBoardPlanId && plans.some((p) => p.plan_id === prev.activeBoardPlanId)
            ? prev.activeBoardPlanId
            : plans[0]?.plan_id ?? prev.activeBoardPlanId;
          return { collabPlans: plans, activeBoardPlanId: validCurrent };
        });
        const chosen = get().activeBoardPlanId;
        if (chosen) {
          await get().fetchBoardSnapshot(chosen);
        }
      } catch {
        // Ignore background fetch failure
      }
    },

    fetchBoardSnapshot: async (planId) => {
      if (!planId) return null;
      set({ loadingBoard: true });
      try {
        const data = await fetchJson<{ board: PlanBoardSnapshot }>(`/api/collab/plans/${encodeURIComponent(planId)}`);
        if (data.board) {
          set((prev) => ({
            boardsByPlanId: { ...prev.boardsByPlanId, [planId]: data.board },
            loadingBoard: false,
          }));
          return data.board;
        }
        set({ loadingBoard: false });
        return null;
      } catch {
        set({ loadingBoard: false });
        return null;
      }
    },

    selectBoardPlan: (planId) => {
      set({ activeBoardPlanId: planId });
      void get().fetchBoardSnapshot(planId);
    },

    openBoard: (planId, openModal = false) => {
      set((prev) => ({
        activeBoardPlanId: planId ?? prev.activeBoardPlanId,
        rightPanelTab: "board",
        rightInspectorOpen: true,
        boardModalOpen: openModal ? true : prev.boardModalOpen,
      }));
      if (planId) {
        void get().fetchBoardSnapshot(planId);
      } else {
        void get().fetchCollabPlans();
      }
    },

    setBoardModalOpen: (open) => set({ boardModalOpen: open }),

    setCommandPaletteOpen: (open) => set({ commandPaletteOpen: open }),

    toggleTheme: () => {
      const theme: ThemeMode = get().theme === "dark" ? "light" : "dark";
      const apply = () => {
        applyThemeClass(theme);
        set({ theme });
      };
      const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (document.startViewTransition && !reducedMotion) document.startViewTransition(apply);
      else apply();
    },

    setProactiveSummary: (summary) =>
      set((state) => {
        const prev = state.proactiveSummary;
        if (
          prev.mode === summary.mode &&
          prev.noticeCount === summary.noticeCount &&
          prev.pendingApprovalCount === summary.pendingApprovalCount
        ) {
          return state;
        }
        return { proactiveSummary: summary };
      }),

    pushToast: (message, tone = "neutral") => {
      const id = `toast_${Date.now()}_${++toastSeq}`;
      set((state) => ({
        toasts: [...state.toasts.slice(-3), { id, message, tone }],
      }));
      if (typeof window !== "undefined") {
        const duration = tone === "danger" ? 6000 : tone === "warn" ? 4200 : 2600;
        const timer = window.setTimeout(() => {
          toastTimers.delete(id);
          set((state) => ({
            toasts: state.toasts.filter((t) => t.id !== id),
          }));
        }, duration);
        toastTimers.set(id, timer);
      }
    },

    dismissToast: (id) => {
      const timer = toastTimers.get(id);
      if (timer !== undefined) {
        window.clearTimeout(timer);
        toastTimers.delete(id);
      }
      set((state) => ({
        toasts: state.toasts.filter((t) => t.id !== id),
      }));
    },
  };
});
