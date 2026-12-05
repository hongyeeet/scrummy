/* F2 Meeting Room + Gemini 4 Live Audio + Live Knowledge Graph + F4 Memory UI */

const state = {
  meetingId: null,
  ws: null,
  recording: false,
  audioCtx: null,
  mediaStream: null,
  processor: null,
  playCtx: null,
  nextPlayTime: 0,
  members: [],
  activeSpeaker: "Auto",
  flags: [],
  graph: { nodes: [], edges: [], critical_path_ids: [], slack_min: null },
};

const SAMPLE_STANDUP = [
  "This is Ben speaking. I finished the event-sourced shared memory store and I am working on the Gemini 4 Live voice session now.",
  "Ben here, I am blocked on the Cloud Run deploy task because the MCP server still needs Bearer auth testing.",
  "This is Sarah speaking. Decision: let's use Gemini Decision 1 for all calibrated flag thresholds and keep Argon for structured extraction.",
  "Sarah here, the multi-agent rule checker depends on the Decision 1 team matching module finishing first.",
  "This is Alex speaking. Hard deadline: we must finish the Cloud Run deploy and 3-minute demo video by 3:30 pm today.",
].join("\n");

const $ = (id) => document.getElementById(id);

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

async function init() {
  bindEvents();
  const [meta, ctx, graph] = await Promise.all([
    api("/api/meta"),
    api("/api/context"),
    api("/api/graph"),
  ]);
  $("badge-live").textContent = meta.models.live || "gemini-4-live";
  if (ctx.project) $("project-goal").textContent = `${ctx.project.name} — ${ctx.project.goal}`;
  $("memory-version").textContent = `Memory v${ctx.memory_version}`;
  state.members = ctx.members || [];
  renderSpeakerChips();
  updateGraph(graph);
}

function bindEvents() {
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      const tab = btn.dataset.tab;
      $("view-meeting").classList.toggle("hidden", tab !== "meeting");
      $("view-memory").classList.toggle("hidden", tab !== "memory");
      if (tab === "memory") loadMemory();
    });
  });

  $("btn-start-meeting").addEventListener("click", startMeeting);
  $("btn-end-meeting").addEventListener("click", endMeeting);
  $("btn-mic").addEventListener("click", toggleMic);
  $("btn-send-utterance").addEventListener("click", sendTypedUtterance);
  $("utterance-input").addEventListener("keydown", (e) => { if (e.key === "Enter") sendTypedUtterance(); });
  $("btn-sample-transcript").addEventListener("click", () => { $("bulk-transcript").value = SAMPLE_STANDUP; });
  $("btn-run-bulk").addEventListener("click", runBulkTranscript);
  $("btn-ask").addEventListener("click", askScrumMaster);
  $("ask-input").addEventListener("keydown", (e) => { if (e.key === "Enter") askScrumMaster(); });
  $("btn-lead-next").addEventListener("click", leadNextItem);
  $("btn-refresh-memory").addEventListener("click", loadMemory);
  $("btn-force-digest").addEventListener("click", forceDigest);
  $("btn-recall").addEventListener("click", runSemanticRecall);
  $("recall-input").addEventListener("keydown", (e) => { if (e.key === "Enter") runSemanticRecall(); });
  $("btn-clear-recall").addEventListener("click", () => {
    $("recall-input").value = "";
    $("recall-results").classList.add("hidden");
  });
  $("btn-add-memory").addEventListener("click", addManualMemory);
  document.querySelectorAll("#mem-status-filters .chip").forEach((c) => {
    c.addEventListener("click", () => {
      document.querySelectorAll("#mem-status-filters .chip").forEach((x) => x.classList.remove("active"));
      c.classList.add("active");
      state.memStatusFilter = c.dataset.status;
      loadMemory();
    });
  });
}

function renderSpeakerChips() {
  const names = ["Auto", ...state.members.map((m) => m.name)];
  const wrap = $("speaker-chips");
  wrap.innerHTML = "";
  names.forEach((name) => {
    const chip = document.createElement("button");
    chip.className = "chip" + (state.activeSpeaker === name ? " active" : "");
    chip.textContent = name;
    chip.onclick = async () => {
      state.activeSpeaker = name;
      renderSpeakerChips();
      if (state.meetingId && name !== "Auto") {
        await api(`/api/meetings/${state.meetingId}/speaker`, {
          method: "POST",
          body: JSON.stringify({ speaker: name }),
        });
      }
    };
    wrap.appendChild(chip);
  });
}

async function startMeeting() {
  const data = await api("/api/meetings", {
    method: "POST",
    body: JSON.stringify({ title: "Live Sprint Standup" }),
  });
  state.meetingId = data.meeting.id;
  state.flags = [];
  $("transcript-feed").innerHTML = "";
  ["btn-end-meeting", "btn-mic", "btn-send-utterance", "btn-run-bulk", "btn-ask", "btn-lead-next"].forEach(
    (id) => ($(id).disabled = false)
  );
  $("memory-version").textContent = `Memory v${data.context_version}`;
  updateGraph(data.knowledge_graph);
  renderCoverage(data.coverage);
  renderFlags();
  connectWebSocket(state.meetingId);
}

function connectWebSocket(meetingId) {
  if (state.ws) state.ws.close();
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const ws = new WebSocket(`${proto}//${location.host}/ws/meeting/${meetingId}`);
  state.ws = ws;

  ws.onopen = () => { $("ws-status").textContent = `Connected (${meetingId})`; };
  ws.onclose = () => { $("ws-status").textContent = "WebSocket disconnected"; };
  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "status") {
      $("ws-status").textContent = msg.message;
    } else if (msg.type === "error") {
      $("ws-status").textContent = msg.message;
    } else if (msg.type === "gate") {
      setGateUI(msg.speaking, msg.reason);
    } else if (msg.type === "interim_transcript") {
      $("interim-box").classList.remove("hidden");
      $("interim-box").textContent = `Listening: ${msg.text}`;
    } else if (msg.type === "agent_transcript") {
      appendUtterance({ speaker: "ScrumMaster Agent", speaker_source: "agent", text: msg.text, timestamp: new Date().toISOString() }, true);
      showAgentReply(msg.text);
    } else if (msg.type === "audio_out") {
      playPcm24k(msg.data);
    } else if (msg.type === "interrupted") {
      state.nextPlayTime = 0;
    } else if (msg.type === "pipeline_update") {
      $("interim-box").classList.add("hidden");
      handlePipelineUpdate(msg);
    }
  };
}

function setGateUI(speaking, reason) {
  const el = $("gate-indicator");
  el.classList.toggle("speaking", !!speaking);
  $("gate-text").textContent = speaking ? `SPEAKING (${reason})` : "SILENT BY DEFAULT";
}

function handlePipelineUpdate(data) {
  if (data.utterance) appendUtterance(data.utterance, false);
  if (data.active_speaker && data.active_speaker !== "Unknown") {
    state.activeSpeaker = data.active_speaker;
    renderSpeakerChips();
  }
  if (data.new_flags && data.new_flags.length) {
    data.new_flags.forEach((f) => {
      const idx = state.flags.findIndex((x) => x.id === f.id);
      if (idx >= 0) state.flags[idx] = f;
      else state.flags.unshift(f);
    });
    renderFlags();
  }
  if (data.knowledge_graph) updateGraph(data.knowledge_graph);
  if (data.coverage) renderCoverage(data.coverage);
  refreshMemoryBadge();
}

async function sendTypedUtterance() {
  const input = $("utterance-input");
  const text = input.value.trim();
  if (!text || !state.meetingId) return;
  input.value = "";
  const speaker = state.activeSpeaker === "Auto" ? null : state.activeSpeaker;
  const res = await api(`/api/meetings/${state.meetingId}/utterance`, {
    method: "POST",
    body: JSON.stringify({ text, speaker }),
  });
  handlePipelineUpdate(res);
}

async function runBulkTranscript() {
  const raw = $("bulk-transcript").value.trim();
  if (!raw || !state.meetingId) return;
  $("btn-run-bulk").disabled = true;
  try {
    const res = await api(`/api/meetings/${state.meetingId}/transcript`, {
      method: "POST",
      body: JSON.stringify({ transcript: raw }),
    });
    (res.utterances || []).forEach((u) => appendUtterance(u, false));
    (res.flags_created || []).forEach((f) => state.flags.unshift(f));
    renderFlags();
    if (res.active_speaker && res.active_speaker !== "Unknown") {
      state.activeSpeaker = res.active_speaker;
      renderSpeakerChips();
    }
    if (res.knowledge_graph) updateGraph(res.knowledge_graph);
    if (res.coverage) renderCoverage(res.coverage);
    refreshMemoryBadge();
  } finally {
    $("btn-run-bulk").disabled = false;
  }
}

async function askScrumMaster() {
  const q = $("ask-input").value.trim();
  if (!q || !state.meetingId) return;
  $("ask-input").value = "";
  if (state.ws && state.ws.readyState === WebSocket.OPEN && state.recording) {
    state.ws.send(JSON.stringify({ type: "ask", text: q }));
  }
  const res = await api(`/api/meetings/${state.meetingId}/ask`, {
    method: "POST",
    body: JSON.stringify({ question: q }),
  });
  showAgentReply(res.answer);
  appendUtterance({ speaker: "ScrumMaster Agent", speaker_source: "agent", text: res.answer, timestamp: new Date().toISOString() }, true);
}

async function leadNextItem() {
  if (!state.meetingId) return;
  if (state.ws && state.ws.readyState === WebSocket.OPEN && state.recording) {
    state.ws.send(JSON.stringify({ type: "lead_next" }));
  }
  const res = await api(`/api/meetings/${state.meetingId}/ask`, {
    method: "POST",
    body: JSON.stringify({
      question: "What critical backlog item or blocker has not been addressed yet, and who owns it?",
    }),
  });
  showAgentReply(res.answer);
  appendUtterance({ speaker: "ScrumMaster Agent", speaker_source: "agent", text: res.answer, timestamp: new Date().toISOString() }, true);
}

async function endMeeting() {
  if (!state.meetingId) return;
  if (state.recording) stopMic();
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify({ type: "recap" }));
  }
  const res = await api(`/api/meetings/${state.meetingId}/end`, { method: "POST" });
  showAgentReply(`Meeting Recap: ${res.summary.spoken_recap}`);
  refreshMemoryBadge();
}

function showAgentReply(text) {
  const box = $("agent-reply-box");
  box.classList.remove("hidden");
  box.textContent = text;
}

function appendUtterance(u, isAgent) {
  const feed = $("transcript-feed");
  const div = document.createElement("div");
  div.className = "utt" + (isAgent ? " agent" : "");
  const ts = (u.timestamp || "").slice(11, 19);
  div.innerHTML = `
    <div class="utt-meta">
      <span class="utt-speaker">${escapeHtml(u.speaker)}</span>
      <span><span class="utt-tag">${escapeHtml(u.speaker_source || "live")}</span> ${ts}</span>
    </div>
    <div>${escapeHtml(u.text)}</div>
  `;
  feed.appendChild(div);
  feed.scrollTop = feed.scrollHeight;
}

function renderFlags() {
  const types = ["blocker", "dependency", "deadline", "decision"];
  types.forEach((t) => {
    const items = state.flags.filter((f) => f.type === t && f.status !== "dismissed");
    $(`cnt-${t}`).textContent = items.length;
    const list = $(`list-${t}`);
    list.innerHTML = "";
    items.forEach((f) => {
      const card = document.createElement("div");
      card.className = `flag-card ${f.status} ${f.type}`;
      card.innerHTML = `
        <div class="flag-top">
          <span><strong>${escapeHtml(f.speaker)}</strong> · ${f.severity} · p=${f.p}</span>
          <span>${f.auto ? "AUTO" : f.status.toUpperCase()} · ${escapeHtml(f.model_used)}</span>
        </div>
        <div class="flag-text">${escapeHtml(f.text)}</div>
        <div class="flag-actions"></div>
      `;
      const actions = card.querySelector(".flag-actions");
      if (f.status === "proposed") {
        actions.appendChild(makeBtn("Confirm", () => flagAction(f.id, "confirm")));
        actions.appendChild(makeBtn("Dismiss", () => flagAction(f.id, "dismiss")));
      } else if (f.auto) {
        actions.appendChild(makeBtn("Undo Auto", () => flagAction(f.id, "undo")));
      }
      list.appendChild(card);
    });
  });
}

function makeBtn(label, fn) {
  const b = document.createElement("button");
  b.className = "btn btn-ghost";
  b.textContent = label;
  b.onclick = fn;
  return b;
}

async function flagAction(flagId, action) {
  const res = await api(`/api/meetings/${state.meetingId}/flags/${flagId}/${action}`, { method: "POST" });
  const idx = state.flags.findIndex((x) => x.id === flagId);
  if (idx >= 0) state.flags[idx] = res.flag;
  renderFlags();
  if (res.knowledge_graph) updateGraph(res.knowledge_graph);
  refreshMemoryBadge();
}

function renderCoverage(cov) {
  if (!cov) return;
  $("cnt-missing").textContent = `${cov.missing_count} missing`;
  const list = $("coverage-list");
  list.innerHTML = "";
  (cov.missing_tasks || []).forEach((t) => {
    const row = document.createElement("div");
    row.className = "cov-item";
    row.innerHTML = `<span>${escapeHtml(t.title)}</span><span class="cov-owner">${escapeHtml(t.owner)}</span>`;
    list.appendChild(row);
  });
  if ((cov.silent_members || []).length) {
    const row = document.createElement("div");
    row.className = "cov-item";
    row.innerHTML = `<span class="muted">Not heard yet:</span><span class="cov-owner">${escapeHtml(cov.silent_members.join(", "))}</span>`;
    list.appendChild(row);
  }
}

/* ---------------- LIVE KNOWLEDGE GRAPH (SVG) ---------------- */
function updateGraph(graph) {
  state.graph = graph;
  const slackEl = $("slack-badge");
  if (graph.slack_min !== null && graph.slack_min !== undefined) {
    slackEl.textContent = `Slack: ${graph.slack_min}m`;
    slackEl.className = "pill pill-slack " + (graph.slack_min < 0 ? "crit" : graph.slack_min < 30 ? "warn" : "");
  }

  const svg = $("knowledge-graph");
  svg.innerHTML = `
    <defs>
      <marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
        <path d="M 0 1 L 10 5 L 0 9 z" fill="#475569" />
      </marker>
    </defs>
  `;

  const columns = { member: 80, task: 300, blocker: 550, decision: 550, deadline: 760 };
  const grouped = { member: [], task: [], blocker: [], decision: [], deadline: [] };
  (graph.nodes || []).forEach((n) => (grouped[n.kind] || grouped.task).push(n));

  const pos = {};
  Object.entries(grouped).forEach(([kind, items]) => {
    const x = columns[kind] || 300;
    const isSharedCol = kind === "blocker" || kind === "decision";
    const yStart = kind === "decision" ? 290 : 45;
    const step = isSharedCol ? 68 : Math.min(82, 460 / Math.max(1, items.length));
    items.forEach((n, idx) => {
      pos[n.id] = { x, y: yStart + idx * step };
    });
  });

  // Draw edges
  (graph.edges || []).forEach((e) => {
    const a = pos[e.source];
    const b = pos[e.target];
    if (!a || !b) return;
    const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
    line.setAttribute("x1", a.x);
    line.setAttribute("y1", a.y);
    line.setAttribute("x2", b.x);
    line.setAttribute("y2", b.y);
    line.setAttribute("stroke", e.relation === "BLOCKED_BY" ? "#ef4444" : e.relation === "DEPENDS_ON" ? "#f59e0b" : "#334155");
    line.setAttribute("stroke-width", e.relation === "BLOCKED_BY" ? "2.2" : "1.4");
    line.setAttribute("marker-end", "url(#arrow)");
    svg.appendChild(line);
  });

  const colors = {
    member: "#0ea5e9",
    task: "#2563eb",
    blocker: "#dc2626",
    decision: "#7c3aed",
    deadline: "#d97706",
  };
  const cpSet = new Set(graph.critical_path_ids || []);

  // Draw nodes
  (graph.nodes || []).forEach((n) => {
    const p = pos[n.id];
    if (!p) return;
    const g = document.createElementNS("http://www.w3.org/2000/svg", "g");
    g.style.cursor = "pointer";

    const w = n.kind === "member" ? 110 : 175;
    const h = 34;
    const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    rect.setAttribute("x", p.x - w / 2);
    rect.setAttribute("y", p.y - h / 2);
    rect.setAttribute("width", w);
    rect.setAttribute("height", h);
    rect.setAttribute("rx", n.kind === "member" ? 17 : 8);
    rect.setAttribute("fill", "#0e1522");
    rect.setAttribute("stroke", cpSet.has(n.id) ? "#f59e0b" : colors[n.kind] || "#475569");
    rect.setAttribute("stroke-width", cpSet.has(n.id) ? "2.5" : "1.6");
    g.appendChild(rect);

    const text = document.createElementNS("http://www.w3.org/2000/svg", "text");
    text.setAttribute("x", p.x);
    text.setAttribute("y", p.y + 4);
    text.setAttribute("text-anchor", "middle");
    text.setAttribute("fill", "#e6edf6");
    text.setAttribute("font-size", "11");
    text.textContent = n.label.length > 24 ? n.label.slice(0, 23) + "…" : n.label;
    g.appendChild(text);

    g.onclick = () => {
      $("node-inspector").innerHTML = `<strong>[${n.kind.toUpperCase()}] ${escapeHtml(n.label)}</strong> · status: ${escapeHtml(n.status)} ${n.severity ? `· ${n.severity}` : ""} · <code>${escapeHtml(JSON.stringify(n.meta))}</code>`;
    };
    svg.appendChild(g);
  });
}

/* ---------------- WEBAUDIO MIC STREAMING (16kHz PCM IN / 24kHz PCM OUT) ---------------- */
async function toggleMic() {
  if (state.recording) stopMic();
  else await startMic();
}

async function startMic() {
  if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
    alert("WebSocket is not connected yet.");
    return;
  }
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, sampleRate: 16000 } });
  const ctx = new AudioContext({ sampleRate: 16000 });
  const src = ctx.createMediaStreamSource(stream);
  const proc = ctx.createScriptProcessor(4096, 1, 1);

  proc.onaudioprocess = (ev) => {
    if (!state.recording || !state.ws || state.ws.readyState !== WebSocket.OPEN) return;
    const f32 = ev.inputBuffer.getChannelData(0);
    const i16 = new Int16Array(f32.length);
    for (let i = 0; i < f32.length; i++) {
      const s = Math.max(-1, Math.min(1, f32[i]));
      i16[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    const bytes = new Uint8Array(i16.buffer);
    let bin = "";
    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    state.ws.send(JSON.stringify({ type: "audio_chunk", data: btoa(bin) }));
  };

  src.connect(proc);
  proc.connect(ctx.destination);
  state.mediaStream = stream;
  state.audioCtx = ctx;
  state.processor = proc;
  state.recording = true;
  $("btn-mic").classList.add("recording");
  $("btn-mic").textContent = "Stop Mic (Listening...)";
}

function stopMic() {
  state.recording = false;
  if (state.ws && state.ws.readyState === WebSocket.OPEN) {
    state.ws.send(JSON.stringify({ type: "audio_stream_end" }));
  }
  if (state.processor) state.processor.disconnect();
  if (state.audioCtx) state.audioCtx.close();
  if (state.mediaStream) state.mediaStream.getTracks().forEach((t) => t.stop());
  $("btn-mic").classList.remove("recording");
  $("btn-mic").textContent = "Start Mic (Gemini 4 Live)";
}

function playPcm24k(b64) {
  if (!state.playCtx) state.playCtx = new AudioContext({ sampleRate: 24000 });
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const i16 = new Int16Array(bytes.buffer);
  const f32 = new Float32Array(i16.length);
  for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 0x8000;

  const buf = state.playCtx.createBuffer(1, f32.length, 24000);
  buf.getChannelData(0).set(f32);
  const src = state.playCtx.createBufferSource();
  src.buffer = buf;
  src.connect(state.playCtx.destination);
  const now = state.playCtx.currentTime;
  const start = Math.max(now, state.nextPlayTime);
  src.start(start);
  state.nextPlayTime = start + buf.duration;
}

/* ---------------- SEMANTIC MEMORY & ONTOLOGY GRAPH VIEW ---------------- */
state.memStatusFilter = "all";
state.ontologyTypeFilter = "all";

async function refreshMemoryBadge() {
  const mem = await api("/api/memory");
  $("memory-version").textContent = `Memory v${mem.version}`;
}

async function loadMemory() {
  const statusQ = state.memStatusFilter && state.memStatusFilter !== "all" ? `?status=${state.memStatusFilter}` : "";
  const ontQ = state.ontologyTypeFilter && state.ontologyTypeFilter !== "all" ? `?entity_type=${state.ontologyTypeFilter}` : "";
  const [mem, ont] = await Promise.all([
    api(`/api/memory${statusQ}`),
    api(`/api/memory/ontology${ontQ}`),
  ]);
  $("memory-version").textContent = `Memory v${mem.version}`;
  $("memory-digest").textContent = mem.digest;
  renderMemoryTimeline(mem.entries || []);
  renderOntologyView(ont);
}

function renderMemoryTimeline(entries) {
  const wrap = $("memory-timeline");
  wrap.innerHTML = "";
  if (!entries.length) {
    wrap.innerHTML = `<div class="empty-state">No memory entries match this filter.</div>`;
    return;
  }
  entries.forEach((e) => {
    const card = document.createElement("div");
    card.className = `mem-card ${e.status}`;
    const staleTag = e.stale ? " · STALE" : "";
    const embTag = e.has_embedding ? " · embedded" : "";
    card.innerHTML = `
      <div class="mem-meta">
        <span><strong>v${e.version}</strong> · ${e.type.toUpperCase()} · ${escapeHtml(e.author.name)} (${e.author.kind})${staleTag}${embTag}</span>
        <span>${e.status.toUpperCase()} · ${escapeHtml(e.source)}</span>
      </div>
      <div>${escapeHtml(e.text)}</div>
      <div class="mem-actions"></div>
    `;
    const acts = card.querySelector(".mem-actions");
    acts.appendChild(makeBtn("Confirm", async () => {
      await api(`/api/memory/${e.id}/confirm`, { method: "POST" });
      loadMemory();
    }));
    acts.appendChild(makeBtn("Supersede", async () => {
      const nextText = prompt("Enter corrected/updated statement to supersede this memory:", e.text);
      if (!nextText || !nextText.trim()) return;
      await api(`/api/memory/${e.id}/supersede`, {
        method: "POST",
        body: JSON.stringify({ new_text: nextText.trim(), by: "human" }),
      });
      loadMemory();
    }));
    acts.appendChild(makeBtn("Dispute", async () => {
      const reason = prompt("Reason for disputing this memory entry:", "Needs verification");
      if (!reason) return;
      await api(`/api/memory/${e.id}/dispute`, {
        method: "POST",
        body: JSON.stringify({ reason, by: "human" }),
      });
      loadMemory();
    }));
    if (e.supersedes_id || e.status === "superseded") {
      acts.appendChild(makeBtn("View Diff", async () => {
        const diff = await api(`/api/memory/${e.id}/diff`);
        const drawer = $("diff-drawer");
        drawer.classList.remove("hidden");
        drawer.innerHTML = `<strong>Supersede Diff (${e.id})</strong><br/>` +
          (diff.supersedes ? `<span class="muted">BEFORE (v${diff.supersedes.version}):</span> ${escapeHtml(diff.supersedes.text)}<br/>` : "") +
          `<span style="color:var(--green);">CURRENT (v${diff.current.version}):</span> ${escapeHtml(diff.current.text)}`;
      }));
    }
    wrap.appendChild(card);
  });
}

async function runSemanticRecall() {
  const q = $("recall-input").value.trim();
  if (!q) return;
  const res = await api(`/api/memory/recall?q=${encodeURIComponent(q)}&top_k=6`);
  const box = $("recall-results");
  box.classList.remove("hidden");
  box.innerHTML = "";
  if (!res.hits.length) {
    box.innerHTML = `<div class="muted">No matching semantic memories for "${escapeHtml(q)}".</div>`;
    return;
  }
  res.hits.forEach((h) => {
    const row = document.createElement("div");
    row.className = "mem-card";
    row.innerHTML = `
      <div class="mem-meta">
        <span><strong>sim=${h.similarity}</strong> · v${h.version} ${h.type.toUpperCase()} (${escapeHtml(h.author.name)})</span>
        <span>${(h.ontology_triples || []).length} triples</span>
      </div>
      <div>${escapeHtml(h.text)}</div>
    `;
    box.appendChild(row);
  });
}

async function addManualMemory() {
  const text = $("new-mem-text").value.trim();
  const type = $("new-mem-type").value;
  if (!text) return;
  $("new-mem-text").value = "";
  await api("/api/memory/entries", {
    method: "POST",
    body: JSON.stringify({ type, text, author_name: "human" }),
  });
  loadMemory();
}

async function forceDigest() {
  await api("/api/memory/digest", { method: "POST" });
  loadMemory();
}

function renderOntologyView(ont) {
  const s = ont.stats || {};
  $("ontology-stats").textContent = `${s.total_entities || 0} entities · ${s.total_triples || 0} triples · ${s.supersedes || 0} supersedes · ${s.contradictions || 0} contradictions`;

  // Entity class filter chips
  const filterWrap = $("ontology-type-filters");
  filterWrap.innerHTML = "";
  const classes = ["all", ...Object.keys(ont.schema_counts || {})];
  classes.forEach((cls) => {
    const chip = document.createElement("button");
    chip.className = "chip" + (state.ontologyTypeFilter === cls ? " active" : "");
    chip.textContent = cls === "all" ? "All" : `${cls} (${ont.schema_counts[cls]})`;
    chip.onclick = () => {
      state.ontologyTypeFilter = cls;
      loadMemory();
    };
    filterWrap.appendChild(chip);
  });

  // Render SVG Ontology Graph
  const svg = $("ontology-graph");
  svg.innerHTML = `
    <defs>
      <marker id="ont-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
        <path d="M 0 1 L 10 5 L 0 9 z" fill="#64748b" />
      </marker>
    </defs>
  `;
  const entities = ont.entities || [];
  const triples = ont.triples || [];
  const colMap = {
    Speaker: 70, Member: 120, Task: 310, Blocker: 510, Decision: 510, Artifact: 670, Deadline: 670, Risk: 670,
  };
  const colors = {
    Member: "#0ea5e9", Speaker: "#06b6d4", Task: "#3b82f6", Blocker: "#ef4444",
    Decision: "#a78bfa", Artifact: "#10b981", Deadline: "#f59e0b", Risk: "#f97316",
  };
  const byCol = {};
  entities.forEach((e) => {
    const cx = colMap[e.entity_type] || 310;
    (byCol[cx] = byCol[cx] || []).push(e);
  });
  const pos = {};
  Object.entries(byCol).forEach(([cx, list]) => {
    const step = Math.min(54, 340 / Math.max(1, list.length));
    list.forEach((e, idx) => {
      pos[e.id] = { x: Number(cx), y: 36 + idx * step };
    });
  });

  triples.forEach((t) => {
    const a = pos[t.subject_id];
    const b = pos[t.object_id];
    if (!a || !b) return;
    const line = document.createElementNS("http://www.w3.org/2000/svg", "line");
    line.setAttribute("x1", a.x);
    line.setAttribute("y1", a.y);
    line.setAttribute("x2", b.x);
    line.setAttribute("y2", b.y);
    const stroke = t.predicate === "CONTRADICTS" ? "#ef4444" : t.predicate === "SUPERSEDES" ? "#a78bfa" : t.predicate === "BLOCKED_BY" ? "#f87171" : "#334155";
    line.setAttribute("stroke", stroke);
    line.setAttribute("stroke-width", (t.predicate === "CONTRADICTS" || t.predicate === "SUPERSEDES") ? "2" : "1.3");
    if (t.predicate === "SUPERSEDES" || t.predicate === "CONTRADICTS") line.setAttribute("stroke-dasharray", "4 3");
    line.setAttribute("marker-end", "url(#ont-arrow)");
    svg.appendChild(line);
  });

  entities.forEach((e) => {
    const p = pos[e.id];
    if (!p) return;
    const g = document.createElementNS("http://www.w3.org/2000/svg", "g");
    const w = 132;
    const h = 28;
    const rect = document.createElementNS("http://www.w3.org/2000/svg", "rect");
    rect.setAttribute("x", p.x - w / 2);
    rect.setAttribute("y", p.y - h / 2);
    rect.setAttribute("width", w);
    rect.setAttribute("height", h);
    rect.setAttribute("rx", 7);
    rect.setAttribute("fill", "#0e1522");
    rect.setAttribute("stroke", colors[e.entity_type] || "#475569");
    rect.setAttribute("stroke-width", e.status === "superseded" ? "1" : "1.7");
    if (e.status === "superseded") rect.setAttribute("opacity", "0.5");
    g.appendChild(rect);

    const text = document.createElementNS("http://www.w3.org/2000/svg", "text");
    text.setAttribute("x", p.x);
    text.setAttribute("y", p.y + 4);
    text.setAttribute("text-anchor", "middle");
    text.setAttribute("fill", "#e6edf6");
    text.setAttribute("font-size", "10");
    text.textContent = e.label.length > 20 ? e.label.slice(0, 19) + "…" : e.label;
    g.appendChild(text);
    svg.appendChild(g);
  });

  // Render Triples table
  const tWrap = $("ontology-triples");
  tWrap.innerHTML = "";
  triples.forEach((t) => {
    const row = document.createElement("div");
    row.className = "triple-row";
    const predCls = t.predicate === "CONTRADICTS" ? "pred-contradicts" : t.predicate === "SUPERSEDES" ? "pred-supersedes" : "";
    row.innerHTML = `
      <span><strong>${escapeHtml(t.subject_label)}</strong> <span class="muted">(${t.subject_type})</span></span>
      <span class="triple-pred ${predCls}">${t.predicate}</span>
      <span><strong>${escapeHtml(t.object_label)}</strong> <span class="muted">(${t.object_type})</span></span>
    `;
    tWrap.appendChild(row);
  });
}

function escapeHtml(s) {
  return String(s || "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

init();
