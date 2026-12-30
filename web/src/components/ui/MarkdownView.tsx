import { DiagramPreview } from "./DiagramPreview";
import { useMemo, useState, type ReactNode } from "react";
import { Streamdown, type Components } from "streamdown";
import { cjk } from "@streamdown/cjk";
import {
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  ExternalLink,
  WrapText,
} from "lucide-react";
import { cn } from "@/lib/utils";
import {
  formatLanguageLabel,
  TOKEN_CLASSES,
  tokenizeCode,
  type CodeToken,
} from "@/lib/syntaxHighlight";

export type MarkdownVariant = "chat" | "document" | "compact";

export interface MarkdownHeading {
  id: string;
  level: 1 | 2 | 3;
  text: string;
}

const PLUGINS = { cjk };
const CONTROLS = { code: false, table: false } as const;
const COLLAPSE_LINE_THRESHOLD = 36;

export function extractNodeText(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(extractNodeText).join("");
  if (node && typeof node === "object" && "props" in node) {
    const props = (node as { props?: { children?: ReactNode } }).props;
    return extractNodeText(props?.children);
  }
  return "";
}

function stripInlineMarkdown(raw: string): string {
  return raw
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/(\*\*|__|\*|_|~~)/g, "")
    .trim();
}

export function buildHeadingId(level: number, rawText: string): string {
  const clean = stripInlineMarkdown(rawText)
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s_-]+/gu, "")
    .trim()
    .replace(/\s+/g, "-");
  return `md-h${level}-${clean || "section"}`;
}

export function extractMarkdownHeadings(markdown: string): MarkdownHeading[] {
  if (!markdown) return [];
  const lines = markdown.split(/\r?\n/);
  const headings: MarkdownHeading[] = [];
  const seenIds = new Map<string, number>();
  let fenceChar: string | null = null;
  let fenceLen = 0;

  for (const line of lines) {
    const trimmed = line.trimStart();
    const fenceMatch = trimmed.match(/^(`{3,}|~{3,})/);
    if (fenceMatch) {
      const marker = fenceMatch[1];
      if (!fenceChar) {
        fenceChar = marker[0];
        fenceLen = marker.length;
      } else if (marker[0] === fenceChar && marker.length >= fenceLen) {
        fenceChar = null;
        fenceLen = 0;
      }
      continue;
    }
    if (fenceChar) continue;

    const match = line.match(/^\s{0,3}(#{1,3})\s+(.+?)\s*#*\s*$/);
    if (!match) continue;
    const level = match[1].length as 1 | 2 | 3;
    const text = stripInlineMarkdown(match[2]);
    if (!text) continue;
    const baseId = buildHeadingId(level, text);
    const count = seenIds.get(baseId) ?? 0;
    seenIds.set(baseId, count + 1);
    const id = count === 0 ? baseId : `${baseId}-${count + 1}`;
    headings.push({ id, level, text });
  }
  return headings;
}

export function estimateReadingStats(markdown: string): {
  chars: number;
  minutes: number;
} {
  const plain = markdown
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/`[^`]*`/g, " ")
    .replace(/[#>*_\-\[\]()!|]/g, " ");
  const cjkCount = (plain.match(/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/gu) ?? []).length;
  const wordCount = (plain.replace(/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}]/gu, " ").match(/[A-Za-z0-9_]+/g) ?? []).length;
  const units = cjkCount + wordCount;
  const chars = markdown.replace(/\s+/g, "").length;
  return {
    chars,
    minutes: Math.max(1, Math.ceil(units / 350)),
  };
}

function splitTokensByLine(tokens: CodeToken[]): CodeToken[][] {
  const lines: CodeToken[][] = [[]];
  for (const token of tokens) {
    const parts = token.text.split("\n");
    for (let i = 0; i < parts.length; i++) {
      if (i > 0) lines.push([]);
      if (parts[i]) {
        lines[lines.length - 1].push({ kind: token.kind, text: parts[i] });
      }
    }
  }
  return lines;
}

function CodeBlock({
  lang,
  children,
  collapsible,
}: {
  lang: string;
  children: ReactNode;
  collapsible: boolean;
}) {
  const [copied, setCopied] = useState(false);
  const [wrapped, setWrapped] = useState(false);
  const [expanded, setExpanded] = useState(false);

  const rawCode = useMemo(
    () => extractNodeText(children).replace(/\n$/, ""),
    [children]
  );
  const lineTokens = useMemo(
    () => splitTokensByLine(tokenizeCode(rawCode, lang)),
    [rawCode, lang]
  );
  const lineCount = lineTokens.length;
  const showLineNumbers = lineCount >= 4;
  const canCollapse = collapsible && lineCount > COLLAPSE_LINE_THRESHOLD;
  const isCollapsed = canCollapse && !expanded;
  const displayLang = formatLanguageLabel(lang);

  const handleCopy = async () => {
    if (!rawCode) return;
    try {
      await navigator.clipboard.writeText(rawCode);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch {
      // Ignore clipboard error
    }
  };

  return (
    <div className="not-prose my-3.5 overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] font-sans">
      <div className="flex items-center justify-between gap-2 border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)]/45 px-3.5 py-2 text-[11px] text-[var(--fg-muted)]">
        <div className="flex min-w-0 items-center gap-2">
          <span className="truncate font-mono font-medium tracking-[0.02em] text-[var(--fg-secondary)]">
            {displayLang}
          </span>
          {lineCount > 1 && (
            <span className="shrink-0 font-mono text-[10px] tabular-nums text-[var(--fg-muted)]/85">
              {lineCount} 行
            </span>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <button
            type="button"
            onClick={() => setWrapped((prev) => !prev)}
            aria-pressed={wrapped}
            title={wrapped ? "取消自动换行" : "自动换行"}
            className={cn(
              "inline-flex items-center gap-1 rounded px-1.5 py-0.5 transition-colors cursor-pointer",
              wrapped
                ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-2xs"
                : "text-[var(--fg-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)]"
            )}
          >
            <WrapText className="h-3 w-3" />
            <span className="hidden sm:inline">{wrapped ? "已换行" : "换行"}</span>
          </button>
          <button
            type="button"
            onClick={() => void handleCopy()}
            className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[var(--fg-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] cursor-pointer"
          >
            {copied ? (
              <>
                <Check className="h-3 w-3 text-[var(--status-ok)]" />
                <span className="text-[var(--status-ok)]">已复制</span>
              </>
            ) : (
              <>
                <Copy className="h-3 w-3" />
                <span>复制</span>
              </>
            )}
          </button>
        </div>
      </div>

      <div className="relative">
        <div
          className={cn(
            "overflow-x-auto py-3 font-mono text-[12.5px] leading-[1.7] text-[var(--fg-primary)]",
            isCollapsed ? "max-h-[400px] overflow-y-hidden" : ""
          )}
        >
          <div className={cn("min-w-full", wrapped ? "w-full" : "w-max")}>
            {lineTokens.map((tokens, lineIdx) => (
              <div
                key={lineIdx}
                className={cn(
                  "flex px-3.5 hover:bg-[var(--bg-hover)]/45",
                  wrapped ? "items-start" : ""
                )}
              >
                {showLineNumbers && (
                  <span
                    aria-hidden="true"
                    className="mr-4 w-7 shrink-0 select-none text-right text-[11px] leading-[1.7] text-[var(--fg-muted)]/50"
                  >
                    {lineIdx + 1}
                  </span>
                )}
                <code
                  className={cn(
                    "min-w-0 flex-1 select-text",
                    wrapped
                      ? "whitespace-pre-wrap break-words"
                      : "whitespace-pre"
                  )}
                >
                  {tokens.length === 0
                    ? "\u200b"
                    : tokens.map((token, idx) =>
                        token.kind === "plain" ? (
                          token.text
                        ) : (
                          <span key={idx} className={TOKEN_CLASSES[token.kind]}>
                            {token.text}
                          </span>
                        )
                      )}
                </code>
              </div>
            ))}
          </div>
        </div>

        {isCollapsed && (
          <div className="pointer-events-none absolute inset-x-0 bottom-0 h-14 bg-gradient-to-t from-[var(--bg-sidebar)] via-[var(--bg-sidebar)]/85 to-transparent" />
        )}
      </div>

      {canCollapse && (
        <button
          type="button"
          onClick={() => setExpanded((prev) => !prev)}
          className="flex w-full items-center justify-center gap-1 border-t border-[var(--border-subtle)] bg-[var(--bg-elevated)]/45 py-1.5 text-[11px] font-medium text-[var(--fg-secondary)] transition-colors hover:bg-[var(--bg-hover)] hover:text-[var(--fg-primary)] cursor-pointer"
        >
          {expanded ? (
            <>
              <ChevronUp className="h-3.5 w-3.5" />
              <span>收起代码</span>
            </>
          ) : (
            <>
              <ChevronDown className="h-3.5 w-3.5" />
              <span>展开全部 {lineCount} 行</span>
            </>
          )}
        </button>
      )}
    </div>
  );
}

export function MarkdownView({
  text,
  variant = "chat",
  fontStyle,
  streaming = false,
  allowImages = true,
  enableHeadingIds = false,
  className,
}: {
  text: string;
  variant?: MarkdownVariant;
  fontStyle?: "sans" | "serif";
  streaming?: boolean;
  allowImages?: boolean;
  enableHeadingIds?: boolean;
  className?: string;
}) {
  const isCompact = variant === "compact";
  const isDocument = variant === "document";
  const resolvedFontStyle = fontStyle ?? (isDocument ? "serif" : "sans");

  const components = useMemo<Components>(() => {
    const collapsibleCode = variant !== "document";
    return {
      h1: ({ children }) => (
        <h1
          id={enableHeadingIds ? buildHeadingId(1, extractNodeText(children)) : undefined}
          className={cn(
            "scroll-mt-6 border-b border-[var(--border-subtle)] text-[var(--fg-primary)] first:mt-0",
            isCompact
              ? "mt-4 mb-2 pb-1 text-[15.5px] font-semibold tracking-[-0.015em] leading-[1.35]"
              : isDocument
              ? "font-serif mt-8 mb-4 pb-2 text-[26px] font-medium tracking-[-0.02em] leading-[1.28]"
              : "mt-5 mb-2.5 border-b-0 text-[18.5px] font-semibold tracking-[-0.02em] leading-[1.35]"
          )}
        >
          {children}
        </h1>
      ),
      h2: ({ children }) => (
        <h2
          id={enableHeadingIds ? buildHeadingId(2, extractNodeText(children)) : undefined}
          className={cn(
            "scroll-mt-6 border-b border-[var(--border-subtle)]/70 text-[var(--fg-primary)] first:mt-0",
            isCompact
              ? "mt-3.5 mb-1.5 pb-1 text-[14.5px] font-semibold tracking-[-0.012em] leading-[1.38]"
              : isDocument
              ? "font-serif mt-7 mb-3 pb-1.5 text-[21.5px] font-medium tracking-[-0.016em] leading-[1.32]"
              : "mt-4.5 mb-2 border-b-0 text-[16.5px] font-semibold tracking-[-0.015em] leading-[1.38]"
          )}
        >
          {children}
        </h2>
      ),
      h3: ({ children }) => (
        <h3
          id={enableHeadingIds ? buildHeadingId(3, extractNodeText(children)) : undefined}
          className={cn(
            "scroll-mt-6 text-[var(--fg-primary)] first:mt-0",
            isCompact
              ? "mt-3 mb-1.5 text-[13.5px] font-semibold tracking-[-0.01em] leading-[1.4]"
              : isDocument
              ? "font-serif mt-6 mb-2.5 text-[18px] font-medium tracking-[-0.012em] leading-[1.36]"
              : "mt-3.5 mb-1.5 text-[15px] font-semibold tracking-[-0.01em] leading-[1.42]"
          )}
        >
          {children}
        </h3>
      ),
      h4: ({ children }) => (
        <h4
          className={cn(
            "font-semibold text-[var(--fg-primary)] first:mt-0",
            isCompact ? "mt-2 mb-1 text-xs" : "mt-3 mb-1.5 text-sm"
          )}
        >
          {children}
        </h4>
      ),
      h5: ({ children }) => (
        <h5 className="mt-2.5 mb-1 text-xs font-semibold text-[var(--fg-secondary)] first:mt-0">
          {children}
        </h5>
      ),
      h6: ({ children }) => (
        <h6 className="mt-2 mb-1 text-xs font-medium text-[var(--fg-muted)] first:mt-0">
          {children}
        </h6>
      ),
      p: ({ children }) => (
        <p
          className={cn(
            "[overflow-wrap:anywhere] last:mb-0",
            isCompact
              ? "mb-2.5 leading-[1.7]"
              : isDocument
              ? "mb-4 leading-[1.85]"
              : "mb-3 leading-[1.72]"
          )}
        >
          {children}
        </p>
      ),
      strong: ({ children }) => (
        <strong className="font-semibold text-[var(--fg-primary)]">{children}</strong>
      ),
      em: ({ children }) => <em className="italic">{children}</em>,
      ul: ({ children, className: ulClass }) => {
        const isTaskList = ulClass?.includes("contains-task-list");
        return (
          <ul
            className={cn(
              isTaskList
                ? "contains-task-list list-none pl-0.5 space-y-1.5"
                : "list-disc pl-5.5 space-y-1.5",
              isCompact ? "mb-2.5" : "mb-3.5",
              ulClass
            )}
          >
            {children}
          </ul>
        );
      },
      ol: ({ children, className: olClass }) => (
        <ol
          className={cn(
            "list-decimal pl-5.5 space-y-1.5",
            isCompact ? "mb-2.5" : "mb-3.5",
            olClass
          )}
        >
          {children}
        </ol>
      ),
      li: ({ children, className: liClass }) => {
        const isTask = liClass?.includes("task-list-item");
        return (
          <li
            className={cn(
              "[overflow-wrap:anywhere] marker:text-[var(--fg-muted)]/80 [&>p]:mb-1.5 [&>p:last-child]:mb-0 [&>ul]:mt-1.5 [&>ul]:mb-0 [&>ol]:mt-1.5 [&>ol]:mb-0",
              isTask ? "flex items-start gap-2 list-none" : "",
              isCompact ? "leading-[1.7]" : isDocument ? "leading-[1.85]" : "leading-[1.72]",
              liClass
            )}
          >
            {children}
          </li>
        );
      },
      input: ({ type, checked, ...props }) => {
        if (type === "checkbox") {
          return (
            <input
              type="checkbox"
              checked={Boolean(checked)}
              readOnly
              className="mt-1 h-3.5 w-3.5 shrink-0 rounded border-[var(--border-strong)] accent-[var(--accent-neural)]"
              {...props}
            />
          );
        }
        return <input type={type} checked={checked} {...props} />;
      },
      blockquote: ({ children }) => (
        <blockquote
          className={cn(
            "my-3.5 rounded-r-xl border-l-2 border-[var(--border-strong)] bg-[var(--bg-sidebar)]/65 px-4 py-2.5 text-[0.95em] text-[var(--fg-secondary)] [&>p]:mb-1.5 [&>p:last-child]:mb-0",
            isCompact ? "my-2.5 py-2 text-[12.5px]" : ""
          )}
        >
          {children}
        </blockquote>
      ),
      hr: () => (
        <hr className="my-5 border-0 border-t border-[var(--border-subtle)]" />
      ),
      a: ({ href, children }) => {
        const isExternal = Boolean(href && ["http://", "https://"].some((prefix) => href.toLowerCase().startsWith(prefix)));
        return (
          <a
            href={href}
            target={isExternal ? "_blank" : undefined}
            rel={isExternal ? "noopener noreferrer" : undefined}
            className="inline-flex items-baseline gap-0.5 font-medium text-[var(--accent-neural)] underline decoration-[var(--accent-neural)]/35 decoration-[1px] underline-offset-[3px] transition-colors hover:decoration-[var(--accent-neural)] [overflow-wrap:anywhere]"
          >
            <span>{children}</span>
            {isExternal && (
              <ExternalLink className="ml-0.5 inline h-3 w-3 shrink-0 self-center opacity-70" />
            )}
          </a>
        );
      },
      pre: ({ children }) => <>{children}</>,
      code: ({ className: codeClass, children, ...props }) => {
        const match = codeClass?.match(/language-([\w+-]+)/);
        const isBlock = "data-block" in props;
        const raw = extractNodeText(children);
        if (isDocument && match?.[1]?.toLowerCase() === "mermaid") {
          return <DiagramPreview source={raw} />;
        }
        if (isBlock || match || raw.includes("\n")) {
          return (
            <CodeBlock lang={match?.[1] ?? ""} collapsible={collapsibleCode}>
              {children}
            </CodeBlock>
          );
        }
        return (
          <code className="rounded-[6px] border border-[var(--code-inline-border)] bg-[var(--code-inline-bg)] px-[0.38em] py-[0.1em] font-mono text-[0.86em] font-[450] text-[var(--fg-primary)] break-words">
            {children}
          </code>
        );
      },
      table: ({ children }) => (
        <div className="my-3.5 overflow-x-auto rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
          <table className="w-full border-collapse text-left text-[13px] leading-[1.55] tabular-nums">
            {children}
          </table>
        </div>
      ),
      thead: ({ children }) => (
        <thead className="bg-[var(--bg-sidebar)] text-[var(--fg-secondary)]">
          {children}
        </thead>
      ),
      tbody: ({ children }) => (
        <tbody className="divide-y divide-[var(--border-subtle)]/70">
          {children}
        </tbody>
      ),
      tr: ({ children }) => (
        <tr className="transition-colors even:bg-[var(--bg-sidebar)]/35 hover:bg-[var(--bg-hover)]/50">
          {children}
        </tr>
      ),
      th: ({ children }) => (
        <th className="border-b border-[var(--border-subtle)] px-3.5 py-2.5 text-[12px] font-semibold tracking-[0.01em] whitespace-nowrap text-[var(--fg-secondary)]">
          {children}
        </th>
      ),
      td: ({ children }) => (
        <td className="px-3.5 py-2.5 align-top text-[var(--fg-primary)] [overflow-wrap:anywhere]">
          {children}
        </td>
      ),
      img: ({ src, alt }) => {
        if (!allowImages) {
          return alt ? (
            <span className="rounded bg-[var(--bg-elevated)] px-1.5 py-0.5 text-xs text-[var(--fg-secondary)]">
              [图片: {alt}]
            </span>
          ) : null;
        }
        return (
          <img
            src={src}
            alt={alt ?? ""}
            loading="lazy"
            className="my-3 max-h-[420px] max-w-full rounded-xl border border-[var(--border-subtle)] object-contain"
          />
        );
      },
    };
  }, [allowImages, enableHeadingIds, isCompact, isDocument, variant]);

  return (
    <Streamdown
      className={cn(
        "md-prose min-w-0 text-[var(--fg-primary)] [overflow-wrap:anywhere] motion-reduce:[&_*]:animate-none",
        resolvedFontStyle === "serif" && "md-prose-serif",
        isCompact
          ? "text-[13.5px] leading-[1.7]"
          : isDocument
          ? "text-[15.5px] leading-[1.85]"
          : "text-[15px] leading-[1.72]",
        className
      )}
      mode={streaming ? "streaming" : "static"}
      isAnimating={streaming}
      animated={
        streaming
          ? {
              animation: "museReveal",
              duration: 240,
              easing: "cubic-bezier(0.22, 1, 0.36, 1)",
              stagger: 16,
              sep: "word",
            }
          : false
      }
      caret={streaming ? "circle" : undefined}
      plugins={PLUGINS}
      controls={CONTROLS}
      components={components}
    >
      {text}
    </Streamdown>
  );
}
