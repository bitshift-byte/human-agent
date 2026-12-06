import { ArrowUpRight, Brain, Cpu, Sparkles, Users } from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { Badge } from "@/components/ui/primitives";
import { formatRelativeTime } from "@/lib/utils";

const TYPE_LABELS: Record<string, string> = {
  concept: "概念",
  habit: "偏好",
  organ: "专员",
  peer: "同伴",
};

export function NeuralInspector({ onClose }: { onClose?: () => void }) {
  const latestTrace = useNeuralStore((s) => s.latestTrace);
  const latestDesktop = useNeuralStore((s) => s.latestDesktop);
  const plasticityFeed = useNeuralStore((s) => s.plasticityFeed);
  const neurons = useNeuralStore((s) => s.neurons);
  const tasksById = useNeuralStore((s) => s.tasksById);
  const selectNeuron = useNeuralStore((s) => s.selectNeuron);
  const setActivePage = useNeuralStore((s) => s.setActivePage);

  const litNodes = latestTrace?.top_nodes ?? [];
  const runningCount = Object.values(tasksById).filter(
    (t) => t.status === "running"
  ).length;
  const recalledNotes = latestDesktop?.recalled_notes ?? [];

  const previewNeurons =
    litNodes.length === 0
      ? [...neurons]
          .sort((a, b) => b.activation_count - a.activation_count)
          .slice(0, 4)
      : [];

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto overscroll-contain text-xs">
      {/* Section 1: Current Topic & Context Summary */}
      <div className="space-y-2 border-b border-[var(--border-subtle)] p-3.5">
        <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
          <span className="font-semibold text-[var(--fg-primary)]">
            当前话题上下文
          </span>
          <span className="font-mono text-[11px] text-[var(--fg-secondary)]">
            {latestTrace ? `检索 ${latestTrace.elapsed_ms.toFixed(1)} ms` : `共 ${neurons.length} 条记忆`}
          </span>
        </div>

        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3 space-y-2">
          {latestDesktop?.topic_title || latestDesktop?.current_goal ? (
            <div className="space-y-1 border-b border-[var(--border-subtle)] pb-2">
              {latestDesktop.topic_title && (
                <div className="font-medium text-[var(--fg-primary)]">
                  {latestDesktop.topic_title}
                </div>
              )}
              {latestDesktop.current_goal && (
                <div className="leading-relaxed text-[11px] text-[var(--fg-secondary)]">
                  目标：{latestDesktop.current_goal}
                </div>
              )}
            </div>
          ) : null}

          <div className="flex items-center justify-between text-[11px]">
            <span className="text-[var(--fg-secondary)]">近期对话窗口</span>
            <span className="font-mono text-[var(--fg-primary)]">
              {latestDesktop
                ? `${Math.ceil(latestDesktop.recent_turns.length / 2)} / 4 轮`
                : "最多 4 轮"}
            </span>
          </div>

          <div className="flex items-center justify-between text-[11px]">
            <span className="text-[var(--fg-secondary)]">本轮关联记忆</span>
            <span className="font-mono text-[var(--accent-neural)]">
              {litNodes.length} 条
            </span>
          </div>

          {runningCount > 0 && (
            <div className="text-[11px] text-[var(--fg-secondary)]">{runningCount} 项后台任务</div>
          )}

          {recalledNotes.length > 0 && (
            <div className="space-y-1 border-t border-[var(--border-subtle)] pt-2">
              <div className="text-[11px] font-medium text-[var(--fg-secondary)]">
                已回查挂载的历史记录（{recalledNotes.length}）
              </div>
              {recalledNotes.map((note, idx) => (
                <div
                  key={`${note.label}-${idx}`}
                  className="rounded bg-[var(--bg-sidebar)] px-2 py-1 text-[11px] text-[var(--fg-muted)] line-clamp-2"
                >
                  {note.label}：{note.summary}
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* Section 2: Recalled / Frequent Nodes */}
      <div className="space-y-2 border-b border-[var(--border-subtle)] p-3.5">
        <div className="font-semibold text-[var(--fg-primary)]">
          {litNodes.length > 0 ? "本轮命中的记忆与专员" : "常用记忆概览"}
        </div>

        {litNodes.length > 0 ? (
          <div className="space-y-2">
            {litNodes.map((item) => {
              const pct = Math.min(100, Math.round(item.energy * 100));
              const n = item.neuron;
              return (
                <button
                  key={n.neuron_id}
                  type="button"
                  onClick={() => {
                    selectNeuron(n.neuron_id, true);
                    onClose?.();
                  }}
                  className="group w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2.5 text-left transition hover:border-[var(--accent-neural)] cursor-pointer space-y-1.5"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-1.5 font-medium text-[var(--fg-primary)]">
                      {n.neuron_type === "organ" ? (
                        <Cpu className="h-3.5 w-3.5 shrink-0 text-[var(--status-ok)]" />
                      ) : n.neuron_type === "habit" ? (
                        <Sparkles className="h-3.5 w-3.5 shrink-0 text-[var(--accent-neural)]" />
                      ) : n.neuron_type === "peer" ? (
                        <Users className="h-3.5 w-3.5 shrink-0 text-[var(--fg-secondary)]" />
                      ) : (
                        <Brain className="h-3.5 w-3.5 shrink-0 text-[var(--fg-secondary)]" />
                      )}
                      <span className="truncate">{n.title}</span>
                    </span>
                    <span className="font-mono text-[11px] font-semibold text-[var(--accent-neural)]">
                      {pct}%
                    </span>
                  </div>

                  <div className="h-1 w-full overflow-hidden rounded-full bg-[var(--bg-elevated)]">
                    <div
                      className="h-full rounded-full bg-[var(--accent-neural)] transition-all duration-300"
                      style={{ width: `${pct}%` }}
                    />
                  </div>

                  <p className="line-clamp-2 leading-relaxed text-[var(--fg-secondary)]">
                    {n.core_summary}
                  </p>

                  <div className="flex items-center justify-between pt-0.5 text-[11px] text-[var(--fg-muted)]">
                    <span>{TYPE_LABELS[n.neuron_type] ?? n.neuron_type}</span>
                    <span className="font-mono">累计命中 {n.activation_count} 次</span>
                  </div>
                </button>
              );
            })}
          </div>
        ) : previewNeurons.length > 0 ? (
          <div className="space-y-1.5">
            {previewNeurons.map((n) => (
              <button
                key={n.neuron_id}
                type="button"
                onClick={() => {
                  selectNeuron(n.neuron_id, true);
                  onClose?.();
                }}
                className="w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2.5 text-left transition hover:border-[var(--border-strong)] cursor-pointer space-y-1"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-medium text-[var(--fg-primary)]">
                    {n.title}
                  </span>
                  <Badge tone="neutral">
                    {TYPE_LABELS[n.neuron_type] ?? n.neuron_type}
                  </Badge>
                </div>
                <p className="line-clamp-2 text-[11px] text-[var(--fg-secondary)]">
                  {n.core_summary}
                </p>
              </button>
            ))}
          </div>
        ) : (
          <div className="py-4 text-center text-[var(--fg-muted)]">
            正在读取记忆网络...
          </div>
        )}
      </div>

      {/* Section 3: Memory Evolution Feed */}
      <div className="flex-1 space-y-2 p-3.5">
        <div className="flex items-center justify-between">
          <span className="font-semibold text-[var(--fg-primary)]">
            近期记忆变更
          </span>
          <button
            type="button"
            onClick={() => {
              setActivePage("neurons");
              onClose?.();
            }}
            className="inline-flex items-center gap-0.5 text-[11px] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] cursor-pointer"
          >
            <span>打开图谱</span>
            <ArrowUpRight className="h-3 w-3" />
          </button>
        </div>

        {plasticityFeed.length > 0 ? (
          <div className="space-y-1.5">
            {plasticityFeed.slice(0, 6).map((item) => {
              const label =
                item.reason === "habit_encoded"
                  ? "记住新偏好"
                  : item.reason === "habit_forgotten"
                  ? "停用旧偏好"
                  : item.reason === "user_correction"
                  ? "按纠正下调权重"
                  : item.reason === "approval_rejected"
                  ? "拒绝后下调权重"
                  : item.reason === "task_success"
                  ? "任务成功加固"
                  : item.reason === "organ_profile_preference"
                  ? "更新专员偏好"
                  : "权重更新";
              return (
                <div
                  key={item.id}
                  className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2.5 space-y-1"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium text-[var(--fg-primary)]">
                      {label}
                    </span>
                    <span className="font-mono text-[10px] text-[var(--fg-muted)]">
                      {formatRelativeTime(item.createdAt)}
                    </span>
                  </div>
                  {item.newNeuron ? (
                    <div className="text-[11px] text-[var(--fg-secondary)]">
                      {item.newNeuron.title}
                    </div>
                  ) : item.updatedSynapses?.length ? (
                    <div className="font-mono text-[11px] text-[var(--fg-secondary)]">
                      涉及 {item.updatedSynapses.length} 条连线（当前权重{" "}
                      {item.updatedSynapses[0].weight.toFixed(2)}）
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        ) : (
          <div className="rounded-xl border border-dashed border-[var(--border-subtle)] p-3 text-center text-[11px] text-[var(--fg-muted)]">
            当你添加新偏好、纠正做法或任务验收通过时，记忆权重的变化会记录在这里。
          </div>
        )}
      </div>
    </div>
  );
}
