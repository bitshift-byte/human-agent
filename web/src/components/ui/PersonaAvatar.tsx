import { BrandLogo, type BrandLogoState } from "@/components/ui/BrandLogo";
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
      style={{ width: size, height: size }}
      aria-hidden="true"
    >
      <BrandLogo state={state} size={Math.round(size * 0.68)} />
    </span>
  );
}
