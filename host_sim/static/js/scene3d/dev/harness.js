// render-3d DEV HARNESS: plays a recorded/synthetic JSONL fixture (manifest line first, then
// {"type":"pose"|"telem"|"event","data":...} lines) through mountScene3D exactly as ui-front would feed it.
// Query: ?fixture=<url>&quality=high|medium|low&split=1|0&camera=<name>&speed=1&loop=1&autoplay=1
// Used by host_sim/tests/test_render_web*.py and for evidence screenshots. Not part of the dashboard.
import { mountScene3D, Scene3DUnavailable } from '../index.js';

const P = new URLSearchParams(location.search);
const status = document.getElementById('status');
const say = (s) => { status.textContent = s; };

async function loadFixture(url) {
  const txt = await (await fetch(url)).text();
  const lines = txt.split('\n').filter((l) => l.trim()).map((l) => JSON.parse(l));
  return { manifest: lines[0], frames: lines.slice(1) };
}

async function main() {
  const fx = await loadFixture(P.get('fixture') || '/fixture.jsonl');
  window.__fixture = { n: fx.frames.length };
  let h;
  try {
    h = await mountScene3D(document.getElementById('stage'), {
      manifest: fx.manifest, quality: P.get('quality') || 'high', split: P.get('split') !== '0',
      labels: fx.manifest.labels, assetBase: '/static/assets/', camera: P.get('camera') || undefined });
  } catch (e) {
    window.__mountError = `${e.name}: ${e.message}`; say(window.__mountError); return;
  }
  window.__h = h;
  const speed = Number(P.get('speed') || 1), loop = P.get('loop') !== '0';
  const frames = fx.frames; let i = 0, t0 = null, w0 = null;
  window.__harness = {
    feedAll() { for (const f of frames) push(f); i = frames.length; },
    frames, push, stop() { stopped = true; },
  };
  let stopped = P.get('autoplay') === '0';
  if (stopped) say('autoplay off: frames are pushed by the test driver (window.__harness)');
  function push(f) { if (f.type === 'pose') h.pushPose(f.data); else if (f.type === 'telem') h.pushTelem(f.data); else if (f.type === 'event') h.pushEvent(f.data); }
  // Real-time feeder: deliver every frame when wall time reaches its sim_t (like the dashboard WebSocket).
  // On loop the sim clock restarts: the module sees sim_t jump back and flushes its buffer (as on a sim reset).
  function feed() {
    if (stopped) return;
    const now = performance.now() / 1000;
    if (t0 == null) { t0 = frames[0].data.sim_t; w0 = now; }
    const simNow = t0 + (now - w0) * speed;
    while (i < frames.length && (frames[i].data.sim_t ?? 0) <= simNow) push(frames[i++]);
    if (i >= frames.length && loop) { i = 0; t0 = null; }
    const inf = h.info();
    say(`t=${simNow.toFixed(2)}s  fps=${inf.fps.toFixed(1)}  ${inf.renderer}  gpu=${inf.gpu}  quality=${inf.quality}  draws=${inf.drawCalls}`);
  }
  setInterval(feed, 8);
}
main().catch((e) => { window.__mountError = String(e); say(String(e)); });
