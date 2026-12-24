import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { AnimatePresence, motion } from "motion/react";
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
import { PersonaAvatar } from "@/components/ui/PersonaAvatar";
import { focusApprovalCard, type DesktopApprovalLink } from "@/lib/desktop";
import { DESKTOP_QUERY, useMediaQuery } from "@/lib/useMediaQuery";
import { formatShortTime } from "@/lib/utils";

const STARTER_PROMPTS = [
  {
    title: "整理项目周报",
    prompt: "帮我整理一份本周项目的研发进展周报。",
    hint: "汇集近期工作记录，按偏好生成结构化文档",
    Icon: FileText,
  },
  {
    title: "记住工作习惯",
    prompt: "记住：以后所有周报统一用四段式，单独增加「风险与阻塞」一栏。",
    hint: "一句话沉淀偏好，后续任务自动遵守",
    Icon: Sparkles,
  },
  {
    title: "多专员接力改代码",
    prompt: "让 Claude Code 实现改动，再用 Codex 补单测并在隔离工作树里验证通过。",
    hint: "独立分支开发与测试，审阅 Diff 后合并",
    Icon: GitMerge,
  },
];

const SEPARATOR_GAP_MS = 30 * 60 * 1000;

/** Label above a turn when a new day or a long pause starts; empty when it continues the previous one. */
function getTimeSeparator(current?: string, previous?: string): string {
  const time = Date.parse(current ?? "");
  if (Number.isNaN(time)) return "";
  const before = Date.parse(previous ?? "");
  const date = new Date(time);
  const sameDayAsPrevious = !Number.isNaN(before) && new Date(before).toDateString() === date.toDateString();
  if (sameDayAsPrevious && time - before < SEPARATOR_GAP_MS) return "";

  const clock = formatShortTime(current);
  const now = new Date();
  if (date.toDateString() === now.toDateString()) return clock;
  const day = date.toLocaleDateString("zh-CN", {
    year: date.getFullYear() === now.getFullYear() ? undefined : "numeric",
    month: "long",
    day: "numeric",
  });
  return `${day} ${clock}`;
}

function getInspectorToggle() {
  return document.querySelector<HTMLElement>("[data-right-inspector-trigger]");
}

export function ChatWorkspace({
  header,
  approvalTarget,
  onApprovalFocused,
  onConnectModel,
}: {
  header: ReactNode;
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
  const proactiveMode = useNeuralStore((s) => s.proactiveSummary.mode);
  const desktopInspector = useMediaQuery(DESKTOP_QUERY);
  const desktopInspectorOpen = desktopInspector && rightInspectorOpen;

  const scrollerRef = useRef<HTMLDivElement | null>(null);
  const contentRef = useRef<HTMLDivElement | null>(null);
  const prependHeightRef = useRef<number | null>(null);
  const isNearBottomRef = useRef(true);
  const lastScrollTopRef = useRef(0);
  const prevTurnsCountRef = useRef(turns.length);
  const drawerReturnFocus = useRef<HTMLElement | null>(null);
  const approvalJump = useRef<string | null>(null);
  const composerRef = useRef<HTMLDivElement | null>(null);
  const [composerHeight, setComposerHeight] = useState(112);
  const [showJumpBottom, setShowJumpBottom] = useState(false);

  // The composer floats over the thread, so the thread reserves its measured height at the end.
  useLayoutEffect(() => {
    const composer = composerRef.current;
    if (!composer) return;
    const measure = () => setComposerHeight(composer.offsetHeight);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(composer);
    return () => observer.disconnect();
  }, []);

  const lastVisibleTurn = turns[turns.length - 1];
  const readyOrgansCount = registeredOrgans.filter((o) => o.available !== false).length;

  const handleScroll = useCallback(() => {
    const el = scrollerRef.current;
    if (!el) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    // Growing content and our own smooth scroll also move away from the end. Only scrolling up stops following.
    const scrolledUp = el.scrollTop < lastScrollTopRef.current - 1;
    lastScrollTopRef.current = el.scrollTop;
    if (distance <= 96) isNearBottomRef.current = true;
    else if (scrolledUp) isNearBottomRef.current = false;
    setShowJumpBottom(!isNearBottomRef.current && el.scrollHeight > el.clientHeight + 160);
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
        <Panel id="chat" order={1} defaultSize={desktopInspectorOpen ? 66 : 100} minSize={48}>
          <div className="relative flex h-full min-w-0 flex-col">
            {header}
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
              role="region"
              aria-label="聊天对话"
              style={{ scrollPaddingBottom: composerHeight }}
              className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-3 pt-6 sm:px-6"
            >
              <div ref={contentRef} className="mx-auto max-w-3xl">
                {storageError && (
                  <div className="mb-4 rounded-2xl bg-[var(--status-danger-soft)] px-4 py-3 text-[13px] text-[var(--status-danger-ink)]">
                    {storageError}
                  </div>
                )}

                {missingSession ? (
                  <div className="py-16 text-center text-sm text-[var(--fg-muted)]">
                    找不到这段对话，请从对话列表选择其他对话，或新建旁聊。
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
                    className="flex flex-col items-center gap-8 py-8 text-center sm:py-14"
                  >
                    <div className="flex flex-col items-center gap-4">
                      <PersonaAvatar size={88} />
                      <div className="space-y-2">
                        <h2 className="text-[24px] font-semibold leading-8 tracking-[-0.015em] sm:text-[28px] sm:leading-9 text-[var(--fg-primary)]">
                          {onConnectModel ? "欢迎使用 Human Agent" : "今天想推进什么？"}
                        </h2>
                        <p className="mx-auto max-w-md text-[15px] leading-[22px] text-[var(--fg-secondary)]">
                          {onConnectModel
                            ? "你可以先查看历史对话，或告诉我需要记住的工作习惯。连接模型后，就能自由提问或把任务交给专员。"
                            : "直接交代需求或让我记住你的习惯。查资料、改代码、跑测试会交给后台专员并行处理，期间随时可以继续对话。"}
                        </p>
                      </div>

                      <div className="flex flex-wrap items-center justify-center gap-1 text-[13px]">
                        <button
                          type="button"
                          onClick={() => openSettingsTab("agents")}
                          className="inline-flex cursor-pointer items-center gap-1.5 rounded-full px-3 py-1.5 text-[var(--fg-secondary)] transition-colors hover:bg-[var(--bg-elevated)] hover:text-[var(--fg-primary)]"
                        >
                          <Bot className="size-3.5" aria-hidden="true" />
                          <span className="tabular-nums">{readyOrgansCount} 位专员就绪</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => setActivePage("neurons")}
                          className="inline-flex cursor-pointer items-center gap-1.5 rounded-full px-3 py-1.5 text-[var(--fg-secondary)] transition-colors hover:bg-[var(--bg-elevated)] hover:text-[var(--fg-primary)]"
                        >
                          <Brain className="size-3.5" aria-hidden="true" />
                          <span className="tabular-nums">{neuronsCount} 条长期记忆</span>
                        </button>
                        <button
                          type="button"
                          onClick={() => {
                            setRightPanelTab("proactive");
                            setRightInspectorOpen(true);
                          }}
                          className="inline-flex cursor-pointer items-center gap-1.5 rounded-full px-3 py-1.5 text-[var(--fg-secondary)] transition-colors hover:bg-[var(--bg-elevated)] hover:text-[var(--fg-primary)]"
                        >
                          <Radar className="size-3.5" aria-hidden="true" />
                          <span>{proactiveLabel}</span>
                        </button>
                      </div>
                    </div>

                    {onConnectModel ? (
                      <Button variant="primary" size="md" onClick={onConnectModel}>
                        连接模型
                        <ArrowRight aria-hidden className="size-4" />
                      </Button>
                    ) : (
                      <div className="grid w-full max-w-xl gap-1">
                        {STARTER_PROMPTS.map(({ title, prompt, hint, Icon }) => (
                          <button
                            key={title}
                            type="button"
                            onClick={() => void sendMessage(prompt)}
                            className="group flex w-full cursor-pointer items-center gap-3 rounded-2xl p-2 text-left transition-colors duration-150 hover:bg-[var(--bg-elevated)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]"
                          >
                            <span className="grid size-10 shrink-0 place-items-center rounded-[10px] bg-[var(--bg-elevated)] transition-colors group-hover:bg-[var(--bg-container-high)]">
                              <Icon className="size-[18px]" aria-hidden="true" />
                            </span>
                            <span className="min-w-0 flex-1">
                              <span className="block text-sm font-medium leading-5">{title}</span>
                              <span className="block truncate text-[13px] leading-[18px] text-[var(--fg-secondary)]">{hint}</span>
                            </span>
                            <ArrowRight
                              className="mr-2 size-4 shrink-0 text-[var(--fg-muted)] opacity-0 transition-opacity group-hover:opacity-100 group-focus-visible:opacity-100"
                              aria-hidden="true"
                            />
                          </button>
                        ))}
                      </div>
                    )}
                  </motion.div>
                ) : (
                  <div className="space-y-5 pb-3">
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

                    {turns.map((turn, index) => {
                      const previous = turns[index - 1];
                      const separator = getTimeSeparator(
                        turn.userCreatedAt ?? turn.replyCreatedAt,
                        previous?.replyCreatedAt ?? previous?.userCreatedAt
                      );
                      return (
                        <Fragment key={turn.id}>
                          {separator && (
                            <p className="py-1.5 text-center text-xs tabular-nums text-[var(--fg-muted)]">{separator}</p>
                          )}
                          <TurnItem
                            turn={turn}
                            task={turn.dispatchedTaskId ? tasksById[turn.dispatchedTaskId] : undefined}
                          />
                        </Fragment>
                      );
                    })}
                  </div>
                )}
                <div aria-hidden="true" style={{ height: composerHeight + 8 }} />
              </div>
            </div>

            <AnimatePresence>
              {showJumpBottom && (
                <div className="pointer-events-none absolute inset-x-0 z-20 px-3 sm:px-6" style={{ bottom: composerHeight + 14 }}>
                  <div className="mx-auto flex max-w-3xl justify-end pr-1">
                    <motion.button
                      type="button"
                      initial={{ opacity: 0, y: 6, scale: 0.92 }}
                      animate={{ opacity: 1, y: 0, scale: 1 }}
                      exit={{ opacity: 0, y: 6, scale: 0.92 }}
                      transition={{ duration: 0.16, ease: [0.4, 0, 0.2, 1] }}
                      onClick={() => scrollToBottom(true)}
                      aria-label="回到最新"
                      title="回到最新"
                      className="glass pointer-events-auto grid size-9 cursor-pointer place-items-center rounded-full transition hover:brightness-95"
                    >
                      <ArrowDown className="size-[18px]" aria-hidden="true" />
                    </motion.button>
                  </div>
                </div>
              )}
            </AnimatePresence>

            <div
              ref={composerRef}
              className="pointer-events-none absolute inset-x-0 bottom-0 z-20 bg-gradient-to-t from-[var(--bg-app)] from-45% via-[var(--bg-app)]/85 via-75% to-transparent pt-6"
            >
              <Composer />
            </div>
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
              defaultSize={34}
              minSize={26}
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
            <Dialog.Overlay className="fixed inset-0 z-40 bg-black/45" />
            <Dialog.Content
              className="fixed inset-y-0 right-0 z-40 flex h-dvh w-[min(92vw,28rem)] min-w-0 shadow-2xl focus:outline-none"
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
