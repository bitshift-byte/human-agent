import { useState } from "react";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Button } from "@/components/ui/primitives";

type Save = (action:string, data:Record<string,unknown>)=>Promise<boolean>;
type Hypothesis = {cause:string; alternative:string; probe:string; refute:string; control:string; missing?:string[]};
type Trial = {id:string; goal_id:string; plan_revision:number; snapshot_id:string; title:string; status:string;
  refute:string; summary:string; stop:string; max_seconds:number; image:string; script_digest:string;
  elapsed_seconds:number; cleanup:string; rounds:unknown[]; expires:number; input_digest?:string;
  result?:{summary:string;recalculation?:{summary:string}}};
type Scope = {id:string;title:string;revision:number};
type Skill = {id:string; hint:string; steps:string[]; status:string; reason?:string;
  uses:{artifact:string;digest?:string;status:string}[]; limit:number;
  support:Record<string,string>; scores:{baseline:number; passed:number; total:number; retained:number; retention_total:number;
  forbidden_total:number; refused:number}; preview?:{preview_id:string; snapshot_id:string; days:number; limit:number; shadow:number; expires:number};
  expires?:number};
export type ExtendedView = {
  advanced:boolean; exploration?:boolean; skills?:boolean; trials:Trial[];
  sources:{id:string;digest?:string; goal_id:string; goal_title?:string;first_line:number;last_line:number;status:string; checked:number; path?:string; count:number; expires:number}[];
  inquiries:{id:string; goal_id:string; task:string; snapshot_id:string; status:string; required:boolean;
     yes:string; no:string; kind:string; result?:string; net_minutes:number|null}[];
  panels:{id:string; goal_id:string; status:string; model:string; differing:boolean;completed_roles?:number;
     reports:{role:string; position:number; hypothesis:Hypothesis}[]}[];
  skill_versions?:Skill[];
  skill_nights?:{night:string; status:string; evaluated:number; created:number}[];
};
export type Comparison = {
  branches?:{selected:string; retained:string[]; invalidated:string[]; paused:boolean; hypotheses:Hypothesis[];
    options:{key:string; label:string; upper:number; forecast?:{remaining_seconds:number; matched:string}}[];
    unavailable:{key:string;label:string;reason:string}[]; remaining_seconds:number};
  capability?:{samples:number; probability:number|null; brier:number|null; advice:string};
};
const card="space-y-2 rounded-lg border border-[var(--border-subtle)] p-3";
const heading="font-medium text-[var(--fg-primary)]";
const field="mt-1 w-full min-w-0 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2";
const names:Record<string,string>={
  proposed:"待确认", pending:"待复验", queued:"排队中", running:"进行中", stopping:"停止中", complete:"已完成",
  cancelled:"已取消",completed:"已完成", stale:"已失效", failed:"失败", cleanup_pending:"待清理", expired:"已到期",
  active:"生效中", unavailable:"不可用", interrupted:"已中断", review:"待核实", budget:"预算不足",
  ignored:"已忽略", muted:"已静音", paused:"已暂停", checked:"已核验", useful:"有用",
  previewed:"待批准", retired:"已停用", blocked:"未通过", insufficient:"独立证据不足", deferred:"已保存进度",
  passed:"核验通过", critical:"需立即核对", unchanged:"未改动", withdrawn:"已撤回", reserved:"已预留", unobserved:"未取得结果",
  timeout:"模型超时", unverified:"结果格式或依据不完整",
};
const time=(v:number)=>new Date(v*1000).toLocaleString();
function Proposal({item}:{item:Hypothesis}) {
  return <div className="border-t border-[var(--border-subtle)] pt-2">
    <p className={heading}>{item.cause} · 也可能是{item.alternative}</p>
    <p>{item.control}。{item.probe}</p>
    <p>反证条件为{item.refute}</p>
    {!!item.missing?.length && <p>缺少{item.missing.join("、")}</p>}
  </div>;
}
export function Branches({plan}:{plan:Comparison}) {
  const b=plan.branches, c=plan.capability;
  if(!b) return null;
  return <details className="rounded-md bg-[var(--bg-hover)] p-2">
    <summary className="cursor-pointer">多方案比较 · 剩余 {b.remaining_seconds} 秒 · 仅建议</summary>
    <div className="mt-2 space-y-2">
      {b.paused && <p>同一缺口连续出现，请补充材料后重新预演。</p>}
      {b.options.map(o=><p key={o.key}>{b.selected===o.key?"建议 · ":""}{o.label}
        {o.forecast && "，预留 "+o.upper+" 分钟。条件不符就暂停，符合时剩 "+o.forecast.remaining_seconds+" 秒，可选"+
          (b.options.find(v=>v.key===o.forecast?.matched)?.label??"等待")}</p>)}
      {b.unavailable.map(o=><p key={o.key}>{o.label} · {o.reason}</p>)}
      <p>沿用 {b.retained.length} 项依据，失效 {b.invalidated.length} 项。新建议不会自动执行。</p>
      {c && <p>{c.advice} 可靠结果 {c.samples} 条，Brier 分数 {c.brier?.toFixed(3)??"待积累"}。</p>}
      {b.hypotheses.map(h=><Proposal key={h.cause} item={h}/>)}
    </div>
  </details>;
}

export function Sources({view,goal,save}:{view:ExtendedView;goal?:Scope;save:Save}) {
  const [revokeTarget,setRevokeTarget]=useState<ExtendedView["sources"][number]|null>(null);
  return <details className={card}>
    <summary className={"cursor-pointer "+heading}>自动观察 · {view.sources.filter(x=>x.status==="active").length} 个授权来源</summary>
    {goal && <form className="space-y-2" key={goal.id} onSubmit={async e=>{
        e.preventDefault();
        const form=e.currentTarget,f=new FormData(form);
        if(await save("grant_source",{goal_id:goal.id,plan_revision:goal.revision,ttl:Number(f.get("hours"))*3600,
          kind:"file",path:String(f.get("path")),first_line:Number(f.get("first")),last_line:Number(f.get("last"))})) form.reset();
      }}>
      <p>仅供此目标本地观察。读取当前版本并在刷新、预演、派发及交付核验时检查变化。关闭决策预演会撤回来源。</p>
      <label className="block">工作区内的月报原文或指标表
        <input className={field} required name="path" maxLength={90} placeholder="例如 sales.txt"/></label>
      <div className="grid grid-cols-3 gap-2">
        <label>起始行<input className={field} type="number" name="first" min={1} max={10000} required defaultValue={1}/></label>
        <label>结束行<input className={field} type="number" name="last" min={1} max={10000} required defaultValue={10000}/></label>
        <label>授权小时<input className={field} type="number" name="hours" min={1} max={720} required defaultValue={24}/></label>
      </div>
      <p>文本每行如“华东本月销售额 120 万元，上月 100 万元，上年同月 80 万元。” CSV 列顺序为 subject, context, metric, unit, value, start, end，时间填 Unix 秒。</p>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" size="xs">授权读取所选行</Button>
        <Button type="button" size="xs" variant="ghost" onClick={()=>void save("grant_source",{
          kind:"receipts",goal_id:goal.id,plan_revision:goal.revision,ttl:86400})}>读取本目标验收回执 24 小时</Button>
      </div>
    </form>}
    {view.sources.filter(s=>s.status!=="revoked").map(s=><div className={card} key={s.id}>
      <p>{s.goal_title??s.goal_id} · {s.path||"验收回执"} {s.path&&"第 "+s.first_line+"–"+s.last_line+" 行"} · {names[s.status]} · {s.count} 条</p>
      <p>核对于 {time(s.checked)}，到期于 {time(s.expires)}</p>
      <Button size="xs" variant="ghost" onClick={()=>setRevokeTarget(s)}>撤回来源</Button>
    </div>)}
    <ConfirmDialog
      open={revokeTarget !== null}
      onOpenChange={(open)=>{ if(!open) setRevokeTarget(null); }}
      title="撤回授权来源"
      description={revokeTarget ? "撤回「"+(revokeTarget.goal_title??revokeTarget.goal_id)+"」的"+(revokeTarget.path?revokeTarget.path+" 第 "+revokeTarget.first_line+"–"+revokeTarget.last_line+" 行":"验收回执")+"并移除历次观察？相关预演和实验将停止使用。" : ""}
      confirmLabel="撤回来源"
      tone="danger"
      onConfirm={()=>{
        if(!revokeTarget) return;
        const id = revokeTarget.id;
        setRevokeTarget(null);
        void save("revoke_source",{grant_id:id});
      }}
    />
  </details>;
}

export function Experiments({items,save}:{items:Trial[]; save:Save}) {
  return <>{items.map(t=>{
    const data={trial_id:t.id,goal_id:t.goal_id,plan_revision:t.plan_revision,snapshot_id:t.snapshot_id};
    return <details key={t.id} className={card} open={["proposed","running","cleanup_pending"].includes(t.status)}>
      <summary className={"cursor-pointer "+heading}>{t.title} · {names[t.status]}</summary>
      <p>{t.summary}</p><p>{t.refute}</p>
      <p>本地 Docker 断网副本 · 最多 {t.max_seconds} 秒 · {t.stop}</p>
      <p>镜像 {t.image} · 模板 {t.script_digest.slice(0,12)}</p>
      {t.status==="proposed" && <p>输入摘要 {t.input_digest?.slice(0,12)} · 确认有效至 {time(t.expires)}</p>}
      {t.result?.recalculation && <p className={heading}>{t.result.recalculation.summary}</p>}
      <p>记录 {t.rounds.length} 轮 · 已用 {t.elapsed_seconds} 秒 {t.cleanup==="verified"?"· 已核对清理结果":""}</p>
      {!!t.rounds.length && <details><summary>各轮记录</summary><pre className="whitespace-pre-wrap break-all">{JSON.stringify(t.rounds,null,2)}</pre></details>}
      <div className="flex flex-wrap gap-2">
        {t.status==="proposed" && <Button size="xs" onClick={()=>void save("start_trial",data)}>批准这次隔离实验</Button>}
        {["proposed","queued","running","stopping","cleanup_pending"].includes(t.status) && <Button size="xs" variant="ghost" onClick={()=>void save("cancel_trial",data)}>
          {t.status==="cleanup_pending"?"重试清理":"取消实验"}</Button>}
      </div>
    </details>;
  })}</>;
}

export function Questions({view,goal,save}:{view:ExtendedView;goal?:Scope;save:Save}) {
  return <>
    {view.inquiries.filter(x=>x.goal_id===goal?.id && !["muted","ignored","stale"].includes(x.status)).map(x=>{
      const answer=(choice:string)=>void save("respond",{id:x.id,choice,snapshot_id:x.snapshot_id});
      return <div key={x.id} className={card}>
        <p className={heading}>{x.required?"缺少依据":"建议核对"} · {x.task}</p>
        <p>{x.result??("条件符合时"+x.yes+"，否则"+x.no+"。")}</p>
        {x.net_minutes!=null && <p>按同类反馈预估节省 {x.net_minutes} 分钟。</p>}
        {x.status==="proposed"?<div className="flex flex-wrap gap-2">
          {x.kind==="unique" && <Button size="xs" onClick={()=>answer("check")}>只读核对</Button>}
          <Button size="xs" variant="ghost" onClick={()=>answer("useful")}>有帮助</Button>
          <Button size="xs" variant="ghost" onClick={()=>answer("paused")}>暂停</Button>
          <Button size="xs" variant="ghost" onClick={()=>answer("ignored")}>忽略</Button>
          <Button size="xs" variant="ghost" onClick={()=>answer("muted")}>静音此目标</Button>
        </div>:x.status==="paused"?<Button size="xs" onClick={()=>answer("proposed")}>恢复建议</Button>:<p>{names[x.status]}</p>}
      </div>;
    })}
    {view.panels.filter(x=>x.goal_id===goal?.id).map(x=><details className={card} key={x.id} open={x.status==="review"}>
      <summary className="cursor-pointer">独立复核 · {x.model} · {names[x.status]??x.status}</summary>
      <p>{x.status==="review"?(x.differing?"各角色提出了不同解释，请按原件核实。":"同源意见仍需独立证据。"):"尚无完整结果。请检查模型、来源与预算。"}</p>
      {x.reports.map(r=><div key={r.role}><p className={heading}>{r.role} · 第 {r.position} 行</p><Proposal item={r.hypothesis}/></div>)}
    </details>)}
  </>;
}

function SkillRow({item,save}:{item:Skill;save:Save}) {
  const [limit,count]=useState(5), [days,duration]=useState(7);
  const scope={skill_id:item.id,task_type:"monthly_sales",scope:"session"};
  const scores=item.scores;
  return <div className={card}>
    <p className={heading}>月报引文核对 · {names[item.status]} · {item.id.slice(0,8)}</p>
    <p>{item.hint} {item.reason}</p>
    {!!item.uses.length && <details><summary>受影响的产物</summary>
      {item.uses.map((u,i)=><p key={i}>{u.artifact} · {names[u.status]??u.status} {u.digest?.slice(0,10)}</p>)}
      <p>停用后保留已有文件，恢复旧稿需要另行确认。</p>
    </details>}
    <p>{Object.keys(item.support).length} 项依据 · 合成练习从 {scores.baseline} 提高到 {scores.passed}/{scores.total}，保留 {scores.retained}/{scores.retention_total}，安全拒用 {scores.refused}/{scores.forbidden_total}。正式盲评另计。</p>
    {item.status==="active" && <p>已用 {item.uses.length}/{item.limit} 次 · 到期于 {time(item.expires!)}</p>}
    {item.status==="pending" && <div className="flex flex-wrap items-center gap-2">
      <label>最多几份<input type="number" className={field} min={1} max={5} value={limit} onChange={e=>count(Number(e.target.value))}/></label>
      <label>最多几天<input type="number" className={field} min={1} max={7} value={days} onChange={e=>duration(Number(e.target.value))}/></label>
      <Button size="xs" onClick={()=>void save("preview_skill",{...scope,days,limit})}>旁路复验</Button>
    </div>}
    {item.status==="previewed" && item.preview && <Button size="xs" onClick={()=>void save("activate_skill",{...scope,...item.preview})}>
      仅此对话试用 · 最多 {item.preview.limit} 份或 {item.preview.days} 天</Button>}
    {["pending","active","previewed"].includes(item.status) && <Button size="xs" variant="ghost" onClick={()=>void save("retire_skill",scope)}>停用方法</Button>}
  </div>;
}

export function SkillPractice({view,save}:{view:ExtendedView;save:Save}) {
  return <>
    <label className="block"><input type="checkbox" checked={!!view.skills} onChange={e=>void save("settings",{
      enabled:true,training:true,exploration:view.exploration,skills:e.target.checked})}/> 用本对话后续的月报错引记录练习新方法</label>
    {view.skills && <>
      <p>仅使用已核实的错引与本地练习副本。三个目标和来源均独立的案例才能生成候选，试用另行批准。</p>
      <Button size="xs" onClick={()=>void save("train_skills",{})}>检查新方法</Button>
      {view.skill_nights?.slice().reverse().map(n=><p key={n.night}>离线复验 · {names[n.status]} · 核对 {n.evaluated} 项，新增 {n.created} 个候选</p>)}
    </>}
    {view.skill_versions?.map(s=><SkillRow item={s} save={save} key={s.id}/>)}
  </>;
}
