import { useEffect, useState, type FormEvent } from "react";
import {
  CheckCircle2,
  Loader2,
  MessageSquare,
  MessageSquareShare,
  Plus,
  RefreshCw,
  Send,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson } from "@/store/useNeuralStore";
import type { IMChannelItem } from "@/types/neural";
import { cn } from "@/lib/utils";

export function ImGatewayPanel() {
  const [channels, setChannels] = useState<IMChannelItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [showForm, setShowForm] = useState(false);

  const [channelId, setChannelId] = useState("");
  const [kind, setKind] = useState<"feishu" | "telegram">("feishu");
  const [displayName, setDisplayName] = useState("");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [botToken, setBotToken] = useState("");
  const [verificationToken, setVerificationToken] = useState("");
  const [signingSecret, setSigningSecret] = useState("");
  const [defaultChatId, setDefaultChatId] = useState("");
  const [botMentionId, setBotMentionId] = useState("");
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
          bot_mention_id: botMentionId.trim(),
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
      setBotMentionId("");
      setAllowedSenders("");
      setShowForm(false);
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

  const enabledCount = channels.filter((c) => c.enabled).length;
  const hasFeishu = channels.some((c) => c.kind === "feishu");
  const hasTelegram = channels.some((c) => c.kind === "telegram");

  const startPlatformSetup = (platform: "feishu" | "telegram") => {
    setKind(platform);
    setChannelId(platform === "feishu" ? "feishu_main" : "telegram_main");
    setDisplayName(platform === "feishu" ? "飞书通知通道" : "Telegram Bot");
    setShowForm(true);
  };

  return (
    <section className="space-y-4">
      {/* Header & Action */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-3">
        <div className="space-y-0.5">
          <p className="text-sm font-semibold text-[var(--fg-primary)]">多端 IM 网关（飞书 / Telegram）</p>
          <p className="text-xs text-[var(--fg-secondary)]">
            将外部消息经校验与发送者白名单路由至总管大脑，并将回复与 SpinalGuard 审批提醒回推到对应聊天。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            type="button"
            size="icon"
            variant="secondary"
            aria-label="刷新网关连接"
            disabled={loading}
            onClick={() => void reload()}
          >
            <RefreshCw className={cn("size-4", loading && "animate-spin")} aria-hidden="true" />
          </Button>
          <Button type="button" size="md" variant="primary" onClick={() => setShowForm((v) => !v)}>
            <Plus className="size-4" aria-hidden="true" />
            <span>{showForm ? "收起表单" : "添加网关通道"}</span>
          </Button>
        </div>
      </div>

      {/* Security & Routing Banner */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-2.5 text-xs">
        <div className="flex items-center gap-2 text-[var(--fg-primary)]">
          <ShieldCheck className="size-4 shrink-0 text-[var(--accent-primary)]" aria-hidden="true" />
          <span>
            所有外部 IM 消息均经由 Supervisor 大脑统一鉴权与上下文路由；开启上方「专注免打扰模式」后将暂停主动推送。
          </span>
        </div>
        <span className="font-mono text-xs tabular-nums text-[var(--fg-secondary)]">
          已启用 {enabledCount} 个通道
        </span>
      </div>

      {/* Collapsible Config Form */}
      {showForm && (
        <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
          <h2 className="text-sm font-semibold text-[var(--fg-primary)]">配置 IM 网关通道</h2>
          <form onSubmit={(e) => void handleSave(e)} className="mt-3.5 grid gap-3 sm:grid-cols-2">
            <input
              type="text"
              placeholder="渠道 ID（如 feishu_main）"
              value={channelId}
              onChange={(e) => setChannelId(e.target.value)}
              required
              className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 font-mono text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
            />
            <select
              value={kind}
              onChange={(e) => setKind(e.target.value === "telegram" ? "telegram" : "feishu")}
              className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
            >
              <option value="feishu">飞书 / Feishu Webhook</option>
              <option value="telegram">Telegram Bot</option>
            </select>
            <input
              type="text"
              placeholder="显示名称"
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
            />
            <input
              type="text"
              placeholder="入站校验 Token / Secret Token"
              value={verificationToken}
              onChange={(e) => setVerificationToken(e.target.value)}
              className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
            />
            {kind === "feishu" ? (
              <>
                <input
                  type="url"
                  placeholder="飞书出站 Webhook URL"
                  value={webhookUrl}
                  onChange={(e) => setWebhookUrl(e.target.value)}
                  className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 font-mono text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                />
                <input
                  type="text"
                  placeholder="飞书签名密钥（可选）"
                  value={signingSecret}
                  onChange={(e) => setSigningSecret(e.target.value)}
                  className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                />
              </>
            ) : (
              <>
                <input
                  type="text"
                  placeholder="Telegram Bot Token"
                  value={botToken}
                  onChange={(e) => setBotToken(e.target.value)}
                  className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 font-mono text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                />
                <input
                  type="text"
                  placeholder="默认接收 Chat ID"
                  value={defaultChatId}
                  onChange={(e) => setDefaultChatId(e.target.value)}
                  className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 font-mono text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                />
              </>
            )}
            <label className="flex flex-col gap-1.5 text-xs text-[var(--fg-secondary)] sm:col-span-2">
              群聊机器人标识
              <input type="text" maxLength={120} value={botMentionId} onChange={(e) => setBotMentionId(e.target.value)}
                placeholder={kind === "feishu" ? "飞书机器人 open_id" : "Telegram 机器人用户名"}
                className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-xs text-[var(--fg-primary)]" />
              填写后将群聊中未直呼机器人的消息分流到自主感知。
            </label>
            <input
              type="text"
              placeholder="允许的发送者 ID 白名单（逗号或空格分隔，留空则仅依赖校验令牌）"
              value={allowedSenders}
              onChange={(e) => setAllowedSenders(e.target.value)}
              className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none sm:col-span-2"
            />
            <div className="flex justify-end gap-2 border-t border-[var(--border-subtle)] pt-3 sm:col-span-2">
              <Button type="button" size="sm" variant="ghost" onClick={() => setShowForm(false)}>
                取消
              </Button>
              <Button type="submit" size="sm" variant="primary" disabled={busyId === "__save__"}>
                <Plus className="size-3.5" aria-hidden="true" />保存 IM 渠道
              </Button>
            </div>
          </form>
        </div>
      )}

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
      {loading && (
        <p role="status" className="flex items-center gap-2 text-sm text-[var(--fg-secondary)]">
          <Loader2 className="size-4 motion-safe:animate-spin text-[var(--accent-primary)]" aria-hidden="true" />
          <span>正在读取 IM 渠道…</span>
        </p>
      )}

      {/* 2-Column Channel Cards */}
      <div className="grid grid-cols-1 items-stretch gap-4 lg:grid-cols-2">
        {channels.map((ch) => {
          const busy = busyId === ch.channel_id;
          return (
            <article
              key={ch.channel_id}
              className="flex h-full flex-col justify-between gap-4 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]"
            >
              <div className="space-y-3.5">
                <header className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2.5">
                    <span className="flex size-10 items-center justify-center rounded-xl bg-[var(--status-ok-soft)] text-[var(--status-ok-ink)]">
                      {ch.kind === "feishu" ? (
                        <MessageSquare className="size-5" aria-hidden="true" />
                      ) : (
                        <Send className="size-5" aria-hidden="true" />
                      )}
                    </span>
                    <div>
                      <h3 className="text-[15px] font-semibold text-[var(--fg-primary)]">{ch.display_name}</h3>
                      <span className="font-mono text-xs text-[var(--fg-muted)]">
                        {ch.kind === "feishu" ? "飞书 Webhook / 回调" : "Telegram Bot"}
                      </span>
                    </div>
                  </div>
                  <Badge tone={ch.enabled ? "ok" : "neutral"}>
                    {ch.enabled ? "已启用" : "已停用"}
                  </Badge>
                </header>

                <div className="grid grid-cols-1 gap-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3.5 sm:grid-cols-3">
                  <div className="space-y-0.5">
                    <div className="text-[11px] text-[var(--fg-muted)]">渠道 ID</div>
                    <div className="truncate font-mono text-xs text-[var(--fg-primary)]">{ch.channel_id}</div>
                  </div>
                  <div className="space-y-0.5">
                    <div className="text-[11px] text-[var(--fg-muted)]">白名单策略</div>
                    <div className="truncate text-xs text-[var(--fg-primary)]">
                      {ch.allowed_sender_ids.length > 0 ? `白名单 (${ch.allowed_sender_ids.length} 人)` : "仅校验令牌"}
                    </div>
                  </div>
                  <div className="space-y-0.5">
                    <div className="text-[11px] text-[var(--fg-muted)]">回调路径</div>
                    <div className="truncate font-mono text-xs text-[var(--fg-primary)]" title={`/api/im/webhook/${ch.channel_id}`}>
                      /api/im/webhook/{ch.channel_id}
                    </div>
                  </div>
                </div>
              </div>

              <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-subtle)] pt-3">
                <Button type="button" size="xs" variant="secondary" disabled={busy} onClick={() => void handleTest(ch)}>
                  <Send className="size-3.5" aria-hidden="true" />
                  <span>发送测试消息</span>
                </Button>
                <Button
                  type="button"
                  size="xs"
                  variant="ghost"
                  className="text-[var(--status-danger)] hover:bg-[var(--status-danger-soft)]"
                  disabled={busy}
                  onClick={() => void handleDelete(ch)}
                >
                  <Trash2 className="size-3.5" aria-hidden="true" />
                  <span>删除</span>
                </Button>
              </footer>
            </article>
          );
        })}

        {!hasFeishu && (
          <article className="flex h-full flex-col justify-between gap-4 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-5">
            <div className="space-y-2.5">
              <header className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <span className="flex size-10 items-center justify-center rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-muted)]">
                    <MessageSquareShare className="size-5" aria-hidden="true" />
                  </span>
                  <div>
                    <h3 className="text-[15px] font-semibold text-[var(--fg-primary)]">飞书 (Feishu / Lark)</h3>
                    <span className="font-mono text-xs text-[var(--fg-muted)]">Webhook 与入站消息回调</span>
                  </div>
                </div>
                <Badge tone="neutral">未配置</Badge>
              </header>
              <p className="text-[13px] leading-relaxed text-[var(--fg-secondary)]">
                支持接收飞书指令、发送测试消息及推送 SpinalGuard 审批通知与定时报告。
              </p>
            </div>
            <footer className="flex justify-end border-t border-[var(--border-subtle)] pt-3">
              <Button type="button" size="xs" variant="secondary" onClick={() => startPlatformSetup("feishu")}>
                接入配置
              </Button>
            </footer>
          </article>
        )}

        {!hasTelegram && (
          <article className="flex h-full flex-col justify-between gap-4 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-5">
            <div className="space-y-2.5">
              <header className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <span className="flex size-10 items-center justify-center rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-muted)]">
                    <Send className="size-5" aria-hidden="true" />
                  </span>
                  <div>
                    <h3 className="text-[15px] font-semibold text-[var(--fg-primary)]">Telegram Bot</h3>
                    <span className="font-mono text-xs text-[var(--fg-muted)]">Bot Token · 单用户或多白名单绑定</span>
                  </div>
                </div>
                <Badge tone="neutral">未配置</Badge>
              </header>
              <p className="text-[13px] leading-relaxed text-[var(--fg-secondary)]">
                绑定 Telegram 机器人后可远程向工作区下达任务，并在手机端即时接收审批与执行摘要。
              </p>
            </div>
            <footer className="flex justify-end border-t border-[var(--border-subtle)] pt-3">
              <Button type="button" size="xs" variant="secondary" onClick={() => startPlatformSetup("telegram")}>
                接入配置
              </Button>
            </footer>
          </article>
        )}
      </div>
    </section>
  );
}
