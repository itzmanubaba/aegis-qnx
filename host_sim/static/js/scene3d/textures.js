// Procedural textures drawn on canvases (no image downloads, no third-party assets).
// The monitor and ultrasound screens are DECORATIVE and say so on screen ("SIMULATED").
import * as THREE from './vendor/three/three.module.js';

function rng(seed) { let s = seed >>> 0; return () => ((s = (s * 1664525 + 1013904223) >>> 0) / 4294967296); }

function canvas(w, h) { const c = document.createElement('canvas'); c.width = w; c.height = h; return c; }

// Speckled hospital vinyl (linoleum) with faint tile seams.
export function vinylTexture(base = [0.62, 0.66, 0.66]) {
  const c = canvas(1024, 1024), g = c.getContext('2d'), r = rng(7);
  const col = (k) => `rgb(${base.map((v) => Math.round(Math.min(1, v * k) * 255)).join(',')})`;
  g.fillStyle = col(1); g.fillRect(0, 0, 1024, 1024);
  for (let i = 0; i < 26000; i++) {
    const k = 0.8 + r() * 0.42; g.fillStyle = col(k); g.globalAlpha = 0.25 + r() * 0.35;
    const s = 1 + r() * 3.2; g.fillRect(r() * 1024, r() * 1024, s, s * (0.5 + r()));
  }
  g.globalAlpha = 1; g.strokeStyle = 'rgba(40,45,45,0.18)'; g.lineWidth = 2;
  for (let i = 0; i <= 1024; i += 512) { g.beginPath(); g.moveTo(i, 0); g.lineTo(i, 1024); g.moveTo(0, i); g.lineTo(1024, i); g.stroke(); }
  const t = new THREE.CanvasTexture(c); t.wrapS = t.wrapT = THREE.RepeatWrapping; t.colorSpace = THREE.SRGBColorSpace;
  t.anisotropy = 8; return t;
}

// Matching roughness variation for the vinyl (scuffs).
export function vinylRoughness() {
  const c = canvas(512, 512), g = c.getContext('2d'), r = rng(11);
  g.fillStyle = 'rgb(105,105,105)'; g.fillRect(0, 0, 512, 512);
  for (let i = 0; i < 260; i++) {
    g.strokeStyle = `rgba(${170 + r() * 60 | 0},${170 + r() * 60 | 0},${170 + r() * 60 | 0},${0.15 + r() * 0.2})`;
    g.lineWidth = 0.5 + r() * 2; g.beginPath(); const x = r() * 512, y = r() * 512;
    g.moveTo(x, y); g.quadraticCurveTo(x + r() * 60 - 30, y + r() * 60 - 30, x + r() * 90 - 45, y + r() * 90 - 45); g.stroke();
  }
  const t = new THREE.CanvasTexture(c); t.wrapS = t.wrapT = THREE.RepeatWrapping; return t;
}

// Slightly mottled matte wall paint.
export function paintTexture(base = [0.86, 0.88, 0.86]) {
  const c = canvas(512, 512), g = c.getContext('2d'), r = rng(3);
  g.fillStyle = `rgb(${base.map((v) => v * 255 | 0).join(',')})`; g.fillRect(0, 0, 512, 512);
  for (let i = 0; i < 9000; i++) {
    const k = 0.94 + r() * 0.1; g.fillStyle = `rgba(${base.map((v) => Math.min(255, v * k * 255) | 0).join(',')},0.25)`;
    g.fillRect(r() * 512, r() * 512, 2 + r() * 6, 2 + r() * 6);
  }
  const t = new THREE.CanvasTexture(c); t.wrapS = t.wrapT = THREE.RepeatWrapping; t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

// Acoustic ceiling tiles.
export function ceilingTexture() {
  const c = canvas(512, 512), g = c.getContext('2d'), r = rng(5);
  g.fillStyle = '#efefec'; g.fillRect(0, 0, 512, 512);
  for (let i = 0; i < 5000; i++) { g.fillStyle = `rgba(90,90,90,${0.05 + r() * 0.12})`; g.fillRect(r() * 512, r() * 512, 1.5, 1.5); }
  g.strokeStyle = '#b9bcbd'; g.lineWidth = 6;
  for (let i = 0; i <= 512; i += 256) { g.beginPath(); g.moveTo(i, 0); g.lineTo(i, 512); g.moveTo(0, i); g.lineTo(512, i); g.stroke(); }
  const t = new THREE.CanvasTexture(c); t.wrapS = t.wrapT = THREE.RepeatWrapping; t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

// Animated bedside-monitor screen: ECG / SpO2 / resp traces. DECORATIVE, labelled SIMULATED.
export class VitalsScreen {
  constructor() {
    this.c = canvas(512, 320); this.g = this.c.getContext('2d'); this.x = 0; this.last = 0;
    this.tex = new THREE.CanvasTexture(this.c); this.tex.colorSpace = THREE.SRGBColorSpace;
    this._frame();
  }
  _frame() {
    const g = this.g; g.fillStyle = '#020806'; g.fillRect(0, 0, 512, 320);
    g.font = 'bold 18px sans-serif'; g.fillStyle = '#ffcc33'; g.fillText('SIMULATED · decorative', 12, 306);
  }
  update(t) {
    if (t - this.last < 1 / 30) return; this.last = t;
    const g = this.g, x = this.x, w = 4;
    g.fillStyle = '#020806'; g.fillRect(x, 0, w + 10, 285);
    const hr = 92 / 60, ph = (t * hr) % 1;
    const ecg = ph < 0.04 ? -40 * Math.sin(ph / 0.04 * Math.PI) : ph < 0.08 ? 60 * Math.sin((ph - 0.04) / 0.04 * Math.PI)
      : ph > 0.3 && ph < 0.42 ? -12 * Math.sin((ph - 0.3) / 0.12 * Math.PI) : 0;
    const sp = 18 * Math.max(0, Math.sin(((t * hr) % 1) * Math.PI * 1.6));
    const rs = 14 * Math.sin(2 * Math.PI * 14 / 60 * t);
    const dot = (y, col) => { g.fillStyle = col; g.fillRect(x, y, w, 3); };
    dot(80 - ecg, '#39ff6a'); dot(170 - sp, '#38d7ff'); dot(245 - rs, '#ffe14a');
    g.fillStyle = '#020806'; g.fillRect(408, 0, 104, 285);
    g.font = 'bold 34px sans-serif'; g.fillStyle = '#39ff6a'; g.fillText('92', 420, 80);
    g.fillStyle = '#38d7ff'; g.fillText('97', 420, 170); g.fillStyle = '#ffe14a'; g.fillText('14', 420, 250);
    g.font = '13px sans-serif'; g.fillStyle = '#9aa'; g.fillText('HR', 420, 40); g.fillText('SpO2', 420, 130); g.fillText('RR', 420, 210);
    this.x = (x + w) % 400; this.tex.needsUpdate = true;
  }
}

// Ultrasound-machine screen: speckle sector, DECORATIVE, labelled SIMULATED (no image of real anatomy).
export class UltrasoundScreen {
  constructor() {
    this.c = canvas(384, 288); this.g = this.c.getContext('2d'); this.r = rng(17); this.last = 0;
    this.tex = new THREE.CanvasTexture(this.c); this.tex.colorSpace = THREE.SRGBColorSpace;
  }
  update(t, contact) {
    if (t - this.last < 1 / 15) return; this.last = t;
    const g = this.g, r = this.r; g.fillStyle = '#000'; g.fillRect(0, 0, 384, 288);
    g.save(); g.beginPath(); g.moveTo(192, 20); g.arc(192, 20, 240, Math.PI * 0.3, Math.PI * 0.7); g.closePath(); g.clip();
    const a = contact ? 0.55 : 0.08;
    for (let i = 0; i < 2600; i++) {
      const v = (r() * 255 * a) | 0; g.fillStyle = `rgb(${v},${v},${v})`;
      g.fillRect(r() * 384, 20 + r() * 260, 2 + r() * 3, 1 + r() * 2);
    }
    g.restore(); g.font = 'bold 14px sans-serif'; g.fillStyle = '#ffcc33';
    g.fillText('SIMULATED · decorative', 10, 280); this.tex.needsUpdate = true;
  }
}

// Text label on a canvas texture (sprites for 3D-anchored labels).
export function textTexture(lines, { fg = '#e8f3ff', bg = 'rgba(8,14,22,0.78)', border = '#4aa3ff', w = 512, h = 128 } = {}) {
  const c = canvas(w, h), g = c.getContext('2d');
  const draw = (ls, opt = {}) => {
    g.clearRect(0, 0, w, h); g.fillStyle = opt.bg ?? bg; g.strokeStyle = opt.border ?? border; g.lineWidth = 4;
    const rr = 18; g.beginPath(); g.roundRect(3, 3, w - 6, h - 6, rr); g.fill(); g.stroke();
    g.fillStyle = opt.fg ?? fg; g.textBaseline = 'middle';
    const n = ls.length, lh = (h - 16) / n;
    ls.forEach((s, i) => { g.font = `${i === 0 ? 'bold ' : ''}${Math.min(40, lh * 0.72) | 0}px sans-serif`; g.fillText(s, 18, 8 + lh * (i + 0.5), w - 30); });
    tex.needsUpdate = true;
  };
  const tex = new THREE.CanvasTexture(c); tex.colorSpace = THREE.SRGBColorSpace; draw(lines);
  return { tex, draw };
}
