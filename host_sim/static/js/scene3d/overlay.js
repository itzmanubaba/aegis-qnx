// DOM overlay on top of the WebGL canvas: mandatory labels (§1.6), split-view titles, INJECTED chip,
// REPLAY label, E-STOP lockout, asset errors. Text only via textContent (never innerHTML); styles via CSSOM
// (allowed under the dashboard CSP, which forbids style attributes in markup, not element.style).

function el(tag, parent, css = {}, text = null) {
  const e = document.createElement(tag);
  Object.assign(e.style, css);
  if (text != null) e.textContent = text;
  if (parent) parent.appendChild(e);
  return e;
}

const FONT = '600 12px system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';

export class Overlay {
  constructor(container) {
    this.root = el('div', container, { position: 'absolute', inset: '0', pointerEvents: 'none', overflow: 'hidden',
                                       font: FONT, color: '#e8f0f8', zIndex: '2' });
    this.root.className = 'scene3d-overlay';
    this.views = {};
    for (const k of ['U', 'P']) {
      const v = el('div', this.root, { position: 'absolute', top: '0', bottom: '0', boxSizing: 'border-box' });
      const title = el('div', v, { position: 'absolute', top: '10px', left: '50%', transform: 'translateX(-50%)',
        padding: '5px 12px', borderRadius: '6px', letterSpacing: '0.04em', font: '700 14px system-ui, sans-serif',
        background: 'rgba(6,10,16,0.72)', border: '1px solid rgba(255,255,255,0.18)', whiteSpace: 'nowrap' });
      const lock = el('div', v, { position: 'absolute', inset: '0', display: 'none',
        boxShadow: 'inset 0 0 0 4px rgba(255,40,60,0.95), inset 0 0 120px rgba(255,0,30,0.45)' });
      const lockTxt = el('div', lock, { position: 'absolute', bottom: '64px', left: '50%', transform: 'translateX(-50%)',
        padding: '8px 16px', background: 'rgba(120,0,12,0.85)', border: '2px solid #ff3a4a', borderRadius: '6px',
        font: '800 18px system-ui, sans-serif', letterSpacing: '0.06em', whiteSpace: 'nowrap' });
      this.views[k] = { v, title, lock, lockTxt };
    }
    this.inject = el('div', this.root, { position: 'absolute', top: '46px', left: '50%', transform: 'translateX(-50%)',
      padding: '4px 12px', borderRadius: '999px', background: 'rgba(255,170,0,0.92)', color: '#111', font: '800 13px system-ui, sans-serif',
      display: 'none', whiteSpace: 'nowrap' });
    this.replay = el('div', this.root, { position: 'absolute', top: '46px', right: '12px', padding: '4px 10px', borderRadius: '4px',
      background: 'rgba(170,40,255,0.9)', font: '800 13px system-ui, sans-serif', display: 'none' });
    this.labels = el('div', this.root, { position: 'absolute', left: '10px', bottom: '8px', maxWidth: '62%',
      display: 'flex', flexDirection: 'column', gap: '2px', font: '600 10.5px system-ui, sans-serif', opacity: '0.92' });
    this.fixture = el('div', this.root, { position: 'absolute', right: '10px', bottom: '8px', maxWidth: '36%', padding: '3px 8px',
      background: 'rgba(255,200,0,0.9)', color: '#111', font: '800 11px system-ui, sans-serif', borderRadius: '4px', display: 'none' });
    this.errors = el('div', this.root, { position: 'absolute', left: '10px', top: '10px', padding: '3px 8px', background: 'rgba(200,0,20,0.9)',
      font: '700 11px system-ui, sans-serif', borderRadius: '4px', display: 'none' });
    this._last = {};
    // Tier B phase-plane inset (q vs dq of the most constrained joint of the protected twin, last 3 s).
    this.phase = el('canvas', this.root, { position: 'absolute', right: '12px', bottom: '40px', width: '230px', height: '190px',
      background: 'rgba(6,10,16,0.78)', border: '1px solid rgba(255,255,255,0.2)', borderRadius: '6px', display: 'none' });
    this.phase.width = 460; this.phase.height = 380; this.phaseHist = []; this.phaseJ = null; this.phaseOn = true;
  }

  updatePhase(tel, robot) {
    const P = tel?.P; const h = tel?.qnx?.h;
    if (!this.phaseOn || !P?.q || !P?.dq || !robot?.q_min) { this.phase.style.display = 'none'; return; }
    this.phase.style.display = 'block';
    if (Array.isArray(h) && h.length) {           // follow the joint with the smallest barrier margin
      let jmin = 0; for (let j = 1; j < h.length; j++) if (h[j] != null && h[j] < h[jmin]) jmin = j;
      if (this.phaseJ == null || (h[this.phaseJ] ?? 1) - h[jmin] > 0.05) { if (jmin !== this.phaseJ) this.phaseHist = []; this.phaseJ = jmin; }
    } else if (this.phaseJ == null) this.phaseJ = 1;
    const j = this.phaseJ, t = tel.sim_t ?? 0;
    const last = this.phaseHist.at(-1);
    if (!last || last.t !== t) {
      if (last && t < last.t) this.phaseHist = [];
      this.phaseHist.push({ t, q: P.q[j], dq: P.dq[j], c: tel.qnx?.clamp?.[j] });
    }
    while (this.phaseHist.length && this.phaseHist[0].t < t - 3) this.phaseHist.shift();
    const g = this.phase.getContext('2d'), W = 460, H = 380;
    const qlo = robot.q_hard_min?.[j] ?? robot.q_min[j] - 0.3, qhi = robot.q_hard_max?.[j] ?? robot.q_max[j] + 0.3;
    const vmax = (robot.dq_max?.[j] ?? 1.5) * 1.3;
    const X = (q) => 30 + (q - qlo) / (qhi - qlo) * (W - 50), Y = (v) => H / 2 - v / vmax * (H / 2 - 40);
    g.clearRect(0, 0, W, H);
    g.fillStyle = 'rgba(255,48,64,0.18)'; g.fillRect(X(robot.q_max[j]), 0, X(qhi) - X(robot.q_max[j]), H);
    g.fillRect(X(qlo), 0, X(robot.q_min[j]) - X(qlo), H);
    g.strokeStyle = 'rgba(255,255,255,0.25)'; g.lineWidth = 1; g.beginPath(); g.moveTo(30, Y(0)); g.lineTo(W - 20, Y(0)); g.stroke();
    if (robot.dq_max) { g.setLineDash([6, 6]); g.strokeStyle = 'rgba(255,176,32,0.6)'; g.beginPath();
      g.moveTo(30, Y(robot.dq_max[j])); g.lineTo(W - 20, Y(robot.dq_max[j])); g.moveTo(30, Y(-robot.dq_max[j])); g.lineTo(W - 20, Y(-robot.dq_max[j]));
      g.stroke(); g.setLineDash([]); }
    g.lineWidth = 3;
    for (let i = 1; i < this.phaseHist.length; i++) {
      const a = this.phaseHist[i - 1], b = this.phaseHist[i], al = i / this.phaseHist.length;
      g.strokeStyle = b.c ? `rgba(255,176,32,${al})` : `rgba(74,216,255,${al})`;
      g.beginPath(); g.moveTo(X(a.q), Y(a.dq)); g.lineTo(X(b.q), Y(b.dq)); g.stroke();
    }
    const e = this.phaseHist.at(-1);
    if (e) { g.fillStyle = '#ffffff'; g.beginPath(); g.arc(X(e.q), Y(e.dq), 6, 0, Math.PI * 2); g.fill(); }
    g.fillStyle = '#dde8f4'; g.font = '600 22px system-ui, sans-serif';
    g.fillText(`phase plane · joint ${j + 1} (protected)`, 14, 30);
    g.font = '18px system-ui, sans-serif'; g.fillStyle = '#9fb0c4';
    g.fillText('q →   red: beyond soft limit · dashed: dq_max', 14, H - 14);
  }

  setLabels(labels, fixture) {
    const vals = Array.isArray(labels) ? labels : Object.values(labels || {});
    this.labels.replaceChildren(...vals.filter((s) => typeof s === 'string' && s).map((s) =>
      el('div', null, { background: 'rgba(6,10,16,0.62)', padding: '1px 6px', borderRadius: '3px', width: 'fit-content' }, s)));
    this.isMock = vals.some((s) => typeof s === 'string' && /MOCK/i.test(s));
    if (fixture) { this.fixture.textContent = fixture; this.fixture.style.display = 'block'; }
  }

  setErrors(errs) {
    if (!errs.length) { this.errors.style.display = 'none'; return; }
    this.errors.textContent = `MISSING ASSETS (${errs.length}): ${errs[0]}`; this.errors.style.display = 'block';
  }

  layout(split, w) {
    // Integrator: at 1280x800 the view is ~620 px wide and the 10.5 px label stack covered all of it. The same
    // labels stay in-view (mandatory), just smaller on narrow views; the HUD header strip carries them in full.
    const narrow = w < 1000;
    Object.assign(this.labels.style, { font: narrow ? '600 8px system-ui, sans-serif' : '600 10.5px system-ui, sans-serif',
      gap: narrow ? '0px' : '2px', maxWidth: narrow ? '70%' : '62%', opacity: narrow ? '0.85' : '0.92' });
    const U = this.views.U, P = this.views.P;
    if (split) {
      Object.assign(U.v.style, { left: '0', width: `${w / 2}px`, display: 'block' });
      Object.assign(P.v.style, { left: `${w / 2}px`, width: `${w / 2}px`, display: 'block', borderLeft: '2px solid rgba(255,255,255,0.35)' });
    } else {
      U.v.style.display = 'none'; Object.assign(P.v.style, { left: '0', width: `${w}px`, display: 'block', borderLeft: 'none' });
    }
    U.title.textContent = 'AEGIS OFF (same AI, no shield)';
    U.title.style.borderColor = '#ff5a3a';
    P.title.textContent = this.isMock ? 'AEGIS ON (LINUX MOCK — NOT QNX)' : 'AEGIS ON (QNX)';
    P.title.style.borderColor = '#35e07a';
  }

  update({ telem, replay }) {
    const qnx = telem?.qnx || {};
    const faults = telem?.faults_active || [];
    const inj = faults.length ? `INJECTED: ${faults.join(', ')}` : '';
    if (inj !== this._last.inj) { this.inject.textContent = inj; this.inject.style.display = inj ? 'block' : 'none'; this._last.inj = inj; }
    const rep = replay ? `REPLAY of run ${replay.runId} · ${replay.speed}x` : '';
    if (rep !== this._last.rep) { this.replay.textContent = rep; this.replay.style.display = rep ? 'block' : 'none'; this._last.rep = rep; }
    const estop = qnx.state === 'ESTOP' || (qnx.reasons || []).includes('ESTOP_LATCHED');
    const lock = estop ? `E-STOP LATCHED · ${qnx.stop_cat || ''}${qnx.stop_cat === 'STO_BRAKE' ? ' · brakes' : ''}` : '';
    if (lock !== this._last.lock) {
      this.views.P.lock.style.display = lock ? 'block' : 'none'; this.views.P.lockTxt.textContent = lock; this._last.lock = lock;
    }
  }

  dispose() { this.root.remove(); }
}
