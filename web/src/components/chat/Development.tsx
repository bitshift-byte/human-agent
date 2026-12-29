import { useState } from "react";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import type { ExtendedView } from "./DecisionTools";

type Save = (action: string, data: Record<string, unknown>) => Promise<boolean>;
type Switch = "learning" | "planning" | "team" | "adaptive";
type Policy = Record<Switch, boolean> & { disabled:string[] };
type Link = { id: string; goal_id: string; snapshot_id: string; plan_revision: number; status: string };
type Method = {
  id: string; metric: string; hint: string; support: number; status: string; transfer_from: string;
  scores: { passed: number; local:number; retained: number; refused: number }; due: number;
};
type Trial = Link & {
  method_version: string; preview_id: string; digest: string; max_uses: number; valid_days: number;
  remaining: number; expires?: number; approve_by: number; uses: { status: string }[]; reason?: string;
};
type Evaluation = { samples: number; probability: number | null; brier: number | null };
export type PlanDetails = {
  roles?: string[];
  allow_simulation?: boolean;
  dispatch_forecast?: Record<"first_pass"|"timeout"|"rework", Evaluation> & {group:{specialist:string}};
  forecast?: Record<"first_pass"|"timeout"|"rework", Evaluation>;
  hierarchy?: { tactics: { keep: number[]; redo: number[]; paused: boolean } };
  resources?: { enforced:boolean; optional_calls: number; blocked: string; cost_confirmed: boolean; held: number;
    remaining: Record<string,number|null>; reserved: Record<string,number|null> };
  method_check?: { metric: string; status: string };
};
export type DevelopmentState = {
  policy: Policy; methods: Method[]; method_trials: Trial[]; permits: { grant_id: string }[];
  world: { merged?: number; conflicts?: number; changes?: { metrics:string[]; affected_steps:number[] }[] };
  simulations: { id:string; preview_id:string; selected:string; status:string; reason:string; actual?:string; outcome?:string;
    paths:{ action:string; label:string; cost_seconds:number; score:number|null }[] }[];
  lessons: { id:string; metric:string; night:string; status:string; evaluated?:number }[];
  cleanups: {id:string; detail:string}[];
};

const flags = {
  planning: "分层预演与自动设计实验",
  team: "按证据选择复核角色",
  adaptive: "为必要核验预留预算",
  learning: "从单独授权的指标表练习方法",
};
const capabilities = {
  skills:"本地方法发现与试用", experiments:"自动实验", forecast:"同类预测", curriculum:"间隔复测",
  memory:"等价观察合并", world:"双时间与影响分析", simulation:"模拟备选行动", hierarchy:"分层计划",
  evolution:"版本试用", transfer:"跨域迁移",
};
const states: Record<string,string> = {
  active:"试用中", shadow:"待申请", pending:"待确认", stopped:"已停止", forecast:"预测",
  stale:"已失效", observed:"已有回执", verified:"两版一致", mismatch:"金额或数值不符",
  failed:"核验失败", passed:"已通过", paused:"暂停", deferred:"等待空闲", blocked:"受阻",
};
const names:Record<string,string> = { amount:"金额", duration:"时长", weight:"重量" };
const card = "space-y-2 rounded-lg border border-[var(--border-subtle)] p-3";
const field = "min-w-0 rounded border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-1";
const metrics = { first_pass:"首稿通过", rework:"返工", timeout:"超时" };
const budgets: Record<string,string> = {calls:"调用",seconds:"秒",tokens:"Token",cents:"分"};
const bind = (p:Link) => ({goal_id:p.goal_id,plan_revision:p.plan_revision,snapshot_id:p.snapshot_id,preview_id:p.id});

export function Forecast({p,save}:{p:Link & PlanDetails; save:Save}) {
  const f=p.dispatch_forecast??p.forecast, r=p.resources, h=p.hierarchy?.tactics;
  if(!f||!r) return null;
  return <div className="space-y-2 rounded-lg bg-[var(--bg-hover)] p-2">
    <p className="font-medium text-[var(--fg-primary)]">同类任务预测{p.dispatch_forecast&&" · 派发时 "+p.dispatch_forecast.group.specialist}</p>
    {(Object.keys(metrics) as (keyof typeof metrics)[]).map(key=><p key={key}>
      {metrics[key]} · {f[key].probability==null?"暂不估计":Math.round(100*f[key].probability!)+"%"}
      {" · "}{f[key].samples} 条记录{f[key].brier!=null&&" · Brier "+f[key].brier!.toFixed(3)}
    </p>)}
    {r.enforced?<p>可选复核上限 {r.optional_calls} 次。{r.blocked||(!r.cost_confirmed?"费用未核清。":"")}</p>:
      <p>当前只展示预算估算。复核沿用固定三角色，仍受目标硬上限约束。</p>}
    {Object.entries(r.remaining).map(([k,v])=><p key={k}>{budgets[k]} · 剩余 {v??"未知"}，必要核验{r.enforced?"预留":"估算"} {r.reserved[k]??"未知"}</p>)}
    {h&&<p>沿用步骤 {h.keep.join("、")||"无"} · 重算步骤 {h.redo.join("、")||"无"}{h.paused&&" · 暂停"}</p>}
    {p.method_check&&<p>只读核对 · {names[p.method_check.metric]} · {states[p.method_check.status]}</p>}
    {p.status==="pending"&&p.allow_simulation&&<Button size="xs" variant="ghost" onClick={()=>void save("simulate_plan",bind(p))}>模拟备选行动</Button>}
  </div>;
}

function History({query}:{query:string}) {
  const [text,setText]=useState("");
  return <form className="space-y-2" onSubmit={async e=>{
    e.preventDefault();
    const data=new FormData(e.currentTarget);
    const time=(k:string)=>Math.floor(new Date(String(data.get(k))).getTime()/1000);
    try {
      const response=await fetchJson<{facts:{subject:string;metric:string;value:number;unit:string}[]}>(
        "/api/decisions"+query+"&valid_at="+time("valid")+"&as_of="+time("known"));
      setText(response.facts.map(f=>f.subject+" "+f.metric+" "+f.value+" "+f.unit).join(" · ")||"没有符合时间和当前权限的记录。");
    } catch {setText("请检查时间与当前授权。");}
  }}>
    <label className="block">业务时点 <input className={field} name="valid" type="datetime-local" step="1" required/></label>
    <label className="block">当时已知 <input className={field} name="known" type="datetime-local" step="1" required/></label>
    <Button type="submit" size="xs" variant="ghost">按两个时点查询</Button>
    {text&&<p role="status">{text}</p>}
  </form>;
}

type Props = {
  view: ExtendedView & { facts:{id:string;state:string}[]; development:DevelopmentState; training:boolean; previews:Link[] };
  save: Save; goal?: string; query:string;
};
export function Development({view,save,goal,query}:Props) {
  const [confirmStopLearning,setConfirmStopLearning]=useState(false);
  const d=view.development, policy=d.policy;
  const p=view.previews.find(row=>row.status==="pending"&&row.goal_id===goal);
  const skill=view.skill_versions?.find(s=>["pending","previewed","active"].includes(s.status));
  return <details className={card}>
    <summary className="cursor-pointer font-medium text-[var(--fg-primary)]">学习、模拟与试用 · {d.methods.length} 个方法</summary>
    {(Object.keys(flags) as Switch[]).map(k=>{
      const why=k==="learning"&&!view.training?"先在下方开启空闲练习":k==="team"&&!view.exploration?"先开启主动寻找缺口":"";
      return <label key={k} className="block"><input type="checkbox" checked={policy[k]} disabled={!!why}
        onChange={e=>{
          if(k==="learning"&&!e.target.checked) {
            setConfirmStopLearning(true);
            return;
          }
          void save("development",{...policy,[k]:e.target.checked});
        }}/> {flags[k]}{why&&"（"+why+"）"}</label>;
    })}
    <details>
      <summary className="cursor-pointer">单项开关 · 仅在上方对应功能开启后生效</summary>
      {Object.entries(capabilities).map(([key,label])=><label key={key} className="block">
        <input type="checkbox" checked={!policy.disabled.includes(key)} onChange={e=>{
          const disabled=e.target.checked?policy.disabled.filter(k=>k!==key):[...policy.disabled,key];
          void save("development",{...policy,disabled});
        }}/> {label}
      </label>)}
      <p>关闭版本试用或迁移将停止对应试用。关闭显示不解除冲突检查或撤回限制。</p>
    </details>
    {policy.planning&&<>
      {d.world.merged!=null&&<p>合并 {d.world.merged} 条等价观察 · {d.world.conflicts} 组冲突</p>}
      {d.world.changes?.map((c,i)=><p key={i}>{c.metrics.join("、")} 有变化，影响步骤 {c.affected_steps.join("、")||"待确认"}</p>)}
      {!policy.disabled.includes("world")&&<History key={query+view.sources.map(s=>s.id+s.status+s.digest).join()+view.facts.map(f=>f.id+f.state).join()} query={query}/>}
    </>}
    {policy.learning&&<>
      <p>需要三个不同目标和独立材料。CSV 中同一对象、同一时段各有一行 v1 和 v2。金额用分、元，时长用毫秒、秒，重量用克、千克。</p>
      {view.sources.filter(s=>s.status==="active"&&s.path?.endsWith(".csv")).map(s=>{
        const granted=d.permits.some(t=>t.grant_id===s.id);
        return <div key={s.id} className="space-y-1">
          <p>{s.goal_title} · {s.path} · 第 {s.first_line}–{s.last_line} 行 · 截至 {new Date(s.expires*1000).toLocaleString()}</p>
          <Button size="xs" variant="ghost" onClick={()=>void save(granted?"revoke_source_use":"allow_source_use",
            {grant_id:s.id,purpose:"learning",digest:s.digest})}>{granted?"仅撤回学习许可":"允许本地练习此版本"}</Button>
        </div>;
      })}
      {!policy.disabled.includes("skills")&&<Button size="xs" onClick={()=>void save("develop_methods",{})}>复现并练习</Button>}
      {skill&&!policy.disabled.includes("transfer")&&<div className="space-y-1">
        <p>仅迁移月报的唯一键和单位检查顺序。目标材料需要重新验证。</p>
        {Object.entries(names).map(([metric,label])=><Button key={metric} size="xs" variant="ghost"
          onClick={()=>void save("transfer_method",{skill_id:skill.id,metric})}>迁移到{label}核对</Button>)}
      </div>}
    </>}
    {d.methods.map(m=><div key={m.id} className={card}>
      <p>{names[m.metric]}核对 · {states[m.status]||"待检查"} · {m.id.slice(0,8)} {m.transfer_from&&"· 月报迁移"}</p>
      <p>{m.hint}</p>
      <p>支持记录 {m.support} 组。合成练习通过 {m.scores.passed}/30，保留 {m.scores.retained}/30，拒用 {m.scores.refused}/10。</p>
      {m.transfer_from&&<p>本地方法在同批合成新题通过 {m.scores.local}/30。按父编号和明细编号分别核对，拒绝缺失唯一标识的重复行。</p>}
      {p&&m.status==="shadow"&&!policy.disabled.includes("evolution")&&!policy.disabled.includes(m.transfer_from?"transfer":"skills")&&<form className="space-y-2" onSubmit={e=>{
        e.preventDefault();
        const f=new FormData(e.currentTarget);
        void save("propose_method_trial",{...bind(p),method_version:m.id,purpose:"trial",
          max_uses:Number(f.get("uses")),valid_days:Number(f.get("days"))});
      }}>
        <label>次数 <input name="uses" type="number" className={field} min={1} max={5} defaultValue={1} required/></label>
        <label> 天数 <input name="days" type="number" className={field} min={1} max={7} defaultValue={1} required/></label>
        <Button size="xs" variant="ghost" type="submit">为当前目标申请试用</Button>
      </form>}
    </div>)}
    {d.method_trials.map(t=><div key={t.id} className={card}>
      <p>{states[t.status]} · 版本 {t.method_version.slice(0,8)} · 目标 {view.sources.find(s=>s.goal_id===t.goal_id)?.goal_title||t.goal_id.slice(0,8)}</p>
      <p>限 {t.valid_days} 天内 {t.max_uses} 次，已用 {t.uses.length} 次。{t.reason||"仅在本目标下次预演中读取相同版本。"}</p>
      {t.status==="active"&&t.expires&&<p>剩余 {t.remaining} 次 · 到期 {new Date(t.expires*1000).toLocaleString()}</p>}
      {t.status==="pending"&&<p>确认期限 {new Date(t.approve_by*1000).toLocaleString()} · 范围摘要 {t.digest.slice(0,12)}</p>}
      {t.status==="pending"&&p?.id===t.preview_id&&<Button size="xs"
        onClick={()=>void save("approve_method_trial",{...bind(p),trial_id:t.id,digest:t.digest,approved:true})}>确认只读试用</Button>}
      {t.status!=="stopped"&&<Button variant="ghost" size="xs" onClick={()=>void save("stop_method_trial",{trial_id:t.id})}>停止试用</Button>}
    </div>)}
    {d.simulations.slice(0,5).map(s=><div className={card} key={s.id}>
      <p>{states[s.status]} · {s.paths.find(o=>o.action===s.selected)?.label||"未知"} · {s.reason}</p>
      {s.paths.map(o=><p key={o.action}>{o.label} · 最多 {o.cost_seconds} 秒 · 评分 {o.score?.toFixed(2)??"未知"}</p>)}
      {s.actual&&<p>实际执行 · {s.paths.find(o=>o.action===s.actual)?.label||s.actual} · {states[s.outcome??""]||"待核对"}。{s.actual!==s.selected&&"实际选择与预测不同。"}</p>}
    </div>)}
    {d.lessons.slice(0,5).map(l=><p key={l.id}>{l.night} · {names[l.metric]}复测 {l.evaluated??0} 题 · {states[l.status]}</p>)}
    {d.cleanups.slice(0,1).map(c=><p key={c.id}>{c.detail}</p>)}
    <ConfirmDialog
      open={confirmStopLearning}
      onOpenChange={setConfirmStopLearning}
      title="停止本地方法练习"
      description="停止学习并清除相应试用和复测记录？"
      confirmLabel="确认停止"
      tone="danger"
      onConfirm={()=>{
        setConfirmStopLearning(false);
        void save("development",{...policy,learning:false});
      }}
    />
  </details>;
}
