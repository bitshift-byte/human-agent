import type { ReactNode } from "react";
import { Bot, MessageCircle, Moon, Network, Search, Settings, Settings2, Sun, type LucideIcon } from "lucide-react";
import { useNeuralStore } from "@/store/useNeuralStore";
import { usePendingApprovalCount } from "@/lib/presence";
import { ActionTooltip } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";

interface NavItem {
  id: string;
  label: string;
  shortcut?: string;
  Icon: LucideIcon;
  active: boolean;
  badge?: number;
  onClick: () => void;
}

function useNavItems() {
  const activePage = useNeuralStore((s) => s.activePage);
  const settingsTab = useNeuralStore((s) => s.settingsTab);
  const setActivePage = useNeuralStore((s) => s.setActivePage);
  const openSettingsTab = useNeuralStore((s) => s.openSettingsTab);
  const setCommandPaletteOpen = useNeuralStore((s) => s.setCommandPaletteOpen);
  const pendingApprovals = usePendingApprovalCount();
  const agents = activePage === "settings" && settingsTab === "agents";

  const chat: NavItem = {
    id: "chat", label: "对话", shortcut: "⌘1", Icon: MessageCircle, active: activePage === "chat",
    badge: pendingApprovals, onClick: () => setActivePage("chat"),
  };
  const search: NavItem = {
    id: "search", label: "搜索", shortcut: "⌘K", Icon: Search, active: false,
    onClick: () => setCommandPaletteOpen(true),
  };
  const neurons: NavItem = {
    id: "neurons", label: "记忆与图谱", shortcut: "⌘2", Icon: Network, active: activePage === "neurons",
    onClick: () => setActivePage("neurons"),
  };
  const organs: NavItem = {
    id: "agents", label: "专员与能力", shortcut: "⌘3", Icon: Bot, active: agents,
    onClick: () => openSettingsTab("agents"),
  };
  const settings: NavItem = {
    id: "settings", label: "系统设置", shortcut: "⌘,", Icon: Settings, active: activePage === "settings" && !agents,
    onClick: () => openSettingsTab("api"),
  };
  return { chat, search, neurons, organs, settings };
}

function CountBadge({ count }: { count: number }) {
  return (
    <span className="absolute -right-0.5 -top-0.5 grid h-4.5 min-w-4.5 place-items-center rounded-full bg-[var(--status-danger)] px-1 text-[10px] font-semibold leading-none tabular-nums text-white ring-2 ring-[var(--bg-app)] dark:text-[#2A0505]">
      {count > 99 ? "99+" : count}
    </span>
  );
}

function DockButton({
  label,
  shortcut,
  active,
  badge = 0,
  onClick,
  children,
}: {
  label: string;
  shortcut?: string;
  active?: boolean;
  badge?: number;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <ActionTooltip label={label} shortcut={shortcut} side="right" align="center">
      <button
        type="button"
        onClick={onClick}
        aria-label={badge > 0 ? `${label}，${badge} 项待确认` : label}
        aria-current={active ? "page" : undefined}
        className={cn(
          "relative grid size-11 cursor-pointer place-items-center rounded-full text-[var(--fg-primary)] transition-colors duration-200 hover:bg-[var(--bg-elevated)] focus-visible:bg-[var(--bg-elevated)] focus-visible:outline-2 focus-visible:outline-[var(--accent-primary)]",
          active && "bg-[var(--bg-elevated)]"
        )}
      >
        {children}
        {badge > 0 && <CountBadge count={badge} />}
      </button>
    </ActionTooltip>
  );
}

export function Dock({ onOpenRuntimeSettings }: { onOpenRuntimeSettings?: () => void }) {
  const { chat, search, neurons, organs, settings } = useNavItems();
  const theme = useNeuralStore((s) => s.theme);
  const toggleTheme = useNeuralStore((s) => s.toggleTheme);
  const ThemeIcon = theme === "dark" ? Sun : Moon;

  const renderItem = ({ id, Icon, ...item }: NavItem) => (
    <DockButton key={id} {...item}>
      <Icon className="size-[22px]" strokeWidth={item.active ? 2.1 : 1.75} aria-hidden="true" />
    </DockButton>
  );

  return (
    <nav
      aria-label="主导航"
      className="hidden h-full w-[72px] shrink-0 flex-col items-center border-r border-[var(--border-subtle)] py-3 select-none md:flex"
    >
      <div className="my-auto flex flex-col items-center gap-2.5">
        {[chat, search].map(renderItem)}
        <span className="my-1 h-px w-7 bg-[var(--border-subtle)]" aria-hidden="true" />
        {[neurons, organs].map(renderItem)}
      </div>
      <div className="flex flex-col items-center gap-1.5">
        <DockButton label={theme === "dark" ? "切换浅色模式" : "切换深色模式"} onClick={toggleTheme}>
          <ThemeIcon className="size-5" strokeWidth={1.75} aria-hidden="true" />
        </DockButton>
        {onOpenRuntimeSettings && (
          <DockButton label="桌面设置" onClick={onOpenRuntimeSettings}>
            <Settings2 className="size-5" strokeWidth={1.75} aria-hidden="true" />
          </DockButton>
        )}
        {renderItem(settings)}
      </div>
    </nav>
  );
}

export function MobileTabBar() {
  const items = Object.values(useNavItems());
  return (
    <nav
      aria-label="主导航"
      className="grid shrink-0 grid-cols-5 border-t border-[var(--border-subtle)] bg-[var(--bg-app)] pb-[env(safe-area-inset-bottom)] select-none md:hidden"
    >
      {items.map(({ id, label, Icon, active, badge = 0, onClick }) => (
        <button
          key={id}
          type="button"
          onClick={onClick}
          aria-label={badge > 0 ? `${label}，${badge} 项待确认` : label}
          aria-current={active ? "page" : undefined}
          className={cn(
            "grid h-[52px] cursor-pointer place-items-center focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--accent-primary)]",
            active ? "text-[var(--fg-primary)]" : "text-[var(--fg-muted)]"
          )}
        >
          <span className="relative">
            <Icon className="size-6" strokeWidth={active ? 2.2 : 1.75} aria-hidden="true" />
            {badge > 0 && <CountBadge count={badge} />}
          </span>
        </button>
      ))}
    </nav>
  );
}
