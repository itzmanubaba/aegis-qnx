// Header: state pill, reasons, role/epoch/redundancy, failover phase strip, link chip, clocks,
// truth labels (§1.6), E-STOP banner, document title + favicon, stale overlay.

import { $, el, setText, setAttr, setPrefixedClass, toggleClass } from '../lib/dom.js';
import { STATE_TEXT, STATE_GLYPH, KNOWN_STATES, CLAMP_REASONS, STOP_REASONS, clock, utc, ago, isNum, str } from '../lib/fmt.js';
import { store } from '../store.js';

// Exact strings of contract §1.6 (used only when /api/config.labels lacks the key).
export const LABELS = {
  patient: 'SIMULATED PATIENT & NURSE (scripted, kinematic)',
  physics: 'SIMULATED ROBOT PHYSICS (MuJoCo 4.1, Kinova Gen3 model) on Linux host',
  sensors: 'SIMULATED SAFETY SENSORS (human distance, probe F/T)',
  scripted: 'SCRIPTED REFERENCE POLICY (hand-written)',
  qnx: 'QNX OS 8.0 TARGET (QEMU/KVM guest)',
  mock: 'LINUX MOCK TARGET — NOT QNX',
  disclaimer: 'Design vocabulary from ISO 14971, IEC 62304, IEC 80601-2-77, ISO/TS 15066 and IEC 60204-1. Not certified. Not a medical device. Simulated patient.',
};

const ui = {};
let lastFavState = null;
let lastPhase = null;
let failover = { shadowSince: null, epochAtPrimary: null, standbySeen: false, handbackAt: null };

export function initHeader() {
  for (const id of ['statePill', 'reasonList', 'rolePill', 'epochChip', 'redundancyChip', 'failoverStrip', 'linkChip',
    'simClock', 'wallClock', 'runChip', 'targetLabel', 'policyLabel', 'simLabel', 'injectChip', 'replayLabel',
    'estopBanner', 'disclaimer', 'staleOverlay', 'staleTitle', 'staleSub', 'mockWatermark', 'replayWatermark',
    'phaseShadowT', 'favicon', 'buildMeta']) ui[id] = document.getElementById(id);
  setInterval(() => setText(ui.wallClock, utc()), 250);
}

/** Labels from /api/config.labels (object of exact strings) or the hello frame. */
export function applyLabels(cfg) {
  const L = Object.assign({}, (cfg && cfg.labels) || {}, (store.hello && store.hello.labels) || {});
  store.labels = L;
  const target = (cfg && cfg.target) || (store.hello && store.hello.target) || null;
  const kind = target === 'qnx' ? 'qnx' : (target === 'mock' || target === 'linux-mock') ? 'mock' : null;
  const tl = L.target || (kind ? LABELS[kind] : `target: ${target ? str(target, 40) : 'unknown'}`);
  setText(ui.targetLabel, tl);
  setPrefixedClass(ui.targetLabel, 'target-', kind || 'unknown');
  ui.mockWatermark.hidden = kind !== 'mock';
  document.documentElement.dataset.target = kind || 'unknown';
  const simParts = [L.patient || LABELS.patient, L.physics || LABELS.physics, L.sensors || LABELS.sensors];
  // Only show labels that apply: a scenario without humans has no patient label from the server.
  setText(ui.simLabel, simParts.filter(Boolean).join(' · '));
  setText(ui.disclaimer, L.disclaimer || LABELS.disclaimer);
  const feats = (cfg && cfg.features) || {};
  setText(ui.buildMeta, [cfg && cfg.robot ? `robot ${cfg.robot}` : null, cfg && cfg.scenario ? `scenario ${cfg.scenario}` : null,
    `features: ${Object.entries(feats).filter(([, v]) => v).map(([k]) => k).join(', ') || 'none'}`].filter(Boolean).join(' · '));
  updatePolicyLabel();
}

export function updatePolicyLabel() {
  const L = store.labels || {};
  const b = (store.telem && store.telem.brain) || store.brain || null;
  let text;
  let scripted = false;
  if (L.policy) {
    text = L.policy;
    scripted = /SCRIPTED/.test(text);
  } else if (b && b.scripted === true) {
    text = LABELS.scripted;
    scripted = true;
  } else if (b && b.model) {
    // Without the server's exact label we only state what the telemetry says.
    text = `policy: ${str(b.model, 60)} (label not provided by server)`;
  } else {
    text = 'policy: none (brain not running)';
  }
  setText(ui.policyLabel, text);
  toggleClass(ui.policyLabel, 'scripted', scripted);
}

export function renderRun() {
  const run = store.runId || (store.config && store.config.run_id) || null;
  const boot = store.bootId || (store.config && store.config.boot_id) || null;
  setText(ui.runChip, `run ${run ? str(run, 48) : '—'} · boot ${boot ? String(boot).slice(0, 8) : '—'}`);
  setAttr(ui.runChip, 'title', `run_id ${run || 'unknown'}\nboot_id ${boot || 'unknown'}`);
}

/** Effective state: telemetry state when fresh, NOLINK otherwise. */
export function effectiveState(stale) {
  if (stale) return 'NOLINK';
  const s = store.telem && store.telem.qnx ? store.telem.qnx.state : null;
  if (s === null || s === undefined) return store.status && store.status.state ? normalizeState(store.status.state) : 'INIT';
  return normalizeState(s);
}

function normalizeState(s) {
  return typeof s === 'string' && KNOWN_STATES.includes(s) ? s : 'UNKNOWN';
}

export function renderState(stale) {
  const st = effectiveState(stale);
  const raw = store.telem && store.telem.qnx ? store.telem.qnx.state : null;
  setPrefixedClass(ui.statePill, 'state-', st);
  setText(ui.statePill.querySelector('.pill-glyph'), STATE_GLYPH[st] || '?');
  setText(ui.statePill.querySelector('.pill-text'), STATE_TEXT[st] || st);
  let code = st;
  if (st === 'UNKNOWN') code = `raw ${str(raw ?? (store.telem && store.telem.qnx && store.telem.qnx.state_code), 24)}`;
  if (st === 'NOLINK') code = 'NO LINK';
  setText(ui.statePill.querySelector('.pill-code'), code);

  // reasons (names, never numbers)
  const reasons = (!stale && store.telem && store.telem.qnx && Array.isArray(store.telem.qnx.reasons)) ? store.telem.qnx.reasons : [];
  const key = reasons.join(',');
  if (ui.reasonList.dataset.key !== key) {
    ui.reasonList.dataset.key = key;
    ui.reasonList.replaceChildren(...reasons.slice(0, 6).map((r) => el('span', {
      class: 'reason' + (CLAMP_REASONS.has(r) ? ' clamp' : STOP_REASONS.has(r) ? ' stop' : ''),
    }, str(r, 24))));
    if (reasons.length > 6) ui.reasonList.append(el('span', { class: 'reason' }, `+${reasons.length - 6}`));
  }

  // E-STOP latched banner (fast path: telemetry state; slow path: status)
  const latched = st === 'ESTOP' || !!(store.status && store.status.estop && store.status.estop.latched === true && !stale);
  ui.estopBanner.hidden = !latched;
  toggleClass(document.body, 'estop-latched', latched);
  updateTitle(st);
  return st;
}

export function renderRole(stale) {
  const q = store.telem && store.telem.qnx ? store.telem.qnx : {};
  const sc = store.status && store.status.controller ? store.status.controller : {};
  const role = stale ? 'NONE' : (q.role === 'PRIMARY' || q.role === 'SHADOW') ? q.role : 'NONE';
  setPrefixedClass(ui.rolePill, 'role-', role);
  setText(ui.rolePill.querySelector('.pill-glyph'), role === 'SHADOW' ? '⇄' : role === 'PRIMARY' ? '●' : '◇');
  // status.controller names pids by slot; only the PRIMARY case maps unambiguously to primary_pid.
  const pid = role === 'PRIMARY' ? sc.primary_pid : null;
  let txt = role === 'NONE' ? (stale ? 'Role — (no link)' : 'Role — (no controller)') : `${role} driving`;
  // Integrator: QNX pids are 8 digits; inline they pushed the pill over the phase strip at 1920 px. Tooltip instead.
  setAttr(ui.rolePill, 'title', isNum(pid) && pid > 0 ? `${role} pid ${pid}` : '');
  setText(ui.rolePill.querySelector('.pill-text'), txt);
  const epoch = isNum(q.epoch) ? q.epoch : (store.status && isNum(store.status.epoch) ? store.status.epoch : null);
  setText(ui.epochChip, `epoch ${isNum(epoch) ? epoch : '—'}`);
  const red = typeof sc.redundancy === 'string' ? sc.redundancy : null;
  setText(ui.redundancyChip, red ? (red === 'N+1' ? 'N+1 redundant' : `${red}: no standby`) : 'redundancy —');
  toggleClass(ui.redundancyChip, 'degraded', red === 'SINGLE');
  toggleClass(ui.redundancyChip, 'bad', red === 'NONE');
  setAttr(ui.redundancyChip, 'title', `primary pid ${sc.primary_pid ?? '—'} · standby pid ${sc.standby_pid ?? '—'} · drive heartbeat age ${sc.drive_hb_age_us ?? '—'} µs`);
  renderFailover(role, epoch, sc, stale);
}

/** Phase strip derived from role transitions, epoch and standby pid (UI2-04, UI3-04). */
function renderFailover(role, epoch, sc, stale) {
  const now = performance.now();
  let phase = 'primary';
  if (role === 'SHADOW') {
    if (failover.shadowSince === null) failover.shadowSince = now;
    const dt = now - failover.shadowSince;
    if (isNum(sc.standby_pid) && sc.standby_pid > 0) phase = 'standby';
    else phase = dt < 400 ? 'promoted' : 'shadow';
    setText(ui.phaseShadowT, `${(dt / 1000).toFixed(1)} s`);
    failover.handbackAt = null;
  } else if (role === 'PRIMARY') {
    if (failover.shadowSince !== null) {
      failover.handbackAt = now;
      failover.shadowSince = null;
    }
    phase = failover.handbackAt !== null && now - failover.handbackAt < 4000 ? 'handback' : 'primary';
    setText(ui.phaseShadowT, '');
  } else {
    phase = null;
  }
  if (stale) phase = null;
  if (phase === lastPhase) return;
  lastPhase = phase;
  const order = ['primary', 'promoted', 'shadow', 'standby', 'handback'];
  const idx = phase ? order.indexOf(phase) : -1;
  for (const li of ui.failoverStrip.children) {
    const i = order.indexOf(li.dataset.phase);
    toggleClass(li, 'now', i === idx);
    toggleClass(li, 'done', idx > 0 && i < idx && i > 0);
    if (i === idx) li.setAttribute('aria-current', 'step'); else li.removeAttribute('aria-current');
  }
}

export function renderLink(link, stale, nowPerf) {
  const c = ui.linkChip;
  let cls = 'link-down';
  let text;
  if (link.state === 'open' && !stale) {
    cls = 'link-ok';
    const lk = store.telem && store.telem.link;
    const ratio = lk && isNum(lk.reply_ratio) ? ` · replies ${(lk.reply_ratio * 100).toFixed(1)}%` : '';
    text = `link OK${ratio}`;
  } else if (link.state === 'open') {
    cls = 'link-stale';
    text = `stalled ${ago(nowPerf - store.telemAt)}`;
  } else if (link.state === 'connecting') {
    text = `connecting (attempt ${link.attempts})`;
  } else {
    const wait = link.nextAt ? Math.max(0, link.nextAt - nowPerf) : 0;
    text = `link down · retry in ${(wait / 1000).toFixed(1)} s · #${link.attempts}`;
  }
  setPrefixedClass(c, 'link-', cls.slice(5));
  setText(c.querySelector('.chip-text'), text);
  setAttr(c, 'title', link.lastError ? `last error: ${link.lastError}` : 'WebSocket /ws');
}

export function renderClocks() {
  const t = store.telem ? store.telem.sim_t : null;
  setText(ui.simClock, isNum(t) ? clock(t, 1) : '—');
}

export function renderInject() {
  const f = store.telem && Array.isArray(store.telem.faults_active) ? store.telem.faults_active : [];
  ui.injectChip.hidden = f.length === 0;
  if (f.length) setText(ui.injectChip, f.map((n) => `INJECTED: ${str(n, 32)}`).join(' · '));
}

export function renderReplay() {
  const r = store.replay;
  ui.replayLabel.hidden = !r;
  ui.replayWatermark.hidden = !r;
  if (r) {
    const t = `REPLAY of run ${str(r.run_id, 60)} · ${r.speed}x`;
    setText(ui.replayLabel, t);
    setText(ui.replayWatermark, t);
  }
}

/** Stale / waiting / invalid overlay (UI1-01, UI2-11, WEB2-01). */
export function renderStale(mode, nowPerf, link) {
  ui.staleOverlay.hidden = mode === null;
  toggleClass(document.body, 'stale', mode !== null);
  if (mode === null) return;
  if (mode === 'waiting') {
    setText(ui.staleTitle, 'WAITING FOR THE FIRST FRAME');
    setText(ui.staleSub, link.state === 'open' ? 'connected; no telemetry from the plant yet' : `link ${link.state}`);
  } else if (mode === 'invalid') {
    setText(ui.staleTitle, 'TELEMETRY INVALID');
    setText(ui.staleSub, 'a frame was not strict JSON; values on screen are not live');
  } else {
    setText(ui.staleTitle, link.state === 'open' ? 'TELEMETRY STALLED' : 'NO TELEMETRY · LINK DOWN');
    setText(ui.staleSub, `last frame ${ago(nowPerf - store.telemAt)} ago · values on screen are not live`);
  }
}

const FAV_COLOR = { NOMINAL: '#3ccf6b', CBF_CLAMPED: '#f2b233', HUMAN_SLOW: '#f2b233', RECOVERY: '#4fc3d9',
  FAILOVER: '#f08a4b', WATCHDOG: '#f08a4b', PROTECTIVE_STOP: '#f08a4b', INIT: '#5c6875' };

function updateTitle(st) {
  const t = `${STATE_GLYPH[st] || '?'} ${STATE_TEXT[st] || st} · AEGIS-QNX`;
  if (document.title !== t) document.title = t;
  if (st === lastFavState) return;
  lastFavState = st;
  const c = document.createElement('canvas');
  c.width = c.height = 32;
  const g = c.getContext('2d');
  g.fillStyle = FAV_COLOR[st] || '#c62828';
  g.beginPath();
  const pts = [[10, 1], [22, 1], [31, 10], [31, 22], [22, 31], [10, 31], [1, 22], [1, 10]];
  pts.forEach(([x, y], i) => (i ? g.lineTo(x, y) : g.moveTo(x, y)));
  g.closePath();
  g.fill();
  g.fillStyle = FAV_COLOR[st] ? '#0b0d10' : '#fff';
  g.font = 'bold 17px sans-serif';
  g.textAlign = 'center';
  g.textBaseline = 'middle';
  g.fillText(STATE_GLYPH[st] === '…' ? 'A' : (STATE_GLYPH[st] || '?'), 16, 17);
  try { ui.favicon.href = c.toDataURL('image/png'); } catch { /* ignore */ }
}

export function resetHeaderSession() {
  failover = { shadowSince: null, epochAtPrimary: null, standbySeen: false, handbackAt: null };
  lastPhase = undefined;
}
