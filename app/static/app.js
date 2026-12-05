(() => {
  const ICONS = {
    home: '<path d="M3 10l8-7 8 7v9H3z"/><path d="M9 19v-5h4v5"/>',
    team: '<circle cx="8" cy="8" r="3"/><circle cx="16" cy="9" r="2.5"/><path d="M2 19c1-3.5 3.5-5 6-5s5 1.5 6 5M14 14.5c2.5 0 4.5 1.3 5.5 4.5"/>',
    meet: '<rect x="8" y="2" width="6" height="11" rx="3"/><path d="M4 11a7 7 0 0014 0M11 18v3"/>',
    mem: '<path d="M5 4h12M5 9h12M5 14h8M5 19h6"/>',
    agents: '<path d="M8 6l-5 5 5 5M14 6l5 5-5 5"/>',
  };

  const PAGES = [
    ['home', 'Project Home'],
    ['team', 'Team Matching'],
    ['meet', 'Meeting Room'],
    ['mem', 'Memory Timeline'],
    ['agents', 'Agents & MCP'],
  ];

  const ACTORS = {
    human: { label: 'Human', token: 'hu' },
    meet: { label: 'Meeting Agent', token: 'me' },
    mcp: { label: 'MCP Agent', token: 'mc' },
  };

  const COLUMNS = [
    { key: 'todo', label: 'To do' },
    { key: 'in_progress', label: 'In progress' },
    { key: 'review', label: 'Review' },
    { key: 'done', label: 'Done' },
  ];

  const COL_STATUS = {
    todo: 'to-do',
    in_progress: 'in progress',
    review: 'review',
    done: 'done',
  };

  const TYPE_COLORS = {
    decision: 'acc',
    blocker: 'crit',
    progress: 'ok',
    override: 'warn',
    fact: 'hu',
    profile: 'me',
  };

  const STARTER_PROMPTS = [
    {
      title: '4-Hour Hackathon MVP',
      desc: 'Fast-paced build with voice standup, API & demo',
      text: 'We are building an AI study planner web app for our 4-hour hackathon (deadline: today 6:00 PM). Team: Maya (Frontend/UX), Liam (Backend/API), Chloe (AI/QA). Key deliverables:\n- Design clean onboarding and schedule UI\n- Build FastAPI backend with Gemini task scheduling\n- Add calendar export and live demo polish',
    },
    {
      title: '2-Week Product Sprint',
      desc: 'Full-stack feature release with clear dependencies',
      text: 'Two-week sprint to launch team billing & usage analytics by Fri 18 Dec. Team: Priya (Backend), Noah (Frontend), Sam (Data/Infra). Scope:\n- Usage metering pipeline and API endpoints\n- Billing dashboard charts and export\n- Stripe webhook integration and QA',
    },
    {
      title: 'API Migration & Launch',
      desc: 'Zero-downtime rollout with standup tracking',
      text: 'Migrate our legacy REST API to Cloud Run with zero downtime by next Wednesday. Team: Alex (Infra), Dana (Backend). Milestones:\n- Containerize service and add /healthz endpoint\n- Mirror traffic and benchmark latency\n- Cut over DNS and monitor error budgets',
    },
  ];

  const UI = {
    page: 'home',
    blockersOnly: false,
    memTypeFilter: 'all',
    memActorFilter: 'all',
    selectedFitCell: null, // { i, j }
    healthMs: null,
    healthOk: true,
    flashSeq: false,
    overlay: null, // null | { kind: 'cmd' | 'newTask' | 'override' | 'screenCandidate' | 'task', taskId?: string }
    cmdQuery: '',
    lastPage: 'home',
    // Start page & persistent chat sidebar state
    chatOpen: true,
    chatDraft: '',
    startDraft: '',
    chatBusy: false,
    uploadingDoc: false,
    pendingDocIds: [],
    chatError: '',
  };

  let DATA = null;
  let waveTimer = null;

  const esc = (s) =>
    String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');

  const formatChatText = (s) =>
    esc(s)
      .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
      .replace(/`([^`]+)`/g, '<span class="mo">$1</span>');

  const icon = (k) => `<svg viewBox="0 0 22 22" aria-hidden="true">${ICONS[k]}</svg>`;

  const actorBadge = (actorKey) => {
    const a = ACTORS[actorKey] || ACTORS.human;
    return `<span class="bd" style="--c:var(--${a.token})">${a.label}</span>`;
  };

  // Strict lookup: an empty/unknown assignee means the task is Unassigned (never fall back to person #1).
  const findPerson = (initials) =>
    initials ? (DATA?.people || []).find((p) => p.initials === initials) || null : null;

  const avatar = (initials) => {
    const p = findPerson(initials);
    if (!p) return '<span class="av unassigned" title="Unassigned">?</span>';
    return `<span class="av" style="--c:${p.color}" title="${esc(p.name)}">${esc(p.initials)}</span>`;
  };

  const personPill = (initials) => {
    const p = findPerson(initials);
    if (!p) return '<span class="person-pill unassigned" title="No one is assigned yet"><span class="av unassigned">?</span><span>Unassigned</span></span>';
    return `<span class="person-pill" style="--c:${p.color}" title="Assigned to ${esc(p.name)}">${avatar(p.initials)}<span>${esc(p.name)}</span></span>`;
  };

  const assigneeDropdown = (task) => {
    const p = findPerson(task.assignee);
    const col = p ? p.color : '#9CA3AF';
    return `
      <span class="assignee-dd${p ? '' : ' unassigned'}" style="--c:${col}" data-stop-card="1">
        ${avatar(task.assignee)}
        <select data-card-assignee="${esc(task.id)}" aria-label="Change assignee for ${esc(task.id)}">
          <option value=""${p ? '' : ' selected'}>Unassigned</option>
          ${DATA.people
            .map(
              (person) =>
                `<option value="${person.initials}"${person.initials === task.assignee ? ' selected' : ''}>${esc(
                  person.name
                )}</option>`
            )
            .join('')}
        </select>
      </span>`;
  };

  const progressColor = (task) => {
    if (task.blocked) return 'var(--crit)';
    if (task.progress >= 100 || task.column === 'done') return 'var(--ok)';
    if (task.column === 'review') return 'var(--warn)';
    const p = findPerson(task.assignee);
    return p ? p.color : 'var(--acc)';
  };

  async function fetchHealth() {
    const t0 = performance.now();
    try {
      const res = await fetch('/healthz');
      UI.healthOk = res.ok;
      UI.healthMs = Math.max(1, Math.round(performance.now() - t0));
    } catch {
      UI.healthOk = false;
      UI.healthMs = null;
    }
  }

  async function loadState() {
    const res = await fetch('/api/state');
    DATA = await res.json();
  }

  async function apiPost(url, body, flash = true) {
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : '{}',
    });
    if (!res.ok) return null;
    const json = await res.json();
    if (json.state) {
      DATA = json.state;
      if (flash) triggerSeqFlash();
      render();
    }
    return json;
  }

  async function apiPatch(url, body) {
    const res = await fetch(url, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!res.ok) return null;
    const json = await res.json();
    if (json.state) {
      DATA = json.state;
      triggerSeqFlash();
      render();
      window.ScrumBridge?.refreshContext?.();
    }
    return json;
  }

  async function apiPut(url, body) {
    const res = await fetch(url, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!res.ok) return;
    const json = await res.json();
    if (json.state) {
      DATA = json.state;
      triggerSeqFlash();
      render();
    }
  }

  async function apiUpload(url, file) {
    const fd = new FormData();
    fd.append('file', file);
    const res = await fetch(url, { method: 'POST', body: fd });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      alert(err.detail || 'Upload failed. Please use .pdf, .txt, or .md.');
      return;
    }
    const json = await res.json();
    if (json.state) {
      DATA = json.state;
      triggerSeqFlash();
      render();
    }
  }

  function triggerSeqFlash() {
    UI.flashSeq = true;
    setTimeout(() => {
      UI.flashSeq = false;
      const el = document.querySelector('.seq');
      if (el) el.classList.remove('flash');
    }, 950);
  }

  /* ---------- File Reading & Upload Helpers ---------- */
  function readFilePayload(file) {
    return new Promise((resolve, reject) => {
      const isPdf = file.name.toLowerCase().endsWith('.pdf') || file.type === 'application/pdf';
      const reader = new FileReader();
      reader.onerror = () => reject(new Error(`Failed to read ${file.name}`));
      if (isPdf) {
        reader.onload = () => {
          const dataUrl = String(reader.result || '');
          const b64 = dataUrl.includes(',') ? dataUrl.split(',')[1] : dataUrl;
          resolve({ filename: file.name, content: b64, is_base64: true, content_type: file.type || 'application/pdf' });
        };
        reader.readAsDataURL(file);
      } else {
        reader.onload = () => {
          resolve({ filename: file.name, content: String(reader.result || ''), is_base64: false, content_type: file.type || 'text/plain' });
        };
        reader.readAsText(file);
      }
    });
  }

  async function uploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    UI.uploadingDoc = true;
    UI.chatError = '';
    render();
    try {
      for (const f of files) {
        const payload = await readFilePayload(f);
        const res = await fetch('/api/chat/upload', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        if (!res.ok) {
          const errText = await res.text();
          throw new Error(errText || `Upload failed for ${f.name}`);
        }
        const json = await res.json();
        if (json.state) DATA = json.state;
        if (json.document?.id && !UI.pendingDocIds.includes(json.document.id)) {
          UI.pendingDocIds.push(json.document.id);
        }
      }
      triggerSeqFlash();
      window.ScrumBridge?.refreshContext?.();
    } catch (err) {
      UI.chatError = err.message || 'Could not upload document';
    } finally {
      UI.uploadingDoc = false;
      render();
    }
  }

  async function sendChatMessage(mode, rawText) {
    const text = (rawText || '').trim();
    if (!text || UI.chatBusy) return;
    UI.chatBusy = true;
    UI.chatError = '';
    if (mode === 'start') UI.startDraft = '';
    else UI.chatDraft = '';
    render();

    try {
      const res = await fetch('/api/chat/message', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message: text,
          mode,
          doc_ids: UI.pendingDocIds,
        }),
      });
      if (!res.ok) throw new Error(await res.text());
      const json = await res.json();
      if (json.state) DATA = json.state;
      UI.pendingDocIds = [];
      if (mode === 'start') {
        UI.page = 'home';
        UI.chatOpen = true;
      }
      triggerSeqFlash();
      window.ScrumBridge?.refreshContext?.();
    } catch (err) {
      UI.chatError = err.message || 'Scrummy could not process that message.';
    } finally {
      UI.chatBusy = false;
      render();
      scrollChatToBottom();
    }
  }

  function scrollChatToBottom() {
    requestAnimationFrame(() => {
      const el = document.getElementById('chat-msgs');
      if (el) el.scrollTop = el.scrollHeight;
    });
  }

  /* ---------- Start Page (ChatGPT-style Project Intake) ---------- */
  function renderStartPage() {
    const docs = DATA.documents || [];
    const docChips = docs.length
      ? `<div class="doc-chips">
           ${docs
             .map(
               (d) => `
               <span class="doc-chip" title="${esc(d.summary || d.filename)}">
                 <span>📄</span>
                 <span class="doc-name">${esc(d.filename)}</span>
               </span>`
             )
             .join('')}
         </div>`
      : '';

    return `
      <header class="start-top">
        <div class="brand" style="padding:0"><i></i>Scrummy</div>
        <div class="chips">
          <span class="chip" title="FastAPI /healthz status">
            <span class="dot" style="--c:${UI.healthOk ? 'var(--ok)' : 'var(--crit)'}"></span>
            /healthz <b>${UI.healthOk ? 'ok' : 'down'}</b>
          </span>
          <button class="btn gh" data-act="enterWorkspace">Open existing workspace →</button>
        </div>
      </header>
      <main class="start-main">
        <div class="start-wrap">
          <div class="start-hero">
            <span class="start-kicker">Gemini 4 Argon · Live Standup · Shared Memory</span>
            <h1>What are we building today?</h1>
            <p>
              Describe your project, team, and deadline like a normal chat — and attach team documents (PRDs, specs, notes).
              Scrummy splits the work into tasks, keeps this chat docked in your workspace, and maintains everything through Daily Standups &amp; Shared Memory.
            </p>
          </div>

          <div class="start-composer" id="start-dropzone">
            ${docChips}
            <textarea
              id="start-prompt"
              placeholder="Example: We're building a mobile checkout redesign due Friday. Team: Maya (Frontend), Liam (Backend). Split the PRD into sprint tasks with dependencies..."
              ${UI.chatBusy ? 'disabled' : ''}
            >${esc(UI.startDraft)}</textarea>
            ${UI.chatError ? `<div style="color:var(--crit);font-size:12.5px">${esc(UI.chatError)}</div>` : ''}
            <div class="composer-bar">
              <div class="chips">
                <input id="start-file-in" type="file" multiple accept=".txt,.md,.csv,.json,.pdf" hidden />
                <button type="button" class="btn gh sm" data-act="pickStartDocs" ${UI.uploadingDoc || UI.chatBusy ? 'disabled' : ''}>
                  ${UI.uploadingDoc ? 'Uploading...' : '+ Upload team docs'}
                </button>
                <span class="mu" style="font-size:12px">.md, .txt, .csv, .json, .pdf</span>
              </div>
              <button type="button" class="btn" data-act="submitStart" ${UI.chatBusy ? 'disabled' : ''}>
                ${UI.chatBusy ? 'Splitting tasks...' : 'Start & Split Tasks →'}
              </button>
            </div>
          </div>

          <div class="starter-grid">
            ${STARTER_PROMPTS.map(
              (sp, i) => `
              <button type="button" class="starter-card" data-starter="${i}">
                <b>${esc(sp.title)}</b>
                <span>${esc(sp.desc)}</span>
              </button>`
            ).join('')}
          </div>

          <div class="start-flow-steps">
            <span><b>1.</b> Enter project context</span>
            <span>→</span>
            <span><b>2.</b> Upload team docs</span>
            <span>→</span>
            <span><b>3.</b> Tasks split &amp; tracked in Daily Standup</span>
            <span>→</span>
            <span><b>4.</b> Maintained in Shared Memory</span>
          </div>
        </div>
      </main>`;
  }

  /* ---------- Persistent Right-Hand Scrummy Chat Sidebar ---------- */
  function renderChatSidebar() {
    const msgs = DATA.chat || [];
    const docs = DATA.documents || [];

    const docsStrip = `
      <div class="chat-docs-strip">
        <span class="mu" style="font-size:11.5px;font-weight:600">Docs (${docs.length}):</span>
        ${
          docs.length
            ? docs
                .slice(0, 4)
                .map(
                  (d) =>
                    `<span class="doc-chip" title="${esc(d.summary || d.filename)}">📄 <span class="doc-name">${esc(d.filename)}</span></span>`
                )
                .join('')
            : '<span class="mu" style="font-size:11.5px">None uploaded yet</span>'
        }
      </div>`;

    const firstOpenTask = DATA.tasks.find((t) => t.column !== 'done');
    const splitSample = firstOpenTask ? `Split ${firstOpenTask.id} into smaller subtasks` : 'Add a new task for launch QA';

    const msgsHtml = msgs.length
      ? msgs
          .map((m) => {
            const atts = (m.attachments || []).length
              ? `<div class="doc-chips" style="margin-bottom:4px">${m.attachments
                  .map((a) => `<span class="doc-chip">📄 ${esc(a.filename)}</span>`)
                  .join('')}</div>`
              : '';
            const acts = (m.actions || []).length
              ? `<div class="cmsg-actions">${m.actions
                  .map((a) => `<span class="cmsg-act-pill">✓ ${esc(a)}</span>`)
                  .join('')}</div>`
              : '';
            return `
              <div class="cmsg ${m.role}">
                ${atts}
                <div class="cmsg-bubble">${formatChatText(m.text)}</div>
                ${acts}
                <div class="cmsg-meta">
                  <span>${m.role === 'user' ? 'You' : 'Scrummy'}</span>
                  <span class="mo">${esc(m.time || '')}</span>
                </div>
              </div>`;
          })
          .join('')
      : `
        <div class="chat-empty">
          <p><b>Scrummy Context &amp; Task Assistant</b><br/>Upload team docs, split tasks, or update sprint context — everything syncs with Shared Memory and Daily Standup.</p>
          <div class="chat-quick-list">
            <button type="button" class="chat-quick-btn" data-chat-quick="${esc(splitSample)}">✂️ ${esc(splitSample)}</button>
            <button type="button" class="chat-quick-btn" data-chat-quick="What tasks are currently open or blocked?">🔍 What tasks are open or blocked?</button>
            <button type="button" class="chat-quick-btn" data-chat-quick="Add a task to prepare the Friday demo walkthrough">➕ Add a task for demo walkthrough</button>
          </div>
        </div>`;

    const busyHtml = UI.chatBusy
      ? `<div class="cmsg assistant"><div class="cmsg-bubble" style="color:var(--mu)">Scrummy is updating tasks &amp; memory...</div></div>`
      : '';

    return `
      <aside class="chat-side" aria-label="Scrummy Chat Sidebar">
        <div class="chat-head">
          <div class="chat-head-title">
            <b><span class="dot" style="--c:var(--me)"></span>Scrummy Chat</b>
            <small>Context, team docs &amp; task splitting</small>
          </div>
          <button type="button" class="btn gh sm" data-act="toggleChat" title="Collapse chat sidebar">Hide</button>
        </div>
        ${docsStrip}
        <div class="chat-msgs" id="chat-msgs">
          ${msgsHtml}
          ${busyHtml}
        </div>
        <div class="chat-comp" id="sidebar-dropzone">
          ${UI.chatError ? `<div style="color:var(--crit);font-size:12px">${esc(UI.chatError)}</div>` : ''}
          <textarea
            id="sidebar-chat-input"
            placeholder="Give context, ask to split a task (e.g. 'Split T-1'), or upload docs..."
            ${UI.chatBusy ? 'disabled' : ''}
          >${esc(UI.chatDraft)}</textarea>
          <div class="chat-comp-bar">
            <input id="sidebar-file-in" type="file" multiple accept=".txt,.md,.csv,.json,.pdf" hidden />
            <button type="button" class="btn gh sm" data-act="pickSidebarDocs" ${UI.uploadingDoc || UI.chatBusy ? 'disabled' : ''}>
              ${UI.uploadingDoc ? 'Uploading...' : '+ Doc'}
            </button>
            <button type="button" class="btn sm" data-act="sendSidebarChat" ${UI.chatBusy ? 'disabled' : ''}>
              ${UI.chatBusy ? 'Sending...' : 'Send'}
            </button>
          </div>
        </div>
      </aside>`;
  }

  /* ---------- Persistent Shell ---------- */
  function renderSidebar() {
    const connectedCount = DATA.agents.filter((a) => a.status === 'ok').length;
    return `
      <nav class="side" aria-label="Main navigation">
        <div class="brand"><i></i>Scrummy</div>
        ${PAGES.map(
          ([key, label]) => `
            <button class="nav${UI.page === key ? ' on' : ''}" data-p="${key}">
              ${icon(key)}<span>${label}</span>
            </button>`
        ).join('')}
        <div class="foot">
          <button class="btn gh sm" style="width:100%;justify-content:center;margin-bottom:10px" data-act="goStart">
            ← Start Page
          </button>
          <div class="actor-legend" aria-label="Actor colour legend">
            <span><i class="dot" style="--c:var(--hu)"></i>Human</span>
            <span><i class="dot" style="--c:var(--me)"></i>Meeting</span>
            <span><i class="dot" style="--c:var(--mc)"></i>MCP</span>
          </div>
          ${connectedCount} of ${DATA.agents.length} agents live<br />
          Target: ${esc(DATA.sprint.ends)}
        </div>
      </nav>`;
  }

  function renderTopbar() {
    const m = DATA.meeting;
    const micState = !m.micOn
      ? ['Mic off', 'var(--mu)']
      : m.interjecting
      ? ['Interjecting', 'var(--warn)']
      : ['Silent', 'var(--ok)'];

    return `
      <header class="top">
        <span class="proj">${esc(DATA.sprint.name)}</span>
        <button class="cmd" data-open="cmd" aria-label="Open command bar">
          <span>Search or run a command</span>
          <kbd>⌘K</kbd>
        </button>
        <span class="sp"></span>
        <span class="chip" title="FastAPI /healthz status">
          <span class="dot" style="--c:${UI.healthOk ? 'var(--ok)' : 'var(--crit)'}"></span>
          /healthz <b>${UI.healthOk ? 'ok' : 'down'}</b>
        </span>
        <button class="chip clickable" data-p="meet" title="Open Meeting Room">
          <span class="dot" style="--c:${micState[1]}"></span>
          Standup <b>${micState[0]}</b>
        </button>
        <button class="chip clickable seq${UI.flashSeq ? ' flash' : ''}" data-p="mem" title="View Memory Timeline">
          mem <b>#${DATA.seq}</b>
        </button>
        <button class="chip clickable chat-toggle${UI.chatOpen ? ' on' : ''}" data-act="toggleChat" title="Toggle Scrummy Chat Sidebar">
          <span class="dot" style="--c:var(--me)"></span>
          <b>Scrummy Chat</b>
        </button>
      </header>`;
  }

  /* ---------- 1. Project Home ---------- */
  function renderPercentageBoard() {
    const tasks = DATA.tasks;
    const totalPts = tasks.reduce((sum, t) => sum + (t.points ?? 3), 0);
    const donePts = tasks.reduce(
      (sum, t) => sum + ((t.points ?? 3) * (t.progress ?? 0)) / 100,
      0
    );
    const totalPct = totalPts ? Math.round((donePts / totalPts) * 100) : 0;
    const expectedPct = DATA.sprint.expectedPct ?? 50;
    const delta = totalPct - expectedPct;
    const paceClass = delta >= 0 ? 'ahead' : 'behind';
    const paceText =
      delta > 0
        ? `${delta}% ahead of plan`
        : delta < 0
        ? `${Math.abs(delta)}% behind plan`
        : 'On plan';

    const colBlocks = COLUMNS.map((col) => {
      const colTasks = tasks.filter((t) => t.column === col.key);
      const colPts = colTasks.reduce((sum, t) => sum + (t.points ?? 3), 0);
      const colShare = totalPts ? Math.round((colPts / totalPts) * 100) : 0;
      const barCol = col.key === 'done' ? 'var(--ok)' : 'var(--ink)';
      const taskWord = colTasks.length === 1 ? 'task' : 'tasks';
      return `
        <div class="pct-col">
          <div class="pct-col-label">${col.label} · ${colTasks.length} ${taskWord}</div>
          <div class="pct-col-val"><b>${colShare}%</b> of points</div>
          <div class="pct-bar"><i style="width:${colShare}%;--c:${barCol}"></i></div>
        </div>`;
    }).join('');

    return `
      <section class="pn pct-board" aria-label="Sprint completion percentage board">
        <div class="pct-summary">
          <div class="pct-big">${totalPct}%</div>
          <div class="pct-sub">${esc(DATA.sprint.name)} complete · ${donePts.toFixed(1)} of ${totalPts} pts</div>
          <div class="pct-pace ${paceClass}">${paceText}</div>
        </div>
        <div class="pct-right">
          <div class="pct-main-wrap">
            <div class="pct-expected" style="left:${expectedPct}%">
              <span>Expected today ${expectedPct}%</span>
            </div>
            <div class="pct-track">
              <i style="width:${totalPct}%"></i>
            </div>
          </div>
          <div class="pct-cols">${colBlocks}</div>
        </div>
      </section>`;
  }

  function renderDepChips(task) {
    const upstream = task.dependsOn || [];
    const downstream = task.blocks || [];
    if (!upstream.length && !downstream.length) return '';

    const chips = [];
    upstream.forEach((depId) => {
      const depTask = DATA.tasks.find((t) => t.id === depId);
      const isDone = depTask && depTask.column === 'done';
      const isBlocked = depTask && depTask.blocked;
      const cls = isDone ? 'dep-done' : isBlocked ? 'dep-block' : 'dep-wait';
      const label = isDone ? `✓ After ${depId}` : `⏳ Waits on ${depId}`;
      chips.push(
        `<button type="button" class="dep-chip ${cls}" data-dep-jump="${esc(depId)}" title="Upstream dependency: ${esc(
          depTask?.title || depId
        )}">${label}</button>`
      );
    });

    downstream.forEach((blkId) => {
      const blkTask = DATA.tasks.find((t) => t.id === blkId);
      const isDone = task.column === 'done';
      const cls = isDone ? 'dep-done' : task.blocked ? 'dep-block' : 'dep-wait';
      const label = isDone ? `Unblocked ${blkId} →` : `Blocks ${blkId} →`;
      chips.push(
        `<button type="button" class="dep-chip ${cls}" data-dep-jump="${esc(blkId)}" title="Downstream task: ${esc(
          blkTask?.title || blkId
        )}">${label}</button>`
      );
    });

    return `<div class="dep-row">${chips.join('')}</div>`;
  }

  function renderHome() {
    const blockers = DATA.tasks.filter((t) => t.blocked);

    const boardCols = COLUMNS.map((col) => {
      const items = DATA.tasks.filter((t) => t.column === col.key);
      return `
        <div class="board-col" data-drop-col="${col.key}">
          <div class="colh"><span>${col.label}</span><span>${items.length}</span></div>
          ${items
            .map((task) => {
              const a = ACTORS[task.actor] || ACTORS.human;
              const dim = UI.blockersOnly && !task.blocked ? ' dim' : '';
              const pct = task.progress ?? 0;
              return `
                <div class="card${dim}" draggable="true" tabindex="0" role="button" data-task="${esc(task.id)}" style="--ac:var(--${a.token})" title="Drag to move column · Click to inspect · Last actor: ${a.label}">
                  <div class="row">
                    <span class="mo mu">${esc(task.id)}</span>
                    <div class="chips" style="gap:4px">
                      ${task.blocked ? '<span class="tag">Blocked</span>' : ''}
                      <span class="pts-tag">${task.points ?? 3} pts</span>
                    </div>
                  </div>
                  <div style="font-weight:600">${esc(task.title)}</div>
                  <div class="card-prog" title="Progress tracked via standup & MCP">
                    <div class="pct-bar"><i style="width:${pct}%;--c:${progressColor(task)}"></i></div>
                    <span>${pct}%</span>
                  </div>
                  <div class="row" style="padding-top:2px">
                    ${assigneeDropdown(task)}
                  </div>
                </div>`;
            })
            .join('')}
        </div>`;
    }).join('');

    return `
      <div class="ttl">
        <h2>Project Home</h2>
        <div class="chips">
          <button class="btn" data-open="newTask">+ New task</button>
          <button class="btn gh${UI.blockersOnly ? ' active' : ''}" data-act="toggleBlockers">Blockers (${blockers.length})</button>
          <button class="btn gh" data-p="meet">Daily Standup</button>
        </div>
      </div>

      ${renderPercentageBoard()}

      <div class="pn board-panel">
        <div class="h">
          <span>Board <small>drag cards between columns · hover to highlight dependencies</small></span>
          <small>3px left strip = last actor</small>
        </div>
        <div class="dep-banner" id="dep-banner" aria-live="polite">${depBannerIdleHtml()}</div>
        <div class="board" id="kanban-board">${boardCols}</div>
      </div>`;
  }

  /* ---------- 2. Team Matching (F1) ---------- */
  function renderTeam() {
    const fm = DATA.fitMatrix || {
      tasks: [],
      taskIds: [],
      taskTitles: [],
      scores: [],
      rationales: [],
      matchedSkills: [],
      bestIndices: [],
      engine: 'local-decision-1',
    };
    const engineLabel =
      fm.engine === 'local-decision-1' ? 'Decision 1 · Local Engine' : `Live · ${fm.engine}`;
    const selCell = UI.selectedFitCell;

    const profileCards = DATA.people
      .map((p) => {
        const cap = p.capacity ?? 0;
        const capCol = cap > 100 ? 'var(--crit)' : cap > 80 ? 'var(--warn)' : 'var(--ok)';
        const fileBadge = p.resumeFilename
          ? `<span class="chip" style="padding:2px 8px;font-size:12px">
               <span class="dot" style="--c:var(--ok)"></span>
               <b>${esc(p.resumeFilename)}</b>
               <span class="mu">· ${(p.resumeChars || 0).toLocaleString()} chars read</span>
               <button type="button" data-clear-upload="${esc(p.initials)}" title="Remove uploaded file" style="all:unset;cursor:pointer;margin-left:4px;font-weight:700;color:var(--mu)">×</button>
             </span>`
          : '';
        return `
          <div class="pn profile-card" style="border-top:3px solid ${p.color}">
            <div class="profile-head">
              <div class="profile-who">
                ${avatar(p.initials)}
                <div>
                  <div style="font-weight:650;font-size:15px">${esc(p.name)}</div>
                  <div class="mu" style="font-size:12.5px">${
                    p.analyzed
                      ? esc((p.focusAreas || []).join(' · ') || 'Profile analyzed')
                      : 'No profile uploaded yet'
                  }</div>
                </div>
              </div>
              <span class="chip" style="font-size:12px">
                <span class="dot" style="--c:${capCol}"></span>
                <span class="mo"><b>${p.assignedPoints ?? 0}/${p.maxPoints ?? 26} pts</b></span> · ${cap}%
              </span>
            </div>

            <div class="field" style="gap:6px">
              <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
                <label for="bio-${esc(p.initials)}">Background, what they've learned &amp; what they do</label>
                ${fileBadge}
              </div>
              <textarea id="bio-${esc(p.initials)}" class="profile-bio" rows="4" placeholder="Write about your background, or upload a resume (.pdf, .txt, .md) below...">${esc(
                p.bio || ''
              )}</textarea>
            </div>

            <div class="profile-actions">
              <label class="upload-btn" title="Upload .pdf, .txt, or .md resume/profile">
                <span>Upload .pdf / .txt / .md</span>
                <input type="file" accept=".pdf,.txt,.md,application/pdf,text/plain,text/markdown" data-upload-member="${esc(
                  p.initials
                )}" />
              </label>
            </div>

            ${
              p.analyzed
                ? `<div class="ai-understand">
                     <div class="ai-understand-head">
                       <span>AI understanding · ${esc(p.name)}</span>
                       <span class="mu" style="font-weight:400">${esc((p.focusAreas || []).join(' · '))}</span>
                     </div>
                     <div>${esc(p.aiSummary)}</div>
                     <div class="chips">${(p.skills || [])
                       .map((s) => `<span class="skill">${esc(s)}</span>`)
                       .join('')}</div>
                   </div>`
                : ''
            }
          </div>`;
      })
      .join('');

    const todoCount = (fm.taskIds || []).length;
    const matrixRows = DATA.people
      .map((p, i) => {
        const rowScores = fm.scores?.[i] || [];
        const cells = rowScores
          .map((v, j) => {
            const isAssigned = fm.bestIndices?.[j] === i;
            const isSel = selCell && selCell.i === i && selCell.j === j;
            return `<td><div class="cell${isAssigned ? ' best' : ''}${isSel ? ' sel' : ''}" data-fit-i="${i}" data-fit-j="${j}" title="${esc(
              fm.taskTitles?.[j] || ''
            )} · click for rationale" style="background:color-mix(in srgb,#3B82F6 ${Math.round(
              v * 70
            )}%,transparent);color:${v > 0.7 ? '#fff' : 'var(--ink)'}">${v.toFixed(2)}</div></td>`;
          })
          .join('');
        return `<tr><td><b>${esc(p.name)}</b></td>${cells}</tr>`;
      })
      .join('');

    let fitNoteHtml =
      '<div class="fit-note"><span class="mu">Only <b>To do</b> tasks are scored and distributed here (In progress &amp; Review stay locked). Click any cell to inspect Decision 1 rationale.</span></div>';
    if (selCell && DATA.people[selCell.i] && fm.taskIds[selCell.j]) {
      const person = DATA.people[selCell.i];
      const taskId = fm.taskIds[selCell.j];
      const taskTitle = fm.taskTitles?.[selCell.j] || '';
      const score = fm.scores[selCell.i][selCell.j];
      const rat = fm.rationales?.[selCell.i]?.[selCell.j] || '';
      const matched = fm.matchedSkills?.[selCell.i]?.[selCell.j] || [];
      fitNoteHtml = `
        <div class="fit-note">
          <div>
            <b>${esc(person.name)} × ${esc(taskId)}</b> <span class="mu">(${esc(taskTitle)})</span>
            <span class="mo" style="margin:0 6px;font-weight:700">${score.toFixed(2)}</span>
            <span>${esc(rat)}</span>
          </div>
          <div class="chips">${matched.map((s) => `<span class="skill">${esc(s)}</span>`).join('')}</div>
        </div>`;
    }

    const rosterRows = DATA.people
      .map((p) => {
        const cap = p.capacity ?? 0;
        const barColor = cap > 100 ? 'var(--crit)' : cap > 80 ? 'var(--warn)' : p.color;
        const locked = p.lockedPoints ?? 0;
        const todo = p.todoPoints ?? 0;
        const total = p.assignedPoints ?? 0;
        const maxPts = p.maxPoints ?? 26;
        return `
          <div class="li">
            ${avatar(p.initials)}
            <div class="grow">
              <div style="font-weight:600">${esc(p.name)}</div>
              <div class="mu" style="font-size:12.5px">Locked: <span class="mo">${locked}p</span> · To do: <span class="mo">${todo}p</span></div>
            </div>
            <div style="width:42%">
              <div class="bar"><i style="width:${Math.min(100, cap)}%;--c:${barColor}"></i></div>
              <div class="mu" style="font-size:12.5px;text-align:right;margin-top:3px"><span class="mo">${total}/${maxPts} pts</span> · ${cap}%</div>
            </div>
          </div>`;
      })
      .join('');

    const overridesHtml = DATA.overrides.length
      ? DATA.overrides
          .map(
            (o) => `
            <div class="li">
              ${avatar(o.initials)}
              <div class="grow">
                <b>${esc(o.title)}</b>
                <div class="mu" style="font-size:13px">${esc(o.reason)}</div>
              </div>
              <span class="mo mu">${esc(o.time)}</span>
            </div>`
          )
          .join('')
      : '<p class="mu" style="margin:0;font-size:13px">No manual overrides logged yet.</p>';

    const plan = DATA.lastAssignmentPlan;
    const planBanner = plan
      ? `<div class="plan-banner">
           <span><b>Assigned ${plan.assignments.length} To do tasks evenly:</b> avg fit <span class="mo">${plan.avgFit.toFixed(
             2
           )}</span> · fairness <span class="mo">${plan.fairnessBefore.toFixed(2)} → ${plan.fairnessAfter.toFixed(
          2
        )}</span> (In progress &amp; Review untouched)</span>
           <button class="btn gh sm" data-p="home">View on Board →</button>
         </div>`
      : '';

    const fairOk = DATA.sprint.fairness >= DATA.sprint.fairnessTarget;

    return `
      <div class="ttl">
        <div class="chips" style="gap:10px">
          <h2>Team Matching</h2>
          <span class="chip"><span class="dot" style="--c:var(--hu)"></span>${esc(engineLabel)}</span>
        </div>
        <div class="chips">
          <button class="btn gh" data-open="override">+ Log override</button>
          <button class="btn" data-act="assign">Assign To do tasks evenly (${todoCount})</button>
        </div>
      </div>

      ${planBanner}

      <div class="profile-grid">${profileCards}</div>
      <div style="display:flex;justify-content:flex-end;margin:-4px 0 14px">
        <button class="btn" data-act="saveAllProfiles">Save &amp; understand</button>
      </div>

      <div class="g2">
        <div class="stackv">
          <div class="pn">
            <div class="h">To do fit-score matrix <small>${todoCount} To do tasks · outlined = current assignee</small></div>
            ${
              !fm.ready
                ? '<p class="mu" style="margin:0;font-size:13px">No profiles uploaded yet. Upload resumes or write backgrounds for your teammates above to generate Decision 1 fit scores.</p>'
                : todoCount
                ? `<div class="scroll">
                     <table>
                       <thead>
                         <tr><th></th>${(fm.tasks || []).map((t) => `<th>${esc(t)}</th>`).join('')}</tr>
                       </thead>
                       <tbody>${matrixRows}</tbody>
                     </table>
                   </div>
                   ${fitNoteHtml}`
                : '<p class="mu" style="margin:0;font-size:13px">No tasks currently in To do.</p>'
            }
          </div>
          <div class="pn">
            <div class="h">Override log <small>manual reassignments</small></div>
            ${
              overridesHtml
                ? `<div class="list">${overridesHtml}</div>`
                : '<p class="mu" style="margin:0;font-size:13px">No manual overrides logged yet.</p>'
            }
          </div>
        </div>
        <div class="stackv">
          <div class="pn">
            <div class="h">Workload fairness <small>target ≥ ${DATA.sprint.fairnessTarget.toFixed(2)}</small></div>
            <div class="kv" style="color:${fairOk ? 'var(--ok)' : 'var(--warn)'}">${DATA.sprint.fairness.toFixed(2)}</div>
            <div class="kd">Balances To do story points around locked In progress &amp; Review work.</div>
          </div>
          <div class="pn">
            <div class="h">Workload balance <small>Joely &amp; Hongyi</small></div>
            <div class="list">${rosterRows}</div>
          </div>
        </div>
      </div>`;
  }

  /* ---------- 3. Meeting Room Fallback (F2) ---------- */
  function renderMeeting() {
    const m = DATA.meeting;
    const statusText = !m.micOn
      ? 'Mic off'
      : m.interjecting
      ? 'Interjecting'
      : 'Silent · listening';
    const statusCol = !m.micOn ? 'var(--mu)' : m.interjecting ? 'var(--warn)' : 'var(--ok)';

    let seed = 3;
    const rand = () => ((seed = (seed * 16807) % 2147483647) / 2147483647);
    const bars = Array.from({ length: 28 }, () => {
      const h = m.micOn ? Math.round(8 + rand() * (m.interjecting ? 38 : 28)) : 4;
      return `<i style="height:${h}px"></i>`;
    }).join('');

    const transcriptHtml = m.transcript
      .map((line) => {
        if (line.highlight === 'agent') {
          return `<p class="agentline"><b>${esc(line.speaker)}</b>${esc(line.text)}</p>`;
        }
        const body = line.highlight
          ? `<mark style="--c:var(--${line.highlight})">${esc(line.text)}</mark>`
          : esc(line.text);
        return `<p><b>${esc(line.speaker)}</b>${body}</p>`;
      })
      .join('');

    const railHtml = m.detected
      .map(
        (d) => `
        <h5>${esc(d.category)}</h5>
        <div class="it" style="--c:var(--${d.color})">${esc(d.text)}</div>`
      )
      .join('');

    return `
      <div class="ttl">
        <h2>Meeting Room</h2>
        <span class="mu">Gemini Live API · WebSocket</span>
      </div>
      <div class="g2">
        <div class="stackv">
          <div class="pn stage">
            <div id="live-wave" class="wave${!m.micOn ? ' off' : m.interjecting ? ' alert' : ''}">${bars}</div>
            <span class="chip" style="font-size:14px;color:${statusCol}">
              <span class="dot" style="--c:${statusCol}"></span>${statusText}
            </span>
            <div class="chips" style="justify-content:center">
              <button class="btn${m.micOn ? ' gh' : ''}" data-act="mic">
                ${m.micOn ? 'Disconnect mic' : 'Connect mic'}
              </button>
              <button class="btn gh" data-act="flag">Simulate HIGH flag</button>
            </div>
          </div>
          <div class="pn tr">
            <div class="h">Live transcript <small>silent unless addressed or CRITICAL/HIGH</small></div>
            ${transcriptHtml}
          </div>
        </div>
        <div class="pn rail">
          <div class="h">Detected <small>${actorBadge('meet')}</small></div>
          ${railHtml}
        </div>
      </div>`;
  }

  /* ---------- 4. Memory Timeline Fallback (F4) ---------- */
  function renderMemory() {
    const types = ['all', 'decision', 'blocker', 'progress', 'override', 'fact'];
    const filtered = DATA.memory.filter((m) => {
      const matchType = UI.memTypeFilter === 'all' || m.type === UI.memTypeFilter;
      const matchActor = UI.memActorFilter === 'all' || m.actor === UI.memActorFilter;
      return matchType && matchActor;
    });

    const swimlanes = Object.entries(ACTORS)
      .map(([key, info]) => {
        const entries = DATA.memory.filter((m) => m.actor === key);
        const dots = entries
          .map((m, idx) => {
            let pct = 95 - idx * 14;
            if (/^\d{2}:\d{2}$/.test(m.time)) {
              const mins = (+m.time.slice(0, 2) - 9) * 60 + +m.time.slice(3);
              pct = Math.max(4, Math.min(96, Math.round((mins / 90) * 90)));
            }
            return `<i style="--c:var(--${info.token});left:${pct}%" title="#${m.seq} (${m.time}): ${esc(m.text)}"></i>`;
          })
          .join('');
        return `
          <div class="lr">
            <span style="font-size:13px">${info.label}</span>
            <div class="tk">${dots}</div>
          </div>`;
      })
      .join('');

    const d = DATA.sprint.digest;

    return `
      <div class="ttl">
        <h2>Memory Timeline</h2>
        <div class="chips">
          ${types
            .map(
              (f) =>
                `<button class="fch${UI.memTypeFilter === f ? ' on' : ''}" data-ftype="${f}">${
                  f === 'all' ? 'All types' : f
                }</button>`
            )
            .join('')}
        </div>
      </div>

      <div class="pn lanesviz" style="margin-bottom:14px">
        <div class="h">
          <span>Activity by actor <small>click an actor chip to filter</small></span>
          <div class="chips">
            <button class="fch${UI.memActorFilter === 'all' ? ' on' : ''}" data-factor="all">All actors</button>
            ${Object.entries(ACTORS)
              .map(
                ([key, info]) => `
                <button class="fch${UI.memActorFilter === key ? ' on' : ''}" data-factor="${key}">
                  <i class="dot" style="--c:var(--${info.token})"></i>${info.label}
                </button>`
              )
              .join('')}
          </div>
        </div>
        ${swimlanes}
      </div>

      <div class="g2">
        <div class="pn">
          <div class="h">Append-only ledger <small>${filtered.length} shown of #${DATA.seq}</small></div>
          ${
            filtered
              .map(
                (m) => `
              <div class="ent">
                <span class="mo mu">#${m.seq}</span>
                <span class="mo mu">${esc(m.time)}</span>
                <span>${esc(m.text)}</span>
                <div class="meta">
                  <span class="pl" style="--c:var(--${TYPE_COLORS[m.type] || 'acc'})">${esc(m.type)}</span>
                  ${actorBadge(m.actor)}
                </div>
              </div>`
              )
              .join('') || '<p class="mu">No memory entries match the current filters.</p>'
          }
        </div>
        <div class="pn digest">
          <div class="h">Pinned · Argon digest #${d.number}</div>
          <p style="margin:0 0 8px">${esc(d.summary)}</p>
          <span class="mu" style="font-size:13px">Covers ${esc(d.range)}</span>
        </div>
      </div>`;
  }

  /* ---------- 5. Agents & MCP (F3) ---------- */
  function renderAgents() {
    const origin = window.location.origin;
    const snippet = JSON.stringify(
      {
        mcpServers: {
          scrummy: {
            url: `${origin}/mcp`,
            headers: {
              Authorization: 'Bearer YOUR_MCP_TOKEN',
              'X-Agent-Owner': 'YOUR_NAME',
              'X-Agent-Name': 'YOUR_AI_AGENT',
            },
          },
        },
      },
      null,
      2
    );

    const liveAgents = UI.mcpAgents || [];
    const agentsHtml = liveAgents.length
      ? liveAgents
          .map(
            (a) => `
        <div class="li">
          <span class="dot" style="--c:var(--ok)"></span>
          <div class="grow">
            <b class="mo" style="font-size:14px">${esc(a.agent_name)}</b>
            <span class="mu"> · owner: <b>${esc(a.owner_name)}</b> · last: <span class="mo">${esc(a.last_tool)}</span></span>
          </div>
          <span class="mo" style="color:var(--ok)">✓ ${a.applied_writes}</span>
          <span class="mo" style="color:var(--crit)">✕ ${a.blocked_writes}</span>
        </div>`
          )
          .join('')
      : DATA.agents
          .map(
            (a) => `
        <div class="li">
          <span class="dot" style="--c:var(--${a.status})"></span>
          <div class="grow">
            <b class="mo" style="font-size:14px">${esc(a.id)}</b>
            <span class="mu"> · ${esc(a.client)}</span>
          </div>
          <span class="mo">${esc(a.task)}</span>
          <span class="mu" style="font-size:13px;white-space:nowrap">♥ ${esc(a.heartbeat)}</span>
        </div>`
          )
          .join('');

    const queue = UI.reviewQueue || [];
    const queueHtml = queue.length
      ? queue
          .map((t) => {
            const verdict = (t.verification && t.verification.verdict) || 'UNVERIFIED';
            const evList = (t.evidence || [])
              .map((e) => `<div class="mo mu" style="font-size:12px">[${esc(e.type)}] ${esc(e.value)}</div>`)
              .join('');
            return `
        <div class="li" style="flex-direction:column;align-items:stretch;gap:6px">
          <div style="display:flex;align-items:center;gap:8px">
            <b class="grow">${esc(t.title)}</b>
            <span class="chip">${esc(verdict)}</span>
          </div>
          <div class="mu" style="font-size:12px">
            Owner: ${esc(t.owner_name || 'Unassigned')}${
              t.claimed_by_agent
                ? ` · Submitted by AI: <b class="mo">${esc(t.claimed_by_agent)}</b> (${esc(t.claimed_by_owner || '?')})`
                : ''
            }
          </div>
          ${evList || '<div class="mu" style="font-size:12px">No evidence attached</div>'}
          <div style="display:flex;gap:8px;margin-top:4px">
            <button class="btn sm" data-act="approveMcpTask" data-tid="${esc(t.id)}">Approve &amp; Mark Done</button>
            <button class="btn gh sm" data-act="rejectMcpTask" data-tid="${esc(t.id)}">Request Changes</button>
          </div>
        </div>`;
          })
          .join('')
      : '<div class="mu" style="font-size:13px;padding:6px 0">No tasks currently awaiting human approval.</div>';

    const audit = UI.mcpAudit || [];
    const auditHtml = audit.length
      ? audit
          .map((e) => {
            const color = e.outcome === 'applied' ? 'var(--ok)' : e.outcome === 'rejected' ? 'var(--crit)' : 'var(--warn)';
            const label = e.outcome === 'applied' ? 'APPLIED' : e.outcome === 'rejected' ? 'BLOCKED' : 'DRY RUN';
            return `
        <div class="li" style="flex-direction:column;align-items:stretch;gap:4px;border-left:3px solid ${color};padding-left:10px">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <span class="mo" style="color:${color};font-weight:600">${label}</span>
            <b class="mo">${esc(e.agent_name)}</b>
            <span class="mu">(owner: <b>${esc(e.owner_name)}</b>)</span>
            <span class="mo" style="color:var(--mc)">${esc(e.tool_name)}</span>
            <span class="mo mu grow">${esc(e.target_type)}:${esc(e.target_id)}</span>
          </div>
          <div class="mu" style="font-size:12px">${esc(e.summary || e.reason || '')}</div>
        </div>`;
          })
          .join('')
      : '<div class="mu" style="font-size:13px;padding:6px 0">No MCP audit entries recorded yet.</div>';

    return `
      <div class="ttl">
        <h2>Agents &amp; MCP</h2>
        <div style="display:flex;gap:8px;align-items:center">
          <button class="btn gh sm" data-act="refreshMcp">Refresh Live Audit</button>
          <span class="chip">
            <span class="dot" style="--c:${UI.healthOk ? 'var(--ok)' : 'var(--crit)'}"></span>
            /healthz <b>${UI.healthOk ? `200 · ${UI.healthMs ?? 12} ms` : 'offline'}</b>
          </span>
        </div>
      </div>
      <div class="g2">
        <div class="stackv">
          <div class="pn">
            <div class="h">Connected AI agents <small>${liveAgents.length || DATA.agents.length}</small></div>
            <div class="list">${agentsHtml}</div>
          </div>
          <div class="pn">
            <div class="h">Human approval queue (review &rarr; done) <small>${queue.length}</small></div>
            <p class="mu" style="font-size:12px;margin:0 0 8px">
              External AI agents can never mark tasks <b>done</b>. Inspect evidence and approve below.
            </p>
            <div class="list">${queueHtml}</div>
          </div>
          <div class="pn">
            <div class="h">
              Connect a coding agent (/mcp)
              <button class="btn gh sm" data-act="copyMcp">Copy</button>
            </div>
            <pre id="mcp-json">${esc(snippet)}</pre>
            <p class="mu" style="font-size:13px;margin:10px 0 0">
              Paste into your coding agent's MCP config, then set <span class="mo">YOUR_MCP_TOKEN</span>, <span class="mo">YOUR_NAME</span>, and <span class="mo">YOUR_AI_AGENT</span>.
            </p>
          </div>
        </div>
        <div class="pn">
          <div class="h">Immutable AI Audit Log (Whose AI · Which AI · What Changed) <small>${audit.length}</small></div>
          <div class="list" style="max-height:680px;overflow-y:auto">${auditHtml}</div>
        </div>
      </div>`;
  }

  async function loadLiveMcp() {
    try {
      const [agentsRes, queueRes, auditRes] = await Promise.all([
        fetch('/api/mcp/agents').then((r) => (r.ok ? r.json() : { agents: [] })),
        fetch('/api/tasks/review-queue').then((r) => (r.ok ? r.json() : { tasks: [] })),
        fetch('/api/mcp/audit?limit=100').then((r) => (r.ok ? r.json() : { entries: [] })),
      ]);
      UI.mcpAgents = agentsRes.agents || [];
      UI.reviewQueue = queueRes.tasks || [];
      UI.mcpAudit = auditRes.entries || [];
      if (UI.page === 'agents') render();
    } catch (_) {
      /* ignore transient fetch errors */
    }
  }

  /* ---------- Overlays: Command Palette, Task Drawer, Modals ---------- */
  function renderOverlay() {
    const root = document.getElementById('overlay-root');
    if (!UI.overlay) {
      root.innerHTML = '';
      return;
    }

    if (UI.overlay.kind === 'cmd') {
      const commands = [
        ...PAGES.map(([key, label]) => ({
          label: `Go to ${label}`,
          hint: 'Navigation',
          action: () => {
            UI.page = key;
            UI.overlay = null;
            render();
          },
        })),
        {
          label: UI.chatOpen ? 'Hide Scrummy Chat Sidebar' : 'Open Scrummy Chat Sidebar',
          hint: 'Chat',
          action: () => {
            UI.chatOpen = !UI.chatOpen;
            UI.overlay = null;
            render();
          },
        },
        {
          label: 'Return to Start Page',
          hint: 'Intake',
          action: async () => {
            UI.overlay = null;
            await apiPost('/api/chat/reset', {}, false);
          },
        },
        {
          label: 'Create a new task',
          hint: 'Project Home',
          action: () => {
            UI.overlay = { kind: 'newTask' };
            renderOverlay();
          },
        },
        {
          label: 'Run Decision 1 auto-assign',
          hint: 'Team Matching',
          action: async () => {
            UI.page = 'team';
            UI.overlay = null;
            await apiPost('/api/team/auto-assign');
          },
        },
        {
          label: 'Simulate HIGH meeting flag',
          hint: 'Meeting Room',
          action: async () => {
            UI.page = 'meet';
            UI.overlay = null;
            await apiPost('/api/meeting/flag');
          },
        },
      ];

      const q = UI.cmdQuery.trim().toLowerCase();
      const filtered = commands.filter(
        (c) => !q || c.label.toLowerCase().includes(q) || c.hint.toLowerCase().includes(q)
      );

      root.innerHTML = `
        <div class="backdrop" data-close="1">
          <div class="cmd-modal" role="dialog" aria-label="Command bar">
            <input id="cmd-input" class="cmd-input" type="text" placeholder="Type a command or page name..." value="${esc(
              UI.cmdQuery
            )}" />
            <div class="cmd-list">
              ${
                filtered
                  .map(
                    (c, idx) => `
                  <button class="cmd-item" data-cmd-idx="${idx}">
                    <span>${esc(c.label)}</span>
                    <span class="mu">${esc(c.hint)}</span>
                  </button>`
                  )
                  .join('') || '<div class="mu" style="padding:12px">No matching commands</div>'
              }
            </div>
          </div>
        </div>`;

      const input = document.getElementById('cmd-input');
      if (input) {
        input.focus();
        input.setSelectionRange(input.value.length, input.value.length);
        input.oninput = (e) => {
          UI.cmdQuery = e.target.value;
          renderOverlay();
        };
      }
      root.querySelectorAll('[data-cmd-idx]').forEach((btn) => {
        btn.onclick = () => filtered[Number(btn.dataset.cmdIdx)]?.action();
      });
      return;
    }

    if (UI.overlay.kind === 'newTask') {
      root.innerHTML = `
        <div class="backdrop" data-close="1">
          <form id="new-task-form" class="modal" role="dialog" aria-label="New task">
            <div class="h" style="margin:0">New task <button type="button" class="btn gh sm" data-close="1">Close</button></div>
            <div class="field">
              <label for="nt-title">Title</label>
              <input id="nt-title" name="title" required placeholder="e.g. Add Redis retry backoff" />
            </div>
            <div class="field">
              <label for="nt-col">Column</label>
              <select id="nt-col" name="column">
                ${COLUMNS.map((c) => `<option value="${c.key}">${c.label}</option>`).join('')}
              </select>
            </div>
            <div class="field">
              <label for="nt-assignee">Assignee</label>
              <select id="nt-assignee" name="assignee">
                <option value="">Unassigned</option>
                ${DATA.people.map((p) => `<option value="${p.initials}">${esc(p.name)} (${p.initials})</option>`).join('')}
              </select>
            </div>
            <div class="field">
              <label for="nt-pts">Story points (Fibonacci)</label>
              <select id="nt-pts" name="points">
                <option value="1">1 pt</option>
                <option value="2">2 pts</option>
                <option value="3" selected>3 pts</option>
                <option value="5">5 pts</option>
                <option value="8">8 pts</option>
              </select>
            </div>
            <div class="field">
              <label for="nt-dep">Depends on (optional)</label>
              <select id="nt-dep" name="dependsOn">
                <option value="">None</option>
                ${DATA.tasks.map((t) => `<option value="${esc(t.id)}">${esc(t.id)} · ${esc(t.title)}</option>`).join('')}
              </select>
            </div>
            <div class="field">
              <label for="nt-notes">Notes</label>
              <textarea id="nt-notes" name="notes" rows="2" placeholder="Optional context for shared project memory"></textarea>
            </div>
            <div class="chips" style="justify-content:flex-end">
              <button type="button" class="btn gh" data-close="1">Cancel</button>
              <button type="submit" class="btn">Create task</button>
            </div>
          </form>
        </div>`;
      document.getElementById('nt-title')?.focus();
      document.getElementById('new-task-form').onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const dep = fd.get('dependsOn');
        UI.overlay = null;
        await apiPost('/api/tasks', {
          title: fd.get('title'),
          column: fd.get('column'),
          assignee: fd.get('assignee'),
          points: Number(fd.get('points')) || 3,
          dependsOn: dep ? [dep] : [],
          notes: fd.get('notes'),
        });
        window.ScrumBridge?.refreshContext?.();
      };
      return;
    }

    if (UI.overlay.kind === 'override') {
      const todoTasks = DATA.tasks.filter((t) => t.column === 'todo');
      const taskOptions = todoTasks.length ? todoTasks : DATA.tasks.filter((t) => t.column !== 'done');
      root.innerHTML = `
        <div class="backdrop" data-close="1">
          <form id="override-form" class="modal" role="dialog" aria-label="Log override">
            <div class="h" style="margin:0">Reassign &amp; log human override <button type="button" class="btn gh sm" data-close="1">Close</button></div>
            <div class="field">
              <label for="ov-task">To do task to reassign</label>
              <select id="ov-task" name="taskId">
                ${taskOptions
                  .map(
                    (t) =>
                      `<option value="${esc(t.id)}">${esc(t.id)} · ${esc(t.title)} (now ${esc(
                        findPerson(t.assignee)?.name || t.assignee
                      )})</option>`
                  )
                  .join('')}
              </select>
            </div>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px">
              <div class="field">
                <label for="ov-new">New assignee</label>
                <select id="ov-new" name="newAssignee">
                  ${DATA.people.map((p) => `<option value="${p.initials}">${esc(p.name)} (${p.initials})</option>`).join('')}
                </select>
              </div>
              <div class="field">
                <label for="ov-who">Logged by</label>
                <select id="ov-who" name="initials">
                  ${DATA.people.map((p) => `<option value="${p.initials}">${esc(p.name)} (${p.initials})</option>`).join('')}
                </select>
              </div>
            </div>
            <div class="field">
              <label for="ov-reason">Reason</label>
              <textarea id="ov-reason" name="reason" rows="2" required placeholder="Why this beats the Decision 1 score"></textarea>
            </div>
            <div class="chips" style="justify-content:flex-end">
              <button type="button" class="btn gh" data-close="1">Cancel</button>
              <button type="submit" class="btn">Reassign &amp; log</button>
            </div>
          </form>
        </div>`;
      document.getElementById('ov-reason')?.focus();
      document.getElementById('override-form').onsubmit = async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        UI.overlay = null;
        await apiPost('/api/team/override', {
          initials: fd.get('initials'),
          taskId: fd.get('taskId'),
          newAssignee: fd.get('newAssignee'),
          reason: fd.get('reason'),
        });
      };
      return;
    }

    if (UI.overlay.kind === 'task') {
      const task = DATA.tasks.find((t) => t.id === UI.overlay.taskId);
      if (!task) {
        UI.overlay = null;
        root.innerHTML = '';
        return;
      }
      const colInfo = COLUMNS.find((c) => c.key === task.column) || COLUMNS[0];
      const linkedMem = DATA.memory.filter((m) => m.text.includes(task.id));
      const depsHtml = renderDepChips(task);
      const pct = task.progress ?? 0;

      root.innerHTML = `
        <div class="backdrop drawer-wrap" data-close="1">
          <aside class="drawer" role="dialog" aria-label="Task details">
            <div class="drawer-head">
              <div class="drawer-id">
                <span class="mo" style="font-weight:600;color:var(--ink)">${esc(task.id)}</span>
                <span class="pts-tag">${task.points ?? 3} pts</span>
                ${task.blocked ? '<span class="tag">HIGH Blocker</span>' : ''}
              </div>
              <button class="drawer-close" data-close="1" aria-label="Close">×</button>
            </div>

            <div class="drawer-body">
              <h3 class="drawer-title">${esc(task.title)}</h3>

              <div class="prop-grid">
                <span class="prop-k">Status</span>
                <span class="prop-v">
                  <span class="chip" style="padding:2px 9px;font-size:12px"><b>${esc(colInfo.label)}</b></span>
                  <span class="mu" style="font-size:12px;font-weight:400">Drag card on board to move</span>
                </span>

                <span class="prop-k">Assignee</span>
                <span class="prop-v">${personPill(task.assignee)}</span>

                <span class="prop-k">Story points</span>
                <span class="prop-v"><span class="mo">${task.points ?? 3} pts</span></span>

                <span class="prop-k">Last touched</span>
                <span class="prop-v">${actorBadge(task.actor)}</span>
              </div>

              <div class="mcp-prog-box">
                <div class="mcp-prog-top">
                  <span style="display:inline-flex;align-items:center;gap:6px;font-weight:500">
                    <span class="dot" style="--c:var(--mc)"></span>
                    Task completion
                  </span>
                  <span class="mcp-prog-pct">${pct}%</span>
                </div>
                <div class="pct-bar" style="height:7px">
                  <i style="width:${pct}%;--c:${progressColor(task)}"></i>
                </div>
                <span class="mu" style="font-size:12px">Updated via Daily Standup, Scrummy Chat &amp; <span class="mo">/mcp</span></span>
              </div>

              <div>
                <div class="drawer-sec-label">Description</div>
                <div class="desc-box">${esc(task.notes)}</div>
              </div>

              ${
                depsHtml
                  ? `<div>
                      <div class="drawer-sec-label">Dependencies</div>
                      ${depsHtml}
                    </div>`
                  : ''
              }

              <div>
                <div class="drawer-sec-label">Linked memory entries (${linkedMem.length})</div>
                ${
                  linkedMem
                    .map(
                      (m) => `
                    <div style="padding:8px 0;border-top:1px solid var(--ln);font-size:13px">
                      <div class="chips" style="margin-bottom:4px">
                        <span class="mo mu">#${m.seq}</span>
                        <span class="mo mu">${esc(m.time)}</span>
                        ${actorBadge(m.actor)}
                      </div>
                      <div>${esc(m.text)}</div>
                    </div>`
                    )
                    .join('') || '<p class="mu" style="margin:0;font-size:13px">No memory entries reference this task yet.</p>'
                }
              </div>
            </div>

            <div class="drawer-foot">
              <button class="btn gh sm" id="td-block">${task.blocked ? 'Clear blocker' : 'Flag HIGH blocker'}</button>
              <button class="btn sm" id="td-split-chat">Split in Scrummy Chat</button>
            </div>
          </aside>
        </div>`;

      document.getElementById('td-block').onclick = () =>
        apiPatch(`/api/tasks/${task.id}`, { blocked: !task.blocked });
      document.getElementById('td-split-chat').onclick = () => {
        UI.overlay = null;
        UI.chatOpen = true;
        sendChatMessage('sidebar', `Split ${task.id} into concrete subtasks with dependencies`);
      };
    }
  }

  /* ---------- Live Waveform Loop for Meeting Room ---------- */
  function syncWaveLoop() {
    if (waveTimer) {
      clearInterval(waveTimer);
      waveTimer = null;
    }
    if (DATA?.hasStarted && UI.page === 'meet' && DATA?.meeting?.micOn) {
      const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
      if (reduced) return;
      waveTimer = setInterval(() => {
        const wave = document.getElementById('live-wave');
        if (!wave) return;
        const maxH = DATA.meeting.interjecting ? 42 : 28;
        wave.querySelectorAll('i').forEach((bar) => {
          bar.style.height = `${Math.round(6 + Math.random() * maxH)}px`;
        });
      }, 260);
    }
  }

  /* ---------- Render ---------- */
  const VIEWS = {
    home: renderHome,
    team: renderTeam,
    meet: () => (window.ScrumBridge ? window.ScrumBridge.renderMeeting() : renderMeeting()),
    mem: () => (window.ScrumBridge ? window.ScrumBridge.renderMemory() : renderMemory()),
    agents: renderAgents,
  };

  window.__scrummyRerender = (targetPage) => {
    if (!targetPage || UI.page === targetPage) render();
  };

  window.__scrummyReloadState = async () => {
    await loadState();
    render();
  };

  function bindChatInputs() {
    const startTa = document.getElementById('start-prompt');
    if (startTa) {
      startTa.oninput = (e) => { UI.startDraft = e.target.value; };
      startTa.onkeydown = (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
          e.preventDefault();
          sendChatMessage('start', startTa.value);
        }
      };
    }

    const startFileIn = document.getElementById('start-file-in');
    if (startFileIn) {
      startFileIn.onchange = (e) => uploadFiles(e.target.files);
    }

    const startDrop = document.getElementById('start-dropzone');
    if (startDrop) {
      startDrop.ondragover = (e) => { e.preventDefault(); startDrop.classList.add('drag-over'); };
      startDrop.ondragleave = () => startDrop.classList.remove('drag-over');
      startDrop.ondrop = (e) => {
        e.preventDefault();
        startDrop.classList.remove('drag-over');
        if (e.dataTransfer?.files?.length) uploadFiles(e.dataTransfer.files);
      };
    }

    const sideTa = document.getElementById('sidebar-chat-input');
    if (sideTa) {
      sideTa.oninput = (e) => { UI.chatDraft = e.target.value; };
      sideTa.onkeydown = (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
          e.preventDefault();
          sendChatMessage('sidebar', sideTa.value);
        }
      };
    }

    const sideFileIn = document.getElementById('sidebar-file-in');
    if (sideFileIn) {
      sideFileIn.onchange = (e) => uploadFiles(e.target.files);
    }
  }

  function render() {
    if (!DATA) return;
    const app = document.getElementById('app');

    if (!DATA.hasStarted) {
      app.className = 'app is-start';
      app.innerHTML = renderStartPage();
      renderOverlay();
      bindChatInputs();
      syncWaveLoop();
      return;
    }

    const prevScroll = app.querySelector('.main')?.scrollTop || 0;
    const prevBoardScroll = app.querySelector('#kanban-board')?.scrollTop || 0;
    const prevChatScroll = app.querySelector('#chat-msgs')?.scrollTop || 0;

    app.className = UI.chatOpen ? 'app with-chat' : 'app';
    app.innerHTML =
      renderSidebar() +
      renderTopbar() +
      `<main class="main${UI.page === 'home' ? ' home-locked' : ''}">${VIEWS[UI.page]()}</main>` +
      (UI.chatOpen ? renderChatSidebar() : '');

    hoveredTaskId = null;
    if (UI.lastPage === UI.page) {
      const m = app.querySelector('.main');
      if (m) m.scrollTop = prevScroll;
      const b = app.querySelector('#kanban-board');
      if (b) b.scrollTop = prevBoardScroll;
    }
    const cm = app.querySelector('#chat-msgs');
    if (cm && prevChatScroll) cm.scrollTop = prevChatScroll;

    UI.lastPage = UI.page;
    renderOverlay();
    bindChatInputs();
    syncWaveLoop();
    if (window.ScrumBridge) {
      if (UI.page === 'meet') window.ScrumBridge.mountMeeting();
      if (UI.page === 'mem') window.ScrumBridge.mountMemory();
    }
  }

  /* ---------- Board Dependency Hover Highlighting & Banner ---------- */
  function depBannerIdleHtml() {
    return `
      <span class="dep-banner-idle">
        <span class="dep-banner-hint">Hover over a task card to trace dependencies:</span>
        <span class="dep-legend"><i class="dep-swatch focus"></i>Hovered</span>
        <span class="dep-legend"><i class="dep-swatch up"></i>Needs first (depends on)</span>
        <span class="dep-legend"><i class="dep-swatch down"></i>Waiting on this (blocks)</span>
      </span>`;
  }

  function formatTaskRef(taskId, variant) {
    const t = DATA?.tasks?.find((item) => item.id === taskId);
    const status = t ? COL_STATUS[t.column] || t.column : null;
    const statusHtml = status ? ` <span class="dep-st">(${esc(status)})</span>` : '';
    return `<span class="dep-ref ${variant}"><b>${esc(taskId)}</b>${statusHtml}</span>`;
  }

  function joinRefs(items) {
    if (items.length <= 1) return items[0] || '';
    if (items.length === 2) return `${items[0]} and ${items[1]}`;
    return `${items.slice(0, -1).join(', ')}, and ${items[items.length - 1]}`;
  }

  function depBannerTaskHtml(task) {
    const selfRef = formatTaskRef(task.id, 'focus');
    const upIds = task.dependsOn || [];
    const downIds = task.blocks || [];
    const upRefs = upIds.map((id) => formatTaskRef(id, 'up'));
    const downRefs = downIds.map((id) => formatTaskRef(id, 'down'));
    const isDone = task.column === 'done';

    let sentence;
    if (upRefs.length && downRefs.length) {
      sentence = isDone
        ? `${selfRef} depended on ${joinRefs(upRefs)} and has unblocked ${joinRefs(downRefs)}.`
        : `${selfRef} depends on ${joinRefs(upRefs)} and blocks ${joinRefs(downRefs)}.`;
    } else if (upRefs.length) {
      sentence = isDone
        ? `${selfRef} depended on ${joinRefs(upRefs)} and has no downstream tasks waiting on it.`
        : `${selfRef} depends on ${joinRefs(upRefs)} and does not block any other tasks.`;
    } else if (downRefs.length) {
      sentence = isDone
        ? `${selfRef} has no upstream dependencies and has unblocked ${joinRefs(downRefs)}.`
        : `${selfRef} has no upstream dependencies and blocks ${joinRefs(downRefs)}.`;
    } else {
      sentence = `${selfRef} has no upstream dependencies and does not block any other tasks.`;
    }

    return `<span class="dep-banner-text">${sentence}</span>`;
  }

  let hoveredTaskId = null;

  function clearDepHighlight() {
    if (!hoveredTaskId) return;
    hoveredTaskId = null;
    document.querySelectorAll('#kanban-board .card').forEach((el) => {
      el.classList.remove('dep-focus', 'dep-up', 'dep-down', 'dep-fade');
    });
    const banner = document.getElementById('dep-banner');
    if (banner) {
      banner.classList.remove('is-active');
      banner.innerHTML = depBannerIdleHtml();
    }
  }

  function highlightDeps(taskId) {
    if (hoveredTaskId === taskId) return;
    const task = DATA?.tasks?.find((t) => t.id === taskId);
    if (!task) return;
    hoveredTaskId = taskId;

    const banner = document.getElementById('dep-banner');
    if (banner) {
      banner.classList.add('is-active');
      banner.innerHTML = depBannerTaskHtml(task);
    }

    const up = new Set(task.dependsOn || []);
    const down = new Set(task.blocks || []);
    const hasLinks = up.size > 0 || down.size > 0;

    document.querySelectorAll('#kanban-board .card').forEach((el) => {
      const id = el.dataset.task;
      el.classList.remove('dep-focus', 'dep-up', 'dep-down', 'dep-fade');
      if (id === taskId) el.classList.add('dep-focus');
      else if (up.has(id)) el.classList.add('dep-up');
      else if (down.has(id)) el.classList.add('dep-down');
      else if (hasLinks) el.classList.add('dep-fade');
    });
  }

  document.addEventListener('mouseover', (e) => {
    const card = e.target.closest('#kanban-board .card');
    if (card && card.dataset.task) {
      highlightDeps(card.dataset.task);
    }
  });

  document.addEventListener('mouseout', (e) => {
    const card = e.target.closest('#kanban-board .card');
    if (card && !card.contains(e.relatedTarget)) {
      clearDepHighlight();
    }
  });

  /* ---------- Drag & Drop Between Board Columns ---------- */
  let draggedTaskId = null;

  document.addEventListener('dragstart', (e) => {
    const card = e.target.closest('#kanban-board .card');
    if (!card || e.target.closest('[data-stop-card]')) return;
    draggedTaskId = card.dataset.task;
    card.classList.add('dragging');
    clearDepHighlight();
    if (e.dataTransfer) {
      e.dataTransfer.effectAllowed = 'move';
      e.dataTransfer.setData('text/plain', draggedTaskId);
    }
  });

  document.addEventListener('dragend', (e) => {
    const card = e.target.closest('#kanban-board .card');
    if (card) card.classList.remove('dragging');
    document.querySelectorAll('.board-col.drag-over').forEach((c) => c.classList.remove('drag-over'));
    draggedTaskId = null;
  });

  document.addEventListener('dragover', (e) => {
    const col = e.target.closest('.board-col[data-drop-col]');
    if (!col || !draggedTaskId) return;
    e.preventDefault();
    if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
    col.classList.add('drag-over');
  });

  document.addEventListener('dragleave', (e) => {
    const col = e.target.closest('.board-col[data-drop-col]');
    if (col && !col.contains(e.relatedTarget)) {
      col.classList.remove('drag-over');
    }
  });

  document.addEventListener('drop', async (e) => {
    const col = e.target.closest('.board-col[data-drop-col]');
    if (!col) return;
    e.preventDefault();
    col.classList.remove('drag-over');
    const taskId = draggedTaskId || e.dataTransfer?.getData('text/plain');
    const targetCol = col.dataset.dropCol;
    draggedTaskId = null;
    if (!taskId || !targetCol) return;
    const task = DATA?.tasks?.find((t) => t.id === taskId);
    if (task && task.column !== targetCol) {
      await apiPatch(`/api/tasks/${taskId}`, { column: targetCol });
    }
  });

  /* ---------- Inline Card Assignee Dropdown & Resume Upload ---------- */
  document.addEventListener('change', async (e) => {
    const upload = e.target.closest('[data-upload-member]');
    if (upload && upload.files && upload.files[0]) {
      const initials = upload.dataset.uploadMember;
      await apiUpload(`/api/team/members/${initials}/upload`, upload.files[0]);
      return;
    }

    const sel = e.target.closest('[data-card-assignee]');
    if (!sel) return;
    e.stopPropagation();
    const taskId = sel.dataset.cardAssignee;
    await apiPatch(`/api/tasks/${taskId}`, { assignee: sel.value });
  });

  /* ---------- Global Events ---------- */
  document.addEventListener('click', async (e) => {
    if (e.target.closest('[data-stop-card]')) {
      return;
    }

    if (e.target.dataset.close) {
      UI.overlay = null;
      UI.cmdQuery = '';
      renderOverlay();
      return;
    }

    const starterBtn = e.target.closest('[data-starter]');
    if (starterBtn) {
      const idx = Number(starterBtn.dataset.starter);
      const sp = STARTER_PROMPTS[idx];
      if (sp) {
        UI.startDraft = sp.text;
        render();
        document.getElementById('start-prompt')?.focus();
      }
      return;
    }

    const quickBtn = e.target.closest('[data-chat-quick]');
    if (quickBtn) {
      sendChatMessage('sidebar', quickBtn.dataset.chatQuick);
      return;
    }

    const depBtn = e.target.closest('[data-dep-jump]');
    if (depBtn && DATA.tasks.some((t) => t.id === depBtn.dataset.depJump)) {
      e.stopPropagation();
      UI.overlay = { kind: 'task', taskId: depBtn.dataset.depJump };
      renderOverlay();
      return;
    }

    const taskEl = e.target.closest('[data-task]');
    if (taskEl && DATA.tasks.some((t) => t.id === taskEl.dataset.task)) {
      UI.overlay = { kind: 'task', taskId: taskEl.dataset.task };
      renderOverlay();
      return;
    }

    const clearUploadBtn = e.target.closest('[data-clear-upload]');
    if (clearUploadBtn) {
      const initials = clearUploadBtn.dataset.clearUpload;
      const res = await fetch(`/api/team/members/${initials}/upload`, { method: 'DELETE' });
      if (res.ok) {
        const json = await res.json();
        if (json.state) {
          DATA = json.state;
          render();
        }
      }
      return;
    }

    const saveProfileBtn = e.target.closest('[data-save-profile]');
    if (saveProfileBtn) {
      const initials = saveProfileBtn.dataset.saveProfile;
      const ta = document.getElementById(`bio-${initials}`);
      if (ta) {
        await apiPut(`/api/team/members/${initials}/profile`, { bio: ta.value.trim() });
      }
      return;
    }

    const fitCell = e.target.closest('[data-fit-i]');
    if (fitCell) {
      UI.selectedFitCell = { i: Number(fitCell.dataset.fitI), j: Number(fitCell.dataset.fitJ) };
      render();
      return;
    }

    const btn = e.target.closest('[data-p],[data-act],[data-ftype],[data-factor],[data-open]');
    if (!btn) return;

    if (btn.dataset.p) {
      UI.page = btn.dataset.p;
      render();
      if (UI.page === 'agents') loadLiveMcp();
      return;
    }
    if (btn.dataset.open) {
      UI.overlay = { kind: btn.dataset.open };
      UI.cmdQuery = '';
      renderOverlay();
      return;
    }
    if (btn.dataset.ftype) {
      UI.memTypeFilter = btn.dataset.ftype;
      render();
      return;
    }
    if (btn.dataset.factor) {
      UI.memActorFilter = btn.dataset.factor;
      render();
      return;
    }

    const act = btn.dataset.act;
    if (act === 'enterWorkspace') {
      await apiPost('/api/chat/enter', {}, false);
      window.ScrumBridge?.refreshContext?.();
    } else if (act === 'goStart') {
      await apiPost('/api/chat/reset', {}, false);
    } else if (act === 'toggleChat') {
      UI.chatOpen = !UI.chatOpen;
      render();
      if (UI.chatOpen) scrollChatToBottom();
    } else if (act === 'pickStartDocs') {
      document.getElementById('start-file-in')?.click();
    } else if (act === 'pickSidebarDocs') {
      document.getElementById('sidebar-file-in')?.click();
    } else if (act === 'submitStart') {
      const ta = document.getElementById('start-prompt');
      sendChatMessage('start', ta ? ta.value : UI.startDraft);
    } else if (act === 'sendSidebarChat') {
      const ta = document.getElementById('sidebar-chat-input');
      sendChatMessage('sidebar', ta ? ta.value : UI.chatDraft);
    } else if (act === 'toggleBlockers') {
      UI.blockersOnly = !UI.blockersOnly;
      render();
    } else if (act === 'assign') {
      await apiPost('/api/team/auto-assign');
    } else if (act === 'saveAllProfiles') {
      let latestState = null;
      for (const p of DATA.people) {
        const ta = document.getElementById(`bio-${p.initials}`);
        const res = await fetch(`/api/team/members/${p.initials}/profile`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ bio: ta ? ta.value.trim() : p.bio || '' }),
        });
        if (res.ok) {
          const json = await res.json();
          if (json.state) latestState = json.state;
        }
      }
      if (latestState) {
        DATA = latestState;
        triggerSeqFlash();
        render();
      }
    } else if (act === 'analyze') {
      await apiPost('/api/team/analyze');
    } else if (act === 'mic') {
      DATA.meeting.micOn = !DATA.meeting.micOn;
      if (!DATA.meeting.micOn) DATA.meeting.interjecting = false;
      render();
    } else if (act === 'flag') {
      await apiPost('/api/meeting/flag');
    } else if (act === 'copyMcp') {
      const pre = document.getElementById('mcp-json');
      if (pre && navigator.clipboard) {
        await navigator.clipboard.writeText(pre.textContent);
        btn.textContent = 'Copied';
        setTimeout(() => {
          btn.textContent = 'Copy';
        }, 1400);
      }
    } else if (act === 'refreshMcp') {
      await loadLiveMcp();
    } else if (act === 'approveMcpTask') {
      const tid = btn.dataset.tid;
      const reviewer = prompt('Your name (human reviewer):', 'Hongyi');
      if (tid && reviewer) {
        await fetch(`/api/tasks/${encodeURIComponent(tid)}/approve`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ approved_by: reviewer, note: 'Approved via Scrummy UI' }),
        });
        await loadLiveMcp();
      }
    } else if (act === 'rejectMcpTask') {
      const tid = btn.dataset.tid;
      const feedback = prompt('What needs to be fixed before approval?');
      if (tid && feedback) {
        await fetch(`/api/tasks/${encodeURIComponent(tid)}/request-changes`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ reviewed_by: 'human', feedback }),
        });
        await loadLiveMcp();
      }
    }
  });

  document.addEventListener('keydown', (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k' && DATA?.hasStarted) {
      e.preventDefault();
      UI.overlay = UI.overlay?.kind === 'cmd' ? null : { kind: 'cmd' };
      UI.cmdQuery = '';
      renderOverlay();
    } else if (e.key === 'Escape' && UI.overlay) {
      UI.overlay = null;
      UI.cmdQuery = '';
      renderOverlay();
    }
  });

  /* ---------- Boot ---------- */
  async function init() {
    await Promise.all([loadState(), fetchHealth()]);
    render();
  }

  init();
})();
