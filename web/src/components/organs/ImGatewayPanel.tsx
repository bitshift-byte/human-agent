import { useEffect, useState, type FormEvent } from "react";
import { CheckCircle2, Loader2, MessageSquareShare, Plus, Send, Trash2 } from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import type { IMChannelItem } from "@/types/neural";

export function ImGatewayPanel() {
  const [channels, setChannels] = useState<IMChannelItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const [channelId, setChannelId] = useState("");
  const [kind, setKind] = useState<"feishu" | "telegram">("feishu");
  const [displayName, setDisplayName] = useState("");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [botToken, setBotToken] = useState("");
  const [verificationToken, setVerificationToken] = useState("");
  const [signingSecret, setSigningSecret] = useState("");
  const [defaultChatId, setDefaultChatId] = useState("");
  const [allowedSenders, setAllowedSenders] = useState("");

  async function reload() {
    setLoading(true);
    try {
      const res = await fetchJson<{ channels: IMChannelItem[] }>("/api/im/channels");
      setChannels(res.channels);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取 IM 渠道失败。");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void reload();
  }, []);

  async function handleSave(e: FormEvent) {
    e.preventDefault();
    setBusyId("__save__");
    setError("");
    setNotice("");
    try {
      await fetchJson("/api/im/channels", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          channel_id: channelId.trim(),
          kind,
          display_name: displayName.trim() || channelId.trim(),
          enabled: true,
          webhook_url: webhookUrl.trim(),
          bot_token: botToken.trim(),
          verification_token: verificationToken.trim(),
          signing_secret: signingSecret.trim(),
          default_chat_id: defaultChatId.trim(),
          allowed_sender_ids: allowedSenders.split(/[,\s]+/).map((s) => s.trim()).filter(Boolean),
        }),
      });
      setChannelId("");
      setDisplayName("");
      setWebhookUrl("");
      setBotToken("");
      setVerificationToken("");
      setSigningSecret("");
      setDefaultChatId("");
      setAllowedSenders("");
      setNotice("已保存 IM 网关渠道配置，凭据已脱敏保护。");
      await reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存 IM 渠道失败。");
    } finally {
      setBusyId(null);
    }
  }

  async function handleTest(ch: IMChannelItem) {
    setBusyId(ch.channel_id);
    setError("");
    setNotice("");
    try {
      const res = await fetchJson<{ ok: boolean }>(`/api/im/channels/${encodeURIComponent(ch.channel_id)}/test`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: "Human Agent 网关连通性测试。" }),
      });
      setNotice(res.ok ? `已向「${ch.display_name}」发送测试消息。` : `未能发送至「${ch.display_name}」，请检查 Webhook/Token 与目标会话。`);
    } catch (err) {
      setError(err instanceof Error ? err.message : "发送测试消息失败。");
    } finally {
      setBusyId(null);
    }
  }

  async function handleDelete(ch: IMChannelItem) {
    setBusyId(ch.channel_id);
    setError("");
    try {
      await fetchJson(`/api/im/channels/${encodeURIComponent(ch.channel_id)}`, { method: "DELETE" });
      await reload();
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除 IM 渠道失败。");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <section className="space-y-4">
      <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-4">
        <h2 className="text-sm font-semibold text-[var(--fg-primary)]">配置多端 IM 网关（飞书 / Telegram）</h2>
        <p className="mt-0.5 text-xs text-[var(--fg-secondary)]">
          支持将外部消息经校验与发送者白名单路由至总管大脑，并将回复与 SpinalGuard 审批提醒回推到对应聊天。
        </p>

        <form onSubmit={(e) => void handleSave(e)} className="mt-3 grid gap-2.5 sm:grid-cols-2">
          <input
            type="text"
            placeholder="渠道 ID（如 feishu_main）"
            value={channelId}
            onChange={(e) => setChannelId(e.target.value)}
            required
            className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 font-mono text-xs text-[var(--fg-primary)]"
          />
          <select
            value={kind}
            onChange={(e) => setKind(e.target.value === "telegram" ? "telegram" : "feishu")}
            className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs text-[var(--fg-primary)]"
          >
            <option value="feishu">飞书 / Feishu Webhook</option>
            <option value="telegram">Telegram Bot</option>
          </select>
          <input
            type="text"
            placeholder="显示名称"
            value={displayName}
            onChange={(e) => setDisplayName(e.target.value)}
            className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs text-[var(--fg-primary)]"
          />
          <input
            type="text"
            placeholder="入站校验 Token / Secret Token"
            value={verificationToken}
            onChange={(e) => setVerificationToken(e.target.value)}
            className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs text-[var(--fg-primary)]"
          />
          {kind === "feishu" ? (
            <>
              <input
                type="url"
                placeholder="飞书出站 Webhook URL"
                value={webhookUrl}
                onChange={(e) => setWebhookUrl(e.target.value)}
                className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 font-mono text-xs text-[var(--fg-primary)]"
              />
              <input
                type="text"
                placeholder="飞书签名密钥（可选）"
                value={signingSecret}
                onChange={(e) => setSigningSecret(e.target.value)}
                className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs text-[var(--fg-primary)]"
              />
            </>
          ) : (
            <>
              <input
                type="text"
                placeholder="Telegram Bot Token"
                value={botToken}
                onChange={(e) => setBotToken(e.target.value)}
                className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 font-mono text-xs text-[var(--fg-primary)]"
              />
              <input
                type="text"
                placeholder="默认接收 Chat ID"
                value={defaultChatId}
                onChange={(e) => setDefaultChatId(e.target.value)}
                className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 font-mono text-xs text-[var(--fg-primary)]"
              />
            </>
          )}
          <input
            type="text"
            placeholder="允许的发送者 ID 白名单（逗号或空格分隔，留空则仅依赖校验令牌）"
            value={allowedSenders}
            onChange={(e) => setAllowedSenders(e.target.value)}
            className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 text-xs text-[var(--fg-primary)] sm:col-span-2"
          />
          <div className="flex justify-end sm:col-span-2">
            <Button type="submit" size="sm" variant="primary" disabled={busyId === "__save__"}>
              <Plus className="size-3.5" aria-hidden="true" />保存 IM 渠道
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
          <Loader2 className="size-4 motion-safe:animate-spin" aria-hidden="true" />正在读取 IM 渠道…
        </p>
      )}

      <div className="grid gap-3 md:grid-cols-2">
        {channels.map((ch) => {
          const busy = busyId === ch.channel_id;
          return (
            <article key={ch.channel_id}
              className="flex flex-col justify-between gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4">
              <div className="space-y-1.5">
                <div className="flex flex-wrap items-center gap-1.5">
                  <MessageSquareShare className="size-4 text-[var(--fg-secondary)]" aria-hidden="true" />
                  <h3 className="text-sm font-semibold text-[var(--fg-primary)]">{ch.display_name}</h3>
                  <Badge tone="neutral">{ch.kind === "feishu" ? "飞书" : "Telegram"}</Badge>
                  <Badge tone={ch.enabled ? "ok" : "neutral"}>{ch.enabled ? "已启用" : "已停用"}</Badge>
                </div>
                <p className="font-mono text-[11px] text-[var(--fg-secondary)]">
                  Webhook 回调路径：`/api/im/webhook/{ch.channel_id}`
                </p>
                {ch.allowed_sender_ids.length > 0 && (
                  <p className="text-[11px] text-[var(--fg-secondary)]">
                    白名单发送者：{ch.allowed_sender_ids.join(", ")}
                  </p>
                )}
              </div>
              <div className="flex flex-wrap items-center gap-2 border-t border-[var(--border-subtle)] pt-2.5">
                <Button type="button" size="xs" variant="neural" disabled={busy} onClick={() => void handleTest(ch)}>
                  <Send className="size-3" aria-hidden="true" />发送测试
                </Button>
                <Button type="button" size="xs" variant="ghost" className="text-[var(--status-danger)]"
                  disabled={busy} onClick={() => void handleDelete(ch)}>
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
