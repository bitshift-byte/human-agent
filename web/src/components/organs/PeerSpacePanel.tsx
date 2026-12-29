import { useCallback, useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import {
  Archive,
  ArrowDownLeft,
  ArrowUpRight,
  Check,
  Copy,
  Eye,
  EyeOff,
  FileText,
  FolderOpen,
  Globe,
  KeyRound,
  MessageSquareText,
  Network,
  Pencil,
  Plus,
  Radio,
  RefreshCw,
  Server,
  ShieldCheck,
  Trash2,
  Upload,
  Users,
} from "lucide-react";
import { Badge, Button, Switch } from "@/components/ui/primitives";
import { fetchJson, useNeuralStore } from "@/store/useNeuralStore";
import type {
  A2ADiscoveredPeerItem,
  A2APairingItem,
  A2APeerAgentItem,
  A2AServerConfigDetail,
  NightlyJobStatus,
  PeerReputationItem,
  PeerSpaceDetail,
} from "@/types/neural";

const BUILTIN_CAPABILITIES = [
  "engineering",
  "testing",
  "research",
  "report",
  "data_analysis",
  "legal",
] as const;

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
  disabled: "未开启局域网/中继",
};

const stateLabels: Record<string, string> = {
  succeeded: "成功",
  failed: "失败",
  deferred: "已顺延",
  running: "执行中",
};

const provenanceLabels: Record<PeerReputationItem["source"], string> = {
  a2a: "A2A 技能",
  declared: "名片自称",
  observed: "余光实操",
};

function ReputationList({ items }: { items?: PeerReputationItem[] }) {
  if (!items || items.length === 0) return null;
  return (
    <div className="mt-2 space-y-1.5 border-t border-[var(--border-subtle)] pt-2">
      {items.map((rep) => {
        const score = Math.max(0, Math.min(100, rep.score));
        const barColor =
          score >= 70
            ? "bg-[var(--status-ok)]"
            : score >= 48
            ? "bg-[var(--accent-primary)]"
            : "bg-[var(--status-danger)]";
        return (
          <div key={rep.capability} className="space-y-1 text-[11px]">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5">
                <span className="font-medium text-[var(--fg-primary)]">{rep.label}</span>
                <Badge tone={rep.source === "observed" ? "ok" : rep.source === "a2a" ? "neural" : "neutral"}>
                  {provenanceLabels[rep.source]}
                </Badge>
              </div>
              <span className="font-mono tabular-nums text-[var(--fg-secondary)]">
                口碑 {score} 分 · 已验 {rep.verified_count} 次
              </span>
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-elevated)]">
              <div className={`h-full rounded-full transition-all ${barColor}`} style={{ width: `${score}%` }} />
            </div>
          </div>
        );
      })}
    </div>
  );
}

function ArchiveReceiptCard({ job }: { job?: NightlyJobStatus | null }) {
  if (!job) {
    return (
      <div className="rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 text-xs text-[var(--fg-muted)] shadow-[var(--shadow-card)]">
        夜间自动人脉归档排程将在启用局域网/中继或重启后自动挂载，也可随时点击右上角「立即归档人脉」写入神经元图谱。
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
        <div className="space-y-1 rounded-xl bg-[var(--bg-sidebar)] p-3 text-[var(--fg-secondary)]">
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
  const refreshState = useNeuralStore((s) => s.refreshState);
  const selectSession = useNeuralStore((s) => s.selectSession);
  const pushToast = useNeuralStore((s) => s.pushToast);

  const [space, setSpace] = useState<PeerSpaceDetail | null>(storePeerSpace);
  const [loading, setLoading] = useState(false);
  const [archiving, setArchiving] = useState(false);
  const [error, setError] = useState("");
  const [copiedKey, setCopiedKey] = useState("");

  // Add A2A Agent form
  const [showAddForm, setShowAddForm] = useState(false);
  const [agentName, setAgentName] = useState("");
  const [agentUrl, setAgentUrl] = useState("");
  const [authType, setAuthType] = useState<"none" | "bearer" | "api_key">("none");
  const [authHeader, setAuthHeader] = useState("X-API-Key");
  const [authSecret, setAuthSecret] = useState("");
  const [submittingAgent, setSubmittingAgent] = useState(false);
  const [busyAgentId, setBusyAgentId] = useState("");
  const [busyPairId, setBusyPairId] = useState("");
  const [busyConsultId, setBusyConsultId] = useState("");
  const [renamingAgentId, setRenamingAgentId] = useState("");
  const [renameDraft, setRenameDraft] = useState("");
  const [uploadingShare, setUploadingShare] = useState(false);
  const [deletingShareName, setDeletingShareName] = useState("");
  const shareInputRef = useRef<HTMLInputElement | null>(null);
  const [pairingId, setPairingId] = useState("");
  const [pairToken, setPairToken] = useState("");

  // Local A2A Server form
  const [serverDraft, setServerDraft] = useState<A2AServerConfigDetail>({
    enabled: false,
    name: "Human Agent",
    description: "Human Agent 只读共享协作助手（基于 A2A 协议提供受控资料核对与建议）",
    public_url: "",
    require_auth: true,
    auth_token: "",
    auth_token_configured: false,
    capabilities: ["research", "engineering", "report"],
    inbound_mode: "auto",
  });
  const [revealedToken, setRevealedToken] = useState("");
  const [savingServer, setSavingServer] = useState(false);

  const syncFromSpace = useCallback((next: PeerSpaceDetail) => {
    setSpace(next);
    if (next.a2a_server) {
      setServerDraft(next.a2a_server);
    }
  }, []);

  useEffect(() => {
    if (storePeerSpace) {
      syncFromSpace(storePeerSpace);
    }
  }, [storePeerSpace, syncFromSpace]);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const next = await fetchJson<PeerSpaceDetail>("/api/peers");
      syncFromSpace(next);
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取同伴协作状态失败。");
    } finally {
      setLoading(false);
    }
  }, [syncFromSpace]);

  const hasActivePairing = Boolean(
    (space?.a2a_pairings?.incoming?.length ?? 0) > 0 || (space?.a2a_pairings?.outgoing?.length ?? 0) > 0
  );

  useEffect(() => {
    void refresh();
    const intervalMs = hasActivePairing ? 3000 : 12000;
    const timer = window.setInterval(() => {
      void fetchJson<PeerSpaceDetail>("/api/peers").then(syncFromSpace, () => {});
    }, intervalMs);
    return () => window.clearInterval(timer);
  }, [refresh, syncFromSpace, hasActivePairing]);

  async function copyText(key: string, value: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopiedKey(key);
      window.setTimeout(() => setCopiedKey(""), 1800);
    } catch {
      pushToast("复制失败，请手动选中复制。", "warn");
    }
  }

  async function handleArchiveNow() {
    setArchiving(true);
    setError("");
    try {
      const res = await fetchJson<{ ok: boolean; peer_space: PeerSpaceDetail }>("/api/peers/archive", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      syncFromSpace(res.peer_space);
      await refreshState();
      pushToast("已将同伴与本地口碑归档到神经元图谱。", "ok");
    } catch (err) {
      setError(err instanceof Error ? err.message : "归档同伴失败。");
    } finally {
      setArchiving(false);
    }
  }

  async function handleRenameAgent(agentId: string) {
    const clean = renameDraft.trim();
    if (!clean) return;
    setBusyAgentId(agentId);
    setError("");
    try {
      const res = await fetchJson<{ agent: A2APeerAgentItem; peer_space: PeerSpaceDetail }>(
        `/api/peers/a2a/agents/${encodeURIComponent(agentId)}`,
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ display_name: clean }),
        }
      );
      syncFromSpace(res.peer_space);
      setRenamingAgentId("");
      setRenameDraft("");
      pushToast(`已将同伴备注名更新为「${clean}」。`, "ok");
    } catch (err) {
      setError(err instanceof Error ? err.message : "修改备注名失败。");
    } finally {
      setBusyAgentId("");
    }
  }

  async function handleUploadSharedFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (file.size > 2 * 1024 * 1024) {
      setError("单个共享文件不能超过 2 MB。");
      return;
    }
    setUploadingShare(true);
    setError("");
    try {
      const buf = await file.arrayBuffer();
      const bytes = new Uint8Array(buf);
      let binary = "";
      for (let i = 0; i < bytes.length; i += 1) {
        binary += String.fromCharCode(bytes[i]);
      }
      const contentBase64 = window.btoa(binary);
      const res = await fetchJson<{ peer_space: PeerSpaceDetail }>("/api/peers/share/files", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: file.name, content_base64: contentBase64 }),
      });
      syncFromSpace(res.peer_space);
      pushToast(`已上传共享资料：${file.name}`, "ok");
    } catch (err) {
      setError(err instanceof Error ? err.message : "上传共享资料失败。");
    } finally {
      setUploadingShare(false);
    }
  }

  async function handleDeleteSharedFile(filename: string) {
    setDeletingShareName(filename);
    setError("");
    try {
      const res = await fetchJson<{ ok: boolean; peer_space: PeerSpaceDetail }>(
        `/api/peers/share/files/${encodeURIComponent(filename)}`,
        { method: "DELETE" }
      );
      syncFromSpace(res.peer_space);
      pushToast(`已从共享目录移除：${filename}`, "ok");
    } catch (err) {
      setError(err instanceof Error ? err.message : "移除共享文件失败。");
    } finally {
      setDeletingShareName("");
    }
  }

  async function handleResolveConsultation(taskId: string, approved: boolean) {
    setBusyConsultId(taskId);
    setError("");
    try {
      const res = await fetchJson<{ peer_space: PeerSpaceDetail }>(
        `/api/peers/a2a/consultations/${encodeURIComponent(taskId)}/${approved ? "approve" : "reject"}`,
        { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) }
      );
      syncFromSpace(res.peer_space);
      pushToast(approved ? "已批准本机执行并回复该协作请求。" : "已拒绝该入站协作请求。", approved ? "ok" : "warn");
    } catch (err) {
      setError(err instanceof Error ? err.message : "处理入站审批失败。");
    } finally {
      setBusyConsultId("");
    }
  }

  async function handleAddAgent(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submittingAgent || !agentUrl.trim()) return;
    setSubmittingAgent(true);
    setError("");
    try {
      const res = await fetchJson<{ agent: A2APeerAgentItem; peer_space: PeerSpaceDetail }>(
        "/api/peers/a2a/agents",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            display_name: agentName.trim(),
            url: agentUrl.trim(),
            auth_type: authType,
            auth_header: authHeader.trim() || "X-API-Key",
            auth_secret: authSecret.trim(),
            discover: true,
          }),
        }
      );
      syncFromSpace(res.peer_space);
      await refreshState();
      setAgentName("");
      setAgentUrl("");
      setAuthType("none");
      setAuthSecret("");
      setShowAddForm(false);
      pushToast(
        res.agent.last_error
          ? `已保存 A2A 同伴，但名片探测失败：${res.agent.last_error}`
          : `已接入外部 A2A 智能体「${res.agent.resolved_name}」`,
        res.agent.last_error ? "warn" : "ok"
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "添加外部 A2A 智能体失败。");
    } finally {
      setSubmittingAgent(false);
    }
  }

  async function handleDiscoverAgent(agentId: string) {
    setBusyAgentId(agentId);
    setError("");
    try {
      const res = await fetchJson<{ agent: A2APeerAgentItem; peer_space: PeerSpaceDetail }>(
        `/api/peers/a2a/agents/${encodeURIComponent(agentId)}/discover`,
        { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) }
      );
      syncFromSpace(res.peer_space);
      pushToast(`已刷新「${res.agent.resolved_name}」的 AgentCard（${res.agent.skills.length} 项技能）`, "ok");
    } catch (err) {
      setError(err instanceof Error ? err.message : "刷新 AgentCard 失败。");
      void refresh();
    } finally {
      setBusyAgentId("");
    }
  }

  async function handleToggleAgent(agent: A2APeerAgentItem, enabled: boolean) {
    setBusyAgentId(agent.agent_id);
    setError("");
    try {
      const res = await fetchJson<{ agent: A2APeerAgentItem; peer_space: PeerSpaceDetail }>(
        "/api/peers/a2a/agents",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            agent_id: agent.agent_id,
            url: agent.url,
            card_url: agent.card_url,
            display_name: agent.display_name,
            auth_type: agent.auth_type,
            auth_header: agent.auth_header,
            enabled,
            discover: false,
          }),
        }
      );
      syncFromSpace(res.peer_space);
      await refreshState();
    } catch (err) {
      setError(err instanceof Error ? err.message : "更新 A2A 同伴状态失败。");
    } finally {
      setBusyAgentId("");
    }
  }

  async function handleDeleteAgent(agent: A2APeerAgentItem) {
    setBusyAgentId(agent.agent_id);
    setError("");
    try {
      const res = await fetchJson<{ ok: boolean; peer_space: PeerSpaceDetail }>(
        `/api/peers/a2a/agents/${encodeURIComponent(agent.agent_id)}`,
        { method: "DELETE" }
      );
      syncFromSpace(res.peer_space);
      await refreshState();
      pushToast(`已移除外部 A2A 同伴「${agent.resolved_name}」`, "ok");
    } catch (err) {
      setError(err instanceof Error ? err.message : "移除 A2A 同伴失败。");
    } finally {
      setBusyAgentId("");
    }
  }

  async function handleStartCodePairing(peer: A2ADiscoveredPeerItem) {
    setBusyAgentId(peer.agent_id);
    setError("");
    try {
      const res = await fetchJson<{ pairing: A2APairingItem; peer_space: PeerSpaceDetail }>(
        "/api/peers/a2a/pair/start",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ agent_id: peer.agent_id, url: peer.url }),
        }
      );
      syncFromSpace(res.peer_space);
      pushToast(`已向「${peer.name}」发起配对，配对码 ${res.pairing.code}，请双方核对并点击确认`, "ok");
    } catch (err) {
      setError(err instanceof Error ? err.message : "发起配对失败。");
    } finally {
      setBusyAgentId("");
    }
  }

  async function handleConfirmOutbound(pair: A2APairingItem) {
    setBusyPairId(pair.pair_id);
    setError("");
    try {
      const res = await fetchJson<{ pairing: A2APairingItem; peer_space: PeerSpaceDetail }>(
        `/api/peers/a2a/pair/outgoing/${encodeURIComponent(pair.pair_id)}/confirm`,
        { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) }
      );
      syncFromSpace(res.peer_space);
      await refreshState();
      pushToast(
        res.pairing.completed
          ? `与「${pair.peer_name}」配对完成！`
          : `已确认配对码 ${pair.code}，等待对方点击确认…`,
        "ok"
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "确认配对失败。");
    } finally {
      setBusyPairId("");
    }
  }

  async function handleCancelOutbound(pair: A2APairingItem) {
    setBusyPairId(pair.pair_id);
    setError("");
    try {
      const res = await fetchJson<{ ok: boolean; peer_space: PeerSpaceDetail }>(
        `/api/peers/a2a/pair/outgoing/${encodeURIComponent(pair.pair_id)}/cancel`,
        { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) }
      );
      syncFromSpace(res.peer_space);
    } catch (err) {
      setError(err instanceof Error ? err.message : "取消配对失败。");
    } finally {
      setBusyPairId("");
    }
  }

  async function handleApproveInbound(pair: A2APairingItem) {
    setBusyPairId(pair.pair_id);
    setError("");
    try {
      const res = await fetchJson<{ pairing: A2APairingItem; peer_space: PeerSpaceDetail }>(
        `/api/peers/a2a/pair/incoming/${encodeURIComponent(pair.pair_id)}/approve`,
        { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) }
      );
      syncFromSpace(res.peer_space);
      await refreshState();
      pushToast(`已批准「${pair.peer_name}」的配对请求（配对码 ${pair.code}）`, "ok");
    } catch (err) {
      setError(err instanceof Error ? err.message : "批准配对失败。");
    } finally {
      setBusyPairId("");
    }
  }

  async function handleRejectInbound(pair: A2APairingItem) {
    setBusyPairId(pair.pair_id);
    setError("");
    try {
      const res = await fetchJson<{ pairing: A2APairingItem; peer_space: PeerSpaceDetail }>(
        `/api/peers/a2a/pair/incoming/${encodeURIComponent(pair.pair_id)}/reject`,
        { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({}) }
      );
      syncFromSpace(res.peer_space);
      pushToast(`已拒绝「${pair.peer_name}」的配对请求`, "warn");
    } catch (err) {
      setError(err instanceof Error ? err.message : "拒绝配对失败。");
    } finally {
      setBusyPairId("");
    }
  }

  async function handlePairDiscovered(peer: A2ADiscoveredPeerItem) {
    if (!pairToken.trim()) {
      setError("请输入对方本机 A2A 服务提供的 Bearer Token。");
      return;
    }
    setBusyAgentId(peer.agent_id);
    setError("");
    try {
      const res = await fetchJson<{ agent: A2APeerAgentItem; peer_space: PeerSpaceDetail }>(
        "/api/peers/a2a/agents",
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            agent_id: peer.agent_id,
            display_name: peer.name,
            url: peer.url,
            card_url: peer.card_url,
            auth_type: "bearer",
            auth_secret: pairToken.trim(),
            enabled: true,
            discover: true,
          }),
        }
      );
      syncFromSpace(res.peer_space);
      await refreshState();
      setPairingId("");
      setPairToken("");
      pushToast(`已完成与局域网同伴「${peer.name}」的令牌配对`, "ok");
    } catch (err) {
      setError(err instanceof Error ? err.message : "配对接入失败。");
    } finally {
      setBusyAgentId("");
    }
  }

  async function saveServerConfig(patch: Record<string, unknown>, toastMsg: string) {
    setSavingServer(true);
    setError("");
    try {
      const res = await fetchJson<{ server: A2AServerConfigDetail; peer_space: PeerSpaceDetail }>(
        "/api/peers/a2a/server",
        {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(patch),
        }
      );
      syncFromSpace(res.peer_space);
      setServerDraft(res.server);
      if (patch.regenerate_token && res.server.auth_token && !res.server.auth_token.includes("•")) {
        setRevealedToken(res.server.auth_token);
      }
      await refreshState();
      pushToast(toastMsg, "ok");
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存本机 A2A 服务设置失败。");
    } finally {
      setSavingServer(false);
    }
  }

  async function toggleRevealToken() {
    if (revealedToken) {
      setRevealedToken("");
      return;
    }
    try {
      const res = await fetchJson<{ server: A2AServerConfigDetail }>("/api/peers/a2a/server?reveal_token=1");
      setRevealedToken(res.server.auth_token || "");
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取本机 A2A 鉴权令牌失败。");
    }
  }

  function toggleServerCapability(cap: string) {
    setServerDraft((prev) => {
      const has = prev.capabilities.includes(cap);
      const next = has ? prev.capabilities.filter((item) => item !== cap) : [...prev.capabilities, cap];
      return { ...prev, capabilities: next.length ? next : prev.capabilities };
    });
  }

  const current = space ?? storePeerSpace;
  const a2aAgents = current?.a2a_agents ?? [];
  const a2aDiscovered = current?.a2a_discovered ?? [];
  const a2aLan = current?.a2a_lan_discovery ?? null;
  const incomingPairings = current?.a2a_pairings?.incoming ?? [];
  const outgoingPairings = current?.a2a_pairings?.outgoing ?? [];
  const meshPeers = (current?.online_peers ?? []).filter((peer) => peer.protocol !== "a2a");
  const totalPeers = current?.online_peers?.length ?? 0;
  const origin =
    serverDraft.public_url.trim().replace(/\/+$/, "") ||
    (typeof window !== "undefined" ? window.location.origin : "http://127.0.0.1:8765");
  const cardEndpoint = `${origin}${serverDraft.agent_card_path || "/.well-known/agent-card.json"}`;
  const rpcEndpoint = `${origin}${serverDraft.rpc_path || "/a2a"}`;

  return (
    <div className="space-y-5">
      {/* Header Summary Card */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
        <div className="flex items-start gap-3">
          <span className="flex size-10 shrink-0 items-center justify-center rounded-xl bg-[var(--bg-sidebar)] text-[var(--accent-primary)]">
            <Network className="size-5" aria-hidden="true" />
          </span>
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-semibold text-[var(--fg-primary)]">同伴协作网络（A2A + 共享空间）</span>
              <Badge tone={current?.enabled ? "ok" : "neutral"}>
                {current?.enabled ? "已启用" : "待配置"}
              </Badge>
              {serverDraft.enabled && <Badge tone="neural">A2A Server 在线</Badge>}
              {current?.mesh_enabled && current.mode && (
                <Badge tone="neutral">{modeLabels[current.mode] ?? current.mode}</Badge>
              )}
            </div>
            <p className="text-xs text-[var(--fg-secondary)]">
              可用协作同伴 {totalPeers} 位（外部 A2A {a2aAgents.filter((a) => a.enabled).length} 位 · 局域网/中继 {meshPeers.length} 位）· 所有外发工单均经 Spinal Guard 审批，历史口碑留在本地大脑
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" size="xs" variant="secondary" disabled={archiving} onClick={() => void handleArchiveNow()}>
            <Archive className="size-3.5" aria-hidden="true" />
            <span>{archiving ? "归档中…" : "立即归档人脉"}</span>
          </Button>
          <Button type="button" size="xs" variant="secondary" disabled={loading} onClick={() => void refresh()}>
            <RefreshCw className={`size-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
            <span>刷新</span>
          </Button>
        </div>
      </div>

      {error && (
        <p role="alert" className="rounded-xl border border-[var(--status-danger)]/30 bg-[var(--status-danger-soft)] px-4 py-3 text-xs text-[var(--status-danger)]">
          {error}
        </p>
      )}

      {/* Active 6-digit Pairing Confirmation Banner (both incoming & outgoing) */}
      {(incomingPairings.length > 0 || outgoingPairings.length > 0) && (
        <section aria-label="配对码确认" className="space-y-3">
          {incomingPairings.map((pair) => {
            const busy = busyPairId === pair.pair_id;
            const approved = pair.state === "approved";
            return (
              <div
                key={pair.pair_id}
                className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border-2 border-[var(--accent-primary)]/50 bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]"
              >
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone="neural">收到配对请求</Badge>
                    <span className="text-sm font-semibold text-[var(--fg-primary)]">
                      「{pair.peer_name}」请求与本机配对
                    </span>
                    <span className="font-mono text-[11px] text-[var(--fg-muted)]">
                      {pair.expires_in_sec}s 内有效
                    </span>
                  </div>
                  <p className="text-xs text-[var(--fg-secondary)]">
                    请确认对方屏幕上也显示下方 6 位配对码，核对一致后直接点击确认（无需填写 Token）：
                  </p>
                </div>

                <div className="flex flex-wrap items-center gap-4">
                  <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-5 py-2.5 font-mono text-2xl font-bold tracking-[0.22em] text-[var(--accent-primary)] tabular-nums">
                    {pair.code}
                  </div>
                  {approved ? (
                    <Badge tone="ok">本机已确认，等待对方完成连接…</Badge>
                  ) : (
                    <div className="flex items-center gap-2">
                      <Button
                        type="button"
                        size="xs"
                        variant="primary"
                        disabled={busy}
                        onClick={() => void handleApproveInbound(pair)}
                      >
                        <Check className="size-3.5" aria-hidden="true" />
                        <span>{busy ? "确认中…" : "确认配对"}</span>
                      </Button>
                      <Button
                        type="button"
                        size="xs"
                        variant="ghost"
                        disabled={busy}
                        onClick={() => void handleRejectInbound(pair)}
                      >
                        拒绝
                      </Button>
                    </div>
                  )}
                </div>
              </div>
            );
          })}

          {outgoingPairings.map((pair) => {
            const busy = busyPairId === pair.pair_id;
            const rejected = pair.remote_state === "rejected" || pair.remote_state === "expired";
            return (
              <div
                key={pair.pair_id}
                className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border-2 border-[var(--accent-primary)]/50 bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]"
              >
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge tone="neural">正在配对</Badge>
                    <span className="text-sm font-semibold text-[var(--fg-primary)]">
                      正在与「{pair.peer_name}」核对配对码
                    </span>
                    <span className="font-mono text-[11px] text-[var(--fg-muted)]">
                      {pair.expires_in_sec}s 内有效
                    </span>
                  </div>
                  <p className="text-xs text-[var(--fg-secondary)]">
                    {pair.error
                      ? pair.error
                      : pair.local_confirmed
                      ? "本机已确认配对码一致，等待对方点击「确认配对」后自动完成连接…"
                      : "请核对对方屏幕是否显示同一个 6 位配对码，双方各点一次确认即可自动连接。"}
                  </p>
                </div>

                <div className="flex flex-wrap items-center gap-4">
                  <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-5 py-2.5 font-mono text-2xl font-bold tracking-[0.22em] text-[var(--accent-primary)] tabular-nums">
                    {pair.code}
                  </div>
                  <div className="flex items-center gap-2">
                    {!rejected && !pair.local_confirmed && (
                      <Button
                        type="button"
                        size="xs"
                        variant="primary"
                        disabled={busy}
                        onClick={() => void handleConfirmOutbound(pair)}
                      >
                        <Check className="size-3.5" aria-hidden="true" />
                        <span>{busy ? "确认中…" : "确认配对"}</span>
                      </Button>
                    )}
                    {!rejected && pair.local_confirmed && (
                      <Badge tone="ok">本机已确认，等待对方确认…</Badge>
                    )}
                    <Button
                      type="button"
                      size="xs"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => void handleCancelOutbound(pair)}
                    >
                      {rejected ? "关闭" : "取消"}
                    </Button>
                  </div>
                </div>
              </div>
            );
          })}
        </section>
      )}

      {/* Pending Inbound A2A Consultation Approvals (when inbound_mode === "approve") */}
      {(current?.a2a_pending_consultations?.length ?? 0) > 0 && (
        <section
          aria-label="待审批的入站协作请求"
          className="space-y-3 rounded-2xl border-2 border-[var(--status-warn)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm font-semibold text-[var(--fg-primary)]">
              <ShieldCheck className="size-4 text-[var(--status-warn)]" aria-hidden="true" />
              <span>收到外部协作请求 · 等待你的批准（{current?.a2a_pending_consultations?.length ?? 0}）</span>
            </div>
            <Badge tone="warn">入站审批模式</Badge>
          </div>
          {current?.a2a_pending_consultations?.map((item) => {
            const busy = busyConsultId === item.task_id;
            return (
              <div
                key={item.task_id}
                className="space-y-2.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-4 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <span className="font-semibold text-[var(--fg-primary)]">{item.peer_name}</span>
                    <Badge tone="neutral">{capabilityLabels[item.capability] ?? item.capability}</Badge>
                    {item.source_needed && (
                      <span className="font-mono text-[11px] text-[var(--fg-muted)]">资料：{item.source_needed}</span>
                    )}
                  </div>
                  <div className="flex items-center gap-2">
                    <Button
                      type="button"
                      size="xs"
                      variant="primary"
                      disabled={busy}
                      onClick={() => void handleResolveConsultation(item.task_id, true)}
                    >
                      {busy ? "处理中…" : "批准并回复"}
                    </Button>
                    <Button
                      type="button"
                      size="xs"
                      variant="ghost"
                      disabled={busy}
                      className="text-[var(--status-danger)] hover:bg-[var(--status-danger-soft)]"
                      onClick={() => void handleResolveConsultation(item.task_id, false)}
                    >
                      拒绝
                    </Button>
                  </div>
                </div>
                <p className="rounded-lg bg-[var(--bg-surface)] px-3 py-2 whitespace-pre-wrap text-[var(--fg-primary)]">
                  {item.instruction}
                </p>
              </div>
            );
          })}
        </section>
      )}

      {/* Section 0: Zero-config LAN mDNS Auto-Discovered A2A Peers */}
      <section aria-label="局域网自动发现的 A2A 同伴" className="space-y-3 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="space-y-0.5">
            <div className="flex flex-wrap items-center gap-2 text-sm font-semibold text-[var(--fg-primary)]">
              <Radio className="size-4 text-[var(--accent-primary)]" aria-hidden="true" />
              <span>局域网自动发现（A2A mDNS）</span>
              <Badge tone={a2aLan?.active ? "ok" : "neutral"}>
                {a2aLan?.active ? `监听中 · 空间 ${a2aLan.space}` : "未激活"}
              </Badge>
              {a2aLan?.advertising && <Badge tone="neural">正在广播本机名片</Badge>}
            </div>
            <p className="text-xs text-[var(--fg-secondary)]">
              同局域网内开启 A2A Server 的 Human Agent 会自动广播 <code className="font-mono">_human-agent-a2a._tcp.local.</code>，无需手填地址即可自动拉取名片与技能。
            </p>
          </div>
          <Badge tone="neutral">已发现 {a2aDiscovered.length} 位</Badge>
        </div>

        {a2aLan?.detail && (
          <p className="rounded-lg bg-[var(--bg-sidebar)] px-3 py-2 text-xs text-[var(--fg-muted)]">
            {a2aLan.detail}
          </p>
        )}

        {a2aDiscovered.length > 0 ? (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {a2aDiscovered.map((peer) => {
              const busy = busyAgentId === peer.agent_id;
              const isPairing = pairingId === peer.agent_id;
              return (
                <div
                  key={peer.agent_id}
                  className="flex flex-col justify-between gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-4 text-xs"
                >
                  <div className="space-y-1.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="truncate font-semibold text-[var(--fg-primary)]">{peer.name}</span>
                        <Badge tone="neural">mDNS · A2A</Badge>
                      </div>
                      {peer.paired ? (
                        <Badge tone="ok">已配对在线</Badge>
                      ) : peer.ready ? (
                        <Badge tone="ok">零配置就绪</Badge>
                      ) : (
                        <Badge tone="warn">需配对令牌</Badge>
                      )}
                    </div>
                    <p className="truncate font-mono text-[11px] text-[var(--fg-muted)]" title={peer.card_url}>
                      {peer.url}
                    </p>
                    {peer.description && <p className="text-[var(--fg-secondary)] line-clamp-2">{peer.description}</p>}
                    {peer.skills.length > 0 && (
                      <div className="flex flex-wrap gap-1 pt-0.5">
                        {peer.skills.map((skill) => (
                          <Badge key={skill.id} tone="neutral" title={skill.description || skill.id}>
                            {skill.name || skill.id}
                          </Badge>
                        ))}
                      </div>
                    )}
                    <ReputationList items={peer.reputation} />
                  </div>

                  {!peer.ready && (
                    <div className="border-t border-[var(--border-subtle)] pt-2.5">
                      {isPairing ? (
                        <div className="flex flex-wrap items-center gap-2">
                          <input
                            type="password"
                            autoComplete="off"
                            value={pairToken}
                            onChange={(e) => setPairToken(e.target.value)}
                            placeholder="粘贴对方 A2A Bearer Token"
                            className="min-w-0 flex-1 rounded-lg bg-[var(--bg-surface)] px-2.5 py-1.5 font-mono text-[11px] text-[var(--fg-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-primary)]/50"
                          />
                          <Button
                            type="button"
                            size="xs"
                            variant="primary"
                            disabled={busy}
                            onClick={() => void handlePairDiscovered(peer)}
                          >
                            {busy ? "配对中…" : "确认接入"}
                          </Button>
                          <Button
                            type="button"
                            size="xs"
                            variant="ghost"
                            onClick={() => {
                              setPairingId("");
                              setPairToken("");
                            }}
                          >
                            取消
                          </Button>
                        </div>
                      ) : (
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-[11px] text-[var(--fg-muted)]">
                            {outgoingPairings.some((p) => p.peer_agent_id === peer.agent_id)
                              ? "配对码已发送，请在上方核对并点击确认"
                              : "点击发起配对，双方核对 6 位配对码确认即可"}
                          </span>
                          <div className="flex items-center gap-1.5">
                            <Button
                              type="button"
                              size="xs"
                              variant="primary"
                              disabled={busy || outgoingPairings.some((p) => p.peer_agent_id === peer.agent_id)}
                              onClick={() => void handleStartCodePairing(peer)}
                            >
                              <KeyRound className="size-3" aria-hidden="true" />
                              <span>{busy ? "请求中…" : "发起配对"}</span>
                            </Button>
                            <button
                              type="button"
                              onClick={() => {
                                setPairingId(peer.agent_id);
                                setPairToken("");
                              }}
                              className="px-1.5 text-[11px] text-[var(--fg-muted)] hover:text-[var(--fg-primary)] hover:underline cursor-pointer"
                            >
                              手填 Token
                            </button>
                          </div>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        ) : (
          <p className="rounded-xl border border-dashed border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-4 text-center text-xs text-[var(--fg-muted)]">
            {a2aLan?.active
              ? serverDraft.enabled
                ? "当前局域网内暂未发现其他已开启 A2A Server 的 Human Agent（请确认对方也已开启「本机 A2A 服务暴露」）。"
                : "暂未发现其他实例；如需让对方发现本机，请先打开下方「本机 A2A 服务暴露（Server）」开关。"
              : "mDNS 局域网发现未激活，可直接使用下方手动添加 A2A 地址。"}
          </p>
        )}
      </section>

      {/* Section 1: Outbound A2A Client Federation */}
      <section aria-label="外部 A2A 智能体" className="space-y-3 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="space-y-0.5">
            <div className="flex items-center gap-2 text-sm font-semibold text-[var(--fg-primary)]">
              <Globe className="size-4 text-[var(--accent-primary)]" aria-hidden="true" />
              <span>外部 A2A 智能体（Client）</span>
              <Badge tone="neutral">{a2aAgents.length}</Badge>
            </div>
            <p className="text-xs text-[var(--fg-secondary)]">
              通过标准 <code className="font-mono">/.well-known/agent-card.json</code> 发现远端智能体技能，按本地口碑突触自动选人。
            </p>
          </div>
          <Button
            type="button"
            size="xs"
            variant={showAddForm ? "secondary" : "primary"}
            onClick={() => setShowAddForm((prev) => !prev)}
          >
            <Plus className="size-3.5" aria-hidden="true" />
            <span>{showAddForm ? "收起表单" : "添加 A2A 智能体"}</span>
          </Button>
        </div>

        {showAddForm && (
          <form onSubmit={(e) => void handleAddAgent(e)} className="space-y-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-4 text-xs">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              <label className="space-y-1">
                <span className="block font-medium text-[var(--fg-primary)]">Agent 地址或 AgentCard URL *</span>
                <input
                  type="url"
                  required
                  value={agentUrl}
                  onChange={(e) => setAgentUrl(e.target.value)}
                  placeholder="https://agent.example.com 或 http://127.0.0.1:8766"
                  className="w-full rounded-xl bg-[var(--bg-surface)] px-3 py-2 font-mono text-xs text-[var(--fg-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-primary)]/50"
                />
              </label>
              <label className="space-y-1">
                <span className="block font-medium text-[var(--fg-primary)]">备注显示名（留空自动读取 AgentCard）</span>
                <input
                  type="text"
                  value={agentName}
                  onChange={(e) => setAgentName(e.target.value)}
                  placeholder="例如 法务合同助手"
                  className="w-full rounded-xl bg-[var(--bg-surface)] px-3 py-2 text-xs text-[var(--fg-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-primary)]/50"
                />
              </label>
            </div>

            <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
              <label className="space-y-1">
                <span className="block font-medium text-[var(--fg-primary)]">鉴权方式</span>
                <select
                  value={authType}
                  onChange={(e) => setAuthType(e.target.value as "none" | "bearer" | "api_key")}
                  className="w-full rounded-xl bg-[var(--bg-surface)] px-3 py-2 text-xs text-[var(--fg-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-primary)]/50"
                >
                  <option value="none">无鉴权</option>
                  <option value="bearer">Bearer Token</option>
                  <option value="api_key">自定义 API Key Header</option>
                </select>
              </label>
              {authType === "api_key" && (
                <label className="space-y-1">
                  <span className="block font-medium text-[var(--fg-primary)]">Header 名称</span>
                  <input
                    type="text"
                    value={authHeader}
                    onChange={(e) => setAuthHeader(e.target.value)}
                    placeholder="X-API-Key"
                    className="w-full rounded-xl bg-[var(--bg-surface)] px-3 py-2 font-mono text-xs text-[var(--fg-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-primary)]/50"
                  />
                </label>
              )}
              {authType !== "none" && (
                <label className="space-y-1">
                  <span className="block font-medium text-[var(--fg-primary)]">鉴权密钥 / Token</span>
                  <input
                    type="password"
                    autoComplete="off"
                    value={authSecret}
                    onChange={(e) => setAuthSecret(e.target.value)}
                    placeholder="粘贴远端提供的 Token"
                    className="w-full rounded-xl bg-[var(--bg-surface)] px-3 py-2 font-mono text-xs text-[var(--fg-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-primary)]/50"
                  />
                </label>
              )}
            </div>

            <div className="flex justify-end gap-2">
              <Button type="button" size="xs" variant="ghost" onClick={() => setShowAddForm(false)}>
                取消
              </Button>
              <Button type="submit" size="xs" variant="primary" disabled={submittingAgent}>
                {submittingAgent ? "探测并保存中…" : "探测 AgentCard 并添加"}
              </Button>
            </div>
          </form>
        )}

        {a2aAgents.length > 0 ? (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {a2aAgents.map((agent) => {
              const busy = busyAgentId === agent.agent_id;
              return (
                <div
                  key={agent.agent_id}
                  className="flex flex-col justify-between gap-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-4 text-xs"
                >
                  <div className="space-y-1.5">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2 min-w-0 flex-1">
                        {renamingAgentId === agent.agent_id ? (
                          <div className="flex items-center gap-1.5 min-w-0 flex-1">
                            <input
                              type="text"
                              value={renameDraft}
                              onChange={(e) => setRenameDraft(e.target.value)}
                              onKeyDown={(e) => {
                                if (e.key === "Enter") {
                                  e.preventDefault();
                                  void handleRenameAgent(agent.agent_id);
                                } else if (e.key === "Escape") {
                                  setRenamingAgentId("");
                                }
                              }}
                              placeholder="输入备注名"
                              className="min-w-0 flex-1 rounded-lg bg-[var(--bg-surface)] px-2 py-1 text-xs text-[var(--fg-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-primary)]/50"
                            />
                            <Button
                              type="button"
                              size="xs"
                              variant="primary"
                              disabled={busy}
                              onClick={() => void handleRenameAgent(agent.agent_id)}
                            >
                              保存
                            </Button>
                            <Button
                              type="button"
                              size="xs"
                              variant="ghost"
                              onClick={() => setRenamingAgentId("")}
                            >
                              取消
                            </Button>
                          </div>
                        ) : (
                          <>
                            <span className="truncate font-semibold text-[var(--fg-primary)]">
                              {agent.resolved_name}
                            </span>
                            <button
                              type="button"
                              title="修改备注名"
                              onClick={() => {
                                setRenamingAgentId(agent.agent_id);
                                setRenameDraft(agent.resolved_name);
                              }}
                              className="rounded p-0.5 text-[var(--fg-muted)] hover:bg-[var(--bg-elevated)] hover:text-[var(--fg-primary)] cursor-pointer"
                            >
                              <Pencil className="size-3" aria-hidden="true" />
                            </button>
                            <Badge tone="neural">A2A</Badge>
                            {agent.last_error ? (
                              <Badge tone="danger">同步异常</Badge>
                            ) : agent.last_synced_at ? (
                              <Badge tone="ok">名片已同步</Badge>
                            ) : (
                              <Badge tone="warn">未同步</Badge>
                            )}
                          </>
                        )}
                      </div>
                      <Switch
                        checked={agent.enabled}
                        disabled={busy}
                        onCheckedChange={(checked) => void handleToggleAgent(agent, checked)}
                      />
                    </div>
                    <p className="truncate font-mono text-[11px] text-[var(--fg-muted)]" title={agent.endpoint_url || agent.url}>
                      {agent.endpoint_url || agent.url}
                    </p>
                    {agent.resolved_title && (
                      <p className="text-[var(--fg-secondary)] line-clamp-2">{agent.resolved_title}</p>
                    )}
                    {agent.last_error && (
                      <p className="rounded-lg bg-[var(--status-danger-soft)] px-2.5 py-1.5 text-[11px] text-[var(--status-danger)]">
                        {agent.last_error}
                      </p>
                    )}
                    {agent.skills.length > 0 && (
                      <div className="flex flex-wrap gap-1 pt-0.5">
                        {agent.skills.map((skill) => (
                          <Badge key={skill.id} tone="neutral" title={skill.description || skill.id}>
                            {skill.name || skill.id}
                          </Badge>
                        ))}
                      </div>
                    )}
                    <ReputationList items={agent.reputation} />
                  </div>

                  <div className="flex items-center justify-between gap-2 border-t border-[var(--border-subtle)] pt-2.5">
                    <span className="font-mono text-[10px] text-[var(--fg-muted)]">
                      {agent.auth_type === "none" ? "公开访问" : `鉴权：${agent.auth_type}`}
                      {agent.last_synced_at ? ` · 同步 ${agent.last_synced_at.slice(0, 16).replace("T", " ")}` : ""}
                    </span>
                    <div className="flex items-center gap-1.5">
                      <Button
                        type="button"
                        size="xs"
                        variant="secondary"
                        disabled={busy}
                        onClick={() => void handleDiscoverAgent(agent.agent_id)}
                      >
                        <RefreshCw className={`size-3 ${busy ? "animate-spin" : ""}`} aria-hidden="true" />
                        <span>刷新名片</span>
                      </Button>
                      <Button
                        type="button"
                        size="xs"
                        variant="ghost"
                        disabled={busy}
                        className="text-[var(--status-danger)] hover:bg-[var(--status-danger-soft)]"
                        onClick={() => void handleDeleteAgent(agent)}
                      >
                        <Trash2 className="size-3" aria-hidden="true" />
                      </Button>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        ) : (
          <p className="rounded-xl border border-dashed border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-4 py-5 text-center text-xs text-[var(--fg-muted)]">
            尚未接入外部 A2A 智能体。点击「添加 A2A 智能体」填入对方地址（或另一个开启 A2A Server 的 Human Agent 地址）即可自动发现技能并参与口碑选人。
          </p>
        )}
      </section>

      {/* Section 2: Inbound Local A2A Server Exposure */}
      <section aria-label="本机 A2A 服务" className="space-y-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 text-xs shadow-[var(--shadow-card)]">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-0.5">
            <div className="flex items-center gap-2 text-sm font-semibold text-[var(--fg-primary)]">
              <Server className="size-4 text-[var(--accent-primary)]" aria-hidden="true" />
              <span>本机 A2A 服务暴露（Server）</span>
              <Badge tone={serverDraft.enabled ? "ok" : "neutral"}>
                {serverDraft.enabled ? "已开启" : "已关闭"}
              </Badge>
            </div>
            <p className="text-[var(--fg-secondary)]">
              开启后，其他 A2A 智能体或另一台 Human Agent 可通过标准协议发现本机名片并委派只读资料核对任务。
            </p>
          </div>
          <Switch
            checked={serverDraft.enabled}
            disabled={savingServer}
            onCheckedChange={(checked) =>
              void saveServerConfig(
                { ...serverDraft, enabled: checked },
                checked ? "已开启本机 A2A 服务端点" : "已关闭本机 A2A 服务端点"
              )
            }
          />
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <div className="space-y-1.5 rounded-xl bg-[var(--bg-sidebar)] p-3">
            <span className="text-[11px] font-medium text-[var(--fg-muted)]">AgentCard 发现地址</span>
            <div className="flex items-center justify-between gap-2">
              <code className="truncate font-mono text-[11px] text-[var(--fg-primary)]">{cardEndpoint}</code>
              <Button type="button" size="xs" variant="ghost" onClick={() => void copyText("card", cardEndpoint)}>
                {copiedKey === "card" ? <Check className="size-3.5 text-[var(--status-ok)]" /> : <Copy className="size-3.5" />}
              </Button>
            </div>
          </div>
          <div className="space-y-1.5 rounded-xl bg-[var(--bg-sidebar)] p-3">
            <span className="text-[11px] font-medium text-[var(--fg-muted)]">JSON-RPC / SSE 端点</span>
            <div className="flex items-center justify-between gap-2">
              <code className="truncate font-mono text-[11px] text-[var(--fg-primary)]">{rpcEndpoint}</code>
              <Button type="button" size="xs" variant="ghost" onClick={() => void copyText("rpc", rpcEndpoint)}>
                {copiedKey === "rpc" ? <Check className="size-3.5 text-[var(--status-ok)]" /> : <Copy className="size-3.5" />}
              </Button>
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <label className="space-y-1">
            <span className="block font-medium text-[var(--fg-primary)]">对外展示名称</span>
            <input
              type="text"
              value={serverDraft.name}
              onChange={(e) => setServerDraft((prev) => ({ ...prev, name: e.target.value }))}
              className="w-full rounded-xl bg-[var(--bg-elevated)] px-3 py-2 text-xs text-[var(--fg-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-primary)]/50"
            />
          </label>
          <label className="space-y-1">
            <span className="block font-medium text-[var(--fg-primary)]">公网 / 反向代理前缀 URL（选填）</span>
            <input
              type="url"
              value={serverDraft.public_url}
              onChange={(e) => setServerDraft((prev) => ({ ...prev, public_url: e.target.value }))}
              placeholder="留空自动使用当前服务地址"
              className="w-full rounded-xl bg-[var(--bg-elevated)] px-3 py-2 font-mono text-xs text-[var(--fg-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-primary)]/50"
            />
          </label>
        </div>

        <label className="block space-y-1">
          <span className="block font-medium text-[var(--fg-primary)]">对外简介</span>
          <input
            type="text"
            value={serverDraft.description}
            onChange={(e) => setServerDraft((prev) => ({ ...prev, description: e.target.value }))}
            className="w-full rounded-xl bg-[var(--bg-elevated)] px-3 py-2 text-xs text-[var(--fg-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-primary)]/50"
          />
        </label>

        <div className="space-y-1.5">
          <span className="block font-medium text-[var(--fg-primary)]">在 AgentCard 中声明的能力</span>
          <div className="flex flex-wrap gap-1.5">
            {BUILTIN_CAPABILITIES.map((cap) => {
              const active = serverDraft.capabilities.includes(cap);
              return (
                <button
                  key={cap}
                  type="button"
                  onClick={() => toggleServerCapability(cap)}
                  className={`rounded-full px-3 py-1 text-xs font-medium transition-colors cursor-pointer ${
                    active
                      ? "bg-[var(--accent-primary)] text-white"
                      : "bg-[var(--bg-elevated)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                  }`}
                >
                  {capabilityLabels[cap] ?? cap}
                </button>
              );
            })}
          </div>
        </div>

        <div className="space-y-2.5 rounded-xl bg-[var(--bg-sidebar)] p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="space-y-0.5">
              <div className="flex items-center gap-2">
                <ShieldCheck className="size-3.5 text-[var(--accent-primary)]" aria-hidden="true" />
                <span className="font-medium text-[var(--fg-primary)]">入站协作需本机人工批准后再回复</span>
              </div>
              <p className="pl-5 text-[11px] text-[var(--fg-muted)]">
                关闭时对已配对同伴自动只读回复；开启后每次收到外部 A2A 请求都会先在本页弹窗等你点「批准并回复」。
              </p>
            </div>
            <Switch
              checked={serverDraft.inbound_mode === "approve"}
              onCheckedChange={(checked) =>
                setServerDraft((prev) => ({ ...prev, inbound_mode: checked ? "approve" : "auto" }))
              }
            />
          </div>
        </div>

        <div className="space-y-2.5 rounded-xl bg-[var(--bg-sidebar)] p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <KeyRound className="size-3.5 text-[var(--accent-primary)]" aria-hidden="true" />
              <span className="font-medium text-[var(--fg-primary)]">要求入站 Bearer Token / X-API-Key 鉴权</span>
            </div>
            <Switch
              checked={serverDraft.require_auth}
              onCheckedChange={(checked) => setServerDraft((prev) => ({ ...prev, require_auth: checked }))}
            />
          </div>
          {serverDraft.require_auth && (
            <div className="flex flex-wrap items-center justify-between gap-2">
              <code className="min-w-0 flex-1 truncate rounded-lg bg-[var(--bg-surface)] px-2.5 py-1.5 font-mono text-[11px] text-[var(--fg-primary)]">
                {revealedToken || (serverDraft.auth_token_configured ? "••••••••••••••••••••••••" : "开启后自动生成")}
              </code>
              <div className="flex items-center gap-1.5">
                {serverDraft.auth_token_configured && (
                  <Button type="button" size="xs" variant="secondary" onClick={() => void toggleRevealToken()}>
                    {revealedToken ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
                    <span>{revealedToken ? "隐藏" : "查看"}</span>
                  </Button>
                )}
                {revealedToken && (
                  <Button type="button" size="xs" variant="secondary" onClick={() => void copyText("token", revealedToken)}>
                    {copiedKey === "token" ? <Check className="size-3.5 text-[var(--status-ok)]" /> : <Copy className="size-3.5" />}
                    <span>复制</span>
                  </Button>
                )}
                <Button
                  type="button"
                  size="xs"
                  variant="secondary"
                  disabled={savingServer}
                  onClick={() => void saveServerConfig({ regenerate_token: true, require_auth: true }, "已重新生成本机 A2A 鉴权令牌")}
                >
                  重新生成
                </Button>
              </div>
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <div className="space-y-1 text-[11px] text-[var(--fg-muted)]">
            <div className="flex items-center gap-1.5">
              <ShieldCheck className="size-3.5 shrink-0 text-[var(--status-ok)]" aria-hidden="true" />
              <span>安全边界：入站 A2A 请求仅能只读访问共享目录（默认 <code className="font-mono">data/peer_share</code>），不能读写主工作区或执行命令。</span>
            </div>
            {serverDraft.enabled && (!serverDraft.bind_host || serverDraft.bind_host === "127.0.0.1" || serverDraft.bind_host === "localhost") && !serverDraft.public_url && (
              <p className="pl-5 text-[var(--fg-muted)]">
                提示：当前仅监听回环地址（本机多实例可通过 mDNS 自动互见）；如需同局域网其他电脑直连，请以 <code className="font-mono">--host 0.0.0.0</code> 启动。
              </p>
            )}
          </div>
          <Button
            type="button"
            size="xs"
            variant="primary"
            disabled={savingServer}
            onClick={() =>
              void saveServerConfig(
                {
                  enabled: serverDraft.enabled,
                  name: serverDraft.name,
                  description: serverDraft.description,
                  public_url: serverDraft.public_url,
                  require_auth: serverDraft.require_auth,
                  capabilities: serverDraft.capabilities,
                  inbound_mode: serverDraft.inbound_mode ?? "auto",
                },
                "本机 A2A 服务配置已保存并生效"
              )
            }
          >
            {savingServer ? "保存中…" : "保存 A2A 服务配置"}
          </Button>
        </div>
      </section>

      {/* Section 2.4: Shared Directory (data/peer_share) File Manager */}
      <section
        aria-label="对外共享资料夹"
        className="space-y-3 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 text-xs shadow-[var(--shadow-card)]"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <FolderOpen className="size-4 text-[var(--accent-primary)]" aria-hidden="true" />
            <h3 className="text-sm font-semibold text-[var(--fg-primary)]">
              对外共享资料夹（{current?.shared_files?.length ?? 0}）
            </h3>
            {current?.shared_dir && (
              <code className="rounded bg-[var(--bg-sidebar)] px-2 py-0.5 font-mono text-[11px] text-[var(--fg-muted)]">
                {current.shared_dir}
              </code>
            )}
          </div>
          <div>
            <input
              ref={shareInputRef}
              type="file"
              className="hidden"
              onChange={(e) => void handleUploadSharedFile(e)}
            />
            <Button
              type="button"
              size="xs"
              variant="secondary"
              disabled={uploadingShare}
              onClick={() => shareInputRef.current?.click()}
            >
              <Upload className="size-3.5" aria-hidden="true" />
              <span>{uploadingShare ? "上传中…" : "上传共享资料"}</span>
            </Button>
          </div>
        </div>
        <p className="text-[11px] text-[var(--fg-muted)]">
          外部 A2A 同伴发来咨询时，本机仅能只读检索此目录内的资料，绝不会越界读取你的主工作区代码或私密文档（单文件上限 2 MB）。
        </p>
        {current?.shared_files && current.shared_files.length > 0 ? (
          <ul className="divide-y divide-[var(--border-subtle)] rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)]">
            {current.shared_files.map((item) => {
              const kb = item.size_bytes < 1024 ? `${item.size_bytes} B` : `${(item.size_bytes / 1024).toFixed(1)} KB`;
              const removing = deletingShareName === item.name;
              return (
                <li key={item.name} className="flex items-center justify-between gap-3 px-3.5 py-2.5">
                  <div className="flex items-center gap-2 min-w-0">
                    <FileText className="size-3.5 shrink-0 text-[var(--accent-primary)]" aria-hidden="true" />
                    <span className="truncate font-medium text-[var(--fg-primary)]">{item.name}</span>
                    <span className="shrink-0 font-mono text-[10px] text-[var(--fg-muted)]">{kb}</span>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    <span className="font-mono text-[10px] text-[var(--fg-muted)]">
                      {item.updated_at.slice(0, 16).replace("T", " ")}
                    </span>
                    <Button
                      type="button"
                      size="xs"
                      variant="ghost"
                      disabled={removing}
                      className="text-[var(--status-danger)] hover:bg-[var(--status-danger-soft)]"
                      onClick={() => void handleDeleteSharedFile(item.name)}
                    >
                      <Trash2 className="size-3" aria-hidden="true" />
                    </Button>
                  </div>
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="rounded-xl bg-[var(--bg-sidebar)] px-3.5 py-3 text-[var(--fg-muted)]">
            共享目录为空。点击右上角「上传共享资料」放入需要供同伴核对的文档、规范或配置说明。
          </p>
        )}
      </section>

      {/* Section 2.5: Live Inbound & Outbound A2A Collaboration Exchanges */}
      <section
        aria-label="最近 A2A 协作记录"
        className="space-y-3 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 text-xs shadow-[var(--shadow-card)]"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <MessageSquareText className="size-4 text-[var(--accent-primary)]" aria-hidden="true" />
            <h3 className="text-sm font-semibold text-[var(--fg-primary)]">
              最近 A2A 协作记录（{current?.a2a_exchanges?.length ?? 0}）
            </h3>
          </div>
          <Button
            type="button"
            size="xs"
            variant="secondary"
            onClick={() => selectSession(current?.collab_session_id || "peer_collab")}
          >
            <MessageSquareText className="size-3.5" aria-hidden="true" />
            <span>在工作台打开「同伴协作」会话</span>
          </Button>
        </div>
        <p className="text-[11px] text-[var(--fg-muted)]">
          收到外部 A2A 同伴发来的协作请求与本机回复会自动写入左侧工作台置顶的「同伴协作」会话，并同步展示在这里。
        </p>
        {current?.a2a_exchanges && current.a2a_exchanges.length > 0 ? (
          <ul className="space-y-2.5">
            {current.a2a_exchanges.map((ex) => {
              const isInbound = ex.direction === "inbound";
              const statusTone =
                ex.status === "completed"
                  ? "ok"
                  : ex.status === "working"
                  ? "neural"
                  : ex.status === "input-required" || ex.status === "pending_approval"
                  ? "warn"
                  : "danger";
              const statusLabel =
                ex.status === "completed"
                  ? "已回复"
                  : ex.status === "working"
                  ? "处理中"
                  : ex.status === "pending_approval"
                  ? "待本机审批"
                  : ex.status === "input-required"
                  ? "待补充"
                  : "失败";
              return (
                <li
                  key={`${ex.direction}-${ex.exchange_id}`}
                  className="space-y-2 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-3.5"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge tone={isInbound ? "neural" : "neutral"}>
                        <span className="inline-flex items-center gap-1">
                          {isInbound ? <ArrowDownLeft className="size-3" /> : <ArrowUpRight className="size-3" />}
                          {isInbound ? "收到协作" : "发出协作"}
                        </span>
                      </Badge>
                      <span className="font-semibold text-[var(--fg-primary)]">{ex.peer_name}</span>
                      <span className="rounded-md bg-[var(--bg-surface)] px-1.5 py-0.5 text-[10px] text-[var(--fg-secondary)]">
                        {capabilityLabels[ex.capability] ?? ex.capability}
                      </span>
                    </div>
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-[10px] text-[var(--fg-muted)]">
                        {ex.updated_at.slice(0, 19).replace("T", " ")}
                      </span>
                      <Badge tone={statusTone}>{statusLabel}</Badge>
                      {ex.session_id && (
                        <button
                          type="button"
                          onClick={() => selectSession(ex.session_id)}
                          className="text-[11px] font-medium text-[var(--accent-primary)] hover:underline cursor-pointer"
                        >
                          查看对话
                        </button>
                      )}
                    </div>
                  </div>
                  <div className="rounded-lg bg-[var(--bg-surface)] px-3 py-2 text-[var(--fg-primary)]">
                    <span className="mr-1.5 text-[10px] font-semibold text-[var(--fg-muted)]">请求</span>
                    <span className="whitespace-pre-wrap break-words">{ex.instruction}</span>
                  </div>
                  {ex.reply_text && (
                    <div className="rounded-lg bg-[var(--bg-elevated)] px-3 py-2 text-[var(--fg-secondary)]">
                      <span className="mr-1.5 text-[10px] font-semibold text-[var(--fg-muted)]">回复</span>
                      <span className="whitespace-pre-wrap break-words">{ex.reply_text}</span>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        ) : (
          <p className="rounded-xl bg-[var(--bg-sidebar)] px-3.5 py-3 text-[var(--fg-muted)]">
            暂无 A2A 协作记录。当其他同伴向本机发起协作，或本机通过 A2A 请同伴协助时，请求与回复会实时出现在这里。
          </p>
        )}
      </section>

      {/* Section 3: LAN mDNS / Relay Mesh Space (Coexistence) */}
      <section aria-label="局域网与中继共享空间" className="space-y-4">
        {current?.mesh_enabled ? (
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <div className="space-y-2 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 text-xs shadow-[var(--shadow-card)]">
              <div className="flex items-center gap-2 text-sm font-semibold text-[var(--fg-primary)]">
                <Server className="size-4 text-[var(--accent-primary)]" aria-hidden="true" />
                <span>局域网 / 中继本机身份</span>
              </div>
              <dl className="grid grid-cols-[84px_1fr] gap-y-1.5 text-[var(--fg-secondary)]">
                <dt className="text-[var(--fg-muted)]">模式 / 空间</dt>
                <dd className="text-[var(--fg-primary)]">
                  {modeLabels[current.mode || "disabled"] ?? current.mode} · {current.space_name || "office"}
                </dd>
                <dt className="text-[var(--fg-muted)]">显示名称</dt>
                <dd className="text-[var(--fg-primary)]">{current.name || "Human Agent"}</dd>
                <dt className="text-[var(--fg-muted)]">头衔说明</dt>
                <dd>{current.title || "—"}</dd>
                <dt className="text-[var(--fg-muted)]">实例 ID</dt>
                <dd className="break-all font-mono text-[11px]">{current.instance_id || "—"}</dd>
                <dt className="text-[var(--fg-muted)]">已同步脉冲</dt>
                <dd className="tabular-nums">{current.observation_count ?? 0} 条</dd>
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
                <span>共享空间在线同伴（{meshPeers.length}）</span>
              </div>
              {meshPeers.length > 0 ? (
                <ul className="space-y-2">
                  {meshPeers.map((peer) => (
                    <li key={peer.peer_id} className="space-y-1 rounded-xl bg-[var(--bg-sidebar)] p-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-[var(--fg-primary)]">{peer.name}</span>
                        <span className="font-mono text-[10px] text-[var(--fg-muted)]">{peer.peer_id.slice(0, 12)}</span>
                      </div>
                      {peer.title && <p className="text-[var(--fg-secondary)]">{peer.title}</p>}
                      <ReputationList items={peer.reputation} />
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="py-4 text-[var(--fg-muted)]">
                  {current.connected ? "同房间暂未发现其他局域网/中继同伴。" : "等待局域网/中继连接恢复后自动发现同伴。"}
                </p>
              )}
            </div>
          </div>
        ) : (
          <div className="space-y-2 rounded-2xl border border-dashed border-[var(--border-strong)] bg-[var(--bg-sidebar)] p-4 text-xs leading-relaxed text-[var(--fg-secondary)]">
            <div className="font-semibold text-[var(--fg-primary)]">局域网 mDNS / 房间中继共存说明</div>
            <p>
              上述 A2A 双向协作已可直接使用、无需重启。如还需在同办公室 Wi-Fi 下零配置“余光旁观”同伴实操脉冲，可在桌面设置或 <code className="font-mono">.env</code> 中补充 <code className="font-mono">HUMAN_AGENT_SPACE_MODE=lan</code>（或 <code className="font-mono">relay</code>）并重启，两边同伴将自动汇聚到同一张人脉突触图谱。
            </p>
          </div>
        )}

        <ArchiveReceiptCard job={nightlySleep?.peer_archive} />
      </section>
    </div>
  );
}
