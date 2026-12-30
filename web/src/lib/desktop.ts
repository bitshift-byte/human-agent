import { isSessionId } from "@/lib/identifiers";
declare global {
  interface Window {
    __HUMAN_AGENT_DESKTOP__?: { readonly token: string };
    __TAURI_INTERNALS__?: {
      invoke<T>(command: string, args?: Record<string, unknown>): Promise<T>;
    };
  }
}

type DesktopCommands = {
  desktop_pick_workspace: string | null;
  desktop_restart: void;
  desktop_request_notifications: boolean;
  desktop_save_artifact: void;
};

export function isDesktopRuntime(): boolean {
  return Boolean(window.__HUMAN_AGENT_DESKTOP__?.token);
}

export function focusApprovalCard(approvalId: string): boolean {
  const card = document.getElementById(`task-approval-${approvalId}`);
  if (!card) return false;
  card.closest("details")?.setAttribute("open", "");
  card.scrollIntoView({ block: "center" });
  card.focus({ preventScroll: true });
  return true;
}

export async function invokeDesktop<Command extends keyof DesktopCommands>(
  command: Command,
  args?: Record<string, unknown>,
): Promise<DesktopCommands[Command]> {
  if (!isDesktopRuntime() || !window.__TAURI_INTERNALS__) {
    throw new Error("请在 Human Agent 桌面应用中执行此操作。");
  }
  return window.__TAURI_INTERNALS__.invoke<DesktopCommands[Command]>(command, args);
}

export function fetchApi(url: string, init?: RequestInit): Promise<Response> {
  const token = window.__HUMAN_AGENT_DESKTOP__?.token;
  if (!token) return fetch(url, init);

  const destination = new URL(url, window.location.origin);
  if (
    destination.origin !== window.location.origin ||
    destination.username ||
    destination.password ||
    !destination.pathname.startsWith("/api/")
  ) {
    return Promise.reject(new Error("无效的桌面请求地址。"));
  }
  const headers = new Headers(init?.headers);
  headers.set("X-HA-Desktop-Token", token);
  return fetch(destination, { ...init, headers, mode: "same-origin", redirect: "error" });
}

export interface DesktopApprovalLink {
  sessionId: string | null;
  approvalId: string;
}


export function readDesktopApprovalLink(
  fields?: { session_id?: unknown; approval_id?: unknown },
): DesktopApprovalLink | null {
  if (!isDesktopRuntime()) return null;
  const query = fields ? null : new URLSearchParams(window.location.search);
  const approvalId = fields?.approval_id ?? query?.get("approval_id");
  const sessionId = fields?.session_id ?? query?.get("session_id") ?? query?.get("session");
  if (typeof approvalId !== "string" || !isSessionId(approvalId)) return null;
  return {
    approvalId,
    sessionId: typeof sessionId === "string" && isSessionId(sessionId) ? sessionId : null,
  };
}
