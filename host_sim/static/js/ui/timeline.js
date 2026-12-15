// Swimlane timeline (UI1-14): STATE, ROLE, FAULTS and EVENTS over the last 60 s of sim time,
// built only from received telemetry and events. Hover shows what was happening at that instant.

import { $, fitCanvas, cssVar } from '../lib/dom.js';
import { isNum, num, STATE_TEXT } from '../lib/fmt.js';
import { store } from '../store.js';
import { on } from '../lib/bus.js';

const WIN = 60;
let cache = null;
let events = [];
let hoverX = null;
let lastDraw = 0;

const STATE_VAR = {
  NOMINAL: '--good', CBF_CLAMPED: '--warn', HUMAN_SLOW: '--warn', RECOVERY: '--info', FAILOVER: '--serious',
  WATCHDOG: '--serious', PROTECTIVE_STOP: '--serious', INIT: '--axis',
};

export function initTimeline() {
  const cv = $('#timeline');
  cv.addEventListener('pointermove', (e) => { hoverX = e.clientX - cv.getBoundingClientRect().left; });
  cv.addEventListener('pointerleave', () => { hoverX = null; });
  on('event', (ev) => {
    if (!ev || !isNum(ev.sim_t)) return;
    events.push({ t: ev.sim_t, sev: ev.severity, kind: String(ev.kind || '') });
    if (events.length > 1500) events.splice(0, 500);
  });
  on('session', () => { events = []; });
}

export function drawTimeline(now) {
  if (document.hidden || now - lastDraw < 66) return;
  lastDraw = now;
  const cv = $('#timeline');
  const fit = fitCanvas(cv, cache);
  cache = fit;
  const { ctx, w, h } = fit;
  ctx.clearRect(0, 0, w, h);
  const hist = store.hist;
  const lanes = ['STATE', 'ROLE', 'FAULTS', 'EVENTS'];
  const padL = 52, padR = 8, padT = 2, padB = 12;
  const lh = (h - padT - padB) / lanes.length;
  const pw = w - padL - padR;
  const tEnd = store.paused && isNum(store.pausedAt) ? store.pausedAt : (hist.length ? hist[hist.length - 1].t : 0);
  const tStart = tEnd - WIN;
  const X = (t) => padL + ((t - tStart) / WIN) * pw;
  ctx.font = '10px system-ui, sans-serif';
  ctx.textBaseline = 'middle';
  lanes.forEach((name, i) => {
    ctx.fillStyle = cssVar('--text-3');
    ctx.fillText(name, 4, padT + lh * i + lh / 2);
    ctx.fillStyle = cssVar('--surface-2');
    ctx.fillRect(padL, padT + lh * i + 1, pw, lh - 2);
  });
  let i0 = hist.length;
  while (i0 > 0 && hist[i0 - 1].t >= tStart) i0--;
  // state + role segments (a gap > 0.5 s in telemetry is drawn as a hatched no-data span)
  for (let i = Math.max(i0, 0); i < hist.length; i++) {
    const a = hist[i];
    const b = hist[i + 1];
    const t1 = b ? b.t : tEnd;
    const gap = b && b.t - a.t > 0.5;
    const x0 = X(Math.max(a.t, tStart)), x1 = X(gap ? a.t + 0.05 : t1);
    if (x1 <= x0) continue;
    ctx.fillStyle = stateColor(a.state);
    ctx.fillRect(x0, padT + 1, x1 - x0 + 0.5, lh - 2);
    ctx.fillStyle = a.role === 'SHADOW' ? cssVar('--serious') : a.role === 'PRIMARY' ? cssVar('--axis') : cssVar('--crit-bright');
    ctx.fillRect(x0, padT + lh + 1, x1 - x0 + 0.5, lh - 2);
    if (a.faults.length) {
      ctx.fillStyle = cssVar('--crit-bright');
      ctx.globalAlpha = 0.75;
      ctx.fillRect(x0, padT + lh * 2 + 1, x1 - x0 + 0.5, lh - 2);
      ctx.globalAlpha = 1;
    }
  }
  // fault names at segment starts
  ctx.fillStyle = cssVar('--text');
  let prevKey = '';
  let freeX = 0;                       // labels never overlap: skip one that would start inside the previous
  for (let i = i0; i < hist.length; i++) {
    const k = hist[i].faults.join(',');
    const x = X(hist[i].t) + 3;
    if (k && k !== prevKey && x >= freeX) {
      const label = k.slice(0, 40);
      ctx.fillText(label, x, padT + lh * 2.5);
      freeX = x + ctx.measureText(label).width + 6;
    }
    prevKey = k;
  }
  // events
  for (const ev of events) {
    if (ev.t < tStart || ev.t > tEnd) continue;
    const x = X(ev.t);
    ctx.fillStyle = ev.sev === 'critical' ? cssVar('--crit-bright') : ev.sev === 'warn' ? cssVar('--warn') : cssVar('--info');
    ctx.fillRect(x - 1, padT + lh * 3 + 2, 2, lh - 4);
  }
  // axis
  ctx.fillStyle = cssVar('--text-3');
  ctx.textBaseline = 'bottom';
  ctx.textAlign = 'center';
  for (let s = 0; s <= WIN; s += 10) ctx.fillText(s ? `-${s}s` : 'now', X(tEnd - s), h);
  ctx.textAlign = 'left';
  // hover
  if (hoverX !== null && hoverX > padL && hist.length) {
    const t = tStart + ((hoverX - padL) / pw) * WIN;
    let best = null;
    for (let i = i0; i < hist.length; i++) if (hist[i].t <= t) best = hist[i];
    ctx.strokeStyle = cssVar('--text');
    ctx.beginPath(); ctx.moveTo(hoverX, padT); ctx.lineTo(hoverX, h - padB); ctx.stroke();
    if (best) {
      const near = events.filter((e) => Math.abs(e.t - t) < WIN / 120).map((e) => e.kind).slice(0, 3).join(', ');
      const text = `${num(best.t, 1)} s · ${STATE_TEXT[best.state] || best.state || '—'} · ${best.role || '—'}${best.faults.length ? ' · ' + best.faults.join(',') : ''}${near ? ' · ' + near : ''}`;
      const tw = ctx.measureText(text).width + 8;
      const bx = Math.min(hoverX + 6, w - tw - 2);
      ctx.fillStyle = cssVar('--surface');
      ctx.fillRect(bx, padT, tw, 14);
      ctx.fillStyle = cssVar('--text');
      ctx.textBaseline = 'top';
      ctx.fillText(text, bx + 4, padT + 2);
    }
  }
}

function stateColor(s) {
  const v = STATE_VAR[s];
  return v ? cssVar(v) : cssVar('--crit-bright');
}

export function timelineSummary() {
  const h = store.hist;
  if (!h.length) return;
  const seen = new Set(h.filter((e) => e.t >= h[h.length - 1].t - WIN).map((e) => e.state));
  $('#timeline').setAttribute('aria-label', `Timeline, last ${WIN} s: states ${[...seen].join(', ')}`);
}
