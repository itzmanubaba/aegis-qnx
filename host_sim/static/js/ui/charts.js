// Per-joint small-multiple charts of the protected twin, drawn in the shared rAF loop.
// τ mode: AI request (dashed) vs applied by the shield (solid), ±τmax band, the clamped-away
// area shaded only where the target reports a clamp bit (UI1-02), event markers, off-scale chevrons.
// q̇ mode: protected q̇ vs ±q̇max.

import { $, $$, el, fitCanvas, cssVar } from '../lib/dom.js';
import { isNum, num } from '../lib/fmt.js';
import { store, jointNames, limitsFor, nJoints } from '../store.js';
import { on } from '../lib/bus.js';

let win = 30;
let mode = 'tau';
let charts = [];
let builtFor = '';
let hover = null;          // {idx, x}
let events = [];           // [{t, sev, kind}] for markers
let colors = null;
let lastDraw = 0;

export function initCharts() {
  for (const b of $$('[data-window]')) {
    b.addEventListener('click', () => {
      win = Number(b.dataset.window);
      for (const o of $$('[data-window]')) o.setAttribute('aria-pressed', String(o === b));
    });
  }
  const tau = $('#chartTau');
  const dq = $('#chartDq');
  tau.addEventListener('click', () => setMode('tau'));
  dq.addEventListener('click', () => setMode('dq'));
  function setMode(m) {
    mode = m;
    tau.setAttribute('aria-pressed', String(m === 'tau'));
    dq.setAttribute('aria-pressed', String(m === 'dq'));
  }
  const pause = $('#pauseBtn');
  const toggle = () => {
    store.paused = !store.paused;
    store.pausedAt = store.paused ? store.lastSimT : null;
    pause.setAttribute('aria-pressed', String(store.paused));
    pause.textContent = store.paused ? 'resume' : 'pause';
  };
  pause.addEventListener('click', toggle);
  on('pause-toggle', toggle);
  on('theme', () => { colors = null; });
  on('event', (ev) => {
    if (!ev || !isNum(ev.sim_t)) return;
    const k = ev.kind;
    if (k === 'fault_start' || k === 'role_change' || k === 'estop_latch' || ev.severity === 'critical') {
      events.push({ t: ev.sim_t, sev: ev.severity, kind: k });
      if (events.length > 400) events.splice(0, 100);
    }
  });
  on('session', () => { events = []; });
}

function palette() {
  if (!colors) {
    colors = {
      ai: cssVar('--ai'), applied: cssVar('--applied'), grid: cssVar('--grid'), axis: cssVar('--axis'),
      text: cssVar('--text-2'), text3: cssVar('--text-3'), warn: cssVar('--warn'), crit: cssVar('--crit-bright'),
      info: cssVar('--info'), good: cssVar('--good'), surface: cssVar('--surface'),
    };
  }
  return colors;
}

function build() {
  const n = nJoints();
  const names = jointNames();
  const key = `${n}:${names.join(',')}:${store.epoch}`;
  if (key === builtFor) return;
  builtFor = key;
  const host = $('#charts');
  charts = [];
  if (!n) {
    host.replaceChildren(el('p', { class: 'empty' }, 'Waiting for joint telemetry …'));
    return;
  }
  const cols = n <= 4 ? n : Math.ceil(n / 2);
  host.style.setProperty('--chart-cols', String(cols));
  host.replaceChildren(...names.map((nm, j) => {
    const c = el('canvas', { role: 'img', 'aria-label': `Joint ${nm} torque chart` });
    const box = el('div', { class: 'chart live-dim' }, c);
    c.addEventListener('pointermove', (e) => { const r = c.getBoundingClientRect(); hover = { idx: j, x: e.clientX - r.left }; });
    c.addEventListener('pointerleave', () => { hover = null; });
    charts.push({ canvas: c, cache: null, j, name: nm });
    return box;
  }));
}

export function drawCharts(now) {
  if (document.hidden) return;
  if (now - lastDraw < 33) return;          // ≤ 30 fps is plenty for 30 Hz telemetry
  lastDraw = now;
  build();
  const h = store.hist;
  if (!charts.length) return;
  const tEnd = store.paused && isNum(store.pausedAt) ? store.pausedAt : (h.length ? h[h.length - 1].t : 0);
  const tStart = tEnd - win;
  let i0 = h.length;
  while (i0 > 0 && h[i0 - 1].t >= tStart) i0--;
  const P = palette();
  for (const ch of charts) drawOne(ch, h, i0, tStart, tEnd, P);
}

function drawOne(ch, h, i0, tStart, tEnd, P) {
  const fit = fitCanvas(ch.canvas, ch.cache);
  ch.cache = fit;
  const { ctx, w, h: H } = fit;
  ctx.clearRect(0, 0, w, H);
  const j = ch.j;
  const lim = limitsFor(j);
  const padL = 30, padR = 6, padT = 14, padB = 14;
  const pw = w - padL - padR, ph = H - padT - padB;
  if (pw < 10 || ph < 10) return;
  const bound = mode === 'tau' ? lim.tauMax : lim.dqMax;
  // y range: ±1.4·bound, widened to the data but capped so a spike cannot flatten everything
  let ymax = isNum(bound) ? bound * 1.4 : 1;
  for (let i = i0; i < h.length; i++) {
    const a = mode === 'tau' ? [h[i].tau_ai[j], h[i].tau_safe[j]] : [h[i].dq[j]];
    for (const v of a) if (isNum(v) && Math.abs(v) > ymax) ymax = Math.abs(v);
  }
  if (isNum(bound)) ymax = Math.min(ymax * 1.05, bound * 3);
  const X = (t) => padL + ((t - tStart) / (tEnd - tStart || 1)) * pw;
  const Y = (v) => padT + ph / 2 - (Math.max(-ymax, Math.min(ymax, v)) / ymax) * (ph / 2);

  // band ±bound
  if (isNum(bound)) {
    ctx.fillStyle = 'rgba(79,195,217,0.06)';
    ctx.fillRect(padL, Y(bound), pw, Y(-bound) - Y(bound));
    ctx.strokeStyle = P.axis;
    ctx.setLineDash([2, 3]);
    ctx.lineWidth = 1;
    for (const v of [bound, -bound]) { ctx.beginPath(); ctx.moveTo(padL, Y(v)); ctx.lineTo(padL + pw, Y(v)); ctx.stroke(); }
    ctx.setLineDash([]);
  }
  // grid + zero
  ctx.strokeStyle = P.grid;
  ctx.beginPath();
  const step = win <= 6 ? 1 : win <= 30 ? 5 : 20;
  for (let s = 0; s <= win; s += step) { const x = X(tEnd - s); ctx.moveTo(x, padT); ctx.lineTo(x, padT + ph); }
  ctx.stroke();
  ctx.strokeStyle = P.axis;
  ctx.beginPath(); ctx.moveTo(padL, Y(0)); ctx.lineTo(padL + pw, Y(0)); ctx.stroke();

  // event markers
  for (const ev of events) {
    if (ev.t < tStart || ev.t > tEnd) continue;
    ctx.strokeStyle = ev.sev === 'critical' ? P.crit : P.info;
    ctx.globalAlpha = 0.6;
    ctx.beginPath(); ctx.moveTo(X(ev.t), padT); ctx.lineTo(X(ev.t), padT + ph); ctx.stroke();
    ctx.globalAlpha = 1;
  }

  if (mode === 'tau') {
    // clamped-away area where the target's clamp flag is set
    ctx.fillStyle = 'rgba(242,178,51,0.32)';
    for (let i = Math.max(i0, 1); i < h.length; i++) {
      const a = h[i - 1], b = h[i];
      if (!b.clamp[j]) continue;
      const va = a.tau_ai[j], vs = a.tau_safe[j], vb = b.tau_ai[j], vsb = b.tau_safe[j];
      if (![va, vs, vb, vsb].every(isNum)) continue;
      ctx.beginPath();
      ctx.moveTo(X(a.t), Y(va)); ctx.lineTo(X(b.t), Y(vb)); ctx.lineTo(X(b.t), Y(vsb)); ctx.lineTo(X(a.t), Y(vs));
      ctx.closePath(); ctx.fill();
    }
    line(ctx, h, i0, X, Y, (e) => e.tau_ai[j], P.ai, [5, 3]);
    line(ctx, h, i0, X, Y, (e) => e.tau_safe[j], P.applied, null, 1.8);
  } else {
    line(ctx, h, i0, X, Y, (e) => e.dq[j], P.applied, null, 1.8);
  }

  // off-scale chevrons at the right edge
  const lastE = h[h.length - 1];
  if (lastE) {
    const vals = mode === 'tau' ? [lastE.tau_ai[j], lastE.tau_safe[j]] : [lastE.dq[j]];
    ctx.fillStyle = P.crit;
    for (const v of vals) {
      if (!isNum(v) || Math.abs(v) <= ymax) continue;
      const y = v > 0 ? padT + 2 : padT + ph - 2;
      ctx.beginPath(); ctx.moveTo(padL + pw - 10, y + (v > 0 ? 6 : -6)); ctx.lineTo(padL + pw - 5, y); ctx.lineTo(padL + pw, y + (v > 0 ? 6 : -6)); ctx.fill();
    }
  }

  // labels
  ctx.fillStyle = P.text;
  ctx.font = '600 10.5px system-ui, sans-serif';
  ctx.textBaseline = 'top';
  ctx.fillText(ch.name, padL + 3, 1);
  ctx.font = '10px ui-monospace, monospace';
  ctx.fillStyle = P.text3;
  ctx.textBaseline = 'middle';
  ctx.textAlign = 'right';
  if (isNum(bound)) {
    ctx.fillText(num(bound, bound >= 10 ? 0 : 1), padL - 3, Y(bound));
    ctx.fillText(num(-bound, bound >= 10 ? 0 : 1), padL - 3, Y(-bound));
  }
  ctx.fillText('0', padL - 3, Y(0));
  ctx.textAlign = 'center';
  ctx.textBaseline = 'bottom';
  ctx.fillText(`-${win}s`, padL + 10, H);
  ctx.fillText('now', padL + pw - 10, H);
  // current value readout (fixed position, no collisions with band labels)
  ctx.textAlign = 'right';
  ctx.textBaseline = 'top';
  const cur = lastE ? (mode === 'tau' ? lastE.tau_safe[j] : lastE.dq[j]) : null;
  const unit = mode === 'tau' ? 'Nm' : 'rad/s';
  ctx.fillStyle = lastE && lastE.clamp[j] && mode === 'tau' ? P.warn : P.text;
  ctx.font = '600 10.5px ui-monospace, monospace';
  ctx.fillText(`${lastE && lastE.clamp[j] && mode === 'tau' ? '◆ ' : ''}${num(cur, 1)} ${unit}`, w - padR, 1);
  ctx.textAlign = 'left';

  // hover crosshair + values
  if (hover && hover.idx === j && hover.x >= padL && hover.x <= padL + pw) {
    const t = tStart + ((hover.x - padL) / pw) * (tEnd - tStart);
    let best = null, bd = Infinity;
    for (let i = i0; i < h.length; i++) { const d = Math.abs(h[i].t - t); if (d < bd) { bd = d; best = h[i]; } }
    if (best) {
      const x = X(best.t);
      ctx.strokeStyle = P.text3;
      ctx.beginPath(); ctx.moveTo(x, padT); ctx.lineTo(x, padT + ph); ctx.stroke();
      const lines = mode === 'tau'
        ? [`t ${num(best.t, 2)} s`, `AI ${num(best.tau_ai[j], 2)} Nm`, `applied ${num(best.tau_safe[j], 2)} Nm`, `state ${best.state || '—'}`]
        : [`t ${num(best.t, 2)} s`, `q̇ ${num(best.dq[j], 3)} rad/s`, `state ${best.state || '—'}`];
      const bw = 118, bh = lines.length * 12 + 6;
      const bx = Math.min(Math.max(padL, x + 6), w - bw - 2);
      const by = padT + 2;
      ctx.fillStyle = P.surface;
      ctx.globalAlpha = 0.92;
      ctx.fillRect(bx, by, bw, bh);
      ctx.globalAlpha = 1;
      ctx.fillStyle = P.text;
      ctx.font = '10px ui-monospace, monospace';
      ctx.textBaseline = 'top';
      lines.forEach((s, k) => ctx.fillText(s, bx + 4, by + 3 + k * 12));
    }
  }
}

function line(ctx, h, i0, X, Y, get, color, dash, width = 1.3) {
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.setLineDash(dash || []);
  ctx.beginPath();
  let pen = false;
  for (let i = i0; i < h.length; i++) {
    const v = get(h[i]);
    if (!isNum(v)) { pen = false; continue; }
    const x = X(h[i].t), y = Y(v);
    if (pen) ctx.lineTo(x, y); else { ctx.moveTo(x, y); pen = true; }
  }
  ctx.stroke();
  ctx.setLineDash([]);
  ctx.lineWidth = 1;
}

/** Text alternative for screen readers, refreshed about once per second. */
export function chartsSummary() {
  const last = store.hist[store.hist.length - 1];
  if (!last) return;
  for (const ch of charts) {
    const j = ch.j;
    ch.canvas.setAttribute('aria-label', `Joint ${ch.name}: AI requests ${num(last.tau_ai[j], 1)} Nm, shield applies ${num(last.tau_safe[j], 1)} Nm, velocity ${num(last.dq[j], 2)} rad/s${last.clamp[j] ? ', clamped' : ''}`);
  }
}
