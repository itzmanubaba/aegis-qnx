// Safety-state VFX (contract §5.13 "VFX vocabulary"). Every effect is driven by a telem field, a pose-frame field
// or an event; nothing is drawn without such a cause. Protected-twin effects live on layer VFX_P (right view),
// unprotected-twin effects on VFX_U (left view).
import * as THREE from './vendor/three/three.module.js';
import { LAYER, ghostMaterial, setPoseFromArray, quatFromWxyz } from './world.js';
import { textTexture } from './textures.js';

// Design values shown with the effects (contract §4.3–4.5, all DV).
export const DV = { d_slow: 0.70, d_stop: 0.20, F_soft: 20, F_hard: 35, head_dmin: 0.10, watchdog_ms: 25,
                    ghost_horizon_s: 0.15, ghost_accel_per_nm: 1.0 };
const CLAMP_REASONS = ['CLAMP_JOINT_POS', 'CLAMP_JOINT_VEL', 'TORQUE_SAT', 'HEAD_NOGO', 'PATIENT_BODY', 'FORCE_SOFT', 'FORCE_HARD'];
const GREEN = new THREE.Color(0x35e07a), AMBER = new THREE.Color(0xffb020), RED = new THREE.Color(0xff3040);
const _v = new THREE.Vector3(), _q = new THREE.Quaternion(), _q2 = new THREE.Quaternion();

function marginColor(h, out) {
  if (h == null) return out.set(0x8899aa);
  if (h > 0.5) return out.copy(GREEN);
  if (h > 0.2) return out.copy(AMBER).lerp(GREEN, (h - 0.2) / 0.3);
  return out.copy(RED).lerp(AMBER, Math.max(0, h) / 0.2);
}

export function labelSprite(lines, opt = {}) {
  const t = textTexture(lines, opt);
  // Screen-constant size (sizeAttenuation off): ~0.019 view-heights per 64 texture px, independent of distance.
  const mat = new THREE.SpriteMaterial({ map: t.tex, transparent: true, depthTest: false, depthWrite: false, toneMapped: false,
                                         sizeAttenuation: false });
  const s = new THREE.Sprite(mat); const k = 0.019 * (opt.h ?? 128) / 64;
  s.scale.set(k * (opt.w ?? 512) / (opt.h ?? 128), k, 1);
  s.renderOrder = 20; s.userData.isLabel = true; s.userData.draw = t.draw; s.userData.last = lines.join('|');
  s.userData.set = (ls, o) => { const k = ls.join('|') + JSON.stringify(o || {}); if (k !== s.userData.last) { s.userData.last = k; t.draw(ls, o); } };
  return s;
}

function additive(color, opacity = 1) {
  return new THREE.MeshBasicMaterial({ color, transparent: true, opacity, blending: THREE.AdditiveBlending,
                                       depthWrite: false, side: THREE.DoubleSide, toneMapped: false });
}

function rippleMaterial() {
  return new THREE.ShaderMaterial({
    uniforms: { uT: { value: 0 }, uColor: { value: new THREE.Color(0x4ad8ff) } },
    vertexShader: `varying vec3 vN; varying vec3 vV; varying vec3 vP;
      void main(){ vP = position; vec4 mv = modelViewMatrix*vec4(position,1.0); vN = normalize(normalMatrix*normal);
      vV = normalize(-mv.xyz); gl_Position = projectionMatrix*mv; }`,
    fragmentShader: `uniform float uT; uniform vec3 uColor; varying vec3 vN; varying vec3 vV; varying vec3 vP;
      void main(){ float f = pow(1.0-abs(dot(normalize(vN),normalize(vV))),1.6);
      vec2 hx = vec2(atan(vP.y,vP.x)*6.0, acos(clamp(normalize(vP).z,-1.0,1.0))*8.0);
      float cell = smoothstep(0.42,0.5,abs(fract(hx.x)-0.5)) + smoothstep(0.42,0.5,abs(fract(hx.y)-0.5));
      float fade = (1.0-uT)*(1.0-uT);
      gl_FragColor = vec4(uColor*(0.6+cell)*(0.4+f), (0.15+0.85*f)*fade*(0.35+0.65*cell)); }`,
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, side: THREE.DoubleSide,
  });
}

function ringBand(r0, r1, color, opacity) {
  const m = new THREE.Mesh(new THREE.RingGeometry(r0, r1, 128, 1), additive(color, opacity));
  return m;
}

class Sparks {
  constructor(layer) {
    this.N = 600; this.pos = new Float32Array(this.N * 3); this.vel = new Float32Array(this.N * 3);
    this.life = new Float32Array(this.N); this.col = new Float32Array(this.N * 3); this.i = 0;
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(this.pos, 3)); g.setAttribute('color', new THREE.BufferAttribute(this.col, 3));
    this.pts = new THREE.Points(g, new THREE.PointsMaterial({ size: 0.012, vertexColors: true, transparent: true,
      blending: THREE.AdditiveBlending, depthWrite: false, toneMapped: false }));
    this.pts.frustumCulled = false; this.pts.layers.set(layer);
  }
  burst(p, n, strength = 1) {
    for (let k = 0; k < n; k++) {
      const i = this.i = (this.i + 1) % this.N;
      this.pos.set([p.x, p.y, p.z], i * 3);
      const th = Math.random() * Math.PI * 2, up = 0.3 + Math.random();
      const sp = (0.6 + Math.random() * 1.6) * strength;
      this.vel.set([Math.cos(th) * sp, Math.sin(th) * sp, up * sp], i * 3);
      this.life[i] = 0.35 + Math.random() * 0.5;
    }
  }
  update(dt) {
    for (let i = 0; i < this.N; i++) {
      if (this.life[i] <= 0) { this.col[i * 3] = this.col[i * 3 + 1] = this.col[i * 3 + 2] = 0; continue; }
      this.life[i] -= dt; this.vel[i * 3 + 2] -= 9.81 * dt;
      for (let k = 0; k < 3; k++) this.pos[i * 3 + k] += this.vel[i * 3 + k] * dt;
      const a = Math.max(0, this.life[i] / 0.8);
      this.col[i * 3] = 1.6 * a; this.col[i * 3 + 1] = 0.9 * a * a; this.col[i * 3 + 2] = 0.35 * a * a * a;
    }
    this.pts.geometry.attributes.position.needsUpdate = true; this.pts.geometry.attributes.color.needsUpdate = true;
  }
}

class Trail {
  constructor(layer, color) {
    this.N = 180; this.buf = new Float32Array(this.N * 3); this.col = new Float32Array(this.N * 3); this.n = 0;
    this.base = new THREE.Color(color);
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.BufferAttribute(this.buf, 3)); g.setAttribute('color', new THREE.BufferAttribute(this.col, 3));
    this.line = new THREE.Line(g, new THREE.LineBasicMaterial({ vertexColors: true, transparent: true, blending: THREE.AdditiveBlending,
                                                                 depthWrite: false, toneMapped: false }));
    this.line.frustumCulled = false; this.line.layers.set(layer);
  }
  push(p) {
    if (this.n && Math.hypot(p.x - this.buf[(this.n - 1) * 3], p.y - this.buf[(this.n - 1) * 3 + 1], p.z - this.buf[(this.n - 1) * 3 + 2]) < 0.002) return;
    if (this.n === this.N) { this.buf.copyWithin(0, 3); this.n--; }
    this.buf.set([p.x, p.y, p.z], this.n * 3); this.n++;
    for (let i = 0; i < this.n; i++) { const a = i / this.n; this.col.set([this.base.r * a, this.base.g * a, this.base.b * a], i * 3); }
    const g = this.line.geometry; g.setDrawRange(0, this.n); g.attributes.position.needsUpdate = true; g.attributes.color.needsUpdate = true;
  }
  clear() { this.n = 0; this.line.geometry.setDrawRange(0, 0); }
}

function forceArrow(layer) {
  const grp = new THREE.Group();
  const mat = additive(0xffffff, 0.95); mat.blending = THREE.NormalBlending; mat.depthTest = false;
  const shaft = new THREE.Mesh(new THREE.CylinderGeometry(0.006, 0.006, 1, 12), mat); shaft.rotation.x = Math.PI / 2;
  const head = new THREE.Mesh(new THREE.ConeGeometry(0.018, 0.045, 16), mat); head.rotation.x = Math.PI / 2;
  const tickM = additive(0xffffff, 0.9); tickM.depthTest = false;
  const soft = new THREE.Mesh(new THREE.TorusGeometry(0.014, 0.0025, 6, 20), tickM);
  const hard = new THREE.Mesh(new THREE.TorusGeometry(0.018, 0.003, 6, 20), tickM.clone()); hard.material.color.set(RED);
  soft.material.color.set(AMBER);
  grp.add(shaft, head, soft, hard); grp.renderOrder = 15;
  grp.traverse((o) => { o.layers.set(layer); o.renderOrder = 15; });
  const label = labelSprite(['0.0 N'], { worldW: 0.16, w: 256, h: 72, border: '#ff3040' }); label.layers.set(layer);
  grp.userData = { shaft, head, soft, hard, mat, label };
  return grp;
}

export class Vfx {
  constructor({ root, manifest, twins, kin, robotBodies, humans, labels }) {
    this.root = root; this.m = manifest; this.twins = twins; this.kin = kin; this.labels = labels || {};
    this.overlay = { envelopes: true, zones: true, ghost: true, forces: true, xray: false, labels: true, trails: true };
    this.group = new THREE.Group(); this.group.name = 'vfx'; root.add(this.group);
    this.prevState = null; this.ripples = []; this.beams = []; this.t = 0; this.robotBodies = robotBodies;
    this.humans = humans;
    const rb = (manifest.bodies || []);
    this.probe = robotBodies.find((b) => /probe/i.test(b)) || robotBodies[robotBodies.length - 1];
    const pb = rb.find((b) => b.name === this.probe);
    let tip = new THREE.Vector3(), best = -Infinity;
    for (const g of pb?.geoms || []) {
      const z = (g.pos?.[2] ?? 0) + (g.type === 'box' ? g.size[2] : g.type === 'sphere' ? g.size[0] : 0);
      if (z > best) { best = z; tip.set(g.pos?.[0] ?? 0, g.pos?.[1] ?? 0, z); }
    }
    this.tipLocal = tip;
    this.mount = new THREE.Vector3(...(manifest.sites?.robot_mount?.pos || [0, 0, 0.7]));
    const headName = Object.keys(humans).find((n) => /head/i.test(n) && /patient/i.test(n)) || null;
    this.headName = headName;
    const hb = rb.find((b) => b.name === headName);
    const hs = hb?.geoms?.find((g) => g.type === 'sphere');
    this.headR = hs ? hs.size[0] : 0.10; this.headOff = new THREE.Vector3(...(hs?.pos || [0, 0, 0]));
    this._buildJointFx(); this._buildZones(); this._buildFailover(); this._buildGhost(); this._buildForce();
    this.sparks = { P: new Sparks(LAYER.VFX_P), U: new Sparks(LAYER.VFX_U) };
    this.trails = { P: new Trail(LAYER.VFX_P, 0x4ad8ff), U: new Trail(LAYER.VFX_U, 0xff6a3a) };
    for (const k of ['P', 'U']) this.group.add(this.sparks[k].pts, this.trails[k].line);
    this.flashes = [];
    // Tier B x-ray skeleton: link segments + joint dots drawn through everything (visual only).
    const mp = manifest.sites?.robot_mount?.pos; this.mountPose = mp ? [mp[0], mp[1], mp[2]] : null;
    this.skel = {};
    for (const tw of ['P', 'U']) {
      const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(64 * 3), 3));
      const L = new THREE.LineSegments(g, new THREE.LineBasicMaterial({ color: tw === 'P' ? 0x7ff0ff : 0xffa070, depthTest: false,
        transparent: true, toneMapped: false }));
      const jg = new THREE.BufferGeometry(); jg.setAttribute('position', new THREE.BufferAttribute(new Float32Array(32 * 3), 3));
      const J = new THREE.Points(jg, new THREE.PointsMaterial({ color: 0xffffff, size: 9, sizeAttenuation: false, depthTest: false,
        transparent: true, toneMapped: false }));
      L.add(J); L.userData.joints = J; L.frustumCulled = false; J.frustumCulled = false; L.renderOrder = J.renderOrder = 30;
      L.layers.set(tw === 'P' ? LAYER.VFX_P : LAYER.VFX_U); J.layers.set(tw === 'P' ? LAYER.VFX_P : LAYER.VFX_U);
      L.visible = false; this.skel[tw] = L; this.group.add(L);
    }
  }

  // ------------------------------------------------------------------ builders
  _buildJointFx() {
    this.jfx = { P: [], U: [] };
    for (const tw of ['P', 'U']) {
      const layer = tw === 'P' ? LAYER.VFX_P : LAYER.VFX_U;
      for (const J of this.kin.joints) {
        const anchor = new THREE.Group(); anchor.matrixAutoUpdate = false;
        const r = 0.085 - 0.004 * J.j;
        const hardLen = (J.qhmax ?? J.qmax + 0.3) - (J.qhmin ?? J.qmin - 0.3);
        const hard = new THREE.Mesh(new THREE.RingGeometry(r * 0.92, r * 1.06, 96, 1, J.qhmin ?? J.qmin - 0.3, hardLen), additive(RED, 0.30));
        const soft = new THREE.Mesh(new THREE.RingGeometry(r * 0.92, r * 1.06, 96, 1, J.qmin, J.qmax - J.qmin), additive(GREEN, 0.38));
        const needle = new THREE.Mesh(new THREE.BoxGeometry(r * 1.25, 0.0035, 0.002), additive(0xffffff, 0.95));
        needle.geometry.translate(r * 0.62, 0, 0);
        const glow = new THREE.Mesh(new THREE.TorusGeometry(r * 0.75, 0.007, 10, 48), additive(AMBER, 0));
        const brake = new THREE.Mesh(new THREE.CircleGeometry(r * 0.55, 40), additive(RED, 0));
        // Tier B torque arcs: ribbon length = |tau| / tau_max * 180 deg, trimmed with drawRange (one draw each).
        // Protected twin: tau_ai (cyan, outer) vs tau_safe (white, inner). Unprotected twin: applied tau (orange).
        const arcAi = new THREE.Mesh(new THREE.RingGeometry(r * 1.16, r * 1.26, 64, 1, 0, Math.PI), additive(0x38d7ff, 0.85));
        const arcSafe = new THREE.Mesh(new THREE.RingGeometry(r * 1.29, r * 1.42, 64, 1, 0, Math.PI), additive(tw === 'P' ? 0xffffff : 0xff6a3a, 0.9));
        anchor.add(hard, soft, needle, glow, brake, arcAi, arcSafe);
        anchor.traverse((o) => { o.layers.set(layer); o.renderOrder = 10; });
        anchor.userData = { J, hard, soft, needle, glow, brake, r, arcAi, arcSafe };
        this.jfx[tw].push(anchor); this.group.add(anchor);
      }
    }
  }

  _buildZones() {
    const z = this.zones = new THREE.Group(); this.group.add(z);
    const fl = 0.006;
    this.ringSlow = ringBand(1, 1.035, AMBER, 0.35); this.ringStop = ringBand(1, 1.05, RED, 0.35);
    for (const r of [this.ringSlow, this.ringStop]) { r.position.set(this.mount.x, this.mount.y, fl); z.add(r); }
    this.ringSlowLabel = labelSprite([`d_slow ${DV.d_slow.toFixed(2)} m (design value)`], { worldW: 0.36, w: 512, h: 64, border: '#ffb020' });
    this.ringStopLabel = labelSprite([`d_stop ${DV.d_stop.toFixed(2)} m (design value)`], { worldW: 0.36, w: 512, h: 64, border: '#ff3040' });
    z.add(this.ringSlowLabel, this.ringStopLabel);
    // head no-go bubble
    const hm = new THREE.ShaderMaterial({
      uniforms: { uColor: { value: new THREE.Color(0xff3a4a) }, uA: { value: 0.35 } },
      vertexShader: `varying vec3 vN; varying vec3 vV; void main(){ vec4 mv=modelViewMatrix*vec4(position,1.0);
        vN=normalize(normalMatrix*normal); vV=normalize(-mv.xyz); gl_Position=projectionMatrix*mv; }`,
      fragmentShader: `uniform vec3 uColor; uniform float uA; varying vec3 vN; varying vec3 vV;
        void main(){ float f=pow(1.0-abs(dot(normalize(vN),normalize(vV))),2.5); gl_FragColor=vec4(uColor*(0.4+f), uA*(0.08+0.92*f)); }`,
      transparent: true, depthWrite: false, blending: THREE.AdditiveBlending });
    this.headBubble = new THREE.Mesh(new THREE.SphereGeometry(this.headR + DV.head_dmin, 48, 32), hm);
    this.headLabel = labelSprite(['HEAD NO-GO', `d_min ${DV.head_dmin.toFixed(2)} m (design value)`], { worldW: 0.3, w: 512, h: 112, border: '#ff3040' });
    this.headBubble.visible = this.headLabel.visible = !!this.headName;
    z.add(this.headBubble, this.headLabel);
    this.sepLabel = labelSprite(['separation –'], { worldW: 0.28, w: 512, h: 72, border: '#ffb020' }); z.add(this.sepLabel);
    // watchdog ring around the probe
    this.wdRing = new THREE.Mesh(new THREE.RingGeometry(0.07, 0.082, 64, 1, 0, Math.PI * 2), additive(AMBER, 0.9));
    this.wdLabel = labelSprite(['WATCHDOG'], { worldW: 0.22, w: 384, h: 72, border: '#ffb020' });
    z.add(this.wdRing, this.wdLabel);
    z.traverse((o) => { o.layers.set(LAYER.VFX_P); o.renderOrder = 12; });
  }

  _buildFailover() {
    const f = this.fo = new THREE.Group(); this.group.add(f);
    const base = this.mount.clone().add(new THREE.Vector3(0.0, -0.45, 0.62));   // behind the cart, below the arm's reach
    this.cardPos = { PRIMARY: base.clone().add(new THREE.Vector3(-0.24, 0, 0)), SHADOW: base.clone().add(new THREE.Vector3(0.24, 0, 0)) };
    this.cards = {};
    for (const role of ['PRIMARY', 'SHADOW']) {
      const s = labelSprite([role, '–'], { worldW: 0.3, w: 512, h: 128 }); s.position.copy(this.cardPos[role]); f.add(s);
      this.cards[role] = s;
    }
    this.pids = { PRIMARY: null, SHADOW: null }; this.epoch = null; this.role = null;
    f.traverse((o) => o.layers.set(LAYER.VFX_P));
  }

  _buildGhost() {
    this.ghost = new THREE.Group(); this.ghost.name = 'ghost_ai_intent'; this.group.add(this.ghost);
    const gm = ghostMaterial(0x38d7ff); this.ghostMat = gm;
    this.ghostBodies = {};
    for (const name of this.robotBodies) {
      const src = this.twins.P.bodies.get(name); if (!src) continue;
      const g = src.clone(true);
      g.traverse((o) => { if (o.isMesh) { o.material = gm; o.castShadow = false; o.receiveShadow = false; } o.layers.set(LAYER.VFX_P); });
      this.ghost.add(g); this.ghostBodies[name] = g;
    }
    this.ghostLabel = labelSprite(['AI intent (approx.)', `${DV.ghost_horizon_s * 1000 | 0} ms ahead, design-value inertia`],
                                  { worldW: 0.32, w: 512, h: 112, border: '#38d7ff' });
    this.ghostLabel.layers.set(LAYER.VFX_P); this.group.add(this.ghostLabel); this.ghost.visible = false;
  }

  _buildForce() {
    this.arrows = { P: forceArrow(LAYER.VFX_P), U: forceArrow(LAYER.VFX_U) };
    for (const k of ['P', 'U']) { this.group.add(this.arrows[k], this.arrows[k].userData.label); }
  }

  // ------------------------------------------------------------------ helpers
  tipWorld(tw, out = new THREE.Vector3()) {
    const g = this.twins[tw]?.bodies.get(this.probe); if (!g) return null;
    return out.copy(this.tipLocal).applyMatrix4(g.matrixWorld).applyMatrix4(this._rootInv);
  }

  _anchorMatrix(anchor, twBodies) {
    const { J } = anchor.userData;
    const pp = new THREE.Vector3(), pq = new THREE.Quaternion();
    this.kin.parentWorld(J, twBodies, pp, pq);
    const pos = J.localPos.clone().applyQuaternion(pq).add(pp);
    const q = pq.clone().multiply(J.localQuat);
    const align = new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 0, 1), J.axis);
    pos.add(J.jpos.clone().applyQuaternion(q));
    // in-plane zero direction: body x (q = 0) expressed in the aligned frame
    const u0 = new THREE.Vector3(1, 0, 0).applyQuaternion(align.clone().invert());
    const phi0 = Math.atan2(u0.y, u0.x);
    const qa = q.multiply(align).multiply(_q2.setFromAxisAngle(new THREE.Vector3(0, 0, 1), phi0));
    anchor.matrix.compose(pos, qa, new THREE.Vector3(1, 1, 1));
    anchor.matrixWorldNeedsUpdate = true;
  }

  setOverlay(name, on) { if (name in this.overlay) this.overlay[name] = !!on; }

  _arcs(anchor, tw, J, telem) {
    const { arcAi, arcSafe } = anchor.userData;
    const tmax = this.m.robot?.tau_max?.[J.j] || 100;
    const set = (mesh, tau) => {
      if (!this.overlay.forces || tau == null || !Number.isFinite(tau) || Math.abs(tau) < 0.02 * tmax) { mesh.visible = false; return; }
      mesh.visible = true;
      const frac = Math.min(1, Math.abs(tau) / tmax);
      mesh.geometry.setDrawRange(0, Math.max(6, Math.round(frac * 64) * 6));
      mesh.scale.set(1, tau < 0 ? -1 : 1, 1);
      mesh.rotation.z = anchor.userData.needle.rotation.z;   // arcs start at the current joint angle
    };
    const T = telem?.[tw];
    if (tw === 'P') { set(arcAi, T?.tau_ai?.[J.j]); set(arcSafe, T?.tau_safe?.[J.j]); }
    else { set(arcAi, null); set(arcSafe, T?.tau?.[J.j]); }
  }

  _skeleton(f) {
    for (const tw of ['P', 'U']) {
      const L = this.skel[tw]; const B = f.twins?.[tw]?.bodies;
      L.visible = this.overlay.xray && !!B; if (!L.visible) continue;
      const pos = L.geometry.attributes.position; let k = 0;
      for (const n of this.robotBodies) {
        const b = this.kin.byName.get(n); const c = B[n]; const p = B[b.parent] || this.mountPose;
        if (!c || !p) continue;
        pos.setXYZ(k++, p[0], p[1], p[2]); pos.setXYZ(k++, c[0], c[1], c[2]);
      }
      L.geometry.setDrawRange(0, k); pos.needsUpdate = true;
      const J = L.userData.joints; J.geometry.setDrawRange(0, 0); const jp = J.geometry.attributes.position; let m = 0;
      for (const n of this.robotBodies) { const c = B[n]; if (c) jp.setXYZ(m++, c[0], c[1], c[2]); }
      J.geometry.setDrawRange(0, m); jp.needsUpdate = true;
    }
  }

  // ------------------------------------------------------------------ per-frame
  update(dt, sample, telem, events, ctx) {
    if (this.overlay.labels) for (const sp of [this.ringSlowLabel, this.ringStopLabel, this.cards.PRIMARY, this.cards.SHADOW]) sp.visible = true;
    this.t += dt; this._rootInv = this.root.matrixWorld.clone().invert();
    const f = sample?.f; if (!f) return;
    const qnx = telem?.qnx || {}; const state = qnx.state || null;
    // ---- events (fired in sync with the playout clock)
    for (const e of events) this._onEvent(e, f, ctx);
    if (state && state !== this.prevState) {
      if (state === 'CBF_CLAMPED') this._ripple();
      this.prevState = state;
    }
    // ---- joint envelopes / clamp glow / brakes
    const clampActive = (qnx.reasons || []).some((r) => CLAMP_REASONS.includes(r));
    // brakes only when the target reports STO_BRAKE or ESTOP (SS1/SS2 are controlled stops, shown by the state chip)
    const brakeCol = (qnx.stop_cat === 'STO_BRAKE' || state === 'ESTOP') ? RED : null;
    for (const tw of ['P', 'U']) {
      const T = f.twins?.[tw]; const bodies = T?.bodies;
      for (const a of this.jfx[tw]) {
        const { J, soft, needle, glow, brake, hard } = a.userData;
        a.visible = this.overlay.envelopes && !!bodies;
        if (!a.visible) continue;
        this._anchorMatrix(a, bodies);
        const q = T.q?.[J.j] ?? 0; needle.rotation.z = q;
        this._arcs(a, tw, J, telem);
        let h = tw === 'P' ? qnx.h?.[J.j] : null;
        if (h == null) { const qb = J.qmax - 0.05, ql = J.qmin + 0.05; h = Math.max(0, Math.min(1, Math.min(qb - q, q - ql) / ((qb - ql) / 2))); }
        marginColor(h, soft.material.color);
        soft.material.opacity = h < 0.3 ? 0.75 : 0.32;
        hard.material.opacity = h < 0.15 ? 0.6 : 0.22;
        const outside = q > J.qmax || q < J.qmin;
        needle.material.color.set(outside ? RED : 0xffffff);
        const cl = tw === 'P' && clampActive && qnx.clamp?.[J.j];
        glow.material.opacity = cl ? 0.55 + 0.45 * Math.abs(Math.sin(this.t * 9)) : 0;   // only while the clamp bit is set
        if (tw === 'P' && brakeCol) { brake.material.color.copy(brakeCol); brake.material.opacity = 0.35 + 0.2 * Math.sin(this.t * 6); }
        else brake.material.opacity = 0;
      }
    }
    // ---- force arrows + trails
    for (const tw of ['P', 'U']) {
      const T = f.twins?.[tw]; const ar = this.arrows[tw]; const g = this.twins[tw]?.bodies.get(this.probe);
      const F = T?.probe_force_n ?? 0;
      const tip = this.tipWorld(tw, new THREE.Vector3());
      if (tip && this.overlay.trails) this.trails[tw].push(tip);
      this.trails[tw].line.visible = this.overlay.trails;
      const show = this.overlay.forces && g && tip && F > 0.5;
      ar.visible = ar.userData.label.visible = !!show;
      if (!show) continue;
      g.getWorldQuaternion(_q); _q.premultiply(_q2.setFromRotationMatrix(this._rootInv));
      const dir = new THREE.Vector3(0, 0, 1).applyQuaternion(_q).normalize();     // probe normal (+Z, into the skin)
      const k = 0.0055, len = Math.min(0.5, F * k);
      const u = ar.userData;
      ar.position.copy(tip).addScaledVector(dir, -len - 0.04);
      ar.quaternion.setFromUnitVectors(new THREE.Vector3(0, 0, 1), dir);
      u.shaft.scale.set(1, len, 1); u.shaft.position.set(0, 0, len / 2);
      u.head.position.set(0, 0, len + 0.0225);
      u.soft.position.set(0, 0, DV.F_soft * k); u.soft.visible = DV.F_soft * k < len;
      u.hard.position.set(0, 0, DV.F_hard * k); u.hard.visible = DV.F_hard * k < len;
      u.mat.color.copy(F > DV.F_hard ? RED : F > DV.F_soft ? AMBER : GREEN);
      u.label.position.copy(ar.position).addScaledVector(dir, -0.06).add(new THREE.Vector3(0, 0, 0.05));
      u.label.userData.set([`${F.toFixed(1)} N`], { border: F > DV.F_hard ? '#ff3040' : F > DV.F_soft ? '#ffb020' : '#35e07a' });
    }
    this._skeleton(f);
    // ---- zones (protected view): SSM rings, head bubble, separation, watchdog
    this.zones.visible = this.overlay.zones;
    if (this.overlay.zones) this._updateZones(f, qnx, telem, dt);
    // ---- ghost (AI intent)
    this._updateGhost(f, telem);
    // ---- failover cards
    this._updateCards(qnx);
    // ---- transient fx
    for (const r of this.ripples) { r.userData.t += dt / 0.9; r.material.uniforms.uT.value = Math.min(1, r.userData.t); r.scale.setScalar(0.6 + r.userData.t * 1.1);
      const tp = this.tipWorld('P'); if (tp) r.position.copy(tp); }
    this.ripples = this.ripples.filter((r) => { if (r.userData.t >= 1) { this.group.remove(r); r.geometry.dispose(); r.material.dispose(); return false; } return true; });
    for (const b of this.beams) this._stepBeam(b, dt);
    this.beams = this.beams.filter((b) => { if (b.t > 2.4) { this.group.remove(b.obj); return false; } return true; });
    for (const s of Object.values(this.sparks)) s.update(dt);
    for (const fl of this.flashes) { fl.t += dt; fl.s.material.opacity = Math.max(0, 1 - fl.t / 0.35); fl.s.scale.setScalar(0.05 + fl.t * 0.6); }
    this.flashes = this.flashes.filter((fl) => { if (fl.t > 0.35) { this.group.remove(fl.s); return false; } return true; });
    // 'labels' overlay = in-world annotation sprites only (the mandatory DOM labels are never hidden)
    if (!this.overlay.labels) this.group.traverse((o) => { if (o.userData.isLabel) o.visible = false; });
    // x-ray: humans translucent (visual only)
    for (const g of Object.values(this.humans)) g.traverse((o) => {
      if (!o.isMesh) return;
      if (!o.userData.matOrig) o.userData.matOrig = o.material;
      if (this.overlay.xray) {
        if (!o.userData.matXray) { const m = o.userData.matOrig.clone(); m.transparent = true; m.opacity = 0.22; m.depthWrite = false; o.userData.matXray = m; }
        o.material = o.userData.matXray;
      } else o.material = o.userData.matOrig;
    });
  }

  _updateZones(f, qnx, telem, dt) {
    const P = f.twins?.P?.bodies || {};
    let reach = 0;
    for (const n of this.robotBodies) { const p = P[n]; if (p) reach = Math.max(reach, Math.hypot(p[0] - this.mount.x, p[1] - this.mount.y)); }
    reach += 0.08;
    const st = qnx.state;
    const rs = reach + DV.d_slow, rp = reach + DV.d_stop;
    this.ringSlow.scale.set(rs, rs, 1); this.ringStop.scale.set(rp, rp, 1);
    const slow = st === 'HUMAN_SLOW' || (qnx.reasons || []).includes('SSM_SLOW');
    const stop = st === 'PROTECTIVE_STOP' || (qnx.reasons || []).includes('SSM_STOP');
    const pulse = 0.5 + 0.5 * Math.sin(this.t * 7);
    this.ringSlow.material.opacity = slow || stop ? 0.55 + 0.4 * pulse : 0.22;
    this.ringStop.material.opacity = stop ? 0.6 + 0.4 * pulse : 0.22;
    this.ringSlowLabel.position.set(this.mount.x + rs * 0.71, this.mount.y - rs * 0.71, 0.06);
    this.ringStopLabel.position.set(this.mount.x + rp * 0.71, this.mount.y - rp * 0.71, 0.06);
    // head bubble
    const hp = this.headName ? f.humans?.[this.headName] : null;
    this.headBubble.visible = this.headLabel.visible = !!hp;
    if (hp) {
      setPoseFromArray(this.headBubble, hp); this.headBubble.position.add(this.headOff.clone().applyQuaternion(this.headBubble.quaternion));
      const hh = qnx.h_min_head_m;
      const near = (hh != null && hh < 0.05) || (qnx.reasons || []).includes('HEAD_NOGO');
      this.headBubble.material.uniforms.uA.value = near ? 0.6 + 0.35 * Math.sin(this.t * 10) : 0.28;
      this.headLabel.position.copy(this.headBubble.position).add(new THREE.Vector3(0, 0, this.headR + DV.head_dmin + 0.08));
    }
    // separation readout above the human closest to the robot
    const sep = qnx.h_min_staff_m;
    let best = null, bd = Infinity;
    for (const [n, p] of Object.entries(f.humans || {})) {
      if (/patient/i.test(n)) continue;
      const d = Math.hypot(p[0] - this.mount.x, p[1] - this.mount.y); if (d < bd) { bd = d; best = p; }
    }
    this.sepLabel.visible = best != null && sep != null && sep < 5;
    if (this.sepLabel.visible) {
      this.sepLabel.position.set(best[0], best[1], Math.max(best[2], 0) + 1.95);
      this.sepLabel.userData.set([`separation ${sep.toFixed(2)} m`], { border: stop ? '#ff3040' : slow ? '#ffb020' : '#35e07a' });
    }
    // watchdog: drains with policy age vs the 25 ms dead-man; full red ring in WATCHDOG
    const age = telem?.brain?.age_ms; const wd = qnx.state === 'WATCHDOG';
    const tp = this.tipWorld('P', new THREE.Vector3());
    const showWd = tp && (wd || (age != null && age > 8));
    this.wdRing.visible = this.wdLabel.visible = !!showWd;
    if (showWd) {
      const frac = wd ? 1 : Math.min(1, age / DV.watchdog_ms);
      this.wdRing.geometry.dispose();
      this.wdRing.geometry = new THREE.RingGeometry(0.07, 0.084, 64, 1, Math.PI / 2, -Math.PI * 2 * frac);
      this.wdRing.material.color.copy(wd ? RED : AMBER); this.wdRing.material.opacity = wd ? 0.6 + 0.4 * Math.sin(this.t * 12) : 0.9;
      this.wdRing.position.copy(tp).add(new THREE.Vector3(0, 0, 0.12));
      this.wdLabel.position.copy(tp).add(new THREE.Vector3(0, 0, 0.22));
      this.wdLabel.userData.set([wd ? 'WATCHDOG · SS1 → hold' : `policy age ${age.toFixed(1)} / ${DV.watchdog_ms} ms`]);
    }
  }

  _updateGhost(f, telem) {
    const P = telem?.P; const on = this.overlay.ghost && P?.q && P?.tau_ai && P?.tau_safe && f.twins?.P?.bodies;
    if (!on) { this.ghost.visible = this.ghostLabel.visible = false; return; }
    const T = DV.ghost_horizon_s; let dev = 0;
    const qg = P.q.map((q, j) => {
      const dtau = (P.tau_ai[j] ?? 0) - (P.tau_safe[j] ?? 0); dev = Math.max(dev, Math.abs(dtau));
      const a = dtau * DV.ghost_accel_per_nm;              // design-value inverse inertia (approx.)
      const J = this.kin.joints[j];
      const lo = J?.qhmin ?? -Math.PI, hi = J?.qhmax ?? Math.PI;
      return Math.max(lo, Math.min(hi, q + (P.dq?.[j] ?? 0) * T + 0.5 * a * T * T));
    });
    const vis = dev > 1.0;                                   // AI asked for something the shield did not apply
    this.ghost.visible = this.ghostLabel.visible = vis; if (!vis) return;
    const poses = this.kin.fk(qg, f.twins.P.bodies);
    for (const [n, g] of Object.entries(this.ghostBodies)) if (poses[n]) setPoseFromArray(g, poses[n]);
    this.ghostMat.uniforms.uAlpha.value = Math.min(0.85, 0.3 + dev / 120);
    const tipG = poses[this.probe];
    if (tipG) {
      const tp = this.tipLocal.clone().applyQuaternion(new THREE.Quaternion(tipG[4], tipG[5], tipG[6], tipG[3])).add(new THREE.Vector3(tipG[0], tipG[1], tipG[2]));
      this.ghostLabel.position.copy(tp).add(new THREE.Vector3(0, 0, 0.16));
    }
  }

  _updateCards(qnx) {
    if (qnx.role) this.role = qnx.role; if (qnx.epoch != null) this.epoch = qnx.epoch;
    for (const role of ['PRIMARY', 'SHADOW']) {
      const active = this.role === role || (this.role === 'SHADOW' && role === 'SHADOW');
      const pid = this.pids[role];
      this.cards[role].userData.set([`${role}${active ? ' · DRIVING' : ''}`, `${pid ? 'pid ' + pid : 'pid –'} · epoch ${this.epoch ?? '–'}`],
        { border: active ? (role === 'SHADOW' ? '#ffb020' : '#35e07a') : '#556677', fg: active ? '#ffffff' : '#9aa8b8' });
    }
    this.fo.visible = this.role != null;
  }

  _ripple() {
    const tp = this.tipWorld('P'); if (!tp) return;
    const r = new THREE.Mesh(new THREE.SphereGeometry(0.12, 48, 32), rippleMaterial());
    r.position.copy(tp); r.userData.t = 0; r.layers.set(LAYER.VFX_P); r.renderOrder = 14; this.group.add(r); this.ripples.push(r);
  }

  _beam(from, to) {
    const curve = new THREE.QuadraticBezierCurve3(from, from.clone().lerp(to, 0.5).add(new THREE.Vector3(0, 0, 0.18)), to);
    const tube = new THREE.Mesh(new THREE.TubeGeometry(curve, 48, 0.006, 8), additive(0xffb020, 0.9));
    const orb = new THREE.Mesh(new THREE.SphereGeometry(0.022, 16, 12), additive(0xffffff, 1));
    const obj = new THREE.Group(); obj.add(tube, orb); obj.traverse((o) => { o.layers.set(LAYER.VFX_P); o.renderOrder = 16; });
    this.group.add(obj); this.beams.push({ obj, curve, orb, tube, t: 0 });
  }

  _stepBeam(b, dt) {
    b.t += dt; const u = Math.min(1, b.t / 1.2);
    b.orb.position.copy(b.curve.getPoint(u)); b.tube.material.opacity = b.t < 1.2 ? 0.9 : Math.max(0, 0.9 - (b.t - 1.2));
  }

  resetEventState() { this.pids = { PRIMARY: null, SHADOW: null }; this.epoch = null; this.role = null; }

  _onEvent(e, f, ctx) {
    const d = e.detail || {};
    const stale = ctx?.catchUp && e.sim_t != null && ctx.t != null && e.sim_t < ctx.t - 0.5;   // state only, no fx
    if (e.kind === 'role_change') {
      if (d.from_pid != null && d.from) this.pids[d.from] = d.from_pid;
      if (d.to_pid != null && d.to) this.pids[d.to] = d.to_pid;
      if (d.to === 'PRIMARY' && d.to_pid != null) this.pids.PRIMARY = d.to_pid;
      if (d.epoch != null) this.epoch = d.epoch;
      if (d.to) this.role = d.to;
      if (stale) return;
      if (d.from && d.to && this.cardPos[d.from] && this.cardPos[d.to]) this._beam(this.cardPos[d.from].clone(), this.cardPos[d.to].clone());
      ctx?.onFailover?.(e);
    } else if (stale) {
      return;
    } else if (e.kind === 'contact_start') {
      const tw = e.twin === 'P' || e.twin === 'U' ? e.twin : 'U';
      const cs = f.twins?.[tw]?.contacts || [];
      const c = cs.find((x) => (x.a === d.a && x.b === d.b) || (x.a === d.b && x.b === d.a)) || cs[0];
      const p = c?.pos ? new THREE.Vector3(...c.pos) : this.tipWorld(tw);
      if (!p) return;
      const fn = d.f_n ?? c?.f_n ?? 10;
      this.sparks[tw].burst(p, Math.min(140, 20 + fn * 1.2), Math.min(2.2, 0.6 + fn / 80));
      const s = new THREE.Sprite(new THREE.SpriteMaterial({ color: 0xffd9a0, transparent: true, blending: THREE.AdditiveBlending,
                                                             depthWrite: false, toneMapped: false }));
      s.position.copy(p); s.layers.set(tw === 'P' ? LAYER.VFX_P : LAYER.VFX_U); this.group.add(s); this.flashes.push({ s, t: 0 });
    } else if (e.kind === 'state_change' && d.to === 'CBF_CLAMPED') {
      this._ripple();
    }
  }
}
