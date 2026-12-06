(() => {
  const canvas = document.getElementById("neural-canvas");
  const ctx = canvas.getContext("2d");

  const state = {
    neurons: [],
    synapses: [],
    litNodeIds: new Map(),
    litEdgeIds: new Set(),
    nodePositions: new Map(),
    selectedNeuron: null,
    dnd: false,
    ripples: [],
    hoverId: null,
    size: { w: 0, h: 0 },
  };

  const TYPE_STYLE = {
    concept: { rgb: [56, 189, 248], label: "概念入口" },
    habit:   { rgb: [251, 191, 36], label: "习惯节点" },
    organ:   { rgb: [45, 212, 191], label: "手脚专员" },
    peer:    { rgb: [167, 139, 250], label: "人脉行家" },
  };
  const HOT = [255, 214, 120];

  const rgba = (c, a) => `rgba(${c[0]},${c[1]},${c[2]},${a})`;
  function hash(str, salt = 0) {
    let h = 2166136261 ^ salt;
    for (let i = 0; i < str.length; i++) h = Math.imul(h ^ str.charCodeAt(i), 16777619);
    return ((h >>> 0) % 10000) / 10000;
  }

  // 背景漂浮的微粒（神经胶质细胞 / 星尘）
  const dust = Array.from({ length: 70 }, (_, i) => ({
    x: hash("dx" + i), y: hash("dy" + i), r: 0.4 + hash("dr" + i) * 1.3,
    s: 0.02 + hash("ds" + i) * 0.05, p: hash("dp" + i) * 6.28,
  }));

  function resizeCanvas() {
    const rect = canvas.parentElement.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    canvas.width = rect.width * dpr;
    canvas.height = rect.height * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    state.size = { w: rect.width, h: rect.height };
    layoutNeurons(rect.width, rect.height);
  }

  function layoutNeurons(w, h) {
    const old = state.nodePositions;
    const next = new Map();
    const cols = { concept: [], habit: [], right: [] };
    for (const n of state.neurons) {
      if (n.neuron_type === "concept") cols.concept.push(n);
      else if (n.neuron_type === "habit") cols.habit.push(n);
      else cols.right.push(n);
    }
    const colX = { concept: w * 0.16, habit: w * 0.5, right: w * 0.84 };
    for (const [key, list] of Object.entries(cols)) {
      const count = list.length || 1;
      list.forEach((n, idx) => {
        const id = n.neuron_id;
        const bx = colX[key] + (hash(id, 1) - 0.5) * w * 0.12;
        const by = ((idx + 1) / (count + 1)) * (h - 70) + 40 + (hash(id, 2) - 0.5) * 22;
        const prev = old.get(id);
        next.set(id, {
          bx, by, x: prev ? prev.x : bx, y: prev ? prev.y : by, r: 15 + (hash(id, 3) * 4),
          neuron: n, phase: hash(id, 4) * 6.28,
          dendrites: Array.from({ length: 7 + Math.floor(hash(id, 5) * 4) }, (_, k) => ({
            a: (k / 9) * 6.28 + hash(id, 10 + k) * 0.8,
            len: 16 + hash(id, 30 + k) * 20,
            bend: (hash(id, 50 + k) - 0.5) * 1.4,
          })),
        });
      });
    }
    state.nodePositions = next;
  }

  // 贝塞尔轴突：控制点沿法线偏移，形成弯曲的长突触
  function axon(p1, p2, id, t) {
    const dx = p2.x - p1.x, dy = p2.y - p1.y;
    const len = Math.hypot(dx, dy) || 1;
    const nx = -dy / len, ny = dx / len;
    const bow = (hash(id, 7) - 0.5) * 0.55 * len + Math.sin(t * 0.0006 + hash(id, 8) * 6) * 8;
    return {
      x0: p1.x, y0: p1.y, x2: p2.x, y2: p2.y,
      cx: (p1.x + p2.x) / 2 + nx * bow, cy: (p1.y + p2.y) / 2 + ny * bow,
    };
  }
  function bez(a, u) {
    const v = 1 - u;
    return {
      x: v * v * a.x0 + 2 * v * u * a.cx + u * u * a.x2,
      y: v * v * a.y0 + 2 * v * u * a.cy + u * u * a.y2,
    };
  }

  function drawBackground(w, h, t) {
    const g = ctx.createRadialGradient(w / 2, h / 2, 10, w / 2, h / 2, Math.max(w, h) * 0.75);
    g.addColorStop(0, "#0f1b3a");
    g.addColorStop(1, "#04070f");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, w, h);
    for (const d of dust) {
      const x = ((d.x + t * 0.000004 * d.s * 60) % 1) * w;
      const y = d.y * h + Math.sin(t * 0.0005 + d.p) * 6;
      ctx.beginPath();
      ctx.arc(x, y, d.r, 0, 6.28);
      ctx.fillStyle = `rgba(148,197,255,${0.12 + 0.18 * Math.sin(t * 0.001 * d.s * 30 + d.p) ** 2})`;
      ctx.fill();
    }
  }

  function render(t) {
    const { w, h } = state.size;
    if (!w) return;
    drawBackground(w, h, t);

    // 区域标题
    ctx.font = "600 11px 'PingFang SC', sans-serif";
    ctx.textAlign = "center";
    ctx.fillStyle = "rgba(148,163,184,0.55)";
    ctx.fillText("树突概念区", w * 0.16, 20);
    ctx.fillText("经验与习惯脑区", w * 0.5, 20);
    ctx.fillText("躯体手脚 & 人脉区", w * 0.84, 20);

    // 神经元缓慢漂浮
    for (const p of state.nodePositions.values()) {
      p.x = p.bx + Math.sin(t * 0.0007 + p.phase) * 7;
      p.y = p.by + Math.cos(t * 0.0006 + p.phase * 1.3) * 7;
    }

    ctx.globalCompositeOperation = "lighter";

    // —— 突触 / 轴突 ——
    const pulses = [];
    for (const syn of state.synapses) {
      if (syn.status === "expired" || syn.valid_until) continue;
      const p1 = state.nodePositions.get(syn.from_id);
      const p2 = state.nodePositions.get(syn.to_id);
      if (!p1 || !p2) continue;
      const a = axon(p1, p2, syn.edge_id, t);
      const lit = state.litEdgeIds.has(syn.edge_id);
      const trial = syn.status === "trial";
      const base = TYPE_STYLE[p1.neuron.neuron_type]?.rgb || [100, 150, 220];
      const col = lit ? HOT : base;

      ctx.save();
      if (trial) ctx.setLineDash([3, 7]);
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(a.x0, a.y0);
      ctx.quadraticCurveTo(a.cx, a.cy, a.x2, a.y2);
      if (lit) { // 外层辉光
        ctx.lineWidth = 7 + syn.weight * 6;
        ctx.strokeStyle = rgba(col, 0.12);
        ctx.stroke();
      }
      ctx.lineWidth = lit ? 1.8 + syn.weight * 3 : 0.7 + syn.weight * 2.4;
      ctx.strokeStyle = rgba(col, lit ? 0.9 : trial ? 0.22 : 0.34);
      ctx.stroke();
      ctx.restore();

      // 沿突触流动的脉冲粒子
      const count = lit ? 4 : (trial ? 0 : 1);
      const speed = lit ? 0.00055 : 0.00016 + syn.weight * 0.0001;
      for (let k = 0; k < count; k++) {
        const u = ((t * speed + k / count + hash(syn.edge_id, 9)) % 1);
        pulses.push({ a, u, col, lit, w: syn.weight });
      }
      if (lit) syn._mid = { a, w: syn.weight };
      else syn._mid = null;
    }

    for (const p of pulses) {
      for (let tail = 0; tail < (p.lit ? 6 : 3); tail++) { // 拖尾
        const uu = p.u - tail * (p.lit ? 0.018 : 0.012);
        if (uu < 0) continue;
        const pt = bez(p.a, uu);
        const rad = (p.lit ? 3.6 : 2) * (1 - tail * 0.14);
        const g = ctx.createRadialGradient(pt.x, pt.y, 0, pt.x, pt.y, rad * 4);
        g.addColorStop(0, rgba(p.lit ? [255, 245, 210] : p.col, (p.lit ? 0.95 : 0.55) * (1 - tail * 0.17)));
        g.addColorStop(1, rgba(p.col, 0));
        ctx.fillStyle = g;
        ctx.beginPath();
        ctx.arc(pt.x, pt.y, rad * 4, 0, 6.28);
        ctx.fill();
      }
    }

    // —— 神经元 ——
    for (const pos of state.nodePositions.values()) {
      const n = pos.neuron;
      const st = TYPE_STYLE[n.neuron_type] || TYPE_STYLE.concept;
      const energy = state.litNodeIds.get(n.neuron_id) || 0;
      const lit = energy > 0;
      const col = lit ? HOT : st.rgb;
      const beat = 1 + 0.08 * Math.sin(t * (lit ? 0.008 : 0.002) + pos.phase);
      const R = pos.r * beat;

      // 树突
      ctx.lineCap = "round";
      for (const d of pos.dendrites) {
        const sway = Math.sin(t * 0.0012 + pos.phase + d.a) * 0.18;
        const ang = d.a + sway;
        const L = d.len * (lit ? 1.35 : 1);
        const sx = pos.x + Math.cos(ang) * R * 0.8, sy = pos.y + Math.sin(ang) * R * 0.8;
        const mx = pos.x + Math.cos(ang + d.bend * 0.4) * (R + L * 0.55);
        const my = pos.y + Math.sin(ang + d.bend * 0.4) * (R + L * 0.55);
        const ex = pos.x + Math.cos(ang + d.bend) * (R + L);
        const ey = pos.y + Math.sin(ang + d.bend) * (R + L);
        ctx.beginPath();
        ctx.moveTo(sx, sy);
        ctx.quadraticCurveTo(mx, my, ex, ey);
        ctx.strokeStyle = rgba(col, lit ? 0.7 : 0.38);
        ctx.lineWidth = lit ? 1.4 : 1;
        ctx.stroke();
        // 分叉小枝
        ctx.beginPath();
        ctx.moveTo(mx, my);
        ctx.lineTo(mx + Math.cos(ang + 0.9) * L * 0.35, my + Math.sin(ang + 0.9) * L * 0.35);
        ctx.lineWidth = 0.7;
        ctx.stroke();
      }

      // 光晕
      const glowR = R * (lit ? 4.6 + energy * 1.2 : 2.8);
      const gl = ctx.createRadialGradient(pos.x, pos.y, R * 0.4, pos.x, pos.y, glowR);
      gl.addColorStop(0, rgba(col, lit ? 0.55 : 0.22));
      gl.addColorStop(1, rgba(col, 0));
      ctx.fillStyle = gl;
      ctx.beginPath();
      ctx.arc(pos.x, pos.y, glowR, 0, 6.28);
      ctx.fill();

      // 胞体
      const body = ctx.createRadialGradient(pos.x - R * 0.3, pos.y - R * 0.3, 1, pos.x, pos.y, R);
      body.addColorStop(0, rgba([255, 255, 255], lit ? 0.95 : 0.7));
      body.addColorStop(0.45, rgba(col, 0.9));
      body.addColorStop(1, rgba(col.map((v) => v * 0.45), 0.9));
      ctx.fillStyle = body;
      ctx.beginPath();
      ctx.arc(pos.x, pos.y, R, 0, 6.28);
      ctx.fill();

      // 选中环
      if (state.selectedNeuron && state.selectedNeuron.neuron_id === n.neuron_id) {
        ctx.beginPath();
        ctx.arc(pos.x, pos.y, R + 7 + Math.sin(t * 0.005) * 1.5, 0, 6.28);
        ctx.strokeStyle = "rgba(255,255,255,0.85)";
        ctx.lineWidth = 1.5;
        ctx.stroke();
      }
    }

    // 激活涟漪
    state.ripples = state.ripples.filter((r) => t - r.t0 < 1600);
    for (const r of state.ripples) {
      const pos = state.nodePositions.get(r.id);
      if (!pos) continue;
      const k = (t - r.t0) / 1600;
      ctx.beginPath();
      ctx.arc(pos.x, pos.y, pos.r + k * 70, 0, 6.28);
      ctx.strokeStyle = rgba(HOT, 0.6 * (1 - k));
      ctx.lineWidth = 2 * (1 - k) + 0.5;
      ctx.stroke();
    }

    ctx.globalCompositeOperation = "source-over";

    // 点亮突触的权重标签 + 神经元名称
    for (const syn of state.synapses) {
      if (!syn._mid) continue;
      const m = bez(syn._mid.a, 0.5);
      const txt = `${Math.round(syn._mid.w * 100)}`;
      ctx.font = "700 10px 'PingFang SC', sans-serif";
      ctx.fillStyle = "rgba(15,23,42,0.85)";
      ctx.beginPath();
      ctx.arc(m.x, m.y, 10, 0, 6.28);
      ctx.fill();
      ctx.fillStyle = "#fde68a";
      ctx.textAlign = "center";
      ctx.fillText(txt, m.x, m.y + 3.5);
    }
    for (const pos of state.nodePositions.values()) {
      const lit = (state.litNodeIds.get(pos.neuron.neuron_id) || 0) > 0;
      const hov = state.hoverId === pos.neuron.neuron_id;
      ctx.font = `${lit || hov ? 700 : 600} 12px 'PingFang SC', sans-serif`;
      ctx.textAlign = "center";
      ctx.fillStyle = lit ? "#fde68a" : hov ? "#ffffff" : "rgba(203,213,225,0.9)";
      ctx.fillText(pos.neuron.title, pos.x, pos.y + pos.r + 38);
    }
  }

  function drawGraph() {
    if (diagnostics.open && reducedMotion.matches) render(0);
  }

  canvas.addEventListener("mousemove", (ev) => {
    const rect = canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left, my = ev.clientY - rect.top;
    state.hoverId = null;
    for (const pos of state.nodePositions.values()) {
      if ((mx - pos.x) ** 2 + (my - pos.y) ** 2 <= (pos.r + 10) ** 2) state.hoverId = pos.neuron.neuron_id;
    }
  });

  canvas.addEventListener("click", (ev) => {
    const rect = canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left;
    const my = ev.clientY - rect.top;
    for (const pos of state.nodePositions.values()) {
      const dx = mx - pos.x;
      const dy = my - pos.y;
      if (dx * dx + dy * dy <= (pos.r + 8) * (pos.r + 8)) {
        state.selectedNeuron = pos.neuron;
        renderInspector(pos.neuron);
        drawGraph();
        return;
      }
    }
  });

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function renderInspector(neuron) {
    const node = document.getElementById("node-inspector");
    node.replaceChildren(
      element("strong", "", neuron.title),
      document.createElement("br"),
      document.createTextNode(neuron.core_summary),
    );
    if (neuron.doc_path) {
      node.append(document.createElement("br"), element("code", "", neuron.doc_path));
    }
  }

  function renderLitNotes(topNodes) {
    document.getElementById("lit-notes-list").replaceChildren(
      ...topNodes.map(({ neuron }) => element("p", "", neuron.title)),
    );
  }

  const taskLabels = {
    running: "进行中",
    held: "待审批",
    completed: "已完成",
    needs_input: "待补充",
    failed: "未完成",
    cancelled: "已取消",
  };
  const tasks = new Map();
  const taskBoard = document.getElementById("task-board-list");
  const taskPreview = document.getElementById("task-preview");
  const isOpenTask = (status) => status === "running" || status === "held";

  function upsertTask(task) {
    const previous = tasks.get(task.task_id);
    let card = previous?.card;
    const isNew = !card;
    if (isNew) {
      card = element("details", "task-card");
      card.dataset.taskId = task.task_id;
    }
    card.dataset.status = task.status;
    if (isNew || isOpenTask(task.status) !== isOpenTask(previous.task.status)) {
      const firstFinished = Array.from(taskBoard.children).find(
        (other) => other !== card && !isOpenTask(other.dataset.status),
      );
      if (isOpenTask(task.status)) taskBoard.prepend(card);
      else taskBoard.insertBefore(card, firstFinished || null);
    }
    const summary = element("summary");
    summary.append(
      element("span", "task-name", task.organ_name),
      element("span", "task-status", taskLabels[task.status]),
      element("span", "task-request", task.request),
      element("span", "task-current", task.one_line_status),
    );
    if (isNew) card.append(summary);
    else card.firstElementChild.replaceChildren(...summary.children);

    const steps = element("ol", "task-steps");
    for (const step of task.activity || []) steps.append(element("li", "", step));
    const files = element("div", "task-files");
    for (const [index, path] of (task.artifact_paths || []).entries()) {
      const link = element("a", "", path.split("/").pop());
      link.href = `/api/task-files/${encodeURIComponent(task.task_id)}/${index}`;
      link.download = "";
      files.append(link);
    }
    while (card.children.length > 1) card.lastElementChild.remove();
    if (steps.children.length) card.append(steps);
    if (files.children.length) card.append(files);
    tasks.set(task.task_id, { task, card });
  }

  function refreshTaskPreview() {
    document.getElementById("empty-tasks").hidden = tasks.size > 0;
    const active = [...tasks.values()].filter(({ task }) => task.status === "running");
    taskPreview.hidden = !active.length;
    if (active.length) {
      const { task } = active.at(-1);
      taskPreview.textContent = active.length === 1
        ? `${task.organ_name} · ${task.one_line_status}`
        : `${active.length} 个专员任务进行中`;
    }
    const finished = Array.from(taskBoard.children).filter((card) =>
      !isOpenTask(card.dataset.status),
    );
    for (const card of finished.slice(12)) {
      tasks.delete(card.dataset.taskId);
      card.remove();
    }
  }

  const holdList = document.getElementById("spinal-banner");
  const held = new Map();

  function trackHold(hold) {
    held.set(hold.task_id, hold);
    if (hold.parent_task_id) return;
    upsertTask({
      ...hold, status: "held", request: hold.user_request,
      organ_name: hold.organ_name || "专员", one_line_status: "等待你的决定",
    });
  }

  function renderApprovals() {
    holdList.hidden = !held.size;
    holdList.replaceChildren();
    for (const hold of held.values()) {
      const item = element("details", "approval");
      item.open = true;
      item.append(element("summary", "", "需要批准"));
      if (hold.reason) item.append(element("p", "", hold.reason));
      if (hold.user_request) item.append(element("p", "", `你的请求：${hold.user_request}`));
      item.append(element("p", "", `批准后会执行：${hold.instruction}`));
      const actions = element("div", "approval-actions");
      const message = element("p", "muted");
      message.setAttribute("role", "status");
      for (const [approved, label] of [[true, "批准"], [false, "拒绝"]]) {
        const button = element("button", approved ? "btn" : "btn btn-coral", label);
        button.addEventListener("click", async () => {
          for (const sibling of actions.children) sibling.disabled = true;
          try {
            await post("/api/approve", { task_id: hold.task_id, approved });
          } catch (error) {
            message.textContent = error.message === "HTTP 409" ? "这条审批已经处理。" : "提交失败，请重试。";
            for (const sibling of actions.children) sibling.disabled = false;
          }
        });
        actions.append(button);
      }
      item.append(actions, message);
      holdList.append(item);
    }
  }

  const chat = document.getElementById("chat-messages");
  const emptyChat = document.getElementById("empty-chat");
  const input = document.getElementById("chat-input");
  const replyStatus = document.getElementById("reply-status");
  const pending = new Set();
  const submitted = new Set();
  const renderedUsers = new Map();
  const renderedReplies = new Map();
  let failedDraft;
  let snapshotInstance;

  function appendChat(role, text, lamp = "yellow") {
    if (!text) return;
    const wasNearEnd = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 60;
    emptyChat.hidden = true;
    const kind = role === "user" ? "msg-user" : "msg-bot";
    const node = element("div", `msg ${kind} lamp-${lamp}`, text);
    chat.append(node);
    if (wasNearEnd || role === "user") chat.scrollTop = chat.scrollHeight;
    return node;
  }

  function renderPending() {
    replyStatus.hidden = !pending.size;
    replyStatus.textContent = pending.size > 1 ? `正在处理 ${pending.size} 条消息` : "正在回复…";
  }

  function applyConversationEvent(ev) {
    if (ev.kind === "user_message") {
      const id = ev.payload.request_id || ev.event_id;
      if (renderedUsers.get(id)?.dataset.received !== "true") pending.add(id);
      if (!renderedUsers.has(id)) {
        renderedUsers.set(id, appendChat("user", ev.payload.text));
      }
      const node = renderedUsers.get(id);
      node.dataset.received = "true";
      return node;
    }
    pending.delete(ev.payload.reply_to);
    if (!renderedReplies.has(ev.event_id)) {
      renderedReplies.set(ev.event_id, appendChat("assistant", ev.payload.text, ev.lamp));
    }
    return renderedReplies.get(ev.event_id);
  }

  async function post(path, payload = {}) {
    const response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
  }

  async function sendMessage(text) {
    const requestId = failedDraft?.text === text ? failedDraft.id : crypto.randomUUID();
    failedDraft = undefined;
    submitted.add(requestId);
    pending.add(requestId);
    if (!renderedUsers.has(requestId)) renderedUsers.set(requestId, appendChat("user", text));
    renderPending();
    try {
      await post("/api/chat", { text, request_id: requestId });
    } catch {
      if (renderedUsers.get(requestId)?.dataset.received !== "true" && pending.delete(requestId)) {
        appendChat("assistant", "发送失败，请检查连接后重试。", "red");
        if (!input.value) {
          failedDraft = { text, id: requestId };
          input.value = text;
        }
      }
    } finally {
      submitted.delete(requestId);
      renderPending();
    }
  }

  const form = document.getElementById("chat-form");
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    input.value = "";
    input.focus();
    sendMessage(text);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  document.querySelectorAll("[data-prompt]").forEach((button) => {
    button.addEventListener("click", () => {
      sendMessage(button.dataset.prompt);
      input.focus();
    });
  });

  const diagnostics = document.getElementById("diagnostics");
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  let graphFrame;
  let graphFetch;
  let graphDirty = false;

  function applyGraph(data) {
    state.neurons = data.neurons;
    state.synapses = data.synapses;
    if (diagnostics.open) {
      resizeCanvas();
      drawGraph();
    }
  }

  async function refreshGraph() {
    if (!diagnostics.open || graphFetch) return;
    graphFetch = true;
    try {
      const response = await fetch("/api/state");
      if (response.ok) {
        applyGraph(await response.json());
        graphDirty = false;
      }
    } finally {
      graphFetch = false;
    }
  }

  function activateGraph(payload) {
    state.litNodeIds.clear();
    state.litEdgeIds.clear();
    for (const item of payload.top_nodes) {
      state.litNodeIds.set(item.neuron.neuron_id, item.energy);
      state.ripples.push({ id: item.neuron.neuron_id, t0: performance.now() });
    }
    for (const id of payload.traversed_edges) state.litEdgeIds.add(id);
    document.getElementById("activation-stat").textContent = `${payload.top_nodes.length} 个节点激活`;
    renderLitNotes(payload.top_nodes);
    drawGraph();
  }

  function appendEventLog(ev) {
    const log = document.getElementById("event-stream-list");
    log.prepend(element("p", "log-item", `${ev.kind} · ${ev.source}`));
    if (log.childElementCount > 25) log.lastElementChild.remove();
  }

  function animateGraph(t) {
    render(t);
    graphFrame = requestAnimationFrame(animateGraph);
  }

  diagnostics.addEventListener("toggle", () => {
    cancelAnimationFrame(graphFrame);
    if (diagnostics.open) {
      resizeCanvas();
      drawGraph();
      if (graphDirty) refreshGraph().catch(() => {});
      if (!reducedMotion.matches) graphFrame = requestAnimationFrame(animateGraph);
    }
  });
  window.addEventListener("resize", () => {
    if (diagnostics.open) {
      resizeCanvas();
      drawGraph();
    }
  });

  function updateDnd(enabled) {
    state.dnd = enabled;
    document.getElementById("btn-dnd").setAttribute("aria-pressed", String(enabled));
  }

  const controlNote = document.getElementById("control-note");
  function bindControl(id, action) {
    const button = document.getElementById(id);
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const message = await action();
        controlNote.textContent = message || "";
        controlNote.hidden = !message;
      } catch {
        controlNote.textContent = "请求失败，请重试。";
        controlNote.hidden = false;
      } finally {
        button.disabled = false;
      }
    });
  }

  bindControl("btn-dnd", async () => {
    const data = await post("/api/dnd", { enabled: !state.dnd });
    updateDnd(data.focus_dnd_mode);
  });
  bindControl("btn-sleep", async () => {
    const { report } = await post("/api/sleep");
    return report.summary;
  });
  bindControl("btn-patrol-ok", () => post("/api/patrol", { anomaly: false }).then(() => ""));
  bindControl("btn-patrol-err", () => post("/api/patrol", { anomaly: true }).then(() => ""));

  const connection = document.getElementById("connection-status");
  function applySnapshot(event) {
    const data = JSON.parse(event.data);
    const status = data.status;
    connection.textContent = status.llm_provider.startsWith("local-heuristic") ? "离线模式" : "已连接";
    document.getElementById("provider-pill").textContent = status.llm_provider;
    applyGraph(data);
    updateDnd(status.focus_dnd_mode);
    if (snapshotInstance && data.instance_id !== snapshotInstance) {
      for (const id of pending) if (!submitted.has(id)) pending.delete(id);
    }
    snapshotInstance = data.instance_id;
    const history = data.conversation.map(applyConversationEvent).filter(Boolean);
    chat.append(...history);
    for (const id of pending) {
      const node = renderedUsers.get(id);
      if (node && node.dataset.received !== "true") chat.append(node);
    }
    renderPending();

    const previous = new Set(tasks.keys());
    for (const task of [...status.recent_tasks].reverse().concat(status.active_tasks)) {
      previous.delete(task.task_id);
      upsertTask(task);
    }
    held.clear();
    for (const hold of status.held_approvals) {
      previous.delete(hold.task_id);
      trackHold(hold);
    }
    for (const id of previous) {
      tasks.get(id)?.card.remove();
      tasks.delete(id);
    }
    const order = [...status.held_approvals.filter((hold) => !hold.parent_task_id),
      ...status.active_tasks, ...status.recent_tasks];
    for (const { task_id } of order) taskBoard.append(tasks.get(task_id).card);
    renderApprovals();
    refreshTaskPreview();
    for (const ev of data.recent_events) appendEventLog(ev);
  }
  function receiveEvent(message) {
    const ev = JSON.parse(message.data);
    appendEventLog(ev);
    const { kind, payload } = ev;
    if (kind === "user_message" || kind === "brain_reply") {
      applyConversationEvent(ev);
      renderPending();
    } else if (kind === "neuron_activated") {
      activateGraph(payload);
    } else if (kind === "spinal_hold") {
      trackHold(payload);
      renderApprovals();
      refreshTaskPreview();
    } else if (kind === "spinal_released") {
      if (held.delete(payload.task_id)) renderApprovals();
    } else if (["organ_dispatch", "organ_progress", "organ_result"].includes(kind)) {
      const task = kind === "organ_dispatch" ? payload : payload.task;
      if (held.delete(task.task_id)) renderApprovals();
      upsertTask(task);
      refreshTaskPreview();
    } else if (kind === "synapse_updated" || kind === "sleep_report") {
      graphDirty = true;
      refreshGraph().catch(() => {});
    }
  }

  function openStream() {
    const stream = new EventSource("/api/events");
    stream.addEventListener("snapshot", applySnapshot);
    stream.onmessage = receiveEvent;
    stream.onerror = () => {
      connection.textContent = "正在重新连接";
      if (stream.readyState === EventSource.CLOSED) setTimeout(openStream, 1500);
    };
  }

  openStream();
})();
