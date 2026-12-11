import { useMemo, useState } from "react";
import {
  Eye,
  EyeOff,
  LayoutGrid,
  ListFilter,
  Loader2,
  Moon,
  Search,
  Table2,
  X,
} from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { SynapticCanvas } from "@/components/neurons/SynapticCanvas";
import { NeuronDetailPanel } from "@/components/neurons/NeuronDetailPanel";
import { Badge, Button } from "@/components/ui/primitives";
import { cn, formatRelativeTime } from "@/lib/utils";

type SubView = "graph" | "directory";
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
    <div className="flex-1 overflow-y-auto px-5 py-6 sm:px-8">
      <div className="mx-auto max-w-[90rem] space-y-5">
        {/* Page Header */}
        <div className="flex flex-wrap items-end justify-between gap-4">
          <div className="space-y-1">
            <h2 className="font-serif text-[26px] font-medium tracking-[-0.015em] text-[var(--fg-primary)]">
              神经突触与记忆图谱
            </h2>
            <p className="text-[14px] text-[var(--fg-secondary)]">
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

            <div className="inline-flex items-center rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-1 text-xs">
              <button
                type="button"
                onClick={() => setSubView("graph")}
                className={cn(
                  "flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition cursor-pointer",
                  subView === "graph"
                    ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-[var(--shadow-card)]"
                    : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                )}
              >
                <LayoutGrid className="h-3.5 w-3.5" />
                <span>关系图谱</span>
              </button>
              <button
                type="button"
                onClick={() => setSubView("directory")}
                className={cn(
                  "flex items-center gap-1.5 rounded-lg px-3 py-1.5 font-medium transition cursor-pointer",
                  subView === "directory"
                    ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-[var(--shadow-card)]"
                    : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                )}
              >
                <Table2 className="h-3.5 w-3.5" />
                <span>列表检索</span>
              </button>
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

        {/* 4 KPI Metric Cards */}
        <section aria-label="图谱统计指标" className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 shadow-[var(--shadow-card)]">
            <div className="text-xs font-medium text-[var(--fg-secondary)]">记忆与节点总数</div>
            <div className="mt-1.5 text-[28px] font-bold leading-none tracking-tight tabular-nums text-[var(--fg-primary)]">
              {neurons.length}
            </div>
          </div>
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 shadow-[var(--shadow-card)]">
            <div className="text-xs font-medium text-[var(--fg-secondary)]">正式生效连接</div>
            <div className="mt-1.5 text-[28px] font-bold leading-none tracking-tight tabular-nums text-[var(--status-ok)]">
              {activeSynCount}
            </div>
          </div>
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 shadow-[var(--shadow-card)]">
            <div className="text-xs font-medium text-[var(--fg-secondary)]">观察试用中</div>
            <div className="mt-1.5 text-[28px] font-bold leading-none tracking-tight tabular-nums text-[var(--status-warn)]">
              {trialSynCount}
            </div>
          </div>
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 shadow-[var(--shadow-card)]">
            <div className="text-xs font-medium text-[var(--fg-secondary)]">已停用历史连线</div>
            <div className="mt-1.5 text-[28px] font-bold leading-none tracking-tight tabular-nums text-[var(--fg-muted)]">
              {expiredSynCount}
            </div>
          </div>
        </section>

        {/* Filter Chips & Edge Legend */}
        <div className="flex flex-wrap items-center justify-between gap-3 text-xs">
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
                className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] py-1.5 pl-8.5 pr-3 text-xs text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
              />
            </div>
          )}
        </div>

        {/* Main Content: Graph Split vs Directory Table */}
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
    </div>
  );
}
