// Right column: N-joint margin bars, task-space safety, QNX counters, policy latency histogram.

import { $, el, setText, setAttr, toggleClass, fitCanvas, cssVar } from '../lib/dom.js';
import { isNum, num, int, si, us, ago, str } from '../lib/fmt.js';
import { store, jointNames, limitsFor, nJoints } from '../store.js';

let marginKey = '';
let bars = [];

export function renderMargins(stale) {
  const n = nJoints();
  const names = jointNames();
  const key = `${n}:${store.epoch}`;
  const host = $('#marginBars');
  if (key !== marginKey) {
    marginKey = key;
    bars = names.map((nm, j) => {
      const keepLo = el('span', { class: 'mbar-keep lo' });
      const keepHi = el('span', { class: 'mbar-keep hi' });
      const mark = el('span', { class: 'mbar-mark nodata' });
      const track = el('div', { class: 'mbar-track' }, keepLo, keepHi, el('span', { class: 'mbar-zero' }), mark);
      const val = el('span', { class: 'mbar-val' }, '—');
      const row = el('div', { class: 'mbar live-dim', role: 'meter', 'aria-label': `${nm} distance to software limit`,
        'aria-valuemin': '0', 'aria-valuemax': '100' }, el('span', { class: 'mbar-name' }, `J${j + 1}`), track, val);
      row.title = nm;
      return { row, mark, val, keepLo, keepHi, j };
    });
    host.replaceChildren(...(bars.length ? bars.map((b) => b.row) : [el('p', { class: 'empty' }, 'Waiting for the robot manifest and joint telemetry …')]));
  }
  const t = store.telem;
  const q = t && t.P && Array.isArray(t.P.q) ? t.P.q : [];
  const h = t && t.qnx && Array.isArray(t.qnx.h) ? t.qnx.h : [];
  const clamp = t && t.qnx && Array.isArray(t.qnx.clamp) ? t.qnx.clamp : [];
  for (const b of bars) {
    const L = limitsFor(b.j);
    const qj = q[b.j];
    const span = isNum(L.qMin) && isNum(L.qMax) ? L.qMax - L.qMin : null;
    if (span && span > 0) {
      const kp = Math.min(45, (L.delta / span) * 100);
      b.keepLo.style.width = `${kp}%`;
      b.keepHi.style.width = `${kp}%`;
    }
    const ok = !stale && isNum(qj) && span;
    toggleClass(b.mark, 'nodata', !ok);
    toggleClass(b.row, 'clamped', !stale && !!clamp[b.j]);
    if (!ok) {
      setText(b.val, stale ? 'no data' : '—');
      b.row.removeAttribute('aria-valuenow');
      setAttr(b.row, 'aria-valuetext', 'no data');
      continue;
    }
    const pos = Math.max(0, Math.min(1, (qj - L.qMin) / span));
    b.mark.style.left = `${(pos * 100).toFixed(2)}%`;
    const dist = Math.min(qj - L.qMin, L.qMax - qj);           // rad to nearest software limit
    const pct = Math.max(0, Math.min(100, (dist / (span / 2)) * 100));
    toggleClass(b.mark, 'crit', dist <= L.delta);
    toggleClass(b.mark, 'warn', dist > L.delta && dist <= 3 * L.delta);
    const hj = h[b.j];
    setText(b.val, `${num(dist, 2)} rad${isNum(hj) ? ' · h ' + num(hj, 2) : ''}`);
    setAttr(b.row, 'aria-valuenow', pct.toFixed(0));
    setAttr(b.row, 'aria-valuetext', `${num(dist, 2)} rad from the nearest limit${clamp[b.j] ? ', clamped' : ''}`);
  }
}

// ------------------------------------------------------------------ task safety
let taskBuilt = false;
const tm = {};
const TASK = [
  ['force', 'probe force (P)', 'N'], ['uforce', 'probe force (no shield)', 'N'],
  ['staff', 'nurse separation', 'm'], ['head', 'head separation', 'm'],
  ['speed', 'SSM speed scale', ''], ['ood', 'policy OOD score', ''],
  ['age', 'policy age', 'ms'], ['stop', 'stop category', ''],
];

export function renderTask(stale) {
  if (!taskBuilt) {
    taskBuilt = true;
    $('#taskGrid').replaceChildren(...TASK.map(([k, label]) => {
      const v = el('span', { class: 'tv' }, '—');
      const bar = el('i');
      tm[k] = { v, bar };
      return el('div', { class: 'tmetric live-dim' }, el('span', { class: 'tl' }, label), v, el('span', { class: 'tbar' }, bar));
    }));
  }
  const t = stale ? null : store.telem;
  const q = (t && t.qnx) || {};
  const P = (t && t.P) || {};
  const U = (t && t.U) || {};
  const b = (t && t.brain) || {};
  const fl = isNum(q.force_limit_n) ? q.force_limit_n : null;
  set('force', P.probe_force_n, 1, ' N', fl, fl ? `limit ${num(fl, 0)} N` : null);
  set('uforce', U.probe_force_n, 1, ' N', fl);
  setSep('staff', isNum(P.min_staff_sep_m) ? P.min_staff_sep_m : q.h_min_staff_m);
  setSep('head', isNum(P.min_head_sep_m) ? P.min_head_sep_m : q.h_min_head_m);
  const ss = q.speed_scale;
  setText(tm.speed.v, isNum(ss) ? `${(ss * 100).toFixed(0)} %` : '—');
  bar(tm.speed.bar, isNum(ss) ? ss : 0, isNum(ss) && ss < 0.05 ? 'crit' : isNum(ss) && ss < 1 ? 'warn' : '');
  setText(tm.ood.v, num(b.ood_score, 2));
  setText(tm.age.v, isNum(b.age_ms) ? `${num(b.age_ms, 1)} ms` : '—');
  toggleClass(tm.age.v, 'crit', isNum(b.age_ms) && b.age_ms > 25);
  setText(tm.stop.v, str(q.stop_cat, 16));
  setText($('#taskAge'), stale ? 'not live' : t ? `seq ${int(t.seq)}` : '—');

  function set(k, v, d, unit, limit, title) {
    setText(tm[k].v, isNum(v) ? num(v, d) + unit : '—');
    const frac = isNum(v) && limit ? v / limit : 0;
    bar(tm[k].bar, Math.min(1, frac), frac > 1 ? 'crit' : frac > 0.8 ? 'warn' : '');
    toggleClass(tm[k].v, 'crit', frac > 1);
    if (title) tm[k].v.title = title;
  }
  function setSep(k, v) {
    setText(tm[k].v, isNum(v) ? (v > 9 ? '> 9 m' : `${num(v, 2)} m`) : '—');
    const frac = isNum(v) ? Math.max(0, Math.min(1, v / 1.5)) : 0;
    bar(tm[k].bar, frac, isNum(v) && v < 0.1 ? 'crit' : isNum(v) && v < 0.5 ? 'warn' : '');
    toggleClass(tm[k].v, 'crit', isNum(v) && v < 0.05);
    toggleClass(tm[k].v, 'warn', isNum(v) && v >= 0.05 && v < 0.5);
  }
  function bar(node, frac, cls) {
    node.style.width = `${(Math.max(0, Math.min(1, frac)) * 100).toFixed(1)}%`;
    node.className = cls || '';
  }
}

// ------------------------------------------------------------------ counters
const TILES = [
  ['deadline_misses', 'deadline misses', 'Ticks later than 0.5 ms past the period (target counter)'],
  ['max_jitter_us', 'max jitter', 'Largest tick lateness measured on the target'],
  ['failover_count', 'failovers', 'PRIMARY→SHADOW promotions'],
  ['lockstep', 'lockstep mismatch', 'Standby re-runs the filter on the same input; mismatches of checks'],
  ['rejects', 'packets rejected', 'Sum of all receive-rule rejects; hover for the breakdown'],
  ['clamp_events', 'clamp episodes', 'Entries into CBF_CLAMPED'],
  ['watchdog_events', 'watchdog trips', 'Entries into WATCHDOG'],
  ['policy_faults', 'policy faults', 'Entries into POLICY_FAULT'],
  ['estop_events', 'E-STOPs', 'E-STOP latches'],
  ['limit_violations', 'limit violations', 'Target-side software-limit violations'],
  ['reply_ratio', 'reply ratio', 'Plant steps answered by a SAFE_CMD (host link counter)'],
  ['drive_fallback_ticks', 'drive fallback', 'Plant ticks the drive ran without a fresh SAFE_CMD (host link counter)'],
];
const tiles = {};

export function renderTiles(nowPerf) {
  const host = $('#tiles');
  if (!host.children.length) {
    host.replaceChildren(...TILES.map(([k, label, tip]) => {
      const v = el('div', { class: 'tv' }, '—');
      tiles[k] = v;
      return el('div', { class: 'tile live-dim', title: tip }, v, el('div', { class: 'tl' }, label));
    }));
  }
  const s = store.status;
  const c = (s && s.counters) || {};
  const age = store.statusAt ? nowPerf - store.statusAt : null;
  const stale = age === null || age > 1500 || !!(s && s.error);
  const ageNode = $('#statusAge');
  setText(ageNode, s ? (s.error ? `status error: ${str(s.error, 40)}` : `status ${ago(age)} old${stale ? ' · STALE' : ''}`) : 'status — (none yet)');
  toggleClass(ageNode, 'stale-tag', stale);
  const put = (k, text, title, cls) => {
    setText(tiles[k], text);
    if (title) tiles[k].title = title;
    tiles[k].className = 'tv' + (cls ? ' ' + cls : '') + (stale && k !== 'reply_ratio' && k !== 'drive_fallback_ticks' ? ' stale-tag' : '');
  };
  for (const k of ['deadline_misses', 'failover_count', 'clamp_events', 'watchdog_events', 'policy_faults', 'estop_events', 'limit_violations']) {
    const v = c[k];
    const bad = (k === 'deadline_misses' || k === 'limit_violations') && isNum(v) && v > 0;
    put(k, si(v), isNum(v) ? int(v) : null, bad ? 'bad' : (k === 'deadline_misses' || k === 'limit_violations') && v === 0 ? 'good' : '');
  }
  put('max_jitter_us', us(c.max_jitter_us));
  const lm = c.lockstep_mismatch, lc = c.lockstep_checks;
  put('lockstep', isNum(lm) ? `${si(lm)} / ${si(lc)}` : '—', isNum(lc) ? `${int(lm)} mismatches of ${int(lc)} checks (since target start or RESET_COUNTERS)` : null, isNum(lm) && lm > 0 ? 'bad' : '');
  const rj = (s && s.rejects) || {};
  const total = Object.values(rj).reduce((a, v) => a + (isNum(v) ? v : 0), 0);
  const breakdown = Object.entries(rj).filter(([, v]) => isNum(v) && v > 0).map(([k, v]) => `${k}: ${int(v)}`).join('\n');
  put('rejects', s && s.rejects ? si(total) : '—', breakdown || 'no rejects');
  const link = store.telem && store.telem.link;
  put('reply_ratio', link && isNum(link.reply_ratio) ? `${(link.reply_ratio * 100).toFixed(1)}%` : '—', link ? `${int(link.replies)} replies of ${int(link.steps)} steps` : null,
    link && isNum(link.reply_ratio) && link.reply_ratio < 0.95 ? 'bad' : '');
  put('drive_fallback_ticks', link ? si(link.drive_fallback_ticks) : '—', link ? `host stalls > 20 ms: ${int(link.host_stalls_20ms)}` : null,
    link && isNum(link.drive_fallback_ticks) && link.drive_fallback_ticks > 0 ? 'bad' : '');
}

// ------------------------------------------------------------------ latency histogram
let latCache = null;
export function renderBrain() {
  const b = store.brain;
  const tb = store.telem && store.telem.brain;
  const model = (b && b.model) || (tb && tb.model);
  const device = b && b.device;
  setText($('#brainModel'), model ? `${str(model, 30)}${device ? ' · ' + str(device, 16) : ''}${tb && tb.scripted ? ' · SCRIPTED' : ''}` : 'no policy telemetry');
  const kv = $('#brainKv');
  const items = [
    ['p50', us(b ? b.p50_us : tb && tb.p50_us)], ['p99', us(b ? b.p99_us : tb && tb.p99_us)], ['max', us(b && b.max_us)],
    ['n', b && isNum(b.n) ? si(b.n) : '—'], ['switch', b && isNum(b.switch_ms_last) ? `${num(b.switch_ms_last, 1)} ms` : '—'],
    ['active', b && b.active_pid ? `pid ${b.active_pid}` : '—'], ['standby', b && b.standby_pid ? `pid ${b.standby_pid}` : 'none'],
  ];
  const keyStr = items.map((x) => x.join('=')).join('|');
  if (kv.dataset.key !== keyStr) {
    kv.dataset.key = keyStr;
    kv.replaceChildren(...items.map(([k, v]) => el('span', {}, `${k} `, el('b', {}, v))));
  }
  const cv = $('#latencyHist');
  const fit = fitCanvas(cv, latCache);
  latCache = fit;
  const { ctx, w, h } = fit;
  ctx.clearRect(0, 0, w, h);
  const hist = b && b.hist;
  const edges = hist && Array.isArray(hist.edges_us) ? hist.edges_us : null;
  let counts = hist && Array.isArray(hist.counts) ? hist.counts : null;
  // Integrator: brain-serve's histogram has under/overflow bins (counts = edges + 1, see its "note"); fold them
  // into the first/last real bin so the plot shows them instead of "no histogram".
  if (edges && counts && counts.length === edges.length + 1 && edges.length >= 2) {
    const c = counts.slice(1, -1);
    c[0] += counts[0];
    c[c.length - 1] += counts[counts.length - 1];
    counts = c;
  }
  ctx.font = '10px ui-monospace, monospace';
  if (!edges || !counts || !counts.length || edges.length < counts.length + 1) {
    ctx.fillStyle = cssVar('--text-3');
    ctx.textBaseline = 'middle';
    ctx.fillText(b ? 'no histogram in brain stats' : 'no brain stats (policy not running or not reported)', 6, h / 2);
    cv.setAttribute('aria-label', 'Policy latency histogram: no data');
    return;
  }
  const maxC = Math.max(1, ...counts.filter(isNum));
  const padB = 14, padL = 4;
  const bw = (w - padL * 2) / counts.length;
  const watchdogUs = 25000;
  for (let i = 0; i < counts.length; i++) {
    const c = isNum(counts[i]) ? counts[i] : 0;
    const bh = c ? Math.max(1, Math.sqrt(c / maxC) * (h - padB - 4)) : 0;      // sqrt scale shows the tail
    ctx.fillStyle = edges[i] >= watchdogUs ? cssVar('--crit-bright') : edges[i] >= 2000 ? cssVar('--warn') : cssVar('--info');
    ctx.fillRect(padL + i * bw + 0.5, h - padB - bh, Math.max(1, bw - 1), bh);
  }
  ctx.fillStyle = cssVar('--text-3');
  ctx.textBaseline = 'bottom';
  ctx.textAlign = 'left';
  ctx.fillText(us(edges[0]), padL, h);
  ctx.textAlign = 'right';
  ctx.fillText(us(edges[edges.length - 1]), w - padL, h);
  ctx.textAlign = 'center';
  ctx.fillText('inference latency (√count)', w / 2, h);
  ctx.textAlign = 'left';
  const total = counts.reduce((a, v) => a + (isNum(v) ? v : 0), 0);
  cv.setAttribute('aria-label', `Policy latency histogram over ${total} inferences, p50 ${us(b.p50_us)}, p99 ${us(b.p99_us)}, max ${us(b.max_us)}`);
}
