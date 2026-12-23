import { Suspense, lazy, useEffect, useState } from "react";
import { MotionConfig } from "motion/react";
import { AlertCircle, X } from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { BrandLogo } from "@/components/ui/BrandLogo";
import { TooltipProvider } from "@/components/ui/primitives";
import { ToastViewport } from "@/components/ui/ToastViewport";
import { Sidebar } from "@/components/layout/Sidebar";
import { TopBar } from "@/components/layout/TopBar";
import { CommandPalette } from "@/components/layout/CommandPalette";
import { ChatWorkspace } from "@/components/chat/ChatWorkspace";
import { DesktopRuntimeGate } from "@/components/desktop/RuntimeSettings";
import { isDesktopRuntime, readDesktopApprovalLink } from "@/lib/desktop";

const NeuronsPage = lazy(() =>
  import("@/components/neurons/NeuronsPage").then((m) => ({
    default: m.NeuronsPage,
  }))
);

const SettingsPage = lazy(() =>
  import("@/components/settings/SettingsPage").then((m) => ({ default: m.SettingsPage }))
);

function Workbench({ onOpenRuntimeSettings }: { onOpenRuntimeSettings?: () => void }) {
  const connectSSE = useNeuralStore((s) => s.connectSSE);
  const offlineModel = useNeuralStore((s) => s.llmProvider.startsWith("local-heuristic"));
  const activePage = useNeuralStore((s) => s.activePage);
  const leftSidebarOpen = useNeuralStore((s) => s.leftSidebarOpen);
  const errorBanner = useNeuralStore((s) => s.errorBanner);
  const clearError = useNeuralStore((s) => s.clearError);

  const setActivePage = useNeuralStore((s) => s.setActivePage);
  const openSettingsTab = useNeuralStore((s) => s.openSettingsTab);
  const setLeftSidebarOpen = useNeuralStore((s) => s.setLeftSidebarOpen);
  const setRightInspectorOpen = useNeuralStore((s) => s.setRightInspectorOpen);
  const setCommandPaletteOpen = useNeuralStore((s) => s.setCommandPaletteOpen);
  const startNewSession = useNeuralStore((s) => s.startNewSession);
  const selectSession = useNeuralStore((s) => s.selectSession);
  const [approvalTarget, setApprovalTarget] = useState(() => readDesktopApprovalLink());

  useEffect(() => {
    if (!isDesktopRuntime()) return;
    const followApproval = (event: Event) => {
      const fields = (event as CustomEvent<{ session_id?: unknown; approval_id?: unknown }>).detail;
      const link = readDesktopApprovalLink(fields);
      if (!link) return;
      setApprovalTarget(link);
      if (link.sessionId) selectSession(link.sessionId);
      else setActivePage("chat");
    };
    window.addEventListener("ha-desktop-approval", followApproval);
    return () => window.removeEventListener("ha-desktop-approval", followApproval);
  }, [selectSession, setActivePage]);

  useEffect(() => {
    const disconnect = connectSSE();
    return disconnect;
  }, [connectSSE]);

  useEffect(() => {
    const onPopState = () => {
      const query = new URLSearchParams(window.location.search);
      const rawView = query.get("view");
      const page = rawView === "neurons" || rawView === "settings" ? rawView : "chat";
      const rawTab = query.get("tab");
      const settingsTab =
        rawTab === "agents" || rawTab === "mcp" || rawTab === "skills" || rawTab === "schedules" ||
        rawTab === "memory" || rawTab === "im" || rawTab === "peers" || rawTab === "api"
          ? rawTab
          : "api";
      const node = query.get("node");
      const session = query.get("session");
      useNeuralStore.setState((state) => ({
        activePage: page,
        settingsTab: page === "settings" ? settingsTab : state.settingsTab,
        selectedNeuronId: page === "neurons" ? node : state.selectedNeuronId,
      }));
      if (session && session !== useNeuralStore.getState().activeSessionId) {
        selectSession(session);
      }
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, [selectSession]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey)) return;
      const key = e.key.toLowerCase();
      if (key === "k") {
        e.preventDefault();
        setCommandPaletteOpen(true);
      } else if (key === "b") {
        e.preventDefault();
        setLeftSidebarOpen((v) => !v);
      } else if (key === "i") {
        e.preventDefault();
        setRightInspectorOpen((v) => !v);
      } else if (key === "1") {
        e.preventDefault();
        setActivePage("chat");
      } else if (key === "2") {
        e.preventDefault();
        setActivePage("neurons");
      } else if (key === "3") {
        e.preventDefault();
        openSettingsTab("agents");
      } else if (e.key === ",") {
        e.preventDefault();
        setActivePage("settings");
      } else if (key === "n" && e.shiftKey) {
        e.preventDefault();
        startNewSession();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    openSettingsTab,
    setActivePage,
    setCommandPaletteOpen,
    setLeftSidebarOpen,
    setRightInspectorOpen,
    startNewSession,
  ]);

  return (
      <div className="relative flex h-screen w-screen overflow-hidden bg-[var(--bg-app)] text-[var(--fg-primary)]">
        {leftSidebarOpen && (
          <>
            <div className="hidden lg:flex h-full shrink-0">
              <Sidebar />
            </div>
            <div className="fixed inset-0 z-40 flex lg:hidden">
              <div
                className="fixed inset-0 bg-black/45 backdrop-blur-[1px]"
                onClick={() => setLeftSidebarOpen(false)}
                aria-hidden="true"
              />
              <div className="relative z-10 flex h-full shadow-2xl">
                <Sidebar />
              </div>
            </div>
          </>
        )}

        <div className="flex min-w-0 flex-1 flex-col">
          <TopBar onOpenRuntimeSettings={onOpenRuntimeSettings} />

          {errorBanner && (
            <div className="flex items-center justify-between gap-2 border-b border-[var(--status-danger)]/30 bg-[var(--status-danger-soft)] px-4 py-2 text-xs text-[var(--status-danger)]">
              <span className="flex items-center gap-2">
                <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                <span>{errorBanner}</span>
              </span>
              <button
                type="button"
                onClick={clearError}
                className="rounded p-0.5 hover:bg-black/5 cursor-pointer"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          )}

          {activePage === "chat" ? (
            <ChatWorkspace
              approvalTarget={approvalTarget}
              onApprovalFocused={() => setApprovalTarget(null)}
              onConnectModel={offlineModel ? onOpenRuntimeSettings : undefined}
            />
          ) : (
            <Suspense
              fallback={
                <div className="flex flex-1 items-center justify-center gap-2.5 text-xs text-[var(--fg-muted)]">
                  <BrandLogo state="thinking" size={24} />
                  <span>正在加载…</span>
                </div>
              }
            >
              {activePage === "settings" ? (
                <SettingsPage />
              ) : (
                <NeuronsPage />
              )}
            </Suspense>
          )}
        </div>

        <CommandPalette />
        <ToastViewport />
      </div>
  );
}

export function App() {
  return (
    <MotionConfig reducedMotion="user">
      <TooltipProvider>
        {isDesktopRuntime() ? (
          <DesktopRuntimeGate>
            {(openSettings) => <Workbench onOpenRuntimeSettings={openSettings} />}
          </DesktopRuntimeGate>
        ) : (
          <Workbench />
        )}
      </TooltipProvider>
    </MotionConfig>
  );
}
