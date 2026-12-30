import { useEffect, useMemo, useState } from "react";
import { motion } from "motion/react";
import * as Dialog from "@radix-ui/react-dialog";
import {
  Eye,
  EyeOff,
  History,
  LayoutGrid,
  ListFilter,
  Loader2,
  Moon,
  RefreshCw,
  Search,
  Table2,
  X,
} from "lucide-react";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import { SynapticCanvas } from "@/components/neurons/SynapticCanvas";
import { NeuronDetailPanel } from "@/components/neurons/NeuronDetailPanel";
import { Badge, Button } from "@/components/ui/primitives";
import { cn, formatRelativeTime } from "@/lib/utils";
import type { BiTemporalEdge, MemoryEpisodeDetail } from "@/types/neural";

type SubView = "graph" | "directory" | "facts";
type TypeFilter = "all" | "habit" | "concept" | "organ" | "peer";

const TYPE_LABELS: Record<string, string> = {
  concept: "主题概念",
  habit: "长期偏好",
  organ: "手脚专员",
  peer: "协作同伴",
};

export function NeuronsPage() {
  const [subView, setSubView] = useState<SubView>("graph");
  const [typeFilter, setTypeFilter] = useState<TypeFilter>("all");
  const [showExpired, setShowExpired] = useState(false);
  const [query, setQuery] = useState("");
  const [facts, setFacts] = useState<BiTemporalEdge[]>([]);
  const [factsLoading, setFactsLoading] = useState(false);
  const [factsError, setFactsError] = useState("");
  const [includeHistoricalFacts, setIncludeHistoricalFacts] = useState(true);
  const [factsRevision, setFactsRevision] = useState(0);
  const [inspectedEpisode, setInspectedEpisode] = useState<MemoryEpisodeDetail | null>(null);

  const precompiler = useNeuralStore((s) => s.precompiler);
  const semanticRetrievalEnabled = useNeuralStore((s) => s.semanticRetrievalEnabled);
  const unifiedGraphStats = useNeuralStore((s) => s.unifiedGraphStats);
  const fetchMemoryEpisode = useNeuralStore((s) => s.fetchMemoryEpisode);

  useEffect(() => {
    if (subView !== "facts") return;
    const controller = new AbortController();
    setFactsLoading(true);
    setFactsError("");
    const url = `/api/memory/facts?include_historical=${includeHistoricalFacts ? "1" : "0"}`;
    void fetchJson<{ facts: BiTemporalEdge[] }>(url, { signal: controller.signal })
      .then((res) => {
        if (!controller.signal.aborted) setFacts(res.facts ?? []);
      })
      .catch((err) => {
        if (!controller.signal.aborted) {
          setFactsError(err instanceof Error ? err.message : "读取项目事实失败。");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setFactsLoading(false);
      });
    return () => controller.abort();
  }, [subView, includeHistoricalFacts, factsRevision]);

  const filteredFacts = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return facts;
    return facts.filter(
      (f) =>
        f.fact_text.toLowerCase().includes(q) ||
        f.src_id.toLowerCase().includes(q) ||
        f.dst_id.toLowerCase().includes(q) ||
        f.relation.toLowerCase().includes(q)
    );
  }, [facts, query]);

  const openEpisode = async (episodeId: string) => {
    const ep = await fetchMemoryEpisode(episodeId.replace(/^mem:\/\/ep\//, ""));
    if (ep) setInspectedEpisode(ep);
  };

  const neurons = useNeuralStore((s) => s.neurons);
  const synapses = useNeuralStore((s) => s.synapses);
  const selectedNeuronId = useNeuralStore((s) => s.selectedNeuronId);
  const selectNeuron = useNeuralStore((s) => s.selectNeuron);
  const latestTrace = useNeuralStore((s) => s.latestTrace);
  const isSleeping = useNeuralStore((s) => s.isSleeping);
  const runSleepCycle = useNeuralStore((s) => s.runSleepCycle);
  const latestSleepReport = useNeuralStore((s) => s.latestSleepReport);
  const dismissSleepReport = useNeuralStore((s) => s.dismissSleepReport);

  const visibleSynapses = useMemo(
    () =>
      showExpired ? synapses : synapses.filter((s) => s.status !== "expired"),
    [synapses, showExpired]
  );

  const litMap = useMemo(() => {
    const map = new Map<string, number>();
    for (const item of latestTrace?.top_nodes ?? []) {
      map.set(item.neuron.neuron_id, item.energy);
    }
    return map;
  }, [latestTrace]);

  const traversedSet = useMemo(
    () => new Set(latestTrace?.traversed_edges ?? []),
    [latestTrace]
  );

  const selectedNeuron = useMemo(
    () =>
      neurons.find((n) => n.neuron_id === selectedNeuronId) ??
      neurons[0] ??
      null,
    [neurons, selectedNeuronId]
  );

  const filteredDirectoryNeurons = useMemo(() => {
    const q = query.trim().toLowerCase();
    return neurons
      .filter((n) => typeFilter === "all" || n.neuron_type === typeFilter)
      .filter((n) => {
        if (!q) return true;
        return (
          n.title.toLowerCase().includes(q) ||
          n.neuron_id.toLowerCase().includes(q) ||
          n.core_summary.toLowerCase().includes(q) ||
          n.trigger_cues.some((c) => c.toLowerCase().includes(q))
        );
      })
      .sort((a, b) => b.activation_count - a.activation_count);
  }, [neurons, typeFilter, query]);

  const activeSynCount = synapses.filter((s) => s.status === "active").length;
  const trialSynCount = synapses.filter((s) => s.status === "trial").length;
  const expiredSynCount = synapses.filter((s) => s.status === "expired").length;

  const habitCount = neurons.filter((n) => n.neuron_type === "habit").length;
  const conceptCount = neurons.filter((n) => n.neuron_type === "concept").length;
  const organCount = neurons.filter((n) => n.neuron_type === "organ").length;
  const peerCount = neurons.filter((n) => n.neuron_type === "peer").length;

  const filterItems: Array<{ id: TypeFilter; label: string; count: number }> = [
    { id: "all", label: "全部", count: neurons.length },
    { id: "habit", label: "长期偏好", count: habitCount },
    { id: "concept", label: "主题概念", count: conceptCount },
    { id: "organ", label: "手脚专员", count: organCount },
    ...(peerCount > 0 ? [{ id: "peer" as const, label: "协作同伴", count: peerCount }] : []),
  ];

  return (
    <div className="flex-1 overflow-y-auto px-4 pb-10 pt-4 sm:px-8">
      <div className="mx-auto max-w-[90rem] space-y-5">
        {/* Page Header */}
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div className="space-y-1">
            <h2 className="text-[24px] font-semibold tracking-[-0.025em] text-[var(--fg-primary)]">
              神经突触与记忆图谱
            </h2>
            <p className="text-[13.5px] text-[var(--fg-secondary)]">
              查看系统记住的长期偏好、主题概念与专员关联权重；常用经验会自动加固，失效连接在整理时清理。
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2.5">
            <Button
              variant="secondary"
              size="sm"
              disabled={isSleeping}
              onClick={() => void runSleepCycle()}
            >
              {isSleeping ? (
                <Loader2 className="h-4 w-4 animate-spin" />
              ) : (
                <Moon className="h-4 w-4" />
              )}
              <span>{isSleeping ? "正在整理..." : "立即整理记忆"}</span>
            </Button>

            <div className="inline-flex items-center rounded-full bg-[var(--bg-elevated)] p-1 text-[13px]">
              {[
                { id: "graph" as const, label: "关系图谱", Icon: LayoutGrid },
                { id: "directory" as const, label: "列表检索", Icon: Table2 },
                { id: "facts" as const, label: "项目事实库", Icon: History },
              ].map(({ id, label, Icon }) => {
                const active = subView === id;
                return (
                  <button
                    key={id}
                    type="button"
                    onClick={() => setSubView(id)}
                    className={cn(
                      "relative flex items-center gap-1.5 rounded-full px-3.5 py-1.5 font-medium transition-colors cursor-pointer",
                      active ? "text-[var(--fg-primary)]" : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                    )}
                  >
                    {active && (
                      <motion.span
                        layoutId="neurons-subview-pill"
                        transition={{ type: "spring", stiffness: 460, damping: 36 }}
                        aria-hidden="true"
                        className="absolute inset-0 rounded-full bg-[var(--bg-segment)] shadow-[var(--shadow-float)]"
                      />
                    )}
                    <Icon className={cn("relative z-10 h-3.5 w-3.5", active && "text-[var(--accent-primary)]")} />
                    <span className="relative z-10">{label}</span>
                  </button>
                );
              })}
            </div>
          </div>
        </div>

        {/* Sleep Consolidation Report Banner */}
        {latestSleepReport && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--accent-primary-container)]/50 bg-[var(--accent-neural-soft)] px-4 py-3 text-xs">
            <div className="space-y-0.5">
              <div className="font-semibold text-[var(--accent-neural-ink)]">
                记忆整理已完成
              </div>
              <div className="text-[var(--fg-secondary)]">
                {latestSleepReport.summary}（新增经验{" "}
                <strong className="font-mono tabular-nums">
                  {latestSleepReport.distilled_count}
                </strong>{" "}
                · 合并同类{" "}
                <strong className="font-mono tabular-nums">
                  {latestSleepReport.merged_count}
                </strong>{" "}
                · 衰减{" "}
                <strong className="font-mono tabular-nums">
                  {latestSleepReport.decayed_count}
                </strong>{" "}
                · 清理{" "}
                <strong className="font-mono tabular-nums">
                  {latestSleepReport.pruned_count}
                </strong>
                ）
              </div>
            </div>
            <Button variant="ghost" size="icon" onClick={dismissSleepReport} aria-label="关闭整理报告">
              <X className="h-4 w-4" />
            </Button>
          </div>
        )}

        {/* Unified Memory Graph Summary Strip (4 Node Kinds x 4 Synapse Kinds) */}
        {unifiedGraphStats && unifiedGraphStats.total_nodes > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-2.5 text-xs">
            <span className="font-semibold text-[var(--fg-primary)]">
              V3.0 统一联想图谱（{unifiedGraphStats.total_nodes} 节点 · {unifiedGraphStats.total_edges} 突触）
            </span>
            <div className="flex flex-wrap gap-x-3 gap-y-1 font-mono text-[11px] tabular-nums text-[var(--fg-secondary)]">
              <span>经历 {unifiedGraphStats.nodes_by_kind?.episode ?? 0}</span>
              <span>事实 {unifiedGraphStats.nodes_by_kind?.fact ?? 0}</span>
              <span>习惯 {unifiedGraphStats.nodes_by_kind?.habit ?? 0}</span>
              <span>专员/同伴 {unifiedGraphStats.nodes_by_kind?.actor ?? 0}</span>
              <span className="text-[var(--fg-muted)]">|</span>
              <span>RELATES_TO {unifiedGraphStats.edges_by_kind?.RELATES_TO ?? 0}</span>
              <span>SUPERSEDES {unifiedGraphStats.edges_by_kind?.SUPERSEDES ?? 0}</span>
              <span>SOLVED_BY {unifiedGraphStats.edges_by_kind?.SOLVED_BY ?? 0}</span>
              <span>CO_ACTIVATED {unifiedGraphStats.edges_by_kind?.CO_ACTIVATED ?? 0}</span>
            </div>
          </div>
        )}

        {/* 4 KPI Metric Cards */}
        <section aria-label="图谱统计指标" className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {[
            { label: "记忆与节点总数", value: neurons.length, dot: "bg-[var(--accent-primary)]", numClass: "text-[var(--fg-primary)]" },
            { label: "正式生效连接", value: activeSynCount, dot: "bg-[var(--status-ok)]", numClass: "text-[var(--status-ok)]" },
            { label: "观察试用中", value: trialSynCount, dot: "bg-[var(--status-warn)]", numClass: "text-[var(--status-warn)]" },
            { label: "已停用历史连线", value: expiredSynCount, dot: "bg-[var(--fg-muted)]", numClass: "text-[var(--fg-muted)]" },
          ].map((stat) => (
            <div key={stat.label} className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 shadow-[var(--shadow-card)]">
              <div className="flex items-center gap-1.5 text-xs font-medium text-[var(--fg-secondary)]">
                <span className={cn("h-1.5 w-1.5 rounded-full", stat.dot)} aria-hidden="true" />
                <span>{stat.label}</span>
              </div>
              <div className={cn("mt-2 text-[28px] font-semibold leading-none tracking-tight tabular-nums", stat.numClass)}>
                {stat.value}
              </div>
            </div>
          ))}
        </section>

        {/* Filter Chips & Edge Legend */}
        <div className="flex flex-wrap items-center justify-between gap-3 text-xs">
          {subView === "facts" ? (
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={semanticRetrievalEnabled ? "ok" : "neutral"}>
                {semanticRetrievalEnabled ? "本地 ONNX 语义检索：已启用" : "语义检索：标准混合检索"}
              </Badge>
              <Badge tone={precompiler?.compiled ? "neural" : "neutral"}>
                {precompiler?.compiled
                  ? `睡眠预编译：${formatRelativeTime(precompiler.compiled_at)}`
                  : "睡眠预编译：尚未生成"}
              </Badge>
              <button
                type="button"
                onClick={() => setIncludeHistoricalFacts((v) => !v)}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-full border px-3 py-1 font-medium cursor-pointer",
                  includeHistoricalFacts
                    ? "border-[var(--accent-primary)] bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)]"
                    : "border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-secondary)]"
                )}
              >
                <History className="h-3.5 w-3.5" />
                <span>{includeHistoricalFacts ? "包含已替代旧事实" : "仅生效中事实"}</span>
              </button>
              <Button
                type="button"
                size="xs"
                variant="secondary"
                disabled={factsLoading}
                onClick={() => setFactsRevision((n) => n + 1)}
              >
                <RefreshCw className={cn("h-3 w-3", factsLoading && "animate-spin")} />
                <span>刷新事实</span>
              </Button>
            </div>
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <span className="mr-0.5 inline-flex items-center gap-1 text-[var(--fg-muted)]">
                <ListFilter className="h-3.5 w-3.5" />
                <span>分类</span>
              </span>
              {filterItems.map((f) => {
                const selected = typeFilter === f.id;
                return (
                  <button
                    key={f.id}
                    type="button"
                    aria-pressed={selected}
                    onClick={() => setTypeFilter(f.id)}
                    className={cn(
                      "inline-flex items-center gap-1 rounded-full px-3.5 py-1.5 font-medium transition-colors duration-150 tabular-nums cursor-pointer",
                      selected
                        ? "bg-[var(--accent-inverse)] text-[var(--accent-inverse-fg)] shadow-[var(--shadow-card)]"
                        : "border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-primary)] hover:bg-[var(--bg-sidebar)]"
                    )}
                  >
                    <span>{f.label}</span>
                    <span className={cn("font-mono text-[11px]", selected ? "opacity-80" : "text-[var(--fg-muted)]")}>
                      ({f.count})
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          {subView === "graph" ? (
            <div className="flex flex-wrap items-center gap-4 text-xs text-[var(--fg-secondary)]">
              <span className="inline-flex items-center gap-1.5">
                <span className="inline-block w-4 border-t-2 border-[var(--status-ok)]" />
                <span>正式连接</span>
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="inline-block w-4 border-t-2 border-dashed border-[var(--status-warn)]" />
                <span>试用期</span>
              </span>
              {expiredSynCount > 0 && (
                <button
                  type="button"
                  onClick={() => setShowExpired((v) => !v)}
                  className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1 text-xs font-medium text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] cursor-pointer"
                >
                  {showExpired ? (
                    <Eye className="h-3.5 w-3.5" />
                  ) : (
                    <EyeOff className="h-3.5 w-3.5" />
                  )}
                  <span>{showExpired ? "显示已停用" : "隐藏已停用"}</span>
                </button>
              )}
            </div>
          ) : (
            <div className="relative w-full sm:w-72">
              <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--fg-muted)]" />
              <input
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="搜索名称、关键词或内容..."
                className="w-full rounded-xl bg-[var(--bg-elevated)] py-1.5 pl-8.5 pr-3 text-xs text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-primary)]/50"
              />
            </div>
          )}
        </div>

        {/* Main Content: Graph Split vs Directory Table vs Bi-Temporal Facts */}
        {subView === "graph" ? (
          <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
            <div className="lg:col-span-8">
              <SynapticCanvas
                neurons={neurons}
                synapses={visibleSynapses}
                selectedNeuronId={selectedNeuron?.neuron_id ?? null}
                onSelectNeuron={(id) => selectNeuron(id)}
                litMap={litMap}
                traversedSet={traversedSet}
                typeFilter={typeFilter}
              />
            </div>
            <div className="lg:col-span-4">
              <NeuronDetailPanel
                neuron={selectedNeuron}
                allNeurons={neurons}
                synapses={synapses}
                onSelectNeuron={(id) => selectNeuron(id)}
              />
            </div>
          </div>
        ) : subView === "facts" ? (
          <div className="space-y-4">
            {precompiler?.compiled && (
              <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-xs shadow-[var(--shadow-card)] space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-semibold text-[var(--fg-primary)]">睡眠预编译工作区摘要</span>
                  {precompiler.compiled_at && (
                    <span className="font-mono text-[11px] text-[var(--fg-muted)]">
                      编译时间：{precompiler.compiled_at}
                    </span>
                  )}
                </div>
                <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                  {precompiler.map && (
                    <div className="rounded-lg bg-[var(--bg-sidebar)] p-2.5 text-[var(--fg-secondary)]">
                      <div className="mb-0.5 text-[10px] font-medium text-[var(--fg-muted)]">目录与测试命令</div>
                      <div className="whitespace-pre-wrap">{precompiler.map}</div>
                    </div>
                  )}
                  {precompiler.rules && (
                    <div className="rounded-lg bg-[var(--bg-sidebar)] p-2.5 text-[var(--fg-secondary)]">
                      <div className="mb-0.5 text-[10px] font-medium text-[var(--fg-muted)]">生效规则</div>
                      <div className="whitespace-pre-wrap">{precompiler.rules}</div>
                    </div>
                  )}
                  {precompiler.pitfalls && (
                    <div className="rounded-lg bg-[var(--bg-sidebar)] p-2.5 text-[var(--fg-secondary)]">
                      <div className="mb-0.5 text-[10px] font-medium text-[var(--fg-muted)]">高频避坑</div>
                      <div className="whitespace-pre-wrap">{precompiler.pitfalls}</div>
                    </div>
                  )}
                  {precompiler.digest && (
                    <div className="rounded-lg bg-[var(--bg-sidebar)] p-2.5 text-[var(--fg-secondary)]">
                      <div className="mb-0.5 text-[10px] font-medium text-[var(--fg-muted)]">工作区精炼摘要</div>
                      <div className="whitespace-pre-wrap">{precompiler.digest}</div>
                    </div>
                  )}
                </div>
              </div>
            )}

            {factsError && (
              <p role="alert" className="rounded-xl border border-[var(--status-danger)]/30 bg-[var(--status-danger-soft)] px-4 py-3 text-xs text-[var(--status-danger)]">
                {factsError}
              </p>
            )}

            <div className="overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]">
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="border-b border-[var(--border-subtle)] bg-[var(--bg-sidebar)] text-xs font-medium text-[var(--fg-secondary)]">
                      <th className="px-4 py-3">状态</th>
                      <th className="px-3 py-3">事实内容</th>
                      <th className="px-3 py-3">关系三元组</th>
                      <th className="px-3 py-3 text-right">置信/权重</th>
                      <th className="px-3 py-3">有效区间</th>
                      <th className="px-4 py-3 text-right">溯源</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--border-subtle)]">
                    {factsLoading && filteredFacts.length === 0 ? (
                      <tr>
                        <td colSpan={6} className="py-10 text-center text-[var(--fg-muted)]">
                          正在读取项目事实库…
                        </td>
                      </tr>
                    ) : filteredFacts.length > 0 ? (
                      filteredFacts.map((fact) => {
                        const active = !fact.valid_until;
                        return (
                          <tr key={fact.edge_id} className={cn(!active && "opacity-70")}>
                            <td className="px-4 py-3 whitespace-nowrap">
                              <Badge tone={active ? "ok" : "neutral"}>
                                {active ? "生效中" : "已替代"}
                              </Badge>
                            </td>
                            <td className="max-w-md px-3 py-3 text-[var(--fg-primary)]">
                              <div className={cn(!active && "line-through text-[var(--fg-muted)]")}>
                                {fact.fact_text}
                              </div>
                              {fact.superseded_by && (
                                <div className="mt-0.5 font-mono text-[10px] text-[var(--fg-muted)]">
                                  替代者：{fact.superseded_by}
                                </div>
                              )}
                            </td>
                            <td className="max-w-[260px] px-3 py-3 font-mono text-[11px] text-[var(--fg-secondary)]">
                              <div className="truncate" title={`${fact.src_id} -> ${fact.relation} -> ${fact.dst_id}`}>
                                {fact.src_id} · {fact.relation} · {fact.dst_id}
                              </div>
                            </td>
                            <td className="px-3 py-3 text-right font-mono tabular-nums text-[var(--fg-secondary)] whitespace-nowrap">
                              {fact.confidence.toFixed(2)} / {fact.weight.toFixed(2)}
                            </td>
                            <td className="px-3 py-3 font-mono text-[10px] text-[var(--fg-muted)] whitespace-nowrap">
                              <div>起：{formatRelativeTime(fact.valid_from)}</div>
                              {fact.valid_until && <div>止：{formatRelativeTime(fact.valid_until)}</div>}
                            </td>
                            <td className="px-4 py-3 text-right whitespace-nowrap">
                              {fact.source_episode_id ? (
                                <button
                                  type="button"
                                  onClick={() => void openEpisode(fact.source_episode_id!)}
                                  className="font-mono text-[11px] text-[var(--accent-neural)] hover:underline cursor-pointer"
                                >
                                  原文
                                </button>
                              ) : (
                                <span className="text-[var(--fg-muted)]">—</span>
                              )}
                            </td>
                          </tr>
                        );
                      })
                    ) : (
                      <tr>
                        <td colSpan={6} className="py-12 text-center text-sm text-[var(--fg-muted)]">
                          暂无匹配的双时间项目事实记录。
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        ) : (
          <div className="overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]">
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] bg-[var(--bg-sidebar)] text-xs font-medium text-[var(--fg-secondary)]">
                    <th className="px-4 py-3">名称</th>
                    <th className="px-3 py-3">分类</th>
                    <th className="px-3 py-3">触发关键词</th>
                    <th className="px-3 py-3">内容摘要</th>
                    <th className="px-3 py-3 text-right">命中次数</th>
                    <th className="px-4 py-3 text-right">最近使用</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {filteredDirectoryNeurons.map((n) => (
                    <tr
                      key={n.neuron_id}
                      onClick={() => {
                        selectNeuron(n.neuron_id);
                        setSubView("graph");
                      }}
                      className="cursor-pointer transition-colors hover:bg-[var(--bg-sidebar)]/75"
                    >
                      <td className="px-4 py-3 font-semibold text-[var(--fg-primary)]">
                        {n.title}
                      </td>
                      <td className="px-3 py-3">
                        <Badge
                          tone={
                            n.neuron_type === "habit"
                              ? "neural"
                              : n.neuron_type === "organ"
                              ? "ok"
                              : n.neuron_type === "concept"
                              ? "tertiary"
                              : "neutral"
                          }
                        >
                          {TYPE_LABELS[n.neuron_type] ?? n.neuron_type}
                        </Badge>
                      </td>
                      <td className="max-w-[220px] px-3 py-3 text-[var(--fg-secondary)]">
                        <div className="truncate font-mono text-[11px]">
                          {n.trigger_cues.join("、") || "—"}
                        </div>
                      </td>
                      <td className="max-w-md px-3 py-3 text-[var(--fg-secondary)]">
                        <div className="line-clamp-2">{n.core_summary}</div>
                      </td>
                      <td className="px-3 py-3 text-right font-mono tabular-nums text-[var(--fg-primary)]">
                        {n.activation_count}
                      </td>
                      <td className="px-4 py-3 text-right text-[var(--fg-muted)]">
                        {formatRelativeTime(n.last_activated_at)}
                      </td>
                    </tr>
                  ))}
                  {filteredDirectoryNeurons.length === 0 && (
                    <tr>
                      <td
                        colSpan={6}
                        className="py-12 text-center text-sm text-[var(--fg-muted)]"
                      >
                        没有找到匹配的记忆节点，请尝试清空检索关键词或切换分类。
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>

      <Dialog.Root
        open={inspectedEpisode !== null}
        onOpenChange={(open) => {
          if (!open) setInspectedEpisode(null);
        }}
      >
        <Dialog.Portal>
          <Dialog.Overlay className="fixed inset-0 z-50 bg-black/55 backdrop-blur-[2px]" />
          <Dialog.Content
            aria-describedby={undefined}
            className="fixed left-1/2 top-1/2 z-50 flex max-h-[80vh] w-[92vw] max-w-xl -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-2xl border border-[var(--border-strong)] bg-[var(--bg-surface)] shadow-2xl focus:outline-none"
          >
            <div className="flex items-center justify-between border-b border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-2.5">
              <Dialog.Title className="truncate font-mono text-xs font-semibold text-[var(--fg-primary)]">
                原始情景回溯 · mem://ep/{inspectedEpisode?.episode_id}
              </Dialog.Title>
              <Dialog.Close asChild>
                <button
                  type="button"
                  aria-label="关闭"
                  className="rounded-md p-1 text-[var(--fg-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] cursor-pointer"
                >
                  <X className="size-4" />
                </button>
              </Dialog.Close>
            </div>
            {inspectedEpisode && (
              <div className="flex-1 space-y-3 overflow-y-auto p-4 text-xs">
                <div className="font-mono text-[10px] text-[var(--fg-muted)]">
                  会话：{inspectedEpisode.session_id} · 记录时间：{inspectedEpisode.created_at}
                </div>
                <div className="space-y-1 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-3">
                  <div className="text-[11px] font-medium text-[var(--fg-secondary)]">当时提问</div>
                  <div className="whitespace-pre-wrap leading-relaxed text-[var(--fg-primary)]">
                    {inspectedEpisode.user_text}
                  </div>
                </div>
                <div className="space-y-1 rounded-xl bg-[var(--bg-sidebar)] p-3">
                  <div className="text-[11px] font-medium text-[var(--fg-secondary)]">当时回复 / 交付</div>
                  <div className="whitespace-pre-wrap leading-relaxed text-[var(--fg-primary)]">
                    {inspectedEpisode.assistant_text || "（无正文记录）"}
                  </div>
                </div>
              </div>
            )}
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
