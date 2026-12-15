// Logs: event feed (aegis.event.v1), real QNX slog2 lines, resmgr audit entries, pidin table,
// latched alarms, operator action log, black-box causality view. Tabs, filters, pause-on-scroll,
// "N new" pill, JSONL export. All text is inserted with textContent.

import { $, $$, el, setText, toggleClass, download } from '../lib/dom.js';
import { apiGet } from '../lib/api.js';
import { on, emit } from '../lib/bus.js';
import { isNum, num, clock, utcMs, str, normSev, STATE_TEXT, STATE_SEV } from '../lib/fmt.js';
import { store } from '../store.js';

const MAX_DATA = 3000;
const MAX_DOM = 300;
const data = { events: [], slog: [], audit: [], alarms: [], actions: [] };
const seen = new Set();         // event ids of this boot
let seenBoot = null;
let activeTab = 'events';
let filterText = '';
let minSev = 'info';
const newCount = { events: 0, slog: 0, audit: 0 };
let pidinTimer = null;
let soundOn = false;
let audio = null;

const SEV_RANK = { info: 0, warn: 1, critical: 2 };
const GLYPH = { critical: '■', warn: '▲', info: '●' };

function feedNode(kind) {
  return { events: $('#eventFeed'), slog: $('#slogFeed'), audit: $('#auditFeed'), alarms: $('#alarmList'), actions: $('#actionLog') }[kind];
}

function matches(item) {
  if (SEV_RANK[item.sev || 'info'] < SEV_RANK[minSev]) return false;
  if (filterText && !item.search.includes(filterText)) return false;
  return true;
}

function row(item) {
  if (item.divider) return el('li', { class: 'divider', role: 'separator' }, item.text);
  return el('li', { class: `sev-${item.sev}${item.prior ? ' prior' : ''}` },
    el('span', { class: 'fg', 'aria-hidden': 'true' }, GLYPH[item.sev] || '●'),
    el('span', { class: 'ft', title: item.timeTitle || '' }, item.time),
    el('span', { class: 'fs' }, item.src),
    el('span', { class: 'fm' }, item.text));
}

function add(kind, item) {
  item.search = `${item.src} ${item.text}`.toLowerCase();
  const arr = data[kind];
  arr.push(item);
  if (arr.length > MAX_DATA) arr.splice(0, arr.length - MAX_DATA);
  const node = feedNode(kind);
  if (!node || !matches(item)) return;
  const panel = node.closest('[role="tabpanel"]');
  const reading = panel && panel.scrollTop > 6;
  if (reading && kind === activeTab) {
    newCount[kind] = (newCount[kind] || 0) + 1;
    updateNewPill();
    return;
  }
  node.prepend(row(item));
  while (node.children.length > MAX_DOM) node.lastElementChild.remove();
}

function rerender(kind) {
  const node = feedNode(kind);
  if (!node || kind === 'alarms' || kind === 'actions') return;
  const items = data[kind].filter(matches).slice(-MAX_DOM).reverse();
  node.replaceChildren(...items.map(row));
  newCount[kind] = 0;
  updateNewPill();
}

function updateNewPill() {
  const pill = $('#feedNew');
  const n = newCount[activeTab] || 0;
  pill.hidden = n === 0;
  setText(pill, `${n} new ↑`);
}

// ------------------------------------------------------------------ events (aegis.event.v1)
function detailText(d) {
  if (!d || typeof d !== 'object') return d === undefined || d === null ? '' : str(d, 200);
  return Object.entries(d).slice(0, 8).map(([k, v]) => `${k}=${typeof v === 'number' ? (Number.isInteger(v) ? v : v.toFixed(3)) : str(v, 60)}`).join(' ');
}

export function addEvent(ev, prior = false) {
  if (!ev || typeof ev !== 'object') return;
  if (seenBoot !== store.bootId) { seen.clear(); seenBoot = store.bootId; }
  if (isNum(ev.id)) {
    if (seen.has(ev.id)) return;
    seen.add(ev.id);
    if (seen.size > 20000) seen.clear();       // ids are monotonic per boot; a reset only risks a duplicate line
  }
  const sev = normSev(ev.severity);
  const twin = ev.twin ? ` [${ev.twin === 'P' ? 'protected' : ev.twin === 'U' ? 'unprotected' : str(ev.twin, 4)}]` : '';
  add('events', {
    sev, prior, raw: ev,
    time: isNum(ev.sim_t) ? clock(ev.sim_t, 2) : '—',
    timeTitle: `sim ${isNum(ev.sim_t) ? ev.sim_t.toFixed(3) : '—'} s · wall ${utcMs(ev.wall_ns)} UTC · id ${ev.id ?? '—'}`,
    src: str(ev.source, 12),
    text: `${str(ev.kind, 40)}${twin} ${detailText(ev.detail)}`.trim(),
  });
  if (ev.source === 'qnx') addAudit({ sev, t: ev.sim_t, text: `${str(ev.kind, 40)} ${detailText(ev.detail)}`, src: 'qnx event' });
  if (sev === 'critical') raiseAlarm(`${ev.kind}`, `${str(ev.source, 12)}: ${str(ev.kind, 40)} ${detailText(ev.detail)}`, 'critical');
  emit('event', ev);
}

// ------------------------------------------------------------------ slog2 (real target lines via ui-back)
export function addSlog(payload) {
  const lines = normalizeSlog(payload);
  for (const l of lines) {
    add('slog', { sev: l.sev, time: l.time, timeTitle: l.timeTitle, src: l.src, text: l.text, raw: l.raw });
  }
}

function normalizeSlog(p) {
  const out = [];
  const one = (x) => {
    if (typeof x === 'string') {
      const sev = /CRITICAL|EMERG|ALERT/.test(x) ? 'critical' : /ERROR|WARN/.test(x) ? 'warn' : 'info';
      out.push({ sev, time: '', src: 'slog2', text: str(x, 600), raw: x });
    } else if (x && typeof x === 'object') {
      const text = x.msg ?? x.message ?? x.line ?? x.text;
      if (text === undefined) return;
      out.push({
        sev: normSev(x.sev ?? x.severity ?? (/CRITICAL/.test(String(text)) ? 'critical' : 'info')),
        time: x.t_target ? str(x.t_target, 20) : (x.time ? str(x.time, 20) : ''),
        timeTitle: x.wall_ns ? `received ${utcMs(x.wall_ns)} UTC` : '',
        src: str(x.buffer ?? x.buf ?? 'slog2', 18), text: str(text, 600), raw: x,
      });
    }
  };
  if (Array.isArray(p)) p.forEach(one);
  else if (p && Array.isArray(p.lines)) p.lines.forEach(one);
  else one(p);
  return out;
}

// ------------------------------------------------------------------ audit (resmgr ring)
export function addAudit(a) {
  add('audit', {
    sev: a.sev || 'info', time: isNum(a.t) ? clock(a.t, 2) : (a.time || ''), src: a.src || 'audit',
    text: str(a.text, 400), raw: a,
  });
}
let auditSeen = new Set();
export function ingestStatusAudit(status) {
  const arr = status && Array.isArray(status.audit) ? status.audit : null;
  if (!arr) return;
  for (const e of arr) {
    const id = e && (e.id ?? e.seq);
    const k = `${store.bootId}:${status.boot_id}:${id}`;
    if (id === undefined || auditSeen.has(k)) continue;
    auditSeen.add(k);
    addAudit({ sev: normSev(e.sev ?? e.severity), time: isNum(e.t_ms) ? `${(e.t_ms / 1000).toFixed(2)}s` : '', src: 'resmgr', text: e.msg ?? e.text ?? str(e, 300) });
  }
}

// ------------------------------------------------------------------ pidin
async function refreshPidin() {
  if (activeTab !== 'pidin' || document.hidden) return;
  const r = await apiGet('/api/target/pidin', 5000);
  const meta = $('#pidinMeta');
  if (!r.ok) {
    setText(meta, `pidin unavailable: ${r.error}`);
    return;
  }
  const d = r.data;
  let lines = null, rows = null;
  if (typeof d === 'string') lines = d.split('\n');
  else if (d && Array.isArray(d.lines)) lines = d.lines.map(String);
  else if (d && typeof d.text === 'string') lines = d.text.split('\n');
  else if (d && Array.isArray(d.rows)) rows = d.rows;
  if (d && d.error) { setText(meta, `pidin error: ${str(d.error, 120)}`); return; }
  let head = [];
  let body = [];
  if (rows) {
    head = rows.length ? Object.keys(rows[0]) : [];
    body = rows.map((o) => head.map((k) => str(o[k], 60)));
  } else if (lines) {
    const ls = lines.filter((l) => l.trim());
    head = ls.length ? ls[0].trim().split(/\s+/) : [];
    body = ls.slice(1).map((l) => {
      const parts = l.trim().split(/\s+/);
      // keep the trailing free-text column (blocked-on) together
      if (parts.length > head.length && head.length) parts.splice(head.length - 1, parts.length, parts.slice(head.length - 1).join(' '));
      return parts;
    });
  }
  const prioCol = head.findIndex((h) => /^prio$/i.test(h));
  const nameCol = head.findIndex((h) => /^name$/i.test(h));
  $('#pidinTable thead').replaceChildren(el('tr', {}, ...head.map((h) => el('th', { scope: 'col' }, h))));
  $('#pidinTable tbody').replaceChildren(...body.slice(0, 400).map((cells) => {
    const name = nameCol >= 0 ? String(cells[nameCol] || '') : cells.join(' ');
    const cls = /aegis|safety_supervisor|shadow_controller/.test(name) ? 'aegis' : /chaos_hog/.test(name) ? 'chaos' : '';
    return el('tr', { class: cls }, ...cells.map((c, i) => el('td', { class: i === prioCol && /^\d+[sfr]$/.test(c) ? 'prio-rt' : '' }, c)));
  }));
  setText(meta, `${body.length} threads · fetched ${new Date().toISOString().slice(11, 19)} UTC (server caches 2 s) · prio suffix: s sporadic, f FIFO, r round-robin`);
}

// ------------------------------------------------------------------ alarms (latched until ACK)
const alarmKeys = new Map();
export function raiseAlarm(key, text, sev) {
  const now = Date.now();
  const prev = alarmKeys.get(key);
  if (prev && !prev.acked && now - prev.at < 3000) { prev.count += 1; renderAlarms(); return; }
  const a = { key, text: str(text, 300), sev, at: now, acked: false, count: 1 };
  alarmKeys.set(key, a);
  data.alarms.unshift(a);
  if (data.alarms.length > 200) data.alarms.length = 200;
  renderAlarms();
  if (sev === 'critical') {
    document.body.classList.remove('flash-crit');
    void document.body.offsetWidth;
    document.body.classList.add('flash-crit');
  }
  if (soundOn) beep(sev);
}

function renderAlarms() {
  const list = $('#alarmList');
  list.replaceChildren(...data.alarms.slice(0, 100).map((a) => {
    const ack = el('button', { type: 'button', class: 'small', disabled: a.acked }, a.acked ? 'acked' : 'ACK');
    ack.addEventListener('click', () => { a.acked = true; renderAlarms(); });
    return el('li', { class: `sev-${a.sev}${a.acked ? ' ack' : ''}` },
      el('span', { class: 'fg', 'aria-hidden': 'true' }, GLYPH[a.sev]),
      el('span', { class: 'ft' }, new Date(a.at).toISOString().slice(11, 19)),
      el('span', { class: 'fs' }, a.count > 1 ? `×${a.count}` : ''),
      el('span', { class: 'fm' }, a.text, ' ', ack));
  }));
  const un = data.alarms.filter((a) => !a.acked).length;
  const badge = $('#alarmCount');
  badge.hidden = un === 0;
  setText(badge, String(un));
  toggleClass(badge, 'blink', data.alarms.some((a) => !a.acked && a.sev === 'critical'));
  $('#alarmBtn').setAttribute('aria-label', `Alarms (${un} unacknowledged)`);
}

function ackAll() {
  for (const a of data.alarms) a.acked = true;
  renderAlarms();
}

function beep(sev) {
  try {
    audio = audio || new AudioContext();
    // IEC 60601-1-8-style rhythm: high priority = 3+2 pulses, medium = 3 pulses (tones are illustrative)
    const pulses = sev === 'critical' ? [0, 0.15, 0.3, 0.7, 0.85] : [0, 0.2, 0.4];
    const f = sev === 'critical' ? 880 : 660;
    for (const t0 of pulses) {
      const o = audio.createOscillator();
      const g = audio.createGain();
      o.frequency.value = f;
      g.gain.setValueAtTime(0.0001, audio.currentTime + t0);
      g.gain.exponentialRampToValueAtTime(0.15, audio.currentTime + t0 + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, audio.currentTime + t0 + 0.12);
      o.connect(g).connect(audio.destination);
      o.start(audio.currentTime + t0);
      o.stop(audio.currentTime + t0 + 0.14);
    }
  } catch { /* audio unavailable */ }
}

// ------------------------------------------------------------------ actions
function renderActions() {
  const list = $('#actionLog');
  list.replaceChildren(...data.actions.slice(0, 100).map((a) => {
    const sev = a.state === 'error' ? 'critical' : a.state === 'unknown' || (a.confirm && a.confirm.state === 'not observed') ? 'warn' : 'info';
    const status = a.state === 'sent' ? 'sending…' : a.state === 'ok' ? `HTTP ${a.status} in ${Math.round(a.ms)} ms` : a.state === 'unknown' ? `outcome unknown: ${a.error}` : `failed: ${a.error}`;
    const conf = a.confirm ? ` · ${a.confirm.what}: ${a.confirm.state}${isNum(a.confirm.ms) ? ' after ' + Math.round(a.confirm.ms) + ' ms' : ''}` : '';
    const applied = a.response && a.response.applied ? ` · applied ${str(a.response.applied, 160)}` : '';
    const evid = a.response && isNum(a.response.event_id) ? ` · event #${a.response.event_id}` : '';
    const snap = a.snapshot ? ` · counters before reset: ${str(a.snapshot, 300)}` : '';
    return el('li', { class: `sev-${sev}` },
      el('span', { class: 'fg', 'aria-hidden': 'true' }, GLYPH[sev]),
      el('span', { class: 'ft' }, new Date(a.sentWall).toISOString().slice(11, 23)),
      el('span', { class: 'fs' }, `POST ${a.path}`),
      el('span', { class: 'fm' }, `${a.action}: ${status}${conf}${applied}${evid}${snap}`));
  }));
}

// ------------------------------------------------------------------ black box
async function loadBlackbox() {
  const run = $('#bbRun').value;
  const host = $('#blackbox');
  if (!run) { host.replaceChildren(el('p', { class: 'empty' }, 'No recorded run selected.')); return; }
  host.replaceChildren(el('p', { class: 'empty' }, 'loading …'));
  const r = await apiGet(`/api/runs/${encodeURIComponent(run)}/blackbox`, 8000);
  if (!r.ok || !r.data || typeof r.data !== 'object') {
    host.replaceChildren(el('p', { class: 'empty' }, `black box unavailable: ${r.error || 'no data'}`));
    return;
  }
  const g = r.data.graph || r.data;
  const nodes = Array.isArray(g.nodes) ? g.nodes.slice() : [];
  const edges = Array.isArray(g.edges) ? g.edges : [];
  if (!nodes.length) { host.replaceChildren(el('p', { class: 'empty' }, 'black box has no causality nodes for this run')); return; }
  nodes.sort((a, b) => (a.t ?? 0) - (b.t ?? 0));
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const out = [el('p', { class: 'muted' }, `${str(r.data.schema || 'aegis.blackbox.v1', 40)} · run ${str(run, 60)} · ${nodes.length} nodes, ${edges.length} edges · every node cites its evidence line`)];
  for (const n of nodes.slice(0, 400)) {
    out.push(el('div', { class: `bb-node kind-${str(n.kind, 12)}` },
      el('span', { class: 'bk' }, isNum(n.t) ? `${n.t.toFixed(3)} s` : '—'),
      el('span', { class: 'bk' }, str(n.kind, 12)),
      el('span', {}, str(n.label, 200)),
      el('span', { class: 'be' }, `evidence: ${str(n.evidence, 160)}`)));
    for (const e of edges.filter((x) => x.from === n.id).slice(0, 6)) {
      const to = byId.get(e.to);
      out.push(el('div', { class: 'bb-edge' }, `→ ${to ? str(to.label, 120) : str(e.to, 40)}${isNum(e.dt_ms) ? ` (+${e.dt_ms.toFixed(1)} ms)` : ''}`));
    }
  }
  host.replaceChildren(...out);
}

// ------------------------------------------------------------------ init + tabs
export function initFeeds() {
  const tabs = $$('[role="tab"]');
  const select = (tab) => {
    for (const t of tabs) {
      const on_ = t === tab;
      t.setAttribute('aria-selected', String(on_));
      t.tabIndex = on_ ? 0 : -1;
      document.getElementById(t.getAttribute('aria-controls')).hidden = !on_;
    }
    activeTab = tab.id.replace('tab-', '');
    newCount[activeTab] = 0;
    updateNewPill();
    if (activeTab === 'pidin') refreshPidin();
    if (activeTab === 'blackbox' && !$('#bbRun').options.length) emit('need-runs');
  };
  for (const t of tabs) {
    t.addEventListener('click', () => select(t));
    t.addEventListener('keydown', (e) => {
      const vis = tabs.filter((x) => !x.hidden);
      const i = vis.indexOf(t);
      if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
        e.preventDefault();
        const n = vis[(i + (e.key === 'ArrowRight' ? 1 : vis.length - 1)) % vis.length];
        n.focus();
        select(n);
      }
    });
  }
  $('#feedFilter').addEventListener('input', (e) => { filterText = e.target.value.trim().toLowerCase(); for (const k of ['events', 'slog', 'audit']) rerender(k); });
  $('#feedSev').addEventListener('change', (e) => { minSev = e.target.value; for (const k of ['events', 'slog', 'audit']) rerender(k); });
  $('#feedNew').addEventListener('click', () => {
    const panel = feedNode(activeTab) && feedNode(activeTab).closest('[role="tabpanel"]');
    if (panel) panel.scrollTop = 0;
    rerender(activeTab);
  });
  for (const p of $$('.tab-panels [role="tabpanel"]')) {
    p.addEventListener('scroll', () => { if (p.scrollTop <= 6 && newCount[activeTab]) rerender(activeTab); });
  }
  $('#feedExport').addEventListener('click', () => {
    const k = ['events', 'slog', 'audit', 'alarms', 'actions'].includes(activeTab) ? activeTab : 'events';
    const lines = data[k].map((x) => JSON.stringify(x.raw ?? x, (key, v) => (key === 'search' ? undefined : v)));
    download(`aegis_${k}_${store.runId || 'session'}_${new Date().toISOString().replace(/[:.]/g, '')}.jsonl`, lines.join('\n') + '\n');
  });
  $('#ackAll').addEventListener('click', ackAll);
  $('#alarmBtn').addEventListener('click', () => select($('#tab-alarms')));
  on('ack-all', ackAll);
  const sb = $('#soundBtn');
  sb.addEventListener('click', () => {
    soundOn = !soundOn;
    sb.setAttribute('aria-pressed', String(soundOn));
    sb.setAttribute('aria-label', `Alarm sound ${soundOn ? 'on' : 'off'}`);
    if (soundOn) beep('warn');
  });
  $('#bbLoad').addEventListener('click', loadBlackbox);
  on('action', (a) => { data.actions.unshift(a); if (data.actions.length > 300) data.actions.length = 300; renderActions(); });
  on('action-update', renderActions);
  pidinTimer = setInterval(refreshPidin, 2000);
  if (store.config && store.config.features && store.config.features.moonshot) $('#tab-moonshot').hidden = false;
}

export function showMoonshotTab(on_) {
  $('#tab-moonshot').hidden = !on_;
}

/** New dashboard boot or simulation rewind: keep history, insert a divider. */
export function sessionDivider(text) {
  for (const k of ['events', 'slog', 'audit']) {
    data[k].push({ divider: true, text, sev: 'info', search: '' });
    const node = feedNode(k);
    if (node) node.prepend(row({ divider: true, text }));
  }
  seen.clear();
  auditSeen = new Set();
}

// State transitions -> alarms (called once per telemetry frame)
let lastState = null;
let lastRole = null;
export function watchTransitions(state, role, stale) {
  if (stale) {
    if (lastState !== 'NOLINK') raiseAlarm('nolink', 'Telemetry lost: values on screen are not live', 'critical');
    lastState = 'NOLINK';
    return;
  }
  if (state && state !== lastState) {
    const sev = STATE_SEV[state];
    if (sev === 'critical' || (sev === 'warn' && state !== 'CBF_CLAMPED' && state !== 'HUMAN_SLOW')) {
      raiseAlarm(`state:${state}`, `QNX state ${state} (${STATE_TEXT[state] || state})`, sev);
    }
    lastState = state;
  }
  if (role && role !== lastRole) {
    if (role === 'SHADOW') raiseAlarm('role:SHADOW', 'Shadow controller took over (N+1 failover)', 'warn');
    lastRole = role;
  }
}
