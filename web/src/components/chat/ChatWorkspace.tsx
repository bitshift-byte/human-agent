import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { motion } from "motion/react";
import * as Dialog from "@radix-ui/react-dialog";
import { Panel, PanelGroup, PanelResizeHandle } from "react-resizable-panels";
import {
  ArrowDown,
  ArrowRight,
  Bot,
  Brain,
  ChevronUp,
  FileText,
  GitMerge,
  Loader2,
  Radar,
  Sparkles,
} from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { TurnItem } from "@/components/chat/TurnItem";
import { Composer } from "@/components/chat/Composer";
import { ProactiveWorkspace } from "@/components/chat/ProactiveWorkspace";
import { RightInspector } from "@/components/chat/RightInspector";
import { ProprioceptionModal } from "@/components/collab/ProprioceptionModal";
import { Button } from "@/components/ui/primitives";
import { BrandLogo } from "@/components/ui/BrandLogo";
import { focusApprovalCard, type DesktopApprovalLink } from "@/lib/desktop";
import { formatModelLabel } from "@/lib/utils";

const STARTER_PROMPTS = [
  {
    title: "整理项目周报",
    prompt: "帮我整理一份本周项目的研发进展周报。",
    hint: "汇集近期工作记录，按偏好生成结构化文档",
    Icon: FileText,
    tone: "text-[var(--accent-tertiary)] bg-[var(--accent-tertiary-soft)]",
  },
  {
    title: "记住工作习惯",
    prompt: "记住：以后所有周报统一用四段式，单独增加「风险与阻塞」一栏。",
    hint: "一句话沉淀偏好，后续任务自动遵守",
    Icon: Sparkles,
    tone: "text-[var(--accent-primary)] bg-[var(--accent-neural-soft)]",
  },
  {
    title: "多专员接力改代码",
    prompt: "让 Claude Code 实现改动，再用 Codex 补单测并在隔离工作树里验证通过。",
    hint: "独立分支开发与测试，审阅 Diff 后合并",
    Icon: GitMerge,
    tone: "text-[var(--status-ok)] bg-[var(--status-ok-soft)]",
  },
];

const DESKTOP_INSPECTOR_QUERY = "(min-width: 64rem)";

function subscribeDesktopInspector(onChange: () => void) {
  const media = window.matchMedia(DESKTOP_INSPECTOR_QUERY);
  media.addEventListener("change", onChange);
  return () => media.removeEventListener("change", onChange);
}

function getDesktopInspector() {
  return window.matchMedia(DESKTOP_INSPECTOR_QUERY).matches;
}

function getInspectorToggle() {
  return document.querySelector<HTMLElement>("[data-right-inspector-trigger]");
}

export function ChatWorkspace({
  approvalTarget,
  onApprovalFocused,
  onConnectModel,
}: {
  approvalTarget?: DesktopApprovalLink | null;
  onApprovalFocused?: () => void;
  onConnectModel?: () => void;
}) {
  const turns = useNeuralStore((s) => s.turns);
  const sessionReady = useNeuralStore((s) => s.sessionReady);
  const activeSession = useNeuralStore((s) => s.activeSession);
  const activeSessionId = useNeuralStore((s) => s.activeSessionId);
  const historyBefore = useNeuralStore((s) => s.historyBefore);
  const loadingHistory = useNeuralStore((s) => s.loadingHistory);
  const storageError = useNeuralStore((s) => s.storageError);
  const tasksById = useNeuralStore((s) => s.tasksById);
  const rightInspectorOpen = useNeuralStore((s) => s.rightInspectorOpen);
  const setRightInspectorOpen = useNeuralStore((s) => s.setRightInspectorOpen);
  const setRightPanelTab = useNeuralStore((s) => s.setRightPanelTab);
  const sendMessage = useNeuralStore((s) => s.sendMessage);
  const loadOlderHistory = useNeuralStore((s) => s.loadOlderHistory);
  const setActivePage = useNeuralStore((s) => s.setActivePage);
  const openSettingsTab = useNeuralStore((s) => s.openSettingsTab);
  const neuronsCount = useNeuralStore((s) => s.neurons.length);
  const registeredOrgans = useNeuralStore((s) => s.registeredOrgans);
  const llmProvider = useNeuralStore((s) => s.llmProvider);
  const proactiveMode = useNeuralStore((s) => s.proactiveSummary.mode);
  const desktopInspector = useSyncExternalStore(subscribeDesktopInspector, getDesktopInspector);
  const desktopInspectorOpen = desktopInspector && rightInspectorOpen;

  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const contentRef = useRef<HTMLDivElement | null>(null);
  const prependHeightRef = useRef<number | null>(null);
  const isNearBottomRef = useRef(true);
  const prevTurnsCountRef = useRef(turns.length);
  const drawerReturnFocus = useRef<HTMLElement | null>(null);
  const approvalJump = useRef<string | null>(null);
  const [showJumpBottom, setShowJumpBottom] = useState(false);

  const lastVisibleTurn = turns[turns.length - 1];
  const readyOrgansCount = registeredOrgans.filter((o) => o.available !== false).length;
  const modelInfo = formatModelLabel(llmProvider);

  const handleScroll = useCallback(() => {
    const el = scrollerRef.current;
    if (!el) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    const near = distance <= 96;
    isNearBottomRef.current = near;
    setShowJumpBottom(!near && el.scrollHeight > el.clientHeight + 160);
  }, []);

  const scrollToBottom = useCallback((smooth = false) => {
    const el = scrollerRef.current;
    if (!el) return;
    if (smooth) {
      el.scrollTo({ top: el.scrollHeight, behavior: "smooth" });
    } else {
      el.scrollTop = el.scrollHeight;
    }
    isNearBottomRef.current = true;
    setShowJumpBottom(false);
  }, []);

  useLayoutEffect(() => {
    const scroller = scrollerRef.current;
    if (!scroller || prependHeightRef.current === null) return;
    scroller.scrollTop += scroller.scrollHeight - prependHeightRef.current;
    prependHeightRef.current = null;
  }, [turns.length]);

  useEffect(() => {
    isNearBottomRef.current = true;
    setShowJumpBottom(false);
    requestAnimationFrame(() => scrollToBottom(false));
  }, [activeSessionId, scrollToBottom]);

  useEffect(() => {
    const content = contentRef.current;
    const scroller = scrollerRef.current;
    if (!content || !scroller || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => {
      if (prependHeightRef.current === null && isNearBottomRef.current) {
        scroller.scrollTop = scroller.scrollHeight;
      }
    });
    observer.observe(content);
    return () => observer.disconnect();
  }, [activeSessionId]);

  useEffect(() => {
    if (prependHeightRef.current !== null) return;
    const addedNewTurn = turns.length > prevTurnsCountRef.current;
    prevTurnsCountRef.current = turns.length;

    if (addedNewTurn && lastVisibleTurn?.pending) {
      scrollToBottom(true);
      return;
    }
    if (isNearBottomRef.current) {
      scrollToBottom(false);
    }
  }, [
    turns.length,
    lastVisibleTurn?.pending,
    lastVisibleTurn?.replyText,
    lastVisibleTurn?.streamingText,
    lastVisibleTurn?.streamingThinking,
    lastVisibleTurn?.extraReplies?.length,
    lastVisibleTurn?.tasks?.length,
    lastVisibleTurn?.approvals?.length,
    scrollToBottom,
  ]);

  useEffect(() => {
    if (!sessionReady || !approvalTarget || (approvalTarget.sessionId && approvalTarget.sessionId !== activeSessionId)) return;
    const frame = requestAnimationFrame(() => {
      if (focusApprovalCard(approvalTarget.approvalId)) onApprovalFocused?.();
    });
    return () => cancelAnimationFrame(frame);
  }, [activeSessionId, approvalTarget, onApprovalFocused, sessionReady, turns]);

  const handleLoadOlder = async () => {
    prependHeightRef.current = scrollerRef.current?.scrollHeight ?? null;
    await loadOlderHistory();
  };

  const closeInspector = () => {
    setRightInspectorOpen(false);
    if (desktopInspector) {
      getInspectorToggle()?.focus({ preventScroll: true });
    }
  };

  const handleApprovalJump = (approvalId: string) => {
    if (desktopInspector) {
      focusApprovalCard(approvalId);
    } else {
      approvalJump.current = approvalId;
      setRightInspectorOpen(false);
    }
  };

  const restoreDrawerFocus = (event: Event) => {
    event.preventDefault();
    const approvalId = approvalJump.current;
    const trigger = drawerReturnFocus.current;
    approvalJump.current = null;
    drawerReturnFocus.current = null;
    requestAnimationFrame(() => {
      if (approvalId && focusApprovalCard(approvalId)) return;
      (trigger?.isConnected ? trigger : getInspectorToggle())?.focus({ preventScroll: true });
    });
  };

  const missingSession = sessionReady && Boolean(activeSessionId) && !activeSession;
  const proactiveLabel =
    proactiveMode === "active"
      ? "主动思考"
      : proactiveMode === "off"
      ? "感知已关"
      : "仅观察";

  return (
    <div className="relative flex flex-1 min-h-0 overflow-hidden">
      <PanelGroup direction="horizontal" className="flex-1 min-h-0">
        <Panel id="chat" order={1} defaultSize={desktopInspectorOpen ? 64 : 100} minSize={48}>
          <div className="relative flex h-full flex-col justify-between min-w-0">
            {sessionReady && !missingSession && (
              <ProactiveWorkspace
                key={activeSessionId ?? "workspace"}
                sessionId={activeSessionId}
                focusApprovalId={approvalTarget && (!approvalTarget.sessionId || approvalTarget.sessionId === activeSessionId)
                  ? approvalTarget.approvalId : undefined}
                onApprovalFocused={onApprovalFocused}
              />
            )}
            <div
              ref={scrollerRef}
              onScroll={handleScroll}
              className={turns.length === 0 ? "ambient-hero-glow flex-1 overflow-y-auto px-5 py-6 sm:px-8" : "flex-1 overflow-y-auto px-5 py-6 sm:px-8"}
            >
              <div ref={contentRef} className="mx-auto max-w-3xl">
                {storageError && (
                  <div className="mb-4 rounded-xl border border-[var(--status-danger)]/30 bg-[var(--status-danger-soft)] px-3.5 py-2.5 text-xs text-[var(--status-danger-ink)]">
                    {storageError}
                  </div>
                )}

                {missingSession ? (
                  <div className="py-16 text-center text-sm text-[var(--fg-muted)]">
                    找不到这段对话，请从左侧选择历史记录或开启新对话。
                  </div>
                ) : !sessionReady && turns.length === 0 ? (
                  <div className="flex items-center justify-center gap-2.5 py-20 text-xs text-[var(--fg-muted)]">
                    <BrandLogo state="thinking" size={24} />
                    <span>正在读取对话记录...</span>
                  </div>
                ) : turns.length === 0 ? (
                  <motion.div
                    initial={{ opacity: 0, y: 12 }}
                    animate={{ opacity: 1, y: 0 }}
                    transition={{ duration: 0.32, ease: "easeOut" }}
                    className="py-10 sm:py-16 space-y-8"
                  >
                    <div className="space-y-4">
                      <BrandLogo state="idle" size={44} label="Human Agent" />
                      <div className="space-y-2">
                        <h2 className="text-[28px] sm:text-[34px] font-semibold tracking-[-0.03em] leading-tight text-[var(--fg-primary)]">
                          {onConnectModel ? "欢迎使用 Human Agent" : "今天想推进什么？"}
                        </h2>
                        <p className="max-w-xl text-[14px] leading-relaxed text-[var(--fg-secondary)]">
                          {onConnectModel
                            ? "你可以先查看历史对话，或告诉我需要记住的工作习惯。连接模型后，就能自由提问或把任务交给专员。"
                            : "直接交代需求或让我记住你的习惯。查资料、改代码、跑测试会交给后台专员并行处理，期间随时可以继续对话。"}
                        </p>
                      </div>

                      {/* System Readiness Strip */}
                      <div className="flex flex-wrap items-center gap-2 pt-1 text-xs">
                        <button
                          type="button"
                          onClick={() => openSettingsTab("agents")}
                          className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 font-medium text-[var(--fg-secondary)] shadow-[var(--shadow-card)] transition hover:border-[var(--accent-primary)]/45 hover:text-[var(--fg-primary)] cursor-pointer"
                        >
                          <Bot className="size-3.5 text-[var(--status-ok)]" aria-hidden="true" />
                          <span className="tabular-nums">{readyOrgansCount} 位专员就绪</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => setActivePage("neurons")}
                          className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 font-medium text-[var(--fg-secondary)] shadow-[var(--shadow-card)] transition hover:border-[var(--accent-primary)]/45 hover:text-[var(--fg-primary)] cursor-pointer"
                        >
                          <Brain className="size-3.5 text-[var(--accent-primary)]" aria-hidden="true" />
                          <span className="tabular-nums">{neuronsCount} 条长期记忆</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setRightPanelTab("proactive");
                            setRightInspectorOpen(true);
                          }}
                          className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-1.5 font-medium text-[var(--fg-secondary)] shadow-[var(--shadow-card)] transition hover:border-[var(--accent-primary)]/45 hover:text-[var(--fg-primary)] cursor-pointer"
                        >
                          <Radar className="size-3.5 text-[var(--accent-tertiary)]" aria-hidden="true" />
                          <span>{proactiveLabel}</span>
                        </button>
                        <span
                          className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1.5 font-mono text-[11px] text-[var(--fg-muted)]"
                          title={modelInfo.detail}
                        >
                          <span className="size-1.5 rounded-full bg-[var(--accent-primary)]" aria-hidden="true" />
                          <span>{modelInfo.short}</span>
                        </span>
                      </div>
                    </div>

                    {/* 3-Column Bento Starter Prompts */}
                    {onConnectModel ? (
                      <Button variant="primary" size="md" onClick={onConnectModel}>
                        连接模型
                        <ArrowRight aria-hidden className="size-4" />
                      </Button>
                    ) : (
                      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                        {STARTER_PROMPTS.map((item) => {
                          const Icon = item.Icon;
                          return (
                            <motion.button
                              key={item.title}
                              type="button"
                              whileHover={{ y: -2 }}
                              whileTap={{ scale: 0.985 }}
                              transition={{ type: "spring", stiffness: 450, damping: 28 }}
                              onClick={() => void sendMessage(item.prompt)}
                              className="group flex h-full flex-col justify-between gap-4 rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-4 text-left shadow-[var(--shadow-card)] transition-colors duration-150 hover:border-[var(--accent-primary)]/50 cursor-pointer"
                            >
                              <div className="space-y-3">
                                <span className={`inline-flex size-8 items-center justify-center rounded-xl ${item.tone}`}>
                                  <Icon className="size-4" aria-hidden="true" />
                                </span>
                                <div className="space-y-1">
                                  <div className="text-[13.5px] font-semibold text-[var(--fg-primary)]">
                                    {item.title}
                                  </div>
                                  <div className="text-xs leading-relaxed text-[var(--fg-secondary)]">
                                    {item.hint}
                                  </div>
                                </div>
                              </div>
                              <div className="flex items-center gap-1 text-[11.5px] font-medium text-[var(--accent-primary)] opacity-80 transition group-hover:opacity-100">
                                <span>立即开始</span>
                                <ArrowRight className="size-3.5 transition-transform group-hover:translate-x-0.5" />
                              </div>
                            </motion.button>
                          );
                        })}
                      </div>
                    )}
                  </motion.div>
                ) : (
                  <div className="space-y-7 pb-4">
                    {historyBefore !== null && (
                      <div className="flex justify-center">
                        <Button
                          variant="secondary"
                          size="xs"
                          disabled={loadingHistory}
                          onClick={() => void handleLoadOlder()}
                        >
                          {loadingHistory ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          ) : (
                            <ChevronUp className="h-3.5 w-3.5" />
                          )}
                          <span>{loadingHistory ? "正在加载…" : "查看更早消息"}</span>
                        </Button>
                      </div>
                    )}

                    {turns.map((turn) => (
                      <TurnItem
                        key={turn.id}
                        turn={turn}
                        task={
                          turn.dispatchedTaskId
                            ? tasksById[turn.dispatchedTaskId]
                            : undefined
                        }
                      />
                    ))}
                  </div>
                )}
              </div>
            </div>

            {showJumpBottom && (
              <div className="pointer-events-none absolute bottom-[148px] left-0 right-0 flex justify-center z-20">
                <button
                  type="button"
                  onClick={() => scrollToBottom(true)}
                  className="pointer-events-auto inline-flex items-center gap-1.5 rounded-full border border-[var(--border-strong)] bg-[var(--bg-surface)]/95 px-3.5 py-1.5 text-xs font-medium text-[var(--fg-primary)] shadow-[var(--shadow-dock)] backdrop-blur transition hover:bg-[var(--bg-hover)] cursor-pointer active:scale-95"
                >
                  <ArrowDown className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
                  <span>回到最新</span>
                </button>
              </div>
            )}

            <Composer />
          </div>
        </Panel>

        {desktopInspectorOpen && (
          <>
            <PanelResizeHandle
              aria-label="调整工作台面板宽度"
              className="group relative w-px bg-[var(--border-subtle)] transition-colors hover:bg-[var(--accent-primary)] focus-visible:bg-[var(--accent-primary)]"
            >
              <span
                aria-hidden="true"
                className="pointer-events-none absolute left-1/2 top-1/2 h-8 w-1 -translate-x-1/2 -translate-y-1/2 rounded-full bg-[var(--border-strong)] opacity-0 transition group-hover:bg-[var(--accent-primary)] group-hover:opacity-100"
              />
            </PanelResizeHandle>
            <Panel
              id="inspector"
              order={2}
              defaultSize={36}
              minSize={24}
              maxSize={48}
            >
              <RightInspector onClose={closeInspector} onJumpToApproval={handleApprovalJump} />
            </Panel>
          </>
        )}
      </PanelGroup>

      {!desktopInspector && (
        <Dialog.Root open={rightInspectorOpen} onOpenChange={setRightInspectorOpen}>
          <Dialog.Portal>
            <Dialog.Overlay className="fixed inset-0 z-40 bg-black/45 backdrop-blur-[2px]" />
            <Dialog.Content
              className="fixed inset-y-0 right-0 z-40 flex h-dvh w-[min(92vw,28rem)] min-w-0 border-l border-[var(--border-subtle)] shadow-2xl focus:outline-none"
              aria-describedby={undefined}
              onOpenAutoFocus={() => {
                const current = document.activeElement;
                drawerReturnFocus.current = current instanceof HTMLElement && current !== document.body ? current : null;
              }}
              onCloseAutoFocus={restoreDrawerFocus}
            >
              <Dialog.Title className="sr-only">工作台面板</Dialog.Title>
              <RightInspector
                onClose={closeInspector}
                onJumpToApproval={handleApprovalJump}
                onMemoryNavigate={closeInspector}
              />
            </Dialog.Content>
          </Dialog.Portal>
        </Dialog.Root>
      )}
      <ProprioceptionModal onJumpToApproval={handleApprovalJump} />
    </div>
  );
}
