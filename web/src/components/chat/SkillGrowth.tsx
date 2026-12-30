import { useEffect, useRef, useState } from "react";
import { ReportMethods } from "./ReportMethods";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";

const labels = { pending: "待审核", approved: "已启用", rejected: "已拒绝", disabled: "已停用" };
type Decision = "approve" | "reject" | "disable";
type TransferKind = "session" | "project";
type TransferOptions = Record<TransferKind, boolean>;
const inputStyle = "mt-1 w-full rounded-md border border-[var(--border-subtle)] bg-[var(--bg-app)] px-2 py-1.5 text-[var(--fg-primary)]";
interface Draft {
  draft_id: string;
  skill_id: string;
  digest: string;
  status: keyof typeof labels;
  name: string;
  skill_markdown: string;
  evidence_summary: string;
  source_roots: string[];
  verification_receipt: string;
  disabled_reason: string;
  transfer_kind: TransferKind | "";
  usage: { passed: number; failed: number; unknown: number };
}

export function SkillGrowth({ sessionId }: { sessionId: string }) {
  return <ScopedGrowth key={sessionId} sessionId={sessionId} />;
}

function ScopedGrowth({ sessionId }: { sessionId: string }) {
  const [drafts, setDrafts] = useState<Draft[] | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const pending = useRef<AbortController | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [transfer, setTransfer] = useState<TransferOptions>({ session: false, project: false });
  const [issued, setIssued] = useState<{ id: string; code: string } | null>(null);
  const [code, setCode] = useState("");
  const [values, setValues] = useState<Record<string, string>>({});
  const shape = /^(?:session|project)-(12|1d2|1|2|tests|command)-/.exec(code)?.[1];
  const slots = shape === "1d2" ? ["1"] : shape && [...shape].every((ch) => ch === "1" || ch === "2") ? [...shape] : [];
  const url = `/api/skill-growth?session_id=${encodeURIComponent(sessionId)}`;

  useEffect(() => {
    const controller = new AbortController();
    pending.current = controller;
    fetchJson<{ drafts: Draft[]; transfer: TransferOptions }>(url, { signal: controller.signal }).then(data => {
      if (!controller.signal.aborted) {
        setDrafts(data.drafts);
        setTransfer(data.transfer);
        setError("");
      }
    }).catch((err: Error) => {
      if (!controller.signal.aborted) setError(err.message);
    });
    return () => controller.abort();
  }, [url, refresh]);

  async function submit(action: Record<string, unknown>) {
    pending.current?.abort();
    setBusy(String(action.action));
    setError("");
    try {
      const result = await fetchJson<{ draft: Draft } | { code: string }>(url, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(action),
      });
      if ("code" in result) {
        setIssued({ id: String(action.draft_id), code: result.code });
        return;
      }
      const { draft } = result;
      if (action.action === "redeem_transfer") {
        setDrafts(current => [draft, ...(current ?? [])]);
        setCode("");
        setValues({});
      } else {
        setDrafts(current => current?.map(row => row.draft_id === draft.draft_id ? draft : row) ?? []);
        if (issued?.id === draft.draft_id) setIssued(null);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "未保存，请刷新后重试。");
    } finally {
      setBusy("");
    }
  }

  function decide(item: Draft, action: Decision | "issue_transfer", kind?: TransferKind) {
    return submit({ action, draft_id: item.draft_id, digest: item.digest, kind });
  }

  return (
    <section className="min-w-0 space-y-3 text-xs leading-relaxed text-[var(--fg-secondary)]" aria-label="技能成长">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-medium text-[var(--fg-primary)]">技能成长</h3>
        <Button size="xs" variant="ghost" disabled={!!busy} onClick={() => setRefresh(v => v + 1)}>刷新</Button>
      </div>
      {error && <p role="alert" className="text-[var(--status-danger)]">{error}</p>}
      <ReportMethods key={refresh} session={sessionId}/>
      {!drafts && !error && <p role="status">正在读取技能记录…</p>}
      {(transfer.session || transfer.project) && (
        <details className="space-y-2">
          <summary className="cursor-pointer text-[var(--fg-primary)]">用授权码导入方法</summary>
          <p>在原对话已启用的技能下获取授权码。导入后须在本对话复验并重新批准。</p>
          <label className="block">一次性授权码
            <input className={inputStyle} autoComplete="off" spellCheck={false} value={code} maxLength={100}
              onChange={event => { setCode(event.target.value.trim()); setValues({}); }} />
          </label>
          {slots.map(position => (
            <label key={position} className="block">本对话的第{position}行固定内容
              <input className={inputStyle} value={values[position] ?? ""} maxLength={80}
                onChange={event => setValues({ ...values, [position]: event.target.value })} />
            </label>
          ))}
          <Button size="xs" disabled={!!busy || !shape || slots.some(slot => !values[slot]?.trim())}
            onClick={() => submit({ action: "redeem_transfer", code, fields: values })}>导入并复验</Button>
        </details>
      )}
      {drafts?.length === 0 && (
        <p>同一文件模板或命令流程在本对话中有 3 个独立任务通过验收后，系统会尝试生成草稿。通过隔离验证、经你批准后，专员才能加载。</p>
      )}
      {drafts?.map(item => {
        const { passed, failed, unknown } = item.usage;
        const unavailable = !!item.disabled_reason && (item.status === "approved" || item.status === "pending");
        return (
          <article key={item.draft_id} className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3">
            <header className="flex flex-wrap items-center gap-2">
              <strong className="text-[13px] font-medium text-[var(--fg-primary)]">{item.name}</strong>
              <Badge tone={unavailable ? "warn" : item.status === "approved" ? "ok" : item.status === "pending" ? "warn" : "neutral"}>
                {unavailable ? "暂不可用" : labels[item.status]}
              </Badge>
            </header>
            <p>{item.evidence_summary}{item.verification_receipt}</p>
            <details>
              <summary className="cursor-pointer text-[var(--fg-primary)]">查看技能全文与来源任务</summary>
              <pre className="my-2 whitespace-pre-wrap break-words rounded-lg bg-[var(--bg-app)] p-3 font-mono text-xs">
                {item.skill_markdown}
              </pre>
              {item.source_roots.length > 0 && <p className="break-all">来源任务　{item.source_roots.join("、")}</p>}
              <p className="break-all">技能 ID　{item.skill_id} · 版本 {item.digest.slice(0, 12)}</p>
              {item.status === "pending" && <div className="mt-2 space-y-2">
                <p>仅供本对话使用。启用后仍会逐项检查操作权限。连续两次验收失败会自动停用。</p>
                <div className="flex flex-wrap gap-2">
                  <Button variant="primary" disabled={!!busy || unavailable} onClick={() => decide(item, "approve")}>批准并启用</Button>
                  <Button disabled={!!busy} onClick={() => decide(item, "reject")}>拒绝草稿</Button>
                </div>
              </div>}
            </details>
            {(item.status === "approved" || item.status === "disabled") && (
              <p>实际加载 {passed + failed + unknown} 个任务 · 验收通过 {passed} · 失败 {failed} · 未确认 {unknown}</p>
            )}
            {item.disabled_reason && <p>{item.disabled_reason}</p>}
            {item.status === "approved" && !unavailable && !item.transfer_kind && (transfer.session || transfer.project) && (
              <details className="space-y-2">
                <summary className="cursor-pointer text-[var(--fg-primary)]">授权迁移方法</summary>
                <p>仅授权复用步骤和固定行的位置。文件、字段值、历史参数和操作权限留在原处。停用来源后，导入的方法也将无法加载。</p>
                <div className="flex flex-wrap gap-2">
                  {transfer.session && <Button size="xs" disabled={!!busy} onClick={() => decide(item, "issue_transfer", "session")}>
                    授权本项目其他对话
                  </Button>}
                  {transfer.project && <Button size="xs" disabled={!!busy} onClick={() => decide(item, "issue_transfer", "project")}>
                    授权其他项目
                  </Button>}
                </div>
                {issued?.id === item.draft_id && (
                  <label className="block">复制到目标对话，15 分钟内有效。再次生成会使旧码失效。
                    <input className={inputStyle} aria-label="复制迁移授权码" value={issued.code}
                      readOnly onFocus={event => event.currentTarget.select()} />
                  </label>
                )}
              </details>
            )}
            {item.status === "approved" && (
              <Button size="xs" disabled={!!busy} onClick={() => decide(item, "disable")}>停用并撤回技能</Button>
            )}
          </article>
        );
      })}
    </section>
  );
}
