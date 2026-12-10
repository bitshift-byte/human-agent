import { useEffect, useState, type FormEvent } from "react";
import { CheckCircle2, Clock, Loader2, Play, Plus, Trash2 } from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import type { UserScheduleItem } from "@/types/neural";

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

  return (
    <section className="space-y-4">
      <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-4">
        <h2 className="text-sm font-semibold text-[var(--fg-primary)]">新增个人定时任务 (Cron)</h2>
        <p className="mt-0.5 text-xs text-[var(--fg-secondary)]">
          任务按设定 Cron 自动投递至总管大脑执行；涉及敏感命令或外联操作仍受 SpinalGuard 审批拦截保护。
        </p>

        <form onSubmit={(e) => void handleCreate(e)} className="mt-3 grid gap-2.5 sm:grid-cols-2">
          <input
            type="text"
            placeholder="任务名称（如：每日工作区巡检）"
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
            className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs text-[var(--fg-primary)]"
          />
          <div className="flex gap-2">
            <input
              type="text"
              placeholder="Cron 表达式 (分 时 日 月 周)"
              value={cronExpr}
              onChange={(e) => setCronExpr(e.target.value)}
              required
              className="min-w-0 flex-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 font-mono text-xs text-[var(--fg-primary)]"
            />
            <input
              type="text"
              placeholder="时区"
              value={timezone}
              onChange={(e) => setTimezone(e.target.value)}
              className="w-32 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1.5 text-xs text-[var(--fg-primary)]"
            />
          </div>
          <div className="flex flex-wrap items-center gap-1.5 sm:col-span-2">
            <span className="text-[11px] text-[var(--fg-secondary)]">常用模板：</span>
            {CRON_PRESETS.map((preset) => (
              <button
                key={preset.expr}
                type="button"
                onClick={() => setCronExpr(preset.expr)}
                className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-0.5 text-[11px] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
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
            className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-xs text-[var(--fg-primary)] sm:col-span-2"
          />
          <div className="flex flex-wrap items-center justify-between gap-2 sm:col-span-2">
            <label className="flex items-center gap-2 text-xs text-[var(--fg-secondary)]">
              <input
                type="checkbox"
                checked={deliverToIm}
                onChange={(e) => setDeliverToIm(e.target.checked)}
              />
              结果同步推送到已启用的 IM 网关
            </label>
            <Button type="submit" size="sm" variant="primary" disabled={busyId === "__create__"}>
              <Plus className="size-3.5" aria-hidden="true" />添加定时任务
            </Button>
          </div>
        </form>
      </div>

      {error && <p role="alert" className="rounded-lg bg-[var(--status-danger-soft)] px-3 py-2 text-sm text-[var(--status-danger)]">{error}</p>}
      {notice && (
        <p role="status" className="flex items-center gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-sm text-[var(--fg-primary)]">
          <CheckCircle2 className="size-4 text-[var(--status-ok)]" aria-hidden="true" />
          {notice}
        </p>
      )}
      {loading && (
        <p role="status" className="flex items-center gap-2 text-sm text-[var(--fg-secondary)]">
          <Loader2 className="size-4 motion-safe:animate-spin" aria-hidden="true" />正在读取定时任务…
        </p>
      )}

      {!loading && schedules.length === 0 && (
        <div className="rounded-xl border border-dashed border-[var(--border-subtle)] px-4 py-8 text-center text-sm text-[var(--fg-secondary)]">
          尚未配置用户级定时任务。可在上方添加每日早报或代码巡检任务。
        </div>
      )}

      <div className="grid gap-3 md:grid-cols-2">
        {schedules.map((item) => {
          const busy = busyId === item.schedule_id;
          return (
            <article key={item.schedule_id}
              className="flex flex-col justify-between gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Clock className="size-4 text-[var(--fg-secondary)]" aria-hidden="true" />
                  <h3 className="text-sm font-semibold text-[var(--fg-primary)]">{item.name}</h3>
                  <Badge tone={item.enabled ? "ok" : "neutral"}>{item.enabled ? "运行中" : "已暂停"}</Badge>
                  {item.deliver_to_im && <Badge tone="neural">推送 IM</Badge>}
                </div>
                <p className="font-mono text-xs text-[var(--fg-secondary)]">{item.cron_expr} · {item.timezone}</p>
                <p className="text-xs leading-relaxed text-[var(--fg-primary)]">{item.prompt}</p>
                <p className="text-[11px] text-[var(--fg-secondary)]">
                  累计触发 {item.run_count} 次
                  {item.last_status ? ` · 上次状态：${item.last_status}` : ""}
                  {item.next_run_at ? ` · 下次运行：${item.next_run_at}` : ""}
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2 border-t border-[var(--border-subtle)] pt-2.5">
                <Button type="button" size="xs" variant="neural" disabled={busy} onClick={() => void triggerNow(item)}>
                  <Play className="size-3" aria-hidden="true" />立即执行
                </Button>
                <Button type="button" size="xs" variant="secondary" disabled={busy} onClick={() => void toggleEnabled(item)}>
                  {item.enabled ? "暂停" : "启用"}
                </Button>
                <Button type="button" size="xs" variant="ghost" className="text-[var(--status-danger)]"
                  disabled={busy} onClick={() => void removeSchedule(item)}>
                  <Trash2 className="size-3.5" aria-hidden="true" />删除
                </Button>
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}
