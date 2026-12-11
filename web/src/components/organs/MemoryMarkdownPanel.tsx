import { useEffect, useState } from "react";
import { ArrowUpRight, CheckCircle2, Code2, Eye, FileText, Loader2, RefreshCw, Save } from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { MarkdownView } from "@/components/ui/MarkdownView";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import type { MemoryMarkdownDocItem } from "@/types/neural";
import { cn, formatRelativeTime } from "@/lib/utils";

const DOC_META: Record<"user" | "memory", { filename: string; desc: string }> = {
  user: {
    filename: "USER.md",
    desc: "个人长期偏好规则与交互习惯（同步写入双时态记忆）",
  },
  memory: {
    filename: "MEMORY.md",
    desc: "项目关键约束、架构决策与长期规范归档",
  },
};

export function MemoryMarkdownPanel() {
  const [kind, setKind] = useState<"user" | "memory">("user");
  const [doc, setDoc] = useState<MemoryMarkdownDocItem | null>(null);
  const [content, setContent] = useState("");
  const [viewMode, setViewMode] = useState<"preview" | "edit">("preview");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const setActivePage = useNeuralStore((s) => s.setActivePage);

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
      setNotice(`已保存 ${DOC_META[kind].filename}，同步写入 ${res.result.imported_count} 条双时态事实。`);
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
      {/* Header Banner */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-3">
        <div className="space-y-0.5">
          <div className="flex items-center gap-2">
            <FileText className="size-4 text-[var(--accent-primary)]" aria-hidden="true" />
            <p className="text-sm font-semibold text-[var(--fg-primary)]">人类可编辑记忆文档（双向同步）</p>
          </div>
          <p className="text-xs text-[var(--fg-secondary)]">
            直接编辑 <code className="font-mono">USER.md</code>（个人偏好）或 <code className="font-mono">MEMORY.md</code>（项目约束/决策），标记区块外手写内容不会在刷新时被覆盖。
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Button type="button" size="sm" variant="secondary" disabled={saving || loading} onClick={() => void handleExport()}>
            <RefreshCw className={cn("size-3.5", saving && "animate-spin")} aria-hidden="true" />
            <span>从记忆刷新同步块</span>
          </Button>
          <Button type="button" size="sm" variant="primary" disabled={saving || loading} onClick={() => void handleSave()}>
            <Save className="size-3.5" aria-hidden="true" />
            <span>保存并同步</span>
          </Button>
        </div>
      </div>

      {/* 3 KPI Summary Cards */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 shadow-[var(--shadow-card)]">
          <div className="text-xs font-medium text-[var(--fg-secondary)]">本地 Markdown 记忆文件</div>
          <div className="mt-1.5 text-[26px] font-bold leading-none tabular-nums text-[var(--fg-primary)]">
            2
          </div>
        </div>
        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 shadow-[var(--shadow-card)]">
          <div className="text-xs font-medium text-[var(--fg-secondary)]">当前文档活跃同期事实</div>
          <div className="mt-1.5 text-[26px] font-bold leading-none tabular-nums text-[var(--accent-primary)]">
            {doc?.synced_facts ?? 0}
          </div>
        </div>
        <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 shadow-[var(--shadow-card)]">
          <div className="text-xs font-medium text-[var(--fg-secondary)]">最近同步时间</div>
          <div className="mt-1.5 text-[22px] font-bold leading-none tabular-nums text-[var(--status-ok)]">
            {doc?.updated_at ? formatRelativeTime(doc.updated_at) : "—"}
          </div>
        </div>
      </div>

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

      {/* Split File List + Preview/Editor */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        <aside
          aria-label="本地记忆文件列表"
          className="flex flex-col divide-y divide-[var(--border-subtle)] overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)] lg:col-span-4"
        >
          <div className="flex items-center justify-between bg-[var(--bg-sidebar)] px-4 py-2.5 text-xs text-[var(--fg-muted)]">
            <span className="font-mono">memory/</span>
            <span className="tabular-nums">2 个核心文档</span>
          </div>

          {(["user", "memory"] as const).map((item) => {
            const selected = kind === item;
            const meta = DOC_META[item];
            return (
              <button
                key={item}
                type="button"
                onClick={() => {
                  setNotice("");
                  setKind(item);
                }}
                className={cn(
                  "flex w-full flex-col gap-1.5 p-4 text-left transition-colors cursor-pointer",
                  selected
                    ? "border-l-4 border-l-[var(--accent-primary)] bg-[var(--accent-neural-soft)]/35"
                    : "hover:bg-[var(--bg-sidebar)]"
                )}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-sm font-semibold text-[var(--fg-primary)]">
                    {meta.filename}
                  </span>
                  <Badge tone={selected ? "ok" : "neutral"}>
                    {selected ? "当前打开" : "已索引"}
                  </Badge>
                </div>
                <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">{meta.desc}</p>
              </button>
            );
          })}
        </aside>

        <section
          aria-label="记忆文件内容预览"
          className="flex flex-col justify-between overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)] lg:col-span-8"
        >
          <div className="flex flex-col">
            <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-subtle)] px-5 py-3.5">
              <div className="flex min-w-0 items-center gap-2">
                <FileText className="size-4 shrink-0 text-[var(--accent-primary)]" aria-hidden="true" />
                <h2 className="font-mono text-sm font-semibold text-[var(--fg-primary)]">
                  {DOC_META[kind].filename}
                </h2>
                {doc?.updated_at && (
                  <span className="text-xs tabular-nums text-[var(--fg-muted)]">
                    · 更新于 {formatRelativeTime(doc.updated_at)}
                  </span>
                )}
              </div>

              <div className="inline-flex rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-0.5">
                <button
                  type="button"
                  onClick={() => setViewMode("preview")}
                  className={cn(
                    "inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-xs font-medium transition cursor-pointer",
                    viewMode === "preview"
                      ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-[var(--shadow-card)]"
                      : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                  )}
                >
                  <Eye className="size-3.5" aria-hidden="true" />
                  <span>阅读预览</span>
                </button>
                <button
                  type="button"
                  onClick={() => setViewMode("edit")}
                  className={cn(
                    "inline-flex items-center gap-1 rounded-md px-2.5 py-1 text-xs font-medium transition cursor-pointer",
                    viewMode === "edit"
                      ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-[var(--shadow-card)]"
                      : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                  )}
                >
                  <Code2 className="size-3.5" aria-hidden="true" />
                  <span>编辑原文</span>
                </button>
              </div>
            </header>

            {loading ? (
              <div className="flex items-center gap-2 p-6 text-sm text-[var(--fg-secondary)]">
                <Loader2 className="size-4 motion-safe:animate-spin text-[var(--accent-primary)]" aria-hidden="true" />
                <span>正在读取记忆文档…</span>
              </div>
            ) : viewMode === "preview" ? (
              <div className="max-h-[440px] overflow-y-auto p-5">
                {content.trim() ? (
                  <MarkdownView text={content} variant="document" allowImages={false} />
                ) : (
                  <p className="text-xs text-[var(--fg-muted)]">当前文档暂无内容，切换到「编辑原文」即可编写。</p>
                )}
              </div>
            ) : (
              <div className="p-4">
                <textarea
                  rows={16}
                  value={content}
                  onChange={(e) => setContent(e.target.value)}
                  className="w-full rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3.5 font-mono text-xs leading-relaxed text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                />
              </div>
            )}
          </div>

          <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-5 py-3 text-xs">
            <span className="truncate font-mono text-[11px] text-[var(--fg-muted)]" title={doc?.path}>
              {doc?.path ? `${doc.path} · UTF-8` : "UTF-8 · Markdown"}
            </span>
            <button
              type="button"
              onClick={() => setActivePage("neurons")}
              className="inline-flex items-center gap-1 font-medium text-[var(--accent-primary)] hover:underline cursor-pointer"
            >
              <span>在神经图谱中查看关联</span>
              <ArrowUpRight className="size-3.5" aria-hidden="true" />
            </button>
          </footer>
        </section>
      </div>
    </section>
  );
}
