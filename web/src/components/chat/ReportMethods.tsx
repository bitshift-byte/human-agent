import { useEffect, useState } from "react";
import { Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";

const labels = { entity:"对象", amount:"指标", period:"月份", unit:"单位" };
type Slot = keyof typeof labels;
type Item = { id:string; version:string; state:"pending"|"approved"|"disabled"|"revoked"; metric:string; origin:string; columns:Record<Slot,string> };
type View = { checklists?:string[]; generation:string; samples:Record<string,number>; items:Item[]; slots:Record<string,Record<Slot,string[]>>; code?:string };
const states = { pending:"待确认", approved:"已启用", revoked:"已撤回", disabled:"已停用" };
const input = "w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1.5";

export function ReportMethods({session}:{session:string}) {
  const [view, setView] = useState<View>();
  const [busy,setBusy] = useState(false);
  const [error,setError] = useState("");
  const [code,setCode] = useState("");
  const [metric,setMetric] = useState("结存量");
  const [mapping,setMapping] = useState<Partial<Record<Slot,string>>>({});
  const url = "/api/skill-growth?view=methods&session_id="+encodeURIComponent(session);
  useEffect(() => {
    const controller = new AbortController();
    fetchJson<View>(url,{signal:controller.signal}).then(v => {
      if (!controller.signal.aborted) setView(v);
    }).catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  },[url]);
  const slots = view?.slots[metric];
  const fields = Object.keys(labels) as Slot[];
  const columns = Object.fromEntries(fields.map(k => [k,mapping[k] || slots?.[k][0]]));
  async function act(action:string,item?:Item,target?:string) {
    setBusy(true); setError("");
    try {
      const reply = await fetchJson<View>(url,{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({action:"method_"+action,operation:crypto.randomUUID(),generation:view?.generation,id:item?.id,
          version:item?.version,metric:target??metric,columns:slots?columns:{},code:action==="redeem"?code.trim():undefined})});
      setView(reply);
      if (action==="redeem") setCode("");
    } catch(e) { setError(e instanceof Error ? e.message : "方法保存失败，请刷新。"); }
    finally { setBusy(false); }
  }
  return <details className="space-y-2 rounded-lg border border-[var(--border-subtle)] p-3">
    <summary className="cursor-pointer font-medium text-[var(--fg-primary)]">跨任务复用验收方法</summary>
    <p>月报复用唯一键与基期检查。引文和回归清单仅限同类任务。文件、测试内容和权限均需重新确认。</p>
    {error && <p role="alert">{error}</p>}
    {view && [...Object.keys(view.slots),...(view.checklists??[])].map(name => <div key={name}>
      {name} · {view.samples[name] || 0} 个独立任务通过
      {(view.samples[name] || 0)>=3 && !view.items.some(m=>!m.origin && m.metric===name && m.state==="approved") &&
        <Button size="xs" disabled={busy} onClick={()=>void act("source",undefined,name)}>批准提取方法</Button>}
    </div>)}
    {view && <>
      <label className="block">目标口径
        <select className={input} value={metric} onChange={e=>{setMapping({}); setMetric(e.target.value);}}>
          <option>结存量</option><option>销售额</option>{view.checklists?.map(key=><option key={key}>{key}</option>)}
        </select>
      </label>
      <div className="grid grid-cols-2 gap-2">{slots && fields.map(k=><label key={k}>{labels[k]}列
        <select className={input} value={columns[k]} onChange={e=>setMapping({...mapping,[k]:e.target.value})}>
          {slots[k].map(name=><option key={name}>{name}</option>)}
        </select>
      </label>)}</div>
      <input aria-label="验收方法授权码" className={input} value={code} placeholder="另一对话的一次性授权码" onChange={e=>setCode(e.target.value)}/>
      <Button size="xs" disabled={busy || !code.trim()} onClick={()=>void act("redeem")}>使用授权码并复验</Button>
      {view.code && <label className="block">仅限本项目，15 分钟内有效
        <input className={input} readOnly value={view.code} onFocus={e=>e.target.select()}/>
      </label>}
      {view.items.map(m=><div key={m.id} className="space-y-1 border-t border-[var(--border-subtle)] pt-2">
        <p>{m.origin?"目标映射":"来源方法"} · {m.metric} · {states[m.state]} · {m.version.slice(0,8)}</p>
        {m.origin && <p>{view.slots[m.metric] && fields.map(k=>m.columns[k]).join(" / ")} 正反例复验通过</p>}
        <div className="flex flex-wrap gap-1">
          {m.state==="pending" && <Button size="xs" disabled={busy} onClick={()=>void act("approve",m)}>批准此版本</Button>}
          {m.state==="approved" && !m.origin && <>
            {slots && view.slots[m.metric] && <Button size="xs" disabled={busy||m.metric===metric} onClick={()=>void act("map",m)}>本对话复验映射</Button>}
            <Button size="xs" disabled={busy} onClick={()=>void act("issue",m)}>签发一次性授权码</Button>
          </>}
          {["pending","approved"].includes(m.state) && <Button size="xs" disabled={busy} onClick={()=>void act("revoke",m)}>撤回</Button>}
        </div>
      </div>)}
    </>}
  </details>;
}
