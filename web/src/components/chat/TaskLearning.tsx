import { useEffect, useState } from "react";
import { ThumbsDown, ThumbsUp } from "lucide-react";
import { Button } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";

import { AcceptanceReceipt, DecisionEvidence, type Audit, type Match, type Risk } from "./AcceptanceReceipt";

interface FeedbackResponse {
  ok: boolean;
  polarity: "positive" | "negative";
  outcome: "accepted" | "corrected";
  updated_habits: Array<{ task_id: string; habit_id: string }>;
}

export function TaskFeedbackButtons({
  session,
  request,
  taskId,
  compact = false,
  onSubmitted,
}: {
  session: string;
  request: string;
  taskId: string;
  compact?: boolean;
  onSubmitted?: (polarity: "positive" | "negative") => void;
}) {
  const pushToast = useNeuralStore((s) => s.pushToast);
  const [submitting, setSubmitting] = useState(false);
  const [sent, setSent] = useState<"positive" | "negative" | null>(null);
  const [error, setError] = useState("");

  async function submit(polarity: "positive" | "negative") {
    if (submitting || sent === polarity) return;
    setSubmitting(true);
    setError("");
    try {
      await fetchJson<FeedbackResponse>("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          session_id: session,
          request_id: request,
          task_id: taskId,
          polarity,
        }),
      });
      setSent(polarity);
      pushToast(polarity === "positive" ? "已记录点赞反馈" : "已记录待改进反馈", "ok");
      onSubmitted?.(polarity);
    } catch (failure) {
      const message = failure instanceof Error ? failure.message : "反馈提交失败，请重试。";
      if (compact) pushToast(message, "danger");
      else setError(message);
    } finally {
      setSubmitting(false);
    }
  }

  if (compact) {
    const iconBtn = (active: boolean, activeClass: string) =>
      cn(
        "grid size-7 cursor-pointer place-items-center rounded-full text-[var(--fg-muted)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)] disabled:cursor-default",
        active && activeClass
      );
    return (
      <span className="inline-flex items-center" role="group" aria-label="任务结果反馈">
        <button
          type="button"
          disabled={submitting}
          aria-pressed={sent === "positive"}
          aria-label="结果满意"
          title="有用"
          onClick={() => void submit("positive")}
          className={iconBtn(sent === "positive", "text-[var(--status-ok)] hover:text-[var(--status-ok)]")}
        >
          <ThumbsUp className="size-3.5" aria-hidden="true" />
        </button>
        <button
          type="button"
          disabled={submitting}
          aria-pressed={sent === "negative"}
          aria-label="需要改进"
          title="待改进"
          onClick={() => void submit("negative")}
          className={iconBtn(sent === "negative", "text-[var(--status-warn)] hover:text-[var(--status-warn)]")}
        >
          <ThumbsDown className="size-3.5" aria-hidden="true" />
        </button>
      </span>
    );
  }

  return (
    <div className="inline-flex flex-wrap items-center gap-1" role="group" aria-label="任务结果反馈">
      <Button
        type="button"
        variant={sent === "positive" ? "secondary" : "ghost"}
        size="xs"
        disabled={submitting}
        aria-pressed={sent === "positive"}
        aria-label="结果满意"
        title="点赞本次任务结果，强化相关经验"
        onClick={() => void submit("positive")}
        className={cn(sent === "positive" && "text-[var(--status-ok-ink)]")}
      >
        <ThumbsUp className="size-3" aria-hidden="true" />
        <span>{sent === "positive" ? "已赞" : "有用"}</span>
      </Button>
      <Button
        type="button"
        variant={sent === "negative" ? "secondary" : "ghost"}
        size="xs"
        disabled={submitting}
        aria-pressed={sent === "negative"}
        aria-label="需要改进"
        title="点踩本次任务结果，标记相关经验待纠正"
        onClick={() => void submit("negative")}
        className={cn(sent === "negative" && "text-[var(--status-warn-ink)]")}
      >
        <ThumbsDown className="size-3" aria-hidden="true" />
        <span>{sent === "negative" ? "已标" : "待改进"}</span>
      </Button>
      {error && (
        <span role="alert" className="text-[11px] text-[var(--status-danger)]">
          {error}
        </span>
      )}
    </div>
  );
}

interface Habit {
  habit_id: string;
  title: string;
  summary: string;
  met: number;
  violated: number;
  accepted: number;
  corrected: number;
  reviewable: boolean;
  last_outcome: "" | "accepted" | "corrected";
  last_verdict: "met" | "violated" | "unknown" | "not_applicable";
  status: "active" | "demoted" | "disabled" | "trial" | "protected";
}

interface Candidate {
  organ_id: string;
  name: string;
  successes: number;
  samples: number;
  corrections: number;
  reworks: number;
  mean_duration_ms: number | null;
  mean_steps: number | null;
}

type Scope = "session"|"project";
type Rule = { scope: Scope; id: string; state:"active"|"paused"; unit:string };
interface Snapshot {
  report?: { generation:string; rules:Rule[]; suggestion:string; error:string };
  acceptance?: Audit;
  skill_match?: Match;
  routing: {
    risk_profile?: Risk[]; reason?: string; organ_id?: string; candidates?: Candidate[];
    intuition_item_ids?: string[]; intuition_chars?: number; intuition_prompt?: string;
  };
  habits: Habit[];
}

const reasons: Record<string, string> = {
  locked: "保留指定专员或原有执行范围",
  no_eligible_alternative: "没有其他匹配且权限相容的专员",
  insufficient_history: "同类任务记录不足，保留初选",
  original_preferred: "其他专员的历史表现没有明显优势",
  history_unavailable: "暂时无法读取历史记录，保留初选",
  higher_score: "根据同类任务的成功率、返工、耗时和步骤调整了派单",
};
const verdicts = { met: "文件符合", violated: "文件不符合", unknown: "未能自动核对", not_applicable: "本次不适用" };
const statuses = { active: "优先复用", demoted: "降低优先级", disabled: "暂停复用", trial: "试用中", protected: "保留原规则" };

export function TaskLearning({ session, request, root, completed }: {
  session: string; request: string; root: string; completed: boolean;
}) {
  const url = "/api/learning?" + new URLSearchParams({ session_id: session, request_id: request, task_id: root });
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setError("");
    void fetchJson<Snapshot>(url, { signal })
      .then((reply) => { if (!signal.aborted) setSnapshot(reply); })
      .catch(() => { if (!signal.aborted) setError("学习记录暂时无法读取。"); });
    return () => controller.abort();
  }, [url, revision, completed]);

  async function review(habit: Habit, outcome: "accepted" | "corrected") {
    setSaving(true);
    setError("");
    try {
      setSnapshot(await fetchJson<Snapshot>(url, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ habit_id: habit.habit_id, outcome }),
      }));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "反馈未保存，请刷新记录。");
    } finally {
      setSaving(false);
    }
  }

  const [scope,setScope] = useState<Scope>("session");
  const [notice,setNotice] = useState("");
  const report = snapshot?.report;
  const [round,setRound] = useState(() => crypto.randomUUID());
  const [fields,setFields] = useState<string[]>([]);
  async function feedback(action:string, unit="", visibility=scope) {
    if (!report || !snapshot?.acceptance?.artifact_digest) return;
    const prior = report.rules.find(r=>r.scope===visibility)?.id || "";
    const operation = action==="correction" ? round : crypto.randomUUID();
    setSaving(true); setError(""); setNotice("");
    try {
      const actions = action==="correction" ? fields : [action];
      for (const name of actions) {
        const next = await fetchJson<Snapshot>(url,{method:"POST",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({action:name,unit,scope:visibility,prior,operation:operation+"_"+name,round_id:operation,
            digest:snapshot.acceptance.artifact_digest,generation:report.generation})});
        setSnapshot(next);
      }
      if (action==="correction") { setFields([]); setRound(crypto.randomUUID()); }
      setNotice(action==="compare" ? "已记录等值单位修改，保留你的文件。" :
        action==="correction" ? "已撤回本次成绩。请在对话中补充正确依据。" : "月报偏好已更新。");
    } catch(e) { setError(e instanceof Error ? e.message : "反馈未保存"); }
    finally { setSaving(false); }
  }
  const route = snapshot?.routing;
  if (!error && !route?.reason && !snapshot?.habits.length && !snapshot?.acceptance?.outcome
    && !route?.risk_profile?.length && !snapshot?.skill_match?.decision) return null;
  return (
    <section aria-label="任务经验与派单" className="min-w-0 space-y-3 break-words pt-1 text-xs leading-relaxed text-[var(--fg-secondary)]">
      <AcceptanceReceipt audit={snapshot?.acceptance} />
      {report && completed && <details className="space-y-2.5 rounded-2xl bg-[var(--bg-recessed)] px-3.5 py-2.5">
        <summary className="cursor-pointer font-medium text-[var(--fg-primary)]">纠正这一处或保存月报偏好</summary>
        <p className="text-[var(--fg-muted)]">提交纠正后撤回原成绩，同一轮可选多项。只记错误类别，不保存数值。</p>
        <div className="flex flex-wrap items-center gap-1.5">
          {Object.entries({region:"地区",amount:"金额",period:"期间"}).map(([action,name])=> {
            const active = fields.includes(action);
            return (
              <button
                key={action}
                type="button"
                disabled={saving}
                aria-pressed={active}
                onClick={() => setFields(active ? fields.filter(f => f !== action) : [...fields, action])}
                className={cn(
                  "cursor-pointer rounded-full px-3 py-1 text-xs transition-colors",
                  active
                    ? "bg-[var(--accent-neural-soft)] font-medium text-[var(--accent-neural-ink)]"
                    : "bg-[var(--bg-elevated)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                )}
              >
                {name}有误
              </button>
            );
          })}
          <Button size="xs" disabled={saving||!fields.length} onClick={()=>void feedback("correction")}>提交纠正</Button>
          <Button size="xs" variant="ghost" disabled={saving} onClick={()=>void feedback("compare")}>比较我的修改</Button>
        </div>
        <p className="text-[var(--fg-muted)]">比较同一文件中单个金额的等值单位修改。三个独立任务有相同改动后才建议保留。</p>
        {report.suggestion && <p>建议销售月报用{report.suggestion}，确认后生效。</p>}
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[var(--fg-muted)]">后续适用范围</span>
          <div className="inline-flex rounded-full bg-[var(--bg-elevated)] p-0.5" role="group" aria-label="后续销售月报适用范围">
            {([["session", "仅本对话"], ["project", "本项目"]] as const).map(([val, label]) => (
              <button
                key={val}
                type="button"
                aria-pressed={scope === val}
                onClick={() => setScope(val)}
                className={cn(
                  "cursor-pointer rounded-full px-2.5 py-0.5 text-[11px] transition-colors",
                  scope === val
                    ? "bg-[var(--bg-segment)] font-medium text-[var(--fg-primary)] shadow-2xs"
                    : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                )}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
        <div className="flex flex-wrap gap-1.5">{["万元","元"].map(unit=>
          <Button key={unit} size="xs" disabled={saving} onClick={()=>void feedback("remember",unit)}>确认用{unit}</Button>)}</div>
        {report.rules.map(r=><div key={r.id} className="flex flex-wrap items-center gap-2">
          <span>{r.scope==="project"?"项目":"对话"} · {r.unit} · {r.state==="active"?"已启用":"已暂停"}</span>
          <Button size="xs" disabled={saving} onClick={()=>void feedback(r.state==="active"?"pause":"resume","",r.scope)}>
            {r.state==="active"?"暂停":"恢复"}</Button>
          <Button size="xs" variant="ghost" disabled={saving} onClick={()=>void feedback("revoke","",r.scope)}>撤回偏好</Button>
        </div>)}
        {notice && <p role="status">{notice}</p>}
      </details>}
      <DecisionEvidence risks={route?.risk_profile} match={snapshot?.skill_match} />
      {(!!route?.intuition_item_ids?.length || !!route?.intuition_prompt) && (
        <details>
          <summary className="cursor-pointer font-medium text-[var(--fg-primary)] tabular-nums">
            事前直觉 · 命中 {route.intuition_item_ids?.length ?? 0} 条经验
            {route.intuition_chars != null && `（${route.intuition_chars} 字符）`}
          </summary>
          {route.intuition_prompt && (
            <pre className="mt-1.5 whitespace-pre-wrap break-words rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2.5 py-2 font-mono text-[11px] leading-relaxed text-[var(--fg-primary)]">
              {route.intuition_prompt}
            </pre>
          )}
          {!!route.intuition_item_ids?.length && (
            <p className="mt-1.5 break-all text-[11px] text-[var(--fg-muted)]">
              依据编号：{route.intuition_item_ids.join("、")}
            </p>
          )}
        </details>
      )}
      {route?.reason && (
        <details>
          <summary className="cursor-pointer font-medium text-[var(--fg-primary)]">派单依据 · {reasons[route.reason] ?? "按任务要求派单"}</summary>
          <p className="mt-2">只比较可执行同类任务的专员。双方各有至少 3 条记录才考虑改派，每位最多统计最近 32 条。</p>
          {route.candidates?.map((row) => (
            <div key={row.organ_id} className="mt-2 border-l-2 border-[var(--border-subtle)] pl-2 tabular-nums">
              <div className="font-medium text-[var(--fg-primary)]">{row.name}{row.organ_id === route.organ_id && " · 本次初派"}</div>
              {row.samples ? <p>成功 {row.successes}/{row.samples} · 返工 {row.reworks} 次 · 纠正 {row.corrections} 次
                {row.mean_duration_ms != null && ` · 平均 ${(row.mean_duration_ms / 1000).toFixed(1)} 秒`}
                {row.mean_steps != null && ` · 平均 ${row.mean_steps.toFixed(1)} 步`}</p> : <p>暂无可核验记录</p>}
            </div>
          ))}
        </details>
      )}
      {!!snapshot?.habits.length && (
        <div className="space-y-2">
          <h3 className="font-semibold text-[var(--fg-primary)]">本次采用的经验</h3>
          <p>反馈仅针对这一条规则。每项任务可评一次，明确指定的偏好会保留。</p>
          {snapshot.habits.map((habit) => (
            <div key={habit.habit_id} className="space-y-1.5 rounded-lg border border-[var(--border-subtle)] px-3 py-2.5">
              <p className="font-medium text-[var(--fg-primary)]">{habit.summary || habit.title}</p>
              <p>{verdicts[habit.last_verdict]} · {statuses[habit.status]}</p>
              <p className="tabular-nums">本项目累计符合 {habit.met} 次，不符合 {habit.violated} 次，认可 {habit.accepted} 次，纠正 {habit.corrected} 次</p>
              {completed && habit.reviewable && (
                <div className="flex flex-wrap gap-2">
                  <Button type="button" size="xs" variant="secondary" disabled={saving} onClick={() => void review(habit, "accepted")}>这条有用</Button>
                  <Button type="button" size="xs" variant="ghost" disabled={saving} onClick={() => void review(habit, "corrected")}>这条需要纠正</Button>
                </div>
              )}
              {habit.last_outcome && <p role="status" className="text-[var(--accent-primary)]">{habit.last_outcome === "accepted" ? "已记录认可" : "已记录纠正"}</p>}
            </div>
          ))}
        </div>
      )}
      {error && <div role="alert">{error} <Button type="button" variant="ghost" size="xs" onClick={() => setRevision((value) => value + 1)}>刷新记录</Button></div>}
    </section>
  );
}
