import { useMemo, useState } from "react";
import { ChevronDown, ChevronRight, FileCode2, FileMinus2, FilePlus2 } from "lucide-react";
import { cn } from "@/lib/utils";

interface DiffLine {
  kind: "hunk" | "add" | "del" | "context" | "meta";
  oldLine: number | null;
  newLine: number | null;
  text: string;
}

interface DiffFile {
  path: string;
  status: "modified" | "added" | "deleted";
  added: number;
  deleted: number;
  lines: DiffLine[];
}

function parseUnifiedDiff(raw: string): DiffFile[] {
  const lines = raw.replace(/\r\n/g, "\n").split("\n");
  const files: DiffFile[] = [];
  let current: DiffFile | null = null;
  let oldNum = 0;
  let newNum = 0;

  const createFile = (path: string): DiffFile => {
    const file: DiffFile = { path, status: "modified", added: 0, deleted: 0, lines: [] };
    files.push(file);
    return file;
  };

  for (const line of lines) {
    if (line.startsWith("diff --git ")) {
      const match = line.match(/^diff --git a\/(.+?) b\/(.+)$/);
      current = createFile(match ? match[2] : line.slice(11).trim());
      continue;
    }
    if (line.startsWith("new file mode")) {
      if (current) current.status = "added";
      continue;
    }
    if (line.startsWith("deleted file mode")) {
      if (current) current.status = "deleted";
      continue;
    }
    if (line.startsWith("index ") || line.startsWith("similarity ") || line.startsWith("rename ")) {
      continue;
    }
    if (line.startsWith("--- ")) {
      if (!current) current = createFile(line.slice(4).replace(/^a\//, "").trim());
      if (line.trim() === "--- /dev/null") current.status = "added";
      continue;
    }
    if (line.startsWith("+++ ")) {
      const target = line.slice(4).replace(/^b\//, "").trim();
      if (!current) {
        current = createFile(target);
      } else if (target === "/dev/null") {
        current.status = "deleted";
      } else if (target) {
        current.path = target;
      }
      continue;
    }
    if (line.startsWith("@@")) {
      const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
      if (hunk) {
        oldNum = Number(hunk[1]);
        newNum = Number(hunk[2]);
      }
      if (!current) current = createFile("changes.patch");
      current.lines.push({ kind: "hunk", oldLine: null, newLine: null, text: line });
      continue;
    }
    if (!current) continue;
    if (line.startsWith("+")) {
      current.added += 1;
      current.lines.push({ kind: "add", oldLine: null, newLine: newNum++, text: line.slice(1) });
    } else if (line.startsWith("-")) {
      current.deleted += 1;
      current.lines.push({ kind: "del", oldLine: oldNum++, newLine: null, text: line.slice(1) });
    } else if (line.startsWith("\\ No newline")) {
      current.lines.push({ kind: "meta", oldLine: null, newLine: null, text: line });
    } else {
      const content = line.startsWith(" ") ? line.slice(1) : line;
      current.lines.push({
        kind: "context",
        oldLine: oldNum > 0 ? oldNum++ : null,
        newLine: newNum > 0 ? newNum++ : null,
        text: content,
      });
    }
  }

  return files.filter((file) => file.lines.length > 0);
}

export function DiffViewer({ content }: { content: string }) {
  const files = useMemo(() => parseUnifiedDiff(content), [content]);
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});

  if (files.length === 0) {
    return (
      <pre className="overflow-x-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3.5 font-mono text-xs leading-relaxed text-[var(--fg-primary)]">
        {content}
      </pre>
    );
  }

  const totalAdded = files.reduce((acc, f) => acc + f.added, 0);
  const totalDeleted = files.reduce((acc, f) => acc + f.deleted, 0);

  const toggle = (path: string) =>
    setCollapsed((prev) => ({ ...prev, [path]: !prev[path] }));

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-xs">
        <span className="font-medium text-[var(--fg-primary)]">
          共 {files.length} 个变更文件
        </span>
        <span className="flex items-center gap-2 font-mono text-[11px]">
          <span className="text-emerald-600 dark:text-emerald-400">+{totalAdded}</span>
          <span className="text-rose-600 dark:text-rose-400">-{totalDeleted}</span>
        </span>
      </div>

      {files.map((file) => {
        const isCollapsed = Boolean(collapsed[file.path]);
        const Icon =
          file.status === "added"
            ? FilePlus2
            : file.status === "deleted"
            ? FileMinus2
            : FileCode2;
        return (
          <div
            key={file.path}
            className="overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)]"
          >
            <button
              type="button"
              onClick={() => toggle(file.path)}
              className="flex w-full cursor-pointer items-center justify-between gap-2 border-b border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-left text-xs hover:bg-[var(--bg-hover)]"
            >
              <span className="flex min-w-0 items-center gap-1.5">
                {isCollapsed ? (
                  <ChevronRight className="h-3.5 w-3.5 shrink-0 text-[var(--fg-muted)]" />
                ) : (
                  <ChevronDown className="h-3.5 w-3.5 shrink-0 text-[var(--fg-muted)]" />
                )}
                <Icon className="h-3.5 w-3.5 shrink-0 text-[var(--accent-neural)]" />
                <code className="truncate font-mono text-[11px] font-medium text-[var(--fg-primary)]">
                  {file.path}
                </code>
              </span>
              <span className="flex shrink-0 items-center gap-2 font-mono text-[11px]">
                {file.added > 0 && (
                  <span className="text-emerald-600 dark:text-emerald-400">+{file.added}</span>
                )}
                {file.deleted > 0 && (
                  <span className="text-rose-600 dark:text-rose-400">-{file.deleted}</span>
                )}
              </span>
            </button>

            {!isCollapsed && (
              <div className="overflow-x-auto font-mono text-[11px] leading-5">
                <table className="w-full border-collapse">
                  <tbody>
                    {file.lines.map((line, idx) => (
                      <tr
                        key={idx}
                        className={cn(
                          line.kind === "add" && "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
                          line.kind === "del" && "bg-rose-500/10 text-rose-700 dark:text-rose-300",
                          line.kind === "hunk" && "bg-[var(--accent-neural-soft)]/50 text-[var(--accent-neural)]",
                          line.kind === "meta" && "text-[var(--fg-muted)]"
                        )}
                      >
                        <td className="w-10 select-none border-r border-[var(--border-subtle)] px-2 text-right text-[10px] text-[var(--fg-muted)]">
                          {line.oldLine ?? ""}
                        </td>
                        <td className="w-10 select-none border-r border-[var(--border-subtle)] px-2 text-right text-[10px] text-[var(--fg-muted)]">
                          {line.newLine ?? ""}
                        </td>
                        <td className="w-5 select-none px-1.5 text-center text-[var(--fg-muted)]">
                          {line.kind === "add" ? "+" : line.kind === "del" ? "-" : ""}
                        </td>
                        <td className="whitespace-pre pr-3">{line.text || " "}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}
