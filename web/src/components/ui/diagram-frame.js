// Loaded as a separate classic script inside DiagramPreview's sandbox.
(async () => {
  const pre = document.querySelector("pre");
  const source = pre.textContent.trim();
  const resize = () => parent.postMessage({ type: "diagram-size", height: document.body.offsetHeight + 28 }, "*");
  try {
    const unsafeDirective = (line) => {
      const value = line.trimStart().toLowerCase();
      return value.startsWith("---") || value.startsWith("%%{") ||
        (value.startsWith("click") && !value.slice(5, 6).trim());
    };
    if (source.length > 40000 || source.replaceAll("\r", "\n").replaceAll("\u2028", "\n")
      .replaceAll("\u2029", "\n").split("\n").some(unsafeDirective)) throw new Error("Unsupported directives");
    mermaid.initialize({
      startOnLoad: false, securityLevel: "strict", htmlLabels: false,
      theme: "neutral", maxEdges: 400, suppressErrorRendering: true,
      fontFamily: "system-ui, sans-serif",
    });
    const { svg } = await mermaid.render("preview", source);
    const template = document.createElement("template");
    template.innerHTML = svg;
    const drawing = template.content.querySelector("svg");
    if (!drawing) throw new Error("No diagram");
    drawing.querySelectorAll("a").forEach((a) => a.replaceWith(...a.childNodes));
    pre.replaceWith(drawing);
  } catch {
    pre.before("图表无法渲染，请检查下方 Mermaid 源码。");
  }
  new ResizeObserver(resize).observe(document.body);
  resize();
})();
