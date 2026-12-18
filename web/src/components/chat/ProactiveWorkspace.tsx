import { GrowthWorkspace } from "./GrowthWorkspace";
import { useEffect, useRef, useState, type FormEvent } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { Bell, ChevronRight, Plus, Radar, X } from "lucide-react";
import { ApprovalGateCard } from "@/components/chat/TurnItem";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchApi, focusApprovalCard } from "@/lib/desktop";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import type { HeldApproval } from "@/types/neural";

const modes = {
  off: ["关闭", "暂停采集和主动提醒。"],
  observe_only: ["仅观察", "记录环境变化。"],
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

interface Snapshot {
  mode: Mode;
  budget: { hourly: number; daily: number; hourly_limit: number; daily_limit: number };
  notices: Notice[];
  approvals: ProactiveApproval[];
  counts?: { observed: number; filtered: number; silent: number };
  journal?: Observation[];
  intentions?: Intention[];
  thresholds?: Threshold[];
}

const inputStyle = "w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-app)] px-3 py-2 text-sm text-[var(--fg-primary)]";

function formatTime(value: string) {
  return new Date(value).toLocaleString("zh-CN", {
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

export function ProactiveWorkspace({ sessionId, focusApprovalId, onApprovalFocused }: {
  sessionId: string | null;
  focusApprovalId?: string;
  onApprovalFocused?: () => void;
}) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<"observations" | "watchlist">("observations");
  const [showForm, setShowForm] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [patchPreview, setPatchPreview] = useState<{ approvalId: string; text: string } | null>(null);
  const refresh = useRef<() => void>(() => {});
  const sessionQuery = sessionId ? `?session_id=${encodeURIComponent(sessionId)}` : "";
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;

  useEffect(() => {
    const controller = new AbortController();
    const query = new URLSearchParams({ detail: open ? "1" : "0", tz: zone });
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
        if (!controller.signal.aborted) setSnapshot(value);
      } catch (err) {
        if (!controller.signal.aborted) setError(err instanceof Error ? err.message : "读取观察记录失败。");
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
  }, [sessionId, zone, open]);

  useEffect(() => {
    if (!focusApprovalId || !snapshot?.approvals.some((approval) => approval.task_id === focusApprovalId)) return;
    const frame = requestAnimationFrame(() => {
      if (focusApprovalCard(focusApprovalId)) onApprovalFocused?.();
    });
    return () => cancelAnimationFrame(frame);
  }, [focusApprovalId, onApprovalFocused, snapshot]);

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

  async function addIntention(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    if (await mutate(`/api/proactive/watchlist${sessionQuery}`, {
      title: data.get("title"),
      trigger_cues: String(data.get("cues") ?? "").split(/[,，\n]/).map((cue) => cue.trim()).filter(Boolean),
      condition_summary: data.get("condition"),
      hours: Number(data.get("hours")),
      workspace: data.has("workspace"),
    })) setShowForm(false);
  }

  function renderNotice(item: Notice) {
    const approvals = snapshot?.approvals.filter((approval) => approval.proactive_observation_id === item.observation_id) ?? [];
    return (
      <article
        key={item.observation_id}
        aria-label={item.title}
        className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3.5 py-3"
      >
        <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--fg-muted)]">
          <Badge tone={item.stage === "proposed_l3" ? "danger" : "neural"}>
            {item.stage === "proposed_l3" ? "紧急提醒" : "主动提醒"}
          </Badge>
          <span>{formatTime(item.created_at)}</span>
          {item.approval_state && !approvals.length && <span>{approvalStates[item.approval_state]}</span>}
        </div>
        <p className="break-words text-sm leading-relaxed text-[var(--fg-primary)]">{item.notice}</p>
        {item.action_result && <p className="break-words text-xs text-[var(--fg-secondary)]">{item.action_result}</p>}
        {approvals.map((approval) => (
          <div key={approval.task_id} id={`task-approval-${approval.task_id}`} tabIndex={-1}>
            <ApprovalGateCard approval={{ ...approval, allow_session_grant: false }}
              hasPatch={approval.patch_index !== undefined}
              onViewPatch={() => void viewPatch(approval)}
              onResolve={async (taskId, approved, options) => {
                await mutate("/api/approve", {
                  task_id: taskId, approved, session_id: approval.session_id, feedback: options?.feedback,
                });
              }}
            />
            {patchPreview?.approvalId === approval.task_id && (
              <pre aria-label="待审批的代码改动" tabIndex={0}
                className="mt-2 max-h-60 overflow-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-app)] p-3 text-xs leading-relaxed">
                {patchPreview.text}
              </pre>
            )}
          </div>
        ))}
        {item.feedback ? (
          <p className="text-xs text-[var(--fg-muted)]">已反馈 · {feedbackLabels[item.feedback]}</p>
        ) : (
          <div className="flex flex-wrap gap-1.5" aria-label="提醒反馈">
            {(Object.keys(feedbackLabels) as Feedback[]).map((verdict) => (
              <Button key={verdict} size="xs" variant="secondary" disabled={busy}
                onClick={() => void mutate(`/api/proactive/feedback${sessionQuery}`, { observation_id: item.observation_id, verdict })}>
                {feedbackLabels[verdict]}
              </Button>
            ))}
          </div>
        )}
      </article>
    );
  }

  const cards = snapshot?.notices.filter((item, index) => index < 3 || snapshot.approvals.some(
    (approval) => approval.proactive_observation_id === item.observation_id,
  )) ?? [];
  const olderNotices = snapshot?.notices.filter((item) => !cards.includes(item)) ?? [];

  return (
    <Dialog.Root open={open} onOpenChange={setOpen}>
      <div className="shrink-0 border-b border-[var(--border-subtle)] px-5 sm:px-8">
        <div className="mx-auto flex min-h-10 max-w-3xl items-center gap-2">
          <Dialog.Trigger asChild>
            <Button size="xs" variant="ghost" className="gap-1.5 text-[var(--fg-secondary)]">
              <Radar className="h-3.5 w-3.5" aria-hidden />
              自主感知
              <ChevronRight className="h-3 w-3" aria-hidden />
            </Button>
          </Dialog.Trigger>
          {snapshot && <span className="hidden text-xs text-[var(--fg-muted)] sm:block">{modes[snapshot.mode][0]}</span>}
          {sessionId && <GrowthWorkspace key={sessionId} sessionId={sessionId} />}
          {cards.length > 0 && <Bell className="shrink-0 h-3.5 w-3.5 text-[var(--fg-muted)]" aria-hidden />}
        </div>
      </div>
      {error && !open && <p role="alert" className="mx-auto px-5 py-2 text-xs text-[var(--status-danger)]">{error}</p>}
      {cards.length > 0 && (
        <section aria-label="主动提醒" aria-live="polite" className="shrink-0 max-h-[36vh] overflow-y-auto border-b border-[var(--border-subtle)] px-5 sm:px-8">
          <div className="mx-auto max-w-3xl space-y-2 py-2.5">{cards.map(renderNotice)}</div>
        </section>
      )}
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/25" />
        <Dialog.Content className="fixed inset-y-0 right-0 z-50 flex w-full max-w-xl flex-col border-l border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-2xl">
          <div className="flex shrink-0 items-center justify-between border-b border-[var(--border-subtle)] px-5 py-4">
            <Dialog.Title className="font-serif text-xl font-semibold text-[var(--fg-primary)]">自主感知</Dialog.Title>
            <Dialog.Description className="sr-only">管理主动提醒、观察记录与挂心事项。</Dialog.Description>
            <Dialog.Close asChild><Button size="icon" variant="ghost" aria-label="关闭观察抽屉"><X className="h-4 w-4" /></Button></Dialog.Close>
          </div>
          <div className="min-h-0 flex-1 space-y-5 overflow-y-auto p-5">
            {error && <p role="alert" className="text-sm text-[var(--status-danger)]">{error}</p>}
            {!snapshot ? <p className="text-sm text-[var(--fg-muted)]">正在读取自主感知状态…</p> : (
              <>
                <fieldset>
                  <legend className="mb-2 text-sm font-semibold text-[var(--fg-primary)]">运行模式</legend>
                  <div className="grid grid-cols-3 gap-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-app)] p-1">
                    {(Object.keys(modes) as Mode[]).map((mode) => (
                      <Button key={mode} size="sm" variant={snapshot.mode === mode ? "secondary" : "ghost"}
                        aria-pressed={snapshot.mode === mode} disabled={busy}
                        onClick={() => void mutate("/api/proactive/mode", { mode })}>
                        {modes[mode][0]}
                      </Button>
                    ))}
                  </div>
                  <p className="mt-2 text-xs text-[var(--fg-muted)]">{modes[snapshot.mode][1]}</p>
                </fieldset>
                <div className="rounded-lg border border-[var(--border-subtle)] px-3 py-2.5">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--fg-secondary)]">
                    <span>研判额度</span>
                    <span className="tabular-nums">近 1 小时 {snapshot.budget.hourly}/{snapshot.budget.hourly_limit} · 近 24 小时 {snapshot.budget.daily}/{snapshot.budget.daily_limit}</span>
                  </div>
                  <progress className="mt-1 h-1.5 w-full accent-[var(--accent-primary)]" max={snapshot.budget.daily_limit}
                    value={snapshot.budget.daily} aria-label="近 24 小时研判额度" />
                </div>
                <div className="flex gap-2 border-b border-[var(--border-subtle)] pb-2">
                  <Button size="sm" variant={tab === "observations" ? "secondary" : "ghost"}
                    aria-pressed={tab === "observations"} onClick={() => setTab("observations")}>观察记录</Button>
                  <Button size="sm" variant={tab === "watchlist" ? "secondary" : "ghost"}
                    aria-pressed={tab === "watchlist"} onClick={() => setTab("watchlist")}>挂心清单</Button>
                </div>
                {tab === "observations" ? (
                  <section aria-label="观察记录" className="space-y-3">
                    {snapshot.counts && <p className="text-xs tabular-nums text-[var(--fg-muted)]">今天观察 {snapshot.counts.observed} · 已过滤 {snapshot.counts.filtered} · 静默归档 {snapshot.counts.silent}</p>}
                    {snapshot.thresholds?.length ? (
                      <details className="rounded-lg border border-[var(--border-subtle)] px-3 py-2.5 text-xs">
                        <summary className="cursor-pointer font-medium text-[var(--fg-primary)]">信号偏好</summary>
                        {snapshot.thresholds.map((rule) => (
                          <div key={`${rule.source_kind}/${rule.source_id}`} className="mt-2 flex flex-wrap items-center justify-between gap-2 text-[var(--fg-secondary)]">
                            <span className="break-all">{sourceLabel(rule.source_kind, rule.source_id)} · 门槛 {rule.threshold.toFixed(2)} · 冷却 {Math.round(rule.cooldown_sec / 60)} 分钟</span>
                            {rule.muted && <Button size="xs" variant="secondary" disabled={busy}
                              onClick={() => void mutate(`/api/proactive/unmute${sessionQuery}`, { source_kind: rule.source_kind, source_id: rule.source_id })}>解除屏蔽</Button>}
                          </div>
                        ))}
                      </details>
                    ) : null}
                    {snapshot.journal?.length ? snapshot.journal.map((item) => (
                      <details key={item.observation_id} className="rounded-lg border border-[var(--border-subtle)] px-3 py-2.5">
                        <summary className="cursor-pointer break-words text-sm font-medium text-[var(--fg-primary)]">{item.title} <span className="ml-1 text-xs font-normal text-[var(--fg-muted)]">{stages[item.stage] ?? item.stage}</span></summary>
                        <div className="mt-2 space-y-2 break-words text-xs leading-relaxed text-[var(--fg-secondary)]">
                          <p>{formatTime(item.created_at)} · {sourceLabel(item.source_kind, item.source_id)}</p>
                          <p>{item.summary}</p>
                          {item.drop_reason && <p>{dropReasons[item.drop_reason] ?? item.drop_reason} · 得分 {item.salience_score.toFixed(2)} / 门槛 {item.threshold.toFixed(2)}</p>}
                          {item.rationale && <p>{item.rationale}</p>}
                          {(item.investigated || item.evidence) && <p className="whitespace-pre-wrap">{item.evidence || "已安排只读核查。"}</p>}
                        </div>
                      </details>
                    )) : <p className="text-sm text-[var(--fg-muted)]">暂无观察记录。</p>}
                    {olderNotices.length > 0 && <details className="space-y-2"><summary className="cursor-pointer text-sm">更多提醒</summary>{olderNotices.map(renderNotice)}</details>}
                  </section>
                ) : (
                  <section aria-label="挂心清单" className="space-y-3">
                    <Button size="sm" variant="secondary" onClick={() => setShowForm(!showForm)}>
                      <Plus className="h-3.5 w-3.5" aria-hidden /> {showForm ? "收起表单" : "添加挂心事项"}
                    </Button>
                    {showForm && (
                      <form onSubmit={addIntention} className="space-y-3 rounded-xl border border-[var(--border-subtle)] p-4">
                        <label className="block space-y-1 text-xs">事项名称<input name="title" className={inputStyle} required maxLength={100} /></label>
                        <label className="block space-y-1 text-xs">触发线索（逗号分隔）<input name="cues" className={inputStyle} required maxLength={400} /></label>
                        <label className="block space-y-1 text-xs">关注条件<textarea name="condition" className={inputStyle} required maxLength={400} rows={2} /></label>
                        <label className="block w-40 space-y-1 text-xs">有效期（小时）<input name="hours" className={inputStyle} type="number" min={1} max={720} defaultValue={72} required /></label>
                        {sessionId && <label className="flex items-center gap-2 text-xs"><input name="workspace" type="checkbox" />在整个工作区关注</label>}
                        <Button size="sm" variant="secondary" type="submit" disabled={busy}>保存挂心事项</Button>
                      </form>
                    )}
                    {snapshot.intentions?.length ? snapshot.intentions.map((item) => (
                      <article key={item.intention_id} aria-label={item.title} className="space-y-1 rounded-lg border border-[var(--border-subtle)] p-3">
                        <div className="flex items-start justify-between gap-2">
                          <h3 className="break-words text-sm font-semibold">{item.title}</h3>
                          <Button size="xs" variant="ghost" disabled={busy} aria-label={`移除 ${item.title}`}
                            onClick={() => void mutate(`/api/proactive/watchlist/${item.intention_id}${sessionQuery}`, undefined, "DELETE")}>移除</Button>
                        </div>
                        <p className="break-words text-xs text-[var(--fg-secondary)]">{item.condition_summary}</p>
                        <p className="break-words text-xs text-[var(--fg-muted)]">{item.trigger_cues.join("、")}</p>
                        <p className="text-xs text-[var(--fg-muted)]">
                          {item.session_id ? "当前会话" : "工作区"} · {item.status === "active" ? (item.expires_at ? `${formatTime(item.expires_at)} 到期` : "关注中") : item.status === "resolved" ? "已解决" : "已到期"}
                        </p>
                      </article>
                    )) : <p className="text-sm text-[var(--fg-muted)]">暂无挂心事项。</p>}
                  </section>
                )}
              </>
            )}
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
