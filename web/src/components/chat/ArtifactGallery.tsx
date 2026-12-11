import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import {
  Check,
  Code2,
  Copy,
  Download,
  ExternalLink,
  Eye,
  FileCode2,
  FileText,
  Image as ImageIcon,
  ListTree,
  Maximize2,
  Minimize2,
  Type,
  X,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { BrandLogo } from "@/components/ui/BrandLogo";
import { fetchApi, invokeDesktop, isDesktopRuntime } from "@/lib/desktop";
import { DiffViewer } from "@/components/chat/DiffViewer";
import {
  estimateReadingStats,
  extractMarkdownHeadings,
  MarkdownView,
  type MarkdownHeading,
} from "@/components/ui/MarkdownView";

type ArtifactKind = "image" | "html" | "markdown" | "patch" | "text" | "binary";

export interface ArtifactItem {
  index: number;
  relPath: string;
  name: string;
  kind: ArtifactKind;
  downloadUrl: string;
  inlineUrl: string;
}

const IMAGE_EXTS = new Set([
  ".png",
  ".jpg",
  ".jpeg",
  ".gif",
  ".webp",
  ".svg",
  ".bmp",
  ".ico",
]);
const HTML_EXTS = new Set([".html", ".htm"]);
const MARKDOWN_EXTS = new Set([".md", ".markdown"]);
const PATCH_EXTS = new Set([".patch", ".diff"]);
const TEXT_EXTS = new Set([
  ".txt",
  ".log",
  ".json",
  ".csv",
  ".py",
  ".ts",
  ".tsx",
  ".js",
  ".jsx",
  ".css",
  ".yaml",
  ".yml",
  ".xml",
]);

function basename(filePath: string): string {
  const parts = filePath.split(/[\\/]/);
  return parts[parts.length - 1] || filePath;
}

function getExt(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot >= 0 ? name.slice(dot).toLowerCase() : "";
}

function classifyArtifact(name: string): ArtifactKind {
  const ext = getExt(name);
  if (IMAGE_EXTS.has(ext)) return "image";
  if (HTML_EXTS.has(ext)) return "html";
  if (MARKDOWN_EXTS.has(ext)) return "markdown";
  if (PATCH_EXTS.has(ext)) return "patch";
  if (TEXT_EXTS.has(ext)) return "text";
  return "binary";
}

function kindLabel(kind: ArtifactKind): string {
  switch (kind) {
    case "markdown":
      return "文档";
    case "patch":
      return "代码差异";
    case "text":
      return "文本 / 代码";
    default:
      return "文件";
  }
}

function RichArtifact({ item, className, lazy }: { item: ArtifactItem; className: string; lazy?: boolean }) {
  const desktop = isDesktopRuntime();
  const [loaded, setLoaded] = useState<{ source: string; url?: string; html?: string; error?: string } | null>(null);

  useEffect(() => {
    if (!desktop) return;
    const request = new AbortController();
    let location: string | undefined;
    void fetchApi(item.inlineUrl, { signal: request.signal }).then(async (response) => {
      if (!response.ok) throw new Error(`读取失败 (${response.status})`);
      if (item.kind === "html") {
        const content = await response.text();
        const csp = "default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'";
        const meta = `<meta http-equiv="Content-Security-Policy" content="${csp}">`;
        if (!request.signal.aborted) setLoaded({ source: item.inlineUrl, html: meta + content });
      } else {
        const blob = await response.blob();
        if (request.signal.aborted) return;
        location = URL.createObjectURL(blob);
        setLoaded({ source: item.inlineUrl, url: location });
      }
    }).catch(() => {
      if (!request.signal.aborted) setLoaded({ source: item.inlineUrl, error: "无法读取预览" });
    });
    return () => {
      request.abort();
      if (location) URL.revokeObjectURL(location);
    };
  }, [desktop, item.inlineUrl, item.kind]);

  const current = loaded?.source === item.inlineUrl ? loaded : null;
  if (desktop && item.kind === "html" && current?.html) return (
    <iframe srcDoc={current.html} title={item.name} sandbox="" referrerPolicy="no-referrer" className={className} />
  );
  const url = desktop ? current?.url : item.inlineUrl;
  if (!url) return <span role="status" className="p-3 text-xs">{current?.error || "正在读取预览…"}</span>;
  if (item.kind === "html") return (
    <iframe src={url} title={item.name} sandbox="allow-scripts" referrerPolicy="no-referrer" className={className} />
  );
  return <img src={url} alt={item.name} loading={lazy ? "lazy" : undefined} className={className} />;
}

function MarkdownReaderPane({
  content,
  mode,
  fontStyle,
  headings,
  showToc,
}: {
  content: string;
  mode: "rendered" | "source";
  fontStyle: "sans" | "serif";
  headings: MarkdownHeading[];
  showToc: boolean;
}) {
  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const articleRef = useRef<HTMLDivElement>(null);
  const [activeHeadingId, setActiveHeadingId] = useState<string | null>(
    headings[0]?.id ?? null
  );

  useEffect(() => {
    setActiveHeadingId(headings[0]?.id ?? null);
  }, [headings]);

  const handleJump = (heading: MarkdownHeading, index: number) => {
    const headingEls = articleRef.current?.querySelectorAll("h1, h2, h3");
    const target = headingEls?.[index] ?? document.getElementById(heading.id);
    if (target) {
      target.scrollIntoView({ behavior: "smooth", block: "start" });
      setActiveHeadingId(heading.id);
    }
  };

  if (mode === "source") {
    const lines = content.split(/\r?\n/);
    return (
      <div className="flex-1 overflow-auto p-4">
        <div className="mx-auto max-w-4xl overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] font-mono text-xs leading-relaxed text-[var(--fg-primary)]">
          <div className="overflow-x-auto py-3">
            {lines.map((line, idx) => (
              <div key={idx} className="flex px-3 hover:bg-[var(--bg-hover)]/45">
                <span
                  aria-hidden="true"
                  className="mr-4 w-8 shrink-0 select-none text-right text-[11px] text-[var(--fg-muted)]/60"
                >
                  {idx + 1}
                </span>
                <span className="min-w-0 flex-1 whitespace-pre-wrap break-words">
                  {line || "\u200b"}
                </span>
              </div>
            ))}
          </div>
        </div>
      </div>
    );
  }

  const hasToc = showToc && headings.length >= 2;

  return (
    <div className="flex min-h-0 flex-1 overflow-hidden">
      {hasToc && (
        <aside
          aria-label="文档目录"
          className="hidden w-56 shrink-0 flex-col border-r border-[var(--border-subtle)] bg-[var(--bg-sidebar)]/60 md:flex"
        >
          <div className="border-b border-[var(--border-subtle)] px-3.5 py-2 text-[11px] font-semibold text-[var(--fg-secondary)]">
            目录大纲
          </div>
          <nav className="min-h-0 flex-1 overflow-y-auto p-2 space-y-0.5">
            {headings.map((h, idx) => (
              <button
                key={`${h.id}-${idx}`}
                type="button"
                onClick={() => handleJump(h, idx)}
                title={h.text}
                className={cn(
                  "block w-full truncate rounded-md px-2 py-1.5 text-left text-xs transition-colors cursor-pointer",
                  h.level === 1
                    ? "font-medium"
                    : h.level === 2
                    ? "pl-4 text-[11.5px]"
                    : "pl-6 text-[11px]",
                  activeHeadingId === h.id
                    ? "bg-[var(--accent-neural-soft)] font-medium text-[var(--fg-primary)]"
                    : "text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)]"
                )}
              >
                {h.text}
              </button>
            ))}
          </nav>
        </aside>
      )}

      <div ref={scrollContainerRef} className="min-h-0 flex-1 overflow-y-auto">
        <div ref={articleRef} className="mx-auto max-w-[76ch] px-5 py-5 sm:px-8 sm:py-7">
          <MarkdownView text={content} variant="document" fontStyle={fontStyle} enableHeadingIds />
        </div>
      </div>
    </div>
  );
}

function TextPreviewModalContent({
  item,
  onLoadedText,
  markdownMode = "rendered",
  markdownFont = "serif",
  markdownHeadings = [],
  showToc = true,
}: {
  item: ArtifactItem;
  onLoadedText?: (text: string | null) => void;
  markdownMode?: "rendered" | "source";
  markdownFont?: "sans" | "serif";
  markdownHeadings?: MarkdownHeading[];
  showToc?: boolean;
}) {
  const [content, setContent] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setContent(null);
    setError(null);
    onLoadedText?.(null);
    fetchApi(item.inlineUrl)
      .then(async (res) => {
        if (!res.ok) throw new Error(`读取失败 (${res.status})`);
        return res.text();
      })
      .then((text) => {
        if (active) {
          setContent(text);
          onLoadedText?.(text);
        }
      })
      .catch((err) => {
        if (active) {
          setError(err instanceof Error ? err.message : "无法读取文件内容");
        }
      });
    return () => {
      active = false;
    };
  }, [item.inlineUrl, onLoadedText]);

  if (error) {
    return (
      <div className="p-4 py-8 text-center text-xs text-[var(--status-danger)]">
        {error}
      </div>
    );
  }

  if (content === null) {
    return (
      <div className="flex items-center justify-center gap-2.5 p-4 py-12 text-xs text-[var(--fg-muted)]">
        <BrandLogo state="thinking" size={22} />
        <span>正在读取文件内容...</span>
      </div>
    );
  }

  if (item.kind === "markdown") {
    return (
      <MarkdownReaderPane
        content={content}
        mode={markdownMode}
        fontStyle={markdownFont}
        headings={markdownHeadings}
        showToc={showToc}
      />
    );
  }

  if (item.kind === "patch") {
    return (
      <div className="flex-1 overflow-auto p-4">
        <DiffViewer content={content} />
      </div>
    );
  }

  return (
    <div className="flex-1 overflow-auto p-4">
      <pre className="overflow-x-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3.5 font-mono text-xs leading-relaxed text-[var(--fg-primary)] whitespace-pre-wrap break-words">
        {content}
      </pre>
    </div>
  );
}

export function ArtifactGallery({
  taskId,
  paths,
  visibleIndexes,
  compact = false,
  openIndexRequest,
  onClearOpenRequest,
}: {
  taskId: string;
  paths: string[];
  visibleIndexes?: readonly number[];
  compact?: boolean;
  openIndexRequest?: number | null;
  onClearOpenRequest?: () => void;
}) {
  const [previewItem, setPreviewItem] = useState<ArtifactItem | null>(null);
  const [downloadError, setDownloadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const desktop = isDesktopRuntime();
  const [loadedText, setLoadedText] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [mdMode, setMdMode] = useState<"rendered" | "source">("rendered");
  const [mdFont, setMdFont] = useState<"sans" | "serif">(() => {
    try {
      return window.localStorage.getItem("human-agent:md-font") === "sans" ? "sans" : "serif";
    } catch {
      return "serif";
    }
  });
  const [mdFullscreen, setMdFullscreen] = useState(false);
  const [showToc, setShowToc] = useState(true);
  const toggleMdFont = useCallback(() => {
    setMdFont((prev) => {
      const next = prev === "sans" ? "serif" : "sans";
      try {
        window.localStorage.setItem("human-agent:md-font", next);
      } catch {
        // Ignore storage error
      }
      return next;
    });
  }, []);
  const previewTrigger = useRef<HTMLElement | null>(null);
  const galleryRef = useRef<HTMLDivElement>(null);

  const isMarkdownPreview = previewItem?.kind === "markdown";
  const markdownHeadings = useMemo(
    () => (isMarkdownPreview && loadedText ? extractMarkdownHeadings(loadedText) : []),
    [isMarkdownPreview, loadedText]
  );
  const readingStats = useMemo(
    () => (isMarkdownPreview && loadedText ? estimateReadingStats(loadedText) : null),
    [isMarkdownPreview, loadedText]
  );
  const items: ArtifactItem[] = useMemo(() => paths.map((relPath, index) => {
    const name = basename(relPath);
    const baseUrl = `/api/task-files/${encodeURIComponent(taskId)}/${index}`;
    return {
      index,
      relPath,
      name,
      kind: classifyArtifact(name),
      downloadUrl: baseUrl,
      inlineUrl: `${baseUrl}?inline=1`,
    };
  }), [paths, taskId]);

  const openPreview = useCallback((item: ArtifactItem, trigger?: HTMLElement) => {
    const current = document.activeElement;
    previewTrigger.current = trigger ?? (
      current instanceof HTMLElement && current !== document.body ? current : null
    );
    setPreviewItem(item);
    setMdMode("rendered");
    setMdFullscreen(false);
  }, []);

  useEffect(() => {
    if (openIndexRequest !== undefined && openIndexRequest !== null) {
      const target = items.find((it) => it.index === openIndexRequest);
      if (target) {
        openPreview(target);
      }
      onClearOpenRequest?.();
    }
  }, [openIndexRequest, items, onClearOpenRequest, openPreview]);

  if (!paths.length) return null;

  const visibleItems = visibleIndexes ? items.filter((item) => visibleIndexes.includes(item.index)) : items;
  const richItems = visibleItems.filter(
    (it) => it.kind === "image" || it.kind === "html"
  );
  const fileItems = visibleItems.filter(
    (it) => it.kind !== "image" && it.kind !== "html"
  );

  const downloadArtifact = async (item: ArtifactItem) => {
    if (saving) return;
    setDownloadError(null);
    setSaving(true);
    try {
      await invokeDesktop("desktop_save_artifact", { taskId, index: item.index, displayName: item.name });
    } catch (error) {
      setDownloadError(typeof error === "string" ? error : "无法保存文件。");
    } finally {
      setSaving(false);
    }
  };

  const handleCopyText = async () => {
    if (!loadedText) return;
    try {
      await navigator.clipboard.writeText(loadedText);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      // Ignore clipboard failure
    }
  };

  return (
    <div ref={galleryRef} className="min-w-0 space-y-2">
      {downloadError && <p role="alert" className="text-xs text-[var(--status-danger)]">{downloadError}</p>}
      {/* Inline Rich Previews: Images & Sandboxed HTML */}
      {richItems.length > 0 && (
        <div className="space-y-2.5">
          {richItems.map((item) => (
            <div
              key={`${taskId}-rich-${item.index}`}
              className="overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)]"
            >
              <div className="flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1.5 text-xs">
                <span className="flex min-w-0 items-center gap-1.5 font-medium text-[var(--fg-primary)]">
                  {item.kind === "image" ? (
                    <ImageIcon className="h-3.5 w-3.5 shrink-0 text-[var(--accent-neural)]" />
                  ) : (
                    <Code2 className="h-3.5 w-3.5 shrink-0 text-[var(--accent-neural)]" />
                  )}
                  <span className="truncate" title={item.relPath}>
                    {item.name}
                  </span>
                </span>

                <div className="flex shrink-0 items-center gap-1 text-[11px]">
                  <button
                    type="button"
                    onClick={(event) => openPreview(item, event.currentTarget)}
                    data-artifact-preview
                    aria-label={`放大 ${item.name}`}
                    className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] cursor-pointer"
                    title="全屏预览"
                  >
                    <Maximize2 className="h-3 w-3" />
                    <span>放大</span>
                  </button>
                  {!desktop && <a
                    href={item.inlineUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)]"
                    title="在新标签页打开"
                    aria-label={`在新标签页打开 ${item.name}`}
                  >
                    <ExternalLink className="h-3 w-3" />
                  </a>}
                  <a
                    href={desktop ? "#" : item.downloadUrl}
                    onClick={desktop ? (event) => { event.preventDefault(); void downloadArtifact(item); } : undefined}
                    download={desktop ? undefined : item.name}
                    className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)]"
                    title="下载文件"
                    aria-label={`下载 ${item.name}`}
                  >
                    <Download className="h-3 w-3" />
                  </a>
                </div>
              </div>

              {item.kind === "image" ? (
                <button
                  type="button"
                  aria-label={`预览 ${item.name}`}
                  onClick={(event) => openPreview(item, event.currentTarget)}
                  className="flex w-full cursor-zoom-in items-center justify-center bg-[var(--bg-app)] p-3 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--accent-neural)]"
                >
                  <RichArtifact item={item} lazy className="max-h-64 min-w-0 w-auto rounded object-contain" />
                </button>
              ) : (
                <div className="bg-white">
                  <RichArtifact item={item} className="h-72 w-full border-0" />
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {/* Exposed Deliverable File Cards for Markdown / Patch / Text / Binary */}
      {fileItems.length > 0 && (
        <div className={cn("grid grid-cols-1 gap-1.5", !compact && "sm:grid-cols-2")}>
          {fileItems.map((item) => {
            const canPreview =
              item.kind === "markdown" || item.kind === "patch" || item.kind === "text";
            return (
              <div
                key={`${taskId}-file-${item.index}`}
                className="flex items-center justify-between gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-xs transition hover:border-[var(--border-strong)]"
              >
                <button
                  type="button"
                  disabled={!canPreview}
                  onClick={(event) => openPreview(item, event.currentTarget)}
                  aria-label={canPreview ? `预览 ${item.name}` : undefined}
                  data-artifact-preview={canPreview || undefined}
                  title={item.relPath}
                  className="flex min-w-0 flex-1 items-center gap-2 text-left cursor-pointer disabled:cursor-default"
                >
                  {item.kind === "patch" ? (
                    <FileCode2 className="h-4 w-4 shrink-0 text-[var(--accent-neural)]" />
                  ) : (
                    <FileText className="h-4 w-4 shrink-0 text-[var(--fg-secondary)]" />
                  )}
                  <div className="min-w-0 flex-1">
                    <div className="truncate font-medium text-[var(--fg-primary)]">
                      {item.name}
                    </div>
                    <div className="truncate font-mono text-[10px] text-[var(--fg-muted)]">
                      {kindLabel(item.kind)} · {item.relPath}
                    </div>
                  </div>
                </button>

                <div className="flex shrink-0 items-center gap-1">
                  {canPreview && (
                    <button
                      type="button"
                      onClick={(event) => openPreview(item, event.currentTarget)}
                      aria-label={`查看 ${item.name}`}
                      className={cn(
                        "items-center gap-1 rounded-md border border-[var(--border-subtle)] px-2 py-1 text-[11px] text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] cursor-pointer",
                        compact ? "hidden @[244px]:inline-flex" : "inline-flex"
                      )}
                      title="在线查看内容"
                    >
                      <Eye className="h-3 w-3" />
                      <span>查看</span>
                    </button>
                  )}
                  <a
                    href={desktop ? "#" : item.downloadUrl}
                    onClick={desktop ? (event) => { event.preventDefault(); void downloadArtifact(item); } : undefined}
                    download={desktop ? undefined : item.name}
                    className="inline-flex items-center rounded-md border border-[var(--border-subtle)] p-1 text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)]"
                    title="下载原文件"
                    aria-label={`下载原文件 ${item.name}`}
                  >
                    <Download className="h-3.5 w-3.5" />
                  </a>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Lightbox / Fullscreen Preview Dialog */}
      <Dialog.Root
        open={previewItem !== null}
        onOpenChange={(open) => {
          if (!open) {
            setPreviewItem(null);
            setLoadedText(null);
            setMdMode("rendered");
            setMdFullscreen(false);
          }
        }}
      >
        <Dialog.Portal>
          <Dialog.Overlay className="fixed inset-0 z-50 bg-black/60 backdrop-blur-[2px]" />
          <Dialog.Content
            aria-describedby={undefined}
            onCloseAutoFocus={(event) => {
              event.preventDefault();
              const trigger = previewTrigger.current;
              previewTrigger.current = null;
              if (trigger?.isConnected && !trigger.closest('[hidden], [aria-hidden="true"]')) {
                trigger.focus({ preventScroll: true });
              } else {
                const gallery = galleryRef.current;
                const previewButton = gallery?.querySelector<HTMLElement>("[data-artifact-preview]");
                const tabId = gallery?.closest('[role="tabpanel"]')?.getAttribute("aria-labelledby");
                const target = previewButton ?? (tabId ? document.getElementById(tabId) : null);
                target?.focus({ preventScroll: true });
              }
            }}
            className={cn(
              "fixed left-1/2 top-1/2 z-50 flex -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-2xl border border-[var(--border-strong)] bg-[var(--bg-surface)] shadow-2xl focus:outline-none",
              isMarkdownPreview && mdFullscreen
                ? "h-[94vh] w-[96vw] max-w-none"
                : isMarkdownPreview
                ? "h-[86vh] w-[92vw] max-w-5xl"
                : "max-h-[88vh] w-[92vw] max-w-4xl"
            )}
          >
            <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-2.5">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <Dialog.Title className="truncate text-xs font-semibold text-[var(--fg-primary)]">
                    {previewItem?.name}
                  </Dialog.Title>
                  {readingStats && (
                    <span className="hidden shrink-0 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--fg-muted)] sm:inline-flex">
                      {readingStats.chars} 字 · 约 {readingStats.minutes} 分钟
                    </span>
                  )}
                </div>
                {previewItem?.relPath && previewItem.relPath !== previewItem.name && (
                  <div className="truncate font-mono text-[10px] text-[var(--fg-muted)]">
                    {previewItem.relPath}
                  </div>
                )}
              </div>

              <div className="flex shrink-0 items-center gap-1.5">
                {isMarkdownPreview && loadedText !== null && (
                  <>
                    {markdownHeadings.length >= 2 && mdMode === "rendered" && (
                      <button
                        type="button"
                        onClick={() => setShowToc((prev) => !prev)}
                        aria-pressed={showToc}
                        className={cn(
                          "hidden items-center gap-1 rounded-md border px-2 py-1 text-xs transition-colors cursor-pointer md:inline-flex",
                          showToc
                            ? "border-[var(--accent-neural)]/40 bg-[var(--accent-neural-soft)] text-[var(--fg-primary)]"
                            : "border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                        )}
                        title={showToc ? "收起目录" : "展开目录"}
                      >
                        <ListTree className="h-3.5 w-3.5" />
                        <span>目录</span>
                      </button>
                    )}
                    <div className="inline-flex rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-0.5">
                      <button
                        type="button"
                        onClick={() => setMdMode("rendered")}
                        className={cn(
                          "inline-flex items-center gap-1 rounded px-2 py-0.5 text-xs transition cursor-pointer",
                          mdMode === "rendered"
                            ? "bg-[var(--bg-surface)] font-medium text-[var(--fg-primary)] shadow-2xs"
                            : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                        )}
                      >
                        <Eye className="h-3 w-3" />
                        <span>阅读</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => setMdMode("source")}
                        className={cn(
                          "inline-flex items-center gap-1 rounded px-2 py-0.5 text-xs transition cursor-pointer",
                          mdMode === "source"
                            ? "bg-[var(--bg-surface)] font-medium text-[var(--fg-primary)] shadow-2xs"
                            : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                        )}
                      >
                        <Code2 className="h-3 w-3" />
                        <span>源码</span>
                      </button>
                    </div>
                    {mdMode === "rendered" && (
                      <button
                        type="button"
                        onClick={toggleMdFont}
                        aria-pressed={mdFont === "serif"}
                        title={mdFont === "serif" ? "切换为无衬线字体" : "切换为衬线阅读字体"}
                        className={cn(
                          "inline-flex items-center gap-1 rounded-md border px-2 py-1 text-xs transition-colors cursor-pointer",
                          mdFont === "serif"
                            ? "border-[var(--accent-neural)]/40 bg-[var(--accent-neural-soft)] text-[var(--fg-primary)]"
                            : "border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                        )}
                      >
                        <Type className="h-3.5 w-3.5" />
                        <span>{mdFont === "serif" ? "衬线" : "无衬线"}</span>
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => setMdFullscreen((prev) => !prev)}
                      title={mdFullscreen ? "退出宽屏阅读" : "宽屏阅读"}
                      aria-label={mdFullscreen ? "退出宽屏阅读" : "宽屏阅读"}
                      className="inline-flex items-center rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-1.5 text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] cursor-pointer"
                    >
                      {mdFullscreen ? (
                        <Minimize2 className="h-3.5 w-3.5" />
                      ) : (
                        <Maximize2 className="h-3.5 w-3.5" />
                      )}
                    </button>
                  </>
                )}
                {loadedText && (
                  <button
                    type="button"
                    onClick={() => void handleCopyText()}
                    className="inline-flex items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1 text-xs text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] cursor-pointer"
                  >
                    {copied ? (
                      <>
                        <Check className="h-3.5 w-3.5 text-[var(--status-ok)]" />
                        <span>已复制</span>
                      </>
                    ) : (
                      <>
                        <Copy className="h-3.5 w-3.5" />
                        <span>复制</span>
                      </>
                    )}
                  </button>
                )}
                {previewItem && (
                  <>
                    {!desktop && <a
                      href={previewItem.inlineUrl}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1 text-xs text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                    >
                      <ExternalLink className="h-3.5 w-3.5" />
                      <span>新窗口</span>
                    </a>}
                    <a
                      href={desktop ? "#" : previewItem.downloadUrl}
                      onClick={desktop ? (event) => { event.preventDefault(); void downloadArtifact(previewItem); } : undefined}
                      download={desktop ? undefined : previewItem.name}
                      className="inline-flex items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1 text-xs text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                    >
                      <Download className="h-3.5 w-3.5" />
                      <span>下载</span>
                    </a>
                  </>
                )}
                <Dialog.Close asChild>
                  <button
                    type="button"
                    aria-label="关闭预览"
                    className="rounded-md p-1 text-[var(--fg-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] cursor-pointer"
                  >
                    <X className="h-4 w-4" />
                  </button>
                </Dialog.Close>
              </div>
            </div>

            {previewItem?.kind === "image" || previewItem?.kind === "html" ? (
              <div className="flex-1 overflow-auto p-4">
                {downloadError && <p role="alert" className="mb-2 text-xs text-[var(--status-danger)]">{downloadError}</p>}
                {previewItem.kind === "image" ? (
                  <div className="flex min-h-[300px] items-center justify-center">
                    <RichArtifact item={previewItem} className="max-h-[75vh] w-auto rounded object-contain" />
                  </div>
                ) : (
                  <div className="h-[72vh] w-full overflow-hidden rounded-lg border border-[var(--border-subtle)] bg-white">
                    <RichArtifact item={previewItem} className="h-full w-full border-0" />
                  </div>
                )}
              </div>
            ) : previewItem ? (
              <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
                {downloadError && <p role="alert" className="px-4 pt-3 text-xs text-[var(--status-danger)]">{downloadError}</p>}
                <TextPreviewModalContent
                  item={previewItem}
                  onLoadedText={setLoadedText}
                  markdownMode={mdMode}
                  markdownFont={mdFont}
                  markdownHeadings={markdownHeadings}
                  showToc={showToc}
                />
              </div>
            ) : null}
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
