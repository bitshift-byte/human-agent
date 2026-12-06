import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function formatRelativeTime(isoString?: string | null): string {
  if (!isoString) return "从未激活";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return isoString;
  const diffSec = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
  if (diffSec < 10) return "刚刚";
  if (diffSec < 60) return `${diffSec} 秒前`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin} 分钟前`;
  const diffHour = Math.floor(diffMin / 60);
  if (diffHour < 24) return `${diffHour} 小时前`;
  const diffDay = Math.floor(diffHour / 24);
  return `${diffDay} 天前`;
}

export function formatShortTime(isoString?: string | null): string {
  if (!isoString) return "";
  const date = new Date(isoString);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

export function formatModelLabel(raw: string): { short: string; detail: string } {
  const trimmed = (raw || "").trim();
  if (!trimmed) return { short: "连接中", detail: "" };
  if (trimmed.includes("local-heuristic")) {
    return { short: "本地离线模式", detail: trimmed };
  }
  const paren = trimmed.match(/\(([^)]+)\)/);
  if (paren) {
    const inner = paren[1];
    const modelPart = inner.split("@")[0]?.trim() || inner;
    const slashIdx = modelPart.lastIndexOf("/");
    const shortName = slashIdx >= 0 ? modelPart.slice(slashIdx + 1).trim() : modelPart;
    return { short: shortName || modelPart, detail: trimmed };
  }
  return {
    short: trimmed.length > 24 ? `${trimmed.slice(0, 24)}…` : trimmed,
    detail: trimmed,
  };
}
