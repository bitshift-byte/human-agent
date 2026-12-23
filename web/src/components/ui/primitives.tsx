import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import * as TooltipPrimitive from "@radix-ui/react-tooltip";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-1.5 rounded-full font-medium whitespace-nowrap transition-[background-color,color,filter,opacity] duration-150 ease-in-out focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/50 disabled:pointer-events-none disabled:opacity-45 cursor-pointer select-none",
  {
    variants: {
      variant: {
        primary:
          "bg-[var(--accent-primary)] text-[var(--accent-primary-fg)] hover:brightness-95 active:brightness-90 dark:hover:brightness-110",
        secondary:
          "bg-[color-mix(in_srgb,var(--fg-primary)_6%,transparent)] text-[var(--fg-primary)] hover:bg-[color-mix(in_srgb,var(--fg-primary)_10%,transparent)] active:bg-[color-mix(in_srgb,var(--fg-primary)_14%,transparent)]",
        ghost:
          "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] hover:bg-[var(--bg-hover)]",
        danger:
          "bg-[var(--status-danger)] text-white dark:text-[#2A0505] hover:brightness-95 active:brightness-90",
        neural:
          "bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)] hover:brightness-95 dark:hover:brightness-125",
      },
      size: {
        xs: "h-7 px-3 text-xs",
        sm: "h-8 px-3.5 text-[13px]",
        md: "h-9 px-4 text-sm",
        icon: "h-8 w-8 p-0",
      },
    },
    defaultVariants: {
      variant: "secondary",
      size: "sm",
    },
  }
);

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean;
}

export const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : "button";
    return (
      <Comp
        ref={ref}
        className={cn(buttonVariants({ variant, size, className }))}
        {...props}
      />
    );
  }
);
Button.displayName = "Button";

const badgeVariants = cva(
  "inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px] font-medium leading-none tracking-tight tabular-nums",
  {
    variants: {
      tone: {
        neutral:
          "bg-[var(--bg-elevated)] text-[var(--fg-secondary)]",
        neural:
          "bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)]",
        tertiary:
          "bg-[var(--accent-tertiary-soft)] text-[var(--accent-tertiary)]",
        ok: "bg-[var(--status-ok-soft)] text-[var(--status-ok-ink)]",
        warn: "bg-[var(--status-warn-soft)] text-[var(--status-warn-ink)]",
        danger:
          "bg-[var(--status-danger-soft)] text-[var(--status-danger-ink)]",
      },
    },
    defaultVariants: {
      tone: "neutral",
    },
  }
);

const BADGE_DOT_COLOR: Record<string, string> = {
  neutral: "bg-[var(--fg-muted)]",
  neural: "bg-[var(--accent-primary)]",
  tertiary: "bg-[var(--accent-tertiary)]",
  ok: "bg-[var(--status-ok)]",
  warn: "bg-[var(--status-warn)]",
  danger: "bg-[var(--status-danger)]",
};

export function Badge({
  className,
  tone,
  pulse = false,
  children,
  ...rest
}: React.HTMLAttributes<HTMLSpanElement> &
  VariantProps<typeof badgeVariants> & { pulse?: boolean }) {
  const dotColor = BADGE_DOT_COLOR[tone ?? "neutral"] ?? BADGE_DOT_COLOR.neutral;
  return (
    <span className={cn(badgeVariants({ tone, className }))} {...rest}>
      {pulse && (
        <span
          aria-hidden="true"
          className={cn(
            "h-1.5 w-1.5 shrink-0 rounded-full motion-safe:animate-pulse",
            dotColor
          )}
        />
      )}
      {children}
    </span>
  );
}

export function Switch({
  checked,
  onCheckedChange,
  disabled = false,
  id,
  "aria-label": ariaLabel,
  className,
}: {
  checked: boolean;
  onCheckedChange: (checked: boolean) => void;
  disabled?: boolean;
  id?: string;
  "aria-label"?: string;
  className?: string;
}) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={ariaLabel}
      disabled={disabled}
      onClick={() => onCheckedChange(!checked)}
      className={cn(
        "relative inline-flex h-5.5 w-9.5 shrink-0 cursor-pointer items-center rounded-full border transition-colors duration-150 ease-out focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/40 disabled:cursor-not-allowed disabled:opacity-45",
        checked
          ? "border-[var(--accent-primary)] bg-[var(--accent-primary)]"
          : "border-[var(--border-strong)] bg-[var(--bg-elevated)]",
        className
      )}
    >
      <span
        aria-hidden="true"
        className={cn(
          "pointer-events-none inline-block h-4 w-4 rounded-full bg-white shadow-sm transition-transform duration-150 ease-out",
          checked ? "translate-x-[18px]" : "translate-x-[2px]"
        )}
      />
    </button>
  );
}

export function Kbd({
  children,
  className,
}: {
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <kbd
      className={cn(
        "inline-flex items-center rounded border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-1.5 py-0.5 font-mono text-[10px] leading-none text-[var(--fg-muted)]",
        className
      )}
    >
      {children}
    </kbd>
  );
}

export const TooltipProvider = TooltipPrimitive.Provider;

export function ActionTooltip({
  label,
  shortcut,
  side = "bottom",
  align = "center",
  children,
}: {
  label: string;
  shortcut?: string;
  side?: "top" | "right" | "bottom" | "left";
  align?: "start" | "center" | "end";
  children: React.ReactNode;
}) {
  const [open, setOpen] = React.useState(false);
  return (
    <TooltipPrimitive.Root
      open={open}
      onOpenChange={setOpen}
      delayDuration={250}
      disableHoverableContent
    >
      <TooltipPrimitive.Trigger
        asChild
        onPointerDown={() => setOpen(false)}
        onClick={() => setOpen(false)}
        onFocus={(e) => {
          // Only show tooltip on keyboard focus-visible, never on programmatic focus restore.
          if (!e.currentTarget.matches(":focus-visible")) {
            e.preventDefault();
            setOpen(false);
          }
        }}
      >
        {children}
      </TooltipPrimitive.Trigger>
      <TooltipPrimitive.Portal>
        <TooltipPrimitive.Content
          side={side}
          align={align}
          sideOffset={8}
          collisionPadding={12}
          className="glass pointer-events-none z-50 flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-xs text-[var(--fg-primary)]"
        >
          <span>{label}</span>
          {shortcut ? <Kbd>{shortcut}</Kbd> : null}
        </TooltipPrimitive.Content>
      </TooltipPrimitive.Portal>
    </TooltipPrimitive.Root>
  );
}
