import { Suspense, lazy, useEffect } from "react";
import { AlertCircle, Loader2, X } from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { TooltipProvider } from "@/components/ui/primitives";
import { Sidebar } from "@/components/layout/Sidebar";
import { TopBar } from "@/components/layout/TopBar";
import { CommandPalette } from "@/components/layout/CommandPalette";
import { ChatWorkspace } from "@/components/chat/ChatWorkspace";

const NeuronsPage = lazy(() =>
  import("@/components/neurons/NeuronsPage").then((m) => ({
    default: m.NeuronsPage,
  }))
);

export function App() {
  const connectSSE = useNeuralStore((s) => s.connectSSE);
  const activePage = useNeuralStore((s) => s.activePage);
  const leftSidebarOpen = useNeuralStore((s) => s.leftSidebarOpen);
  const errorBanner = useNeuralStore((s) => s.errorBanner);
  const clearError = useNeuralStore((s) => s.clearError);

  const setActivePage = useNeuralStore((s) => s.setActivePage);
  const setLeftSidebarOpen = useNeuralStore((s) => s.setLeftSidebarOpen);
  const setRightInspectorOpen = useNeuralStore((s) => s.setRightInspectorOpen);
  const setCommandPaletteOpen = useNeuralStore((s) => s.setCommandPaletteOpen);
  const startNewSession = useNeuralStore((s) => s.startNewSession);

  useEffect(() => {
    const disconnect = connectSSE();
    return disconnect;
  }, [connectSSE]);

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
      } else if (key === "n" && e.shiftKey) {
        e.preventDefault();
        startNewSession();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [
    setActivePage,
    setCommandPaletteOpen,
    setLeftSidebarOpen,
    setRightInspectorOpen,
    startNewSession,
  ]);

  return (
    <TooltipProvider>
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
          <TopBar />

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
            <ChatWorkspace />
          ) : (
            <Suspense
              fallback={
                <div className="flex flex-1 items-center justify-center gap-2 text-xs text-[var(--fg-muted)]">
                  <Loader2 className="h-4 w-4 animate-spin text-[var(--accent-neural)]" />
                  <span>正在加载记忆图谱...</span>
                </div>
              }
            >
              <NeuronsPage />
            </Suspense>
          )}
        </div>

        <CommandPalette />
      </div>
    </TooltipProvider>
  );
}
