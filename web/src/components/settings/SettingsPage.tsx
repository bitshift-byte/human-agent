import { useEffect, useState } from "react";
import {
  BellOff,
  BellRing,
  BookOpen,
  Bot,
  Clock,
  Eye,
  EyeOff,
  KeyRound,
  Loader2,
  MessageSquare,
  Moon,
  Network,
  Puzzle,
  RefreshCw,
  Server,
  ShieldCheck,
} from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { BrandLogo } from "@/components/ui/BrandLogo";
import { fetchJson, type SettingsTab, useNeuralStore } from "@/store/useNeuralStore";
import { OrgansManagementPanel } from "@/components/organs/OrgansPage";
import { SkillsPanel } from "@/components/organs/SkillsPanel";
import { McpServersPanel } from "@/components/organs/McpServersPanel";
import { SchedulesPanel } from "@/components/organs/SchedulesPanel";
import { MemoryMarkdownPanel } from "@/components/organs/MemoryMarkdownPanel";
import { ImGatewayPanel } from "@/components/organs/ImGatewayPanel";
import type {
  SystemAgentPolicySetting,
  SystemConnectionTestResult,
  SystemProviderSetting,
  SystemSettingsSnapshot,
} from "@/types/neural";
import { cn } from "@/lib/utils";

const CORE_NAV_ITEMS: Array<{ id: SettingsTab; label: string; Icon: typeof KeyRound }> = [
  { id: "api", label: "API 密钥与模型", Icon: KeyRound },
  { id: "agents", label: "专员管理", Icon: Bot },
];

const EXTENSION_NAV_ITEMS: Array<{ id: SettingsTab; label: string; Icon: typeof KeyRound }> = [
  { id: "skills", label: "外部技能 (SKILL)", Icon: Puzzle },
  { id: "mcp", label: "MCP 工具服务", Icon: Server },
  { id: "schedules", label: "定时任务", Icon: Clock },
  { id: "memory", label: "记忆与维护", Icon: BookOpen },
  { id: "im", label: "IM 网关与通知", Icon: MessageSquare },
];

const MODEL_PRESETS = [
  { label: "智谱 GLM-4-Plus", base_url: "https://open.bigmodel.cn/api/paas/v4", model: "glm-4-plus" },
  { label: "DeepSeek-V3", base_url: "https://api.deepseek.com/v1", model: "deepseek-chat" },
  { label: "OpenAI GPT-4o-mini", base_url: "https://api.openai.com/v1", model: "gpt-4o-mini" },
  { label: "本地 Ollama", base_url: "http://127.0.0.1:11434/v1", model: "qwen2.5:14b" },
];

interface ProviderDraft {
  model: string;
  base_url: string;
  api_key: string;
  clear_api_key: boolean;
}

export function SettingsPage() {
  const tab = useNeuralStore((s) => s.settingsTab);
  const setTab = useNeuralStore((s) => s.setSettingsTab);
  const setActivePage = useNeuralStore((s) => s.setActivePage);

  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [saveToast, setSaveToast] = useState("");
  const [skillsRefreshKey, setSkillsRefreshKey] = useState(0);

  const [snapshot, setSnapshot] = useState<SystemSettingsSnapshot | null>(null);
  const [providerDrafts, setProviderDrafts] = useState<Record<string, ProviderDraft>>({});
  const [revealedKeys, setRevealedKeys] = useState<Record<string, boolean>>({});
  const [testResults, setTestResults] = useState<Record<string, SystemConnectionTestResult | "testing">>({});
  const [policyDraft, setPolicyDraft] = useState<SystemAgentPolicySetting>({
    sandbox: "auto",
    worktree_backend: "auto",
    auto_spawn: "auto",
    spinal_guard_enforced: true,
    trial_promotion_threshold: 2,
    skills_dirs: "",
  });

  const refreshState = useNeuralStore((s) => s.refreshState);
  const registeredOrgans = useNeuralStore((s) => s.registeredOrgans);
  const focusDndMode = useNeuralStore((s) => s.focusDndMode);
  const deferredYellow = useNeuralStore((s) => s.deferredYellow);
  const toggleDnd = useNeuralStore((s) => s.toggleDnd);
  const isSleeping = useNeuralStore((s) => s.isSleeping);
  const runSleepCycle = useNeuralStore((s) => s.runSleepCycle);

  const readyOrgansCount = registeredOrgans.filter((o) => o.available !== false).length;

  function hydrateSettings(data: SystemSettingsSnapshot) {
    setSnapshot(data);
    setPolicyDraft(data.agent_policy);
    const nextDrafts: Record<string, ProviderDraft> = {};
    for (const p of data.providers) {
      nextDrafts[p.provider_id] = {
        model: p.model,
        base_url: p.base_url,
        api_key: "",
        clear_api_key: false,
      };
    }
    setProviderDrafts(nextDrafts);
  }

  async function loadAll() {
    setLoading(true);
    setError("");
    try {
      const sysRes = await fetchJson<SystemSettingsSnapshot>("/api/settings/system");
      hydrateSettings(sysRes);
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取系统设置失败。");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadAll();
  }, []);

  function updateProvider(providerId: string, patch: Partial<ProviderDraft>) {
    setProviderDrafts((prev) => ({
      ...prev,
      [providerId]: {
        ...(prev[providerId] ?? { model: "", base_url: "", api_key: "", clear_api_key: false }),
        ...patch,
      },
    }));
  }

  async function handleTestConnection(provider: SystemProviderSetting) {
    const draft = providerDrafts[provider.provider_id];
    setTestResults((prev) => ({ ...prev, [provider.provider_id]: "testing" }));
    setError("");
    try {
      const res = await fetchJson<SystemConnectionTestResult>("/api/settings/test-connection", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider_id: provider.provider_id,
          base_url: draft?.base_url ?? provider.base_url,
          api_key: draft?.api_key.trim() ? draft.api_key.trim() : undefined,
        }),
      });
      setTestResults((prev) => ({ ...prev, [provider.provider_id]: res }));
    } catch (err) {
      setTestResults((prev) => ({
        ...prev,
        [provider.provider_id]: {
          ok: false,
          latency_ms: 0,
          status_code: null,
          detail: err instanceof Error ? err.message : "连接检测失败",
        },
      }));
    }
  }

  async function handleSaveAll() {
    if (saving || !snapshot) return;
    setSaving(true);
    setError("");
    setSaveToast("");
    try {
      const providersPayload = snapshot.providers.filter((p) => {
        if (!snapshot.desktop_mode || p.provider_id !== "primary") return true;
        const draft = providerDrafts[p.provider_id];
        return draft && (
          draft.clear_api_key || Boolean(draft.api_key.trim()) ||
          draft.model.trim() !== p.model || draft.base_url.trim() !== p.base_url
        );
      }).map((p) => {
        const d = providerDrafts[p.provider_id];
        return {
          provider_id: p.provider_id,
          model: d?.model ?? p.model,
          base_url: d?.base_url ?? p.base_url,
          ...(d?.clear_api_key ? { clear_api_key: true } : {}),
          ...(d?.api_key.trim() ? { api_key: d.api_key.trim() } : {}),
        };
      });
      const updated = await fetchJson<SystemSettingsSnapshot>("/api/settings/system", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          providers: providersPayload,
          agent_policy: {
            sandbox: policyDraft.sandbox,
            worktree_backend: policyDraft.worktree_backend,
            auto_spawn: policyDraft.auto_spawn,
            skills_dirs: policyDraft.skills_dirs,
          },
        }),
      });
      hydrateSettings(updated);
      setSkillsRefreshKey((k) => k + 1);
      await refreshState();
      setSaveToast(updated.restart_required ? "设置已保存（桌面端需重启生效）" : "设置已保存并热加载生效");
      window.setTimeout(() => setSaveToast(""), 3200);
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存系统设置失败。");
    } finally {
      setSaving(false);
    }
  }

  const primaryProvider = snapshot?.providers.find((p) => p.provider_id === "primary");
  const primaryDraft = providerDrafts["primary"];
  const showSaveFooter = tab === "api" || tab === "agents" || tab === "skills";

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <main className="flex-1 overflow-y-auto px-5 py-6 sm:px-8">
        <div className="mx-auto flex w-full max-w-7xl flex-col gap-6 lg:flex-row lg:gap-8">
          {/* Left Settings Category Nav */}
          <nav aria-label="设置分类" className="flex shrink-0 flex-col gap-4 lg:w-56">
            <div className="space-y-1">
              <div className="hidden px-3 pb-1 text-[11px] font-medium text-[var(--fg-muted)] lg:block">
                核心配置
              </div>
              <div className="flex flex-row flex-wrap gap-1.5 lg:flex-col">
                {CORE_NAV_ITEMS.map(({ id, label, Icon }) => {
                  const selected = tab === id;
                  return (
                    <button
                      key={id}
                      type="button"
                      aria-selected={selected}
                      onClick={() => setTab(id)}
                      className={cn(
                        "flex items-center justify-between gap-2 rounded-lg px-3.5 py-2.5 text-left text-[13px] font-medium transition-colors duration-150 cursor-pointer lg:w-full",
                        selected
                          ? "border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-[var(--shadow-card)]"
                          : "border border-transparent text-[var(--fg-secondary)] hover:bg-[var(--bg-sidebar)] hover:text-[var(--fg-primary)]"
                      )}
                    >
                      <span className="flex items-center gap-2.5">
                        <Icon
                          className={cn("size-4 shrink-0", selected && "text-[var(--accent-primary)]")}
                          aria-hidden="true"
                        />
                        <span>{label}</span>
                      </span>
                      {id === "agents" && registeredOrgans.length > 0 && (
                        <span className="font-mono text-[11px] tabular-nums text-[var(--fg-muted)]">
                          {readyOrgansCount}/{registeredOrgans.length}
                        </span>
                      )}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="space-y-1 lg:border-t lg:border-[var(--border-subtle)] lg:pt-3">
              <div className="hidden px-3 pb-1 text-[11px] font-medium text-[var(--fg-muted)] lg:block">
                能力扩展与运行
              </div>
              <div className="flex flex-row flex-wrap gap-1.5 lg:flex-col">
                {EXTENSION_NAV_ITEMS.map(({ id, label, Icon }) => {
                  const selected = tab === id;
                  return (
                    <button
                      key={id}
                      type="button"
                      aria-selected={selected}
                      onClick={() => setTab(id)}
                      className={cn(
                        "flex items-center justify-between gap-2 rounded-lg px-3.5 py-2.5 text-left text-[13px] font-medium transition-colors duration-150 cursor-pointer lg:w-full",
                        selected
                          ? "border border-[var(--border-subtle)] bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-[var(--shadow-card)]"
                          : "border border-transparent text-[var(--fg-secondary)] hover:bg-[var(--bg-sidebar)] hover:text-[var(--fg-primary)]"
                      )}
                    >
                      <span className="flex items-center gap-2.5">
                        <Icon
                          className={cn("size-4 shrink-0", selected && "text-[var(--accent-primary)]")}
                          aria-hidden="true"
                        />
                        <span>{label}</span>
                      </span>
                      {id === "im" && focusDndMode && (
                        <span
                          className="h-2 w-2 shrink-0 rounded-full bg-[var(--accent-primary)]"
                          title="免打扰已开启"
                        />
                      )}
                    </button>
                  );
                })}
              </div>
            </div>
          </nav>

          {/* Right Config Panels */}
          <div className="min-w-0 flex-1 space-y-5">
            {error && (
              <p role="alert" className="rounded-xl border border-[var(--status-danger)]/30 bg-[var(--status-danger-soft)] px-4 py-3 text-sm text-[var(--status-danger-ink)]">
                {error}
              </p>
            )}

            {loading && tab === "api" ? (
              <div className="flex items-center gap-2.5 py-12 text-sm text-[var(--fg-secondary)]">
                <BrandLogo state="thinking" size={22} />
                <span>正在读取系统设置…</span>
              </div>
            ) : (
              <>
                {/* Panel 1: API 密钥与模型 */}
                {tab === "api" && snapshot && (
                  <section aria-label="API 密钥与模型" className="space-y-5">
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div className="space-y-1">
                        <h2 className="font-serif text-[26px] font-medium tracking-[-0.015em] text-[var(--fg-primary)]">
                          API 密钥与模型路由
                        </h2>
                        <p className="text-[13px] text-[var(--fg-secondary)]">
                          {snapshot.desktop_mode
                            ? "主模型密钥保存在系统凭据库中。更改模型后，请重启桌面应用。"
                            : "密钥仅保存在本地受保护配置文件中，用于驱动 Supervisor 大脑与各 ReAct 专员器官。"}
                        </p>
                      </div>
                      <Button type="button" size="xs" variant="secondary" onClick={() => void loadAll()}>
                        <RefreshCw className="size-3.5" aria-hidden="true" />
                        <span>刷新状态</span>
                      </Button>
                    </div>

                    {/* Model Routing Quick Summary & Presets */}
                    <div className="space-y-3 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
                      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                        <div className="space-y-1.5">
                          <label htmlFor="supervisor-model-input" className="block text-xs font-semibold text-[var(--fg-primary)]">
                            Supervisor 大脑默认模型
                          </label>
                          <input
                            id="supervisor-model-input"
                            type="text"
                            value={primaryDraft?.model ?? ""}
                            onChange={(e) => updateProvider("primary", { model: e.target.value })}
                            placeholder="例如 glm-4-plus / gpt-4o-mini"
                            className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 font-mono text-[13px] text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                          />
                        </div>
                        <div className="space-y-1.5">
                          <span className="block text-xs font-semibold text-[var(--fg-primary)]">当前生效大脑驱动</span>
                          <div className="flex min-h-[38px] items-center rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 font-mono text-xs text-[var(--fg-secondary)]">
                            <span className="truncate">{snapshot.active_provider || "未连接网关（启发式回退）"}</span>
                          </div>
                        </div>
                      </div>

                      <div className="flex flex-wrap items-center gap-2 border-t border-[var(--border-subtle)] pt-3">
                        <span className="text-xs text-[var(--fg-muted)]">快速套用网关模板：</span>
                        {MODEL_PRESETS.map((preset) => (
                          <button
                            key={preset.label}
                            type="button"
                            onClick={() =>
                              updateProvider("primary", {
                                base_url: preset.base_url,
                                model: preset.model,
                              })
                            }
                            className="rounded-full border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1 text-xs font-medium text-[var(--fg-secondary)] transition-colors hover:border-[var(--accent-primary)] hover:text-[var(--fg-primary)] cursor-pointer"
                          >
                            {preset.label}
                          </button>
                        ))}
                      </div>
                    </div>

                    {/* Provider API Keys */}
                    <div className="divide-y divide-[var(--border-subtle)] overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]">
                      {snapshot.providers.map((provider) => {
                        const draft = providerDrafts[provider.provider_id] ?? {
                          model: provider.model,
                          base_url: provider.base_url,
                          api_key: "",
                          clear_api_key: false,
                        };
                        const revealed = Boolean(revealedKeys[provider.provider_id]);
                        const testState = testResults[provider.provider_id];
                        const isConfigured = provider.api_key_configured && !draft.clear_api_key;
                        const canTest = Boolean((draft.base_url || primaryProvider?.base_url || "").trim());

                        return (
                          <div
                            key={provider.provider_id}
                            className={cn(
                              "space-y-3.5 p-5",
                              !isConfigured && provider.provider_id !== "primary" && "bg-[var(--bg-sidebar)]/55"
                            )}
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="space-y-0.5">
                                <div className="flex flex-wrap items-center gap-2">
                                  <span
                                    className={cn(
                                      "size-2.5 rounded-full",
                                      testState && testState !== "testing"
                                        ? testState.ok
                                          ? "bg-[var(--status-ok)]"
                                          : "bg-[var(--status-danger)]"
                                        : isConfigured
                                        ? "bg-[var(--status-ok)]"
                                        : "bg-[var(--border-strong)]"
                                    )}
                                  />
                                  <h3 className="text-[15px] font-semibold text-[var(--fg-primary)]">
                                    {provider.label}
                                  </h3>
                                  {testState === "testing" ? (
                                    <Badge tone="warn">检测中…</Badge>
                                  ) : testState ? (
                                    <Badge tone={testState.ok ? "ok" : "danger"}>{testState.detail}</Badge>
                                  ) : isConfigured ? (
                                    <Badge tone="ok">已配置</Badge>
                                  ) : (
                                    <Badge tone="neutral">
                                      {provider.supports_empty_fallback ? "跟随主网关 / 未单独配置" : "未配置"}
                                    </Badge>
                                  )}
                                </div>
                                <p className="text-xs text-[var(--fg-secondary)]">{provider.description}</p>
                              </div>

                              <div className="flex items-center gap-2">
                                {isConfigured && (
                                  <Button
                                    type="button"
                                    size="xs"
                                    variant="ghost"
                                    className="text-[var(--status-danger)] hover:bg-[var(--status-danger-soft)]"
                                    onClick={() => updateProvider(provider.provider_id, { clear_api_key: true, api_key: "" })}
                                  >
                                    清除密钥
                                  </Button>
                                )}
                                <Button
                                  type="button"
                                  size="xs"
                                  variant="secondary"
                                  disabled={!canTest || testState === "testing"}
                                  onClick={() => void handleTestConnection(provider)}
                                >
                                  {testState === "testing" ? (
                                    <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
                                  ) : null}
                                  <span>测试连通性</span>
                                </Button>
                              </div>
                            </div>

                            <div className="grid grid-cols-1 gap-3.5 md:grid-cols-3">
                              <div className="space-y-1">
                                <label
                                  htmlFor={`key-${provider.provider_id}`}
                                  className="block text-xs font-medium text-[var(--fg-secondary)]"
                                >
                                  API Key
                                </label>
                                <div className="flex items-center gap-1.5">
                                  <input
                                    id={`key-${provider.provider_id}`}
                                    type={revealed ? "text" : "password"}
                                    value={draft.api_key}
                                    onChange={(e) =>
                                      updateProvider(provider.provider_id, {
                                        api_key: e.target.value,
                                        clear_api_key: false,
                                      })
                                    }
                                    placeholder={
                                      draft.clear_api_key
                                        ? "保存后将清除现有密钥"
                                        : provider.api_key_configured
                                        ? `已配置 (${provider.api_key_masked})，留空保持不变`
                                        : "粘贴 sk-..."
                                    }
                                    className="min-w-0 flex-1 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1.5 font-mono text-xs text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
                                  />
                                  <button
                                    type="button"
                                    aria-label={revealed ? "隐藏密钥" : "显示密钥"}
                                    onClick={() =>
                                      setRevealedKeys((prev) => ({
                                        ...prev,
                                        [provider.provider_id]: !revealed,
                                      }))
                                    }
                                    className="inline-flex size-8 shrink-0 items-center justify-center rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] cursor-pointer"
                                  >
                                    {revealed ? (
                                      <EyeOff className="size-4" aria-hidden="true" />
                                    ) : (
                                      <Eye className="size-4" aria-hidden="true" />
                                    )}
                                  </button>
                                </div>
                              </div>

                              <div className="space-y-1">
                                <label
                                  htmlFor={`url-${provider.provider_id}`}
                                  className="block text-xs font-medium text-[var(--fg-secondary)]"
                                >
                                  Base URL
                                </label>
                                <input
                                  id={`url-${provider.provider_id}`}
                                  type="text"
                                  value={draft.base_url}
                                  onChange={(e) => updateProvider(provider.provider_id, { base_url: e.target.value })}
                                  placeholder={provider.supports_empty_fallback ? "留空则继承主网关地址" : "https://api.openai.com/v1"}
                                  className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1.5 font-mono text-xs text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
                                />
                              </div>

                              <div className="space-y-1">
                                <label
                                  htmlFor={`model-${provider.provider_id}`}
                                  className="block text-xs font-medium text-[var(--fg-secondary)]"
                                >
                                  模型名称
                                </label>
                                <input
                                  id={`model-${provider.provider_id}`}
                                  type="text"
                                  value={draft.model}
                                  onChange={(e) => updateProvider(provider.provider_id, { model: e.target.value })}
                                  placeholder={provider.supports_empty_fallback ? "留空则继承主模型" : "gpt-4o-mini"}
                                  className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1.5 font-mono text-xs text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
                                />
                              </div>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </section>
                )}

                {/* Panel 2: 专员管理 */}
                {tab === "agents" && (
                  <section aria-label="专员管理" className="space-y-6">
                    <div className="space-y-1">
                      <h2 className="font-serif text-[26px] font-medium tracking-[-0.015em] text-[var(--fg-primary)]">
                        专员管理与隔离策略
                      </h2>
                      <p className="text-[13px] text-[var(--fg-secondary)]">
                        统一管理内置与自定义专员的生命周期、权限与触发规则，并设置全局沙箱与工作区隔离策略。
                      </p>
                    </div>

                    <OrgansManagementPanel />

                    <div className="space-y-3 pt-2">
                      <h3 className="font-serif text-[19px] font-medium tracking-[-0.01em] text-[var(--fg-primary)]">
                        全局策略与隔离配置
                      </h3>

                      <div className="divide-y divide-[var(--border-subtle)] overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]">
                        <div className="flex flex-wrap items-center justify-between gap-4 p-5">
                          <div className="space-y-0.5">
                            <div className="flex items-center gap-2">
                              <ShieldCheck className="size-4 text-[var(--status-ok)]" aria-hidden="true" />
                              <span className="text-sm font-semibold text-[var(--fg-primary)]">Spinal Guard 危险工单拦截</span>
                            </div>
                            <p className="text-xs text-[var(--fg-secondary)]">
                              自动拦截高风险删除、强制推送、外部网络调用及越界路径写入，需经人工确认后放行。
                            </p>
                          </div>
                          <Badge tone="ok">强制保护已开启</Badge>
                        </div>

                        <div className="flex flex-wrap items-center justify-between gap-4 p-5">
                          <div className="space-y-0.5">
                            <label htmlFor="policy-sandbox" className="block text-sm font-semibold text-[var(--fg-primary)]">
                              命令执行沙箱模式
                            </label>
                            <p className="text-xs text-[var(--fg-secondary)]">
                              控制专员终端命令（测试、构建脚本）的隔离环境选择策略。
                            </p>
                          </div>
                          <select
                            id="policy-sandbox"
                            value={policyDraft.sandbox}
                            onChange={(e) => setPolicyDraft((p) => ({ ...p, sandbox: e.target.value }))}
                            className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 font-mono text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                          >
                            <option value="auto">auto（自动选择最佳隔离）</option>
                            <option value="native">native（原生受限沙箱）</option>
                            <option value="docker">docker（容器隔离）</option>
                          </select>
                        </div>

                        <div className="flex flex-wrap items-center justify-between gap-4 p-5">
                          <div className="space-y-0.5">
                            <label htmlFor="policy-worktree" className="block text-sm font-semibold text-[var(--fg-primary)]">
                              默认代码工作区隔离模式
                            </label>
                            <p className="text-xs text-[var(--fg-secondary)]">
                              代码修改类工单默认在独立工作树执行，验收合并后再进入主分支。
                            </p>
                          </div>
                          <select
                            id="policy-worktree"
                            value={policyDraft.worktree_backend}
                            onChange={(e) => setPolicyDraft((p) => ({ ...p, worktree_backend: e.target.value }))}
                            className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 font-mono text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                          >
                            <option value="auto">auto（优先 Git Worktree）</option>
                            <option value="git">git（Git Worktree）</option>
                            <option value="snapshot">snapshot（目录快照隔离）</option>
                          </select>
                        </div>

                        <div className="flex flex-wrap items-center justify-between gap-4 p-5">
                          <div className="space-y-0.5">
                            <label htmlFor="policy-autospawn" className="block text-sm font-semibold text-[var(--fg-primary)]">
                              能力缺口自动孵化专员
                            </label>
                            <p className="text-xs text-[var(--fg-secondary)]">
                              当连续遇到现有专员未覆盖的场景时，由大脑提出并进入试用观察期。
                            </p>
                          </div>
                          <select
                            id="policy-autospawn"
                            value={policyDraft.auto_spawn}
                            onChange={(e) => setPolicyDraft((p) => ({ ...p, auto_spawn: e.target.value }))}
                            className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 font-mono text-xs text-[var(--fg-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                          >
                            <option value="auto">auto（允许按缺口自动孵化）</option>
                            <option value="off">off（仅使用手动/内置专员）</option>
                          </select>
                        </div>

                        <div className="flex flex-wrap items-center justify-between gap-4 p-5">
                          <div className="space-y-0.5">
                            <span className="text-sm font-semibold text-[var(--fg-primary)]">试用专员自动转正门槛</span>
                            <p className="text-xs text-[var(--fg-secondary)]">
                              新创建的专员累计通过指定次数客观验收后自动晋升为正式专员。
                            </p>
                          </div>
                          <span className="rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1.5 font-mono text-xs tabular-nums text-[var(--fg-primary)]">
                            {policyDraft.trial_promotion_threshold} 次验收
                          </span>
                        </div>
                      </div>
                    </div>
                  </section>
                )}

                {/* Panel 3: 外部技能 (SKILL) */}
                {tab === "skills" && (
                  <section aria-label="外部技能设置" className="space-y-5">
                    <div className="space-y-1">
                      <h2 className="font-serif text-[26px] font-medium tracking-[-0.015em] text-[var(--fg-primary)]">
                        外部技能 (SKILL.md)
                      </h2>
                      <p className="text-[13px] text-[var(--fg-secondary)]">
                        配置技能扫描根目录、查看开放技能详情，并支持将技能一键导入为独立专员。
                      </p>
                    </div>

                    <div className="space-y-3 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
                      <div className="space-y-1">
                        <label htmlFor="custom-skills-dirs" className="block text-xs font-semibold text-[var(--fg-primary)]">
                          自定义额外扫描目录（HUMAN_AGENT_SKILLS_DIRS，多个路径用冒号或逗号分隔）
                        </label>
                        <input
                          id="custom-skills-dirs"
                          type="text"
                          value={policyDraft.skills_dirs}
                          onChange={(e) => setPolicyDraft((p) => ({ ...p, skills_dirs: e.target.value }))}
                          placeholder="例如 /Users/you/team-skills（修改后点击底部「保存设置」生效）"
                          className="w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-2 font-mono text-xs text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
                        />
                      </div>
                      <p className="text-xs text-[var(--fg-muted)]">
                        内置默认扫描：<code className="font-mono">.agents/skills/</code>、<code className="font-mono">.human-agent/skills/</code>、<code className="font-mono">~/.agents/skills/</code>
                      </p>
                    </div>

                    <SkillsPanel key={skillsRefreshKey} onImported={() => void refreshState()} />
                  </section>
                )}

                {/* Panel 4: MCP 工具服务 */}
                {tab === "mcp" && (
                  <section aria-label="MCP 工具服务设置" className="space-y-5">
                    <div className="space-y-1">
                      <h2 className="font-serif text-[26px] font-medium tracking-[-0.015em] text-[var(--fg-primary)]">
                        MCP 工具服务
                      </h2>
                      <p className="text-[13px] text-[var(--fg-secondary)]">
                        管理并探测本地 stdio 与远程 HTTP/SSE MCP 服务，控制工具权限与只读免审批白名单。
                      </p>
                    </div>

                    <McpServersPanel />
                  </section>
                )}

                {/* Panel 5: 定时任务 */}
                {tab === "schedules" && (
                  <section aria-label="定时任务设置" className="space-y-5">
                    <div className="space-y-1">
                      <h2 className="font-serif text-[26px] font-medium tracking-[-0.015em] text-[var(--fg-primary)]">
                        定时任务 (Cron)
                      </h2>
                      <p className="text-[13px] text-[var(--fg-secondary)]">
                        配置周期性自动巡检与后台定时作业，查看执行记录、下次触发时间及暂停/恢复状态。
                      </p>
                    </div>

                    <SchedulesPanel />
                  </section>
                )}

                {/* Panel 6: 记忆与维护 */}
                {tab === "memory" && (
                  <section aria-label="记忆与维护" className="space-y-5">
                    <div className="space-y-1">
                      <h2 className="font-serif text-[26px] font-medium tracking-[-0.015em] text-[var(--fg-primary)]">
                        记忆文件与整理维护
                      </h2>
                      <p className="text-[13px] text-[var(--fg-secondary)]">
                        触发睡眠记忆复盘提炼长期经验，并直接编辑与同步本地 Markdown 长期记忆文档。
                      </p>
                    </div>

                    {/* Sleep Consolidation Action Card */}
                    <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
                      <div className="flex items-start gap-3">
                        <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-[var(--bg-sidebar)] text-[var(--accent-primary)]">
                          <Moon className="size-4.5" aria-hidden="true" />
                        </span>
                        <div className="space-y-0.5">
                          <div className="text-sm font-semibold text-[var(--fg-primary)]">睡眠整理与权重修剪</div>
                          <p className="text-xs text-[var(--fg-secondary)]">
                            从近期对话和任务验收结果中提炼长期工作习惯，加固常用记忆并清理失效连线。
                          </p>
                        </div>
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <Button
                          type="button"
                          size="sm"
                          variant="ghost"
                          onClick={() => setActivePage("neurons")}
                        >
                          <Network className="size-3.5" aria-hidden="true" />
                          <span>查看记忆与图谱</span>
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="primary"
                          disabled={isSleeping}
                          onClick={() => void runSleepCycle()}
                        >
                          {isSleeping ? (
                            <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
                          ) : (
                            <Moon className="size-3.5" aria-hidden="true" />
                          )}
                          <span>{isSleeping ? "正在整理..." : "立即整理记忆"}</span>
                        </Button>
                      </div>
                    </div>

                    <MemoryMarkdownPanel />
                  </section>
                )}

                {/* Panel 7: IM 网关与通知 */}
                {tab === "im" && (
                  <section aria-label="IM 网关与通知" className="space-y-5">
                    <div className="space-y-1">
                      <h2 className="font-serif text-[26px] font-medium tracking-[-0.015em] text-[var(--fg-primary)]">
                        IM 网关与通知偏好
                      </h2>
                      <p className="text-[13px] text-[var(--fg-secondary)]">
                        管理桌面专注免打扰模式，并配置飞书 / Telegram 消息通道凭证与连通性测试。
                      </p>
                    </div>

                    {/* Global DND Setting */}
                    <div className="flex flex-wrap items-center justify-between gap-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-5 shadow-[var(--shadow-card)]">
                      <div className="flex items-start gap-3">
                        <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-[var(--bg-sidebar)] text-[var(--accent-primary)]">
                          {focusDndMode ? <BellOff className="size-4.5" /> : <BellRing className="size-4.5" />}
                        </span>
                        <div className="space-y-0.5">
                          <div className="flex items-center gap-2">
                            <span className="text-sm font-semibold text-[var(--fg-primary)]">专注免打扰模式 (DND)</span>
                            {focusDndMode && deferredYellow.length > 0 && (
                              <Badge tone="warn">已暂存 {deferredYellow.length} 条通知</Badge>
                            )}
                          </div>
                          <p className="text-xs text-[var(--fg-secondary)]">
                            开启后后台任务完成通知先暂存不弹窗，高风险人工审批仍会实时保留在工作台。
                          </p>
                        </div>
                      </div>
                      <Button
                        type="button"
                        size="sm"
                        variant={focusDndMode ? "neural" : "secondary"}
                        onClick={() => void toggleDnd()}
                      >
                        {focusDndMode ? "免打扰中（点击关闭）" : "开启免打扰"}
                      </Button>
                    </div>

                    <ImGatewayPanel />
                  </section>
                )}
              </>
            )}
          </div>
        </div>
      </main>

      {/* Bottom-Right Save Bar for system config tabs */}
      {showSaveFooter && (
        <footer className="flex shrink-0 items-center justify-end gap-3 border-t border-[var(--border-subtle)] bg-[var(--bg-app)] px-6 py-3.5 sm:px-8">
          {saveToast && (
            <span
              role="status"
              className="rounded-full bg-[var(--status-ok-soft)] px-3.5 py-1 text-xs font-medium text-[var(--status-ok-ink)]"
            >
              {saveToast}
            </span>
          )}
          <button
            type="button"
            disabled={loading || saving || !snapshot}
            onClick={() => void handleSaveAll()}
            className="inline-flex h-9 items-center justify-center gap-2 rounded-lg bg-[var(--accent-tertiary)] px-5 text-[13px] font-medium text-white transition-opacity duration-150 hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-45 dark:text-[#003641] cursor-pointer"
          >
            {saving && <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />}
            <span>保存设置</span>
          </button>
        </footer>
      )}
    </div>
  );
}
