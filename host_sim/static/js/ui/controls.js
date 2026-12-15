// Operator controls: every [data-action] in the page routes through dispatch() (contract §5.13).
// E-STOP latches only (idempotent, retried, never disabled); release is RESET (press-and-hold 1.5 s)
// then ENABLE within 10 s. Destructive target actions ask first. Every action is logged with its
// round-trip time and, where possible, confirmed against telemetry.

import { $, $$, el, setText, toggleClass } from '../lib/dom.js';
import { apiPost } from '../lib/api.js';
import { emit } from '../lib/bus.js';
import { isNum, num, str } from '../lib/fmt.js';
import { store } from '../store.js';
import { toast } from './toast.js';

// Contract §1.5: category and panel group per fault (params always come from /api/config.faults).
export const FAULT_META = {
  rogue_torque: ['scripted', 'policy', 'Rogue torque'],
  policy_freeze: ['scripted', 'policy', 'Inference freeze (SIGSTOP)'],
  policy_nan: ['scripted', 'policy', 'Policy NaN output'],
  policy_kill: ['emergent', 'policy', 'kill -9 policy worker'],
  cuda_crash: ['emergent', 'policy', 'CUDA device assert'],
  gpu_contention: ['emergent', 'policy', 'GPU contention'],
  weight_corrupt: ['emergent', 'policy', 'Weight corruption'],
  adv_obs: ['emergent', 'policy', 'Adversarial observation'],
  ood_goal: ['emergent', 'world', 'Out-of-distribution goal'],
  governor_off: ['emergent', 'world', 'Reference governor off'],
  payload_swap: ['emergent', 'world', 'Payload swap'],
  shove: ['emergent', 'world', 'Shove (impulse)'],
  human_intrusion: ['emergent', 'world', 'Nurse intrusion'],
  patient_motion: ['emergent', 'world', 'Patient motion'],
  sensor_dropout: ['emergent', 'world', 'Sensor dropout'],
  encoder_noise: ['emergent', 'world', 'Encoder noise'],
  corrupt_packets: ['scripted', 'network', 'Corrupt packets'],
  spoof_packets: ['scripted', 'network', 'Spoofed packets'],
  tamper: ['scripted', 'network', 'Bridge tamper'],
  network_flood: ['emergent', 'network', 'Network flood'],
  chaos_storm: ['scripted', 'target', 'CPU storm (chaos_hog)'],
  slay_primary: ['scripted', 'target', 'kill -9 primary'],
  estop: ['scripted', 'target', 'E-STOP latch'],
};
const GROUPS = [['policy', 'Neural policy · GPU 0'], ['world', 'World & people'], ['network', 'Network & protocol'],
  ['target', 'QNX target'], ['other', 'Other']];

// The three §1.5 faults dispatched by ui-back to the target use their dedicated routes.
const FAULT_ROUTE_OVERRIDE = { chaos_storm: '/api/target/chaos', slay_primary: '/api/target/slay', estop: '/api/estop' };

const CONFIRM = new Set(['slay', 'fault:slay_primary', 'reset-counters', 'scenario-reset', 'handback']);

let actionSeq = 0;
const pendingChecks = [];
let enableUntil = 0;
const faultEnds = new Map();

/** action string -> {path, body} for every POSTing action; null for local (scene) actions. */
export function routeFor(action) {
  if (action === 'estop') return { path: '/api/estop', body: {} };
  if (action === 'estop-reset') return { path: '/api/estop/reset', body: { step: 'RESET' } };
  if (action === 'estop-enable') return { path: '/api/estop/reset', body: { step: 'ENABLE' } };
  if (action.startsWith('fault:')) {
    const name = action.slice(6);
    const params = collectFaultParams(name);
    if (params.error) return { error: params.error };
    return { path: FAULT_ROUTE_OVERRIDE[name] || `/api/fault/${encodeURIComponent(name)}`, body: params.values };
  }
  switch (action) {
    case 'scenario-select': {
      const seed = Number($('#seedIn').value);
      if (!Number.isInteger(seed) || seed < 0) return { error: 'seed must be a non-negative integer' };
      return { path: '/api/scenario/select', body: { scenario: $('#scenarioSel').value, model: $('#modelSel').value, seed } };
    }
    case 'scenario-reset': return { path: '/api/scenario/reset', body: {} };
    case 'chaos': {
      const s = Number($('#chaosSeconds').value);
      if (!Number.isFinite(s) || s < 1 || s > 60) return { error: 'storm seconds must be 1..60' };
      return { path: '/api/target/chaos', body: { seconds: s } };
    }
    case 'slay': return { path: '/api/target/slay', body: {} };
    case 'respawn': return { path: '/api/target/respawn', body: {} };
    case 'handback': return { path: '/api/target/handback', body: {} };
    case 'reset-counters': return { path: '/api/target/reset_counters', body: {} };
    case 'mark': {
      const tok = $('#markToken').value.trim();
      if (!/^[A-Za-z0-9_-]{1,32}$/.test(tok)) return { error: 'MARK token must match [A-Za-z0-9_-]{1,32}' };
      return { path: '/api/target/mark', body: { token: tok } };
    }
    case 'record-start': return { path: '/api/record/start', body: {} };
    case 'record-stop': return { path: '/api/record/stop', body: {} };
    case 'replay-start': {
      const run = $('#replayRun').value;
      const speed = Number($('#replaySpeed').value);
      const t0 = Number($('#replayT0').value);
      if (!run) return { error: 'pick a recorded run first' };
      if (!Number.isFinite(t0) || t0 < 0) return { error: 't0 must be ≥ 0' };
      return { path: '/api/replay/start', body: { run_id: run, speed, t0 } };
    }
    case 'replay-stop': return { path: '/api/replay/stop', body: {} };
    default: return null;
  }
}

// ------------------------------------------------------------------ fault panel
export function buildFaultPanel(faults) {
  const panel = $('#faultPanel');
  if (!faults || typeof faults !== 'object' || !Object.keys(faults).length) {
    panel.replaceChildren(el('p', { class: 'empty' }, 'No faults offered by /api/config.'));
    setText($('#faultCount'), '0');
    return;
  }
  const byGroup = new Map(GROUPS.map(([g]) => [g, []]));
  for (const [name, spec] of Object.entries(faults)) {
    const meta = FAULT_META[name] || ['emergent', 'other', name];
    byGroup.get(meta[1]).push([name, spec || {}, meta]);
  }
  const nodes = [];
  for (const [g, title] of GROUPS) {
    const items = byGroup.get(g);
    if (!items.length) continue;
    nodes.push(el('div', { class: 'fault-group', role: 'group', 'aria-label': title },
      el('h4', {}, title), ...items.map(([n, s, m]) => faultItem(n, s, m))));
  }
  panel.replaceChildren(...nodes);
  setText($('#faultCount'), `${Object.keys(faults).length} faults`);
}

function faultItem(name, spec, meta) {
  const params = (spec && spec.params && typeof spec.params === 'object') ? spec.params : {};
  const pnames = Object.keys(params);
  const id = `fp-${name}`;
  const main = el('button', {
    type: 'button', dataset: { action: `fault:${name}` },
    title: `POST ${FAULT_ROUTE_OVERRIDE[name] || '/api/fault/' + name}`,
  }, el('span', {}, meta[2] || name), ' ', el('span', { class: `fault-cat ${meta[0]}` }, `${meta[0]} · ${name}`));
  const head = el('div', { class: 'fault-main' }, main, el('span', { class: 'fault-countdown', 'aria-live': 'off' }));
  const box = el('div', { class: 'fault', dataset: { fault: name } }, head);
  if (pnames.length) {
    const grid = el('div', { class: 'fault-params', id, hidden: true });
    for (const p of pnames) grid.append(...paramInput(name, p, params[p] || {}));
    grid.append(el('div', { class: 'fault-err', role: 'alert' }));
    const tog = el('button', { type: 'button', class: 'fault-toggle', 'aria-expanded': 'false', 'aria-controls': id,
      'aria-label': `${name} parameters`, title: 'parameters' }, '⚙');
    tog.addEventListener('click', () => {
      const open = grid.hidden;
      grid.hidden = !open;
      tog.setAttribute('aria-expanded', String(open));
    });
    head.append(tog);
    box.append(grid);
  }
  return box;
}

function paramInput(fault, p, spec) {
  const id = `f-${fault}-${p}`;
  const type = spec.type || 'float';
  const label = el('label', { for: id }, p);
  const common = { id, dataset: { param: p, ptype: type } };
  let input;
  if (type === 'bool') {
    input = el('input', Object.assign({ type: 'checkbox', checked: !!spec.default }, common));
  } else if (type === 'enum') {
    input = el('select', common, ...(Array.isArray(spec.choices) ? spec.choices : []).map((c) =>
      el('option', { value: String(c), selected: c === spec.default }, String(c))));
  } else if (type === 'vec3') {
    const d = Array.isArray(spec.default) ? spec.default : [0, 0, 0];
    input = el('span', Object.assign({ class: 'vec3', role: 'group', 'aria-label': p }, common),
      ...[0, 1, 2].map((i) => el('input', { type: 'number', step: 'any', value: isNum(d[i]) ? String(d[i]) : '0', 'aria-label': `${p}[${i}]` })));
  } else {
    const attrs = Object.assign({ type: 'number', step: type === 'int' ? '1' : 'any' }, common);
    if (isNum(spec.min)) attrs.min = String(spec.min);
    if (isNum(spec.max)) attrs.max = String(spec.max);
    if (isNum(spec.default)) attrs.value = String(spec.default);
    input = el('input', attrs);
  }
  const out = [label, input];
  if ((type === 'float' || type === 'int') && (isNum(spec.min) || isNum(spec.max))) {
    out.push(el('span'), el('span', { class: 'range' }, `${isNum(spec.min) ? spec.min : '…'} .. ${isNum(spec.max) ? spec.max : '…'}`));
  }
  return out;
}

/** Read and validate a fault's parameters (server validates again and answers 422). */
function collectFaultParams(name) {
  const box = document.querySelector(`.fault[data-fault="${CSS.escape(name)}"]`);
  const values = {};
  if (!box) return { values };
  const spec = (store.config && store.config.faults && store.config.faults[name] && store.config.faults[name].params) || {};
  for (const node of box.querySelectorAll('[data-param]')) {
    const p = node.dataset.param;
    const s = spec[p] || {};
    const t = node.dataset.ptype;
    if (t === 'bool') values[p] = node.checked;
    else if (t === 'enum') values[p] = node.value;
    else if (t === 'vec3') {
      const v = Array.from(node.querySelectorAll('input')).map((i) => Number(i.value));
      if (v.some((x) => !Number.isFinite(x))) return { error: `${p}: three finite numbers` };
      values[p] = v;
    } else {
      if (node.value.trim() === '') continue;     // server default applies
      const v = Number(node.value);
      if (!Number.isFinite(v)) return { error: `${p}: not a finite number` };
      if (t === 'int' && !Number.isInteger(v)) return { error: `${p}: must be an integer` };
      if (isNum(s.min) && v < s.min) return { error: `${p}: below ${s.min}` };
      if (isNum(s.max) && v > s.max) return { error: `${p}: above ${s.max}` };
      values[p] = v;
    }
  }
  return { values };
}

// ------------------------------------------------------------------ dispatch
export async function dispatch(action, btn) {
  if (!action) return;
  if (action.startsWith('camera:') || action.startsWith('overlay:') || action === 'split-toggle' || action.startsWith('quality:')) {
    emit('scene', { action, btn });
    return;
  }
  if (action === 'estop') return estop(btn);
  const route = routeFor(action);
  if (!route) return;
  if (route.error) {
    showFaultError(action, route.error);
    toast(`${action}: ${route.error}`, 'err');
    return;
  }
  if (CONFIRM.has(action) && btn) {
    const ok = await confirmDlg(btn.dataset.confirm || (action === 'fault:slay_primary'
      ? 'kill -9 the primary safety controller? The shadow should take over.' : `Run ${action}?`));
    if (!ok) return;
  }
  return send(action, route, btn);
}

async function send(action, route, btn, opts = {}) {
  const entry = {
    id: ++actionSeq, action, path: route.path, body: route.body, sentWall: Date.now(), state: 'sent',
    snapshot: action === 'reset-counters' && store.status ? JSON.stringify(store.status.counters || {}) : null,
  };
  emit('action', entry);
  if (btn && action !== 'estop') {
    btn.classList.add('busy');
    btn.disabled = true;
    btn.setAttribute('aria-busy', 'true');
  }
  const res = await apiPost(route.path, route.body, opts);
  if (btn && action !== 'estop') {
    btn.classList.remove('busy');
    btn.removeAttribute('aria-busy');
    btn.disabled = false;
    flash(btn, res.ok);
  }
  entry.ms = res.ms;
  entry.status = res.status;
  entry.state = res.ok ? 'ok' : (res.timeout ? 'unknown' : 'error');
  entry.error = res.error;
  entry.response = res.data && typeof res.data === 'object' ? res.data : null;
  if (res.ok) {
    showFaultError(action, '');
    const a = entry.response && entry.response.applied;
    toast(`${label(action)}: sent in ${Math.round(res.ms)} ms${a ? ' · applied ' + str(a, 120) : ''}`, 'ok', 3000);
    watchFor(entry);
    afterSuccess(action, route, entry);
  } else {
    showFaultError(action, res.error);
    toast(`${label(action)}: ${res.timeout ? 'outcome unknown (' + res.error + ')' : res.error}`, 'err', 7000);
  }
  emit('action-update', entry);
  return entry;
}

function label(action) {
  if (action.startsWith('fault:')) return (FAULT_META[action.slice(6)] || [, , action.slice(6)])[2];
  return action;
}

function flash(btn, ok) {
  btn.classList.add(ok ? 'ok-flash' : 'err-flash');
  setTimeout(() => btn.classList.remove('ok-flash', 'err-flash'), 1500);
}

function showFaultError(action, msg) {
  if (!action.startsWith('fault:')) return;
  const box = document.querySelector(`.fault[data-fault="${CSS.escape(action.slice(6))}"] .fault-err`);
  if (box) {
    setText(box, msg || '');
    if (!msg) box.textContent = '';
    if (msg) {
      const grid = box.parentElement;
      grid.hidden = false;
    }
  }
}

function afterSuccess(action, route, entry) {
  if (action === 'estop-reset') {
    enableUntil = performance.now() + 10000;
  }
  if (action === 'estop-enable') enableUntil = 0;
  if (action === 'record-start') { store.recording = true; syncRecord(); }
  if (action === 'record-stop') { store.recording = false; syncRecord(); }
  if (action === 'replay-start') {
    store.replay = { run_id: route.body.run_id, speed: route.body.speed };
    emit('replay', store.replay);
  }
  if (action === 'replay-stop') {
    store.replay = null;
    emit('replay', null);
  }
  if (action.startsWith('fault:')) {
    const p = route.body || {};
    const applied = (entry.response && entry.response.applied) || p;
    const d = isNum(applied.duration_s) ? applied.duration_s : isNum(applied.seconds) ? applied.seconds : null;
    if (d) faultEnds.set(action.slice(6), performance.now() + d * 1000);
  }
  if (action === 'chaos') faultEnds.set('chaos_storm', performance.now() + route.body.seconds * 1000);
}

function syncRecord() {
  const b = document.querySelector('[data-action="record-start"]');
  if (b) b.setAttribute('aria-pressed', String(!!store.recording));
}

// Telemetry confirmation: an HTTP 200 only says the server accepted the request.
function watchFor(entry) {
  const a = entry.action;
  const t0 = performance.now();
  const epoch0 = store.telem && store.telem.qnx ? store.telem.qnx.epoch : null;
  let check = null;
  let what = '';
  let within = 3000;
  if (a === 'estop' || a === 'fault:estop') { what = 'state ESTOP'; within = 1500; check = () => stateIs('ESTOP') || (store.status && store.status.estop && store.status.estop.latched === true); }
  else if (a === 'slay' || a === 'fault:slay_primary') { what = 'role SHADOW or epoch++'; within = 4000; check = () => (store.telem && store.telem.qnx && (store.telem.qnx.role === 'SHADOW' || (isNum(epoch0) && store.telem.qnx.epoch > epoch0))); }
  else if (a === 'estop-enable') { what = 'state leaves ESTOP'; check = () => !stateIs('ESTOP'); }
  else if (a.startsWith('fault:')) {
    const name = a.slice(6);
    what = `${name} active`;
    check = () => store.telem && Array.isArray(store.telem.faults_active) && store.telem.faults_active.includes(name);
    within = 2500;
  } else if (a === 'chaos') { what = 'chaos_storm active'; check = () => store.telem && Array.isArray(store.telem.faults_active) && store.telem.faults_active.includes('chaos_storm'); }
  if (!check) return;
  entry.confirm = { what, state: 'pending' };
  pendingChecks.push({ entry, check, deadline: t0 + within, t0 });
}

function stateIs(s) {
  return !!(store.telem && store.telem.qnx && store.telem.qnx.state === s);
}

/** Called from the frame loop. */
export function tickControls(now) {
  for (let i = pendingChecks.length - 1; i >= 0; i--) {
    const c = pendingChecks[i];
    let ok = false;
    try { ok = !!c.check(); } catch { ok = false; }
    if (ok || now > c.deadline) {
      c.entry.confirm.state = ok ? 'observed' : 'not observed';
      c.entry.confirm.ms = ok ? now - c.t0 : null;
      pendingChecks.splice(i, 1);
      emit('action-update', c.entry);
    }
  }
  // E-STOP release controls
  const latched = stateIs('ESTOP') || !!(store.status && store.status.estop && store.status.estop.latched === true);
  const reset = $('#estopReset');
  const enable = $('#estopEnable');
  const armed = (store.status && store.status.estop && store.status.estop.reset_armed === true) || now < enableUntil;
  reset.disabled = !latched;
  reset.title = latched ? 'Hold 1.5 s to send RESET' : 'E-STOP is not latched';
  enable.disabled = !(latched && armed);
  setText(enable, enable.disabled ? 'ENABLE' : `ENABLE ${now < enableUntil ? Math.ceil((enableUntil - now) / 1000) + ' s' : ''}`.trim());
  toggleClass($('#estopBtn'), 'latched', latched);
  // fault activity
  const active = new Set(store.telem && Array.isArray(store.telem.faults_active) ? store.telem.faults_active : []);
  for (const box of document.querySelectorAll('.fault[data-fault]')) {
    const name = box.dataset.fault;
    toggleClass(box, 'active', active.has(name));
    const end = faultEnds.get(name);
    const cd = box.querySelector('.fault-countdown');
    if (end && end > now) setText(cd, `${((end - now) / 1000).toFixed(1)} s`);
    else {
      if (end) faultEnds.delete(name);
      const want = active.has(name) ? 'active' : '';
      if (cd.textContent !== want) cd.textContent = want;
    }
  }
}

// ------------------------------------------------------------------ E-STOP
async function estop(btn) {
  const b = btn || $('#estopBtn');
  b.classList.add('pending');
  // Latch is idempotent: retried on transport failure, short deadline per try.
  const entry = await send('estop', { path: '/api/estop', body: {} }, null, { timeoutMs: 1500, retries: 2 });
  b.classList.remove('pending');
  if (!entry || entry.state !== 'ok') toast('E-STOP request did not complete: check the target. The QNX shield and the drive latch independently of this page.', 'err', 9000);
}

function initHold() {
  const btn = $('#estopReset');
  let timer = null;
  const start = (ev) => {
    if (btn.disabled || timer) return;
    if (ev && ev.type === 'keydown' && ev.key !== 'Enter') return;
    btn.classList.add('holding');
    timer = setTimeout(() => {
      timer = null;
      btn.classList.remove('holding');
      send('estop-reset', routeFor('estop-reset'), btn);
    }, 1500);
  };
  const cancel = () => {
    if (!timer) return;
    clearTimeout(timer);
    timer = null;
    btn.classList.remove('holding');
    toast('RESET cancelled: hold for 1.5 s', 'warn', 2000);
  };
  btn.addEventListener('pointerdown', start);
  btn.addEventListener('pointerup', cancel);
  btn.addEventListener('pointerleave', cancel);
  btn.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); if (!e.repeat) start(e); } });
  btn.addEventListener('keyup', (e) => { if (e.key === 'Enter') cancel(); });
}

// ------------------------------------------------------------------ confirm dialog
export function confirmDlg(text) {
  const dlg = $('#confirmDlg');
  setText($('#confirmText'), text);
  return new Promise((resolve) => {
    const done = () => {
      dlg.removeEventListener('close', done);
      resolve(dlg.returnValue === 'ok');
    };
    dlg.returnValue = 'cancel';
    dlg.addEventListener('close', done);
    dlg.showModal();
    $('#confirmOk').focus();
  });
}

// ------------------------------------------------------------------ scenario + model lists
export function fillScenarioLists(cfg) {
  const scen = Array.isArray(cfg && cfg.scenarios) ? cfg.scenarios : ['bedside_efast', 'legacy_pendulum', 'efast_no_humans'];
  const models = Array.isArray(cfg && cfg.models) ? cfg.models : ['expert', 'gen3_efast_v1'];
  const cur = cfg && cfg.scenario;
  $('#scenarioSel').replaceChildren(...scen.map((s) => el('option', { value: String(s), selected: s === cur }, String(s))));
  $('#modelSel').replaceChildren(...models.map((m) => el('option', { value: String(m) }, m === 'expert' ? 'expert (SCRIPTED)' : String(m))));
  setText($('#scenarioNow'), cur ? `now: ${str(cur, 40)}` : '—');
  const tk = cfg && cfg.target;
  setText($('#targetKind'), tk === 'qnx' ? 'QNX OS 8.0 guest' : tk === 'mock' ? 'LINUX MOCK — NOT QNX' : 'no target');
}

export function fillRuns(runs) {
  const list = Array.isArray(runs) ? runs : (runs && Array.isArray(runs.runs) ? runs.runs : []);
  const ids = list.map((r) => (typeof r === 'string' ? r : r && r.run_id)).filter((x) => typeof x === 'string');
  for (const sel of [$('#replayRun'), $('#bbRun')]) {
    const cur = sel.value;
    sel.replaceChildren(...(ids.length ? ids : ['']).map((id) => el('option', { value: id, selected: id === cur }, id || 'no recorded runs')));
  }
}

// ------------------------------------------------------------------ keyboard
function typing(t) {
  if (!t) return false;
  const tag = t.tagName;
  return tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA' || t.isContentEditable;
}

function initKeys() {
  document.addEventListener('keydown', (e) => {
    // Space = E-STOP, always, even inside inputs and dialogs (contract §5.13).
    if (e.code === 'Space' || e.key === ' ') {
      e.preventDefault();
      e.stopPropagation();
      if (!e.repeat) dispatch('estop', $('#estopBtn'));
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (typing(e.target)) return;
    if (document.querySelector('dialog[open]')) return;
    const k = e.key;
    if (k === 'R' && e.shiftKey) { e.preventDefault(); dispatch('scenario-reset', document.querySelector('[data-action="scenario-reset"]')); return; }
    if (/^[1-9]$/.test(k)) {
      const cams = $$('#cameraBar [data-action^="camera:"]');
      const b = cams[Number(k) - 1];
      if (b) { e.preventDefault(); dispatch(b.dataset.action, b); }
      return;
    }
    const map = { x: 'overlay:xray', s: 'split-toggle', g: 'overlay:ghost', z: 'overlay:zones' };
    const lk = k.toLowerCase();
    if (map[lk] && !e.shiftKey) {
      const b = document.querySelector(`[data-action="${map[lk]}"]`);
      e.preventDefault();
      dispatch(map[lk], b);
      return;
    }
    if (k === '?') { e.preventDefault(); $('#helpDlg').showModal(); return; }
    if (lk === 'p') { e.preventDefault(); emit('pause-toggle'); return; }
    if (lk === 'a') { e.preventDefault(); emit('ack-all'); return; }
    if (lk === 't') { e.preventDefault(); emit('theme-cycle'); }
  }, true);
  // A focused button activates on Space keyup; the keydown above already sent E-STOP, so swallow it.
  document.addEventListener('keyup', (e) => {
    if (e.code === 'Space' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); }
  }, true);
}

export function initControls() {
  document.addEventListener('click', (e) => {
    const b = e.target.closest('[data-action]');
    if (!b || b.disabled) return;
    const a = b.dataset.action;
    if (a === 'estop-reset') return;           // press-and-hold only
    e.preventDefault();
    dispatch(a, b);
  });
  initHold();
  initKeys();
  $('#helpBtn').addEventListener('click', () => $('#helpDlg').showModal());
  syncRecord();
}
