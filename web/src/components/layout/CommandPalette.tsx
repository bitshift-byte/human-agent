import { useEffect, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { Command } from "cmdk";
import {
  BellOff,
  Brain,
  Cpu,
  MessageSquare,
  Moon,
  Network,
  Plus,
  Search,
  Settings,
  Sparkles,
  Users,
} from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { Badge } from "@/components/ui/primitives";
import type { SessionSearchResult } from "@/types/neural";

const TYPE_NAMES: Record<string, string> = {
  concept: "概念",
  habit: "偏好",
  organ: "专员",
  peer: "同伴",
};

export function CommandPalette() {
  const open = useNeuralStore((s) => s.commandPaletteOpen);
  const setOpen = useNeuralStore((s) => s.setCommandPaletteOpen);
  const neurons = useNeuralStore((s) => s.neurons);
  const selectNeuron = useNeuralStore((s) => s.selectNeuron);
  const selectSession = useNeuralStore((s) => s.selectSession);
  const searchSessions = useNeuralStore((s) => s.searchSessions);
  const setActivePage = useNeuralStore((s) => s.setActivePage);
  const openSettingsTab = useNeuralStore((s) => s.openSettingsTab);
  const startNewSession = useNeuralStore((s) => s.startNewSession);
  const toggleDnd = useNeuralStore((s) => s.toggleDnd);
  const runSleepCycle = useNeuralStore((s) => s.runSleepCycle);

  const [query, setQuery] = useState("");
  const [sessionHits, setSessionHits] = useState<SessionSearchResult[]>([]);

  useEffect(() => {
    if (!open) {
      setQuery("");
      setSessionHits([]);
      return;
    }
    const q = query.trim();
    if (!q) {
      setSessionHits([]);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => {
      void searchSessions(q).then((hits) => {
        if (!cancelled) setSessionHits(hits);
      });
    }, 150);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, query, searchSessions]);

  const runAndClose = (fn: () => void) => {
    fn();
    setOpen(false);
  };

  return (
    <Dialog.Root open={open} onOpenChange={setOpen}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-[var(--accent-inverse)]/35 backdrop-blur-[2px]" />
        <Dialog.Content
          aria-describedby={undefined}
          className="fixed left-1/2 top-[16%] z-50 w-[92vw] max-w-xl -translate-x-1/2 overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-[var(--shadow-dock)] focus:outline-none"
        >
          <Dialog.Title className="sr-only">全局搜索与快捷操作</Dialog.Title>
          <Command className="flex flex-col" loop>
            <div className="flex items-center gap-2.5 border-b border-[var(--border-subtle)] px-3.5 py-3">
              <Search className="h-4 w-4 shrink-0 text-[var(--fg-muted)]" />
              <Command.Input
                autoFocus
                value={query}
                onValueChange={setQuery}
                placeholder="搜索历史对话、已记住的偏好、专员或快捷操作..."
                className="w-full bg-transparent text-sm text-[var(--fg-primary)] placeholder:text-[var(--fg-muted)] focus:outline-none"
              />
            </div>

            <Command.List className="max-h-80 overflow-y-auto p-2 text-xs">
              <Command.Empty className="py-8 text-center text-[var(--fg-muted)]">
                没有找到匹配的内容
              </Command.Empty>

              {sessionHits.length > 0 && (
                <Command.Group
                  heading={`历史对话 (${sessionHits.length})`}
                  className="mb-1 border-b border-[var(--border-subtle)] pb-1.5 [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-[11px] [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:text-[var(--fg-muted)]"
                >
                  {sessionHits.map((hit) => (
                    <Command.Item
                      key={`session-${hit.session_id}`}
                      value={`${query} ${hit.title} ${hit.snippet}`}
                      onSelect={() => runAndClose(() => selectSession(hit.session_id))}
                      className="flex cursor-pointer items-center justify-between gap-3 rounded-lg px-2.5 py-2 text-[var(--fg-primary)] aria-selected:bg-[var(--bg-hover)]"
                    >
                      <div className="flex min-w-0 items-center gap-2">
                        <MessageSquare className="h-3.5 w-3.5 shrink-0 text-[var(--accent-neural)]" />
                        <div className="min-w-0">
                          <div className="truncate font-medium">{hit.title}</div>
                          {hit.snippet && (
                            <div className="truncate text-[11px] text-[var(--fg-muted)]">
                              {hit.snippet}
                            </div>
                          )}
                        </div>
                      </div>
                      <Badge tone="neutral" className="shrink-0">
                        {hit.match_type === "title" ? "标题" : "消息"}
                      </Badge>
                    </Command.Item>
                  ))}
                </Command.Group>
              )}

              <Command.Group
                heading="快捷操作"
                className="[&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-[11px] [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:text-[var(--fg-muted)]"
              >
                <Command.Item
                  onSelect={() => runAndClose(() => void startNewSession())}
                  className="flex cursor-pointer items-center justify-between rounded-lg px-2.5 py-2 text-[var(--fg-primary)] aria-selected:bg-[var(--bg-hover)]"
                >
                  <span className="flex items-center gap-2">
                    <Plus className="h-3.5 w-3.5 text-[var(--fg-secondary)]" />
                    <span>新建对话</span>
                  </span>
                </Command.Item>

                <Command.Item
                  onSelect={() => runAndClose(() => setActivePage("chat"))}
                  className="flex cursor-pointer items-center justify-between rounded-lg px-2.5 py-2 text-[var(--fg-primary)] aria-selected:bg-[var(--bg-hover)]"
                >
                  <span className="flex items-center gap-2">
                    <MessageSquare className="h-3.5 w-3.5 text-[var(--fg-secondary)]" />
                    <span>回到对话</span>
                  </span>
                </Command.Item>

                <Command.Item
                  onSelect={() => runAndClose(() => setActivePage("neurons"))}
                  className="flex cursor-pointer items-center justify-between rounded-lg px-2.5 py-2 text-[var(--fg-primary)] aria-selected:bg-[var(--bg-hover)]"
                >
                  <span className="flex items-center gap-2">
                    <Network className="h-3.5 w-3.5 text-[var(--fg-secondary)]" />
                    <span>查看记忆与图谱</span>
                  </span>
                </Command.Item>

                <Command.Item
                  onSelect={() => runAndClose(() => openSettingsTab("agents"))}
                  className="flex cursor-pointer items-center gap-2 rounded-lg px-2.5 py-2 text-[var(--fg-primary)] aria-selected:bg-[var(--bg-hover)]"
                >
                  <Cpu className="size-3.5 text-[var(--fg-secondary)]" aria-hidden="true" />
                  专员管理
                </Command.Item>

                <Command.Item
                  onSelect={() => runAndClose(() => openSettingsTab("api"))}
                  className="flex cursor-pointer items-center gap-2 rounded-lg px-2.5 py-2 text-[var(--fg-primary)] aria-selected:bg-[var(--bg-hover)]"
                >
                  <Settings className="size-3.5 text-[var(--fg-secondary)]" aria-hidden="true" />
                  系统设置
                </Command.Item>

                <Command.Item
                  onSelect={() => runAndClose(() => void toggleDnd())}
                  className="flex cursor-pointer items-center justify-between rounded-lg px-2.5 py-2 text-[var(--fg-primary)] aria-selected:bg-[var(--bg-hover)]"
                >
                  <span className="flex items-center gap-2">
                    <BellOff className="h-3.5 w-3.5 text-[var(--fg-secondary)]" />
                    <span>切换免打扰模式</span>
                  </span>
                </Command.Item>

                <Command.Item
                  onSelect={() => runAndClose(() => void runSleepCycle())}
                  className="flex cursor-pointer items-center justify-between rounded-lg px-2.5 py-2 text-[var(--fg-primary)] aria-selected:bg-[var(--bg-hover)]"
                >
                  <span className="flex items-center gap-2">
                    <Moon className="h-3.5 w-3.5 text-[var(--fg-secondary)]" />
                    <span>立即整理记忆</span>
                  </span>
                </Command.Item>
              </Command.Group>

              {neurons.length > 0 && (
                <Command.Group
                  heading={`记忆与专员 (${neurons.length})`}
                  className="mt-1 border-t border-[var(--border-subtle)] pt-1.5 [&_[cmdk-group-heading]]:px-2 [&_[cmdk-group-heading]]:py-1.5 [&_[cmdk-group-heading]]:text-[11px] [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:text-[var(--fg-muted)]"
                >
                  {neurons.map((n) => (
                    <Command.Item
                      key={n.neuron_id}
                      value={`${n.title} ${n.neuron_id} ${n.trigger_cues.join(" ")} ${n.core_summary}`}
                      onSelect={() =>
                        runAndClose(() => selectNeuron(n.neuron_id, true))
                      }
                      className="flex cursor-pointer items-center justify-between gap-3 rounded-lg px-2.5 py-2 text-[var(--fg-primary)] aria-selected:bg-[var(--bg-hover)]"
                    >
                      <div className="flex min-w-0 items-center gap-2">
                        {n.neuron_type === "organ" ? (
                          <Cpu className="h-3.5 w-3.5 shrink-0 text-[var(--status-ok)]" />
                        ) : n.neuron_type === "habit" ? (
                          <Sparkles className="h-3.5 w-3.5 shrink-0 text-[var(--accent-neural)]" />
                        ) : n.neuron_type === "peer" ? (
                          <Users className="h-3.5 w-3.5 shrink-0 text-[var(--fg-secondary)]" />
                        ) : (
                          <Brain className="h-3.5 w-3.5 shrink-0 text-[var(--fg-secondary)]" />
                        )}
                        <div className="min-w-0">
                          <div className="truncate font-medium">{n.title}</div>
                          <div className="truncate text-[11px] text-[var(--fg-muted)]">
                            {n.core_summary}
                          </div>
                        </div>
                      </div>
                      <Badge tone="neutral" className="shrink-0">
                        {TYPE_NAMES[n.neuron_type] ?? n.neuron_type}
                      </Badge>
                    </Command.Item>
                  ))}
                </Command.Group>
              )}
            </Command.List>
          </Command>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
