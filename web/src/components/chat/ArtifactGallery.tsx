import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { Streamdown } from "streamdown";
import { cjk } from "@streamdown/cjk";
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
  Loader2,
  Maximize2,
  X,
} from "lucide-react";
import { cn } from "@/lib/utils";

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

function TextPreviewModalContent({
  item,
  onLoadedText,
}: {
  item: ArtifactItem;
  onLoadedText?: (text: string | null) => void;
}) {
  const [content, setContent] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    setContent(null);
    setError(null);
    onLoadedText?.(null);
    fetch(item.inlineUrl)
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
      <div className="py-8 text-center text-xs text-[var(--status-danger)]">
        {error}
      </div>
    );
  }

  if (content === null) {
    return (
      <div className="flex items-center justify-center gap-2 py-12 text-xs text-[var(--fg-muted)]">
        <Loader2 className="h-4 w-4 animate-spin text-[var(--accent-neural)]" />
        <span>正在读取文件内容...</span>
      </div>
    );
  }

  if (item.kind === "markdown") {
    return (
      <div className="prose-container text-sm leading-relaxed text-[var(--fg-primary)]">
        <Streamdown mode="static" plugins={{ cjk }} controls={{ code: true, table: true }}>
          {content}
        </Streamdown>
      </div>
    );
  }

  if (item.kind === "patch") {
    return (
      <pre className="overflow-x-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3.5 font-mono text-xs leading-relaxed">
        {content.split("\n").map((line, i) => {
          const cls = line.startsWith("+++") || line.startsWith("---")
            ? "font-semibold text-[var(--fg-secondary)]"
            : line.startsWith("@@")
            ? "text-[var(--accent-neural)]"
            : line.startsWith("+")
            ? "bg-emerald-500/10 text-emerald-600 dark:text-emerald-400"
            : line.startsWith("-")
            ? "bg-rose-500/10 text-rose-600 dark:text-rose-400"
            : "text-[var(--fg-primary)]";
          return (
            <div key={i} className={cls}>
              {line || " "}
            </div>
          );
        })}
      </pre>
    );
  }

  return (
    <pre className="overflow-x-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3.5 font-mono text-xs leading-relaxed text-[var(--fg-primary)] whitespace-pre-wrap break-words">
      {content}
    </pre>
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
  const [loadedText, setLoadedText] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const previewTrigger = useRef<HTMLElement | null>(null);
  const galleryRef = useRef<HTMLDivElement>(null);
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
                  <a
                    href={item.inlineUrl}
                    target="_blank"
                    rel="noreferrer"
                    className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)]"
                    title="在新标签页打开"
                    aria-label={`在新标签页打开 ${item.name}`}
                  >
                    <ExternalLink className="h-3 w-3" />
                  </a>
                  <a
                    href={item.downloadUrl}
                    download={item.name}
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
                  <img
                    src={item.inlineUrl}
                    alt={item.name}
                    loading="lazy"
                    className="max-h-64 min-w-0 w-auto rounded object-contain"
                  />
                </button>
              ) : (
                <div className="bg-white">
                  <iframe
                    src={item.inlineUrl}
                    title={item.name}
                    sandbox="allow-scripts"
                    className="h-72 w-full border-0"
                  />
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
                    href={item.downloadUrl}
                    download={item.name}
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
            className="fixed left-1/2 top-1/2 z-50 flex max-h-[88vh] w-[92vw] max-w-4xl -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-2xl border border-[var(--border-strong)] bg-[var(--bg-surface)] shadow-2xl focus:outline-none"
          >
            <div className="flex items-center justify-between gap-3 border-b border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-2.5">
              <div className="min-w-0">
                <Dialog.Title className="truncate text-xs font-semibold text-[var(--fg-primary)]">
                  {previewItem?.name}
                </Dialog.Title>
                {previewItem?.relPath && previewItem.relPath !== previewItem.name && (
                  <div className="truncate font-mono text-[10px] text-[var(--fg-muted)]">
                    {previewItem.relPath}
                  </div>
                )}
              </div>

              <div className="flex shrink-0 items-center gap-1.5">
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
                    <a
                      href={previewItem.inlineUrl}
                      target="_blank"
                      rel="noreferrer"
                      className="inline-flex items-center gap-1 rounded-md border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2 py-1 text-xs text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                    >
                      <ExternalLink className="h-3.5 w-3.5" />
                      <span>新窗口</span>
                    </a>
                    <a
                      href={previewItem.downloadUrl}
                      download={previewItem.name}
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

            <div className="flex-1 overflow-auto p-4">
              {previewItem?.kind === "image" ? (
                <div className="flex min-h-[300px] items-center justify-center">
                  <img
                    src={previewItem.inlineUrl}
                    alt={previewItem.name}
                    className="max-h-[75vh] w-auto rounded object-contain"
                  />
                </div>
              ) : previewItem?.kind === "html" ? (
                <div className="h-[72vh] w-full overflow-hidden rounded-lg border border-[var(--border-subtle)] bg-white">
                  <iframe
                    src={previewItem.inlineUrl}
                    title={previewItem.name}
                    sandbox="allow-scripts"
                    className="h-full w-full border-0"
                  />
                </div>
              ) : previewItem ? (
                <TextPreviewModalContent
                  item={previewItem}
                  onLoadedText={setLoadedText}
                />
              ) : null}
            </div>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}
