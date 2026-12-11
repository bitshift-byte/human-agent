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
    <svg
      className={cn("ha-logo-mark shrink-0", className)}
      data-logo-state={state}
      width={size}
      height={size}
      viewBox="0 0 120 120"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      role={label ? "img" : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    >
      <g className="ha-rosette-spin">
        <line
          className="p1"
          x1="60"
          y1="40"
          x2="60"
          y2="23"
          stroke="var(--logo-petal-amber)"
          strokeWidth={11}
          strokeLinecap="round"
        />
        <line
          className="p2"
          x1="77.3"
          y1="50"
          x2="92"
          y2="41.5"
          stroke="var(--logo-petal-ink)"
          strokeWidth={11}
          strokeLinecap="round"
        />
        <line
          className="p3"
          x1="77.3"
          y1="70"
          x2="92"
          y2="78.5"
          stroke="var(--logo-petal-amber)"
          strokeWidth={11}
          strokeLinecap="round"
        />
        <line
          className="p4"
          x1="60"
          y1="80"
          x2="60"
          y2="97"
          stroke="var(--logo-petal-ink)"
          strokeWidth={11}
          strokeLinecap="round"
        />
        <line
          className="p5"
          x1="42.7"
          y1="70"
          x2="28"
          y2="78.5"
          stroke="var(--logo-petal-amber)"
          strokeWidth={11}
          strokeLinecap="round"
        />
        <line
          className="p6"
          x1="42.7"
          y1="50"
          x2="28"
          y2="41.5"
          stroke="var(--logo-petal-ink)"
          strokeWidth={11}
          strokeLinecap="round"
        />
      </g>
      <circle
        className="ha-core-node"
        cx="60"
        cy="60"
        r="9.5"
        fill="var(--logo-core-teal)"
      />
    </svg>
  );
}
