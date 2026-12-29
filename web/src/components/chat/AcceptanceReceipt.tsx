import { Badge } from "@/components/ui/primitives";

type Status = "passed" | "failed" | "unknown";
type Check = {
  key: string; status: Status; detail: string;
  layer?: "facts" | "contract" | "semantic";
  severity?: "hard" | "soft";
  evidence?: string;
  fix_hint?: string;
  proposal?: {line:number; original:string; suggestion:string};
  differences?: {sheet:string;cell:string;old:string|number;value:string|number;source?:string;affected?:string[]}[];
  runs?: {stage:string;count:number;failures:number;skipped:number;duration_ms:number}[];
};
export type Audit = {
  artifact_digest?: string; rule?: { unit: string }; method?: { checklist?:string; selected?: string; loaded: boolean };
  patch?: { lines: number[]; before: string; after: string; fields?:{field:string;line:number;old:string;value:string;source:string}[] };
  outcome?: Status; checks?: Check[]; first_checks?: Check[];
  corrected?: boolean; repair_count?: number; published?: boolean;
  regression_blocked?: string[];
  tier?: number;
  judge_tokens?: number | null;
  judge_duration_ms?: number | null;
};
export type Requirements = {
  repairable?: boolean; kind?: string; required?: string[]; sources?: { path: string }[];
  title?: string; contains?: string; date_line?: number; line_count?: number;
};
export type Risk = { key: string; samples: number; passed: number; risk: boolean; unknown: boolean; hint: string };
export type Match = { decision?: string; selected?: string; loaded?: string[]; verdict?: Status; question?: string };

const names: Record<string, string> = {
  execution:"执行结果", messages:"时序消息", render:"图表显示", diagram:"图表结构", orders:"逐单对账",
  regression:"回归与反例", before:"初次复现", repeat:"再次复现", after:"修订复验", hidden:"独立反例",
  mom: "环比", yoy: "同比", causality: "因果依据", semantic: "独立语义复核",
  path: "文件与版本", structure: "行数", title: "标题", date: "日期", number: "数字", section: "章节",
  citation: "引用", phrase: "指定短语", contains: "指定短语", version: "代码版本", tests: "测试结果",
  scope: "变更范围", review: "人工复核", publication: "交付", sheet: "工作表", rows: "数据行数",
  key: "主键", primary_key: "主键", formula: "公式", total: "汇总值", headers: "列名",
  non_regression: "非退化门禁", json_keys: "JSON 键契约", csv_schema: "CSV 结构契约",
  python_ast_symbols: "Python AST 符号", regex_match: "模式匹配", regex_forbid: "禁用模式",
  numeric_tolerance: "数值容差", file_nonempty: "文件非空", line_count: "行数范围",
  source_contains: "来源核对", command_exit_zero: "命令退出码",
  meets_request: "需求与事实核对", artifact_exists: "产物落盘",
};
const LAYER_LABELS: Record<"facts" | "contract" | "semantic", string> = {
  facts: "客观底线",
  contract: "显式契约",
  semantic: "独立只读复核",
};
const states = { passed: "通过", failed: "不通过", unknown: "待核对" };
const choices: Record<string, string> = {
  selected: "已选定技能", ambiguous: "有多种格式可选", override: "本次要求优先，跳过旧格式",
  forbidden: "当前专员无权使用该技能", transfer_required: "需授权后才能迁移", unavailable: "技能暂不可用",
};

export function CheckPlan({ spec, path }: { spec: Requirements; path: string }) {
  return <div className="space-y-0.5">
    {path && <p>交付文件 · {path}</p>}
    {!!spec.sources?.length && <p>核对来源 · {spec.sources.map(s => s.path).join("、")}</p>}
    <p>逐项核对 · {spec.required?.map(key => names[key] ?? key).join("、") || "人工验收"}</p>
    {!!spec.title && <p>首行标题 · {spec.title}</p>}
    {!!spec.contains && <p>首两行须包含「{spec.contains}」</p>}
    {!!spec.line_count && <p>共 {spec.line_count} 行{spec.date_line ? "，第 " + spec.date_line + " 行为日期" : ""}</p>}
  </div>;
}

export function AcceptanceReceipt({ audit }: { audit?: Audit }) {
  if (!audit?.outcome) return null;
  const status = audit.outcome;
  const hasLayers = Boolean(audit.checks?.some((c) => c.layer));
  const renderCheck = (c: Check, i: number) => (
    <div key={`${c.key}-${i}`} className="mt-1.5">
      <Badge tone={c.status === "passed" ? "ok" : c.status === "failed" ? "warn" : "neutral"}>{states[c.status]}</Badge>
      <span className="ml-1.5">{names[c.key] ?? c.key} · {c.detail}</span>
      {c.evidence && <p className="mt-0.5 break-all text-[11px] text-[var(--fg-muted)]">依据：{c.evidence}</p>}
      {c.fix_hint && <p className="mt-0.5 text-[11px] text-[var(--status-warn)]">建议：{c.fix_hint}</p>}
      {c.proposal && <div className="mt-1"><p>第 {c.proposal.line} 行 · {c.proposal.original}</p>
        <p>待人工复核的建议 · {c.proposal.suggestion}</p></div>}
      {c.differences?.map((d, j) => <p key={j}>{d.sheet} {d.cell} · {String(d.old)} → {String(d.value)} {d.source}
        {!!d.affected?.length && " · 影响 " + d.affected.join("、")}</p>)}
      {c.runs?.map((r) => <p key={r.stage}>{names[r.stage] ?? r.stage} · 共 {r.count} 项，失败 {r.failures} 项，跳过 {r.skipped} 项 · {r.duration_ms} ms</p>)}
    </div>
  );
  return <details className="rounded-lg bg-[var(--bg-hover)] px-3 py-2" open={status !== "passed" || !!audit.corrected}>
    <summary className="cursor-pointer font-medium text-[var(--fg-primary)]">
      独立验收 · {audit.corrected ? "纠错后通过" : states[status]}
      {audit.tier != null && <span className="ml-1.5 font-normal text-[var(--fg-muted)]">Tier {audit.tier}</span>}
    </summary>
    {audit.rule && <p>已应用月报偏好 · 金额用{audit.rule.unit}</p>}
    {audit.method && <p>跨任务方法 · {audit.method.checklist || "环比"} · {audit.method.loaded ? "已加载并复验" : "本次未使用"}</p>}
    {!!audit.regression_blocked?.length && (
      <p className="mt-1.5 font-medium text-[var(--status-warn)]">
        非退化门禁已拦截：{audit.regression_blocked.map(key => names[key] ?? key).join("、")}
      </p>
    )}
    {audit.first_checks?.filter(c => c.status !== "passed").map((c, i) =>
      <p key={i} className="mt-1.5">首次核对 · {names[c.key] ?? c.key} · {c.detail}</p>)}
    {audit.corrected && <p className="my-1.5">已修订 {audit.repair_count} 次，交付后重新读取了文件。</p>}
    {audit.patch && <p>修订第 {audit.patch.lines.join("、")} 行 · 版本 {audit.patch.before.slice(0,8)} → {audit.patch.after.slice(0,8)}</p>}
    {audit.patch?.fields?.map(f=><p key={f.field}>第 {f.line} 行 · {names[f.field]??f.field} {f.old} → {f.value} · {f.source}</p>)}
    {hasLayers ? (
      (["facts", "contract", "semantic"] as const).map((layer) => {
        const group = (audit.checks ?? []).filter((c) => (c.layer ?? "facts") === layer);
        if (!group.length) return null;
        return (
          <div key={layer} className="mt-2 border-t border-[var(--border-subtle)] pt-1.5">
            <p className="text-[11px] font-medium text-[var(--fg-muted)]">{LAYER_LABELS[layer]}</p>
            {group.map(renderCheck)}
          </div>
        );
      })
    ) : (
      audit.checks?.map(renderCheck)
    )}
    {audit.judge_duration_ms != null && (
      <p className="mt-1.5 text-[11px] tabular-nums text-[var(--fg-muted)]">
        独立复核耗时 {(audit.judge_duration_ms / 1000).toFixed(1)}s
        {audit.judge_tokens ? ` · ${audit.judge_tokens.toLocaleString()} tok` : ""}
      </p>
    )}
  </details>;
}

export function DecisionEvidence({ risks, match }: { risks?: Risk[]; match?: Match }) {
  return <>
    {!!risks?.length && <details>
      <summary className="cursor-pointer font-medium text-[var(--fg-primary)]">派发前核对 · {risks.some(r => r.risk) ? "有易错项" : "同类任务记录"}</summary>
      <p className="mt-2">按本项目、专员和任务类型统计首次核对结果。记录不足 5 条时暂不判断。</p>
      {risks.map(r => <p key={r.key} className="mt-1.5 tabular-nums">
        {names[r.key] ?? r.key} · {r.passed}/{r.samples} 通过 · {r.unknown ? "样本不足" : r.hint || "无需额外提醒"}
      </p>)}
    </details>}
    {match?.decision && choices[match.decision] && <div className="space-y-1">
      <p className="font-medium text-[var(--fg-primary)]">技能匹配 · {choices[match.decision]}</p>
      {match.question && <p>{match.question}</p>}
      {match.selected && <p>{match.selected} · {match.loaded?.includes(match.selected) ? "已加载" : "未加载"} ·
        使用效果{states[match.verdict ?? "unknown"]}</p>}
    </div>}
  </>;
}
