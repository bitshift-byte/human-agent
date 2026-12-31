import { cn } from "@/lib/utils";

export type BrandLogoState = "idle" | "thinking" | "replying";

export function BrandLogo({
  state = "idle",
  size = 28,
  className,
  label,
}: {
  state?: BrandLogoState;
  size?: number;
  className?: string;
  label?: string;
}) {
  return (
    <img
      src="./brand-otter.png"
      alt={label ?? ""}
      width={size}
      height={size}
      draggable={false}
      data-logo-state={state}
      aria-hidden={label ? undefined : true}
      className={cn(
        "ha-logo-mark shrink-0 select-none rounded-[22%] object-cover shadow-[inset_0_0_0_1px_var(--border-subtle)]",
        className
      )}
      style={{ width: size, height: size }}
    />
  );
}
