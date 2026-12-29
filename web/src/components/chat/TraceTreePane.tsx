import { useCallback, useEffect, useMemo, useState } from "react";
import {
  Check,
  ChevronDown,
  ChevronRight,
  Copy,
  ListTree,
  RefreshCw,
} from "lucide-react";
import { Button } from "@/components/ui/primitives";
import { cn, formatShortTime } from "@/lib/utils";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import type {
  TraceDetailResponse,
  TraceListResponse,
  TraceSpanNode,
  TraceSummary,
} from "@/types/neural";

const KIND_LABELS: Record<string, string> = {
  turn: "回合",
  activation: "激活",
  desktop: "桌面",
  llm: "决策",
  organ: "专员",
  plan_step: "编排",
  tool: "工具",
  approval: "审批",
  review: "复核",
  synapse: "突触",
  reply: "回复",
  event: "事件",
};

const STATUS_DOT: Record<string, string> = {
  ok: "bg-[var(--status-ok)]",
  running: "bg-[var(--accent-primary)] motion-safe:animate-pulse",
  held: "bg-[var(--status-warn)]",
  error: "bg-[var(--status-danger)]",
  cancelled: "bg-[var(--fg-muted)]",
};

const BAR_COLOR: Record<string, string> = {
  turn: "bg-[var(--fg-muted)]/35",
  activation: "bg-[var(--accent-neural)]/70",
  desktop: "bg-[var(--accent-neural)]/45",
  llm: "bg-[var(--accent-primary)]/80",
  organ: "bg-[var(--status-ok)]/75",
  plan_step: "bg-[var(--status-ok)]/55",
  tool: "bg-[var(--accent-tertiary)]/75",
  approval: "bg-[var(--status-warn)]/80",
  review: "bg-[var(--accent-primary)]/55",
  synapse: "bg-[var(--accent-neural)]/60",
  reply: "bg-[var(--fg-secondary)]/55",
  event: "bg-[var(--fg-muted)]/40",
};

const STAGE_META: Array<{ key: keyof TraceSummary["stage_breakdown_ms"]; label: string; color: string }> = [
  { key: "activation_ms", label: "激活", color: "bg-[var(--accent-neural)]" },
  { key: "llm_ms", label: "决策", color: "bg-[var(--accent-primary)]" },
  { key: "organ_ms", label: "专员", color: "bg-[var(--status-ok)]" },
  { key: "approval_wait_ms", label: "审批", color: "bg-[var(--status-warn)]" },
  { key: "review_ms", label: "复核", color: "bg-[var(--accent-tertiary)]" },
];

function fmtMs(ms: number | undefined): string {
  if (!ms || ms <= 0) return "0ms";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)}s`;
}

function fmtTokens(n: number | undefined): string {
  if (!n || n <= 0) return "0";
  if (n < 1000) return String(n);
  return `${(n / 1000).toFixed(1)}k`;
}

function SpanRow({
  node,
  depth,
  totalMs,
  selectedSpanId,
  collapsed,
  onToggleCollapse,
  onSelect,
}: {
  node: TraceSpanNode;
  depth: number;
  totalMs: number;
  selectedSpanId: string | null;
  collapsed: Set<string>;
  onToggleCollapse: (spanId: string) => void;
  onSelect: (node: TraceSpanNode) => void;
}) {
  const hasChildren = node.children.length > 0;
  const isCollapsed = collapsed.has(node.span_id);
  const selected = selectedSpanId === node.span_id;
  const safeTotal = Math.max(totalMs, 1);
  const leftPct = Math.min(98, Math.max(0, (node.start_offset_ms / safeTotal) * 100));
  const widthPct = Math.max(2, Math.min(100 - leftPct, (node.duration_ms / safeTotal) * 100));
  const tok = node.tokens?.total_tokens;

  return (
    <>
      <div
        role="treeitem"
        aria-expanded={hasChildren ? !isCollapsed : undefined}
        aria-selected={selected}
        onClick={() => onSelect(node)}
        className={cn(
          "group flex cursor-pointer flex-col gap-1 rounded-lg px-1.5 py-1.5 text-left transition-colors",
          selected ? "bg-[var(--bg-elevated)]" : "hover:bg-[var(--bg-hover)]"
        )}
        style={{ paddingLeft: `${Math.min(depth, 6) * 12 + 6}px` }}
      >
        <div className="flex min-w-0 items-center gap-1.5">
          {hasChildren ? (
            <button
              type="button"
              aria-label={isCollapsed ? "展开子节点" : "折叠子节点"}
              onClick={(e) => {
                e.stopPropagation();
                onToggleCollapse(node.span_id);
              }}
              className="flex size-4 shrink-0 cursor-pointer items-center justify-center rounded text-[var(--fg-muted)] hover:text-[var(--fg-primary)]"
            >
              {isCollapsed ? <ChevronRight className="size-3.5" /> : <ChevronDown className="size-3.5" />}
            </button>
          ) : (
            <span className="size-4 shrink-0" aria-hidden="true" />
          )}
          <span
            className={cn("size-1.5 shrink-0 rounded-full", STATUS_DOT[node.status] ?? STATUS_DOT.ok)}
            aria-hidden="true"
          />
          <span className="shrink-0 rounded bg-[var(--bg-surface)] px-1 py-px text-[10px] font-medium text-[var(--fg-muted)]">
            {KIND_LABELS[node.kind] ?? node.kind}
          </span>
          <span className="min-w-0 flex-1 truncate text-[12px] text-[var(--fg-primary)]">
            {node.name}
          </span>
          {tok ? (
            <span className="shrink-0 font-mono text-[10px] tabular-nums text-[var(--fg-muted)]">
              {fmtTokens(tok)}
            </span>
          ) : null}
          <span className="shrink-0 font-mono text-[10px] tabular-nums text-[var(--fg-secondary)]">
            {fmtMs(node.duration_ms)}
          </span>
        </div>
        <div className="ml-5 h-1 overflow-hidden rounded-full bg-[var(--bg-surface)]" aria-hidden="true">
          <div
            className={cn("h-full rounded-full", BAR_COLOR[node.kind] ?? BAR_COLOR.event)}
            style={{ marginLeft: `${leftPct}%`, width: `${widthPct}%` }}
          />
        </div>
      </div>
      {hasChildren && !isCollapsed &&
        node.children.map((child) => (
          <SpanRow
            key={child.span_id}
            node={child}
            depth={depth + 1}
            totalMs={totalMs}
            selectedSpanId={selectedSpanId}
            collapsed={collapsed}
            onToggleCollapse={onToggleCollapse}
            onSelect={onSelect}
          />
        ))}
    </>
  );
}

function findSpan(root: TraceSpanNode | null, spanId: string | null): TraceSpanNode | null {
  if (!root || !spanId) return null;
  if (root.span_id === spanId) return root;
  for (const child of root.children) {
    const found = findSpan(child, spanId);
    if (found) return found;
  }
  return null;
}

export function TraceTreePane({ visible }: { visible: boolean }) {
  const activeSessionId = useNeuralStore((s) => s.activeSessionId);
  const selectedTraceTarget = useNeuralStore((s) => s.selectedTraceTarget);
  const pushToast = useNeuralStore((s) => s.pushToast);

  const [list, setList] = useState<TraceListResponse | null>(null);
  const [detail, setDetail] = useState<TraceDetailResponse | null>(null);
  const [activeKey, setActiveKey] = useState<string>("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [statsOpen, setStatsOpen] = useState(true);
  const [collapsed, setCollapsed] = useState<Set<string>>(() => new Set());
  const [selectedSpanId, setSelectedSpanId] = useState<string | null>(null);

  const loadList = useCallback(async (signal?: AbortSignal) => {
    const qs = activeSessionId ? `?session_id=${encodeURIComponent(activeSessionId)}&limit=30` : "?limit=30";
    const data = await fetchJson<TraceListResponse>(`/api/traces${qs}`, { signal });
    setList(data);
    return data;
  }, [activeSessionId]);

  const loadDetail = useCallback(async (
    target: { traceId?: string; sessionId?: string; requestId?: string },
    signal?: AbortSignal
  ) => {
    let url = "";
    if (target.sessionId && target.requestId) {
      url = `/api/traces/by-turn?session_id=${encodeURIComponent(target.sessionId)}&request_id=${encodeURIComponent(target.requestId)}`;
    } else if (target.traceId) {
      url = `/api/traces/${encodeURIComponent(target.traceId)}`;
    } else {
      return;
    }
    const data = await fetchJson<TraceDetailResponse>(url, { signal });
    setDetail(data);
    setActiveKey(data.trace_id);
    setSelectedSpanId(data.root.span_id);
  }, []);

  const refresh = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setError(null);
    try {
      const data = await loadList(signal);
      if (selectedTraceTarget && (selectedTraceTarget.traceId || (selectedTraceTarget.sessionId && selectedTraceTarget.requestId))) {
        await loadDetail(selectedTraceTarget, signal);
      } else if (data.traces.length > 0) {
        const first = data.traces[0];
        await loadDetail(
          { traceId: first.trace_id, sessionId: first.session_id || undefined, requestId: first.request_id || undefined },
          signal
        );
      } else {
        setDetail(null);
        setActiveKey("");
      }
    } catch {
      if (!signal?.aborted) setError("暂时读取不到调用链数据。");
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [loadDetail, loadList, selectedTraceTarget]);

  useEffect(() => {
    if (!visible) return;
    const ctrl = new AbortController();
    void refresh(ctrl.signal);
    return () => ctrl.abort();
  }, [visible, refresh]);

  const selectedSpan = useMemo(
    () => findSpan(detail?.root ?? null, selectedSpanId),
    [detail, selectedSpanId]
  );

  const stageTotal = useMemo(() => {
    if (!list) return 0;
    const s = list.stats.stage_avg_ms;
    return s.activation_ms + s.llm_ms + s.organ_ms + s.approval_wait_ms + s.review_ms;
  }, [list]);

  const copyTraceId = async () => {
    if (!detail?.trace_id) return;
    try {
      await navigator.clipboard.writeText(detail.trace_id);
      setCopied(true);
      pushToast("已复制 trace_id", "ok");
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      pushToast("复制失败，请检查剪贴板权限", "danger");
    }
  };

  const toggleCollapse = (spanId: string) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(spanId)) next.delete(spanId);
      else next.add(spanId);
      return next;
    });
  };

  const onPickTrace = (traceId: string) => {
    const found = list?.traces.find((t) => t.trace_id === traceId);
    if (!found) return;
    setActiveKey(traceId);
    setError(null);
    void loadDetail({
      traceId: found.trace_id,
      sessionId: found.session_id || undefined,
      requestId: found.request_id || undefined,
    }).catch(() => setError("无法读取该条调用链。"));
  };

  const stats = list?.stats;

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-contain px-3 pb-3">
      <div className="flex shrink-0 items-center gap-1.5 pb-2">
        <select
          aria-label="选择调用链"
          value={activeKey}
          onChange={(e) => onPickTrace(e.target.value)}
          disabled={!list?.traces.length}
          className="h-8 min-w-0 flex-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 text-[12px] text-[var(--fg-primary)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]"
        >
          {!list?.traces.length && <option value="">暂无调用链</option>}
          {list?.traces.map((t) => (
            <option key={t.trace_id} value={t.trace_id}>
              {`${t.started_at ? formatShortTime(t.started_at) + " " : ""}${fmtMs(t.total_duration_ms)} · ${t.user_preview || t.trace_id.slice(0, 8)}`}
            </option>
          ))}
        </select>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="size-8 shrink-0"
          aria-label="刷新调用链"
          onClick={() => void refresh()}
          disabled={loading}
        >
          <RefreshCw className={cn("size-3.5", loading && "motion-safe:animate-spin")} />
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="size-8 shrink-0"
          aria-label="复制 trace_id"
          onClick={() => void copyTraceId()}
          disabled={!detail?.trace_id}
        >
          {copied ? <Check className="size-3.5 text-[var(--status-ok)]" /> : <Copy className="size-3.5" />}
        </Button>
      </div>

      {stats && stats.trace_count > 0 && (
        <section className="mb-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2.5">
          <button
            type="button"
            aria-expanded={statsOpen}
            onClick={() => setStatsOpen((v) => !v)}
            className="flex w-full cursor-pointer items-center justify-between text-[12px] font-medium text-[var(--fg-primary)]"
          >
            <span>会话复盘统计（{stats.trace_count} 条）</span>
            <ChevronDown className={cn("size-3.5 text-[var(--fg-muted)] transition-transform", statsOpen && "rotate-180")} />
          </button>
          {statsOpen && (
            <div className="mt-2 space-y-2">
              <div className="grid grid-cols-2 gap-1.5 text-[11px]">
                <div className="rounded-lg bg-[var(--bg-app)] px-2 py-1.5">
                  <div className="text-[var(--fg-muted)]">耗时 P50 / P95</div>
                  <div className="font-mono font-medium tabular-nums text-[var(--fg-primary)]">
                    {fmtMs(stats.latency_ms.p50)} / {fmtMs(stats.latency_ms.p95)}
                  </div>
                </div>
                <div className="rounded-lg bg-[var(--bg-app)] px-2 py-1.5">
                  <div className="text-[var(--fg-muted)]">首轮无错率</div>
                  <div className="font-mono font-medium tabular-nums text-[var(--fg-primary)]">
                    {(stats.first_pass_rate * 100).toFixed(0)}%
                    {stats.failed_count > 0 && (
                      <span className="ml-1 text-[var(--status-danger-ink)]">错 {stats.failed_count}</span>
                    )}
                  </div>
                </div>
                <div className="rounded-lg bg-[var(--bg-app)] px-2 py-1.5">
                  <div className="text-[var(--fg-muted)]">总 Token / 缓存</div>
                  <div className="font-mono font-medium tabular-nums text-[var(--fg-primary)]">
                    {fmtTokens(stats.tokens.total_tokens)} · {(stats.tokens.cache_hit_ratio * 100).toFixed(0)}%
                  </div>
                </div>
                <div className="rounded-lg bg-[var(--bg-app)] px-2 py-1.5">
                  <div className="text-[var(--fg-muted)]">审批触发率</div>
                  <div className="font-mono font-medium tabular-nums text-[var(--fg-primary)]">
                    {(stats.approval_rate * 100).toFixed(0)}%
                  </div>
                </div>
              </div>
              {stageTotal > 0 && (
                <div className="space-y-1">
                  <div className="flex h-1.5 overflow-hidden rounded-full bg-[var(--bg-app)]">
                    {STAGE_META.map(({ key, color }) => {
                      const val = stats.stage_avg_ms[key];
                      if (val <= 0) return null;
                      return (
                        <div
                          key={key}
                          className={color}
                          style={{ width: `${(val / stageTotal) * 100}%` }}
                          aria-hidden="true"
                        />
                      );
                    })}
                  </div>
                  <div className="flex flex-wrap gap-x-2.5 gap-y-0.5 text-[10px] text-[var(--fg-muted)]">
                    {STAGE_META.map(({ key, label, color }) => {
                      const val = stats.stage_avg_ms[key];
                      if (val <= 0) return null;
                      return (
                        <span key={key} className="inline-flex items-center gap-1">
                          <span className={cn("size-1.5 rounded-full", color)} aria-hidden="true" />
                          {label} {fmtMs(val)}
                        </span>
                      );
                    })}
                  </div>
                </div>
              )}
            </div>
          )}
        </section>
      )}

      {error && (
        <p className="rounded-xl bg-[var(--bg-surface)] px-3 py-2 text-[12px] text-[var(--status-danger-ink)]">
          {error}
        </p>
      )}

      {!error && !detail && !loading && (
        <div className="flex flex-col items-center justify-center gap-2 py-10 text-center text-[13px] text-[var(--fg-secondary)]">
          <ListTree className="size-6 text-[var(--fg-muted)]" aria-hidden="true" />
          <p>发一条消息后，这里会展示它的端到端调用树和耗时分布。</p>
        </div>
      )}

      {detail && (
        <>
          <div className="mb-1.5 flex items-center justify-between gap-2 px-1 text-[11px] text-[var(--fg-muted)]">
            <span className="truncate font-mono" title={detail.trace_id}>
              trace {detail.trace_id.slice(0, 12)}
            </span>
            <span className="shrink-0 font-mono tabular-nums">
              {detail.spans_count} spans · {fmtMs(detail.summary.total_duration_ms)}
            </span>
          </div>
          <div
            role="tree"
            aria-label="调用树"
            className="space-y-0.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-app)] p-1.5"
          >
            <SpanRow
              node={detail.root}
              depth={0}
              totalMs={detail.summary.total_duration_ms}
              selectedSpanId={selectedSpanId}
              collapsed={collapsed}
              onToggleCollapse={toggleCollapse}
              onSelect={(node) => setSelectedSpanId(node.span_id)}
            />
          </div>

          {selectedSpan && (
            <section className="mt-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-2.5 text-[11px]">
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <span className="truncate font-medium text-[var(--fg-primary)]">{selectedSpan.name}</span>
                <span className="shrink-0 font-mono text-[var(--fg-muted)]">{fmtMs(selectedSpan.duration_ms)}</span>
              </div>
              <dl className="grid grid-cols-[auto_1fr] gap-x-2.5 gap-y-1 text-[var(--fg-secondary)]">
                <dt className="text-[var(--fg-muted)]">span_id</dt>
                <dd className="truncate font-mono">{selectedSpan.span_id}</dd>
                {selectedSpan.parent_span_id && (
                  <>
                    <dt className="text-[var(--fg-muted)]">parent</dt>
                    <dd className="truncate font-mono">{selectedSpan.parent_span_id}</dd>
                  </>
                )}
                <dt className="text-[var(--fg-muted)]">来源</dt>
                <dd className="truncate">{selectedSpan.source || "-"}</dd>
                {selectedSpan.started_at && (
                  <>
                    <dt className="text-[var(--fg-muted)]">时间</dt>
                    <dd className="font-mono">{formatShortTime(selectedSpan.started_at)}</dd>
                  </>
                )}
                {Object.entries(selectedSpan.attributes || {}).slice(0, 10).map(([k, v]) => (
                  <div key={k} className="contents">
                    <dt className="text-[var(--fg-muted)]">{k}</dt>
                    <dd className="break-all font-mono text-[var(--fg-primary)]">
                      {typeof v === "string" ? v : JSON.stringify(v)}
                    </dd>
                  </div>
                ))}
              </dl>
            </section>
          )}
        </>
      )}
    </div>
  );
}
