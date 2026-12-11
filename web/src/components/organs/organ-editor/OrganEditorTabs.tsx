import { useId, useRef, type KeyboardEvent, type ReactNode } from "react";
import type { LucideIcon } from "lucide-react";
import { cn } from "@/lib/utils";

export function OrganEditorTabs<Tab extends string>({
  tabs,
  activeTab,
  onSelect,
  disabled,
}: {
  tabs: { id: Tab; label: string; Icon: LucideIcon; content: ReactNode }[];
  activeTab: Tab;
  onSelect: (tab: Tab) => void;
  disabled: boolean;
}) {
  const id = useId();
  const buttons = useRef<Array<HTMLButtonElement | null>>([]);
  const body = useRef<HTMLDivElement>(null);

  function select(tab: Tab) {
    if (tab === activeTab) return;
    if (body.current) body.current.scrollTop = 0;
    onSelect(tab);
  }

  function navigate(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const last = tabs.length - 1;
    let next: number;
    switch (event.key) {
      case "ArrowRight": next = index === last ? 0 : index + 1; break;
      case "ArrowLeft": next = index === 0 ? last : index - 1; break;
      case "Home": next = 0; break;
      case "End": next = last; break;
      default: return;
    }
    event.preventDefault();
    select(tabs[next].id);
    buttons.current[next]?.focus();
  }

  return (
    <>
      <div role="tablist" aria-label="专员配置" className="flex shrink-0 gap-3 overflow-x-auto border-b border-[var(--border-subtle)] px-4 sm:gap-5 sm:px-6">
        {tabs.map(({ id: tab, label, Icon }, index) => {
          const selected = tab === activeTab;
          return (
            <button
              key={tab}
              id={`${id}-tab-${tab}`}
              type="button"
              role="tab"
              aria-selected={selected}
              aria-controls={`${id}-panel-${tab}`}
              tabIndex={selected ? 0 : -1}
              disabled={disabled}
              ref={(button) => { buttons.current[index] = button; }}
              onClick={() => select(tab)}
              onKeyDown={(event) => navigate(event, index)}
              className={cn(
                "flex shrink-0 cursor-pointer items-center gap-1.5 whitespace-nowrap border-b-2 px-0.5 py-3 text-xs font-medium transition-colors focus-visible:rounded-t-md focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--accent-primary)] disabled:cursor-default",
                selected
                  ? "border-[var(--accent-primary)] text-[var(--accent-primary)]"
                  : "border-transparent text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
              )}
            >
              <Icon className="hidden size-3.5 sm:block" aria-hidden="true" />
              {label}
            </button>
          );
        })}
      </div>
      <div ref={body} className="min-h-0 min-w-0 flex-auto overflow-y-auto px-4 py-5 sm:px-6">
        <fieldset disabled={disabled} className="min-w-0">
          {tabs.map(({ id: tab, content }) => (
            <div
              key={tab}
              id={`${id}-panel-${tab}`}
              role="tabpanel"
              aria-labelledby={`${id}-tab-${tab}`}
              hidden={tab !== activeTab}
              tabIndex={tab === activeTab ? 0 : -1}
              className="min-w-0 space-y-4 focus-visible:rounded-lg focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--accent-primary)]"
            >
              {content}
            </div>
          ))}
        </fieldset>
      </div>
    </>
  );
}
