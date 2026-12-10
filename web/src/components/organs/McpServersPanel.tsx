import { useEffect, useState } from "react";
import { Loader2, Plug, Plus, RefreshCw, ShieldAlert, Trash2 } from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import type { MCPServerConfigItem, MCPServerStatusItem } from "@/types/neural";

export function McpServersPanel() {
  const [servers, setServers] = useState<MCPServerConfigItem[]>([]);
  const [statuses, setStatuses] = useState<MCPServerStatusItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [showForm, setShowForm] = useState(false);

  const [serverId, setServerId] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [transport, setTransport] = useState<"stdio" | "streamable_http">("stdio");
  const [command, setCommand] = useState("");
  const [argsText, setArgsText] = useState("");
  const [url, setUrl] = useState("");
  const [readOnlyTools, setReadOnlyTools] = useState("");

  async function loadServers() {
    setLoading(true);
    setError("");
    try {
      const res = await fetchJson<{ servers: MCPServerConfigItem[]; statuses: MCPServerStatusItem[] }>("/api/mcp/servers");
      setServers(res.servers);
      setStatuses(res.statuses);
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取 MCP 服务列表失败。");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadServers();
  }, []);

  async function handleSave(event: React.FormEvent) {
    event.preventDefault();
    setBusyId("__save__");
    setError("");
    try {
      const payload = {
        server_id: serverId.trim(),
        display_name: displayName.trim() || serverId.trim(),
        transport,
        enabled: true,
        command: transport === "stdio" ? command.trim() : "",
        args: transport === "stdio" ? argsText.split(/\s+/).map((x) => x.trim()).filter(Boolean) : [],
        url: transport === "streamable_http" ? url.trim() : "",
        read_only_tools: readOnlyTools.split(/[,\s]+/).map((x) => x.trim()).filter(Boolean),
      };
      await fetchJson("/api/mcp/servers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      setServerId("");
      setDisplayName("");
      setCommand("");
      setArgsText("");
      setUrl("");
      setReadOnlyTools("");
      setShowForm(false);
      await loadServers();
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存 MCP 服务失败。");
    } finally {
      setBusyId(null);
    }
  }

  async function handleRefresh(id: string) {
    setBusyId(id);
    setError("");
    try {
      const res = await fetchJson<{ status: MCPServerStatusItem }>(`/api/mcp/servers/${encodeURIComponent(id)}/refresh`, {
        method: "POST",
      });
      setStatuses((prev) => {
        const rest = prev.filter((item) => item.server_id !== id);
        return [...rest, res.status].sort((a, b) => a.server_id.localeCompare(b.server_id));
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "刷新 MCP 工具失败。");
    } finally {
      setBusyId(null);
    }
  }

  async function handleDelete(id: string) {
    setBusyId(id);
    setError("");
    try {
      await fetchJson(`/api/mcp/servers/${encodeURIComponent(id)}`, { method: "DELETE" });
      await loadServers();
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除 MCP 服务失败。");
    } finally {
      setBusyId(null);
    }
  }

  const statusById = new Map(statuses.map((st) => [st.server_id, st]));

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-3">
        <div className="space-y-0.5">
          <p className="text-sm font-medium text-[var(--fg-primary)]">外部 MCP 工具服务（按需渐进式发现）</p>
          <p className="text-xs text-[var(--fg-secondary)]">
            支持 stdio 与 Streamable HTTP。标记为只读的工具免审批执行，其余外部写/外联操作自动走脊髓人工审批。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button type="button" size="xs" variant="secondary" disabled={loading} onClick={() => void loadServers()}>
            <RefreshCw className="size-3.5" aria-hidden="true" />刷新列表
          </Button>
          <Button type="button" size="xs" variant="primary" onClick={() => setShowForm((v) => !v)}>
            <Plus className="size-3.5" aria-hidden="true" />{showForm ? "收起表单" : "添加服务"}
          </Button>
        </div>
      </div>

      {error && <p role="alert" className="rounded-lg bg-[var(--status-danger-soft)] px-3 py-2 text-sm text-[var(--status-danger)]">{error}</p>}

      {showForm && (
        <form onSubmit={(e) => void handleSave(e)}
          className="grid gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 sm:grid-cols-2">
          <label className="space-y-1 text-xs">
            <span className="font-medium text-[var(--fg-primary)]">服务 ID（小写字母/数字/下划线）</span>
            <input required value={serverId} onChange={(e) => setServerId(e.target.value)} placeholder="github_mcp"
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1.5 text-sm" />
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-medium text-[var(--fg-primary)]">显示名称</span>
            <input value={displayName} onChange={(e) => setDisplayName(e.target.value)} placeholder="GitHub 工具"
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1.5 text-sm" />
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-medium text-[var(--fg-primary)]">传输方式</span>
            <select value={transport} onChange={(e) => setTransport(e.target.value as "stdio" | "streamable_http")}
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1.5 text-sm">
              <option value="stdio">stdio（本地子进程）</option>
              <option value="streamable_http">streamable_http（远程 HTTP/HTTPS）</option>
            </select>
          </label>
          <label className="space-y-1 text-xs">
            <span className="font-medium text-[var(--fg-primary)]">额外只读工具白名单（逗号/空格分隔，可选）</span>
            <input value={readOnlyTools} onChange={(e) => setReadOnlyTools(e.target.value)} placeholder="list_issues, get_file"
              className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1.5 text-sm" />
          </label>
          {transport === "stdio" ? (
            <>
              <label className="space-y-1 text-xs">
                <span className="font-medium text-[var(--fg-primary)]">启动命令</span>
                <input required value={command} onChange={(e) => setCommand(e.target.value)} placeholder="npx"
                  className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1.5 text-sm" />
              </label>
              <label className="space-y-1 text-xs">
                <span className="font-medium text-[var(--fg-primary)]">命令参数（空格分隔）</span>
                <input value={argsText} onChange={(e) => setArgsText(e.target.value)} placeholder="-y @modelcontextprotocol/server-filesystem ."
                  className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1.5 text-sm" />
              </label>
            </>
          ) : (
            <label className="space-y-1 text-xs sm:col-span-2">
              <span className="font-medium text-[var(--fg-primary)]">Streamable HTTP URL</span>
              <input required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://example.com/mcp"
                className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1.5 text-sm" />
            </label>
          )}
          <div className="flex justify-end gap-2 sm:col-span-2">
            <Button type="button" size="xs" variant="ghost" onClick={() => setShowForm(false)}>取消</Button>
            <Button type="submit" size="xs" variant="primary" disabled={busyId === "__save__"}>保存配置</Button>
          </div>
        </form>
      )}

      {loading && (
        <p role="status" className="flex items-center gap-2 text-sm text-[var(--fg-secondary)]">
          <Loader2 className="size-4 motion-safe:animate-spin" aria-hidden="true" />正在读取 MCP 服务…
        </p>
      )}

      {!loading && servers.length === 0 && (
        <div className="rounded-xl border border-dashed border-[var(--border-subtle)] px-4 py-8 text-center text-sm text-[var(--fg-secondary)]">
          尚未配置外部 MCP 工具服务。点击右上角「添加服务」即可接入。
        </div>
      )}

      <div className="grid gap-3 md:grid-cols-2">
        {servers.map((server) => {
          const status = statusById.get(server.server_id);
          const busy = busyId === server.server_id;
          return (
            <article key={server.server_id}
              className="space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
              <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Plug className="size-4 text-[var(--fg-secondary)]" aria-hidden="true" />
                    <h3 className="text-sm font-semibold text-[var(--fg-primary)]">{server.display_name}</h3>
                    <Badge tone="neutral">{server.transport}</Badge>
                    {status?.connected ? (
                      <Badge>已连接 · {status.tool_count} 工具</Badge>
                    ) : (
                      <Badge tone="neutral">未刷新</Badge>
                    )}
                  </div>
                  <p className="font-mono text-[11px] text-[var(--fg-secondary)]">
                    {server.transport === "stdio" ? `${server.command} ${server.args.join(" ")}`.trim() : server.url}
                  </p>
                </div>
              </div>

              {status?.last_error && (
                <p className="flex items-center gap-1.5 text-xs text-[var(--status-danger)]">
                  <ShieldAlert className="size-3.5 shrink-0" aria-hidden="true" />
                  {status.last_error}
                </p>
              )}

              {status && status.tools.length > 0 && (
                <div className="flex flex-wrap gap-1.5">
                  {status.tools.slice(0, 12).map((tool) => (
                    <span key={tool.name}
                      className="rounded-md border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-2 py-0.5 text-[11px] text-[var(--fg-primary)]">
                      {tool.name} · {tool.read_only ? "只读" : "审批"}
                    </span>
                  ))}
                </div>
              )}

              <div className="flex flex-wrap items-center gap-2 border-t border-[var(--border-subtle)] pt-2.5">
                <Button type="button" size="xs" variant="secondary" disabled={busy}
                  onClick={() => void handleRefresh(server.server_id)}>
                  <RefreshCw className="size-3.5" aria-hidden="true" />刷新工具
                </Button>
                <Button type="button" size="xs" variant="ghost" className="text-[var(--status-danger)]"
                  disabled={busy} onClick={() => void handleDelete(server.server_id)}>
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
