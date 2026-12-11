import {
  ArrowLeft,
  ArrowRight,
  Brain,
  Cpu,
  FileCode2,
  Loader2,
  Moon,
  Sparkles,
  Tag,
  Users,
} from "lucide-react";
import type { Neuron, Synapse } from "@/types/neural";
import { Badge, Button } from "@/components/ui/primitives";
import { useNeuralStore } from "@/store/useNeuralStore";
import { cn, formatRelativeTime } from "@/lib/utils";

const STATUS_NAMES: Record<string, string> = {
  active: "正式",
  trial: "试用",
  expired: "已停用",
};

export function NeuronDetailPanel({
  neuron,
  allNeurons,
  synapses,
  onSelectNeuron,
}: {
  neuron: Neuron | null;
  allNeurons: Neuron[];
  synapses: Synapse[];
  onSelectNeuron: (id: string) => void;
}) {
  const openSettingsTab = useNeuralStore((s) => s.openSettingsTab);
  const runSleepCycle = useNeuralStore((s) => s.runSleepCycle);
  const isSleeping = useNeuralStore((s) => s.isSleeping);

  if (!neuron) {
    return (
      <div className="flex h-full min-h-[360px] items-center justify-center rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-6 text-center text-xs text-[var(--fg-muted)] shadow-[var(--shadow-card)]">
        点击左侧图谱或列表中的任意节点，查看它的具体规则、触发词与关联情况。
      </div>
    );
  }

  const neuronMap = new Map(allNeurons.map((n) => [n.neuron_id, n]));
  const incoming = synapses.filter((s) => s.to_id === neuron.neuron_id);
  const outgoing = synapses.filter((s) => s.from_id === neuron.neuron_id);

  const typeTitle =
    neuron.neuron_type === "concept"
      ? "主题概念"
      : neuron.neuron_type === "habit"
      ? "长期偏好"
      : neuron.neuron_type === "organ"
      ? "手脚专员"
      : "协作同伴";

  return (
    <aside
      aria-label="节点详情"
      className="flex h-full flex-col justify-between gap-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 text-xs shadow-[var(--shadow-card)]"
    >
      <div className="space-y-4">
        {/* Header */}
        <div className="space-y-1.5 border-b border-[var(--border-subtle)] pb-3.5">
          <div className="flex items-center justify-between gap-2 text-xs">
            <span
              className={cn(
                "inline-flex items-center gap-1.5 font-medium",
                neuron.neuron_type === "organ"
                  ? "text-[var(--status-ok)]"
                  : neuron.neuron_type === "habit"
                  ? "text-[var(--accent-primary)]"
                  : neuron.neuron_type === "concept"
                  ? "text-[var(--accent-tertiary)]"
                  : "text-[var(--fg-secondary)]"
              )}
            >
              {neuron.neuron_type === "organ" ? (
                <Cpu className="h-4 w-4" />
              ) : neuron.neuron_type === "habit" ? (
                <Sparkles className="h-4 w-4" />
              ) : neuron.neuron_type === "peer" ? (
                <Users className="h-4 w-4" />
              ) : (
                <Brain className="h-4 w-4" />
              )}
              <span>{typeTitle}</span>
            </span>
            <span className="font-mono text-[11px] text-[var(--fg-muted)]">{neuron.neuron_id}</span>
          </div>

          <h3 className="font-serif text-[21px] font-medium tracking-[-0.015em] text-[var(--fg-primary)]">
            {neuron.title}
          </h3>

          <div className="flex flex-wrap items-center gap-2 pt-0.5 text-xs tabular-nums text-[var(--fg-secondary)]">
            <span className="font-mono">
              累计命中 {neuron.activation_count} 次
            </span>
            <span>·</span>
            <span>最近使用：{formatRelativeTime(neuron.last_activated_at)}</span>
          </div>
        </div>

        {/* Core Summary */}
        <div className="space-y-1.5">
          <div className="text-xs font-medium text-[var(--fg-secondary)]">
            内容摘要
          </div>
          <p className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3 font-serif text-[14px] leading-[1.7] text-[var(--fg-primary)]">
            {neuron.core_summary}
          </p>
        </div>

        {/* Trigger Cues */}
        <div className="space-y-2">
          <div className="flex items-center gap-1.5 text-xs font-medium text-[var(--fg-secondary)] tabular-nums">
            <Tag className="h-3.5 w-3.5" />
            <span>触发关键词 ({neuron.trigger_cues.length})</span>
          </div>
          {neuron.trigger_cues.length > 0 ? (
            <div className="flex flex-wrap gap-1.5">
              {neuron.trigger_cues.map((cue) => (
                <span
                  key={cue}
                  className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2.5 py-1 font-mono text-[11px] text-[var(--fg-primary)]"
                >
                  {cue}
                </span>
              ))}
            </div>
          ) : (
            <div className="text-xs text-[var(--fg-muted)]">未设置触发词</div>
          )}
        </div>

        {/* Optional Skill Document Path */}
        {neuron.doc_path && (
          <div className="space-y-1.5">
            <div className="flex items-center gap-1.5 text-xs font-medium text-[var(--fg-secondary)]">
              <FileCode2 className="h-3.5 w-3.5" />
              <span>关联手册 / 模板路径</span>
            </div>
            <div className="break-all rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 font-mono text-[11px] text-[var(--fg-secondary)]">
              {neuron.doc_path}
            </div>
          </div>
        )}

        {/* Synaptic Connections */}
        <div className="space-y-2 border-t border-[var(--border-subtle)] pt-3.5">
          <div className="text-xs font-medium text-[var(--fg-secondary)] tabular-nums">
            上下游关联（上游 {incoming.length} · 下游 {outgoing.length}）
          </div>

          {incoming.length === 0 && outgoing.length === 0 ? (
            <div className="rounded-xl border border-dashed border-[var(--border-subtle)] bg-[var(--bg-sidebar)]/40 p-3 text-center text-xs text-[var(--fg-muted)]">
              暂无关联连接
            </div>
          ) : (
            <div className="max-h-56 space-y-1.5 overflow-y-auto pr-0.5">
              {incoming.map((syn) => {
                const src = neuronMap.get(syn.from_id);
                return (
                  <button
                    key={syn.edge_id}
                    type="button"
                    onClick={() => onSelectNeuron(syn.from_id)}
                    className="flex w-full items-center justify-between gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-left transition hover:border-[var(--accent-primary)] cursor-pointer"
                  >
                    <span className="flex min-w-0 items-center gap-1.5">
                      <ArrowLeft className="h-3.5 w-3.5 shrink-0 text-[var(--fg-muted)]" />
                      <span
                        className={cn(
                          "truncate text-xs font-medium text-[var(--fg-primary)]",
                          syn.status === "expired" && "line-through opacity-60"
                        )}
                      >
                        {src?.title || syn.from_id}
                      </span>
                    </span>
                    <Badge
                      tone={
                        syn.status === "trial"
                          ? "warn"
                          : syn.status === "active"
                          ? "ok"
                          : "neutral"
                      }
                      className="shrink-0 font-mono"
                    >
                      {syn.weight.toFixed(2)} · {STATUS_NAMES[syn.status] ?? syn.status}
                    </Badge>
                  </button>
                );
              })}

              {outgoing.map((syn) => {
                const dst = neuronMap.get(syn.to_id);
                return (
                  <button
                    key={syn.edge_id}
                    type="button"
                    onClick={() => onSelectNeuron(syn.to_id)}
                    className="flex w-full items-center justify-between gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-left transition hover:border-[var(--accent-primary)] cursor-pointer"
                  >
                    <span className="flex min-w-0 items-center gap-1.5">
                      <ArrowRight className="h-3.5 w-3.5 shrink-0 text-[var(--fg-muted)]" />
                      <span
                        className={cn(
                          "truncate text-xs font-medium text-[var(--fg-primary)]",
                          syn.status === "expired" && "line-through opacity-60"
                        )}
                      >
                        {dst?.title || syn.to_id}
                      </span>
                    </span>
                    <Badge
                      tone={
                        syn.status === "trial"
                          ? "warn"
                          : syn.status === "active"
                          ? "ok"
                          : "neutral"
                      }
                      className="shrink-0 font-mono"
                    >
                      {syn.weight.toFixed(2)} · {STATUS_NAMES[syn.status] ?? syn.status}
                    </Badge>
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {/* Contextual Footer Action */}
      <div className="border-t border-[var(--border-subtle)] pt-3.5">
        {neuron.neuron_type === "organ" ? (
          <Button
            type="button"
            variant="primary"
            size="sm"
            className="w-full"
            onClick={() => openSettingsTab("agents")}
          >
            <Cpu className="h-3.5 w-3.5" />
            <span>前往专员管理配置权限</span>
            <ArrowRight className="h-3.5 w-3.5" />
          </Button>
        ) : (
          <Button
            type="button"
            variant="secondary"
            size="sm"
            className="w-full"
            disabled={isSleeping}
            onClick={() => void runSleepCycle()}
          >
            {isSleeping ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Moon className="h-3.5 w-3.5" />}
            <span>{isSleeping ? "正在整理记忆…" : "执行记忆整理与权重修剪"}</span>
          </Button>
        )}
      </div>
    </aside>
  );
}
