import { useEffect, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import {
  ArrowUpRight,
  Brain,
  ChevronDown,
  ChevronRight,
  Clock,
  Cpu,
  EyeOff,
  FileCode2,
  History,
  Pencil,
  Plus,
  Sparkles,
  Users,
  X,
} from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { Button } from "@/components/ui/primitives";
import { formatRelativeTime } from "@/lib/utils";
import type { MemoryEpisodeDetail } from "@/types/neural";

const TYPE_LABELS: Record<string, string> = {
  concept: "概念",
  habit: "偏好",
  organ: "专员",
  peer: "同伴",
};

function formatAgeHours(hours: number): string {
  if (hours < 1) return "刚刚";
  if (hours < 24) return `${Math.round(hours)} 小时前`;
  const days = Math.floor(hours / 24);
  return days === 1 ? "昨天" : `${days} 天前`;
}

export function NeuralInspector({ onClose }: { onClose?: () => void }) {
  const latestTrace = useNeuralStore((s) => s.latestTrace);
  const latestDesktop = useNeuralStore((s) => s.latestDesktop);
  const memoryContext = useNeuralStore((s) => s.memoryContext);
  const activeSessionId = useNeuralStore((s) => s.activeSessionId);
  const plasticityFeed = useNeuralStore((s) => s.plasticityFeed);
  const neurons = useNeuralStore((s) => s.neurons);
  const selectNeuron = useNeuralStore((s) => s.selectNeuron);
  const setActivePage = useNeuralStore((s) => s.setActivePage);
  const fetchMemoryContext = useNeuralStore((s) => s.fetchMemoryContext);
  const updateWorkingState = useNeuralStore((s) => s.updateWorkingState);
  const excludeMemoryEpisode = useNeuralStore((s) => s.excludeMemoryEpisode);
  const fetchMemoryEpisode = useNeuralStore((s) => s.fetchMemoryEpisode);

  const [editingGoal, setEditingGoal] = useState(false);
  const [goalDraft, setGoalDraft] = useState("");
  const [newConstraint, setNewConstraint] = useState("");
  const [showHistoricalFacts, setShowHistoricalFacts] = useState(false);
  const [inspectedEpisode, setInspectedEpisode] = useState<MemoryEpisodeDetail | null>(null);

  useEffect(() => {
    void fetchMemoryContext(activeSessionId);
  }, [activeSessionId, fetchMemoryContext]);

  const mc = latestDesktop?.memory_context ?? memoryContext;
  const ws = mc?.working_state;
  const budget = mc?.budget;
  const recentEpisodes = mc?.recent_episodes ?? [];
  const activeFacts = mc?.active_facts ?? [];
  const historicalFacts = mc?.historical_facts ?? [];
  const litNodes = latestTrace?.top_nodes ?? [];

  const totalLimit = budget?.total_limit || 16000;
  const usedTotal = budget?.used_total || 0;
  const zoneBPct = budget ? Math.round((budget.zone_b_tokens / totalLimit) * 100) : 0;
  const zoneCPct = budget ? Math.round((budget.zone_c_tokens / totalLimit) * 100) : 0;
  const zoneDPct = budget ? Math.round((budget.zone_d_tokens / totalLimit) * 100) : 0;
  const zoneEPct = budget ? Math.round((budget.zone_e_tokens / totalLimit) * 100) : 0;

  const openEpisodeDetail = async (episodeId: string) => {
    const cleanId = episodeId.replace(/^mem:\/\/ep\//, "");
    const ep = await fetchMemoryEpisode(cleanId);
    if (ep) setInspectedEpisode(ep);
  };

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto overscroll-contain text-xs">
      {/* Section 1: Context Token Budget Gauge */}
      <div className="space-y-2.5 border-b border-[var(--border-subtle)] p-4">
        <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
          <span className="text-[13px] font-semibold text-[var(--fg-primary)]">上下文水位</span>
          <span className="font-mono text-xs tabular-nums text-[var(--fg-muted)]">
            {budget
              ? `${(usedTotal / 1000).toFixed(1)}k / ${(totalLimit / 1000).toFixed(0)}k tok · ${mc?.assembly_ms?.toFixed(0) ?? 0}ms`
              : `共 ${neurons.length} 条记忆`}
          </span>
        </div>

        <div className="space-y-2.5">
          {budget ? (
            <>
              <div className="flex h-2 w-full overflow-hidden rounded-full bg-[var(--bg-elevated)]">
                <div
                  className="h-full bg-[var(--accent-primary-container)]"
                  style={{ width: `${Math.max(2, zoneBPct)}%` }}
                  title={`任务记忆卡：${budget.zone_b_tokens} tok`}
                />
                <div
                  className="h-full bg-[var(--accent-tertiary)]"
                  style={{ width: `${zoneCPct}%` }}
                  title={`近 3 天关联背景：${budget.zone_c_tokens} tok`}
                />
                <div
                  className="h-full bg-[var(--status-ok)]"
                  style={{ width: `${zoneDPct}%` }}
                  title={`长期有效规则：${budget.zone_d_tokens} tok`}
                />
                <div
                  className="h-full bg-[var(--status-warn)]"
                  style={{ width: `${zoneEPct}%` }}
                  title={`当前热对话：${budget.zone_e_tokens} tok`}
                />
              </div>
              <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] tabular-nums text-[var(--fg-secondary)]">
                <span className="inline-flex items-center gap-1.5">
                  <span className="size-2 rounded-full bg-[var(--accent-primary-container)]" />
                  记忆卡 {budget.zone_b_tokens}
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="size-2 rounded-full bg-[var(--accent-tertiary)]" />
                  近3天 {budget.zone_c_tokens}
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="size-2 rounded-full bg-[var(--status-ok)]" />
                  规则 {budget.zone_d_tokens}
                </span>
                <span className="inline-flex items-center gap-1.5">
                  <span className="size-2 rounded-full bg-[var(--status-warn)]" />
                  热对话 {mc?.hot_turns?.length ?? 0} 条
                </span>
              </div>
            </>
          ) : (
            <p className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3 text-xs text-[var(--fg-muted)]">
              发送一条消息后，将按 Token 预算自动装配任务记忆卡、近 72 小时同话题背景与热对话原文。
            </p>
          )}
        </div>
      </div>

      {/* Section 2: Editable Working State Card */}
      {ws && (
        <div className="space-y-2.5 border-b border-[var(--border-subtle)] p-4">
          <div className="flex items-center justify-between gap-2">
            <span className="text-[13px] font-semibold text-[var(--fg-primary)]">当前任务记忆卡</span>
            <span className="text-[11px] text-[var(--fg-muted)]">常驻不丢失</span>
          </div>

          <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3 space-y-2.5">
            {/* Goal */}
            <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2.5 space-y-1">
              <div className="flex items-center justify-between text-[11px] text-[var(--fg-muted)]">
                <span>目标</span>
                <button
                  type="button"
                  onClick={() => {
                    setGoalDraft(ws.goal);
                    setEditingGoal((v) => !v);
                  }}
                  className="inline-flex items-center gap-1 font-medium text-[var(--accent-primary)] hover:underline cursor-pointer"
                >
                  <Pencil className="size-3" />
                  <span>{editingGoal ? "取消" : "编辑"}</span>
                </button>
              </div>
              {editingGoal ? (
                <form
                  onSubmit={async (e) => {
                    e.preventDefault();
                    await updateWorkingState(ws.topic_id, { goal: goalDraft });
                    setEditingGoal(false);
                  }}
                  className="flex gap-1.5"
                >
                  <input
                    type="text"
                    value={goalDraft}
                    onChange={(e) => setGoalDraft(e.target.value)}
                    className="min-w-0 flex-1 rounded-md border border-[var(--accent-primary)] bg-[var(--bg-app)] px-2 py-1 text-xs text-[var(--fg-primary)] focus:outline-none"
                    autoFocus
                  />
                  <Button type="submit" size="xs" variant="primary">保存</Button>
                </form>
              ) : (
                <p className="text-xs font-medium leading-relaxed text-[var(--fg-primary)]">
                  {ws.goal || "暂未设定明确目标"}
                </p>
              )}
            </div>

            {/* Constraints */}
            <div className="space-y-1.5 pt-0.5">
              <div className="text-[11px] text-[var(--fg-muted)] tabular-nums">已确认约束 ({ws.constraints.length})</div>
              {ws.constraints.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {ws.constraints.map((c, idx) => (
                    <span
                      key={`${c}-${idx}`}
                      className="inline-flex items-center gap-1 rounded-full bg-[var(--bg-surface-variant)] pl-2.5 pr-1.5 py-0.5 text-[11px] text-[var(--fg-secondary)]"
                    >
                      <span className="leading-relaxed">{c}</span>
                      <button
                        type="button"
                        aria-label="删除此约束"
                        onClick={() =>
                          void updateWorkingState(ws.topic_id, {
                            constraints: ws.constraints.filter((_, i) => i !== idx),
                          })
                        }
                        className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-[var(--fg-muted)] hover:bg-[var(--bg-container-high)] hover:text-[var(--status-danger)] cursor-pointer"
                      >
                        <X className="size-3" />
                      </button>
                    </span>
                  ))}
                </div>
              )}
              <form
                onSubmit={async (e) => {
                  e.preventDefault();
                  const val = newConstraint.trim();
                  if (!val) return;
                  setNewConstraint("");
                  await updateWorkingState(ws.topic_id, {
                    constraints: [...ws.constraints, val],
                  });
                }}
                className="flex items-center gap-1.5 pt-0.5"
              >
                <input
                  type="text"
                  value={newConstraint}
                  onChange={(e) => setNewConstraint(e.target.value)}
                  placeholder="补充硬约束（如：必须保留旧数据兼容）"
                  className="min-w-0 flex-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1.5 text-xs text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={!newConstraint.trim()}
                  aria-label="添加约束"
                  className="inline-flex h-7 w-7 items-center justify-center rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-primary)] hover:bg-[var(--bg-hover)] disabled:opacity-40 cursor-pointer"
                >
                  <Plus className="size-3.5" />
                </button>
              </form>
            </div>

            {/* Decisions with lossless episode pointers */}
            {ws.decisions.length > 0 && (
              <div className="space-y-1 border-t border-[var(--border-subtle)] pt-2">
                <div className="text-[11px] text-[var(--fg-muted)]">已定决策 ({ws.decisions.length})</div>
                <ul className="space-y-1">
                  {ws.decisions.map((d, idx) => (
                    <li
                      key={`${d.text}-${idx}`}
                      className="flex items-start justify-between gap-2 rounded-md bg-[var(--bg-sidebar)] px-2 py-1 text-[11px]"
                    >
                      <div className="min-w-0 space-y-0.5">
                        <div className="text-[var(--fg-primary)]">{d.text}</div>
                        {d.episode_id && (
                          <button
                            type="button"
                            onClick={() => void openEpisodeDetail(d.episode_id!)}
                            className="font-mono text-[10px] text-[var(--accent-neural)] hover:underline cursor-pointer"
                          >
                            溯源原话 mem://ep/{d.episode_id}
                          </button>
                        )}
                      </div>
                      <button
                        type="button"
                        aria-label="删除此决策"
                        onClick={() =>
                          void updateWorkingState(ws.topic_id, {
                            decisions: ws.decisions.filter((_, i) => i !== idx),
                          })
                        }
                        className="shrink-0 rounded p-0.5 text-[var(--fg-muted)] hover:text-[var(--status-danger)] cursor-pointer"
                      >
                        <X className="size-3" />
                      </button>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {/* Key Artifacts */}
            {ws.key_artifacts.length > 0 && (
              <div className="space-y-1 border-t border-[var(--border-subtle)] pt-2">
                <div className="text-[11px] text-[var(--fg-muted)]">关键文件与产物</div>
                <div className="flex flex-wrap gap-1">
                  {ws.key_artifacts.slice(0, 8).map((p) => (
                    <span
                      key={p}
                      className="inline-flex items-center gap-1 rounded bg-[var(--bg-elevated)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--fg-secondary)]"
                    >
                      <FileCode2 className="size-2.5 text-[var(--accent-neural)]" />
                      {p}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Section 3: 72h Auto-Recalled Recent Context */}
      <div className="space-y-2.5 border-b border-[var(--border-subtle)] p-4">
        <div className="flex items-center justify-between">
          <span className="text-[13px] font-semibold text-[var(--fg-primary)]">近 3 天自动关联背景</span>
          <span className="font-mono text-xs tabular-nums text-[var(--fg-muted)]">{recentEpisodes.length} 条</span>
        </div>

        {recentEpisodes.length > 0 ? (
          <div className="space-y-2">
            {recentEpisodes.map((ep) => (
              <div
                key={ep.episode_id}
                className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-2.5 space-y-1.5"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1 text-[11px] font-medium text-[var(--status-warn)]">
                    <Clock className="size-3" />
                    {formatAgeHours(ep.age_hours)} · {ep.reason}
                  </span>
                  <div className="flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => void openEpisodeDetail(ep.episode_id)}
                      className="rounded px-1.5 py-0.5 text-[11px] font-medium text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] cursor-pointer"
                    >
                      原文
                    </button>
                    {ws && (
                      <button
                        type="button"
                        title="本轮不参考此条记录"
                        onClick={() => void excludeMemoryEpisode(ws.topic_id, ep.episode_id)}
                        className="rounded p-0.5 text-[var(--fg-muted)] hover:bg-[var(--status-danger-soft)] hover:text-[var(--status-danger)] cursor-pointer"
                      >
                        <EyeOff className="size-3" />
                      </button>
                    )}
                  </div>
                </div>
                <p className="line-clamp-2 text-xs leading-relaxed text-[var(--fg-primary)]">
                  {ep.summary}
                </p>
              </div>
            ))}
          </div>
        ) : (
          <div className="rounded-xl border border-dashed border-[var(--border-subtle)] bg-[var(--bg-sidebar)]/50 p-3 text-center text-xs text-[var(--fg-muted)]">
            最近 72 小时内如在其他对话中讨论过同一项目，会自动在此带出背景。
          </div>
        )}
      </div>

      {/* Section 4: Active Bi-Temporal Facts & Historical Evolution */}
      {(activeFacts.length > 0 || historicalFacts.length > 0) && (
        <div className="space-y-2 border-b border-[var(--border-subtle)] p-4">
          <div className="text-[13px] font-semibold text-[var(--fg-primary)]">生效中的项目事实</div>
          {activeFacts.length > 0 && (
            <ul className="space-y-1.5">
              {activeFacts.map((fact) => (
                <li
                  key={fact.edge_id}
                  className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2.5 py-1.5 text-xs text-[var(--fg-primary)]"
                >
                  {fact.fact_text}
                </li>
              ))}
            </ul>
          )}

          {historicalFacts.length > 0 && (
            <div className="pt-1">
              <button
                type="button"
                onClick={() => setShowHistoricalFacts((v) => !v)}
                className="inline-flex cursor-pointer items-center gap-1 text-[11px] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
              >
                {showHistoricalFacts ? <ChevronDown className="size-3" /> : <ChevronRight className="size-3" />}
                <History className="size-3" />
                <span>已被更新替代的旧规则 ({historicalFacts.length})</span>
              </button>
              {showHistoricalFacts && (
                <ul className="mt-1.5 space-y-1">
                  {historicalFacts.map((fact) => (
                    <li
                      key={fact.edge_id}
                      className="rounded-lg border border-dashed border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2.5 py-1.5 text-[11px] text-[var(--fg-muted)] line-through"
                    >
                      {fact.fact_text}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      )}

      {/* Section 5: Recalled Long-Term Preferences & Specialists */}
      <div className="space-y-2.5 border-b border-[var(--border-subtle)] p-4">
        <div className="flex items-center justify-between">
          <span className="text-[13px] font-semibold text-[var(--fg-primary)]">长期偏好与专员命中</span>
          <button
            type="button"
            onClick={() => {
              setActivePage("neurons");
              onClose?.();
            }}
            className="inline-flex items-center gap-0.5 text-xs font-medium text-[var(--accent-primary)] hover:underline cursor-pointer"
          >
            <span>完整图谱</span>
            <ArrowUpRight className="h-3.5 w-3.5" />
          </button>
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
                  className="w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-2.5 text-left transition-colors hover:border-[var(--accent-primary)] cursor-pointer space-y-1"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex min-w-0 items-center gap-1.5 font-semibold text-[var(--fg-primary)]">
                      {n.neuron_type === "organ" ? (
                        <Cpu className="h-3.5 w-3.5 shrink-0 text-[var(--status-ok)]" />
                      ) : n.neuron_type === "habit" ? (
                        <Sparkles className="h-3.5 w-3.5 shrink-0 text-[var(--accent-primary)]" />
                      ) : n.neuron_type === "peer" ? (
                        <Users className="h-3.5 w-3.5 shrink-0 text-[var(--fg-secondary)]" />
                      ) : (
                        <Brain className="h-3.5 w-3.5 shrink-0 text-[var(--accent-tertiary)]" />
                      )}
                      <span className="truncate">{n.title}</span>
                    </span>
                    <span className="shrink-0 whitespace-nowrap font-mono text-[11px] font-medium tabular-nums text-[var(--accent-primary)]">
                      {TYPE_LABELS[n.neuron_type] ?? n.neuron_type} · {pct}%
                    </span>
                  </div>
                  <p className="line-clamp-2 text-xs text-[var(--fg-secondary)]">{n.core_summary}</p>
                </button>
              );
            })}
          </div>
        ) : (
          <div className="text-xs text-[var(--fg-muted)]">
            {plasticityFeed.length > 0
              ? `最近记录了 ${plasticityFeed.length} 次偏好/权重更新（最新：${formatRelativeTime(plasticityFeed[0].createdAt)}）。`
              : "当你用「记住：…」教给系统偏好时，会在这里展示命中情况。"}
          </div>
        )}
      </div>

      {/* Episode Lossless Viewer Modal */}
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
                <div className="space-y-1 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3">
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
