/* ScrumMaster Agent Bridge (F2 Live Meeting + F4+ Semantic & Ontology Memory)
   Styled strictly for Scrummy · Signal Lanes design tokens. */
(function () {
  const SAMPLE_STANDUP = [
    'This is Ben speaking. I finished the event-sourced shared memory store and I am working on the Gemini 4 Live voice session now.',
    'Ben here, I am blocked on the Cloud Run deploy task because the MCP server still needs Bearer auth testing.',
    'This is Sarah speaking. Decision: let us use Gemini Decision 1 for all calibrated flag thresholds and keep Argon for structured extraction.',
    'Sarah here, the multi-agent rule checker depends on the Decision 1 team matching module finishing first.',
    'This is Alex speaking. Hard deadline: we must finish the Cloud Run deploy and 3-minute demo video by 3:30 pm today.',
  ].join('\n');

  const S = {
    meetingId: null,
    ws: null,
    wsStatus: 'No active meeting — click Start Meeting',
    recording: false,
    speaking: false,
    gateReason: 'silent_default',
    interim: '',
    agentReply: '',
    members: [],
    activeSpeaker: 'Auto',
    transcript: [],
    flags: [],
    graph: { nodes: [], edges: [], critical_path_ids: [], slack_min: null },
    coverage: null,
    audioCtx: null,
    mediaStream: null,
    processor: null,
    playCtx: null,
    nextPlayTime: 0,
    // Memory F4+
    memVersion: 0,
    memDigest: '',
    memEntries: [],
    memStatusFilter: 'all',
    memTypeFilter: 'all',
    recallQuery: '',
    recallHits: null,
    diffHtml: '',
    ontology: { entities: [], triples: [], schema_counts: {}, stats: {} },
    ontologyTypeFilter: 'all',
    selectedNodeInfo: 'Click any node in the graph to inspect owner, status, dependencies, and blockers.',
  };

  function esc(str) {
    return String(str ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }

  async function api(path, opts = {}) {
    const res = await fetch(path, {
      headers: { 'Content-Type': 'application/json' },
      ...opts,
    });
    if (!res.ok) throw new Error(await res.text());
    return res.json();
  }

  function rerender(page) {
    if (typeof window.__scrummyRerender === 'function') {
      window.__scrummyRerender(page);
    }
  }

  async function ensureInit() {
    if (!S.members.length) {
      try {
        const [ctx, graph] = await Promise.all([api('/api/context'), api('/api/graph')]);
        S.members = ctx.members || [];
        S.memVersion = ctx.memory_version || 0;
        S.graph = graph;
      } catch (e) {
        console.warn('ScrumBridge init skipped:', e);
      }
    }
  }

  /* ==================== F2 MEETING ROOM ==================== */
  function renderMeeting() {
    const statusText = !S.meetingId
      ? 'Not started'
      : S.speaking
      ? `Interjecting (${S.gateReason})`
      : S.recording
      ? 'Silent · listening (Gemini 4 Live)'
      : 'Connected · silent by default';
    const statusCol = !S.meetingId ? 'var(--mu)' : S.speaking ? 'var(--warn)' : 'var(--ok)';

    let seed = 3;
    const rand = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
    const bars = Array.from({ length: 28 }, () => {
      const h = S.recording ? Math.round(8 + rand() * (S.speaking ? 38 : 26)) : 4;
      return `<i style="height:${h}px"></i>`;
    }).join('');

    const speakerNames = ['Auto', ...S.members.map((m) => m.name)];
    const speakerChips = speakerNames
      .map(
        (n) =>
          `<button class="fch${S.activeSpeaker === n ? ' on' : ''}" data-sb="speaker" data-val="${esc(n)}">${esc(n)}</button>`
      )
      .join('');

    const transcriptHtml = S.transcript.length
      ? S.transcript
          .map((u) => {
            const ts = (u.timestamp || '').slice(11, 19);
            if (u.speaker_source === 'agent') {
              return `<p class="agentline"><b>Scrum agent <span class="mo mu" style="font-weight:400">${ts}</span></b>${esc(u.text)}</p>`;
            }
            return `<p><b>${esc(u.speaker)} <span class="sb-tag">${esc(u.speaker_source || 'live')}</span> <span class="mo mu" style="font-weight:400">${ts}</span></b>${esc(u.text)}</p>`;
          })
          .join('')
      : `<p class="mu">Click <b>Start Meeting</b>, then speak (<em>"This is Ben speaking..."</em>), type a turn, or click <b>Load Sample Standup</b>.</p>`;

    const buckets = [
      { key: 'blocker', label: 'Blockers', color: 'crit' },
      { key: 'dependency', label: 'Dependencies', color: 'warn' },
      { key: 'deadline', label: 'Deadlines', color: 'ck' },
      { key: 'decision', label: 'Decisions', color: 'me' },
    ];
    const railHtml = buckets
      .map((b) => {
        const items = S.flags.filter((f) => f.type === b.key && f.status !== 'dismissed');
        const cards = items.length
          ? items
              .map(
                (f) => `
              <div class="it sb-flag" style="--c:var(--${b.color})">
                <div class="sb-flag-top">
                  <span><b>${esc(f.speaker)}</b> · ${esc(f.severity)} · p=${f.p}</span>
                  <span class="mo mu">${f.auto ? 'AUTO' : f.status.toUpperCase()} · ${esc(f.model_used)}</span>
                </div>
                <div>${esc(f.text)}</div>
                <div class="sb-flag-acts">
                  ${
                    f.status === 'proposed'
                      ? `<button class="btn gh sb-xs" data-sb="flag-confirm" data-val="${f.id}">Confirm</button>
                         <button class="btn gh sb-xs" data-sb="flag-dismiss" data-val="${f.id}">Dismiss</button>`
                      : f.auto
                      ? `<button class="btn gh sb-xs" data-sb="flag-undo" data-val="${f.id}">Undo Auto</button>`
                      : ''
                  }
                </div>
              </div>`
              )
              .join('')
          : `<div class="mu" style="font-size:12px;margin-bottom:8px">No ${b.label.toLowerCase()} flagged yet.</div>`;
        return `<h5>${b.label} (${items.length})</h5>${cards}`;
      })
      .join('');

    const missingHtml =
      S.coverage && S.coverage.missing_tasks && S.coverage.missing_tasks.length
        ? S.coverage.missing_tasks
            .map(
              (t) =>
                `<div class="sb-cov-row"><span>${esc(t.title)}</span><span class="pl" style="--c:var(--hu)">${esc(t.owner)}</span></div>`
            )
            .join('')
        : `<div class="mu" style="font-size:12px">Start a meeting to track backlog coverage.</div>`;

    const slackTxt =
      S.graph.slack_min !== null && S.graph.slack_min !== undefined
        ? `Slack: ${S.graph.slack_min}m`
        : 'Critical path ready';

    return `
      <div class="ttl">
        <div>
          <h2>Meeting Room</h2>
          <span class="mu">Gemini 4 Live · Decision 1 · Gemini 4 Argon · ${esc(S.wsStatus)}</span>
        </div>
        <div class="chips">
          <span class="chip"><span class="dot" style="--c:var(--me)"></span><b>${slackTxt}</b></span>
          <button class="btn" data-sb="start-meeting">${S.meetingId ? 'New Meeting' : 'Start Meeting'}</button>
          <button class="btn gh" data-sb="end-meeting" ${S.meetingId ? '' : 'disabled'}>End &amp; Recap</button>
        </div>
      </div>

      <div class="sb-meet-grid">
        <!-- LEFT: Live Voice + Speaker Memory + Transcript -->
        <div class="stackv">
          <div class="pn stage">
            <div id="live-wave" class="wave${!S.recording ? ' off' : S.speaking ? ' alert' : ''}">${bars}</div>
            <span class="chip" style="font-size:13px;color:${statusCol}">
              <span class="dot" style="--c:${statusCol}"></span>${esc(statusText)}
            </span>
            <div class="chips" style="justify-content:center">
              <button class="btn${S.recording ? ' gh' : ''}" data-sb="toggle-mic" ${S.meetingId ? '' : 'disabled'}>
                ${S.recording ? 'Stop Mic' : 'Connect Mic (Gemini 4 Live)'}
              </button>
              <button class="btn gh" data-sb="lead-next" ${S.meetingId ? '' : 'disabled'}>Lead Next Item</button>
            </div>
          </div>

          <div class="pn">
            <div class="h">Speaker Memory <small>say "This is Ben speaking..." or click to switch</small></div>
            <div class="chips" style="padding:10px 14px">${speakerChips}</div>
          </div>

          <div class="pn tr">
            <div class="h">Live transcript <small>silent unless addressed or CRITICAL/HIGH p &ge; 0.90</small></div>
            ${S.interim ? `<div class="sb-interim">Listening: ${esc(S.interim)}</div>` : ''}
            <div id="sb-transcript-body" class="sb-scroll">${transcriptHtml}</div>
            <div class="sb-dock">
              <div class="sb-row">
                <input id="sb-utt-in" type="text" placeholder='Type or speak: "This is Ben speaking, I am blocked on..."' ${S.meetingId ? '' : 'disabled'} />
                <button class="btn" data-sb="send-utt" ${S.meetingId ? '' : 'disabled'}>Send</button>
              </div>
              <details class="sb-details">
                <summary>Paste / Upload Standup Transcript (Fallback)</summary>
                <textarea id="sb-bulk-in" rows="3" placeholder="Paste multi-line standup transcript..."></textarea>
                <div class="chips">
                  <button class="btn gh sb-xs" data-sb="load-sample">Load Sample Standup</button>
                  <button class="btn sb-xs" data-sb="run-bulk" ${S.meetingId ? '' : 'disabled'}>Analyze Transcript</button>
                </div>
              </details>
            </div>
          </div>
        </div>

        <!-- CENTER: Live Knowledge Graph -->
        <div class="stackv">
          <div class="pn sb-graph-card">
            <div class="h">
              <span>Live Knowledge Graph <small>Members · Tasks · Blockers · Decisions · Deadlines</small></span>
              <div class="chips">
                <span class="pl" style="--c:var(--hu)">Task</span>
                <span class="pl" style="--c:var(--crit)">Blocker</span>
                <span class="pl" style="--c:var(--me)">Decision</span>
                <span class="pl" style="--c:var(--warn)">Deadline</span>
              </div>
            </div>
            <div class="sb-svg-wrap">
              <svg id="sb-kg-svg" viewBox="0 0 760 440"></svg>
            </div>
            <div id="sb-node-info" class="sb-inspector">${esc(S.selectedNodeInfo)}</div>
          </div>

          <div class="pn">
            <div class="h">
              <span>Ask Scrum Master &amp; Backlog Coverage</span>
              <small>${S.coverage ? `${S.coverage.missing_count} undiscussed` : ''}</small>
            </div>
            <div style="padding:12px 14px;display:grid;gap:10px">
              <div class="sb-row">
                <input id="sb-ask-in" type="text" placeholder='Ask: "Who is blocking Cloud Run deploy?" or "What did we miss?"' ${S.meetingId ? '' : 'disabled'} />
                <button class="btn" data-sb="ask-sm" ${S.meetingId ? '' : 'disabled'}>Ask</button>
              </div>
              ${S.agentReply ? `<div class="sb-reply"><b>ScrumMaster Agent:</b> ${esc(S.agentReply)}</div>` : ''}
              <div>
                <div class="mu" style="font-size:12px;margin-bottom:6px;font-weight:600">Undiscussed Backlog Tasks</div>
                ${missingHtml}
              </div>
            </div>
          </div>
        </div>

        <!-- RIGHT: Detected 4-Bucket Summary Rail -->
        <div class="pn rail">
          <div class="h">Detected <small>Decision 1 + Argon</small></div>
          <div class="sb-scroll">${railHtml}</div>
        </div>
      </div>`;
  }

  function mountMeeting() {
    ensureInit().then(() => drawKnowledgeGraph('sb-kg-svg', S.graph));
    drawKnowledgeGraph('sb-kg-svg', S.graph);
    const uttIn = document.getElementById('sb-utt-in');
    if (uttIn) uttIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') handleAction('send-utt'); });
    const askIn = document.getElementById('sb-ask-in');
    if (askIn) askIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') handleAction('ask-sm'); });
  }

  /* ==================== F4+ SEMANTIC & ONTOLOGY MEMORY ==================== */
  async function fetchMemoryData() {
    try {
      const sq = S.memStatusFilter !== 'all' ? `?status=${S.memStatusFilter}` : '';
      const oq = S.ontologyTypeFilter !== 'all' ? `?entity_type=${S.ontologyTypeFilter}` : '';
      const [mem, ont] = await Promise.all([api(`/api/memory${sq}`), api(`/api/memory/ontology${oq}`)]);
      S.memVersion = mem.version || 0;
      S.memDigest = mem.digest || '';
      S.memEntries = mem.entries || [];
      S.ontology = ont || { entities: [], triples: [], schema_counts: {}, stats: {} };
    } catch (e) {
      console.warn('Memory fetch failed:', e);
    }
  }

  function renderMemory() {
    const statuses = ['all', 'active', 'superseded', 'disputed', 'stale'];
    const entries = S.memEntries.filter((e) => S.memTypeFilter === 'all' || e.type === S.memTypeFilter);
    const types = ['all', 'decision', 'blocker', 'task_event', 'profile', 'meeting_note', 'fact'];

    const recallHtml =
      S.recallHits !== null
        ? `<div class="sb-recall-box">
            <div class="sb-flag-top"><b>Semantic Recall results (${S.recallHits.length})</b><button class="btn gh sb-xs" data-sb="clear-recall">Clear</button></div>
            ${
              S.recallHits.length
                ? S.recallHits
                    .map(
                      (h) => `
                  <div class="sb-recall-hit">
                    <span class="pl" style="--c:var(--me)">sim=${h.similarity}</span>
                    <span class="mo mu">v${h.version} · ${esc(h.type)}</span>
                    <span>${esc(h.text)}</span>
                  </div>`
                    )
                    .join('')
                : '<div class="mu" style="font-size:12px">No matching semantic memories found.</div>'
            }
          </div>`
        : '';

    const ledgerHtml = entries.length
      ? entries
          .map(
            (e) => `
          <div class="ent sb-mem-ent ${e.status}">
            <span class="mo mu">v${e.version}</span>
            <span class="mo mu">${(e.created_at || '').slice(11, 16)}</span>
            <div>
              <div>${esc(e.text)}</div>
              <div class="sb-flag-acts" style="margin-top:5px">
                <button class="btn gh sb-xs" data-sb="mem-confirm" data-val="${e.id}">Confirm</button>
                <button class="btn gh sb-xs" data-sb="mem-supersede" data-val="${e.id}">Supersede</button>
                <button class="btn gh sb-xs" data-sb="mem-dispute" data-val="${e.id}">Dispute</button>
                ${
                  e.supersedes_id || e.status === 'superseded'
                    ? `<button class="btn gh sb-xs" data-sb="mem-diff" data-val="${e.id}">View Diff</button>`
                    : ''
                }
              </div>
            </div>
            <div class="meta">
              <span class="pl" style="--c:var(--${e.type === 'blocker' ? 'crit' : e.type === 'decision' ? 'me' : 'hu'})">${esc(e.type)}</span>
              <span class="mo mu">${esc(e.author?.name || 'agent')} · ${esc(e.status)}${e.stale ? ' · STALE' : ''}</span>
            </div>
          </div>`
          )
          .join('')
      : '<p class="mu" style="padding:12px">No memory entries match these filters.</p>';

    const ontClasses = ['all', ...Object.keys(S.ontology.schema_counts || {})];
    const ontFilterHtml = ontClasses
      .map(
        (c) =>
          `<button class="fch${S.ontologyTypeFilter === c ? ' on' : ''}" data-sb="ont-filter" data-val="${esc(c)}">${
            c === 'all' ? 'All' : `${c} (${S.ontology.schema_counts[c]})`
          }</button>`
      )
      .join('');

    const triplesHtml = (S.ontology.triples || [])
      .map(
        (t) => `
        <div class="sb-triple-row">
          <span><b>${esc(t.subject_label)}</b> <span class="mu">(${esc(t.subject_type)})</span></span>
          <span class="pl" style="--c:var(--${t.predicate === 'CONTRADICTS' ? 'crit' : t.predicate === 'SUPERSEDES' ? 'me' : 'warn'})">${esc(t.predicate)}</span>
          <span><b>${esc(t.object_label)}</b> <span class="mu">(${esc(t.object_type)})</span></span>
        </div>`
      )
      .join('');

    const st = S.ontology.stats || {};

    return `
      <div class="ttl">
        <div>
          <h2>Semantic &amp; Ontology Memory</h2>
          <span class="mu">Event-sourced v${S.memVersion} · gemini-embedding-001 recall · typed ontology graph</span>
        </div>
        <div class="chips">
          ${statuses
            .map(
              (stVal) =>
                `<button class="fch${S.memStatusFilter === stVal ? ' on' : ''}" data-sb="mem-status" data-val="${stVal}">${stVal}</button>`
            )
            .join('')}
          <button class="btn gh" data-sb="force-digest">Regenerate Argon Digest</button>
        </div>
      </div>

      <div class="pn" style="margin-bottom:14px;padding:12px 14px;display:grid;gap:8px">
        <div class="sb-row">
          <input id="sb-recall-in" type="text" value="${esc(S.recallQuery)}" placeholder='Semantic Recall (gemini-embedding-001): e.g. "Cloud Run storage decision"' />
          <button class="btn" data-sb="run-recall">Recall</button>
        </div>
        ${recallHtml}
        <div class="sb-row">
          <select id="sb-new-mem-type" class="sb-select">
            <option value="decision">Decision</option>
            <option value="fact">Fact</option>
            <option value="rule">Rule</option>
          </select>
          <input id="sb-new-mem-text" type="text" placeholder='Write new memory (auto-detects contradictions/supersedes &amp; updates ontology)...' />
          <button class="btn gh" data-sb="add-mem">Write Memory</button>
        </div>
        ${S.diffHtml ? `<div class="sb-reply">${S.diffHtml}</div>` : ''}
      </div>

      <div class="g2">
        <div class="stackv">
          <div class="pn digest">
            <div class="h">Pinned · Argon Digest <small>v${S.memVersion}</small></div>
            <p style="margin:0;font-size:13px">${esc(S.memDigest || 'Click Regenerate Argon Digest to summarize active memory.')}</p>
          </div>
          <div class="pn">
            <div class="h">
              <span>Append-only Ledger <small>${entries.length} shown</small></span>
              <div class="chips">
                ${types
                  .map(
                    (t) =>
                      `<button class="fch${S.memTypeFilter === t ? ' on' : ''}" data-sb="mem-type" data-val="${t}">${t === 'all' ? 'All' : t}</button>`
                  )
                  .join('')}
              </div>
            </div>
            <div class="sb-scroll" style="max-height:460px">${ledgerHtml}</div>
          </div>
        </div>

        <div class="stackv">
          <div class="pn sb-graph-card">
            <div class="h">
              <span>Ontology Memory Graph <small>${st.total_entities || 0} entities · ${st.total_triples || 0} triples · ${st.supersedes || 0} supersedes · ${st.contradictions || 0} contradictions</small></span>
            </div>
            <div class="chips" style="padding:8px 14px;border-bottom:1px solid var(--ln)">${ontFilterHtml}</div>
            <div class="sb-svg-wrap">
              <svg id="sb-ont-svg" viewBox="0 0 760 360"></svg>
            </div>
          </div>
          <div class="pn">
            <div class="h">Ontology Triples <small>Subject —[PREDICATE]→ Object</small></div>
            <div class="sb-scroll" style="max-height:240px;padding:10px 14px;display:grid;gap:6px">${triplesHtml || '<span class="mu">No triples yet.</span>'}</div>
          </div>
        </div>
      </div>`;
  }

  function mountMemory() {
    if (!S.memEntries.length) {
      fetchMemoryData().then(() => rerender('mem'));
    }
    drawOntologyGraph('sb-ont-svg', S.ontology);
    const recIn = document.getElementById('sb-recall-in');
    if (recIn) recIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') handleAction('run-recall'); });
    const addIn = document.getElementById('sb-new-mem-text');
    if (addIn) addIn.addEventListener('keydown', (e) => { if (e.key === 'Enter') handleAction('add-mem'); });
  }

  /* ==================== SVG GRAPHS (LIGHT SIGNAL LANES PALETTE) ==================== */
  function drawKnowledgeGraph(svgId, graph) {
    const svg = document.getElementById(svgId);
    if (!svg || !graph) return;
    svg.innerHTML = `
      <defs>
        <marker id="sb-arr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#9CA3AF" />
        </marker>
      </defs>`;
    const cols = { member: 85, task: 270, blocker: 485, decision: 485, deadline: 665 };
    const grouped = { member: [], task: [], blocker: [], decision: [], deadline: [] };
    (graph.nodes || []).forEach((n) => (grouped[n.kind] || grouped.task).push(n));
    const pos = {};
    Object.entries(grouped).forEach(([kind, items]) => {
      const x = cols[kind] || 270;
      const y0 = kind === 'decision' ? 240 : 40;
      const step = Math.min(64, 350 / Math.max(1, items.length));
      items.forEach((n, idx) => { pos[n.id] = { x, y: y0 + idx * step }; });
    });

    (graph.edges || []).forEach((e) => {
      const a = pos[e.source], b = pos[e.target];
      if (!a || !b) return;
      const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
      line.setAttribute('x1', a.x); line.setAttribute('y1', a.y);
      line.setAttribute('x2', b.x); line.setAttribute('y2', b.y);
      line.setAttribute('stroke', e.relation === 'BLOCKED_BY' ? '#E5484D' : e.relation === 'DEPENDS_ON' ? '#E5930B' : '#CBD5E1');
      line.setAttribute('stroke-width', e.relation === 'BLOCKED_BY' ? '2' : '1.3');
      line.setAttribute('marker-end', 'url(#sb-arr)');
      svg.appendChild(line);
    });

    const colors = { member: '#3B82F6', task: '#111113', blocker: '#E5484D', decision: '#8B5CF6', deadline: '#E5930B' };
    const cp = new Set(graph.critical_path_ids || []);
    (graph.nodes || []).forEach((n) => {
      const p = pos[n.id];
      if (!p) return;
      const g = document.createElementNS('http://www.w3.org/2000/svg', 'g');
      g.style.cursor = 'pointer';
      const w = n.kind === 'member' ? 100 : 158, h = 30;
      const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
      rect.setAttribute('x', p.x - w / 2); rect.setAttribute('y', p.y - h / 2);
      rect.setAttribute('width', w); rect.setAttribute('height', h);
      rect.setAttribute('rx', n.kind === 'member' ? 15 : 7);
      rect.setAttribute('fill', '#FFFFFF');
      rect.setAttribute('stroke', cp.has(n.id) ? '#E5930B' : colors[n.kind] || '#CBD5E1');
      rect.setAttribute('stroke-width', cp.has(n.id) ? '2.2' : '1.4');
      g.appendChild(rect);

      const t = document.createElementNS('http://www.w3.org/2000/svg', 'text');
      t.setAttribute('x', p.x); t.setAttribute('y', p.y + 4);
      t.setAttribute('text-anchor', 'middle');
      t.setAttribute('fill', '#111113');
      t.setAttribute('font-size', '11');
      t.setAttribute('font-weight', '500');
      t.textContent = n.label.length > 22 ? n.label.slice(0, 21) + '…' : n.label;
      g.appendChild(t);

      g.onclick = () => {
        S.selectedNodeInfo = `[${n.kind.toUpperCase()}] ${n.label} · status: ${n.status}${n.severity ? ` · ${n.severity}` : ''} · ${JSON.stringify(n.meta)}`;
        const box = document.getElementById('sb-node-info');
        if (box) box.textContent = S.selectedNodeInfo;
      };
      svg.appendChild(g);
    });
  }

  function drawOntologyGraph(svgId, ont) {
    const svg = document.getElementById(svgId);
    if (!svg || !ont) return;
    svg.innerHTML = `
      <defs>
        <marker id="sb-oarr" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
          <path d="M 0 1 L 10 5 L 0 9 z" fill="#9CA3AF" />
        </marker>
      </defs>`;
    const entities = ont.entities || [];
    const triples = ont.triples || [];
    const colMap = { Speaker: 75, Member: 115, Task: 300, Blocker: 500, Decision: 500, Artifact: 660, Deadline: 660, Risk: 660 };
    const colors = { Member: '#3B82F6', Speaker: '#14B8A6', Task: '#111113', Blocker: '#E5484D', Decision: '#8B5CF6', Artifact: '#30A46C', Deadline: '#E5930B', Risk: '#F97316' };
    const byCol = {};
    entities.forEach((e) => { const cx = colMap[e.entity_type] || 300; (byCol[cx] = byCol[cx] || []).push(e); });
    const pos = {};
    Object.entries(byCol).forEach(([cx, list]) => {
      const step = Math.min(48, 300 / Math.max(1, list.length));
      list.forEach((e, idx) => { pos[e.id] = { x: Number(cx), y: 34 + idx * step }; });
    });

    triples.forEach((t) => {
      const a = pos[t.subject_id], b = pos[t.object_id];
      if (!a || !b) return;
      const line = document.createElementNS('http://www.w3.org/2000/svg', 'line');
      line.setAttribute('x1', a.x); line.setAttribute('y1', a.y);
      line.setAttribute('x2', b.x); line.setAttribute('y2', b.y);
      line.setAttribute('stroke', t.predicate === 'CONTRADICTS' ? '#E5484D' : t.predicate === 'SUPERSEDES' ? '#8B5CF6' : '#CBD5E1');
      line.setAttribute('stroke-width', (t.predicate === 'CONTRADICTS' || t.predicate === 'SUPERSEDES') ? '2' : '1.2');
      if (t.predicate === 'SUPERSEDES' || t.predicate === 'CONTRADICTS') line.setAttribute('stroke-dasharray', '4 3');
      line.setAttribute('marker-end', 'url(#sb-oarr)');
      svg.appendChild(line);
    });

    entities.forEach((e) => {
      const p = pos[e.id];
      if (!p) return;
      const g = document.createElementNS('http://www.w3.org/2000/svg', 'g');
      const w = 128, h = 26;
      const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
      rect.setAttribute('x', p.x - w / 2); rect.setAttribute('y', p.y - h / 2);
      rect.setAttribute('width', w); rect.setAttribute('height', h);
      rect.setAttribute('rx', 6);
      rect.setAttribute('fill', '#FFFFFF');
      rect.setAttribute('stroke', colors[e.entity_type] || '#CBD5E1');
      rect.setAttribute('stroke-width', e.status === 'superseded' ? '1' : '1.5');
      if (e.status === 'superseded') rect.setAttribute('opacity', '0.5');
      g.appendChild(rect);

      const t = document.createElementNS('http://www.w3.org/2000/svg', 'text');
      t.setAttribute('x', p.x); t.setAttribute('y', p.y + 4);
      t.setAttribute('text-anchor', 'middle');
      t.setAttribute('fill', '#111113');
      t.setAttribute('font-size', '10');
      t.textContent = e.label.length > 19 ? e.label.slice(0, 18) + '…' : e.label;
      g.appendChild(t);
      svg.appendChild(g);
    });
  }

  /* ==================== WEBSOCKET + WEBAUDIO (GEMINI 4 LIVE) ==================== */
  function connectWs(meetingId) {
    if (S.ws) S.ws.close();
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${proto}//${location.host}/ws/meeting/${meetingId}`);
    S.ws = ws;
    ws.onopen = () => { S.wsStatus = `Connected (${meetingId})`; rerender('meet'); };
    ws.onclose = () => { S.wsStatus = 'Disconnected'; rerender('meet'); };
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.type === 'status' || msg.type === 'error') {
        S.wsStatus = msg.message;
        rerender('meet');
      } else if (msg.type === 'gate') {
        S.speaking = !!msg.speaking;
        S.gateReason = msg.reason || 'silent_default';
        rerender('meet');
      } else if (msg.type === 'interim_transcript') {
        S.interim = msg.text;
        rerender('meet');
      } else if (msg.type === 'agent_transcript') {
        S.agentReply = msg.text;
        S.transcript.push({ speaker: 'Scrum agent', speaker_source: 'agent', text: msg.text, timestamp: new Date().toISOString() });
        rerender('meet');
      } else if (msg.type === 'audio_out') {
        playPcm24k(msg.data);
      } else if (msg.type === 'interrupted') {
        S.nextPlayTime = 0;
      } else if (msg.type === 'pipeline_update') {
        S.interim = '';
        applyPipelineUpdate(msg);
      }
    };
  }

  function applyPipelineUpdate(data) {
    if (data.utterance) S.transcript.push(data.utterance);
    if (data.active_speaker && data.active_speaker !== 'Unknown') S.activeSpeaker = data.active_speaker;
    (data.new_flags || []).forEach((f) => {
      const idx = S.flags.findIndex((x) => x.id === f.id);
      if (idx >= 0) S.flags[idx] = f; else S.flags.unshift(f);
    });
    if (data.knowledge_graph) S.graph = data.knowledge_graph;
    if (data.coverage) S.coverage = data.coverage;
    rerender('meet');
  }

  async function startMic() {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, sampleRate: 16000 } });
    const ctx = new AudioContext({ sampleRate: 16000 });
    const src = ctx.createMediaStreamSource(stream);
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    proc.onaudioprocess = (ev) => {
      if (!S.recording || !S.ws || S.ws.readyState !== WebSocket.OPEN) return;
      const f32 = ev.inputBuffer.getChannelData(0);
      const i16 = new Int16Array(f32.length);
      for (let i = 0; i < f32.length; i++) {
        const v = Math.max(-1, Math.min(1, f32[i]));
        i16[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
      }
      const bytes = new Uint8Array(i16.buffer);
      let bin = '';
      for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
      S.ws.send(JSON.stringify({ type: 'audio_chunk', data: btoa(bin) }));
    };
    src.connect(proc);
    proc.connect(ctx.destination);
    S.mediaStream = stream; S.audioCtx = ctx; S.processor = proc; S.recording = true;
    rerender('meet');
  }

  function stopMic() {
    S.recording = false;
    if (S.ws && S.ws.readyState === WebSocket.OPEN) S.ws.send(JSON.stringify({ type: 'audio_stream_end' }));
    if (S.processor) S.processor.disconnect();
    if (S.audioCtx) S.audioCtx.close();
    if (S.mediaStream) S.mediaStream.getTracks().forEach((t) => t.stop());
    rerender('meet');
  }

  function playPcm24k(b64) {
    if (!S.playCtx) S.playCtx = new AudioContext({ sampleRate: 24000 });
    const bin = atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
    const i16 = new Int16Array(bytes.buffer);
    const f32 = new Float32Array(i16.length);
    for (let i = 0; i < i16.length; i++) f32[i] = i16[i] / 0x8000;
    const buf = S.playCtx.createBuffer(1, f32.length, 24000);
    buf.getChannelData(0).set(f32);
    const src = S.playCtx.createBufferSource();
    src.buffer = buf; src.connect(S.playCtx.destination);
    const start = Math.max(S.playCtx.currentTime, S.nextPlayTime);
    src.start(start); S.nextPlayTime = start + buf.duration;
  }

  /* ==================== ACTION DISPATCHER ==================== */
  async function handleAction(act, val) {
    if (act === 'start-meeting') {
      await ensureInit();
      const data = await api('/api/meetings', { method: 'POST', body: JSON.stringify({ title: 'Live Sprint Standup' }) });
      S.meetingId = data.meeting.id;
      S.transcript = []; S.flags = []; S.agentReply = '';
      S.graph = data.knowledge_graph; S.coverage = data.coverage;
      connectWs(S.meetingId);
      rerender('meet');
    } else if (act === 'end-meeting' && S.meetingId) {
      if (S.recording) stopMic();
      if (S.ws && S.ws.readyState === WebSocket.OPEN) S.ws.send(JSON.stringify({ type: 'recap' }));
      const res = await api(`/api/meetings/${S.meetingId}/end`, { method: 'POST' });
      S.agentReply = `Meeting Recap: ${res.summary.spoken_recap}`;
      rerender('meet');
    } else if (act === 'toggle-mic') {
      if (S.recording) stopMic(); else await startMic();
    } else if (act === 'speaker') {
      S.activeSpeaker = val;
      if (S.meetingId && val !== 'Auto') {
        await api(`/api/meetings/${S.meetingId}/speaker`, { method: 'POST', body: JSON.stringify({ speaker: val }) });
      }
      rerender('meet');
    } else if (act === 'send-utt' && S.meetingId) {
      const el = document.getElementById('sb-utt-in');
      const text = (el?.value || '').trim();
      if (!text) return;
      el.value = '';
      const speaker = S.activeSpeaker === 'Auto' ? null : S.activeSpeaker;
      const res = await api(`/api/meetings/${S.meetingId}/utterance`, { method: 'POST', body: JSON.stringify({ text, speaker }) });
      applyPipelineUpdate(res);
    } else if (act === 'load-sample') {
      const el = document.getElementById('sb-bulk-in');
      if (el) el.value = SAMPLE_STANDUP;
    } else if (act === 'run-bulk' && S.meetingId) {
      const el = document.getElementById('sb-bulk-in');
      const raw = (el?.value || '').trim();
      if (!raw) return;
      const res = await api(`/api/meetings/${S.meetingId}/transcript`, { method: 'POST', body: JSON.stringify({ transcript: raw }) });
      (res.utterances || []).forEach((u) => S.transcript.push(u));
      (res.flags_created || []).forEach((f) => S.flags.unshift(f));
      if (res.active_speaker && res.active_speaker !== 'Unknown') S.activeSpeaker = res.active_speaker;
      if (res.knowledge_graph) S.graph = res.knowledge_graph;
      if (res.coverage) S.coverage = res.coverage;
      rerender('meet');
    } else if (act === 'ask-sm' && S.meetingId) {
      const el = document.getElementById('sb-ask-in');
      const q = (el?.value || '').trim();
      if (!q) return;
      el.value = '';
      if (S.ws && S.ws.readyState === WebSocket.OPEN && S.recording) S.ws.send(JSON.stringify({ type: 'ask', text: q }));
      const res = await api(`/api/meetings/${S.meetingId}/ask`, { method: 'POST', body: JSON.stringify({ question: q }) });
      S.agentReply = res.answer;
      S.transcript.push({ speaker: 'Scrum agent', speaker_source: 'agent', text: res.answer, timestamp: new Date().toISOString() });
      rerender('meet');
    } else if (act === 'lead-next' && S.meetingId) {
      if (S.ws && S.ws.readyState === WebSocket.OPEN && S.recording) S.ws.send(JSON.stringify({ type: 'lead_next' }));
      const res = await api(`/api/meetings/${S.meetingId}/ask`, {
        method: 'POST',
        body: JSON.stringify({ question: 'What critical backlog item or blocker has not been addressed yet, and who owns it?' }),
      });
      S.agentReply = res.answer;
      S.transcript.push({ speaker: 'Scrum agent', speaker_source: 'agent', text: res.answer, timestamp: new Date().toISOString() });
      rerender('meet');
    } else if (act === 'flag-confirm' || act === 'flag-dismiss' || act === 'flag-undo') {
      const sub = act.replace('flag-', '');
      const res = await api(`/api/meetings/${S.meetingId}/flags/${val}/${sub}`, { method: 'POST' });
      const idx = S.flags.findIndex((x) => x.id === val);
      if (idx >= 0) S.flags[idx] = res.flag;
      if (res.knowledge_graph) S.graph = res.knowledge_graph;
      rerender('meet');
    } else if (act === 'mem-status') {
      S.memStatusFilter = val; await fetchMemoryData(); rerender('mem');
    } else if (act === 'mem-type') {
      S.memTypeFilter = val; rerender('mem');
    } else if (act === 'ont-filter') {
      S.ontologyTypeFilter = val; await fetchMemoryData(); rerender('mem');
    } else if (act === 'run-recall') {
      const q = (document.getElementById('sb-recall-in')?.value || '').trim();
      S.recallQuery = q;
      if (!q) return;
      const res = await api(`/api/memory/recall?q=${encodeURIComponent(q)}&top_k=6`);
      S.recallHits = res.hits || [];
      rerender('mem');
    } else if (act === 'clear-recall') {
      S.recallQuery = ''; S.recallHits = null; rerender('mem');
    } else if (act === 'add-mem') {
      const text = (document.getElementById('sb-new-mem-text')?.value || '').trim();
      const type = document.getElementById('sb-new-mem-type')?.value || 'decision';
      if (!text) return;
      await api('/api/memory/entries', { method: 'POST', body: JSON.stringify({ type, text, author_name: 'human' }) });
      await fetchMemoryData(); rerender('mem');
    } else if (act === 'force-digest') {
      await api('/api/memory/digest', { method: 'POST' });
      await fetchMemoryData(); rerender('mem');
    } else if (act === 'mem-confirm') {
      await api(`/api/memory/${val}/confirm`, { method: 'POST' });
      await fetchMemoryData(); rerender('mem');
    } else if (act === 'mem-dispute') {
      const reason = prompt('Reason for disputing this memory:', 'Needs verification');
      if (!reason) return;
      await api(`/api/memory/${val}/dispute`, { method: 'POST', body: JSON.stringify({ reason, by: 'human' }) });
      await fetchMemoryData(); rerender('mem');
    } else if (act === 'mem-supersede') {
      const prev = S.memEntries.find((x) => x.id === val);
      const nextText = prompt('Enter updated statement to supersede this memory:', prev?.text || '');
      if (!nextText || !nextText.trim()) return;
      await api(`/api/memory/${val}/supersede`, { method: 'POST', body: JSON.stringify({ new_text: nextText.trim(), by: 'human' }) });
      await fetchMemoryData(); rerender('mem');
    } else if (act === 'mem-diff') {
      const diff = await api(`/api/memory/${val}/diff`);
      S.diffHtml =
        `<b>Supersede Diff (${esc(val)})</b><br/>` +
        (diff.supersedes ? `<span class="mu">BEFORE (v${diff.supersedes.version}):</span> ${esc(diff.supersedes.text)}<br/>` : '') +
        `<span style="color:var(--ok)">CURRENT (v${diff.current.version}):</span> ${esc(diff.current.text)}`;
      rerender('mem');
    }
  }

  document.addEventListener('click', (e) => {
    const btn = e.target.closest('[data-sb]');
    if (!btn) return;
    e.stopPropagation();
    handleAction(btn.dataset.sb, btn.dataset.val);
  });

  window.ScrumBridge = {
    renderMeeting,
    mountMeeting,
    renderMemory,
    mountMemory,
    fetchMemoryData,
  };
})();
