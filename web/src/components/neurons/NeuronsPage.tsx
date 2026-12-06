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
  concept: "概念",
  habit: "偏好",
  organ: "专员",
  peer: "同伴",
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
  const peerCount = neurons.filter((n) => n.neuron_type === "peer").length;

  const filterItems: Array<{ id: TypeFilter; label: string }> = [
    { id: "all", label: "全部" },
    { id: "habit", label: "长期偏好" },
    { id: "concept", label: "主题概念" },
    { id: "organ", label: "手脚专员" },
    ...(peerCount > 0 ? [{ id: "peer" as const, label: "协作同伴" }] : []),
  ];

  return (
    <div className="flex-1 overflow-y-auto px-4 py-5 sm:px-7">
      <div className="mx-auto max-w-6xl space-y-4">
        {/* Page Header */}
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div className="space-y-1">
            <h1 className="text-lg font-semibold tracking-tight text-[var(--fg-primary)]">
              记忆与图谱
            </h1>
            <p className="text-xs text-[var(--fg-secondary)]">
              查看系统记住的长期偏好、主题概念与专员关联权重；常用的经验会自动加固，失效的会在整理时清理。
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button
              variant="secondary"
              size="xs"
              disabled={isSleeping}
              onClick={() => void runSleepCycle()}
            >
              {isSleeping ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Moon className="h-3.5 w-3.5" />
              )}
              <span>{isSleeping ? "正在整理..." : "立即整理记忆"}</span>
            </Button>

            <div className="flex items-center rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-0.5 text-xs">
              <button
                type="button"
                onClick={() => setSubView("graph")}
                className={cn(
                  "flex items-center gap-1.5 rounded-md px-2.5 py-1 font-medium transition cursor-pointer",
                  subView === "graph"
                    ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-2xs"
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
                  "flex items-center gap-1.5 rounded-md px-2.5 py-1 font-medium transition cursor-pointer",
                  subView === "directory"
                    ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-2xs"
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
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--accent-neural)]/45 bg-[var(--accent-neural-soft)] px-4 py-3 text-xs">
            <div className="space-y-0.5">
              <div className="font-semibold text-[var(--fg-primary)]">
                记忆整理已完成
              </div>
              <div className="text-[var(--fg-secondary)]">
                {latestSleepReport.summary}（新增经验{" "}
                <strong className="font-mono">
                  {latestSleepReport.distilled_count}
                </strong>{" "}
                · 合并同类{" "}
                <strong className="font-mono">
                  {latestSleepReport.merged_count}
                </strong>{" "}
                · 衰减{" "}
                <strong className="font-mono">
                  {latestSleepReport.decayed_count}
                </strong>{" "}
                · 清理{" "}
                <strong className="font-mono">
                  {latestSleepReport.pruned_count}
                </strong>
                ）
              </div>
            </div>
            <Button variant="ghost" size="icon" onClick={dismissSleepReport}>
              <X className="h-4 w-4" />
            </Button>
          </div>
        )}

        {/* Metrics Strip */}
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4 text-xs">
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3">
            <div className="text-[var(--fg-muted)]">记忆与节点总数</div>
            <div className="mt-1 font-mono text-xl font-semibold text-[var(--fg-primary)]">
              {neurons.length}
            </div>
          </div>
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3">
            <div className="text-[var(--fg-muted)]">正式生效连接</div>
            <div className="mt-1 font-mono text-xl font-semibold text-[var(--status-ok)]">
              {activeSynCount}
            </div>
          </div>
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3">
            <div className="text-[var(--fg-muted)]">观察试用中</div>
            <div className="mt-1 font-mono text-xl font-semibold text-[var(--accent-neural)]">
              {trialSynCount}
            </div>
          </div>
          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3">
            <div className="text-[var(--fg-muted)]">已停用历史连线</div>
            <div className="mt-1 font-mono text-xl font-semibold text-[var(--fg-muted)]">
              {expiredSynCount}
            </div>
          </div>
        </div>

        {/* Filter Bar */}
        <div className="flex flex-wrap items-center justify-between gap-2.5 text-xs">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="mr-1 inline-flex items-center gap-1 text-[var(--fg-muted)]">
              <ListFilter className="h-3.5 w-3.5" />
              <span>分类：</span>
            </span>
            {filterItems.map((f) => (
              <button
                key={f.id}
                type="button"
                onClick={() => setTypeFilter(f.id)}
                className={cn(
                  "rounded-lg border px-2.5 py-1 font-medium transition cursor-pointer",
                  typeFilter === f.id
                    ? "border-[var(--fg-primary)] bg-[var(--bg-surface)] text-[var(--fg-primary)]"
                    : "border-[var(--border-subtle)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                )}
              >
                {f.label}
              </button>
            ))}
          </div>

          {subView === "graph" ? (
            <div className="flex flex-wrap items-center gap-3 text-[11px] text-[var(--fg-muted)]">
              <span className="inline-flex items-center gap-1.5">
                <span className="inline-block h-0.5 w-3.5 bg-[var(--border-strong)]" />
                <span>正式连接</span>
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="inline-block h-0.5 w-3.5 border-t-2 border-dashed border-[var(--accent-neural)]" />
                <span>试用期</span>
              </span>
              {expiredSynCount > 0 && (
                <button
                  type="button"
                  onClick={() => setShowExpired((v) => !v)}
                  className="inline-flex items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1 text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] cursor-pointer"
                >
                  {showExpired ? (
                    <Eye className="h-3 w-3" />
                  ) : (
                    <EyeOff className="h-3 w-3" />
                  )}
                  <span>{showExpired ? "显示已停用" : "隐藏已停用"}</span>
                </button>
              )}
            </div>
          ) : (
            <div className="relative w-full sm:w-64">
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[var(--fg-muted)]" />
              <input
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="搜索名称、关键词或内容..."
                className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] py-1.5 pl-8 pr-3 text-xs text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:border-[var(--border-strong)] focus:outline-none"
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
          <div className="overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-[var(--border-subtle)] bg-[var(--bg-sidebar)] text-[11px] font-medium text-[var(--fg-muted)]">
                    <th className="px-4 py-2.5">名称</th>
                    <th className="px-3 py-2.5">分类</th>
                    <th className="px-3 py-2.5">触发关键词</th>
                    <th className="px-3 py-2.5">内容摘要</th>
                    <th className="px-3 py-2.5 text-right">命中次数</th>
                    <th className="px-4 py-2.5 text-right">最近使用</th>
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
                      className="cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
                    >
                      <td className="px-4 py-2.5 font-medium text-[var(--fg-primary)]">
                        {n.title}
                      </td>
                      <td className="px-3 py-2.5">
                        <Badge
                          tone={
                            n.neuron_type === "habit"
                              ? "neural"
                              : n.neuron_type === "organ"
                              ? "ok"
                              : "neutral"
                          }
                        >
                          {TYPE_LABELS[n.neuron_type] ?? n.neuron_type}
                        </Badge>
                      </td>
                      <td className="max-w-[220px] px-3 py-2.5 text-[var(--fg-secondary)]">
                        <div className="truncate">
                          {n.trigger_cues.join("、") || "—"}
                        </div>
                      </td>
                      <td className="max-w-md px-3 py-2.5 text-[var(--fg-secondary)]">
                        <div className="line-clamp-2">{n.core_summary}</div>
                      </td>
                      <td className="px-3 py-2.5 text-right font-mono text-[var(--fg-primary)]">
                        {n.activation_count}
                      </td>
                      <td className="px-4 py-2.5 text-right text-[var(--fg-muted)]">
                        {formatRelativeTime(n.last_activated_at)}
                      </td>
                    </tr>
                  ))}
                  {filteredDirectoryNeurons.length === 0 && (
                    <tr>
                      <td
                        colSpan={6}
                        className="py-10 text-center text-[var(--fg-muted)]"
                      >
                        没有找到匹配的记录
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
