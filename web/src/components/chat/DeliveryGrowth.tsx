import { useState } from "react";
import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { Button } from "@/components/ui/primitives";

type Followup = { total:number; passed:number; corrected:number; complete:boolean };
type Policy = {
  approved?:number; id:string; kind:string; version:number; hint:string; samples:number; status:string;
  limit:number; days:number; sandbox:{baseline:number; passed:number; total:number};
  followup: Record<string,Followup>;
};
export type Growth = {
  enabled:boolean;
  roots:{root:string;kind:string;outcome:string;corrected:boolean;ended:number}[];
  profiles:{kind:string;risk:string;samples:number;recommended:string;hint:string;
    options:{writer:string;samples:number;first_pass:number;mean_ms:number|null}[]}[];
  candidates:Policy[];
};
type Props = { value:Growth; save:(action:string,data:Record<string,unknown>)=>Promise<boolean> };
const status:Record<string,string> = {
  pending:"待批准",active:"试用中",revoked:"已撤回",invalid:"依据已失效",expired:"试用结束",
  counterexample:"发现反例，已停用", passed:"通过", failed:"未通过", unknown:"待核实",
};
const kind = (id:string)=>id==="file"?"文档":"代码";
const writer = (id:string)=>id==="organ_code_hands"?"代码专员":"检索专员";

export function DeliveryGrowth({value,save}:Props) {
  const [withdrawRoot, setWithdrawRoot] = useState<string | null>(null);
  if(!value?.profiles) return null;
  return <details className="space-y-3 rounded-xl border border-[var(--border-subtle)] p-3">
    <summary className="cursor-pointer font-medium text-[var(--fg-primary)]">
      交付复盘 · {value.roots.length} 项任务 · {value.candidates.filter(c=>c.status==="pending").length} 个待审方法
    </summary>
    <p>{value.enabled?"按本对话的任务归并，重复步骤只计一次。":"允许本对话使用交付记录后，后续符合条件的交付可用于复盘。"}</p>
    {value.profiles.filter(p=>p.samples>0).map(p=><div key={p.kind}>
      <p>{kind(p.kind)} · {p.samples} 组独立材料 · {p.risk==="unknown"?"证据不足":p.risk==="high"?"注意返工":"常规核对"}</p>
      {p.options.map(o=><p key={o.writer}>{writer(o.writer)} · 首次通过 {o.first_pass}/{o.samples}
        {o.mean_ms!=null && " · 平均 "+(o.mean_ms/1000).toFixed(1)+" 秒"}</p>)}
      {p.recommended && <p>建议由{writer(p.recommended)}处理同类任务。</p>}
    </div>)}
    {value.candidates.map(c=><div className="space-y-1.5 border-t border-[var(--border-subtle)] pt-2" key={c.id}>
      <p className="font-medium">{kind(c.kind)}方法 v{c.version} · {status[c.status]||c.status}</p>
      <p>{c.hint}</p>
      <p>{c.samples} 组依据。合成题的提醒判断正确数从 {c.sandbox.baseline} 增至 {c.sandbox.passed}，共 {c.sandbox.total} 题。真实收益单独观察。</p>
      {c.status==="pending" && <Button size="xs" onClick={()=>void save("approve_global",{id:c.id})}>批准本对话试用 · 最多 {c.limit} 次，{c.days} 天</Button>}
      {c.status==="active" && <Button size="xs" variant="ghost" onClick={()=>void save("correct_global",{id:c.id})}>报告反例并停用</Button>}
      {["pending","active"].includes(c.status) && <Button size="xs" variant="ghost" onClick={()=>void save("revoke_global",{id:c.id})}>撤回方法</Button>}
      {c.approved!=null && Object.entries(c.followup).map(([days,f])=><p key={days}>
        {days} 天随访 · {f.total?"通过 "+f.passed+"/"+f.total+"，修订 "+f.corrected+" 次":"暂无样本"}{!f.complete && " · 未满观察期"}
      </p>)}
    </div>)}
    {value.roots.map(r=><div key={r.root} className="flex flex-wrap items-center justify-between gap-1">
      <span>{new Date(r.ended*1000).toLocaleString()} · {kind(r.kind)} · {r.corrected?"修订后":""}{status[r.outcome]} · {r.root.slice(-6)}</span>
      <Button size="xs" variant="ghost" onClick={()=>setWithdrawRoot(r.root)}>撤回依据</Button>
    </div>)}
    <ConfirmDialog
      open={withdrawRoot !== null}
      onOpenChange={(open)=>{ if(!open) setWithdrawRoot(null); }}
      title="撤回学习依据"
      description="撤回此项学习依据并停用依赖它的方法？交付文件会保留。"
      confirmLabel="撤回依据"
      tone="danger"
      onConfirm={()=>{
        if(!withdrawRoot) return;
        const root = withdrawRoot;
        setWithdrawRoot(null);
        void save("withdraw_global",{root});
      }}
    />
  </details>;
}
