// World view. Mounts render-3d's scene (contract §5.13) into #scene3d and feeds it frames; if
// the module is missing or throws Scene3DUnavailable, shows #scene2d: a 2D side view (x–z) drawn
// from the streamed body poses only (no client-side kinematics), labelled "3D unavailable".
// Optional PiP: MuJoCo native render snapshot (render-native, GPU 1) when the server offers it.

import { $, $$, el, setText, fitCanvas, cssVar, toggleClass } from '../lib/dom.js';
import { isNum, num, str } from '../lib/fmt.js';
import { on } from '../lib/bus.js';
import { store } from '../store.js';

let handle = null;
let mode = 'loading';        // '3d' | '2d' | 'loading'
let split = true;
const overlays = { envelopes: true, zones: true, ghost: true, forces: true, xray: false, labels: true, trails: false };
let quality = 'high';
let cache2d = null;
let bounds = null;
let boundsAt = 0;
let snapTimer = null;
let lastDraw = 0;

function q() {
  const p = new URLSearchParams(location.search).get('quality');
  return ['low', 'medium', 'high'].includes(p) ? p : 'high';
}

// Integrator: the server's label catalogue also carries templates ("REPLAY of run {run_id} · {speed}x",
// "INJECTED: ", "SYNTHETIC VOICE") that the 3D overlay printed verbatim as if they were live labels. The overlay
// renders REPLAY/INJECTED itself from live state, so pass only the standing §1.6 labels, once each.
const TEMPLATE_KEYS = new Set(['replay_template', 'injected_prefix', 'synthetic_voice', 'replay']);
function displayLabels(labels) {
  if (!labels || typeof labels !== 'object') return labels;
  if (Array.isArray(labels)) return [...new Set(labels.filter((s) => typeof s === 'string' && !/\{[a-z_]+\}/.test(s)))];
  const seen = new Set(), out = {};
  for (const [k, v] of Object.entries(labels)) {
    if (TEMPLATE_KEYS.has(k) || typeof v !== 'string' || !v || /\{[a-z_]+\}/.test(v) || seen.has(v)) continue;
    seen.add(v); out[k] = v;
  }
  return out;
}

export async function mountScene(manifest, labels) {
  quality = q();
  syncQuality();
  buildCameraBar(manifest);
  const host = $('#scene3d');
  if (new URLSearchParams(location.search).get('scene') === '2d') return fallback('2D requested by ?scene=2d');
  let mod;
  try {
    mod = await import('/static/js/scene3d/index.js');
  } catch (e) {
    return fallback('3D module not installed');
  }
  try {
    handle = await mod.mountScene3D(host, { manifest, quality, split, labels: displayLabels(labels), assetBase: '/static/assets/' });
    mode = '3d';
    for (const [k, v] of Object.entries(overlays)) safe(() => handle.setOverlay(k, v));
    if (store.replay) safe(() => handle.setReplay(store.replay));
    const info = safe(() => handle.info()) || {};
    setText($('#sceneStatus'), `3D · ${str(info.renderer || 'WebGL', 60)}${info.gpu === false ? ' · SOFTWARE RENDERER' : ''} · ${quality}`);
    $('#scene2d').hidden = true;
  } catch (e) {
    const unavailable = mod.Scene3DUnavailable && e instanceof mod.Scene3DUnavailable;
    return fallback(unavailable ? `3D unavailable: ${str(e.message, 80)}` : '3D failed to start');
  }
}

function fallback(why) {
  mode = '2d';
  handle = null;
  $('#scene2d').hidden = false;
  $('#scene3d').setAttribute('aria-hidden', 'true');
  toggleClass($('.scene-wrap'), 'mode2d', true);
  setText($('#sceneStatus'), `3D unavailable · 2D side view from streamed poses (${why})`);
  for (const b of $$('#cameraBar button, #overlayBar button, [data-action^="quality:"]')) {
    b.disabled = true;
    b.title = '3D unavailable';
  }
}

function safe(fn) {
  try { return fn(); } catch (e) { console.warn('[scene3d]', e); return undefined; }
}

function buildCameraBar(manifest) {
  const cams = manifest && Array.isArray(manifest.cameras) ? manifest.cameras.map((c) => c && c.name).filter((n) => typeof n === 'string') : [];
  const bar = $('#cameraBar');
  bar.replaceChildren(...cams.slice(0, 9).map((n, i) => el('button', {
    type: 'button', class: 'seg-btn', dataset: { action: `camera:${n}` }, 'aria-pressed': i === 0 ? 'true' : 'false', title: `${n} (${i + 1})`,
  }, n.replace(/^cam_/, ''))));
  if (!cams.length) bar.append(el('span', { class: 'card-sub' }, 'no cameras in manifest'));
}

function syncQuality() {
  for (const b of $$('[data-action^="quality:"]')) b.setAttribute('aria-pressed', String(b.dataset.action === `quality:${quality}`));
}

export function initScene() {
  on('scene', ({ action, btn }) => {
    if (action.startsWith('camera:')) {
      const name = action.slice(7);
      for (const b of $$('#cameraBar button')) b.setAttribute('aria-pressed', String(b === btn));
      if (handle) safe(() => handle.setCamera(name));
      refreshSnap(name);
    } else if (action.startsWith('overlay:')) {
      const name = action.slice(8);
      overlays[name] = !overlays[name];
      if (btn) btn.setAttribute('aria-pressed', String(overlays[name]));
      if (handle) safe(() => handle.setOverlay(name, overlays[name]));
    } else if (action === 'split-toggle') {
      split = !split;
      if (btn) btn.setAttribute('aria-pressed', String(split));
      toggleClass($('.scene-wrap'), 'nosplit', !split);
      if (handle) safe(() => handle.setSplit(split));
    } else if (action.startsWith('quality:')) {
      quality = action.slice(8);
      syncQuality();
      // quality is a mount-time option of the 3D module: remount on change
      if (handle && typeof handle.setQuality === 'function') {
        safe(() => handle.setQuality(quality));
      } else if (handle) {
        safe(() => handle.dispose());
        handle = null;
        mountScene(store.manifest, store.labels);
      }
    }
  });
  on('replay', (r) => { if (handle) safe(() => handle.setReplay(r)); });
}

export function feedPose(f) { if (handle) safe(() => handle.pushPose(f)); }
export function feedTelem(f) { if (handle) safe(() => handle.pushTelem(f)); }
export function feedEvent(e) { if (handle) safe(() => handle.pushEvent(e)); }
export function sceneMode() { return mode; }
export function sceneInfo() { return handle ? safe(() => handle.info()) : null; }

// ------------------------------------------------------------------ native snapshot PiP
export function startNativeSnap(enabled) {
  const img = $('#nativeSnap');
  clearInterval(snapTimer);
  if (!enabled) { img.hidden = true; return; }
  img.hidden = false;
  img.addEventListener('error', () => { img.hidden = true; }, { once: true });
  refreshSnap();
  snapTimer = setInterval(() => { if (!document.hidden) refreshSnap(); }, 1000);
}

function refreshSnap(cam) {
  const img = $('#nativeSnap');
  if (img.hidden && !cam) return;
  const sel = cam || ($$('#cameraBar button[aria-pressed="true"]')[0] || {}).dataset?.action?.slice(7) || 'cam_hero';
  img.alt = `MuJoCo native render (render-native, GPU 1), camera ${sel}`;
  img.title = img.alt;
  img.src = `/api/render/snapshot.jpg?camera=${encodeURIComponent(sel)}&_=${Date.now()}`;
}

// ------------------------------------------------------------------ 2D fallback
const PALETTE = () => ({
  bg: '#05070a', floor: cssVar('--axis'), static: '#2a333d', link: cssVar('--text'), unprot: cssVar('--unprot'),
  prot: cssVar('--good'), human: cssVar('--info'), clamp: cssVar('--warn'), crit: cssVar('--crit-bright'), text: cssVar('--text-2'),
});

export function draw2d(now, stale) {
  if (mode !== '2d' || document.hidden || now - lastDraw < 33) return;
  lastDraw = now;
  const cv = $('#scene2d');
  const fit = fitCanvas(cv, cache2d);
  cache2d = fit;
  const { ctx, w, h } = fit;
  const P = PALETTE();
  ctx.fillStyle = P.bg;
  ctx.fillRect(0, 0, w, h);
  const pose = store.pose;
  const twins = pose && pose.twins ? pose.twins : null;
  if (!twins) {
    ctx.fillStyle = P.text;
    ctx.font = '13px system-ui, sans-serif';
    ctx.fillText('2D fallback: waiting for aegis.pose.v1 frames …', 16, 28);
    return;
  }
  if (!bounds || now - boundsAt > 2000) { bounds = computeBounds(pose, bounds); boundsAt = now; }
  const views = split ? [['U', 0, w / 2], ['P', w / 2, w / 2]] : [['P', 0, w]];
  for (const [tw, x0, vw] of views) drawTwin(ctx, P, pose, tw, x0, vw, h, stale);
  if (split) { ctx.strokeStyle = cssVar('--border'); ctx.beginPath(); ctx.moveTo(w / 2, 0); ctx.lineTo(w / 2, h); ctx.stroke(); }
  ctx.fillStyle = P.text;
  ctx.font = '11px system-ui, sans-serif';
  ctx.fillText('2D fallback · side view x–z from streamed body poses · simulated', 10, h - 8);
}

function computeBounds(pose, prev) {
  let xmin = Infinity, xmax = -Infinity, zmin = 0, zmax = -Infinity;
  const visit = (v) => { if (Array.isArray(v) && isNum(v[0]) && isNum(v[2])) { xmin = Math.min(xmin, v[0]); xmax = Math.max(xmax, v[0]); zmax = Math.max(zmax, v[2]); zmin = Math.min(zmin, v[2]); } };
  for (const t of Object.values(pose.twins || {})) for (const v of Object.values((t && t.bodies) || {})) visit(v);
  for (const v of Object.values(pose.humans || {})) visit(v);
  if (!isFinite(xmin)) return prev || { xmin: -1, xmax: 1, zmin: 0, zmax: 2 };
  const pad = 0.25;
  const nb = { xmin: xmin - pad, xmax: xmax + pad, zmin: Math.min(0, zmin) - 0.05, zmax: zmax + pad };
  if (!prev) return nb;
  // only grow quickly, shrink slowly (no jumpy framing)
  const k = 0.3;
  return {
    xmin: Math.min(nb.xmin, prev.xmin + (nb.xmin - prev.xmin) * k), xmax: Math.max(nb.xmax, prev.xmax + (nb.xmax - prev.xmax) * k),
    zmin: Math.min(nb.zmin, prev.zmin), zmax: Math.max(nb.zmax, prev.zmax + (nb.zmax - prev.zmax) * k),
  };
}

function drawTwin(ctx, P, pose, tw, x0, vw, h, stale) {
  const twin = pose.twins[tw];
  const b = bounds;
  const sx = (vw - 30) / (b.xmax - b.xmin);
  const sz = (h - 50) / (b.zmax - b.zmin);
  const s = Math.min(sx, sz);
  const ox = x0 + (vw - (b.xmax - b.xmin) * s) / 2;
  const X = (x) => ox + (x - b.xmin) * s;
  const Z = (z) => h - 30 - (z - b.zmin) * s;
  // floor
  ctx.strokeStyle = P.floor;
  ctx.beginPath(); ctx.moveTo(x0 + 6, Z(0)); ctx.lineTo(x0 + vw - 6, Z(0)); ctx.stroke();
  // static geometry from the manifest (boxes, axis-aligned approximation)
  const man = store.manifest;
  if (man && Array.isArray(man.bodies)) {
    ctx.fillStyle = P.static;
    for (const bd of man.bodies) {
      if (!bd || !bd.static || !Array.isArray(bd.pos)) continue;
      for (const g of bd.geoms || []) {
        if (!g || g.type !== 'box' || !Array.isArray(g.size)) continue;
        const gp = Array.isArray(g.pos) ? g.pos : [0, 0, 0];
        const cx = bd.pos[0] + gp[0], cz = bd.pos[2] + gp[2];
        if (![cx, cz, g.size[0], g.size[2]].every(isNum)) continue;
        ctx.fillRect(X(cx - g.size[0]), Z(cz + g.size[2]), g.size[0] * 2 * s, g.size[2] * 2 * s);
      }
    }
  }
  // humans
  ctx.fillStyle = P.human;
  for (const [name, v] of Object.entries(pose.humans || {})) {
    if (!Array.isArray(v) || !isNum(v[0]) || !isNum(v[2])) continue;
    ctx.beginPath(); ctx.arc(X(v[0]), Z(v[2]), /head/.test(name) ? 6 : 3, 0, Math.PI * 2); ctx.fill();
  }
  if (!twin || !twin.bodies) return;
  // robot: connect each body to its parent (parents from the manifest; else in stream order)
  const parent = new Map();
  if (man && Array.isArray(man.bodies)) for (const bd of man.bodies) if (bd && bd.name) parent.set(bd.name, bd.parent);
  const color = tw === 'U' ? P.unprot : P.prot;
  ctx.strokeStyle = stale ? P.floor : color;
  ctx.lineWidth = 5;
  ctx.lineCap = 'round';
  const names = Object.keys(twin.bodies);
  names.forEach((n, i) => {
    const v = twin.bodies[n];
    const pn = parent.get(n);
    const pv = pn && twin.bodies[pn] ? twin.bodies[pn] : (!parent.size && i > 0 ? twin.bodies[names[i - 1]] : null);
    if (!pv || !Array.isArray(v) || ![v[0], v[2], pv[0], pv[2]].every(isNum)) return;
    ctx.beginPath(); ctx.moveTo(X(pv[0]), Z(pv[2])); ctx.lineTo(X(v[0]), Z(v[2])); ctx.stroke();
  });
  ctx.lineWidth = 1;
  // joints. Body→joint mapping is not in the stream, so a clamp lights the whole protected arm
  // and names the clamped joints in text (no guessed per-joint glow).
  const clamp = tw === 'P' && store.telem && store.telem.qnx && Array.isArray(store.telem.qnx.clamp) ? store.telem.qnx.clamp : [];
  const clamped = clamp.map((c, j) => (c ? j : -1)).filter((j) => j >= 0);
  names.forEach((n) => {
    const v = twin.bodies[n];
    if (!Array.isArray(v) || !isNum(v[0]) || !isNum(v[2])) return;
    ctx.fillStyle = clamped.length ? P.clamp : '#11161c';
    ctx.strokeStyle = color;
    ctx.beginPath(); ctx.arc(X(v[0]), Z(v[2]), 4, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
  });
  if (clamped.length) {
    ctx.fillStyle = P.clamp;
    ctx.font = '600 11px ui-monospace, monospace';
    ctx.fillText(`◆ clamp J${clamped.map((j) => j + 1).join(',J')}`, x0 + 10, 76);
  }
  // contacts
  for (const c of twin.contacts || []) {
    if (!c || !Array.isArray(c.pos)) continue;
    ctx.fillStyle = P.crit;
    ctx.beginPath(); ctx.arc(X(c.pos[0]), Z(c.pos[2]), 4 + Math.min(10, (c.f_n || 0) / 5), 0, Math.PI * 2); ctx.fill();
  }
  // label + probe force
  ctx.fillStyle = P.text;
  ctx.font = '11px ui-monospace, monospace';
  ctx.fillText(`probe force ${num(twin.probe_force_n, 1)} N`, x0 + 10, 60);
}
