import { useEffect, useState } from "react";
import { Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import type { StatusSnapshot } from "@/types/neural";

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
const checkNames: Record<string, string> = {
  citation: "引用", date: "日期", number: "数字", mom: "环比", yoy: "同比",
  messages: "时序消息", diagram: "图表结构", orders: "逐单对账", structure: "结构",
  scope: "变更范围", tests: "测试结果", json_keys: "JSON 键契约", csv_schema: "CSV 结构契约",
  python_ast_symbols: "Python AST 符号", non_regression: "非退化门禁",
};
type ShadowGap = { check_key: string; failures: number; samples: number; rate: number };
type ShadowRecord = { root_task_id: string; session_id: string; first_pass: boolean; duration_ms: number };
type ShadowSnapshot = { enabled: boolean; count: number; gaps: ShadowGap[]; recent: ShadowRecord[] };
const roles: Record<string, string> = {
  planning: "规划", decision: "总管", specialist: "专员", review: "复核", semantic: "语义复核", other: "其他",
};
type CostKey = keyof typeof costLabels;
type MetricKey = keyof typeof labels;
type Metric = { numerator: number | null; value: number | null; samples: number; target: number; target_kind: "relative" | "absolute_gt" | "absolute_gte";
  applicable?: number; missing?: Record<string, number>;
};
type OfflineEvalCase = {
  id: string;
  dimension: string;
  passed: boolean;
  latency_ms?: number;
  detail?: string;
};
type OfflineEvalReport = {
  mode: string;
  generated_at: string;
  total: number;
  passed: number;
  pass_rate: number;
  p50_latency_ms: number;
  p95_latency_ms: number;
  max_context_assembly_ms: number;
  cases: OfflineEvalCase[];
  history_count: number;
};
type Metrics = {
  turns: number; turn_limit: number; assessed_tasks: number; unassessed_tasks: number; visible_notices: number;
  metrics: Record<MetricKey, Metric>;
  offline_report?: OfflineEvalReport | null;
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
  const [shadow, setShadow] = useState<ShadowSnapshot | null>(null);
  const [shadowNotice, setShadowNotice] = useState("");
  const [purging, setPurging] = useState(false);
  const [revision, refresh] = useState(0);
  const [brainStatus, setBrainStatus] = useState<StatusSnapshot | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const url = "/api/evaluation?" + new URLSearchParams({ session_id: sessionId });
    void fetchJson<Metrics>(url, { signal })
      .then((data) => { if (!signal.aborted) setResult({ session: sessionId, data }); })
      .catch(() => { if (!signal.aborted) setResult({ session: sessionId, error: true }); });
    void fetchJson<ShadowSnapshot>("/api/shadow", { signal })
      .then((snap) => { if (!signal.aborted) setShadow(snap); })
      .catch(() => { if (!signal.aborted) setShadow(null); });
    void fetchJson<{ status: StatusSnapshot }>("/api/state?" + new URLSearchParams({ session_id: sessionId }), { signal })
      .then((snap) => { if (!signal.aborted) setBrainStatus(snap.status); })
      .catch(() => { if (!signal.aborted) setBrainStatus(null); });
    return () => controller.abort();
  }, [sessionId, revision]);

  async function purgeShadow(scope: "session" | "all") {
    setPurging(true);
    setShadowNotice("");
    try {
      const res = await fetchJson<{ ok: boolean; removed: number; remaining: number }>("/api/shadow/purge", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(scope === "session" ? { session_id: sessionId } : {}),
      });
      setShadowNotice(`已清空 ${res.removed} 条影子记录，剩余 ${res.remaining} 条。`);
      refresh((n) => n + 1);
    } catch {
      setShadowNotice("清空影子记录失败，请稍后重试。");
    } finally {
      setPurging(false);
    }
  }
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
      <div className="space-y-1.5 rounded-lg bg-[var(--bg-hover)] p-3 tabular-nums" data-testid="shadow-flywheel-card">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h4 className="font-medium text-[var(--fg-primary)]">
            影子观察飞轮 · {shadow ? (shadow.enabled ? "已开启" : "已关闭") : "读取中"}
          </h4>
          <span className="text-[11px]">累计样本 {shadow?.count ?? 0} 条</span>
        </div>
        {shadow && shadow.recent.length > 0 && (
          <p>
            近期首轮通过 {shadow.recent.filter((r) => r.first_pass).length}/{shadow.recent.length} 条（仅脱敏元数据，不修改产物）。
          </p>
        )}
        {shadow && shadow.gaps.length > 0 ? (
          <ul className="space-y-0.5 text-[11px]">
            {shadow.gaps.slice(0, 5).map((gap) => (
              <li key={gap.check_key}>
                高频薄弱项 · {checkNames[gap.check_key] ?? gap.check_key}：{gap.failures}/{gap.samples} 次（{(gap.rate * 100).toFixed(0)}%）
              </li>
            ))}
          </ul>
        ) : (
          <p>样本不足或暂无高频薄弱项。</p>
        )}
        <div className="flex flex-wrap gap-2 pt-1">
          <Button type="button" size="xs" variant="ghost" disabled={purging || !shadow?.count} onClick={() => void purgeShadow("session")}>
            清空本会话记录
          </Button>
          <Button type="button" size="xs" variant="ghost" disabled={purging || !shadow?.count} onClick={() => void purgeShadow("all")}>
            清空全部影子记录
          </Button>
        </div>
        {shadowNotice && <p role="status">{shadowNotice}</p>}
      </div>
      {brainStatus && (
        <div className="space-y-1.5 rounded-lg bg-[var(--bg-hover)] p-3 tabular-nums" data-testid="brain-runtime-card">
          <h4 className="font-medium text-[var(--fg-primary)]">大脑运行态</h4>
          <p>
            事前直觉：{brainStatus.pre_dispatch_intuition_enabled === false ? "已关闭" : "已开启"}
            {" · "}
            快通道：{brainStatus.fast_review_skip ? "已开启" : "已关闭"}
          </p>
          <p>
            大脑架构：{brainStatus.brain_mode === "associative_v3" ? "V3.0 全联想神经网络大脑（1+1+1 意识帧）" : (brainStatus.brain_mode ?? "V3.0 全联想大脑")}
            {brainStatus.frame_policy && (
              <>
                {" · "}意识帧目标 {(brainStatus.frame_policy.target_frame_tokens / 1000).toFixed(1)}k tok
                （回声 {brainStatus.frame_policy.echoic_cap_tokens} / 联想 {brainStatus.frame_policy.associative_cap_tokens} / 钉死 {brainStatus.frame_policy.invariants_cap_tokens}）
              </>
            )}
          </p>
          <p>
            语义向量：{brainStatus.health?.embedding_backend === "openai_compat"
              ? `远程语义 (${brainStatus.health.embedding_model || "embeddings"})`
              : brainStatus.health?.embedding_backend === "local_onnx"
                ? `本地 ONNX (${brainStatus.health.embedding_model || "onnx"})`
                : "显式降级词袋（建议配置 OPENAI_EMBEDDING_MODEL 或 LOCAL_ENCODER）"}
            {" · "}
            统一图谱：{brainStatus.unified_graph
              ? `${brainStatus.unified_graph.total_nodes} 节点 / ${brainStatus.unified_graph.total_edges} 突触`
              : "就绪"}
          </p>
          {brainStatus.model_tiers && Object.keys(brainStatus.model_tiers).length > 0 && (
            <p>
              模型分级：{Object.entries(brainStatus.model_tiers).map(([k, v]) => `${k}=${v}`).join("，")}
            </p>
          )}
          {brainStatus.latest_memory_funnel && Object.keys(brainStatus.latest_memory_funnel).length > 0 && (
            <p>
              记忆漏斗：{Object.entries(brainStatus.latest_memory_funnel).map(([k, v]) => `${k}=${v}`).join(" · ")}
            </p>
          )}
        </div>
      )}
      {brainStatus?.trust_tiers && brainStatus.trust_tiers.length > 0 && (
        <details className="space-y-2 rounded-lg bg-[var(--bg-hover)] p-3">
          <summary className="cursor-pointer font-medium text-[var(--fg-primary)]">
            渐进信任分级（Tier 0–3）
          </summary>
          <div className="mt-2 space-y-2">
            {brainStatus.trust_tiers.map((tier) => (
              <div key={tier.tier} className="space-y-0.5 border-t border-[var(--border-subtle)] pt-2 first:border-t-0 first:pt-0">
                <div className="flex flex-wrap items-center justify-between gap-1">
                  <span className="font-medium text-[var(--fg-primary)]">{tier.label}</span>
                  <span className="text-[11px]">{tier.require_approval ? "需授权/审批" : "免打扰自动"}</span>
                </div>
                <p className="text-[11px]">{tier.summary}</p>
                <p className="font-mono text-[10px] text-[var(--fg-muted)] break-all">
                  {tier.operations.join("、")}
                </p>
              </div>
            ))}
          </div>
        </details>
      )}
      {data && (
        <div className="space-y-1.5 rounded-lg bg-[var(--bg-hover)] p-3 tabular-nums" data-testid="offline-eval-card">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h4 className="font-medium text-[var(--fg-primary)]">离线基准评估报告</h4>
            {data.offline_report && (
              <span className="text-[11px]">
                历史 {data.offline_report.history_count} 份
              </span>
            )}
          </div>
          {data.offline_report ? (
            <>
              <p>
                通过 <strong className="text-[var(--fg-primary)]">{data.offline_report.passed}/{data.offline_report.total}</strong>
                {" "}（{(data.offline_report.pass_rate * 100).toFixed(1)}%）
                · 模式 {data.offline_report.mode}
              </p>
              <p>
                P50 {data.offline_report.p50_latency_ms.toFixed(1)} ms
                {" · "}P95 {data.offline_report.p95_latency_ms.toFixed(1)} ms
                {" · "}最大上下文装配 {data.offline_report.max_context_assembly_ms.toFixed(2)} ms
              </p>
              {data.offline_report.generated_at && (
                <p className="text-[11px] text-[var(--fg-muted)]">
                  生成于 {data.offline_report.generated_at.slice(0, 19).replace("T", " ")} UTC
                </p>
              )}
              {data.offline_report.cases.length > 0 && (
                <details className="pt-1">
                  <summary className="cursor-pointer text-[var(--fg-primary)]">
                    查看 {data.offline_report.cases.length} 项用例明细
                  </summary>
                  <ul className="mt-2 max-h-60 space-y-1 overflow-y-auto text-[11px]">
                    {data.offline_report.cases.map((c) => (
                      <li key={c.id} className="flex flex-wrap items-baseline justify-between gap-2 border-t border-[var(--border-subtle)] pt-1">
                        <span className="min-w-0">
                          <span className={c.passed ? "text-[var(--status-ok)]" : "text-[var(--status-danger)]"}>
                            {c.passed ? "通过" : "失败"}
                          </span>
                          {" · "}
                          <span className="font-mono text-[var(--fg-primary)]">{c.id}</span>
                          {c.dimension && <span className="text-[var(--fg-muted)]">（{c.dimension}）</span>}
                          {c.detail && <span className="block text-[var(--fg-muted)]">{c.detail}</span>}
                        </span>
                        {c.latency_ms != null && (
                          <span className="shrink-0 font-mono text-[var(--fg-muted)]">{c.latency_ms.toFixed(1)} ms</span>
                        )}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </>
          ) : (
            <p className="text-[var(--fg-muted)]">暂无离线基准评估报告（data/logs/eval/latest.json）。</p>
          )}
        </div>
      )}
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
