import { useCallback, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { Panel, PanelGroup, PanelResizeHandle } from "react-resizable-panels";
import { ArrowDown, ArrowRight, ChevronUp, Loader2, Network, Sparkles } from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { TurnItem } from "@/components/chat/TurnItem";
import { Composer } from "@/components/chat/Composer";
import { ProactiveWorkspace } from "@/components/chat/ProactiveWorkspace";
import { RightInspector } from "@/components/chat/RightInspector";
import { ProprioceptionModal } from "@/components/collab/ProprioceptionModal";
import { Button } from "@/components/ui/primitives";
import { BrandLogo } from "@/components/ui/BrandLogo";
import { focusApprovalCard, type DesktopApprovalLink } from "@/lib/desktop";

const STARTER_PROMPTS = [
  {
    title: "整理项目周报",
    prompt: "帮我整理一份本周项目的研发进展周报。",
    hint: "自动查找近期工作记录，按你偏好的结构生成报告文件",
  },
  {
    title: "记住你的工作习惯",
    prompt: "记住：以后所有周报统一用四段式，单独增加「风险与阻塞」一栏。",
    hint: "一句话交代长期偏好，后续同类任务自动按此执行",
  },
  {
    title: "多专员接力改代码并验证",
    prompt: "让 Claude Code 实现改动，再用 Codex 补单测并在隔离工作树里验证通过。",
    hint: "独立分支改代码与跑测试，确认代码差异后再合并",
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
  const sendMessage = useNeuralStore((s) => s.sendMessage);
  const loadOlderHistory = useNeuralStore((s) => s.loadOlderHistory);
  const setActivePage = useNeuralStore((s) => s.setActivePage);
  const neuronsCount = useNeuralStore((s) => s.neurons.length);
  const desktopInspector = useSyncExternalStore(subscribeDesktopInspector, getDesktopInspector);
  const desktopInspectorOpen = desktopInspector && rightInspectorOpen;

  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const prependHeightRef = useRef<number | null>(null);
  const isNearBottomRef = useRef(true);
  const prevTurnsCountRef = useRef(turns.length);
  const drawerReturnFocus = useRef<HTMLElement | null>(null);
  const approvalJump = useRef<string | null>(null);
  const [showJumpBottom, setShowJumpBottom] = useState(false);

  const lastVisibleTurn = turns[turns.length - 1];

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

  // Reset stick-to-bottom on session switch
  useEffect(() => {
    isNearBottomRef.current = true;
    setShowJumpBottom(false);
    requestAnimationFrame(() => scrollToBottom(false));
  }, [activeSessionId, scrollToBottom]);

  // Follow new output only if user is near bottom or just submitted a new turn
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

  return (
    <div className="relative flex flex-1 min-h-0 overflow-hidden">
      <PanelGroup direction="horizontal" className="flex-1 min-h-0">
        <Panel id="chat" order={1} defaultSize={desktopInspectorOpen ? 70 : 100} minSize={48}>
          <div className="relative flex h-full flex-col justify-between min-w-0">
            {sessionReady && !missingSession && (
              <ProactiveWorkspace key={activeSessionId ?? "workspace"} sessionId={activeSessionId}
                focusApprovalId={approvalTarget && (!approvalTarget.sessionId || approvalTarget.sessionId === activeSessionId)
                  ? approvalTarget.approvalId : undefined}
                onApprovalFocused={onApprovalFocused}
              />
            )}
            <div
              ref={scrollerRef}
              onScroll={handleScroll}
              className="flex-1 overflow-y-auto px-5 py-6 sm:px-8"
            >
              <div className="mx-auto max-w-3xl">
                {storageError && (
                  <div className="mb-4 rounded-xl border border-[var(--status-danger)]/30 bg-[var(--status-danger-soft)] px-3.5 py-2.5 text-xs text-[var(--status-danger)]">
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
                  <div className="py-12 sm:py-16 space-y-7">
                    <div className="space-y-3">
                      <BrandLogo state="idle" size={40} label="Human Agent" />
                      <div className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] px-3 py-1 text-xs font-medium text-[var(--fg-secondary)]">
                        <Sparkles className="h-3.5 w-3.5 text-[var(--accent-primary)]" />
                        <span>{onConnectModel ? "本地离线模式" : "随时对话 · 专员后台并行处理"}</span>
                      </div>
                      <h2 className="font-serif text-[28px] sm:text-[32px] font-medium tracking-[-0.02em] leading-tight text-[var(--fg-primary)]">
                        {onConnectModel ? "欢迎使用 Human Agent" : "今天想处理什么任务？"}
                      </h2>
                      <p className="text-[14px] leading-relaxed text-[var(--fg-secondary)]">
                        {onConnectModel
                          ? "你可以先查看历史对话，或告诉我需要记住的工作习惯。连接模型后，就能自由提问或把任务交给专员。"
                          : "直接交代需求或让我记住你的习惯。查资料、改代码、跑测试会交给后台专员处理，期间你可以随时插话聊别的。"}
                      </p>
                    </div>

                    <div className="grid grid-cols-1 gap-2.5">
                      {onConnectModel ? (
                        <Button variant="primary" size="md" className="justify-self-start" onClick={onConnectModel}>
                          连接模型
                          <ArrowRight aria-hidden className="size-4" />
                        </Button>
                      ) : STARTER_PROMPTS.map((item) => (
                        <button
                          key={item.title}
                          type="button"
                          onClick={() => void sendMessage(item.prompt)}
                          className="group flex items-center justify-between gap-4 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-3.5 text-left shadow-[var(--shadow-card)] transition-colors duration-150 hover:border-[var(--accent-primary)]/60 hover:bg-[var(--bg-sidebar)] cursor-pointer"
                        >
                          <div className="space-y-0.5 min-w-0">
                            <div className="text-sm font-semibold text-[var(--fg-primary)]">
                              {item.title}
                            </div>
                            <div className="truncate text-xs text-[var(--fg-secondary)]">
                              {item.hint}
                            </div>
                          </div>
                          <ArrowRight className="h-4 w-4 shrink-0 text-[var(--fg-muted)] transition-transform group-hover:translate-x-0.5 group-hover:text-[var(--accent-primary)]" />
                        </button>
                      ))}
                    </div>

                    {neuronsCount > 0 && (
                      <div className="pt-1">
                        <button
                          type="button"
                          onClick={() => setActivePage("neurons")}
                          className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--accent-primary)] hover:underline cursor-pointer"
                        >
                          <Network className="h-3.5 w-3.5" />
                          <span>查看已积累的 {neuronsCount} 条记忆与专员网络 →</span>
                        </button>
                      </div>
                    )}
                  </div>
                ) : (
                  <div className="space-y-8 pb-4">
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
              <div className="pointer-events-none absolute bottom-[144px] left-0 right-0 flex justify-center z-20">
                <button
                  type="button"
                  onClick={() => scrollToBottom(true)}
                  className="pointer-events-auto inline-flex items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-surface)]/95 px-3.5 py-1.5 text-xs font-medium text-[var(--fg-primary)] shadow-[var(--shadow-dock)] backdrop-blur transition hover:bg-[var(--bg-sidebar)] cursor-pointer"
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
            <PanelResizeHandle aria-label="调整运行详情宽度" className="w-px bg-[var(--border-subtle)] transition-colors hover:bg-[var(--accent-primary)] focus-visible:bg-[var(--accent-primary)]" />
            <Panel
              id="inspector"
              order={2}
              defaultSize={30}
              minSize={24}
              maxSize={46}
            >
              <RightInspector onClose={closeInspector} onJumpToApproval={handleApprovalJump} />
            </Panel>
          </>
        )}
      </PanelGroup>

      {!desktopInspector && (
        <Dialog.Root open={rightInspectorOpen} onOpenChange={setRightInspectorOpen}>
          <Dialog.Portal>
            <Dialog.Overlay className="fixed inset-0 z-40 bg-black/45 backdrop-blur-[1px]" />
            <Dialog.Content
              className="fixed inset-y-0 right-0 z-40 flex h-dvh w-[min(92vw,26rem)] min-w-0 border-l border-[var(--border-subtle)] shadow-2xl focus:outline-none"
              aria-describedby={undefined}
              onOpenAutoFocus={() => {
                const current = document.activeElement;
                drawerReturnFocus.current = current instanceof HTMLElement && current !== document.body ? current : null;
              }}
              onCloseAutoFocus={restoreDrawerFocus}
            >
              <Dialog.Title className="sr-only">运行详情</Dialog.Title>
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
