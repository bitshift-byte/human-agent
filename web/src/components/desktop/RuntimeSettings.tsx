import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { ArrowRight, Bell, Check, FolderOpen, X } from "lucide-react";
import { Button } from "@/components/ui/primitives";
import { BrandLogo } from "@/components/ui/BrandLogo";
import { invokeDesktop } from "@/lib/desktop";
import { fetchJson } from "@/store/useNeuralStore";

interface RuntimeSettings {
  configured: boolean;
  base_url: string;
  model: string;
  workspace: string;
  sandbox: string;
  peer_mode: string;
  relay_url: string;
  room_code_configured: boolean;
  api_key_configured: boolean;
  api_key_masked: string;
}

type DraftSettings = Pick<RuntimeSettings, "base_url" | "model" | "workspace" | "sandbox" | "peer_mode" | "relay_url">;

const FIELD_CLASS = "min-h-10 w-full min-w-0 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-app)] px-3 py-2 text-sm text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus-visible:outline-2 focus-visible:outline-[var(--accent-neural)]";

function messageFrom(error: unknown, fallback: string) {
  if (error instanceof Error) return error.message;
  return typeof error === "string" ? error : fallback;
}

function RuntimeSettingsForm({
  initial,
  firstRun,
  onApplied,
}: {
  initial: RuntimeSettings;
  firstRun: boolean;
  onApplied: (settings: RuntimeSettings) => void;
}) {
  const initialModel = initial.model || "gpt-4o-mini";
  const [draft, setDraft] = useState<DraftSettings>({
    base_url: initial.base_url || "https://api.openai.com/v1",
    model: initialModel,
    workspace: initial.workspace,
    sandbox: initial.sandbox || "auto",
    peer_mode: initial.peer_mode || "lan",
    relay_url: initial.relay_url,
  });
  const [step, setStep] = useState<"model" | "workspace" | "deferred">("model");
  const [keyInput, setKeyInput] = useState("");
  const [clearKey, setClearKey] = useState(false);
  const [roomCode, setRoomCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState("");
  const [notification, setNotification] = useState("");
  const [choosing, setChoosing] = useState(false);
  const [asking, setAsking] = useState(false);
  const saveModel = step !== "deferred" && (
    draft.base_url.trim() !== initial.base_url || draft.model.trim() !== initialModel ||
    Boolean(keyInput.trim()) || clearKey
  );

  function change<Field extends keyof DraftSettings>(field: Field, value: DraftSettings[Field]) {
    setDraft((previous) => ({ ...previous, [field]: value }));
  }

  async function restart() {
    setError("");
    setBusy(true);
    try {
      await invokeDesktop("desktop_restart");
    } catch (failure) {
      setError(messageFrom(failure, "重新启动失败。保存的设置会在下次启动时生效。"));
    } finally {
      setBusy(false);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || saved) return;
    if (firstRun && step === "model") {
      setStep("workspace");
      return;
    }
    setError("");
    setBusy(true);
    try {
      const { base_url, model, ...workspaceSettings } = draft;
      const updated = await fetchJson<RuntimeSettings & { restart_required: boolean }>("/api/settings/runtime", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          ...workspaceSettings,
          ...(saveModel ? {
            base_url: base_url.trim(),
            model: model.trim(),
            ...(keyInput.trim() ? { api_key: keyInput.trim() } : {}),
            ...(clearKey ? { clear_api_key: true } : {}),
          } : {}),
          ...(draft.peer_mode === "relay" && roomCode.trim() ? { room_code: roomCode.trim() } : {}),
        }),
      });
      setKeyInput("");
      setRoomCode("");
      if (updated.restart_required) {
        setSaved(true);
        await restart();
      } else {
        onApplied(updated);
      }
    } catch (failure) {
      setError(messageFrom(failure, "保存设置失败。"));
    } finally {
      setBusy(false);
    }
  }

  async function pickWorkspace() {
    setError("");
    setChoosing(true);
    try {
      const path = await invokeDesktop("desktop_pick_workspace");
      if (path) change("workspace", path);
    } catch (failure) {
      setError(messageFrom(failure, "无法打开目录选择器。"));
    } finally {
      setChoosing(false);
    }
  }

  async function requestNotifications() {
    setAsking(true);
    try {
      const permitted = await invokeDesktop("desktop_request_notifications");
      setNotification(permitted ? "已允许系统通知。" : "通知未获授权，可在系统设置中修改。");
    } catch {
      setNotification("无法获取通知权限，请检查系统设置。");
    } finally {
      setAsking(false);
    }
  }

  if (saved) {
    return (
      <div className="space-y-4 py-2">
        <p role="status" className="flex items-center gap-2 text-sm text-[var(--fg-primary)]">
          <Check aria-hidden className="size-4 text-[var(--status-ok)]" />
          设置已保存，重启后生效。
        </p>
        {error && <p role="alert" className="text-sm text-[var(--status-danger)]">{error}</p>}
        <Button type="button" variant="primary" disabled={busy} onClick={() => void restart()}>
          {busy ? "正在重启…" : "重启应用"}
        </Button>
      </div>
    );
  }

  return (
    <form onSubmit={(event) => void submit(event)} className="space-y-5">
      {firstRun && (
        <ol aria-label="设置进度" className="flex flex-wrap gap-x-5 gap-y-1 border-b border-[var(--border-subtle)] pb-4 text-xs">
          <li aria-current={step === "model" ? "step" : undefined} className={step === "model" ? "font-semibold" : "text-[var(--fg-muted)]"}>模型连接（可选）</li>
          <li aria-current={step !== "model" ? "step" : undefined} className={step !== "model" ? "font-semibold" : "text-[var(--fg-muted)]"}>工作区与协作</li>
        </ol>
      )}

      {(!firstRun || step === "model") && (
        <fieldset disabled={busy} className="space-y-3">
          <legend className="sr-only">模型连接</legend>
          <label className="block space-y-1.5 text-xs font-medium">
            <span>模型服务地址</span>
            <input className={FIELD_CLASS} type="url" required value={draft.base_url} spellCheck={false} onChange={(event) => change("base_url", event.target.value)} />
          </label>
          <div className="flex justify-start">
            <Button type="button" size="xs" onClick={() => {
              const local = "http://127.0.0.1:11434/v1";
              change("base_url", local);
              if (draft.base_url !== local) change("model", "");
              setKeyInput("");
              if (initial.base_url !== local && initial.api_key_configured) setClearKey(true);
            }}>
              使用本地 Ollama
            </Button>
          </div>
          <label className="block space-y-1.5 text-xs font-medium">
            <span>模型名称</span>
            <input className={FIELD_CLASS} required value={draft.model} spellCheck={false} onChange={(event) => change("model", event.target.value)} placeholder="填写模型服务中的名称" />
          </label>
          <label className="block space-y-1.5 text-xs font-medium">
            <span>API 密钥</span>
            <input className={FIELD_CLASS} type="password" autoComplete="off" value={keyInput} placeholder={initial.api_key_configured && !clearKey ? initial.api_key_masked || "••••••••" : "本地 Ollama 可留空"} onChange={(event) => {
              setKeyInput(event.target.value);
              setClearKey(false);
            }} />
          </label>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-xs text-[var(--fg-secondary)]">
              {initial.api_key_configured ? clearKey ? "保存后清除密钥。" : "已保存到系统凭据库，留空时保留。" : "设置的密钥保存在系统凭据库中。"}
            </p>
            {initial.api_key_configured && (
              <Button type="button" size="xs" variant="ghost" onClick={() => {
                setClearKey((previous) => !previous);
                setKeyInput("");
              }}>
                {clearKey ? "保留密钥" : "清除已保存密钥"}
              </Button>
            )}
          </div>
        </fieldset>
      )}

      {(!firstRun || step !== "model") && (
        <fieldset disabled={busy} className="space-y-4">
          <legend className="sr-only">工作区与协作</legend>
          {firstRun && !initial.model && !saveModel && (
            <p className="text-xs leading-relaxed text-[var(--fg-secondary)]">
              将以本地离线模式启动。之后可在右上角「桌面设置」中连接模型。
            </p>
          )}
          <div>
            <label className="mb-1.5 block text-xs font-medium" htmlFor="runtime-workspace">工作区文件夹</label>
            <div className="flex flex-wrap items-center gap-2 sm:flex-nowrap">
              <input id="runtime-workspace" className={FIELD_CLASS} required value={draft.workspace} spellCheck={false} onChange={(event) => change("workspace", event.target.value)} />
              <Button type="button" onClick={() => void pickWorkspace()} disabled={choosing} className="h-10 shrink-0">
                <FolderOpen aria-hidden className="size-4" />
                选择文件夹
              </Button>
            </div>
          </div>
          <label className="block space-y-1.5 text-xs font-medium">
            <span>协作模式</span>
            <select className={FIELD_CLASS} value={draft.peer_mode} onChange={(event) => change("peer_mode", event.target.value)}>
              <option value="lan">局域网发现</option>
              <option value="disabled">关闭协作</option>
              <option value="relay">房间中继</option>
            </select>
          </label>
          {draft.peer_mode === "relay" && (
            <div className="grid gap-3 sm:grid-cols-2">
              <label className="block space-y-1.5 text-xs font-medium">
                <span>中继地址</span>
                <input className={FIELD_CLASS} type="url" value={draft.relay_url} required spellCheck={false} onChange={(event) => change("relay_url", event.target.value)} placeholder="wss://…" />
              </label>
              <label className="block space-y-1.5 text-xs font-medium">
                <span>房间码</span>
                <input className={FIELD_CLASS} type="password" autoComplete="off" value={roomCode} required={!initial.room_code_configured} onChange={(event) => setRoomCode(event.target.value)} placeholder={initial.room_code_configured ? "已配置，留空保留" : "输入房间码"} />
              </label>
            </div>
          )}
          <details className="rounded-xl border border-[var(--border-subtle)] px-3 py-2.5" open={firstRun ? undefined : true}>
            <summary className="cursor-pointer text-xs font-medium">命令隔离与通知</summary>
            <label className="mt-3 block space-y-1.5 text-xs font-medium">
              <span>命令隔离</span>
              <select className={FIELD_CLASS} value={draft.sandbox} onChange={(event) => change("sandbox", event.target.value)}>
                <option value="auto">自动选择</option>
                <option value="native">系统原生</option>
                <option value="microvm">Python 微沙箱</option>
                <option value="docker">Docker 兼容</option>
              </select>
            </label>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <Button type="button" size="xs" disabled={asking} onClick={() => void requestNotifications()}>
                <Bell aria-hidden className="size-3.5" />
                允许审批通知
              </Button>
              {notification && <p role="status" className="text-xs text-[var(--fg-secondary)]">{notification}</p>}
            </div>
          </details>
        </fieldset>
      )}

      {error && <p role="alert" className="text-sm text-[var(--status-danger)]">{error}</p>}
      <div className="flex flex-wrap items-center justify-end gap-2 border-t border-[var(--border-subtle)] pt-4">
        {firstRun && step === "model" && (
          <Button type="button" variant="secondary" onClick={() => {
            setKeyInput("");
            setClearKey(false);
            setStep("deferred");
          }}>稍后设置</Button>
        )}
        {firstRun && step !== "model" && (
          <Button type="button" disabled={busy || choosing} variant="ghost" onClick={() => {
            setError("");
            setStep("model");
          }}>返回</Button>
        )}
        <Button type="submit" variant="primary" disabled={busy || choosing}>
          {busy ? "正在保存…" : firstRun && step === "model" ? "下一步" : firstRun ? "保存并启动" : "保存并重启"}
          {firstRun && step === "model" && <ArrowRight aria-hidden className="size-4" />}
        </Button>
      </div>
    </form>
  );
}

export function DesktopRuntimeGate({ children }: { children: (openSettings: () => void) => ReactNode }) {
  const [settings, setSettings] = useState<RuntimeSettings | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const deadline = window.setTimeout(() => controller.abort("timeout"), 8000);
    setLoadError("");
    void fetchJson<RuntimeSettings>("/api/settings/runtime", { signal: controller.signal }).then(
      (response) => { if (!controller.signal.aborted) setSettings(response); },
      (error: unknown) => {
        if (controller.signal.reason === "timeout") setLoadError("连接桌面服务超时。");
        else if (!controller.signal.aborted) setLoadError(messageFrom(error, "无法读取桌面设置。"));
      },
    ).finally(() => window.clearTimeout(deadline));
    return () => {
      controller.abort();
      window.clearTimeout(deadline);
    };
  }, [attempt]);

  function applySettings(updated: RuntimeSettings) {
    setSettings(updated);
    setSettingsOpen(false);
  }

  if (!settings || !settings.configured) {
    return (
      <main className="flex min-h-screen items-start justify-center overflow-auto bg-[var(--bg-app)] px-4 py-8 text-[var(--fg-primary)] sm:items-center sm:px-8">
        <div className="grid w-full max-w-3xl overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-sm sm:grid-cols-[0.77fr_1.23fr]">
          <header className="flex flex-col justify-between gap-6 border-b border-[var(--border-subtle)] bg-[var(--bg-sidebar)] p-5 sm:border-b-0 sm:border-r sm:p-8">
            <div className="flex items-center gap-2 text-sm font-semibold">
              <BrandLogo state="idle" size={24} />
              Human Agent
            </div>
            <div className="space-y-3">
              <h1 className="max-w-[10em] font-serif text-[28px] font-medium tracking-[-0.02em] sm:text-[32px]">设置桌面工作台</h1>
              <p className="max-w-[22em] text-sm leading-relaxed text-[var(--fg-secondary)]">
                选择专员可以使用的工作区文件夹。模型可以稍后再设置。
              </p>
            </div>
          </header>
          <section aria-label="首次设置" className="min-w-0 p-5 sm:p-8">
            {settings ? (
              <RuntimeSettingsForm initial={settings} firstRun onApplied={applySettings} />
            ) : loadError ? (
              <div className="space-y-4">
                <p role="alert" className="text-sm text-[var(--status-danger)]">{loadError}</p>
                <Button type="button" onClick={() => setAttempt((previous) => previous + 1)}>重新连接</Button>
              </div>
            ) : (
              <p role="status" className="flex items-center gap-2.5 py-4 text-sm text-[var(--fg-secondary)]">
                <BrandLogo state="thinking" size={22} />
                正在读取桌面设置…
              </p>
            )}
          </section>
        </div>
      </main>
    );
  }

  return (
    <>
      {children(() => setSettingsOpen(true))}
      <Dialog.Root open={settingsOpen} onOpenChange={setSettingsOpen}>
        <Dialog.Portal>
          <Dialog.Overlay className="fixed inset-0 z-50 bg-black/50" />
          <Dialog.Content className="fixed left-1/2 top-1/2 z-50 flex max-h-[90dvh] w-[min(94vw,36rem)] -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-xl">
            <div className="flex items-start justify-between gap-3 border-b border-[var(--border-subtle)] px-5 py-4 sm:px-6">
              <div className="space-y-1">
                <Dialog.Title className="text-base font-semibold">桌面设置</Dialog.Title>
                <Dialog.Description className="text-xs text-[var(--fg-secondary)]">管理模型连接、工作区与协作方式。</Dialog.Description>
              </div>
              <Dialog.Close asChild>
                <Button type="button" variant="ghost" size="icon" aria-label="关闭桌面设置">
                  <X aria-hidden className="size-4" />
                </Button>
              </Dialog.Close>
            </div>
            <div className="overflow-auto px-5 py-4 sm:px-6">
              <RuntimeSettingsForm initial={settings} firstRun={false} onApplied={applySettings} />
            </div>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </>
  );
}
