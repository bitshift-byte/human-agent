import { useEffect, useState } from "react";
import { Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";

const labels = {
  manual_rework: "人工返工次数",
  cost_micros: "每目标平均模型费用",
  first_pass: "专员首轮完成率",
  repeated_errors: "同类错误复发率",
  elapsed_ms: "平均执行耗时",
  tokens: "决策调用 Token",
  proactive_helpful: "主动提醒有用率",
  autonomous_correction: "自主纠错成功率",
  skill_match: "技能匹配准确率",
};
const costLabels = {
  user_wait_ms: "等待用户", end_to_end_ms: "端到端用时",
  planning_tokens: "规划 Token", review_tokens: "复核 Token", specialist_tokens: "专员 Token",
};
const roles: Record<string, string> = {
  planning: "规划", decision: "总管", specialist: "专员", review: "复核", semantic: "语义复核", other: "其他",
};
type CostKey = keyof typeof costLabels;
type MetricKey = keyof typeof labels;
type Metric = { numerator: number | null; value: number | null; samples: number; target: number; target_kind: "relative" | "absolute_gt" | "absolute_gte";
  applicable?: number; missing?: Record<string, number>;
};
type Metrics = {
  turns: number; turn_limit: number; assessed_tasks: number; unassessed_tasks: number; visible_notices: number;
  metrics: Record<MetricKey, Metric>;
  phase78?: {methods:number; lessons:number; active:number; observed:number; forecasts:number};
  phase67?: {sources:number; completed:number; cleanups:number; checked:number; reviews:number; skills:number};
  phase6?: { enabled:boolean; training:boolean; previews:number; facts:number; nights:number; candidates:number;
    calibration:{ observed:number; missing:number; brier:number|null } };
  phase5?: {
    version: number; metrics: Record<MetricKey, Metric>; scope: string;
    cost_by_role_micros: Record<string, number>;
  };
  costs?: Record<CostKey, Pick<Metric, "value" | "samples">>;
  features: {
    skills: { drafts: number; verified: number; passed: number; samples: number };
    specialists: { passed: number; samples: number };
    goals: { completed: number; blocked: number; samples: number };
  };
};

function valueOf(key: MetricKey | CostKey, value: number | null) {
  if (value == null) return "暂无数据";
  if (key === "manual_rework") return value.toFixed(2) + " 轮";
  if (key === "cost_micros") return "¥" + (value / 1_000_000).toFixed(6);
  if (key.endsWith("_ms")) return value < 1000 ? Math.round(value) + " ms" : (value / 1000).toFixed(1) + " 秒";
  if (key.endsWith("tokens")) return Math.round(value).toLocaleString();
  return (value * 100).toFixed(1) + "%";
}

export function GrowthMetrics({ sessionId }: { sessionId: string }) {
  const [result, setResult] = useState<{ session: string; data?: Metrics; error?: boolean }>();
  const [revision, refresh] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const url = "/api/evaluation?" + new URLSearchParams({ session_id: sessionId });
    void fetchJson<Metrics>(url, { signal })
      .then((data) => { if (!signal.aborted) setResult({ session: sessionId, data }); })
      .catch(() => { if (!signal.aborted) setResult({ session: sessionId, error: true }); });
    return () => controller.abort();
  }, [sessionId, revision]);
  const current = result?.session === sessionId ? result : undefined;
  const data = current?.data;
  const features = data?.features;
  const phase = data?.phase5;
  return (
    <section aria-label="成长指标" className="min-w-0 space-y-3 text-xs leading-relaxed text-[var(--fg-secondary)]">
      <div className="flex items-center justify-between gap-2">
        <h3 className="font-semibold text-[var(--fg-primary)]">成长指标</h3>
        <Button type="button" size="xs" variant="ghost" onClick={() => refresh((n) => n + 1)}>刷新指标</Button>
      </div>
      {current?.error && <p role="alert">暂时无法读取记录，请刷新重试。</p>}
      {!current && <p role="status">正在读取本地记录…</p>}
      {data && features && (
        <>
          <p>当前会话最近 {data.turns} 轮，已评估 {data.assessed_tasks} 项任务，另有 {data.unassessed_tasks} 项缺少可用回执。</p>
          {phase && <p>第 {phase.version} 阶段口径。{phase.scope}</p>}
          {data.phase78 && <div className="space-y-1 rounded-lg bg-[var(--bg-hover)] p-3">
            <p>学习与模拟 · 当前对话</p>
            <p>已登记 {data.phase78.methods} 个方法，试用中 {data.phase78.active} 个，近期复测记录 {data.phase78.lessons} 份。</p>
            <p>近期预演含 {data.phase78.forecasts} 份预测，模拟与实际结果配对 {data.phase78.observed} 次。正式验收另看独立评估报告。</p>
          </div>}
          {data.phase67 && <div className="space-y-1 rounded-lg bg-[var(--bg-hover)] p-3">
            <h4 className="font-medium text-[var(--fg-primary)]">探索与学习 · 当前对话</h4>
            <p>{data.phase67.sources} 个有效来源 · 近期完成 {data.phase67.completed} 次隔离实验 · {data.phase67.cleanups} 次待清理</p>
            <p>近期核对子目标 {data.phase67.checked} 次 · 独立复核 {data.phase67.reviews} 次 · 试用中方法 {data.phase67.skills} 个</p>
            <p>这里只统计本地运行记录。正式盲评和 30 天观察单独核算。</p>
          </div>}
          {data.phase6 && <div className="space-y-1 rounded-lg bg-[var(--bg-hover)] p-3">
            <h4 className="font-medium text-[var(--fg-primary)]">决策预演 · {data.phase6.enabled ? "已开启" : "未开启"}</h4>
            <p>{data.phase6.facts} 条观察 · 近 {data.phase6.previews} 次预演 · {data.phase6.candidates} 条练习建议 · 近 {data.phase6.nights} 次夜间整合</p>
            <p>有验收结果 {data.phase6.calibration.observed} 次 · 未观测 {data.phase6.calibration.missing} 次 · Brier 分数 {data.phase6.calibration.brier?.toFixed(3) ?? "暂无数据"}</p>
            <p>只统计预演后实际派发的步骤。分数越低，预测越接近验收结果。正式对照评估单独进行。</p>
          </div>}
          <dl className="divide-y divide-[var(--border-subtle)] tabular-nums">
            {(Object.keys(labels) as MetricKey[]).map((key) => {
              const metric = (phase?.metrics ?? data.metrics)[key];
              if (!metric) return null;
              const sign = metric.target_kind === "absolute_gt" ? ">" :
                metric.target_kind === "absolute_gte" ? "≥" : metric.target > 0 ? "+" : "−";
              return (
                <div key={key} className="flex items-center justify-between gap-2 py-2">
                  <dt>
                    {labels[key]}
                    <span className="block text-[11px]">
                      {metric.applicable != null && `适用 ${metric.applicable} · `}有效 {metric.samples}
                      {metric.numerator != null && ` · 其中 ${metric.numerator} 次`}
                    </span>
                    {Object.entries(metric.missing ?? {}).map(([reason, count]) => (
                      <span key={reason} className="block text-[11px]">{reason} {count} 项</span>
                    ))}
                  </dt>
                  <dd className="text-right">
                    <strong className="font-medium text-[var(--fg-primary)]">{valueOf(key, metric.value)}</strong>
                    <span className="block text-[11px]">试验目标 {sign}{Math.round(Math.abs(metric.target) * 100)}%</span>
                  </dd>
                </div>
              );
            })}
          </dl>
          <p>目标需用同批任务对照验证。这里仅显示本地观测值。</p>
          <div className="space-y-1 border-t border-[var(--border-subtle)] pt-2 tabular-nums">
            <p>技能草案 {features.skills.drafts} 份，隔离验证通过 {features.skills.verified} 份。
              {features.skills.samples ? `复用通过 ${features.skills.passed}/${features.skills.samples} 次` : "暂无复用验收记录"}</p>
            <p>{features.specialists.samples
              ? `自主创建的专员完成 ${features.specialists.passed}/${features.specialists.samples} 项任务`
              : "暂无自建专员的任务回执"}</p>
            <p>{features.goals.samples
              ? `长期目标完成 ${features.goals.completed}/${features.goals.samples} 项，受阻 ${features.goals.blocked} 项`
              : "本对话暂无长期目标"}</p>
          </div>
          {data.costs && (
            <details>
              <summary className="cursor-pointer font-medium text-[var(--fg-primary)]">分项耗时与用量</summary>
              <dl className="mt-2 space-y-1 tabular-nums">
                {Object.entries(phase?.cost_by_role_micros ?? {}).map(([key, amount]) => (
                  <div key={key} className="flex justify-between gap-2">
                    <dt>{roles[key]}费用合计</dt><dd>{valueOf("cost_micros", amount)}</dd>
                  </div>
                ))}
                {(Object.keys(costLabels) as CostKey[]).map((key) => {
                  const cost = data.costs?.[key];
                  return cost && (
                    <div key={key} className="flex justify-between gap-2">
                      <dt>{costLabels[key]}</dt>
                      <dd>{valueOf(key, cost.value)} · 样本 {cost.samples}</dd>
                    </div>
                  );
                })}
              </dl>
            </details>
          )}
          <details>
            <summary className="cursor-pointer font-medium text-[var(--fg-primary)]">统计口径</summary>
            <div className="mt-2 space-y-1.5">
              <p>最多读取 {data.turn_limit} 轮。按有执行回执的根任务去重，首轮完成要求无续做、转派或已记录的纠正。耗时合计各专员执行时间。</p>
              <p>自主纠错只统计首轮失败、事先允许自动修复的任务。预算内无需人工介入并复验通过才算成功，事后纠正会撤回成绩。</p>
              <p>技能匹配按事先标注的可选集合评分，含不应选择或应拒绝迁移的反例。日常会话未经标注，不用技能加载次数代替准确率。</p>
              <p>复发率统计同一专员上次同类任务失败后，再次出现同类错误的比例。旧回执缺少错误分类时不比较。</p>
              <p>Token 仅统计有用量回执的总管决策调用，不含路由、规划、复核和专员执行。提醒取当前可见的 {data.visible_notices} 条通知，按明确评价计算，有用计正向，忽略或静音计负向。</p>
            </div>
          </details>
        </>
      )}
    </section>
  );
}
