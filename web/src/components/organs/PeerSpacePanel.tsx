import { useCallback, useEffect, useState } from "react";
import { Network, RefreshCw, Server, Users } from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import type { NightlyJobStatus, PeerSpaceDetail } from "@/types/neural";

const capabilityLabels: Record<string, string> = {
  engineering: "工程",
  testing: "测试",
  research: "检索",
  report: "报告",
  data_analysis: "数据分析",
  legal: "法务资料",
};

const modeLabels: Record<string, string> = {
  lan: "局域网 mDNS 直连",
  relay: "加密 WebSocket 中继",
  disabled: "已关闭",
};

const stateLabels: Record<string, string> = {
  succeeded: "成功",
  failed: "失败",
  deferred: "已顺延",
  running: "执行中",
};

function ArchiveReceiptCard({ job }: { job?: NightlyJobStatus | null }) {
  if (!job) {
    return (
      <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 text-xs text-[var(--fg-muted)] shadow-[var(--shadow-card)]">
        未启用夜间同伴归档排程（需要开启同伴协作网络后自动挂载）。
      </div>
    );
  }
  const last = job.last_occurrence;
  return (
    <div className="space-y-2.5 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 text-xs shadow-[var(--shadow-card)]">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-semibold text-[var(--fg-primary)]">夜间同伴归档回执</span>
        <Badge tone={job.enabled ? "ok" : "neutral"}>{job.enabled ? "已开启" : "已暂停"}</Badge>
      </div>
      <p className="text-[var(--fg-secondary)]">
        执行时间：每日 {job.schedule_time}（{job.timezone}）
        {job.next_run_at && ` · 下次：${job.next_run_at.slice(0, 19).replace("T", " ")}`}
      </p>
      {last ? (
        <div className="rounded-xl bg-[var(--bg-sidebar)] p-3 space-y-1 text-[var(--fg-secondary)]">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-mono text-[var(--fg-primary)]">周期 {last.night}</span>
            <Badge tone={last.state === "succeeded" ? "ok" : last.state === "failed" ? "danger" : "warn"}>
              {stateLabels[last.state] ?? last.state}
            </Badge>
          </div>
          <p className="tabular-nums">
            尝试次数：{last.attempts} · 更新于：{last.updated_at.slice(0, 19).replace("T", " ")}
          </p>
          {last.detail && <p>{last.detail}</p>}
        </div>
      ) : (
        <p className="text-[var(--fg-muted)]">尚未产生夜间同伴归档回执。</p>
      )}
    </div>
  );
}

export function PeerSpacePanel() {
  const storePeerSpace = useNeuralStore((s) => s.peerSpace);
  const nightlySleep = useNeuralStore((s) => s.nightlySleep);
  const [space, setSpace] = useState<PeerSpaceDetail | null>(storePeerSpace);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const refresh = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const next = await fetchJson<PeerSpaceDetail>("/api/peers");
      setSpace(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取同伴协作状态失败。");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const current = space ?? storePeerSpace;
  const peers = current?.online_peers ?? [];

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
        <div className="flex items-start gap-3">
          <span className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-[var(--bg-sidebar)] text-[var(--accent-primary)]">
            <Network className="size-5" aria-hidden="true" />
          </span>
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-semibold text-[var(--fg-primary)]">共享协作空间</span>
              {current?.enabled ? (
                <Badge tone={current.connected ? "ok" : "warn"}>
                  {current.connected ? "已连接" : "未连接"}
                </Badge>
              ) : (
                <Badge tone="neutral">未启用</Badge>
              )}
              {current?.mode && (
                <Badge tone="neural">{modeLabels[current.mode] ?? current.mode}</Badge>
              )}
            </div>
            <p className="text-xs text-[var(--fg-secondary)]">
              {current?.enabled
                ? `空间：${current.space_name || "office"} · 在线同伴 ${current.peer_count ?? peers.length} 位 · 已同步观测 ${current.observation_count ?? 0} 条`
                : "当前未开启跨工作区同伴协作网络（可在环境变量或桌面设置中开启）。"}
            </p>
          </div>
        </div>
        <Button type="button" size="xs" variant="secondary" disabled={loading} onClick={() => void refresh()}>
          <RefreshCw className={`size-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
          <span>刷新状态</span>
        </Button>
      </div>

      {error && (
        <p role="alert" className="rounded-xl border border-[var(--status-danger)]/30 bg-[var(--status-danger-soft)] px-4 py-3 text-xs text-[var(--status-danger)]">
          {error}
        </p>
      )}

      {current?.enabled ? (
        <>
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <div className="space-y-2 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 text-xs shadow-[var(--shadow-card)]">
              <div className="flex items-center gap-2 text-sm font-semibold text-[var(--fg-primary)]">
                <Server className="size-4 text-[var(--accent-primary)]" aria-hidden="true" />
                <span>本机协作身份</span>
              </div>
              <dl className="grid grid-cols-[84px_1fr] gap-y-1.5 text-[var(--fg-secondary)]">
                <dt className="text-[var(--fg-muted)]">显示名称</dt>
                <dd className="text-[var(--fg-primary)]">{current.name || "Human Agent"}</dd>
                <dt className="text-[var(--fg-muted)]">头衔说明</dt>
                <dd>{current.title || "—"}</dd>
                <dt className="text-[var(--fg-muted)]">实例 ID</dt>
                <dd className="break-all font-mono text-[11px]">{current.instance_id || "—"}</dd>
                <dt className="text-[var(--fg-muted)]">声明能力</dt>
                <dd className="flex flex-wrap gap-1">
                  {current.capabilities?.length ? (
                    current.capabilities.map((cap) => (
                      <Badge key={cap} tone="neutral">{capabilityLabels[cap] ?? cap}</Badge>
                    ))
                  ) : (
                    <span className="text-[var(--fg-muted)]">未声明</span>
                  )}
                </dd>
              </dl>
              {current.detail && (
                <p className="rounded-lg bg-[var(--status-danger-soft)] px-2.5 py-2 text-[var(--status-danger)]">
                  {current.detail}
                </p>
              )}
            </div>

            <div className="space-y-2 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 text-xs shadow-[var(--shadow-card)]">
              <div className="flex items-center gap-2 text-sm font-semibold text-[var(--fg-primary)]">
                <Users className="size-4 text-[var(--accent-primary)]" aria-hidden="true" />
                <span>在线同伴（{peers.length}）</span>
              </div>
              {peers.length > 0 ? (
                <ul className="space-y-2">
                  {peers.map((peer) => (
                    <li key={peer.peer_id} className="rounded-xl bg-[var(--bg-sidebar)] p-3 space-y-1">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-[var(--fg-primary)]">{peer.name}</span>
                        <span className="font-mono text-[10px] text-[var(--fg-muted)]">{peer.peer_id.slice(0, 12)}</span>
                      </div>
                      {peer.title && <p className="text-[var(--fg-secondary)]">{peer.title}</p>}
                      {peer.capabilities.length > 0 && (
                        <div className="flex flex-wrap gap-1 pt-0.5">
                          {peer.capabilities.map((cap) => (
                            <Badge key={cap} tone="neutral">{capabilityLabels[cap] ?? cap}</Badge>
                          ))}
                        </div>
                      )}
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="py-4 text-[var(--fg-muted)]">
                  {current.connected ? "同房间暂未发现其他在线同伴。" : "等待协作网络连接恢复后自动发现同伴。"}
                </p>
              )}
            </div>
          </div>

          <ArchiveReceiptCard job={nightlySleep?.peer_archive} />
        </>
      ) : (
        <div className="space-y-2.5 rounded-2xl border border-dashed border-[var(--border-strong)] bg-[var(--bg-sidebar)] p-5 text-xs leading-relaxed text-[var(--fg-secondary)]">
          <h3 className="text-sm font-semibold text-[var(--fg-primary)]">如何启用同伴协作网络</h3>
          <p>
            桌面版可在右上角「桌面设置」中直接切换局域网 mDNS 或房间中继模式；Web/CLI 版可通过工作区 <code className="font-mono">.env</code> 配置以下变量并重启服务：
          </p>
          <pre className="overflow-x-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3 font-mono text-[11px] text-[var(--fg-primary)]">
{`HUMAN_AGENT_SPACE_MODE=lan          # 或 relay / disabled
HUMAN_AGENT_SPACE_NAME=office
HUMAN_AGENT_INSTANCE_NAME=我的工作站
HUMAN_AGENT_INSTANCE_CAPABILITIES=engineering,testing,research
# 若使用 relay 模式，还需配置：
# HUMAN_AGENT_SPACE_RELAY_URL=wss://your-relay.example/ws
# HUMAN_AGENT_SPACE_ROOM_CODE=your-room-code`}
          </pre>
          <p className="text-[var(--fg-muted)]">
            安全边界：公开事件仅传输受控类别与回执；定向委派工单在发送前仍须走 Spinal Guard 人工审批。
          </p>
        </div>
      )}
    </div>
  );
}
