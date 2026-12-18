/// <reference types="vite/client" />
import { useEffect, useRef, useState } from "react";
import renderer from "./diagram-frame.js?raw";

function sandboxPage(source: string, library: string) {
  const nonce = Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2, "0")).join("");
  const safe = source.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;");
  const script = (code: string) => `<script nonce="${nonce}">${code.replace(/<\/script/gi, "<\\/script")}</script>`;
  return `<!doctype html><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">
    <style>body{margin:12px;color:#25364b;font:14px system-ui;background:white}svg{display:block;margin:auto;max-width:100%;height:auto}pre{white-space:pre-wrap}</style>
    <pre>${safe}</pre>${script(library)}${script(renderer)}`;
}

/** Diagram text is data, never script. The opaque frame has no network permissions. */
export function DiagramPreview({ source }: { source: string }) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [height, setHeight] = useState(260);
  const [html, setHtml] = useState("");
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let cancelled = false;
    const update = (event: MessageEvent) => {
      if (!frame.current || event.source !== frame.current.contentWindow || event.data?.type !== "diagram-size") return;
      if (Number.isFinite(event.data.height)) setHeight(Math.max(140, Math.min(900, event.data.height)));
    };
    window.addEventListener("message", update);
    import("mermaid/dist/mermaid.min.js?raw").then(({ default: library }) => {
      if (!cancelled) setHtml(sandboxPage(source, library));
    }).catch(() => { if (!cancelled) setFailed(true); });
    return () => { cancelled = true; window.removeEventListener("message", update); };
  }, [source]);
  if (failed) return <div>图表加载失败，请切换到源码查看。</div>;
  return <iframe ref={frame} title="Mermaid 流程图" sandbox="allow-scripts" referrerPolicy="no-referrer"
    loading="lazy" srcDoc={html} className="my-4 w-full rounded-xl border border-[var(--border-subtle)]" style={{ height }} />;
}
