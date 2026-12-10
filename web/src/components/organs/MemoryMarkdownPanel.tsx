import { useEffect, useState } from "react";
import { CheckCircle2, FileText, Loader2, RefreshCw, Save } from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import type { MemoryMarkdownDocItem } from "@/types/neural";

export function MemoryMarkdownPanel() {
  const [kind, setKind] = useState<"user" | "memory">("user");
  const [doc, setDoc] = useState<MemoryMarkdownDocItem | null>(null);
  const [content, setContent] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function loadDoc(targetKind: "user" | "memory") {
    setLoading(true);
    setError("");
    try {
      const res = await fetchJson<{ document: MemoryMarkdownDocItem }>(
        `/api/memory/markdown?kind=${targetKind}`,
      );
      setDoc(res.document);
      setContent(res.document.content);
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取记忆 Markdown 文件失败。");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadDoc(kind);
  }, [kind]);

  async function handleSave() {
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const res = await fetchJson<{ result: { imported_count: number }; document: MemoryMarkdownDocItem }>(
        "/api/memory/markdown",
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kind, content }),
        },
      );
      setDoc(res.document);
      setContent(res.document.content);
      setNotice(`已保存 ${kind === "user" ? "USER.md" : "MEMORY.md"}，同步写入 ${res.result.imported_count} 条双时态事实。`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存并同步记忆失败。");
    } finally {
      setSaving(false);
    }
  }

  async function handleExport() {
    setSaving(true);
    setError("");
    setNotice("");
    try {
      const res = await fetchJson<{ result: { exported_count: number }; document: MemoryMarkdownDocItem }>(
        "/api/memory/markdown/export",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kind }),
        },
      );
      setDoc(res.document);
      setContent(res.document.content);
      setNotice(`已从 HCME/图谱刷新同步块（共 ${res.result.exported_count} 条摘要），你手动编写的内容保持不变。`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "刷新同步记忆失败。");
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-3">
        <div className="space-y-0.5">
          <div className="flex flex-wrap items-center gap-2">
            <FileText className="size-4 text-[var(--fg-secondary)]" aria-hidden="true" />
            <p className="text-sm font-medium text-[var(--fg-primary)]">人类可编辑记忆文档（双向同步）</p>
            {doc && <Badge tone="neutral">活跃同期事实 {doc.synced_facts}</Badge>}
          </div>
          <p className="text-xs text-[var(--fg-secondary)]">
            直接编辑 `USER.md`（个人偏好）或 `MEMORY.md`（项目约束/决策），标记区块外手写内容不会在刷新时被覆盖。
          </p>
        </div>

        <div className="flex items-center gap-1.5">
          {(["user", "memory"] as const).map((item) => (
            <Button
              key={item}
              type="button"
              size="xs"
              variant={kind === item ? "primary" : "secondary"}
              onClick={() => {
                setNotice("");
                setKind(item);
              }}
            >
              {item === "user" ? "USER.md" : "MEMORY.md"}
            </Button>
          ))}
        </div>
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
          <Loader2 className="size-4 motion-safe:animate-spin" aria-hidden="true" />正在读取记忆文档…
        </p>
      )}

      {!loading && (
        <div className="space-y-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
          {doc && <p className="truncate font-mono text-[11px] text-[var(--fg-secondary)]">文件位置：{doc.path}</p>}
          <textarea
            rows={14}
            value={content}
            onChange={(e) => setContent(e.target.value)}
            className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3 font-mono text-xs leading-relaxed text-[var(--fg-primary)]"
          />
          <div className="flex flex-wrap items-center justify-end gap-2">
            <Button type="button" size="sm" variant="secondary" disabled={saving} onClick={() => void handleExport()}>
              <RefreshCw className="size-3.5" aria-hidden="true" />从记忆刷新同步块
            </Button>
            <Button type="button" size="sm" variant="primary" disabled={saving} onClick={() => void handleSave()}>
              <Save className="size-3.5" aria-hidden="true" />保存并同步到记忆库
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}
