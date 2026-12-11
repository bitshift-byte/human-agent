import { useEffect, useState, type FormEvent } from "react";
import { CheckCircle2, Clock, Loader2, PauseCircle, Play, Plus, RefreshCw, Trash2 } from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import type { UserScheduleItem } from "@/types/neural";
import { cn } from "@/lib/utils";

const CRON_PRESETS = [
  { label: "工作日早报 (0 9 * * 1-5)", expr: "0 9 * * 1-5" },
  { label: "每小时巡检 (0 * * * *)", expr: "0 * * * *" },
  { label: "每日晚间复盘 (0 21 * * *)", expr: "0 21 * * *" },
];

export function SchedulesPanel() {
  const [schedules, setSchedules] = useState<UserScheduleItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [showForm, setShowForm] = useState(false);

  const [name, setName] = useState("");
  const [cronExpr, setCronExpr] = useState("0 9 * * 1-5");
  const [timezone, setTimezone] = useState("Asia/Shanghai");
  const [prompt, setPrompt] = useState("");
  const [deliverToIm, setDeliverToIm] = useState(false);

  async function reload() {
    setLoading(true);
    try {
      const res = await fetchJson<{ schedules: UserScheduleItem[] }>("/api/schedules");
      setSchedules(res.schedules);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取定时任务列表失败。");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void reload();
  }, []);

  async function handleCreate(e: FormEvent) {
    e.preventDefault();
    setBusyId("__create__");
    setError("");
    setNotice("");
    try {
      await fetchJson("/api/schedules", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: name.trim(),
          cron_expr: cronExpr.trim(),
          timezone: timezone.trim() || "Asia/Shanghai",
          prompt: prompt.trim(),
          enabled: true,
          deliver_to_im: deliverToIm,
        }),
      });
      setName("");
      setPrompt("");
      setShowForm(false);
      setNotice("已创建定时任务。高风险动作仍需经工作台审批后才会执行。");
      await reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "创建定时任务失败。");
    } finally {
      setBusyId(null);
    }
  }

  async function toggleEnabled(item: UserScheduleItem) {
    setBusyId(item.schedule_id);
    setError("");
    try {
      await fetchJson(`/api/schedules/${encodeURIComponent(item.schedule_id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !item.enabled }),
      });
      await reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新定时任务状态失败。");
    } finally {
      setBusyId(null);
    }
  }

  async function triggerNow(item: UserScheduleItem) {
    setBusyId(item.schedule_id);
    setError("");
    setNotice("");
    try {
      await fetchJson(`/api/schedules/${encodeURIComponent(item.schedule_id)}/trigger`, { method: "POST" });
      setNotice(`已立即触发「${item.name}」，执行进展可在对话工作台查看。`);
      await reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "触发定时任务失败。");
    } finally {
      setBusyId(null);
    }
  }

  async function removeSchedule(item: UserScheduleItem) {
    setBusyId(item.schedule_id);
    setError("");
    try {
      await fetchJson(`/api/schedules/${encodeURIComponent(item.schedule_id)}`, { method: "DELETE" });
      await reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除定时任务失败。");
    } finally {
      setBusyId(null);
    }
  }

  const runningCount = schedules.filter((s) => s.enabled).length;
  const totalRuns = schedules.reduce((sum, s) => sum + (s.run_count || 0), 0);
  const nextRun = schedules
    .filter((s) => s.enabled && s.next_run_at)
    .map((s) => s.next_run_at as string)
    .sort()[0];
  const nextRunLabel = nextRun
    ? (() => {
        const d = new Date(nextRun);
        return Number.isNaN(d.getTime())
          ? nextRun
          : d.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
      })()
    : "暂无排程";

  return (
    <section className="space-y-4">
      {/* Header Banner */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-3">
        <div className="space-y-0.5">
          <p className="text-sm font-semibold text-[var(--fg-primary)]">定时任务调度（Cron / APScheduler）</p>
          <p className="text-xs text-[var(--fg-secondary)]">
            任务按设定 Cron 自动投递至总管大脑执行；涉及敏感命令或外联操作仍受 SpinalGuard 审批拦截保护。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            size="icon"
            variant="secondary"
            aria-label="刷新任务队列"
            disabled={loading}
            onClick={() => void reload()}
          >
            <RefreshCw className={cn("size-4", loading && "animate-spin")} aria-hidden="true" />
          </Button>
          <Button type="button" size="md" variant="primary" onClick={() => setShowForm((v) => !v)}>
            <Plus className="size-4" aria-hidden="true" />
            <span>{showForm ? "收起表单" : "新建定时任务"}</span>
          </Button>
        </div>
      </div>

      {/* 3 KPI Summary Cards */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 shadow-[var(--shadow-card)]">
          <div className="text-xs font-medium text-[var(--fg-secondary)]">运行中任务</div>
          <div className="mt-1.5 text-[26px] font-bold leading-none tabular-nums text-[var(--status-ok)]">
            {runningCount}
          </div>
        </div>
        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 shadow-[var(--shadow-card)]">
          <div className="text-xs font-medium text-[var(--fg-secondary)]">累计已自动执行</div>
          <div className="mt-1.5 text-[26px] font-bold leading-none tabular-nums text-[var(--fg-primary)]">
            {totalRuns} 次
          </div>
        </div>
        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 shadow-[var(--shadow-card)]">
          <div className="text-xs font-medium text-[var(--fg-secondary)]">下一次触发</div>
          <div className="mt-1.5 text-[26px] font-bold leading-none tabular-nums text-[var(--accent-primary)]">
            {nextRunLabel}
          </div>
        </div>
      </div>

      {/* Collapsible Creation Form */}
      {showForm && (
        <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
          <h2 className="text-sm font-semibold text-[var(--fg-primary)]">新增个人定时任务 (Cron)</h2>
          <form onSubmit={(e) => void handleCreate(e)} className="mt-3.5 grid gap-3 sm:grid-cols-2">
            <input
              type="text"
              placeholder="任务名称（如：每日工作区巡检）"
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
              className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
            />
            <div className="flex gap-2">
              <input
                type="text"
                placeholder="Cron 表达式 (分 时 日 月 周)"
                value={cronExpr}
                onChange={(e) => setCronExpr(e.target.value)}
                required
                className="min-w-0 flex-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 font-mono text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
              />
              <input
                type="text"
                placeholder="时区"
                value={timezone}
                onChange={(e) => setTimezone(e.target.value)}
                className="w-32 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2.5 py-2 text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
              />
            </div>
            <div className="flex flex-wrap items-center gap-1.5 sm:col-span-2">
              <span className="text-[11px] text-[var(--fg-muted)]">常用模板：</span>
              {CRON_PRESETS.map((preset) => (
                <button
                  key={preset.expr}
                  type="button"
                  onClick={() => setCronExpr(preset.expr)}
                  className="rounded-full border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2.5 py-0.5 text-[11px] text-[var(--fg-secondary)] hover:border-[var(--accent-primary)] hover:text-[var(--fg-primary)] cursor-pointer"
                >
                  {preset.label}
                </button>
              ))}
            </div>
            <textarea
              rows={2}
              placeholder="触发时发送给总管的指令…"
              value={prompt}
              onChange={(e) => setPrompt(e.target.value)}
              required
              className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none sm:col-span-2"
            />
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-subtle)] pt-3 sm:col-span-2">
              <label className="flex items-center gap-2 text-xs text-[var(--fg-secondary)] cursor-pointer">
                <input
                  type="checkbox"
                  className="size-4 accent-[var(--accent-primary)]"
                  checked={deliverToIm}
                  onChange={(e) => setDeliverToIm(e.target.checked)}
                />
                结果同步推送到已启用的 IM 网关
              </label>
              <div className="flex items-center gap-2">
                <Button type="button" size="sm" variant="ghost" onClick={() => setShowForm(false)}>
                  取消
                </Button>
                <Button type="submit" size="sm" variant="primary" disabled={busyId === "__create__"}>
                  <Plus className="size-3.5" aria-hidden="true" />添加定时任务
                </Button>
              </div>
            </div>
          </form>
        </div>
      )}

      {error && (
        <p role="alert" className="rounded-xl border border-[var(--status-danger)]/30 bg-[var(--status-danger-soft)] px-3.5 py-2.5 text-sm text-[var(--status-danger-ink)]">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="flex items-center gap-2 rounded-xl border border-[var(--status-ok)]/25 bg-[var(--status-ok-soft)] px-3.5 py-2.5 text-sm text-[var(--status-ok-ink)]">
          <CheckCircle2 className="size-4 shrink-0" aria-hidden="true" />
          {notice}
        </p>
      )}
      {loading && (
        <p role="status" className="flex items-center gap-2 text-sm text-[var(--fg-secondary)]">
          <Loader2 className="size-4 motion-safe:animate-spin text-[var(--accent-primary)]" aria-hidden="true" />
          <span>正在读取定时任务…</span>
        </p>
      )}

      {!loading && schedules.length === 0 && (
        <div className="rounded-2xl border border-dashed border-[var(--border-strong)] bg-[var(--bg-sidebar)]/60 px-6 py-10 text-center text-sm text-[var(--fg-secondary)]">
          尚未配置用户级定时任务。点击右上角「新建定时任务」即可添加每日早报或代码巡检任务。
        </div>
      )}

      {/* Divided Task List */}
      {schedules.length > 0 && (
        <div className="divide-y divide-[var(--border-subtle)] overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]">
          {schedules.map((item) => {
            const busy = busyId === item.schedule_id;
            return (
              <div
                key={item.schedule_id}
                className={cn(
                  "flex flex-wrap items-center justify-between gap-4 p-5",
                  !item.enabled && "bg-[var(--bg-sidebar)]"
                )}
              >
                <div className="flex min-w-0 flex-1 items-start gap-3">
                  <span
                    className={cn(
                      "flex size-10 shrink-0 items-center justify-center rounded-xl",
                      item.enabled
                        ? "bg-[var(--status-ok-soft)] text-[var(--status-ok-ink)]"
                        : "bg-[var(--bg-elevated)] text-[var(--fg-muted)]"
                    )}
                  >
                    {item.enabled ? (
                      <Clock className="size-5" aria-hidden="true" />
                    ) : (
                      <PauseCircle className="size-5" aria-hidden="true" />
                    )}
                  </span>
                  <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-[15px] font-semibold text-[var(--fg-primary)]">{item.name}</h3>
                      <span className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2 py-0.5 font-mono text-[11px] tabular-nums text-[var(--fg-secondary)]">
                        {item.cron_expr} · {item.timezone}
                      </span>
                      <Badge tone={item.enabled ? "ok" : "neutral"}>
                        {item.enabled ? "运行中" : "已暂停"}
                      </Badge>
                      {item.deliver_to_im && <Badge tone="neural">推送 IM</Badge>}
                    </div>
                    <p className="text-[13px] leading-relaxed text-[var(--fg-secondary)]">{item.prompt}</p>
                    <p className="font-mono text-[11px] tabular-nums text-[var(--fg-muted)]">
                      累计触发 {item.run_count} 次
                      {item.last_status ? ` · 上次状态：${item.last_status}` : ""}
                      {item.next_run_at ? ` · 下次运行：${item.next_run_at}` : ""}
                    </p>
                  </div>
                </div>

                <div className="flex shrink-0 flex-wrap items-center gap-2">
                  <Button
                    type="button"
                    size="xs"
                    variant="secondary"
                    disabled={busy}
                    onClick={() => void triggerNow(item)}
                  >
                    <Play className="size-3" aria-hidden="true" />
                    <span>立即执行</span>
                  </Button>
                  <Button
                    type="button"
                    size="xs"
                    variant={item.enabled ? "secondary" : "primary"}
                    disabled={busy}
                    onClick={() => void toggleEnabled(item)}
                  >
                    {item.enabled ? "暂停" : "恢复运行"}
                  </Button>
                  <Button
                    type="button"
                    size="xs"
                    variant="ghost"
                    className="text-[var(--status-danger)] hover:bg-[var(--status-danger-soft)]"
                    disabled={busy}
                    onClick={() => void removeSchedule(item)}
                  >
                    <Trash2 className="size-3.5" aria-hidden="true" />
                    <span>删除</span>
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
