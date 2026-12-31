import { type BrandLogoState } from "@/components/ui/BrandLogo";
import { cn } from "@/lib/utils";

export function PersonaAvatar({
  size,
  state = "idle",
  busy = false,
  className,
}: {
  size: number;
  state?: BrandLogoState;
  busy?: boolean;
  className?: string;
}) {
  return (
    <span
      className={cn("persona-avatar", size >= 80 && "shadow-[var(--shadow-float)]", className)}
      data-busy={busy ? "true" : undefined}
      data-logo-state={state}
      style={{ width: size, height: size }}
      aria-hidden="true"
    >
      <img
        src="./brand-otter.png"
        alt=""
        width={size}
        height={size}
        draggable={false}
        className="ha-avatar-img size-full select-none rounded-full object-cover"
      />
    </span>
  );
}
