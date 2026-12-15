// AEGIS-QNX Mission Control (ui-front) — entry module.
// Data flow: /api/config + /api/world/manifest at start, then the /ws stream (hello, pose, telem,
// event, status, slog, brain). Frames are stored as received; one requestAnimationFrame loop draws.
// Nothing here invents a value: missing or non-finite numbers render as '—'.

import { $, setText, resetCssVars } from './lib/dom.js';
import { apiGet, hasToken } from './lib/api.js';
import { Link } from './lib/link.js';
import { emit, on } from './lib/bus.js';
import { store, pushTelem, resetSession } from './store.js';
import { isNum, str } from './lib/fmt.js';
import * as header from './ui/header.js';
import { initControls, buildFaultPanel, fillScenarioLists, fillRuns, tickControls } from './ui/controls.js';
import { initCharts, drawCharts, chartsSummary } from './ui/charts.js';
import { renderMargins, renderTask, renderTiles, renderBrain } from './ui/panels.js';
import { initTimeline, drawTimeline, timelineSummary } from './ui/timeline.js';
import * as feeds from './ui/feeds.js';
import { mountScene, initScene, feedPose, feedTelem, feedEvent, draw2d, startNativeSnap } from './ui/scene.js';
import { toast } from './ui/toast.js';

const STALE_MS = 250;
let link = null;
let invalidUntil = 0;
let lastSummary = 0;
let sceneMounted = false;
let everTelem = false;

// Exposed for the UI tests and for debugging in the console (read-only view of the store).
window.__aegis = { store, version: 'ui-front/1' };

async function boot() {
  header.initHeader();
  initControls();
  initCharts();
  initTimeline();
  feeds.initFeeds();
  initScene();
  initTheme();
  on('need-runs', loadRuns);
  on('replay', () => header.renderReplay());

  if (!hasToken()) {
    toast('No dashboard token in the page: actions will be refused (403). Open the URL printed by the dashboard server.', 'err', 12000);
    feeds.raiseAlarm('token', 'No dashboard token in index.html: every action will be refused', 'warn');
  }

  const cfg = await apiGet('/api/config', 6000);
  if (cfg.ok && cfg.data && typeof cfg.data === 'object') {
    applyConfig(cfg.data);
  } else {
    toast(`/api/config unavailable: ${cfg.error}`, 'err', 10000);
    $('#faultPanel').replaceChildren(document.createTextNode(`Fault list unavailable (/api/config: ${cfg.error}).`));
  }
  const man = await apiGet('/api/world/manifest', 8000);
  if (man.ok && man.data && typeof man.data === 'object') applyManifest(man.data);
  else toast(`/api/world/manifest unavailable: ${man.error}`, 'warn', 8000);
  await ensureScene();
  loadRuns();
  loadSlogBacklog();

  link = new Link({ onMessage, onState: (s) => { if (s === 'open') toast('telemetry link open', 'ok', 1500); } });
  link.connect();
  requestAnimationFrame(frame);
}

function applyConfig(c) {
  store.config = c;
  store.feature = (c.features && typeof c.features === 'object') ? c.features : {};
  if (c.run_id) store.runId = c.run_id;
  if (c.boot_id && !store.bootId) store.bootId = c.boot_id;
  header.applyLabels(c);
  header.renderRun();
  buildFaultPanel(c.faults);
  fillScenarioLists(c);
  feeds.showMoonshotTab(!!store.feature.moonshot);
  startNativeSnap(!!store.feature.native_render);
}

function applyManifest(m) {
  store.manifest = m;
  store.robot = m.robot && typeof m.robot === 'object' ? m.robot : null;
  store.n = store.robot && isNum(store.robot.n) ? store.robot.n : 0;
  if (m.run_id && !store.runId) store.runId = m.run_id;
  if (m.labels && typeof m.labels === 'object' && !(store.config && store.config.labels)) header.applyLabels(Object.assign({}, store.config, { labels: m.labels }));
}

async function ensureScene() {
  if (sceneMounted) return;
  sceneMounted = true;
  await mountScene(store.manifest, store.labels);
}

async function loadRuns() {
  const r = await apiGet('/api/runs', 5000);
  if (r.ok) fillRuns(r.data);
}

async function loadSlogBacklog() {
  const r = await apiGet('/api/target/slog?since=0', 6000);
  if (r.ok && r.data) feeds.addSlog(r.data);
}

// ------------------------------------------------------------------ WS dispatch
function onMessage(msg) {
  const now = performance.now();
  let d = msg.data;
  switch (msg.type) {
    case 'hello': {
      const boot = msg.boot_id ?? (d && d.boot_id);
      const run = msg.run_id ?? (d && d.run_id);
      store.hello = { boot_id: boot, run_id: run, target: msg.target ?? (d && d.target), labels: msg.labels ?? (d && d.labels) };
      if (store.bootId && boot && boot !== store.bootId) newSession(`dashboard restarted (boot ${String(boot).slice(0, 8)})`);
      store.bootId = boot || store.bootId;
      if (run) store.runId = run;
      header.applyLabels(store.config || {});
      header.renderRun();
      break;
    }
    case 'telem':
      if (!d || typeof d !== 'object') return;
      if (pushTelem(d, now)) newSession('simulation time rewound (scenario reset)');
      store.telem = d;
      store.telemAt = now;
      everTelem = true;
      feedTelem(d);
      break;
    case 'pose':
      if (!d || typeof d !== 'object') return;
      store.pose = d;
      store.poseAt = now;
      feedPose(d);
      break;
    case 'event':
      feeds.addEvent(d);
      feedEvent(d);
      if (d && d.kind === 'fault_end' && d.detail && d.detail.name === 'replay') { store.replay = null; header.renderReplay(); }
      break;
    case 'status': {
      if (!d || typeof d !== 'object') return;
      // Integrator: ui-back publishes a view {status, schema, age_ms, stale, error, ...} around the target's
      // aegis.status.v2 document; the fixture (and the contract example) sends the document itself. Accept both,
      // or every QNX counter tile stays "—" against the real server.
      if ('stale' in d && 'age_ms' in d && !('counters' in d)) {
        const inner = d.status && typeof d.status === 'object' ? d.status : {};
        d = Object.assign({}, inner, d.error ? { error: d.error } : {});
        if (!Object.keys(d).length) return;
      }
      store.status = d;
      store.statusAt = now;
      feeds.ingestStatusAudit(d);
      if (d.data_invalid === true) feeds.raiseAlarm('status-invalid', 'Target status has non-finite values (data_invalid)', 'critical');
      if (d.error) feeds.raiseAlarm(`status-error:${str(d.error, 30)}`, `Target status error: ${str(d.error, 80)}`, 'warn');
      break;
    }
    case 'slog':
      feeds.addSlog(d);
      break;
    case 'brain':
      if (d && typeof d === 'object') { store.brain = d; store.brainAt = now; }
      break;
    case 'audit':
      if (d) feeds.addAudit({ sev: d.sev || d.severity, text: d.msg ?? d.text ?? str(d, 300), src: 'resmgr', t: d.t });
      break;
    case '_invalid':
      invalidUntil = now + 1000;
      feeds.raiseAlarm('invalid-frame', 'A telemetry frame was not valid JSON (NaN or truncated)', 'critical');
      break;
    default:
      break;
  }
}

function newSession(why) {
  resetSession();
  header.resetHeaderSession();
  feeds.sessionDivider(`── ${why} ──`);
  emit('session');
  toast(why, 'warn', 4000);
}

// ------------------------------------------------------------------ frame loop
function frame(now) {
  requestAnimationFrame(frame);
  if (link) link.check(now);
  const age = now - store.telemAt;
  const stale = !everTelem || age > STALE_MS;
  const mode = now < invalidUntil ? 'invalid' : !everTelem ? 'waiting' : age > STALE_MS ? 'stalled' : null;
  header.renderStale(mode, now, link || { state: 'connecting' });
  const st = header.renderState(stale);
  header.renderRole(stale);
  header.renderLink(link || { state: 'connecting', attempts: 0 }, stale, now);
  header.renderClocks();
  header.renderInject();
  header.updatePolicyLabel();
  feeds.watchTransitions(st, store.telem && store.telem.qnx ? store.telem.qnx.role : null, everTelem && stale);
  tickControls(now);
  renderMargins(stale);
  renderTask(stale);
  renderTiles(now);
  renderBrain();
  drawCharts(now);
  drawTimeline(now);
  draw2d(now, stale);
  if (now - lastSummary > 1000) {
    lastSummary = now;
    chartsSummary();
    timelineSummary();
  }
}

// ------------------------------------------------------------------ theme
const THEMES = ['dark', 'contrast', 'projector'];
function initTheme() {
  let t = 'dark';
  try { t = localStorage.getItem('aegis-theme') || 'dark'; } catch { /* storage blocked */ }
  setTheme(THEMES.includes(t) ? t : 'dark');
  const btn = $('#themeBtn');
  const cycle = () => setTheme(THEMES[(THEMES.indexOf(document.documentElement.dataset.theme) + 1) % THEMES.length]);
  btn.addEventListener('click', cycle);
  on('theme-cycle', cycle);
}
function setTheme(t) {
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem('aegis-theme', t); } catch { /* ignore */ }
  $('#themeBtn').setAttribute('aria-label', `Display theme: ${t}`);
  resetCssVars();
  emit('theme', t);
}

boot().catch((e) => {
  console.error(e);
  setText($('#sceneStatus'), `start-up error: ${str(e && e.message, 120)}`);
});
