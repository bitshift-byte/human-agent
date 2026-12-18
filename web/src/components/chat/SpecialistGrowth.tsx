import { useEffect, useState } from "react";
import { ChevronRight, RefreshCw } from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";

interface Capability {
  task_type: string;
  label: string;
  samples: number;
  successes: number;
  failures: number;
  corrections: number;
  reworks: number;
  lessons: string[];
}

interface Profile {
  organ_id: string;
  display_name: string;
  status: "trial" | "active" | "dormant" | "retired";
  weight: number | null;
  capabilities: Capability[];
}

interface Suggestion {
  proposal_id: string;
  kind: "trial" | "merge";
  title: string;
  description: string;
  cues: string[];
}

interface GrowthSnapshot {
  profiles: Profile[];
  proposals: Suggestion[];
}

const endpoint = "/api/organs/growth";
const statusNames = { trial: "试用中", active: "在用", dormant: "休眠中", retired: "已归档" };

function CapabilityRow({ item }: { item: Capability }) {
  return (
    <div className="space-y-1.5 border-t border-[var(--border-subtle)] py-3">
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <span className="font-medium text-[var(--fg-primary)]">{item.label}</span>
        <span className="text-xs tabular-nums">成功 {item.successes}/{item.samples} · 返工 {item.reworks} 次 · 纠正 {item.corrections} 次</span>
      </div>
      <div aria-hidden className="h-1 overflow-hidden rounded-full bg-[var(--bg-elevated)]">
        <div className="h-full rounded-full bg-[var(--accent-primary)]" style={{ width: (item.successes / item.samples) * 100 + "%" }} />
      </div>
      {!!item.lessons.length && (
        <ul className="list-disc space-y-1 pl-4 text-xs leading-relaxed">
          {item.lessons.map((lesson) => <li key={lesson}>{lesson}</li>)}
        </ul>
      )}
    </div>
  );
}

function SpecialistProfile({ item }: { item: Profile }) {
  return (
    <details className="group min-w-0 border-b border-[var(--border-subtle)]">
      <summary className="flex min-h-12 cursor-pointer list-none flex-wrap items-center gap-2 py-2 font-medium text-[var(--fg-primary)] [&::-webkit-details-marker]:hidden">
        <ChevronRight aria-hidden className="size-4 shrink-0 group-open:rotate-90" />
        <span className="min-w-0 flex-1 basis-24">{item.display_name}</span>
        <Badge tone={item.status === "trial" ? "neural" : "neutral"}>{statusNames[item.status]}</Badge>
        {item.weight != null && <span className="text-xs font-normal text-[var(--fg-secondary)] tabular-nums">权重 {item.weight.toFixed(2)}</span>}
      </summary>
      {item.capabilities.length ? item.capabilities.map((row) => <CapabilityRow key={row.task_type} item={row} />)
        : <p className="pb-3 text-xs">暂无可核验的同类任务记录。</p>}
    </details>
  );
}

export function SpecialistGrowth({ sessionId }: { sessionId: string }) {
  const [snapshot, setSnapshot] = useState<GrowthSnapshot | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [saving, setSaving] = useState(false);
  const revision = useNeuralStore((state) => state.organRegistryRevision);
  const completed = useNeuralStore((state) => Object.values(state.tasksById)
    .filter((task) => task.status === "completed" || task.status === "failed").length);

  useEffect(() => {
    if (saving) return;
    const controller = new AbortController();
    const { signal } = controller;
    void fetchJson<GrowthSnapshot>(endpoint, { signal })
      .then((data) => { if (!signal.aborted) { setSnapshot(data); setLoadError(""); } })
      .catch((reason) => {
        if (!signal.aborted) setLoadError(reason instanceof Error ? reason.message : "专员成长记录暂时无法读取。");
      });
    return () => controller.abort();
  }, [sessionId, revision, completed, refresh, saving]);

  async function decide(item: Suggestion, approved: boolean) {
    if (saving) return;
    setSaving(true);
    setError("");
    setMessage("");
    try {
      const updated = await fetchJson<GrowthSnapshot>(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ proposal_id: item.proposal_id, approved }),
      });
      setSnapshot(updated);
      setMessage(!approved ? "已拒绝这条建议。" : item.kind === "trial" ? "已创建试用专员。" : "已合并触发词，原专员已归档。");
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "建议未能处理，请刷新后核对。");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section aria-label="专员成长" className="min-w-0 space-y-5 text-[13px] leading-relaxed text-[var(--fg-secondary)] [overflow-wrap:anywhere]">
      <div className="space-y-1">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-[var(--fg-primary)]">专员成长</h3>
          <Button type="button" size="xs" variant="ghost" disabled={saving} onClick={() => {
            setError(""); setMessage(""); setRefresh((n) => n + 1);
          }}>
            <RefreshCw aria-hidden className="size-3.5" />刷新记录
          </Button>
        </div>
        <p>每位专员按任务类型统计本项目最近 32 项有验收依据的任务。下次处理同类工作时，会参考这些经验。</p>
      </div>
      {(error || loadError) && <p role="alert" className="text-[var(--status-danger)]">{error || loadError}</p>}
      {message && <p role="status" className="text-[var(--accent-primary)]">{message}</p>}
      {!snapshot && !error && !loadError && <p role="status">正在读取记录…</p>}
      {!!snapshot?.proposals.length && (
        <div className="space-y-3">
          <h4 className="font-medium text-[var(--fg-primary)]">待你确认 · {snapshot.proposals.length}</h4>
          {snapshot.proposals.map((item) => (
            <article key={item.proposal_id} className="space-y-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3.5">
              <h5 className="font-medium text-[var(--fg-primary)]">{item.title}</h5>
              <p>{item.description}</p>
              <p className="text-xs">触发词 · {item.cues.join("、")}</p>
              <div className="flex flex-wrap gap-2">
                <Button type="button" disabled={saving} variant="primary" onClick={() => void decide(item, true)}>
                  {item.kind === "trial" ? "确认试用" : "确认合并"}
                </Button>
                <Button type="button" disabled={saving} onClick={() => void decide(item, false)}>拒绝</Button>
              </div>
            </article>
          ))}
        </div>
      )}
      {snapshot && (
        <div>
          <h4 className="mb-1 font-medium text-[var(--fg-primary)]">专员能力与经验</h4>
          {snapshot.profiles.length
            ? snapshot.profiles.map((item) => <SpecialistProfile key={item.organ_id} item={item} />)
            : <p className="pt-2">还没有可核验的任务记录。执行结果、验收结果或你的纠正会在这里留下记录。</p>}
        </div>
      )}
    </section>
  );
}
