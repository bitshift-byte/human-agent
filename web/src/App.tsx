import { Suspense, lazy, useEffect, useState } from "react";
import { MotionConfig } from "motion/react";
import * as Dialog from "@radix-ui/react-dialog";
import { AlertCircle, X } from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { BrandLogo } from "@/components/ui/BrandLogo";
import { TooltipProvider } from "@/components/ui/primitives";
import { ToastViewport } from "@/components/ui/ToastViewport";
import { Dock, MobileTabBar } from "@/components/layout/Dock";
import { Sidebar } from "@/components/layout/Sidebar";
import { TopBar } from "@/components/layout/TopBar";
import { CommandPalette } from "@/components/layout/CommandPalette";
import { ChatWorkspace } from "@/components/chat/ChatWorkspace";
import { DesktopRuntimeGate } from "@/components/desktop/RuntimeSettings";
import { DESKTOP_QUERY, useMediaQuery } from "@/lib/useMediaQuery";
import { isDesktopRuntime, readDesktopApprovalLink } from "@/lib/desktop";

const loadNeuronsPage = () => import("@/components/neurons/NeuronsPage").then((m) => ({ default: m.NeuronsPage }));
const NeuronsPage = lazy(loadNeuronsPage);

const loadSettingsPage = () => import("@/components/settings/SettingsPage").then((m) => ({ default: m.SettingsPage }));
const SettingsPage = lazy(loadSettingsPage);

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
  const desktop = useMediaQuery(DESKTOP_QUERY);
  const showSidebar = activePage === "chat" && leftSidebarOpen;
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

  // Fetch the other pages once the chat has settled, so opening them does not flash a loading screen.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      void loadNeuronsPage().catch(() => {});
      void loadSettingsPage().catch(() => {});
    }, 1500);
    return () => window.clearTimeout(timer);
  }, []);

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
        if (activePage === "chat") setLeftSidebarOpen((v) => !v);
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
    activePage,
    openSettingsTab,
    setActivePage,
    setCommandPaletteOpen,
    setLeftSidebarOpen,
    setRightInspectorOpen,
    startNewSession,
  ]);

  const header = (
    <>
      <TopBar onOpenRuntimeSettings={onOpenRuntimeSettings} />
      {errorBanner && (
        <div
          role="alert"
          className="relative z-20 mx-4 mb-2 flex items-center justify-between gap-2 rounded-xl bg-[var(--status-danger-soft)] px-4 py-2.5 text-[13px] text-[var(--status-danger-ink)]"
        >
          <span className="flex min-w-0 items-center gap-2">
            <AlertCircle className="size-4 shrink-0" aria-hidden="true" />
            <span className="[overflow-wrap:anywhere]">{errorBanner}</span>
          </span>
          <button
            type="button"
            aria-label="关闭错误提示"
            onClick={clearError}
            className="grid size-7 shrink-0 cursor-pointer place-items-center rounded-full hover:bg-[var(--bg-hover)]"
          >
            <X className="size-4" />
          </button>
        </div>
      )}
    </>
  );

  return (
    <div className="relative flex h-dvh w-screen flex-col overflow-hidden bg-[var(--bg-app)] text-[var(--fg-primary)]">
      <div className="flex min-h-0 flex-1">
        <Dock onOpenRuntimeSettings={onOpenRuntimeSettings} />
        {desktop && showSidebar && <Sidebar />}
        <Dialog.Root open={!desktop && showSidebar} onOpenChange={setLeftSidebarOpen}>
          <Dialog.Portal>
            <Dialog.Overlay className="fixed inset-0 z-40 bg-black/45" />
            <Dialog.Content
              aria-describedby={undefined}
              tabIndex={-1}
              onOpenAutoFocus={(e) => {
                // Focusing the filter field would raise the on-screen keyboard on touch devices.
                e.preventDefault();
                (e.currentTarget as HTMLElement | null)?.focus();
              }}
              className="fixed inset-y-0 left-0 z-40 flex h-dvh shadow-2xl focus:outline-none"
            >
              <Dialog.Title className="sr-only">对话列表</Dialog.Title>
              <Sidebar />
            </Dialog.Content>
          </Dialog.Portal>
        </Dialog.Root>

        <div className="flex min-w-0 flex-1 flex-col">
          {activePage === "chat" ? (
            <ChatWorkspace
              header={header}
              approvalTarget={approvalTarget}
              onApprovalFocused={() => setApprovalTarget(null)}
              onConnectModel={offlineModel ? onOpenRuntimeSettings : undefined}
            />
          ) : (
            <>
              {header}
              <Suspense
                fallback={
                  <div className="flex flex-1 items-center justify-center gap-2.5 text-xs text-[var(--fg-muted)]">
                    <BrandLogo state="thinking" size={24} />
                    <span>正在加载…</span>
                  </div>
                }
              >
                {activePage === "settings" ? <SettingsPage /> : <NeuronsPage />}
              </Suspense>
            </>
          )}
        </div>
      </div>
      <MobileTabBar />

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
