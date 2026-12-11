import * as React from "react";
import { Slot } from "@radix-ui/react-slot";
import * as TooltipPrimitive from "@radix-ui/react-tooltip";
import { cva, type VariantProps } from "class-variance-authority";
import { cn } from "@/lib/utils";

const buttonVariants = cva(
  "inline-flex items-center justify-center gap-1.5 rounded-lg font-medium transition-colors duration-150 ease-out focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-primary)]/40 disabled:pointer-events-none disabled:opacity-45 cursor-pointer select-none",
  {
    variants: {
      variant: {
        primary:
          "bg-[var(--accent-primary)] text-[var(--accent-primary-fg)] hover:opacity-90 shadow-[var(--shadow-card)]",
        secondary:
          "bg-[var(--bg-surface)] text-[var(--fg-primary)] border border-[var(--border-subtle)] hover:bg-[var(--bg-hover)] hover:border-[var(--border-strong)]",
        ghost:
          "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)] hover:bg-[var(--bg-hover)]",
        danger:
          "bg-[var(--status-danger)] text-white dark:text-[#690004] hover:opacity-92 shadow-[var(--shadow-card)]",
        neural:
          "bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)] border border-[var(--accent-primary-container)]/50 hover:border-[var(--accent-primary)]",
      },
      size: {
        xs: "h-7 px-2.5 text-xs",
        sm: "h-8 px-3 text-xs",
        md: "h-9 px-3.5 text-[13px]",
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
  "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium leading-none tracking-tight tabular-nums",
  {
    variants: {
      tone: {
        neutral:
          "bg-[var(--bg-elevated)] text-[var(--fg-secondary)] border border-[var(--border-subtle)]",
        neural:
          "bg-[var(--accent-neural-soft)] text-[var(--accent-neural-ink)] border border-[var(--accent-primary-container)]/40",
        tertiary:
          "bg-[var(--accent-tertiary-soft)] text-[var(--accent-tertiary)] border border-[var(--accent-tertiary)]/25",
        ok: "bg-[var(--status-ok-soft)] text-[var(--status-ok-ink)] border border-[var(--status-ok)]/20",
        warn: "bg-[var(--status-warn-soft)] text-[var(--status-warn-ink)] border border-[var(--status-warn)]/25",
        danger:
          "bg-[var(--status-danger-soft)] text-[var(--status-danger-ink)] border border-[var(--status-danger)]/25",
      },
    },
    defaultVariants: {
      tone: "neutral",
    },
  }
);

export function Badge({
  className,
  tone,
  children,
}: React.HTMLAttributes<HTMLSpanElement> & VariantProps<typeof badgeVariants>) {
  return (
    <span className={cn(badgeVariants({ tone, className }))}>{children}</span>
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
  children,
}: {
  label: string;
  shortcut?: string;
  children: React.ReactNode;
}) {
  return (
    <TooltipPrimitive.Root delayDuration={250}>
      <TooltipPrimitive.Trigger asChild>{children}</TooltipPrimitive.Trigger>
      <TooltipPrimitive.Portal>
        <TooltipPrimitive.Content
          sideOffset={6}
          className="z-50 flex items-center gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-2.5 py-1.5 text-xs text-[var(--fg-primary)] shadow-[var(--shadow-dock)]"
        >
          <span>{label}</span>
          {shortcut ? <Kbd>{shortcut}</Kbd> : null}
        </TooltipPrimitive.Content>
      </TooltipPrimitive.Portal>
    </TooltipPrimitive.Root>
  );
}
