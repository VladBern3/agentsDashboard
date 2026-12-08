// Agent dashboard: vanilla JS, no build. All data is written with textContent and
// setAttribute only; nothing is ever parsed as HTML.
'use strict';

const AGENTS = ['team-lead', 'frontend-dev', 'backend-dev', 'qa-engineer'];
const STATES = {
  working: { icon: '▶', label: 'working' },
  waiting: { icon: '||', label: 'waiting for your approval' },
  idle: { icon: '-', label: 'idle' },
  no_signal: { icon: '?', label: 'no signal' },
  offline: { icon: '×', label: 'offline' },
  blocked: { icon: '!', label: 'blocked' },
  review: { icon: '◆', label: 'review' },
};
const COLUMNS = [
  ['todo', 'To do'], ['in_progress', 'In progress'], ['blocked', 'Blocked'], ['review', 'Review'],
  ['testing', 'Testing'], ['merging', 'Merging'], ['done', 'Done'],
];
const CLOSED = [['failed', 'Failed'], ['cancelled', 'Cancelled']];
// event type -> task-status colour hook
const KIND_STATUS = {
  task_created: 'todo', task_started: 'in_progress', resumed: 'in_progress', blocked: 'blocked',
  review_requested: 'review', review_completed: 'review', testing_started: 'testing',
  testing_completed: 'testing', merge_started: 'merging', merged: 'done', done: 'done',
  failed: 'failed', cancelled: 'cancelled',
};
const KIND_ICON = {
  task_created: '+', task_started: '▶', resumed: '↺', blocked: '!', review_requested: '◆',
  review_completed: '✓', testing_started: '◇', testing_completed: '✓', merge_started: '⇢',
  merged: '✓', done: '✓', failed: '×', cancelled: '∅', progress: '•', finished: '■',
};
const CONN = {
  connecting: ['...', 'connecting'], live: ['●', 'live'], reconnecting: ['↻', 'reconnecting'],
  polling: ['⇅', 'polling'], mock: ['▣', 'mock'],
};
const FEED_LIMIT = 300;
const POLL_MS = 5000;

const $ = (id) => document.getElementById(id);
const arr = (x) => (Array.isArray(x) ? x : []);

function el(tag, cls, text, attrs) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = String(text);
  if (attrs) for (const k of Object.keys(attrs)) e.setAttribute(k, attrs[k]);
  return e;
}
const SVGNS = 'http://www.w3.org/2000/svg';
function svg(tag, attrs, cls) {
  const e = document.createElementNS(SVGNS, tag);
  if (cls) e.setAttribute('class', cls);
  if (attrs) for (const k of Object.keys(attrs)) e.setAttribute(k, String(attrs[k]));
  return e;
}

// ---- time ---------------------------------------------------------------
let offset = 0; // server_now - client now, ms
const nowMs = () => Date.now() + offset;
const parse = (iso) => {
  if (typeof iso !== 'string') return null;
  const n = Date.parse(iso);
  return Number.isNaN(n) ? null : n;
};
const pad = (n) => String(n).padStart(2, '0');
function fmtTime(ms) {
  const d = new Date(ms);
  return pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
}
function fmtDateTime(iso) {
  const ms = parse(iso);
  if (ms === null) return '-';
  const d = new Date(ms);
  const today = new Date(nowMs());
  const same = d.toDateString() === today.toDateString();
  return same ? fmtTime(ms) : d.toLocaleDateString() + ' ' + fmtTime(ms);
}
function fmtDur(ms) {
  let s = Math.max(0, Math.floor(ms / 1000));
  if (s < 60) return s + 's';
  const m = Math.floor(s / 60);
  if (m < 60) return m + 'm ' + pad(s % 60) + 's';
  const h = Math.floor(m / 60);
  if (h < 24) return h + 'h ' + pad(m % 60) + 'm';
  return Math.floor(h / 24) + 'd ' + (h % 24) + 'h';
}
function timeEl(iso, cls) {
  const t = el('time', cls, fmtDateTime(iso));
  t.setAttribute('datetime', typeof iso === 'string' ? iso : '');
  t.title = typeof iso === 'string' ? iso : '';
  return t;
}

// ---- shared pieces --------------------------------------------------------
function badge(state) {
  const def = STATES[state] || { icon: '?', label: String(state) };
  const b = el('span', 'badge');
  b.setAttribute('data-state', state);
  b.appendChild(el('span', 'badge-icon', def.icon, { 'aria-hidden': 'true' }));
  b.appendChild(el('span', 'badge-text', def.label));
  return b;
}
function agentTag(name) {
  const s = el('span', 'agent-tag', name);
  s.setAttribute('data-agent', name);
  return s;
}
function kindEl(kind, source) {
  const k = el('span', 'kind');
  if (source === 'activity') k.setAttribute('data-state', kind);
  else if (KIND_STATUS[kind]) k.setAttribute('data-status', KIND_STATUS[kind]);
  const icon = source === 'activity' && STATES[kind] ? STATES[kind].icon : KIND_ICON[kind] || '•';
  k.appendChild(el('span', 'kind-icon', icon, { 'aria-hidden': 'true' }));
  k.appendChild(el('span', null, kind));
  return k;
}

// ---- state ----------------------------------------------------------------
let current = null;
let mode = 'connecting';
let timelineScale = 'all';
const filters = { agent: '', task: '', kind: '' };
const cards = new Map();
const prevState = new Map();
let panelTaskId = null;
let panelOpenerId = null;
let panelSig = '';

function apply(s) {
  if (!s || typeof s !== 'object' || !Array.isArray(s.agents)) return;
  const sn = parse(s.server_now);
  if (sn !== null) offset = sn - Date.now();
  current = s;
  renderAll();
}

function renderAll() {
  const s = current;
  if (!s) return;
  const focused = document.activeElement;
  const focusTask = focused && focused.classList && focused.classList.contains('tcard') ? focused.dataset.taskId : null;

  renderHeader(s);
  renderWarnings(s);
  $('empty').hidden = !s.empty;
  renderAgents(s);
  renderBoard(s);
  renderTimeline();
  renderFeed(s);
  renderPanel(false);

  if (focusTask && (!document.activeElement || document.activeElement === document.body)) {
    const again = findTaskCard(focusTask);
    if (again) again.focus();
  }
  tick();
}

function renderHeader(s) {
  $('project').textContent = s.project || '';
  $('project').hidden = !s.project;
  document.title = s.project ? 'Agent team - ' + s.project : 'Agent team';
  const meta = s.meta || {};
  $('milestone').textContent = meta.milestone || '-';
  $('branch').textContent = meta.integration_branch || '-';
  $('updated').textContent = fmtTime(Date.now());
  $('updated').title = new Date().toISOString();
}

function renderWarnings(s) {
  const w = arr(s.warnings);
  $('warnings').hidden = w.length === 0;
  const list = $('warnings-list');
  list.replaceChildren();
  for (const x of w) list.appendChild(el('li', null, (x.source ? x.source + ': ' : '') + (x.message || '')));
}

function setConn(m) {
  mode = m;
  const [icon, text] = CONN[m] || CONN.connecting;
  $('conn').className = 'conn conn-' + m;
  $('conn').querySelector('.conn-icon').textContent = icon;
  $('conn-text').textContent = text;
}

// ---- agent cards -----------------------------------------------------------
function field(label) {
  const f = el('div', 'field');
  f.appendChild(el('span', 'field-label', label));
  const v = el('span', 'field-value');
  f.appendChild(v);
  return { root: f, value: v };
}

function buildCard(name) {
  const root = el('article', 'card');
  root.setAttribute('data-agent', name);
  root.setAttribute('aria-label', name);
  const head = el('div', 'card-head');
  head.appendChild(agentTag(name));
  const badgeSlot = el('span');
  head.appendChild(badgeSlot);
  const stateLine = el('div', 'state-line');
  const dur = el('span', 'dur');
  stateLine.appendChild(dur);
  const reason = el('div', 'reason field-value');
  const task = field('Task');
  const now = field('Doing now');
  const counts = el('div', 'counts');
  const feedWrap = field('Last events');
  const list = el('ul', 'mini-feed');
  feedWrap.root.replaceChild(list, feedWrap.value);
  for (const n of [head, stateLine, reason, task.root, now.root, counts, feedWrap.root]) root.appendChild(n);
  root.addEventListener('animationend', () => root.classList.remove('changed'));
  return { root, badgeSlot, dur, reason, task, now, counts, list, since: null };
}

function renderAgents(s) {
  const host = $('agents');
  const byName = new Map(arr(s.agents).map((a) => [a.name, a]));
  const names = arr(s.agents).map((a) => a.name);
  for (const n of AGENTS) if (!names.includes(n) && byName.has(n)) names.push(n);
  for (const a of arr(s.agents)) {
    if (!cards.has(a.name)) {
      const c = buildCard(a.name);
      cards.set(a.name, c);
      host.appendChild(c.root);
    }
    updateCard(cards.get(a.name), a);
  }
  // keep API order
  let i = 0;
  for (const n of names) {
    const c = cards.get(n);
    if (c && host.children[i] !== c.root) host.insertBefore(c.root, host.children[i] || null);
    i += 1;
  }
}

function updateCard(c, a) {
  const prev = prevState.get(a.name);
  c.root.setAttribute('data-state', a.state);
  c.badgeSlot.replaceChildren(badge(a.state));
  c.since = parse(a.since);
  c.dur.title = typeof a.since === 'string' ? 'since ' + a.since : '';
  c.dur.hidden = c.since === null;

  c.reason.hidden = !a.reason;
  c.reason.textContent = a.reason ? (a.state === 'review' ? 'Task status: ' : '') + a.reason : '';

  c.task.root.hidden = !a.task;
  if (a.task) {
    c.task.value.textContent = a.task.id + ' ' + (a.task.title || '') + (a.task.status ? ' (' + a.task.status + ')' : '');
  }
  const tool = a.tool;
  c.now.root.hidden = !tool;
  if (tool) {
    c.now.value.textContent = tool.detail || tool.name || '';
    c.now.value.className = 'field-value now';
    c.now.value.title = tool.name ? 'tool: ' + tool.name : '';
  }

  c.counts.replaceChildren();
  if (a.tool_calls !== null && a.tool_calls !== undefined) c.counts.appendChild(el('span', null, a.tool_calls + ' tool calls'));
  if (typeof a.instances === 'number') {
    let t = a.instances + (a.instances === 1 ? ' instance' : ' instances');
    if (a.instances > 1 && typeof a.working_instances === 'number') t += ', ' + a.working_instances + ' working';
    c.counts.appendChild(el('span', null, t));
  }
  c.counts.hidden = c.counts.childNodes.length === 0;

  c.list.replaceChildren();
  const ev = arr(a.recent_events).slice(0, 5);
  for (const it of ev) {
    const li = el('li');
    li.appendChild(timeEl(it.ts));
    const text = (it.kind ? it.kind + ': ' : '') + (it.text || '') + (it.task_id ? ' [' + it.task_id + ']' : '');
    li.appendChild(el('span', null, text));
    c.list.appendChild(li);
  }
  if (!ev.length) c.list.appendChild(el('li', 'muted', 'no events'));

  if (prev !== undefined && prev !== a.state) {
    c.root.classList.remove('changed');
    void c.root.offsetWidth;
    c.root.classList.add('changed');
    setTimeout(() => c.root.classList.remove('changed'), 1500);
  }
  prevState.set(a.name, a.state);
}

function tick() {
  const n = nowMs();
  for (const c of cards.values()) {
    if (c.since !== null) c.dur.textContent = 'for ' + fmtDur(n - c.since);
  }
}

// ---- board ---------------------------------------------------------------------
function findTaskCard(id) {
  for (const b of document.querySelectorAll('.tcard')) if (b.dataset.taskId === id) return b;
  return null;
}

function taskCard(t) {
  const b = el('button', 'tcard');
  b.type = 'button';
  b.setAttribute('data-status', t.status);
  b.dataset.taskId = t.id;
  b.appendChild(el('span', 'tcard-id', t.id));
  b.appendChild(el('span', 'tcard-title', t.title));
  const meta = el('span', 'tcard-meta');
  if (t.owner) meta.appendChild(agentTag(t.owner));
  if (t.priority) meta.appendChild(el('span', 'prio prio-' + t.priority, t.priority));
  if (t.attempts) meta.appendChild(el('span', null, 'attempts ' + t.attempts));
  if (t.commit_sha) meta.appendChild(el('span', 'mono', t.commit_sha.slice(0, 7), { title: t.commit_sha }));
  b.appendChild(meta);
  if (t.blocker) b.appendChild(el('span', 'tcard-blocker', 'Blocker: ' + t.blocker));
  b.addEventListener('click', () => openPanel(t.id, t.id));
  return b;
}

function renderBoard(s) {
  const tasks = arr(s.tasks);
  const board = $('board');
  board.replaceChildren();
  for (const [status, label] of COLUMNS) {
    const items = tasks.filter((t) => t.status === status);
    const col = el('div', 'col');
    col.setAttribute('data-status', status);
    const head = el('div', 'col-head');
    head.appendChild(el('span', null, label));
    head.appendChild(el('span', 'count', items.length));
    col.appendChild(head);
    const list = el('div', 'col-list');
    for (const t of items) list.appendChild(taskCard(t));
    if (!items.length) list.appendChild(el('div', 'col-empty', 'none'));
    col.appendChild(list);
    board.appendChild(col);
  }
  const known = new Set(COLUMNS.concat(CLOSED).map((c) => c[0]));
  const other = tasks.filter((t) => !known.has(t.status));
  const closed = tasks.filter((t) => t.status === 'failed' || t.status === 'cancelled').concat(other);
  $('closed-count').textContent = closed.length;
  $('closed').hidden = closed.length === 0;
  const cl = $('closed-list');
  cl.replaceChildren();
  for (const t of closed) {
    const wrap = el('div');
    wrap.appendChild(el('div', 'col-head', t.status));
    wrap.firstChild.setAttribute('data-status', t.status);
    wrap.appendChild(taskCard(t));
    cl.appendChild(wrap);
  }
}

// ---- side panel ------------------------------------------------------------------
function openPanel(taskId, openerId) {
  const wasOpen = !$('panel').hidden;
  panelTaskId = taskId;
  if (!wasOpen) panelOpenerId = openerId;
  $('panel').hidden = false;
  $('scrim').hidden = false;
  renderPanel(true);
  $('panel').focus();
}

function closePanel() {
  if ($('panel').hidden) return;
  $('panel').hidden = true;
  $('scrim').hidden = true;
  const target = panelOpenerId && findTaskCard(panelOpenerId);
  panelTaskId = null;
  panelSig = '';
  if (target) target.focus();
}

function dlRow(dl, label, value, title) {
  if (value === null || value === undefined || value === '') return;
  dl.appendChild(el('dt', null, label));
  const dd = el('dd', null, value);
  if (title) dd.title = title;
  dl.appendChild(dd);
}
function listSection(body, title, items, ordered) {
  const list = arr(items);
  if (!list.length) return null;
  const sec = el('section');
  sec.appendChild(el('h3', null, title));
  const ul = el(ordered ? 'ol' : 'ul');
  for (const x of list) ul.appendChild(el('li', null, x));
  sec.appendChild(ul);
  body.appendChild(sec);
  return ul;
}

function renderPanel(force) {
  if ($('panel').hidden || !current) return;
  const t = arr(current.tasks).find((x) => x.id === panelTaskId);
  const events = arr(current.events).filter((e) => e.task_id === panelTaskId);
  const sig = JSON.stringify([t, events]);
  if (!force && sig === panelSig) return;
  panelSig = sig;
  const scroll = $('panel').scrollTop;
  const body = $('panel-body');
  body.replaceChildren();
  if (!t) {
    $('panel-title').textContent = panelTaskId || '';
    body.appendChild(el('p', 'muted', 'This task is no longer in tasks.json.'));
    return;
  }
  $('panel-title').textContent = t.id + ' ' + t.title;
  const dl = el('dl');
  const dd = el('dd');
  dl.appendChild(el('dt', null, 'Status'));
  dd.setAttribute('data-status', t.status);
  dd.appendChild(el('span', 'badge', t.status));
  dd.firstChild.setAttribute('data-status', t.status);
  dl.appendChild(dd);
  if (t.owner) {
    dl.appendChild(el('dt', null, 'Owner'));
    const o = el('dd');
    o.appendChild(agentTag(t.owner));
    dl.appendChild(o);
  }
  dlRow(dl, 'Priority', t.priority);
  dlRow(dl, 'Attempts', t.attempts);
  dlRow(dl, 'Blocker', t.blocker);
  dlRow(dl, 'Branch', t.branch);
  dlRow(dl, 'Worktree', t.worktree);
  dlRow(dl, 'Base commit', t.base_commit);
  dlRow(dl, 'Commit', t.commit_sha);
  for (const [label, key] of [['Created', 'created_at'], ['Started', 'started_at'], ['Updated', 'updated_at'], ['Completed', 'completed_at']]) {
    if (t[key]) dlRow(dl, label, fmtDateTime(t[key]), t[key]);
  }
  body.appendChild(dl);
  if (t.description) {
    const sec = el('section');
    sec.appendChild(el('h3', null, 'Description'));
    sec.appendChild(el('p', null, t.description));
    body.appendChild(sec);
  }
  listSection(body, 'Acceptance criteria', t.acceptance_criteria, false);
  listSection(body, 'Verification', t.verification, false);
  const deps = arr(t.depends_on);
  if (deps.length) {
    const sec = el('section');
    sec.appendChild(el('h3', null, 'Depends on'));
    const row = el('div', 'tcard-meta');
    for (const d of deps) {
      const known = arr(current.tasks).find((x) => x.id === d);
      if (known) {
        const b = el('button', 'btn dep-link', d + ' (' + known.status + ')', { type: 'button' });
        b.addEventListener('click', () => openPanel(d, panelOpenerId));
        row.appendChild(b);
      } else {
        row.appendChild(el('span', 'dep-link', d));
      }
    }
    sec.appendChild(row);
    body.appendChild(sec);
  }
  listSection(body, 'Files', t.files, false);
  const sec = el('section');
  sec.appendChild(el('h3', null, 'Events (' + events.length + ')'));
  const ul = el('ul', 'panel-events');
  for (const e of events.slice().reverse()) {
    const li = el('li');
    li.appendChild(timeEl(e.ts));
    const txt = el('span');
    txt.appendChild(kindEl(e.type, 'task'));
    txt.appendChild(document.createTextNode(' ' + (e.agent || '') + ': ' + (e.message || '')));
    li.appendChild(txt);
    ul.appendChild(li);
  }
  if (!events.length) ul.appendChild(el('li', 'muted', 'no events'));
  sec.appendChild(ul);
  body.appendChild(sec);
  $('panel').scrollTop = scroll;
}

// ---- timeline -----------------------------------------------------------------------
const TL = { w: 1200, labelW: 120, lane: 58, top: 8, axis: 26, right: 16 };

function renderTimeline() {
  const s = current;
  const host = $('timeline');
  host.replaceChildren();
  if (!s) return;
  const now = nowMs();
  const segs = arr(s.timeline)
    .map((g) => ({ g, a: parse(g.start), b: g.end === null || g.end === undefined ? now : parse(g.end) }))
    .filter((x) => x.a !== null && x.b !== null);
  const evs = arr(s.events).map((e) => ({ e, t: parse(e.ts) })).filter((x) => x.t !== null);

  let start;
  if (timelineScale === 'hour') start = now - 3600e3;
  else if (timelineScale === 'day') start = now - 86400e3;
  else {
    const all = segs.map((x) => x.a).concat(evs.map((x) => x.t));
    start = all.length ? Math.min(...all) : now - 3600e3;
    start -= Math.max(60e3, (now - start) * 0.02);
  }
  const end = now;
  const span = Math.max(1, end - start);
  const x0 = TL.labelW;
  const x1 = TL.w - TL.right;
  const xf = (t) => x0 + ((Math.min(end, Math.max(start, t)) - start) / span) * (x1 - x0);
  const lanes = arr(s.agents).map((a) => a.name);
  const height = TL.top + lanes.length * TL.lane + TL.axis;

  const root = svg('svg', { viewBox: '0 0 ' + TL.w + ' ' + height, role: 'img' });
  root.setAttribute('aria-label',
    'Timeline of agent work from ' + new Date(start).toLocaleString() + ' to ' + new Date(end).toLocaleString() +
    '. One lane per agent: ' + lanes.join(', ') + '. Solid bars are working, hatched bars are waiting, diamonds are task events.');
  const defs = svg('defs');
  const pat = svg('pattern', { id: 'tl-hatch', width: 7, height: 7, patternUnits: 'userSpaceOnUse', patternTransform: 'rotate(45)' });
  pat.appendChild(svg('rect', { width: 7, height: 7 }, 'tl-hatch-bg'));
  pat.appendChild(svg('line', { x1: 0, y1: 0, x2: 0, y2: 7, 'stroke-width': 3 }, 'tl-hatch-line'));
  defs.appendChild(pat);
  root.appendChild(defs);

  // axis ticks
  const ticks = 6;
  const longRange = span > 30 * 3600e3;
  for (let i = 0; i <= ticks; i += 1) {
    const t = start + (span * i) / ticks;
    const x = xf(t);
    root.appendChild(svg('line', { x1: x, x2: x, y1: TL.top, y2: height - TL.axis }, 'tl-grid'));
    const d = new Date(t);
    const label = (longRange ? pad(d.getMonth() + 1) + '/' + pad(d.getDate()) + ' ' : '') + pad(d.getHours()) + ':' + pad(d.getMinutes());
    const tx = svg('text', { x, y: height - 8, 'text-anchor': i === 0 ? 'start' : i === ticks ? 'end' : 'middle' }, 'tl-axis');
    tx.textContent = label;
    const tt = svg('title');
    tt.textContent = d.toLocaleString() + ' (' + d.toISOString() + ')';
    tx.appendChild(tt);
    root.appendChild(tx);
  }

  lanes.forEach((name, li) => {
    const y = TL.top + li * TL.lane;
    const g = svg('g', { 'data-agent': name });
    g.appendChild(svg('rect', { x: x0, y: y + 2, width: x1 - x0, height: TL.lane - 4, rx: 6 }, 'tl-lane'));
    const label = svg('text', { x: 8, y: y + TL.lane / 2 + 4 }, 'tl-label');
    label.textContent = name;
    g.appendChild(svg('rect', { x: 0, y: y + TL.lane / 2 - 6, width: 4, height: 12, rx: 2 }, 'tl-agent-key'));
    g.appendChild(label);

    // pack overlapping instances into rows
    const mine = segs.filter((x) => x.g.agent === name).sort((p, q) => p.a - q.a);
    const rowsEnd = [];
    for (const sg of mine) {
      let r = rowsEnd.findIndex((e) => e <= sg.a);
      if (r < 0) { r = rowsEnd.length; rowsEnd.push(0); }
      rowsEnd[r] = sg.b;
      sg.row = r;
    }
    const nrows = Math.max(1, rowsEnd.length);
    const zone = 30;
    const rh = Math.min(22, (zone - (nrows - 1) * 2) / nrows);
    for (const sg of mine) {
      if (sg.b < start || sg.a > end) continue;
      const xa = xf(sg.a);
      const xb = xf(sg.b);
      const r = svg('rect', {
        x: xa, y: y + 8 + sg.row * (rh + 2), width: Math.max(2, xb - xa), height: rh, rx: 3,
      }, 'tl-seg tl-seg-' + sg.g.state);
      const open = sg.g.end === null || sg.g.end === undefined;
      const title = svg('title');
      title.textContent = name + (sg.g.agent_id ? ' (' + sg.g.agent_id + ')' : '') + ': ' + sg.g.state + '\n' +
        fmtTime(sg.a) + ' - ' + (open ? 'now' : fmtTime(sg.b)) + ' (' + fmtDur(sg.b - sg.a) + ')\n' + sg.g.start + ' / ' + (sg.g.end || 'open');
      r.appendChild(title);
      g.appendChild(r);
    }
    for (const x of evs) {
      if (x.e.agent !== name || x.t < start || x.t > end) continue;
      const cx = xf(x.t);
      const cy = y + TL.lane - 12;
      const m = svg('polygon', { points: [cx, cy - 6, cx + 5, cy, cx, cy + 6, cx - 5, cy].join(' ') }, 'tl-marker');
      const st = KIND_STATUS[x.e.type];
      if (st) m.setAttribute('data-status', st);
      const title = svg('title');
      title.textContent = fmtTime(x.t) + ' ' + x.e.type + (x.e.task_id ? ' ' + x.e.task_id : '') + ': ' + (x.e.message || '') + '\n' + x.e.ts;
      m.appendChild(title);
      g.appendChild(m);
    }
    root.appendChild(g);
  });
  // now line
  root.appendChild(svg('line', { x1: x1, x2: x1, y1: TL.top, y2: height - TL.axis }, 'tl-now'));
  host.appendChild(root);
  host.appendChild(el('p', 'tl-note', 'Local time. Open bars run to now. Overlapping bars are parallel instances of the same agent.'));
}

// ---- feed ----------------------------------------------------------------------------
function setOptions(sel, values, allLabel) {
  const sig = values.join('\u0001');
  if (sel.dataset.sig !== sig) {
    sel.dataset.sig = sig;
    const cur = sel.value;
    sel.replaceChildren(el('option', null, allLabel, { value: '' }));
    for (const v of values) sel.appendChild(el('option', null, v, { value: v }));
    sel.value = values.includes(cur) ? cur : '';
  }
}

function renderFeed(s) {
  const items = [];
  for (const e of arr(s.events)) items.push({ ts: e.ts, source: 'task', agent: e.agent, task_id: e.task_id, kind: e.type, text: e.message });
  for (const a of arr(s.activity)) items.push({ ts: a.ts, source: 'activity', agent: a.agent, task_id: null, kind: a.state, text: a.detail });
  for (const it of items) it.t = parse(it.ts) || 0;
  items.sort((p, q) => q.t - p.t);

  const agentNames = Array.from(new Set(arr(s.agents).map((a) => a.name).concat(items.map((i) => i.agent)))).filter(Boolean);
  const taskIds = Array.from(new Set(arr(s.tasks).map((t) => t.id).concat(items.map((i) => i.task_id)))).filter(Boolean).sort();
  const kinds = Array.from(new Set(items.map((i) => i.kind))).filter(Boolean).sort();
  setOptions($('f-agent'), agentNames, 'All agents');
  setOptions($('f-task'), taskIds, 'All tasks');
  setOptions($('f-kind'), kinds, 'All types');
  filters.agent = $('f-agent').value;
  filters.task = $('f-task').value;
  filters.kind = $('f-kind').value;

  const shown = items.filter((i) =>
    (!filters.agent || i.agent === filters.agent) &&
    (!filters.task || i.task_id === filters.task) &&
    (!filters.kind || i.kind === filters.kind));
  const list = $('feed');
  list.replaceChildren();
  for (const it of shown.slice(0, FEED_LIMIT)) {
    const li = el('li');
    li.appendChild(timeEl(it.ts));
    li.appendChild(agentTag(it.agent));
    li.appendChild(el('span', 'feed-task', it.task_id || '-'));
    li.appendChild(kindEl(it.kind, it.source));
    li.appendChild(el('span', 'text', it.text || ''));
    list.appendChild(li);
  }
  $('feed-note').textContent = shown.length === 0
    ? 'No matching items.'
    : shown.length > FEED_LIMIT
      ? 'Showing the newest ' + FEED_LIMIT + ' of ' + shown.length + ' items.'
      : shown.length + ' items, newest first.';
}

// ---- legend -----------------------------------------------------------------------------
function buildLegend() {
  const host = $('legend');
  const row = (title) => {
    const r = el('div', 'legend-row');
    r.appendChild(el('strong', null, title));
    host.appendChild(r);
    return r;
  };
  const r1 = row('Agent state');
  for (const k of Object.keys(STATES)) {
    const i = el('span', 'legend-item');
    i.appendChild(badge(k));
    r1.appendChild(i);
  }
  const r2 = row('Agents');
  for (const a of AGENTS) r2.appendChild(agentTag(a));
  const r3 = row('Task status');
  for (const [k, l] of COLUMNS.concat(CLOSED)) {
    const i = el('span', 'legend-item badge');
    i.setAttribute('data-status', k);
    i.appendChild(el('span', 'badge-icon', KIND_ICON[{ todo: 'task_created', in_progress: 'task_started', blocked: 'blocked', review: 'review_requested', testing: 'testing_started', merging: 'merge_started', done: 'done', failed: 'failed', cancelled: 'cancelled' }[k]] || '•', { 'aria-hidden': 'true' }));
    i.appendChild(el('span', null, l));
    r3.appendChild(i);
  }
  const r4 = row('Timeline');
  r4.appendChild(el('span', null, 'Solid bar = working. Hatched bar = waiting for approval. Diamond = task event.'));
}

// ---- network ---------------------------------------------------------------------------------
let es = null;
let pollTimer = null;
let retryTimer = null;

async function fetchState() {
  try {
    const r = await fetch('/api/state', { cache: 'no-store' });
    if (!r.ok) throw new Error(String(r.status));
    apply(await r.json());
    return true;
  } catch (e) {
    return false;
  }
}
function startPoll() {
  if (pollTimer) return;
  const run = async () => {
    const ok = await fetchState();
    if (ok && (!es || es.readyState !== 1)) setConn('polling');
  };
  run();
  pollTimer = setInterval(run, POLL_MS);
}
function stopPoll() {
  if (pollTimer) clearInterval(pollTimer);
  pollTimer = null;
}
function openStream() {
  clearTimeout(retryTimer);
  es = new EventSource('/api/stream');
  es.addEventListener('state', (ev) => {
    try { apply(JSON.parse(ev.data)); } catch (e) { /* ignore a bad frame */ }
  });
  es.onopen = () => { setConn('live'); stopPoll(); };
  es.onerror = () => {
    setConn('reconnecting');
    startPoll();
    if (es.readyState === 2) { // closed for good: open a new stream later
      retryTimer = setTimeout(openStream, POLL_MS);
    }
  };
}

async function startMock() {
  $('mock-banner').hidden = false;
  setConn('mock');
  try {
    const r = await fetch('mock-state.json', { cache: 'no-store' });
    apply(await r.json());
  } catch (e) {
    $('warnings').hidden = false;
    $('warnings-list').replaceChildren(el('li', null, 'Could not load mock-state.json'));
  }
}

// ---- wiring --------------------------------------------------------------------------------------
function init() {
  buildLegend();
  $('legend-toggle').addEventListener('click', () => {
    const open = $('legend').hidden;
    $('legend').hidden = !open;
    $('legend-toggle').setAttribute('aria-expanded', String(open));
  });
  for (const b of document.querySelectorAll('[data-scale]')) {
    b.addEventListener('click', () => {
      timelineScale = b.dataset.scale;
      for (const o of document.querySelectorAll('[data-scale]')) o.setAttribute('aria-pressed', String(o === b));
      renderTimeline();
    });
  }
  for (const id of ['f-agent', 'f-task', 'f-kind']) $(id).addEventListener('change', () => current && renderFeed(current));
  $('panel-close').addEventListener('click', closePanel);
  $('scrim').addEventListener('click', closePanel);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !$('panel').hidden) {
      e.preventDefault();
      closePanel();
    }
  });
  let n = 0;
  setInterval(() => {
    tick();
    n += 1;
    if (n % 15 === 0) renderTimeline();
  }, 1000);

  if (new URLSearchParams(location.search).get('mock') === '1') {
    startMock();
  } else {
    setConn('connecting');
    fetchState();
    openStream();
  }
}

init();
