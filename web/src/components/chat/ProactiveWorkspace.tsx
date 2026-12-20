import { useEffect, useRef, useState, type FormEvent } from "react";
import { motion } from "motion/react";
import { Bell, ChevronDown, ChevronUp, Copy, Plus, Radar, RefreshCw } from "lucide-react";
import { ApprovalGateCard } from "@/components/chat/TurnItem";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchApi, focusApprovalCard } from "@/lib/desktop";
import { cn } from "@/lib/utils";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import type { HeldApproval } from "@/types/neural";

const modes = {
  off: ["关闭", "暂停采集和主动提醒。"],
  observe_only: ["仅观察", "记录环境变化，不主动打扰。"],
  active: ["主动思考", "查证重要信号，择机提醒，操作由你批准。"],
} as const;

const feedbackLabels = {
  helpful: "有用",
  handled: "已知晓",
  dismissed: "不是问题",
  mute_source: "屏蔽此类",
} as const;

const stages: Record<string, string> = {
  observed: "已观察",
  filtered_system1: "已过滤",
  appraising: "研判中",
  appraised_l0: "静默归档",
  investigated_l1: "核查中",
  notified_l2: "提醒",
  proposed_l3: "紧急提醒",
  notice_suppressed: "提醒已收起",
};

function sourceLabel(kind: string, source: string) {
  if (kind !== "reflection") return source;
  const categories: Record<string, string> = {
    open_goal: "未完成的目标", decision_conflict: "决策冲突",
    recurring_problem: "反复出现的问题", skill_opportunity: "可复用的流程",
  };
  const category = source.split(":")[0];
  return Object.hasOwn(categories, category) ? categories[category] : source;
}

const dropReasons: Record<string, string> = {
  muted: "信号源已屏蔽",
  duplicate: "近期已有相同观察",
  cooldown: "同类提醒仍在冷却期",
  budget_exhausted: "研判额度已用完",
  below_threshold: "未达到提醒门槛",
};

const approvalStates: Record<string, string> = {
  pending: "等待批准",
  approved: "已批准，处理中",
  rejected: "已拒绝",
  completed: "已完成",
  failed: "执行未完成",
  interrupted: "已停止",
  cancelled: "已取消",
};

type Mode = keyof typeof modes;
type Feedback = keyof typeof feedbackLabels;

interface Notice {
  observation_id: string;
  title: string;
  source_id: string;
  notice: string;
  created_at: string;
  stage: string;
  feedback: Feedback | null;
  approval_state: string | null;
  action_result: string;
}

interface Observation {
  source_kind: string;
  observation_id: string;
  title: string;
  summary: string;
  source_id: string;
  stage: string;
  created_at: string;
  drop_reason: string;
  salience_score: number;
  threshold: number;
  evidence: string;
  rationale: string;
  investigated: boolean;
}

interface Intention {
  intention_id: string;
  title: string;
  trigger_cues: string[];
  condition_summary: string;
  session_id: string | null;
  expires_at: string | null;
  status: string;
}

interface Threshold {
  source_kind: string;
  source_id: string;
  threshold: number;
  cooldown_sec: number;
  muted: boolean;
}

type ProactiveApproval = HeldApproval & {
  proactive_observation_id: string;
  session_id?: string;
  patch_index?: number;
};

interface SensorSource {
  kind: string;
  git_watched?: boolean;
  logs?: string[];
  test_reports?: string[];
}

interface Snapshot {
  mode: Mode;
  budget: { hourly: number; daily: number; hourly_limit: number; daily_limit: number };
  notices: Notice[];
  approvals: ProactiveApproval[];
  counts?: { observed: number; filtered: number; silent: number };
  journal?: Observation[];
  intentions?: Intention[];
  thresholds?: Threshold[];
  sensors?: { running: boolean; interval_sec: number; sources: SensorSource[] };
  webhook?: { endpoint: string; token_configured: boolean };
}

const inputStyle =
  "w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-app)] px-3 py-2 text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none";

function formatTime(value: string) {
  return new Date(value).toLocaleString("zh-CN", {
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

function useProactiveSnapshot(sessionId: string | null, detail: boolean) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [patchPreview, setPatchPreview] = useState<{ approvalId: string; text: string } | null>(null);
  const refresh = useRef<() => void>(() => {});
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const sessionQuery = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";

  useEffect(() => {
    const controller = new AbortController();
    const query = new URLSearchParams({ detail: detail ? "1" : "0", tz: zone });
    if (sessionId) query.set("session_id", sessionId);
    let timer: number | undefined;
    let fetching = false;
    let dirty = false;
    const load = async () => {
      timer = undefined;
      fetching = true;
      dirty = false;
      try {
        const value = await fetchJson<Snapshot>(`/api/proactive?${query}`, { signal: controller.signal });
        if (!controller.signal.aborted) {
          setSnapshot(value);
          setError("");
        }
      } catch (err) {
        if (!controller.signal.aborted) {
          setError(err instanceof Error ? err.message : "读取观察记录失败。");
        }
      } finally {
        fetching = false;
        if (dirty) schedule();
      }
    };
    const schedule = () => {
      if (controller.signal.aborted) return;
      dirty = true;
      if (!fetching && timer === undefined) timer = window.setTimeout(() => void load(), 90);
    };
    refresh.current = schedule;
    const unsubscribe = useNeuralStore.subscribe((state, previous) => {
      if (state.proactiveRevision !== previous.proactiveRevision) schedule();
    });
    schedule();
    return () => {
      unsubscribe();
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [sessionId, zone, detail]);

  async function mutate(path: string, body?: object, method = "POST") {
    setBusy(true);
    setError("");
    try {
      await fetchJson(path, {
        method,
        ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
      });
      refresh.current();
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : "请求失败，请重试。");
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function viewPatch(approval: ProactiveApproval) {
    if (!approval.parent_task_id || approval.patch_index === undefined) return;
    if (patchPreview?.approvalId === approval.task_id) {
      setPatchPreview(null);
      return;
    }
    try {
      const task = encodeURIComponent(approval.parent_task_id);
      const response = await fetchApi(`/api/task-files/${task}/${approval.patch_index}?inline=1`, { cache: "no-store" });
      if (!response.ok) throw new Error("无法读取本次审批的改动。");
      setPatchPreview({ approvalId: approval.task_id, text: (await response.text()).slice(0, 60000) });
    } catch (err) {
      setError(err instanceof Error ? err.message : "无法读取本次审批的改动。");
    }
  }

  return { snapshot, busy, setBusy, error, patchPreview, mutate, viewPatch, refresh, sessionQuery };
}

function NoticeCard({
  item,
  approvals,
  busy,
  patchPreview,
  onViewPatch,
  onMutate,
  sessionQuery,
}: {
  item: Notice;
  approvals: ProactiveApproval[];
  busy: boolean;
  patchPreview: { approvalId: string; text: string } | null;
  onViewPatch: (approval: ProactiveApproval) => void;
  onMutate: (path: string, body?: object, method?: string) => Promise<boolean>;
  sessionQuery: string;
}) {
  return (
    <article
      key={item.observation_id}
      aria-label={item.title}
      className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3.5 py-3 shadow-[var(--shadow-card)]"
    >
      <div className="flex flex-wrap items-center gap-2 text-[11px] text-[var(--fg-muted)]">
        <Badge tone={item.stage === "proposed_l3" ? "danger" : "neural"} pulse={approvals.length > 0}>
          {item.stage === "proposed_l3" ? "紧急提醒" : "主动提醒"}
        </Badge>
        <span className="font-mono">{formatTime(item.created_at)}</span>
        {item.approval_state && !approvals.length && <span>{approvalStates[item.approval_state]}</span>}
      </div>
      <p className="break-words text-[13px] leading-relaxed text-[var(--fg-primary)]">{item.notice}</p>
      {item.action_result && <p className="break-words text-xs text-[var(--fg-secondary)]">{item.action_result}</p>}
      {approvals.map((approval) => (
        <div key={approval.task_id} id={`task-approval-${approval.task_id}`} tabIndex={-1}>
          <ApprovalGateCard
            approval={{ ...approval, allow_session_grant: false }}
            hasPatch={approval.patch_index !== undefined}
            onViewPatch={() => onViewPatch(approval)}
            onResolve={async (taskId, approved, options) => {
              await onMutate("/api/approve", {
                task_id: taskId, approved, session_id: approval.session_id, feedback: options?.feedback,
              });
            }}
          />
          {patchPreview?.approvalId === approval.task_id && (
            <pre
              aria-label="待审批的代码改动"
              tabIndex={0}
              className="mt-2 max-h-60 overflow-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-app)] p-3 font-mono text-xs leading-relaxed"
            >
              {patchPreview.text}
            </pre>
          )}
        </div>
      ))}
      {item.feedback ? (
        <p className="text-[11px] text-[var(--fg-muted)]">已反馈 · {feedbackLabels[item.feedback]}</p>
      ) : (
        <div className="flex flex-wrap gap-1.5" aria-label="提醒反馈">
          {(Object.keys(feedbackLabels) as Feedback[]).map((verdict) => (
            <Button
              key={verdict}
              size="xs"
              variant="secondary"
              disabled={busy}
              onClick={() => void onMutate(`/api/proactive/feedback${sessionQuery}`, { observation_id: item.observation_id, verdict })}
            >
              {feedbackLabels[verdict]}
            </Button>
          ))}
        </div>
      )}
    </article>
  );
}

/**
 * Slim top banner in chat workspace: only renders when there are active
 * proactive notices or pending proactive approvals. Always keeps store
 * proactiveSummary in sync without adding a permanent double header.
 */
export function ProactiveWorkspace({
  sessionId,
  focusApprovalId,
  onApprovalFocused,
}: {
  sessionId: string | null;
  focusApprovalId?: string;
  onApprovalFocused?: () => void;
}) {
  const [expanded, setExpanded] = useState(true);
  const setProactiveSummary = useNeuralStore((s) => s.setProactiveSummary);
  const setRightPanelTab = useNeuralStore((s) => s.setRightPanelTab);
  const setRightInspectorOpen = useNeuralStore((s) => s.setRightInspectorOpen);
  const { snapshot, busy, error, patchPreview, mutate, viewPatch, sessionQuery } =
    useProactiveSnapshot(sessionId, false);

  const cards = snapshot?.notices.filter((item, index) => index < 3 || snapshot.approvals.some(
    (approval) => approval.proactive_observation_id === item.observation_id,
  )) ?? [];

  useEffect(() => {
    if (!snapshot) return;
    setProactiveSummary({
      mode: snapshot.mode,
      noticeCount: cards.length,
      pendingApprovalCount: snapshot.approvals.length,
    });
  }, [snapshot, cards.length, setProactiveSummary]);

  useEffect(() => {
    if (!focusApprovalId || !snapshot?.approvals.some((approval) => approval.task_id === focusApprovalId)) return;
    setExpanded(true);
    const frame = requestAnimationFrame(() => {
      if (focusApprovalCard(focusApprovalId)) onApprovalFocused?.();
    });
    return () => cancelAnimationFrame(frame);
  }, [focusApprovalId, onApprovalFocused, snapshot]);

  if (!error && cards.length === 0) return null;

  return (
    <div className="shrink-0 border-b border-[var(--border-subtle)] bg-[var(--bg-sidebar)]/60 px-5 sm:px-8">
      <div className="mx-auto max-w-3xl py-2 space-y-2">
        {error && (
          <p role="alert" className="text-xs text-[var(--status-danger)]">{error}</p>
        )}
        {cards.length > 0 && (
          <>
            <div className="flex items-center justify-between gap-2 text-xs">
              <button
                type="button"
                onClick={() => setExpanded((v) => !v)}
                className="inline-flex items-center gap-1.5 font-medium text-[var(--fg-primary)] cursor-pointer"
              >
                <Bell className="size-3.5 text-[var(--accent-primary)]" aria-hidden="true" />
                <span>主动提醒 ({cards.length})</span>
                {expanded ? <ChevronUp className="size-3.5 text-[var(--fg-muted)]" /> : <ChevronDown className="size-3.5 text-[var(--fg-muted)]" />}
              </button>
              <button
                type="button"
                onClick={() => {
                  setRightPanelTab("proactive");
                  setRightInspectorOpen(true);
                }}
                className="text-[11px] font-medium text-[var(--accent-primary)] hover:underline cursor-pointer"
              >
                在工作台管理 →
              </button>
            </div>
            {expanded && (
              <section aria-label="主动提醒" aria-live="polite" className="max-h-[34vh] space-y-2 overflow-y-auto pb-1">
                {cards.map((item) => (
                  <NoticeCard
                    key={item.observation_id}
                    item={item}
                    approvals={snapshot?.approvals.filter((a) => a.proactive_observation_id === item.observation_id) ?? []}
                    busy={busy}
                    patchPreview={patchPreview}
                    onViewPatch={(a) => void viewPatch(a)}
                    onMutate={mutate}
                    sessionQuery={sessionQuery}
                  />
                ))}
              </section>
            )}
          </>
        )}
      </div>
    </div>
  );
}

/**
 * Full proactive controls embedded inside the unified RightInspector.
 */
export function ProactiveInspectorPanel({ sessionId }: { sessionId: string | null }) {
  const [tab, setTab] = useState<"observations" | "watchlist" | "sensors">("observations");
  const [showForm, setShowForm] = useState(false);
  const [patrolNotice, setPatrolNotice] = useState("");
  const [copiedWebhook, setCopiedWebhook] = useState(false);
  const triggerPatrol = useNeuralStore((s) => s.triggerPatrol);
  const setProactiveSummary = useNeuralStore((s) => s.setProactiveSummary);
  const pushToast = useNeuralStore((s) => s.pushToast);

  const { snapshot, busy, setBusy, error, patchPreview, mutate, viewPatch, refresh, sessionQuery } =
    useProactiveSnapshot(sessionId, true);

  const cards = snapshot?.notices.filter((item, index) => index < 3 || snapshot.approvals.some(
    (approval) => approval.proactive_observation_id === item.observation_id,
  )) ?? [];
  const olderNotices = snapshot?.notices.filter((item) => !cards.includes(item)) ?? [];

  useEffect(() => {
    if (!snapshot) return;
    setProactiveSummary({
      mode: snapshot.mode,
      noticeCount: cards.length,
      pendingApprovalCount: snapshot.approvals.length,
    });
  }, [snapshot, cards.length, setProactiveSummary]);

  async function addIntention(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    if (await mutate(`/api/proactive/watchlist${sessionQuery}`, {
      title: data.get("title"),
      trigger_cues: String(data.get("cues") ?? "").split(/[,，\n]/).map((cue) => cue.trim()).filter(Boolean),
      condition_summary: data.get("condition"),
      hours: Number(data.get("hours")),
      workspace: data.has("workspace"),
    })) {
      setShowForm(false);
      pushToast("已添加挂心事项", "ok");
    }
  }

  return (
    <div className="min-h-0 flex-1 space-y-4 overflow-y-auto overscroll-contain p-4 text-xs">
      {error && (
        <p role="alert" className="rounded-lg border border-[var(--status-danger)]/30 bg-[var(--status-danger-soft)] px-3 py-2 text-xs text-[var(--status-danger-ink)]">
          {error}
        </p>
      )}
      {!snapshot ? (
        <div className="flex items-center gap-2 py-8 text-[var(--fg-muted)]">
          <Radar className="size-4 motion-safe:animate-pulse text-[var(--accent-primary)]" />
          <span>正在读取自主感知状态…</span>
        </div>
      ) : (
        <>
          <fieldset className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3">
            <legend className="sr-only">运行模式</legend>
            <div className="flex items-center justify-between text-[11px]">
              <span className="font-semibold text-[var(--fg-primary)]">运行模式</span>
              <span className="text-[var(--fg-muted)]">{modes[snapshot.mode][0]}</span>
            </div>
            <div className="grid grid-cols-3 gap-1 rounded-lg bg-[var(--bg-elevated)] p-0.5">
              {(Object.keys(modes) as Mode[]).map((mode) => {
                const active = snapshot.mode === mode;
                return (
                  <button
                    key={mode}
                    type="button"
                    aria-pressed={active}
                    disabled={busy}
                    onClick={async () => {
                      const ok = await mutate("/api/proactive/mode", { mode });
                      if (ok) pushToast(`自主感知已切换为「${modes[mode][0]}」`, "ok");
                    }}
                    className={cn(
                      "relative rounded-md px-2 py-1.5 text-[11px] font-medium transition-colors cursor-pointer disabled:opacity-50",
                      active ? "text-[var(--fg-primary)]" : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                    )}
                  >
                    {active && (
                      <motion.span
                        layoutId="proactive-mode-pill"
                        transition={{ type: "spring", stiffness: 460, damping: 36 }}
                        aria-hidden="true"
                        className="absolute inset-0 rounded-md bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
                      />
                    )}
                    <span className="relative z-10">{modes[mode][0]}</span>
                  </button>
                );
              })}
            </div>
            <p className="text-[11px] text-[var(--fg-muted)]">{modes[snapshot.mode][1]}</p>
          </fieldset>

          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2.5 space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-[var(--fg-secondary)]">
              <span className="font-medium text-[var(--fg-primary)]">研判额度</span>
              <span className="font-mono tabular-nums text-[var(--fg-muted)]">
                1h {snapshot.budget.hourly}/{snapshot.budget.hourly_limit} · 24h {snapshot.budget.daily}/{snapshot.budget.daily_limit}
              </span>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-elevated)]">
              <div
                className="h-full rounded-full bg-[var(--accent-primary)] transition-all duration-300"
                style={{
                  width: `${snapshot.budget.daily_limit > 0 ? Math.min(100, (snapshot.budget.daily / snapshot.budget.daily_limit) * 100) : 0}%`,
                }}
              />
            </div>
          </div>

          <div className="grid grid-cols-3 gap-1 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-1">
            {[
              { id: "observations", label: "观察记录" },
              { id: "watchlist", label: "挂心清单" },
              { id: "sensors", label: "传感器" },
            ].map((item) => {
              const active = tab === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  aria-pressed={active}
                  onClick={() => setTab(item.id as typeof tab)}
                  className={cn(
                    "relative rounded-lg px-2 py-1.5 text-[11px] font-medium transition-colors cursor-pointer",
                    active ? "text-[var(--fg-primary)]" : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                  )}
                >
                  {active && (
                    <motion.span
                      layoutId="proactive-subtab-pill"
                      transition={{ type: "spring", stiffness: 460, damping: 36 }}
                      aria-hidden="true"
                      className="absolute inset-0 rounded-lg bg-[var(--bg-surface)] shadow-[var(--shadow-card)]"
                    />
                  )}
                  <span className="relative z-10">{item.label}</span>
                </button>
              );
            })}
          </div>

          {tab === "observations" ? (
            <section aria-label="观察记录" className="space-y-2.5">
              {snapshot.counts && (
                <p className="font-mono text-[11px] tabular-nums text-[var(--fg-muted)]">
                  今日观察 {snapshot.counts.observed} · 过滤 {snapshot.counts.filtered} · 归档 {snapshot.counts.silent}
                </p>
              )}
              {cards.length > 0 && (
                <div className="space-y-2">
                  {cards.map((item) => (
                    <NoticeCard
                      key={item.observation_id}
                      item={item}
                      approvals={snapshot.approvals.filter((a) => a.proactive_observation_id === item.observation_id)}
                      busy={busy}
                      patchPreview={patchPreview}
                      onViewPatch={(a) => void viewPatch(a)}
                      onMutate={mutate}
                      sessionQuery={sessionQuery}
                    />
                  ))}
                </div>
              )}
              {snapshot.thresholds?.length ? (
                <details className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2.5 text-xs">
                  <summary className="cursor-pointer font-medium text-[var(--fg-primary)]">信号偏好</summary>
                  {snapshot.thresholds.map((rule) => (
                    <div key={`${rule.source_kind}/${rule.source_id}`} className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[var(--fg-secondary)]">
                      <span className="break-all text-[11px]">{sourceLabel(rule.source_kind, rule.source_id)} · 门槛 {rule.threshold.toFixed(2)} · 冷却 {Math.round(rule.cooldown_sec / 60)}m</span>
                      {rule.muted && (
                        <Button
                          size="xs"
                          variant="secondary"
                          disabled={busy}
                          onClick={() => void mutate(`/api/proactive/unmute${sessionQuery}`, { source_kind: rule.source_kind, source_id: rule.source_id })}
                        >
                          解除屏蔽
                        </Button>
                      )}
                    </div>
                  ))}
                </details>
              ) : null}
              {snapshot.journal?.length ? snapshot.journal.map((item) => (
                <details key={item.observation_id} className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2.5">
                  <summary className="cursor-pointer break-words text-xs font-medium text-[var(--fg-primary)]">
                    {item.title}{" "}
                    <span className="ml-1 text-[11px] font-normal text-[var(--fg-muted)]">
                      {stages[item.stage] ?? item.stage}
                    </span>
                  </summary>
                  <div className="mt-2 space-y-1.5 break-words text-[11px] leading-relaxed text-[var(--fg-secondary)]">
                    <p className="font-mono text-[var(--fg-muted)]">{formatTime(item.created_at)} · {sourceLabel(item.source_kind, item.source_id)}</p>
                    <p>{item.summary}</p>
                    {item.drop_reason && <p>{dropReasons[item.drop_reason] ?? item.drop_reason} · 得分 {item.salience_score.toFixed(2)} / 门槛 {item.threshold.toFixed(2)}</p>}
                    {item.rationale && <p>{item.rationale}</p>}
                    {(item.investigated || item.evidence) && <p className="whitespace-pre-wrap">{item.evidence || "已安排只读核查。"}</p>}
                  </div>
                </details>
              )) : <p className="py-4 text-center text-xs text-[var(--fg-muted)]">暂无观察记录</p>}
              {olderNotices.length > 0 && (
                <details className="space-y-2">
                  <summary className="cursor-pointer text-xs text-[var(--fg-secondary)]">更多提醒 ({olderNotices.length})</summary>
                  <div className="mt-2 space-y-2">
                    {olderNotices.map((item) => (
                      <NoticeCard
                        key={item.observation_id}
                        item={item}
                        approvals={snapshot.approvals.filter((a) => a.proactive_observation_id === item.observation_id)}
                        busy={busy}
                        patchPreview={patchPreview}
                        onViewPatch={(a) => void viewPatch(a)}
                        onMutate={mutate}
                        sessionQuery={sessionQuery}
                      />
                    ))}
                  </div>
                </details>
              )}
            </section>
          ) : tab === "watchlist" ? (
            <section aria-label="挂心清单" className="space-y-3">
              <Button size="xs" variant="secondary" onClick={() => setShowForm(!showForm)}>
                <Plus className="h-3.5 w-3.5" aria-hidden /> {showForm ? "收起表单" : "添加挂心事项"}
              </Button>
              {showForm && (
                <form onSubmit={addIntention} className="space-y-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3.5">
                  <label className="block space-y-1 text-[11px] font-medium text-[var(--fg-secondary)]">事项名称<input name="title" className={inputStyle} required maxLength={100} /></label>
                  <label className="block space-y-1 text-[11px] font-medium text-[var(--fg-secondary)]">触发线索（逗号分隔）<input name="cues" className={inputStyle} required maxLength={400} /></label>
                  <label className="block space-y-1 text-[11px] font-medium text-[var(--fg-secondary)]">关注条件<textarea name="condition" className={inputStyle} required maxLength={400} rows={2} /></label>
                  <label className="block w-36 space-y-1 text-[11px] font-medium text-[var(--fg-secondary)]">有效期（小时）<input name="hours" className={inputStyle} type="number" min={1} max={720} defaultValue={72} required /></label>
                  {sessionId && <label className="flex items-center gap-2 text-[11px] text-[var(--fg-secondary)]"><input name="workspace" type="checkbox" className="accent-[var(--accent-primary)]" />在整个工作区关注</label>}
                  <Button size="xs" variant="primary" type="submit" disabled={busy}>保存挂心事项</Button>
                </form>
              )}
              {snapshot.intentions?.length ? snapshot.intentions.map((item) => (
                <article key={item.intention_id} aria-label={item.title} className="space-y-1 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3">
                  <div className="flex items-start justify-between gap-2">
                    <h3 className="break-words text-xs font-semibold text-[var(--fg-primary)]">{item.title}</h3>
                    <Button
                      size="xs"
                      variant="ghost"
                      disabled={busy}
                      aria-label={`移除 ${item.title}`}
                      onClick={() => void mutate(`/api/proactive/watchlist/${item.intention_id}${sessionQuery}`, undefined, "DELETE")}
                    >
                      移除
                    </Button>
                  </div>
                  <p className="break-words text-[11px] text-[var(--fg-secondary)]">{item.condition_summary}</p>
                  <p className="break-words text-[11px] text-[var(--fg-muted)]">{item.trigger_cues.join("、")}</p>
                  <p className="text-[10px] text-[var(--fg-muted)]">
                    {item.session_id ? "当前会话" : "工作区"} · {item.status === "active" ? (item.expires_at ? `${formatTime(item.expires_at)} 到期` : "关注中") : item.status === "resolved" ? "已解决" : "已到期"}
                  </p>
                </article>
              )) : <p className="py-4 text-center text-xs text-[var(--fg-muted)]">暂无挂心事项</p>}
            </section>
          ) : (
            <section aria-label="传感器与接入" className="space-y-3 text-xs">
              <div className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="space-y-0.5">
                    <h3 className="text-xs font-semibold text-[var(--fg-primary)]">心跳巡检调度</h3>
                    <p className="text-[11px] text-[var(--fg-muted)]">
                      {snapshot.sensors
                        ? `${snapshot.sensors.running ? "运行中" : "已暂停"} · 每 ${snapshot.sensors.interval_sec} 秒采集`
                        : "暂无传感器状态"}
                    </p>
                  </div>
                  <Button
                    size="xs"
                    variant="secondary"
                    disabled={busy}
                    onClick={async () => {
                      setBusy(true);
                      setPatrolNotice("");
                      try {
                        const ok = await triggerPatrol(false);
                        setPatrolNotice(ok ? "已触发一次例行巡检。" : "巡检触发失败。");
                        pushToast(ok ? "已触发例行巡检" : "巡检触发失败", ok ? "ok" : "danger");
                        refresh.current();
                      } finally {
                        setBusy(false);
                      }
                    }}
                  >
                    <RefreshCw className={cn("h-3 w-3", busy && "animate-spin")} aria-hidden />
                    立即巡检
                  </Button>
                </div>
                {patrolNotice && <p role="status" className="text-[11px] text-[var(--accent-primary)]">{patrolNotice}</p>}
              </div>

              <div className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3">
                <h3 className="text-xs font-semibold text-[var(--fg-primary)]">已注册传感器</h3>
                {snapshot.sensors?.sources?.length ? (
                  <ul className="space-y-2">
                    {snapshot.sensors.sources.map((src, idx) => (
                      <li key={`${src.kind}-${idx}`} className="rounded-lg bg-[var(--bg-sidebar)] p-2.5 space-y-1">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-medium text-[var(--fg-primary)]">
                            {src.kind === "workspace_probe"
                              ? "工作区探针"
                              : src.kind === "TaskWatchdog"
                              ? "任务看门狗"
                              : src.kind === "WatchlistClock"
                              ? "挂心时钟"
                              : src.kind}
                          </span>
                          {src.git_watched && <Badge tone="ok">监控 Git</Badge>}
                        </div>
                        {!!src.logs?.length && (
                          <p className="font-mono text-[10px] text-[var(--fg-secondary)] break-all">
                            日志：{src.logs.join("、")}
                          </p>
                        )}
                        {!!src.test_reports?.length && (
                          <p className="font-mono text-[10px] text-[var(--fg-secondary)] break-all">
                            报告：{src.test_reports.join("、")}
                          </p>
                        )}
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-[11px] text-[var(--fg-muted)]">当前没有注册的传感器。</p>
                )}
              </div>

              <div className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-xs font-semibold text-[var(--fg-primary)]">外部 Webhook 接入</h3>
                  <Badge tone={snapshot.webhook?.token_configured ? "ok" : "warn"}>
                    {snapshot.webhook?.token_configured ? "已配置 Token" : "未配置 Token"}
                  </Badge>
                </div>
                <p className="font-mono text-[10.5px] text-[var(--fg-secondary)] break-all">
                  POST {snapshot.webhook?.endpoint ?? "/api/proactive/webhook"}
                </p>
                <div className="relative">
                  <pre className="overflow-x-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-2.5 font-mono text-[10.5px] text-[var(--fg-primary)]">
{`{
  "title": "构建异常告警",
  "summary": "CI 测试连续失败",
  "source_id": "webhook:ci",
  "severity_hint": 0.9
}`}
                  </pre>
                  <Button
                    type="button"
                    size="xs"
                    variant="ghost"
                    className="absolute right-1 top-1"
                    onClick={() => {
                      const sample = JSON.stringify({
                        title: "构建异常告警",
                        summary: "CI 测试连续失败",
                        source_id: "webhook:ci",
                        severity_hint: 0.9,
                      }, null, 2);
                      void navigator.clipboard.writeText(sample).then(() => {
                        setCopiedWebhook(true);
                        pushToast("已复制 Webhook 示例", "ok");
                        window.setTimeout(() => setCopiedWebhook(false), 1600);
                      });
                    }}
                  >
                    <Copy className="h-3 w-3" aria-hidden />
                    {copiedWebhook ? "已复制" : "复制"}
                  </Button>
                </div>
                <p className="text-[10.5px] text-[var(--fg-muted)]">
                  在 <code className="font-mono">HUMAN_AGENT_PROACTIVE_WEBHOOK_TOKEN</code> 配置密钥并通过请求头携带。
                </p>
              </div>
            </section>
          )}
        </>
      )}
    </div>
  );
}
