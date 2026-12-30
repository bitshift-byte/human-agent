import { useEffect, useRef, useState } from "react";
import { Check, Loader2, Plus } from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";

import { AcceptanceReceipt, CheckPlan, type Audit, type Requirements } from "./AcceptanceReceipt";

const states = { active: "待推进", running: "执行中", blocked: "需处理", paused: "已暂停", completed: "已完成", cancelled: "已终止" };
const stages = { ready: "待执行", running: "执行中", blocked: "受阻", review: "待验收", done: "已完成" };
type Step = { requirements?: Requirements; audit?: Audit; instruction: string; acceptance: string; artifact: string; contains: string; status: keyof typeof stages; evidence: string; attempts: number };
type Budget = Partial<Record<"calls"|"tokens"|"seconds"|"cents", number>>;
type Goal = {
  budget: Budget; semantic_review?: boolean;
  impact?: { min_calls:number; redo: number[]; reuse: number[]; reasons: string[]; blocked: string[]; digest: string };
  usage?: { calls:number; tokens:number; held:number; unknown:number; elapsed_ms:number; cost_micros:number|null };
  goal_id: string; title: string; status: keyof typeof states; steps: Step[]; revision: number; history: string[];
  allow_repair?: boolean; auto: boolean; source: "model" | "manual" | "offline";
};
type Snapshot = { generation:string; goals: Goal[]; repair_available: boolean };
type Change = (action: string, goal?: Goal, extra?: Record<string, unknown>) => Promise<boolean>;
const field = "w-full resize-y rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2.5 text-[13px] leading-relaxed text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)]";

function BudgetFields({goal, disabled}: {goal?:Goal; disabled:boolean}) {
  return <details className="space-y-2">
    <summary className="cursor-pointer text-[var(--fg-primary)]">模型预算与内容验收</summary>
    <p>留空不限，填 0 禁止调用。Token 和费用上限需要模型服务保证单次用量上界。限制费用还需配置价格。</p>
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
      {(["calls","seconds","tokens","cents"] as const).map((key,i) => <label key={key}>
        {["调用次数","模型秒数","Token","费用（分）"][i]}
        <input className={field} name={key} type="number" min={0} max={100000000} step={1}
          placeholder="不限" disabled={disabled} defaultValue={goal?.budget?.[key]} />
      </label>)}
    </div>
    <label className="block"><input name="semantic" type="checkbox" defaultChecked={goal?.semantic_review}
      disabled={disabled} /> 将本步原文和草稿交给当前模型独立复核。未勾选或证据不足时，等待人工验收。</label>
    {goal && <Button type="submit" size="xs" disabled={disabled}>保存预算与复核设置</Button>}
  </details>;
}
function settings(form: HTMLFormElement) {
  const data = new FormData(form);
  const budget: Budget = {};
  for (const key of ["calls","seconds","tokens","cents"] as const) {
    if (data.get(key)) budget[key] = Number(data.get(key));
  }
  return { budget, semantic_review: data.has("semantic") };
}

function GoalCard({ goal, change, busy, repairAvailable }: {
  goal: Goal; change: Change; busy: boolean; repairAvailable: boolean;
}) {
  const [allowRepair, setAllowRepair] = useState(false);
  const [editing, setEditing] = useState(false);
  const [note, setNote] = useState("");
  const [confirm, setConfirm] = useState("");
  const current = goal.steps.find(s => s.status !== "done");
  const complete = goal.steps.filter(s => s.status === "done").length;
  const status = goal.status;
  const closed = status === "cancelled" || status === "completed";
  const canRepair = !!goal.semantic_review && repairAvailable && goal.steps.some(s => s.status !== "done" && (s.requirements?.kind === "card" || s.requirements?.repairable));
  const run = (action: string) => {
    setConfirm("");
    const start = action === "run" || action === "run_all";
    void change(action, goal, start ? { allow_repair: canRepair && allowRepair } : undefined);
  };
  return (
    <article className="space-y-3 break-words rounded-xl border border-[var(--border-subtle)] p-4">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={closed ? (status === "completed" ? "ok" : "neutral") : status === "blocked" ? "warn" : "neural"}>
          {current?.status === "review" && status === "blocked" ? "待验收" : states[status]}
        </Badge>
        <span className="text-xs tabular-nums">{complete} / {goal.steps.length} 步</span>
        {goal.source === "offline" && <span>未连接模型，按输入逐行拆分</span>}
        {goal.auto && <span>自动推进中</span>}
      </div>
      <h3 className="whitespace-pre-line text-sm font-semibold leading-relaxed text-[var(--fg-primary)]">{goal.title}</h3>
      <ol className="space-y-3">
        {goal.steps.map((step, i) => (
          <li key={i} className="flex gap-2.5">
            <span className={"mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full text-[11px] tabular-nums " +
              (step === current && !closed ? "bg-[var(--accent-primary)] text-[var(--accent-primary-fg)]" : "bg-[var(--bg-hover)]")}>
              {step.status === "done" ? <Check className="h-3.5 w-3.5" aria-hidden /> : i + 1}
            </span>
            <div className="min-w-0 space-y-1">
              <p className="text-[13px] text-[var(--fg-primary)]">
                <span className="mr-2 font-medium">{stages[step.status]}</span>{step.instruction}
              </p>
              <p>验收要求 · {step.acceptance}</p>
              {step.requirements?.kind ? <CheckPlan spec={step.requirements} path={step.artifact} /> :
                step.artifact && <p>{step.contains
                ? <>请人工核对 {step.artifact} 的首两行是否包含「{step.contains}」</>
                : <>生成文件 {step.artifact}，请手动验收</>}</p>}
              <AcceptanceReceipt audit={step.audit} />
              {step.evidence && <p className="font-medium text-[var(--fg-primary)]">{step.evidence}</p>}
            </div>
          </li>
        ))}
      </ol>
      {goal.usage && <div className="space-y-1 tabular-nums">
        <p>模型调用 {goal.usage.calls}{goal.budget?.calls != null && " / "+goal.budget.calls} 次 · {(goal.usage.elapsed_ms/1000).toFixed(1)} 秒 · 已结算 {goal.usage.tokens} Token</p>
        <p>预留 {goal.usage.held} Token · 用量未知 {goal.usage.unknown} 次 · {goal.usage.cost_micros == null ? "费用待核" : "¥"+(goal.usage.cost_micros / 1e6).toFixed(6)}</p>
        {goal.semantic_review && <p>已选择独立语义复核</p>}
      </div>}
      {status !== "cancelled" && status !== "running" && status !== "paused" && <form onSubmit={e => {
        e.preventDefault(); void change("budget",goal,settings(e.currentTarget));
      }}><BudgetFields goal={goal} disabled={busy}/></form>}
      {status !== "running" && status !== "paused" && status !== "cancelled" &&
        <Button size="xs" disabled={busy} onClick={() => run("preview_plan")}>检查材料变化</Button>}
      {goal.impact?.digest && <div role="status" className="space-y-1 rounded-lg bg-[var(--bg-hover)] p-3">
        <p>需重做的步骤 · {goal.impact.redo.join("、") || "无"}</p>
        {!!goal.impact.redo.length && <p>预计至少需要 {goal.impact.min_calls} 次模型调用，专员执行和复核另计。</p>}
        <p>可保留的步骤 · {goal.impact.reuse.join("、") || "无"}</p>
        {[...goal.impact.reasons,...goal.impact.blocked].map((line,i) => <p key={i}>{line}</p>)}
        {!!goal.impact.redo.length && !goal.impact.blocked.length &&
          <Button disabled={busy} size="xs" onClick={() => void change("refresh_plan",goal,{preview:goal.impact?.digest})}>确认更新计划，暂不执行</Button>}
      </div>}
      {!closed && <div className="space-y-2 border-t border-[var(--border-subtle)] pt-3">
        {status === "running" ? <>
          <p role="status">请回到对话查看任务进度和处理审批。停止自动推进后，当前步骤仍会继续。</p>
          {goal.allow_repair && <Button size="xs" disabled={busy} onClick={() => run("stop_repair")}>停止纠错和后续推进</Button>}
          {goal.auto && <Button size="xs" disabled={busy} onClick={() => run("stop_auto")}>停止自动推进</Button>}
        </> : <>
          {canRepair && status !== "paused" && <div className="space-y-1.5">
            <label className="flex cursor-pointer items-center gap-2 text-[13px] font-medium text-[var(--fg-primary)]">
              <input type="checkbox" checked={allowRepair} disabled={busy} onChange={e => setAllowRepair(e.target.checked)} />
              允许在临时副本中自动纠错
            </label>
            <p>每次只修订有原文依据的一行，再由独立上下文复核。通过后发布，每步最多两次，整个目标最多三次。</p>
          </div>}
          <div className="flex flex-wrap gap-2">
            {status === "paused" ? <Button size="xs" disabled={busy} onClick={() => run("resume")}>恢复目标</Button> : <>
              {current?.status === "review" &&
                <Button size="xs" variant="primary" disabled={busy} onClick={() => run("accept")}>确认本步完成</Button>}
              <Button size="xs" variant={current?.status === "review" ? "secondary" : "primary"} disabled={busy}
                onClick={() => run("run")}>{current?.attempts ? "重试本步" : "执行下一步"}</Button>
              {current?.status === "ready" && complete + 1 < goal.steps.length &&
                <Button size="xs" disabled={busy} onClick={() => setConfirm("run_all")}>自动推进</Button>}
              <Button size="xs" variant="ghost" disabled={busy} onClick={() => { setConfirm(""); setEditing(!editing); }}>调整计划</Button>
              <Button size="xs" variant="ghost" disabled={busy} onClick={() => run("pause")}>暂停</Button>
            </>}
            <Button size="xs" variant="ghost" disabled={busy} onClick={() => setConfirm("cancel")}>终止</Button>
          </div>
          {confirm && <div className="space-y-2 rounded-lg bg-[var(--bg-hover)] p-3">
            <p>{confirm === "cancel" ? "终止后无法继续执行，历史结果仍会保留。" :
              "确认逐步执行上方剩余计划？每步按所列要求核对。缺少证据、需要审批或对话有新任务时会停下，其他质量要求请自行复核。"}</p>
            <div className="flex gap-2">
              <Button size="xs" variant={confirm === "cancel" ? "danger" : "primary"} disabled={busy} onClick={() => run(confirm)}>
                {confirm === "cancel" ? "确认终止" : "确认并开始"}
              </Button>
              <Button size="xs" disabled={busy} onClick={() => setConfirm("")}>返回</Button>
            </div>
          </div>}
          {editing && status !== "paused" && <form className="space-y-2" onSubmit={async e => {
            e.preventDefault();
            if (await change("replan", goal, { note })) { setEditing(false); setNote(""); }
          }}>
            <textarea disabled={busy} aria-label="调整要求" className={field} value={note} onChange={e => setNote(e.target.value)}
              maxLength={600} placeholder="补充材料、调整方向或说明受阻原因，已完成步骤会保留。" />
            <Button size="xs" type="submit" disabled={busy}>重新规划剩余步骤</Button>
          </form>}
        </>}
      </div>}
      <details><summary className="cursor-pointer">进度记录</summary>
        <ol className="mt-2 list-decimal space-y-1 pl-5">{goal.history.map((item, i) => <li key={i}>{item}</li>)}</ol>
      </details>
    </article>
  );
}

export function GoalBoard({ sessionId }: { sessionId:string }) {
  return <ScopedBoard key={sessionId} sessionId={sessionId} />;
}
function ScopedBoard({ sessionId }: { sessionId: string }) {
  const sessionVersion = useRef("");
  const pendingAction = useRef({ body:"", key:"" });
  const url = "/api/goals?" + new URLSearchParams({ session_id: sessionId });
  const [repairAvailable, setRepairAvailable] = useState(false);
  const [goals, setGoals] = useState<Goal[]>();
  const [title, setTitle] = useState("");
  const [manual, setManual] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [revision, refresh] = useState(0);
  const generation = useRef(0);
  const running = goals?.some(g => g.status === "running");
  useEffect(() => {
    if (busy) return;
    const controller = new AbortController();
    const { signal } = controller;
    const version = ++generation.current;
    let timer: number;
    async function load() {
      try {
        const data = await fetchJson<Snapshot>(url, { signal });
        if (!signal.aborted && version === generation.current) { sessionVersion.current=data.generation; setGoals(old => data.goals.map(g => ({...g, impact: old?.find(item => item.goal_id === g.goal_id && item.revision === g.revision)?.impact}))); setRepairAvailable(data.repair_available); setLoadError(""); }
      } catch {
        if (!signal.aborted) setLoadError("目标读取失败，请刷新重试。");
      }
      if (running && !signal.aborted) timer = window.setTimeout(load, 1800);
    }
    void load();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [url, revision, running, busy]);

  const change: Change = async (action, goal, extra) => {
    generation.current += 1;
    setBusy(true);
    setError("");
    try {
      const request={ action, goal_id: goal?.goal_id, revision: goal?.revision, generation:sessionVersion.current, ...extra };
      const body=JSON.stringify(request);
      if (body!==pendingAction.current.body) pendingAction.current={body,key:crypto.randomUUID()};
      const response = await fetchJson<Snapshot>(url, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...request, operation:pendingAction.current.key }),
      });
      pendingAction.current.body="";
      setGoals(response.goals);
      setRepairAvailable(response.repair_available);
      return true;
    } catch (e) {
      if (action === "refresh_plan") setGoals(old => old?.map(g => ({...g, impact:undefined})));
      setError(e instanceof Error ? e.message : "操作失败，请刷新后重试。");
      return false;
    } finally {
      setBusy(false);
    }
  };
  return (
    <section aria-label="长期目标" className="space-y-4 text-xs leading-relaxed text-[var(--fg-secondary)]">
      <form className="space-y-2" onSubmit={async e => {
        e.preventDefault();
        const lines = manual.split("\n").map(s => s.trim()).filter(Boolean);
        if (lines.some(line => line.split("|").length > 3)) { setError("每步最多用两个竖线分隔指令、输出路径和验收要求。"); return; }
        const steps = lines.length ? lines.map(line => {
          const [instruction, artifact = "", acceptance] = line.split("|").map(s => s.trim());
          return { instruction, artifact, contains:"", acceptance: acceptance || "核对本步结果并确认完成" };
        }) : undefined;
        const form = e.currentTarget;
        if (await change("create", undefined, { title, steps, ...settings(form) })) { form.reset(); setTitle(""); setManual(""); }
      }}>
        <label className="block text-[13px] font-medium text-[var(--fg-primary)]" htmlFor="goal-title">希望持续推进什么？</label>
        <textarea id="goal-title" disabled={busy || running} rows={3} maxLength={500} className={field} value={title} onChange={e => setTitle(e.target.value)}
          placeholder="例如，分别从两份活动记录中提取日期，生成两张活动卡片，再整理成一份简报。" />
        <details><summary className="cursor-pointer">手动指定步骤（可选）</summary>
          <textarea aria-label="自定步骤" disabled={busy || running} className={field + " mt-2"} rows={3} value={manual} onChange={e => setManual(e.target.value)}
            placeholder="每行一步，最多 8 步。可写成 指令 | 输出路径 | 验收要求" />
        </details>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <BudgetFields disabled={busy || !!running}/>
          <span>确认计划后执行。默认由你验收内容。</span>
          <Button type="submit" size="sm" variant="primary" disabled={!goals || busy || running || !title.trim()}>
            {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plus className="h-3.5 w-3.5" />}
            {manual.trim() ? "保存计划" : "生成计划"}
          </Button>
        </div>
      </form>
      <div className="flex items-center justify-between border-t border-[var(--border-subtle)] pt-3">
        <h3 className="font-medium text-[var(--fg-primary)]">本对话的目标{goals && " · " + goals.length}</h3>
        <Button size="xs" variant="ghost" disabled={busy} onClick={() => { setError(""); pendingAction.current.body=""; setGoals(old => old?.map(g => ({...g, impact:undefined}))); refresh(n => n + 1); }}>刷新</Button>
      </div>
      {(error || loadError) && <p role="alert" className="text-[var(--status-danger)]">{error || loadError}</p>}
      {!goals && !error && !loadError && <p role="status">正在读取目标…</p>}
      {goals?.length === 0 && <p>还没有目标。给出材料、产物和验收条件，计划会更具体。</p>}
      {goals?.map(g => <GoalCard key={g.goal_id + g.revision} goal={g} change={change} repairAvailable={repairAvailable} busy={busy || (!!running && g.status !== "running")} />)}
    </section>
  );
}
