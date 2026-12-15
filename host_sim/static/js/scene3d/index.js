// AEGIS render-3d: game-quality three.js view of the simulated ICU bay (contract §5.13).
//
//   import { mountScene3D, Scene3DUnavailable } from '/static/js/scene3d/index.js';
//   const h = await mountScene3D(containerEl, { manifest, quality: 'high'|'medium'|'low', split: true,
//                                               labels, assetBase: '/static/assets/' });
//   h.pushPose(frame); h.pushTelem(frame); h.pushEvent(ev);       // §5.6 frames; 50 ms playout delay
//   h.setCamera(name); h.setSplit(bool); h.setOverlay(name, bool); // envelopes|zones|ghost|forces|xray|labels|trails
//   h.setReplay({ run_id, speed } | null); h.info(); h.screenshot(); h.dispose();
//   Extensions (documented in docs/mega/requests/render-3d.md): h.setQuality(tier), h.seek(t), h.cameras().
//
// The module never opens sockets and fetches nothing but files under `assetBase` (meshes, HDRI).
// Throws Scene3DUnavailable when no WebGL2 context can be created (ui-front then shows #scene2d).
import * as THREE from './vendor/three/three.module.js';
import { OrbitControls } from './vendor/three/addons/controls/OrbitControls.js';
import { RGBELoader } from './vendor/three/addons/loaders/RGBELoader.js';
import { RoomEnvironment } from './vendor/three/addons/environments/RoomEnvironment.js';
import { EffectComposer } from './vendor/three/addons/postprocessing/EffectComposer.js';
import { RenderPass } from './vendor/three/addons/postprocessing/RenderPass.js';
import { GTAOPass } from './vendor/three/addons/postprocessing/GTAOPass.js';
import { UnrealBloomPass } from './vendor/three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from './vendor/three/addons/postprocessing/OutputPass.js';
import { buildWorld, LAYER, setPoseFromArray, setLayerDeep, quatFromWxyz } from './world.js';
import { Playout, PLAYOUT_DELAY_S } from './playout.js';
import { Kinematics } from './kinematics.js';
import { Vfx, DV } from './vfx.js';
import { Overlay } from './overlay.js';

export class Scene3DUnavailable extends Error {
  constructor(msg) { super(msg); this.name = 'Scene3DUnavailable'; }
}
export const VERSION = 'render-3d 1.0 (three r170)';
export const DESIGN_VALUES = DV;
const QUALITY = {
  high: { pr: 1.5, samples: 4, shadows: true, ao: true, bloom: true },
  medium: { pr: 1.0, samples: 4, shadows: true, ao: false, bloom: true },
  low: { pr: 1.0, samples: 0, shadows: false, ao: false, bloom: false },
};
const SOFTWARE_RE = /swiftshader|llvmpipe|softpipe|software|basic render/i;

function probeWebGL(canvas) {
  let gl = null;
  try { gl = canvas.getContext('webgl2', { antialias: false, powerPreference: 'high-performance', alpha: false, stencil: false }); } catch (e) { gl = null; }
  if (!gl) throw new Scene3DUnavailable('WebGL2 is not available in this browser');
  const ext = gl.getExtension('WEBGL_debug_renderer_info');
  const renderer = ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER);
  const vendor = ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR);
  return { gl, renderer: String(renderer), vendor: String(vendor), gpu: !SOFTWARE_RE.test(String(renderer)) };
}

export async function mountScene3D(container, opts = {}) {
  if (!container) throw new Scene3DUnavailable('no container element');
  const manifest = opts.manifest;
  if (!manifest || !Array.isArray(manifest.bodies)) throw new Scene3DUnavailable('manifest missing or has no bodies');
  const assetBase = opts.assetBase || '/static/assets/';
  let quality = QUALITY[opts.quality] ? opts.quality : 'high';
  let split = opts.split !== false;
  if (getComputedStyle(container).position === 'static') container.style.position = 'relative';

  const canvas = document.createElement('canvas');
  Object.assign(canvas.style, { display: 'block', width: '100%', height: '100%', outline: 'none' });
  canvas.className = 'scene3d-canvas';
  const probe = probeWebGL(canvas);
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ canvas, context: probe.gl, antialias: false, powerPreference: 'high-performance' });
  } catch (e) { throw new Scene3DUnavailable(`WebGL renderer init failed: ${e.message || e}`); }
  container.appendChild(canvas);
  renderer.toneMapping = THREE.ACESFilmicToneMapping; renderer.toneMappingExposure = 0.85;
  renderer.info.autoReset = false;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.setClearColor(0x0b0f14, 1);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x0b0f14);
  const overlay = new Overlay(container);
  overlay.setLabels(opts.labels || manifest.labels || {}, manifest.fixture || null);

  // ---------------------------------------------------------------- environment (HDRI, CC0 Poly Haven)
  const pmrem = new THREE.PMREMGenerator(renderer);
  let envSource = 'none';
  try {
    const hdr = await new RGBELoader().loadAsync(`${assetBase.replace(/\/?$/, '/')}env/hospital_room_1k.hdr`);
    hdr.mapping = THREE.EquirectangularReflectionMapping;
    scene.environment = pmrem.fromEquirectangular(hdr).texture; hdr.dispose();
    envSource = 'hdri:hospital_room_1k (Poly Haven, CC0)';
  } catch (e) {
    scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
    envSource = `procedural RoomEnvironment (HDRI failed: ${e.message || e})`;
  }
  scene.environmentIntensity = 0.4;
  scene.environmentRotation = new THREE.Euler(0, Math.PI * 0.5, 0);

  const world = await buildWorld(manifest, { assetBase, quality });
  scene.add(world.root);
  overlay.setErrors(world.errors);

  // ---------------------------------------------------------------- cameras
  const camP = new THREE.PerspectiveCamera(50, 1, 0.03, 40), camU = new THREE.PerspectiveCamera(50, 1, 0.03, 40);
  for (const [c, own, vfx] of [[camP, LAYER.P, LAYER.VFX_P], [camU, LAYER.U, LAYER.VFX_U]]) {
    c.layers.set(LAYER.SHARED); c.layers.enable(own); c.layers.enable(vfx); c.layers.enable(LAYER.VFX_BOTH);
  }
  const orbitCam = new THREE.PerspectiveCamera(50, 1, 0.03, 40);
  const controls = new OrbitControls(orbitCam, canvas);
  controls.enableDamping = true; controls.dampingFactor = 0.08; controls.maxDistance = 6; controls.minDistance = 0.3;
  const toThree = (p) => new THREE.Vector3(p[0], p[1], p[2]).applyMatrix4(world.root.matrixWorld);
  world.root.updateMatrixWorld(true);
  const focusW = manifest.scan_windows ? Object.values(manifest.scan_windows)[0]?.pos_w : null;
  const focus = toThree(focusW || manifest.sites?.robot_mount?.pos || [0, 0, 0.9]);
  const mountPt = toThree(manifest.sites?.robot_mount?.pos || [0, 0, 0.7]);
  const camDefs = new Map();
  for (const c of manifest.cameras || []) {
    const q = new THREE.Quaternion().setFromRotationMatrix(world.root.matrixWorld).multiply(quatFromWxyz(c.quat));
    camDefs.set(c.name, { pos: toThree(c.pos), quat: q, fov: c.fovy || 45 });
  }
  const builtin = ['orbit', 'cinematic', 'cinematic_failover'];
  let camMode = opts.camera || (camDefs.has('cam_hero') ? 'cam_hero' : 'orbit');
  let failoverShot = null;               // {t0, from: {pos, quat}} while the failover push-in runs
  orbitCam.position.copy(camDefs.get('cam_hero')?.pos || focus.clone().add(new THREE.Vector3(1.4, 1.2, 1.4)));
  controls.target.copy(focus); controls.update();
  const rig = { pos: new THREE.Vector3(), quat: new THREE.Quaternion(), fov: 50 };
  const tmpM = new THREE.Matrix4();

  function cinematicPose(t, out) {
    const a = 0.55 + 0.35 * Math.sin(t * 0.07), r = 1.75;
    out.pos.set(focus.x + Math.cos(a) * r, focus.y + 0.75 + 0.15 * Math.sin(t * 0.11), focus.z + Math.sin(a) * r);
    tmpM.lookAt(out.pos, focus.clone().add(new THREE.Vector3(0, -0.05, 0)), new THREE.Vector3(0, 1, 0));
    out.quat.setFromRotationMatrix(tmpM); out.fov = 42;
  }
  function failoverPose(u, out) {        // push-in toward the arm + probe, 3/4 from the cart side
    const tgt = mountPt.clone().lerp(focus, 0.55).add(new THREE.Vector3(0, 0.12, 0));
    const far = tgt.clone().add(new THREE.Vector3(0.9, 0.55, -0.95)), near = tgt.clone().add(new THREE.Vector3(0.45, 0.22, -0.5));
    const e = u * u * (3 - 2 * u);
    out.pos.copy(far).lerp(near, e);
    tmpM.lookAt(out.pos, tgt, new THREE.Vector3(0, 1, 0)); out.quat.setFromRotationMatrix(tmpM); out.fov = 38 - 6 * e;
  }
  function updateRig(now) {
    if (failoverShot) {
      const u = (now - failoverShot.t0) / 5.0;
      if (u >= 1) failoverShot = null;
      else {
        const target = { pos: new THREE.Vector3(), quat: new THREE.Quaternion(), fov: 40 };
        failoverPose(Math.min(1, u * 1.4), target);
        const blend = Math.min(1, u * 4);
        rig.pos.copy(failoverShot.from.pos).lerp(target.pos, blend); rig.quat.copy(failoverShot.from.quat).slerp(target.quat, blend);
        rig.fov = failoverShot.from.fov + (target.fov - failoverShot.from.fov) * blend; return;
      }
    }
    if (camMode === 'orbit') { controls.update(); rig.pos.copy(orbitCam.position); rig.quat.copy(orbitCam.quaternion); rig.fov = 50; }
    else if (camMode === 'cinematic' || camMode === 'cinematic_failover') cinematicPose(now, rig);
    else { const d = camDefs.get(camMode); if (d) { rig.pos.copy(d.pos); rig.quat.copy(d.quat); rig.fov = d.fov; } }
  }
  function triggerFailoverShot(now) {
    failoverShot = { t0: now, from: { pos: rig.pos.clone(), quat: rig.quat.clone(), fov: rig.fov } };
  }

  // ---------------------------------------------------------------- post-processing (one composer per view)
  let size = { w: 1, h: 1 };
  let composers = { P: null, U: null };
  const passes = { P: {}, U: {} };
  function makeComposer(key, cam, w, h) {
    const Q = QUALITY[quality];
    const pr = Math.min(window.devicePixelRatio || 1, Q.pr);
    const rt = new THREE.WebGLRenderTarget(Math.max(1, w * pr), Math.max(1, h * pr), { type: THREE.HalfFloatType, samples: Q.samples });
    const c = new EffectComposer(renderer, rt);
    c.setPixelRatio(pr); c.setSize(w, h);
    c.addPass(new RenderPass(scene, cam));
    if (Q.ao) {
      const ao = new GTAOPass(scene, cam, w * pr, h * pr);
      ao.output = GTAOPass.OUTPUT.Default; ao.blendIntensity = 0.85;
      ao.updateGtaoMaterial({ radius: 0.35, distanceExponent: 1.5, thickness: 1.0, scale: 1.0, samples: 12 });
      ao.updatePdMaterial({ lumaPhi: 10, depthPhi: 2, normalPhi: 3, radius: 6, rings: 2, samples: 12 });
      c.addPass(ao); passes[key].ao = ao;
    }
    if (Q.bloom) { const b = new UnrealBloomPass(new THREE.Vector2(w, h), 0.32, 0.55, 0.92); c.addPass(b); passes[key].bloom = b; }
    c.addPass(new OutputPass());
    return c;
  }
  function rebuildComposers() {
    for (const k of ['P', 'U']) { composers[k]?.renderTarget1?.dispose(); composers[k]?.renderTarget2?.dispose(); composers[k]?.dispose?.(); passes[k] = {}; }
    const vw = split ? Math.floor(size.w / 2) : size.w;
    composers = { P: makeComposer('P', camP, vw, size.h), U: split ? makeComposer('U', camU, size.w - vw, size.h) : null };
    renderer.shadowMap.enabled = QUALITY[quality].shadows;
    scene.traverse((o) => { if (o.material) [].concat(o.material).forEach((m) => { m.needsUpdate = true; }); });
  }
  function resize() {
    const r = container.getBoundingClientRect();
    const w = Math.max(2, Math.floor(r.width)), h = Math.max(2, Math.floor(r.height));
    if (w === size.w && h === size.h && composers.P) return;
    size = { w, h };
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, QUALITY[quality].pr));
    renderer.setSize(w, h, false);
    rebuildComposers(); overlay.layout(split, w);
  }
  const ro = new ResizeObserver(() => resize()); ro.observe(container);
  resize();

  // ---------------------------------------------------------------- twins (created on the first pose frame)
  const playout = new Playout();
  const twins = { P: { bodies: new Map() }, U: { bodies: new Map() } };
  const humans = {};
  let kin = null, vfx = null, robotBodies = [];
  function classify(frame) {
    const pNames = new Set(Object.keys(frame.twins?.P?.bodies || {}));
    const hNames = new Set(Object.keys(frame.humans || {}));
    robotBodies = manifest.bodies.map((b) => b.name).filter((n) => pNames.has(n));
    for (const n of robotBodies) {
      const tpl = world.templates.get(n); if (!tpl) continue;
      for (const tw of ['P', 'U']) {
        const g = tpl.clone(true); g.name = `${tw}:${n}`; setLayerDeep(g, tw === 'P' ? LAYER.P : LAYER.U);
        g.traverse((o) => { if (o.isMesh) { o.castShadow = true; o.receiveShadow = true; } });
        world.root.add(g); twins[tw].bodies.set(n, g);
      }
    }
    for (const n of hNames) {
      const tpl = world.templates.get(n); if (!tpl) continue;
      setLayerDeep(tpl, LAYER.SHARED); tpl.traverse((o) => { if (o.isMesh) { o.castShadow = true; o.receiveShadow = true; } });
      world.root.add(tpl); humans[n] = tpl;
    }
    kin = new Kinematics(manifest, robotBodies, world.worldOf);
    vfx = new Vfx({ root: world.root, manifest, twins, kin, robotBodies, humans, labels: opts.labels });
    for (const [k, v] of Object.entries(pendingOverlay)) vfx.setOverlay(k, v);
    rebuildComposers();
  }
  const pendingOverlay = {};

  // ---------------------------------------------------------------- loop
  let raf = 0, last = performance.now(), disposed = false;
  const fpsHist = []; let frames = 0, lastSample = null, lastTelem = null;
  let paused = false, lastT = null;
  function applySample(s) {
    if (!s) return;
    for (const tw of ['P', 'U']) {
      const T = s.f.twins?.[tw]; if (!T) continue;
      for (const [n, g] of twins[tw].bodies) { const p = T.bodies?.[n]; if (p) setPoseFromArray(g, p); g.visible = !!p; }
    }
    for (const [n, g] of Object.entries(humans)) { const p = s.f.humans?.[n]; if (p) setPoseFromArray(g, p); }
  }
  function renderOnce(dt) {
    const now = performance.now() / 1000;
    const t = playout.now();
    const s = playout.sample(t);
    if (s && !kin) classify(s.f);
    applySample(s);
    if (kin && s?.f?.twins?.P) kin.learn(s.f.twins.P);
    const tel = playout.telemAt(t);
    // Scrubbing backwards: forget fired events and replay their state (role/pids/epoch) up to t without
    // re-triggering transient effects for events more than 0.5 s in the past.
    let catchUp = false;
    if (t != null && lastT != null && t < lastT - 0.1) { playout.firedEventIds.clear(); vfx?.resetEventState(); catchUp = true; }
    if (t != null) lastT = t;
    const evs = playout.due(t);
    for (const e of evs) if (!catchUp && e.kind === 'role_change' && (camMode === 'cinematic' || camMode === 'cinematic_failover')) triggerFailoverShot(now);
    scene.updateMatrixWorld();
    if (vfx) vfx.update(Math.min(0.1, dt), s, tel, evs, { catchUp, t });
    world.mats.update(now, (s?.f?.twins?.P?.probe_force_n ?? 0) > 1);
    playout.trim(t);
    lastSample = s; lastTelem = tel;
    overlay.update({ telem: tel, replay: playout.replay });
    overlay.updatePhase(tel, manifest.robot);
    updateRig(now);
    for (const c of [camP, camU]) { c.position.copy(rig.pos); c.quaternion.copy(rig.quat); c.fov = rig.fov; }
    const vw = split ? Math.floor(size.w / 2) : size.w;
    renderer.info.reset();
    renderer.setScissorTest(true);
    const views = split ? [['U', camU, 0, vw], ['P', camP, vw, size.w - vw]] : [['P', camP, 0, size.w]];
    for (const [k, cam, x, w] of views) {
      // Narrow split views keep (most of) the horizontal field of view of the shot so both arms stay framed.
      cam.aspect = w / size.h;
      const base = rig.fov * Math.PI / 180, widen = Math.max(1, 1.45 / cam.aspect);
      cam.fov = Math.min(80, 2 * Math.atan(Math.tan(base / 2) * widen) * 180 / Math.PI); cam.updateProjectionMatrix();
      renderer.setViewport(x, 0, w, size.h); renderer.setScissor(x, 0, w, size.h);
      composers[k].render(dt);
    }
    renderer.setScissorTest(false);
  }
  function tick() {
    if (disposed) return;
    raf = requestAnimationFrame(tick);
    const n = performance.now(); const dt = (n - last) / 1000; last = n;
    fpsHist.push(dt); if (fpsHist.length > 120) fpsHist.shift();
    if (paused) return;
    try { renderOnce(dt); frames++; } catch (e) { console.error('[scene3d] frame failed', e); }
  }
  raf = requestAnimationFrame(tick);

  const toMj = (obj) => {           // three object -> MuJoCo world pose [x,y,z,qw,qx,qy,qz]
    const m = world.root.matrixWorld.clone().invert().multiply(obj.matrixWorld);
    const p = new THREE.Vector3(), q = new THREE.Quaternion(), sc = new THREE.Vector3(); m.decompose(p, q, sc);
    return [p.x, p.y, p.z, q.w, q.x, q.y, q.z];
  };

  // ---------------------------------------------------------------- public handle
  const handle = {
    pushPose(f) { playout.pushPose(f); },
    pushTelem(f) { playout.pushTelem(f); },
    pushEvent(e) { playout.pushEvent(e); },
    setCamera(name) {
      if (name === 'cinematic_failover') { camMode = 'cinematic_failover'; triggerFailoverShot(performance.now() / 1000); return true; }
      if (builtin.includes(name) || camDefs.has(name)) {
        if (name === 'orbit') { orbitCam.position.copy(rig.pos); controls.target.copy(focus); controls.update(); }
        camMode = name; failoverShot = null; return true;
      }
      return false;
    },
    cameras() { return [...camDefs.keys(), ...builtin]; },
    setSplit(b) { split = !!b; size = { w: 0, h: 0 }; resize(); },
    setOverlay(name, on) {     // 'labels' toggles in-world annotations; mandatory §1.6 labels always stay
      if (!['envelopes', 'zones', 'ghost', 'forces', 'xray', 'labels', 'trails'].includes(name)) return false;
      pendingOverlay[name] = !!on; if (vfx) vfx.setOverlay(name, on);
      if (name === 'labels') overlay.phaseOn = !!on;
      return true;
    },
    setReplay(r) { playout.setReplay(r && r.run_id ? r : null); if (vfx) { vfx.trails.P.clear(); vfx.trails.U.clear(); } },
    seek(t) { playout.seek(t); },
    setQuality(q) { if (QUALITY[q]) { quality = q; size = { w: 0, h: 0 }; resize(); } },
    info() {
      const mean = fpsHist.length ? fpsHist.reduce((a, b) => a + b, 0) / fpsHist.length : 0;
      return { gpu: probe.gpu, renderer: probe.renderer, vendor: probe.vendor, fps: mean > 0 ? 1 / mean : 0, quality,
               drawCalls: renderer.info.render.calls, triangles: renderer.info.render.triangles, split, camera: camMode,
               envSource, assetErrors: [...world.errors], framesRendered: frames, playoutDelayS: PLAYOUT_DELAY_S,
               twinsReady: !!kin, jointAxes: kin ? kin.joints.map((J) => ({ body: J.body, axis: J.axis.toArray(), source: J.axisSource })) : [],
               version: VERSION, size: { ...size } };
    },
    screenshot() {
      renderOnce(0);
      return new Promise((res) => canvas.toBlob((b) => res(b), 'image/png'));
    },
    dispose() {
      disposed = true; cancelAnimationFrame(raf); ro.disconnect(); controls.dispose();
      for (const k of ['P', 'U']) composers[k]?.dispose?.();
      scene.traverse((o) => { o.geometry?.dispose?.(); if (o.material) [].concat(o.material).forEach((m) => m.dispose?.()); });
      pmrem.dispose(); renderer.dispose(); overlay.dispose(); canvas.remove();
    },
    // Test / evidence hooks (no side effects on live playback unless called).
    _debug: {
      displayedBodies(tw) { const o = {}; for (const [n, g] of twins[tw].bodies) o[n] = toMj(g); return o; },
      displayedHumans() { const o = {}; for (const [n, g] of Object.entries(humans)) o[n] = toMj(g); return o; },
      setPlayoutTime(t) { playout.forcedT = t; },
      pause(b) { paused = !!b; },
      renderNow() { renderOnce(0); },
      playout() { return { now: playout.now(), frames: playout.poses.length, telem: playout.telem.length,
                           first: playout.poses[0]?.t ?? null, last: playout.poses.at(-1)?.t ?? null, resets: playout.resets }; },
      lastSample() { return lastSample ? { t: lastSample.t, held: lastSample.held } : null; },
      vfxState() {
        if (!vfx) return null;
        return { ghost: vfx.ghost.visible, zones: vfx.zones.visible, ripples: vfx.ripples.length, beams: vfx.beams.length,
                 arrowP: vfx.arrows.P.visible, arrowU: vfx.arrows.U.visible, headBubble: vfx.headBubble.visible,
                 sep: vfx.sepLabel.visible, wd: vfx.wdRing.visible, role: vfx.role, epoch: vfx.epoch, pids: { ...vfx.pids },
                 clampGlow: vfx.jfx.P.map((a) => a.userData.glow.material.opacity > 0.05),
                 brake: vfx.jfx.P.map((a) => a.userData.brake.material.opacity > 0.05),
                 lock: overlay.views.P.lock.style.display === 'block', inject: overlay.inject.textContent,
                 state: lastTelem?.qnx?.state ?? null };
      },
    },
  };
  return handle;
}
