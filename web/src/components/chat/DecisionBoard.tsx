import { useEffect, useRef, useState } from "react";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import { DeliveryGrowth, type Growth } from "./DeliveryGrowth";
import { Development, Forecast, type DevelopmentState, type PlanDetails } from "./Development";
import { Branches, Experiments, Questions, Sources, type Comparison, type ExtendedView } from "./DecisionTools";

type Study = {versions:string[];loads:number[];samples:number[][];controlled:boolean;matched:boolean;control_drift:boolean;failure_rate_exceeded:boolean};
type Observation = {
  grant_id?:string;
  id:string; subject:string; context:string; metric:string; value:number; unit:string; source:string;
  start:number; end:number; line:number; ttl:number; goal_id:string; version:string; state:string;
  study?:Study; analysis?:{summary:string; hypotheses:{cause:string;probe:string;refute:string}[]};
};
type Preview = Comparison & PlanDetails & {
  goal_title?:string; bound_count?:number;
  elapsed_seconds?:number; observed_version?:string; invalidated?:boolean; withdrawn_at?:number;
  id:string; status:string; selected:string; goal_id:string; plan_revision:number; snapshot_id:string;
  step:string; target:string; acceptance:string; expires:number; minutes:number; budget:Record<string,number>;
  options:{key:string;label:string;eligible:boolean;estimate:number;upper:number;reason:string;next_step:string}[];
  advice:string; prediction:number; samples:number; result?:{summary:string}; source_withdrawn?:boolean; requires_staging?:boolean; versions?:Record<string,string>;
};
type Snapshot = ExtendedView & {
  global_growth?:Growth;
  global_learning?:boolean;
  development:DevelopmentState;
  generation:string; enhanced:boolean; enabled:boolean; training:boolean; facts:Observation[]; previews:Preview[];
  goals:{id:string;title:string;revision:number}[];
  candidates:{id:string;hint:string;retained?:number;retention_total?:number;passed:number;baseline:number;total:number;status:string;reason?:string;support:string[]}[];
  nights:{night:string;new:number;conflicts:number;expired:number;evaluated:number}[];
  deliveries:{root:string;checklist:string;artifact:string;corrected:number}[];
  calibration:{observed:number;missing:number;bins:{n:number;predicted:number;observed:number}[]};
};
type Submit = (action:string, data:Record<string,unknown>)=>Promise<boolean>;
const states:Record<string,string> = {
  pending:"待确认", revoked:"已撤回", stale:"需重新预演", submitted:"已派发", passed:"验收通过",
  unobserved:"未取得结果", blocked:"受阻", expired:"已过期", calculated:"已复算", approved:"已启用",
  disabled:"已停用", conflict:"记录冲突", superseded:"已被更正", active:"有效",
};
const budgetLabel:Record<string,string>={calls:"模型调用次数",tokens:"Token",seconds:"模型秒数",cents:"费用（分）"};
const field = "mt-1 w-full min-w-0 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2 text-[13px] text-[var(--fg-primary)]";
const card = "space-y-2 rounded-lg border border-[var(--border-subtle)] p-3";
const heading = "font-medium text-[var(--fg-primary)]";
const percent = (v:number) => Math.round(v*100)+"%";
function localTime(seconds:number) {
  const d=new Date(seconds*1000);
  return new Date(d.getTime()-d.getTimezoneOffset()*60000).toISOString().slice(0,19);
}

function ObservationForm({goal,prior,save,close}:{goal:string;prior?:Observation;save:Submit;close:()=>void}) {
  const s=prior?.study;
  const [formError,setFormError]=useState("");
  return <form className={card} onSubmit={async e=>{
    e.preventDefault();
    setFormError("");
    const f=new FormData(e.currentTarget);
    const val=(k:string)=>String(f.get(k)??"").trim();
    const number=(k:string)=>Number(val(k));
    const instant=(k:string)=>new Date(val(k)).getTime()/1000;
    const samples=[0,1,2,3].map(n=>val("row"+n).split(/\s*[,，]\s*|\s+/).map(x=>x?Number(x):NaN));
    if(f.has("use") && samples.some(row=>row.some(v=>!Number.isFinite(v)))) {
      setFormError("请为每一轮填写有效数字，不能保留空项。");
      return;
    }
    const study=f.has("use")?{
      versions:[val("a"),val("b")],loads:[number("low"),number("high")],
      samples,
      matched:f.has("matched"),controlled:f.has("controlled"),control_drift:f.has("drift"),failure_rate_exceeded:f.has("failure"),
    }:undefined;
    if(await save("observe",{goal_id:prior?.goal_id??goal,replaces:prior?.id,study,observation:{
      subject:val("subject"),context:val("context"),metric:val("metric"),unit:val("unit"),value:number("value"),
      source:val("source"),line:number("line"),start:instant("start"),end:instant("end"),ttl:number("ttl"),
    }})) close();
  }}>
    <p className={heading}>{prior?"更正同一时段的记录":goal?"为所选目标添加观察":"为本对话的所有目标添加观察"}</p>
    <p>请填写实际记录和出处。手工数据不会作为独立验收凭证。</p>
    {formError && <p role="alert" className="rounded-md bg-[var(--bg-hover)] px-2.5 py-1.5 text-[var(--status-danger)]">{formError}</p>}
    <div className="grid grid-cols-2 gap-2">
      {([["subject","对象"],["context","范围或环境"],["metric","指标"],["unit","单位"],["source","来源"]] as const).map(([key,label])=>
        <label key={key}>{label}<input className={field} name={key} required maxLength={90} readOnly={!!prior} defaultValue={prior?.[key]}/></label>)}
      <label>来源行号<input className={field} name="line" type="number" min={1} required defaultValue={prior?.line}/></label>
      <label>观测值<input className={field} name="value" type="number" step="any" required defaultValue={prior?.value}/></label>
      <label>有效秒数<input className={field} type="number" min={1} max={2592000} name="ttl" required defaultValue={prior?.ttl??86400}/></label>
      {(["start","end"] as const).map(k=><label key={k} className="col-span-2 sm:col-span-1">{k==="start"?"观察开始":"观察结束"}
        <input name={k} type="datetime-local" className={field} step={1} required readOnly={!!prior} defaultValue={prior?localTime(prior[k]):undefined}/></label>)}
    </div>
    <StudyFields study={s}/>
    <div className="flex gap-2"><Button type="submit" size="xs">保存观察</Button><Button type="button" size="xs" variant="ghost" onClick={close}>取消</Button></div>
  </form>;
}

function StudyFields({study}:{study?:Study}) {
  const [use,set]=useState(!!study);
  return <>
    <label className="block"><input type="checkbox" name="use" checked={use} onChange={e=>set(e.target.checked)}/> 提供两个版本、两档负载的对照记录</label>
    {use && <div className="space-y-2">
      <div className="grid grid-cols-2 gap-2">
        {["a","b","low","high"].map((key,i)=><label key={key}>{["版本 A","版本 B","低负载","高负载"][i]}
          <input name={key} type={i<2?"text":"number"} step="any" className={field} required defaultValue={i<2?study?.versions[i]:study?.loads[i-2]}/></label>)}
      </div>
      <p>每组至少三轮，数字用逗号分隔。</p>
      {["低负载 A","低负载 B","高负载 A","高负载 B"].map((label,i)=><label key={label} className="block">{label}
        <input name={"row"+i} className={field} required defaultValue={study?.samples[i].join(",")}/></label>)}
      {([["matched","条件一致",study?.matched],["controlled","已控制其他变量",study?.controlled],["drift","对照漂移",study?.control_drift],["failure","失败率超限",study?.failure_rate_exceeded]] as const).map(([name,label,checked])=>
        <label key={name} className="mr-3 inline-block"><input type="checkbox" name={name} defaultChecked={checked}/> {label}</label>)}
    </div>}
  </>;
}

function Plan({p,save,explore}:{p:Preview;save:Submit;explore:boolean}) {
  const [consent,setConsent]=useState(false);
  const [consultOpen,setConsultOpen]=useState(false);
  const submit=(action:string)=>save(action,{allow_repair:consent,preview_id:p.id,goal_id:p.goal_id,plan_revision:p.plan_revision,snapshot_id:p.snapshot_id});
  return <details className={card} open={p.status==="pending"}>
    <summary className={"cursor-pointer "+heading}>{states[p.status]} · {p.step}</summary>
    <p>计划第 {p.plan_revision} 版 · {p.target||"无指定文件"} · 验收要求为{p.acceptance||"人工核对"}</p>
    {Object.entries(p.versions??{}).map(([path,version])=><p key={path}>{path} · {version==="absent"?"将新建":version.slice(0,12)}</p>)}
    <p>可用时间 {p.minutes} 分钟。以下为规则估时，实际调用受目标预算约束。</p>
    {!!p.budget && <p>{Object.entries(p.budget).map(([k,v])=>budgetLabel[k]+" "+v).join(" · ")}</p>}
    {p.options.map(o=><div key={o.key} className="border-t border-[var(--border-subtle)] pt-2">
      <p className={o.key===p.selected?heading:""}>{o.key===p.selected?"建议 · ":""}{o.label} {o.upper>0 && " · 约 "+o.estimate+" 分钟，按 "+o.upper+" 分钟预留"}</p>
      <p>{o.reason||o.next_step}</p>
    </div>)}
    <p className={heading}>{p.advice}</p>
    {p.selected==="inspect" && <p>{p.capability?.probability!=null?"同类首稿通过率估计 "+percent(p.capability.probability)+"，参考 "+p.capability.samples+" 条历史回执。":"同类结果不足，暂不判断首稿通过率。"}</p>}
    <Forecast p={p} save={save}/>
    <Branches plan={p}/>
    {p.elapsed_seconds!=null && <p>确认后实际用时 {p.elapsed_seconds} 秒，包含审批等待。</p>}
    {p.observed_version && p.status==="passed" && <p>交付时回读版本 {p.observed_version.slice(0,12)}</p>}
    {p.withdrawn_at && <p>该回执已被纠正，不再作为通过样本。</p>}
    {p.status==="submitted" && (p.invalidated?<p>已请求停止，已执行的操作不会自动撤销。</p>:
      <Button variant="ghost" size="xs" onClick={()=>void submit("revoke")}>撤回尚未执行的步骤</Button>)}
    {p.source_withdrawn && <p>相关来源已移除。</p>}
    {p.result && <p>{p.result.summary}</p>}
    {p.status==="pending" && <>
      {explore && p.branches && !!p.bound_count && p.bound_count<=12 && (!p.roles||p.roles.length>0) && <Button variant="ghost" size="xs" onClick={()=>setConsultOpen(true)}>{p.roles?"请 "+p.roles.length+" 个角色独立复核":"请三个角色独立复核"}</Button>}
      <p>预演有效至 {new Date(p.expires*1000).toLocaleTimeString()}。确认不会代替写入或合并审批。</p>
      {p.requires_staging && <label className="block"><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/> 允许暂存这个文件、必要时修订一次，并在验收通过后发布到上方路径</label>}
      <div className="flex flex-wrap gap-2">
        {p.selected!=="wait" && <Button size="xs" disabled={p.requires_staging&&!consent} onClick={()=>void submit("confirm")}>{p.selected==="replay"?"仅复算现有数据":"确认执行这一步"}</Button>}
        <Button size="xs" variant="ghost" onClick={()=>void submit("revoke")}>撤回预演</Button>
      </div>
    </>}
    <ConfirmDialog
      open={consultOpen}
      onOpenChange={setConsultOpen}
      title="发起独立复核"
      description={"将「"+(p.goal_title??"")+"」的 "+p.bound_count+" 条专属观察（含对象、环境、指标、数值、时间与行号）发送给已配置的模型。"+(p.roles?.join("、")??"三个角色")+"各独立调用一次，可能产生费用。继续吗？"}
      confirmLabel="继续复核"
      tone="primary"
      onConfirm={()=>{
        setConsultOpen(false);
        void save("consult",{preview_id:p.id,goal_id:p.goal_id,plan_revision:p.plan_revision,snapshot_id:p.snapshot_id,send_facts:true,roles:p.roles});
      }}
    />
  </details>;
}

export function DecisionBoard({sessionId}:{sessionId:string}) {
  const [view,setView]=useState<Snapshot>();
  const [error,fail]=useState("");
  const [busy,setBusy]=useState(false);
  const [chosen,choose]=useState<string>();
  const [edit,show]=useState<Observation|null>();
  const rounds=useRef(new Map<string,string>());
  const last=useRef({body:"",id:""});
  const [running,track]=useState("");
  const [notice,inform]=useState("");
  const [confirmAction,setConfirmAction]=useState<{title:string;description:string;confirmLabel:string;onConfirm:()=>void}|null>(null);
  const seq=useRef(0);
  const query="?session_id="+encodeURIComponent(sessionId);
  const url="/api/decisions";
  useEffect(()=>{
    const ctl=new AbortController();
    void fetchJson<Snapshot>(url+query,{signal:ctl.signal}).then(data=>{
      if(!ctl.signal.aborted) setView(data);
    }).catch(e=>{if(!ctl.signal.aborted) fail(e.message);});
    return ()=>ctl.abort();
  },[query]);
  const watching=!!running||view?.panels.some(p=>p.status==="running")||
    view?.trials.some(t=>["running","queued","stopping"].includes(t.status));
  useEffect(()=>{
    if(!watching||busy) return;
    let stopped=false;
    let timer:number;
    const poll=async()=>{
      const n=++seq.current;
      try {
        const data=await fetchJson<Snapshot>(url+query);
        if(n===seq.current) setView(data);
      } catch { if(n===seq.current) fail("暂时无法获取进度，请刷新核对。"); }
      if(!stopped) timer=window.setTimeout(poll,1500);
    };
    timer=window.setTimeout(poll,1200);
    return ()=>{stopped=true;window.clearTimeout(timer);seq.current++;};
  },[watching,busy,query]);
  const save:Submit=async(action,data)=>{
    if(busy) return false;
    const long=action==="start_trial"||action==="consult";
    if(long && running) return false;
    if(long) track(action); else setBusy(true);
    fail("");
    inform("");
    try {
      if(action==="correct" && typeof data.root==="string") {
        const id=rounds.current.get(data.root)??crypto.randomUUID();
        rounds.current.set(data.root,id);
        data={...data,round_id:id};
      }
      if(action) {
        const request={generation:view?.generation,...data};
        const body=JSON.stringify([action,request]);
        if(last.current.body!==body) last.current={body,id:crypto.randomUUID()};
        const result=await fetchJson<{status?:string;created?:number}>(url+"/"+action+query,{method:"POST",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({...request,request_id:last.current.id})});
        if(["train_skills","develop_methods","transfer_method"].includes(action)) inform(result.status==="insufficient"?"独立证据不足，尚未生成新方法。":
          result.created?"已生成候选，请先旁路复验。":"本次没有新增可用方法，请查看练习记录。");
      }
      const version=++seq.current;
      const next=await fetchJson<Snapshot>(url+query);
      if(version===seq.current) setView(next);
      last.current.body="";
      return true;
    } catch(e) {fail(e instanceof Error?e.message:"操作失败，请刷新后再试。");return false;}
    finally {if(long) track(""); else setBusy(false);}
  };
  const goal=chosen===undefined?view?.goals[0]:view?.goals.find(g=>g.id===chosen);
  return <fieldset disabled={busy} className="min-w-0 space-y-3 break-words text-xs leading-relaxed text-[var(--fg-secondary)]">
    <div className="flex items-center justify-between">
      <h3 className={heading}>行动前预演</h3>
      <Button size="xs" variant="ghost" onClick={()=>void save("",{})}>刷新记录</Button>
    </div>
    {error && <p role="alert" className="sticky top-0 z-10 rounded-lg bg-[var(--bg-hover)] p-2">{error}</p>}
    {notice && <p role="status" className="sticky top-0 z-10 rounded-lg bg-[var(--bg-hover)] p-2">{notice}</p>}
    {running && <p role="status">{running==="start_trial"?"正在运行隔离实验…":"已选角色正在分别核对…"} 可以撤回来源或关闭预演。</p>}
    {!view && !error && <p role="status">读取本地记录…</p>}
    {view && <>
      <p>先比较时间、材料和风险，再决定是否执行。</p>
      <label className="block"><input type="checkbox" checked={view.enabled} onChange={e=>{
        if(!e.target.checked && (view.sources.some(s=>s.status!=="revoked")||view.skills)) {
          setConfirmAction({
            title:"关闭决策预演",
            description:"关闭预演将撤回本对话全部来源、删除相关观察和复核记录、停用试用方法。确认关闭吗？",
            confirmLabel:"确认关闭",
            onConfirm:()=>{show(undefined);void save("settings",{enabled:false,training:false});},
          });
          return;
        }
        show(undefined);void save("settings",{enabled:e.target.checked,training:false});
      }}/> 在本对话启用决策预演</label>
      {view.global_growth && <DeliveryGrowth value={view.global_growth} save={save}/>}
      {view.enabled && <>
        {view.advanced && <label className="flex items-start gap-2">
          <input type="checkbox" checked={!!view.global_learning}
            onChange={e=>void save("settings",{enabled:true, training:view.training, skills:view.skills,
              exploration:view.exploration, global_learning:e.target.checked})}/>
          允许本对话使用后续文档和代码交付记录，生成检查建议并比较专员表现
        </label>}
        <form className={card} onSubmit={e=>{
          e.preventDefault();
          const f=new FormData(e.currentTarget);
          if(goal) void save("preview",{goal_id:goal.id,plan_revision:goal.revision,minutes:Number(f.get("minutes")),allow_replay:f.has("allow")});
        }}>
          <div className="grid grid-cols-3 gap-2">
            <label className="col-span-2">关联目标
              <select className={field} value={goal?.id??""} onChange={e=>{show(undefined);choose(e.target.value);}}>
                <option value="">本对话，暂不关联目标</option>
                {view.goals.map(g=><option key={g.id} value={g.id}>{g.title}</option>)}
              </select>
            </label>
            <label>可用分钟<input className={field} name="minutes" type="number" min={0} max={1440} required defaultValue={20}/></label>
          </div>
          {!goal && <p>选择尚未派发的长期目标后，可预演下一步。</p>}
          <label className="block"><input type="checkbox" name="allow"/> 允许比较本目标已提供的四组对照数据</label>
          <div className="flex gap-2">
            <Button type="submit" size="xs" disabled={!goal}>预演下一步</Button>
            <Button type="button" variant="ghost" size="xs" onClick={()=>show(null)}>添加观察</Button>
          </div>
        </form>
        {view.advanced && <>
          {view.development&&<Development view={view} save={save} goal={goal?.id} query={query}/>}
          <Sources view={view} goal={goal} save={save}/>
          <label className="block"><input type="checkbox" checked={!!view.exploration} onChange={e=>void save("settings",{
            enabled:true,training:view.training,skills:view.skills,exploration:e.target.checked})}/> 预演时主动寻找缺口并建议子目标</label>
          {view.exploration && <Questions view={view} goal={goal} save={save}/>}
        </>}
        {edit!==undefined && <ObservationForm key={edit?.id||"new"} goal={goal?.id??""} prior={edit??undefined} save={save} close={()=>show(undefined)}/>}
      </>}
      {view.facts.map(f=><details key={f.id} className={card}>
        <summary className="cursor-pointer">{states[f.state]} · {f.subject} · {f.metric} {f.value} {f.unit}</summary>
        <p>{f.context} · {f.source} 第 {f.line} 行 · 版本 {f.version.slice(0,8)}</p>
        <p>{localTime(f.start).replace("T"," ")} 至 {localTime(f.end).replace("T"," ")}</p>
        <p>{f.analysis?.summary}</p>
        {f.analysis?.hypotheses.map(h=><p key={h.cause}>{h.cause} · {h.probe}。反例为{h.refute}。</p>)}
        {view.advanced && view.enabled && goal && f.goal_id===goal.id && f.state==="active" &&
          ((f.grant_id && (f.metric==="本月销售额" || (view.development?.policy.planning&&!view.development.policy.disabled.includes("experiments")&&f.metric==="amount")))||f.study) && <Button size="xs" onClick={()=>void save("propose_trial",{
            goal_id:goal.id,plan_revision:goal.revision,fact_id:f.id,template:view.development?.policy.planning&&!view.development.policy.disabled.includes("experiments")?"auto":f.study?"factorial":"report_order"})}>生成隔离实验单</Button>}
        {!f.grant_id && view.enabled && f.state!=="superseded" && <Button size="xs" variant="ghost" onClick={()=>show(f)}>更正观察</Button>}
        {!f.grant_id && <Button size="xs" variant="ghost" onClick={()=>setConfirmAction({
          title:"移除观察记录",
          description:"移除后无法恢复此观察，相关预演将失效。",
          confirmLabel:"确认移除",
          onConfirm:()=>void save("forget",{fact_id:f.id}),
        })}>移除观察</Button>}
      </details>)}
      {view.advanced && <Experiments items={view.trials} save={save}/>}
      {view.previews.filter(p=>p.status!=="pending"||p.goal_id===goal?.id).map(p=>
        <Plan key={p.id} p={p} save={save} explore={!!view.exploration&&goal?.id===p.goal_id}/>)}
      {view.calibration.bins.map((b,i)=><p key={i}>{b.n} 次预估通过率约 {percent(b.predicted)} 的步骤中，实际通过 {percent(b.observed)}。</p>)}
      {view.enabled && <div className={card}>
        <label className={heading}><input type="checkbox" checked={view.training} onChange={e=>{
          if(!e.target.checked&&(view.development?.policy.learning||view.skills)) {
            setConfirmAction({
              title:"关闭离线练习",
              description:"关闭离线练习将停用月报试用，清除指标表学习许可、方法和复测记录。确认关闭吗？",
              confirmLabel:"确认关闭",
              onConfirm:()=>void save("settings",{enabled:true,training:false,exploration:view.exploration}),
            });
            return;
          }
          void save("settings",{enabled:true,training:e.target.checked,exploration:view.exploration});
        }}/> 允许空闲时离线练习</label>
        <p>同类问题至少出现在三个独立任务中才生成建议。仅在你批准后用于本对话的派发提醒。</p>
        {view.training && <Button size="xs" onClick={()=>void save("train",{})}>现在练习</Button>}
        {view.candidates.map(c=><div key={c.id} className="space-y-1 border-t border-[var(--border-subtle)] pt-2">
          <p>{states[c.status]} · {c.hint}</p>
          <p>依据 {c.support.length} 次独立记录 · 练习通过 {c.passed}/{c.total} · 原规则 {c.baseline}/{c.total} {c.reason}</p>
          {c.retention_total && <p>原有选择规则保留 {c.retained}/{c.retention_total} 项</p>}
          {view.training && c.status==="pending" && <Button size="xs" onClick={()=>void save("approve",{candidate_id:c.id})}>启用建议</Button>}
          {c.status!=="disabled" && <Button size="xs" variant="ghost" onClick={()=>void save("disable",{candidate_id:c.id})}>停用</Button>}
        </div>)}
        {view.nights.map(n=><p key={n.night}>{n.night} · 复查 {n.evaluated} 条，新增 {n.new} 条建议，冲突 {n.conflicts} 条，过期 {n.expired} 条。</p>)}
      </div>}
      {view.deliveries.map(d=><div key={d.root} className={card}>
        <p>{d.checklist} · {d.artifact||d.root.slice(0,8)}</p>
        {d.corrected?<p>已记录人工返工</p>:<Button size="xs" onClick={()=>void save("correct",{root:d.root,category:d.checklist==="文档引文"?"citation":"regression"})}>标记人工返工</Button>}
      </div>)}
    </>}
    <ConfirmDialog
      open={confirmAction !== null}
      onOpenChange={(open)=>{ if(!open) setConfirmAction(null); }}
      title={confirmAction?.title ?? ""}
      description={confirmAction?.description ?? ""}
      confirmLabel={confirmAction?.confirmLabel ?? "确认"}
      tone="danger"
      onConfirm={()=>{
        const action = confirmAction;
        setConfirmAction(null);
        action?.onConfirm();
      }}
    />
  </fieldset>;
}
