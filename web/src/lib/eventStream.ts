import { fetchApi, isDesktopRuntime } from "@/lib/desktop";

const MAX_EVENT_LENGTH = 16 * 1024 * 1024;
const RECONNECT_DELAY_MS = 2500;

class DesktopEventStream extends EventTarget {
  onmessage: ((event: MessageEvent<string>) => void) | null = null;
  onerror: (() => void) | null = null;

  private readonly controller = new AbortController();
  private retry: number | null = null;

  constructor(private readonly url: string) {
    super();
    void this.connect();
  }

  close() {
    this.controller.abort();
    if (this.retry !== null) window.clearTimeout(this.retry);
  }

  private async connect() {
    const signal = this.controller.signal;
    try {
      const response = await fetchApi(this.url, {
        signal,
        headers: { Accept: "text/event-stream" },
        cache: "no-store",
      });
      if (!response.ok || !response.body || response.headers.get("Content-Type")?.split(";", 1)[0].trim().toLowerCase() !== "text/event-stream") {
        await response.body?.cancel();
        throw new Error("实时事件流不可用。");
      }
      await this.read(response.body);
    } catch {
      // The store reports reconnection and refreshes from the next snapshot.
    }
    if (signal.aborted) return;
    this.onerror?.();
    if (!signal.aborted) {
      this.retry = window.setTimeout(() => {
        this.retry = null;
        void this.connect();
      }, RECONNECT_DELAY_MS);
    }
  }

  private async read(body: ReadableStream<Uint8Array>) {
    const reader = body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let skipLineFeed = false;
    let type = "";
    let size = 0;
    let data: string[] = [];

    const readLine = (line: string) => {
      if (!line) {
        if (data.length) {
          const event = new MessageEvent<string>(type || "message", { data: data.join("\n") });
          if (!type || type === "message") this.onmessage?.(event);
          this.dispatchEvent(event);
        }
        data = [];
        size = 0;
        type = "";
        return;
      }
      if (line.startsWith(":")) return;
      const colon = line.indexOf(":");
      const field = colon < 0 ? line : line.slice(0, colon);
      const rawValue = colon < 0 ? "" : line.slice(colon + 1);
      const value = rawValue.startsWith(" ") ? rawValue.slice(1) : rawValue;
      if (field === "event") type = value;
      if (field === "data") {
        size += value.length + 1;
        if (size > MAX_EVENT_LENGTH) throw new Error("实时事件超过大小限制。");
        data.push(value);
      }
    };

    try {
      while (!this.controller.signal.aborted) {
        const { value, done } = await reader.read();
        if (done) return;

        let text = decoder.decode(value, { stream: true });
        if (!text) continue;
        if (skipLineFeed && text.startsWith("\n")) text = text.slice(1);
        skipLineFeed = text.endsWith("\r");

        buffer += text;
        let start = 0;
        for (const match of buffer.matchAll(/\r\n|[\r\n]/g)) {
          readLine(buffer.slice(start, match.index));
          start = match.index + match[0].length;
          if (this.controller.signal.aborted) return;
        }
        buffer = buffer.slice(start);
        if (buffer.length > MAX_EVENT_LENGTH) throw new Error("实时事件行超过大小限制。");
      }
    } finally {
      void reader.cancel().catch(() => undefined);
      reader.releaseLock();
    }
  }
}

export type AppEventStream = EventSource | DesktopEventStream;

export function openEventStream(url: string): AppEventStream {
  return isDesktopRuntime() ? new DesktopEventStream(url) : new EventSource(url);
}
