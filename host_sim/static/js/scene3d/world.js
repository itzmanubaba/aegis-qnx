// Manifest (aegis.world.manifest.v1, contract §5.7) -> three.js scene graph.
// Everything lives under `root`, which is rotated so that MuJoCo's Z-up world frame W maps onto three.js Y-up.
// Inside root all positions/quaternions are MuJoCo values ([w,x,y,z] converted once to three's x,y,z,w).
import * as THREE from './vendor/three/three.module.js';
import { GLTFLoader } from './vendor/three/addons/loaders/GLTFLoader.js';
import { vinylTexture, vinylRoughness, paintTexture, ceilingTexture, VitalsScreen, UltrasoundScreen } from './textures.js';

export const LAYER = { SHARED: 0, P: 1, U: 2, VFX_P: 3, VFX_U: 4, VFX_BOTH: 5 };

export function setPoseFromArray(obj, p) {        // p = [x,y,z,qw,qx,qy,qz]
  obj.position.set(p[0], p[1], p[2]); obj.quaternion.set(p[4], p[5], p[6], p[3]);
}
export function quatFromWxyz(q) { return new THREE.Quaternion(q[1], q[2], q[3], q[0]); }

function srgbColor(rgba) { const c = new THREE.Color(); c.setRGB(rgba[0], rgba[1], rgba[2], THREE.SRGBColorSpace); return c; }

export function setLayerDeep(obj, layer) { obj.traverse((o) => o.layers.set(layer)); }

class MaterialLibrary {
  constructor(manifest, quality) {
    this.defs = manifest.materials || {}; this.cache = new Map(); this.quality = quality;
    this.screens = [];
  }

  _kind(name, rgba) {
    const n = (name || '').toLowerCase();
    if (/floor/.test(n)) return 'floor';
    if (/ceiling/.test(n)) return 'ceiling';
    if (/wall/.test(n)) return 'wall';
    if (/monitor.*screen|screen.*monitor/.test(n)) return 'vitals';
    if (/us_?screen|ultrasound/.test(n)) return 'us';
    if (/screen/.test(n)) return 'vitals';
    if (/skin/.test(n)) return 'skin';
    if (/gown|sheet|scrub|blanket|mattress|curtain/.test(n)) return 'fabric';
    if (/steel|chrome|metal/.test(n)) return 'metal';
    if (/gen3|robot|shell|probe/.test(n)) return 'shell';
    return 'generic';
  }

  // geomSize lets textured materials get a physically sized repeat.
  get(name, rgba, emissionFallback = 0, geomSize = null) {
    const def = name ? this.defs[name] : null;
    const col = (def?.rgba || rgba || [0.7, 0.7, 0.7, 1]);
    const kind = this._kind(name, col);
    const key = `${name}|${col.join(',')}|${kind === 'floor' || kind === 'wall' || kind === 'ceiling' ? geomSize?.join(',') : ''}`;
    if (this.cache.has(key)) return this.cache.get(key);
    const metal = def?.metallic ?? 0, rough = def?.roughness ?? 0.6, emis = def?.emission ?? emissionFallback;
    let m;
    const color = srgbColor(col);
    switch (kind) {
      case 'floor': {
        m = new THREE.MeshPhysicalMaterial({ map: vinylTexture(col), roughnessMap: vinylRoughness(), roughness: 0.55,
                                             metalness: 0, clearcoat: 0.35, clearcoatRoughness: 0.25 });
        const rx = (geomSize?.[0] || 2.5) / 0.75, ry = (geomSize?.[1] || 2.25) / 0.75;
        m.map.repeat.set(rx, ry); m.roughnessMap.repeat.set(rx, ry); break;
      }
      case 'wall': m = new THREE.MeshStandardMaterial({ map: paintTexture(col), roughness: 0.92 }); break;
      case 'ceiling': {
        m = new THREE.MeshStandardMaterial({ map: ceilingTexture(), roughness: 0.95 });
        m.map.repeat.set((geomSize?.[0] || 2.5) / 0.6, (geomSize?.[1] || 2.25) / 0.6); break;
      }
      case 'vitals': {
        const s = new VitalsScreen(); this.screens.push(s);
        m = new THREE.MeshStandardMaterial({ color: 0x000000, emissive: 0xffffff, emissiveMap: s.tex, emissiveIntensity: 1.6, roughness: 0.2 });
        break;
      }
      case 'us': {
        const s = new UltrasoundScreen(); this.screens.push(s); this.usScreen = s;
        m = new THREE.MeshStandardMaterial({ color: 0x000000, emissive: 0xffffff, emissiveMap: s.tex, emissiveIntensity: 1.3, roughness: 0.2 });
        break;
      }
      case 'skin':
        m = new THREE.MeshPhysicalMaterial({ color, roughness: 0.55, metalness: 0, sheen: 0.6, sheenRoughness: 0.5,
                                             sheenColor: new THREE.Color(1.0, 0.75, 0.65), clearcoat: 0.08 });
        break;
      case 'fabric':
        m = new THREE.MeshPhysicalMaterial({ color, roughness: 0.9, metalness: 0, sheen: 1.0, sheenRoughness: 0.8,
                                             sheenColor: color.clone().multiplyScalar(1.2) });
        break;
      case 'metal': m = new THREE.MeshStandardMaterial({ color, metalness: Math.max(0.85, metal), roughness: Math.min(0.3, rough) }); break;
      case 'shell':
        m = new THREE.MeshPhysicalMaterial({ color, metalness: Math.min(metal, 0.2), roughness: Math.min(rough, 0.38),
                                             clearcoat: 0.6, clearcoatRoughness: 0.2 });
        break;
      default: m = new THREE.MeshStandardMaterial({ color, metalness: metal, roughness: rough });
    }
    if (emis > 0 && kind !== 'vitals' && kind !== 'us') { m.emissive = color.clone(); m.emissiveIntensity = emis * 2; }
    if (col[3] < 0.999) { m.transparent = true; m.opacity = col[3]; m.depthWrite = false; }
    m.name = name || 'rgba';
    m.userData.kind = kind;
    this.cache.set(key, m);
    return m;
  }

  update(t, usContact) { for (const s of this.screens) s.update(t, usContact); }
}

function primitiveGeometry(g) {
  const s = g.size || [0, 0, 0];
  let geo;
  switch (g.type) {
    case 'plane': {
      const w = s[0] > 0 ? 2 * s[0] : 30, h = s[1] > 0 ? 2 * s[1] : 30;
      geo = new THREE.PlaneGeometry(w, h); break;
    }
    case 'sphere': geo = new THREE.SphereGeometry(s[0], 40, 24); break;
    case 'ellipsoid': geo = new THREE.SphereGeometry(1, 40, 24); geo.scale(s[0], s[1], s[2]); break;
    case 'capsule': geo = new THREE.CapsuleGeometry(s[0], 2 * s[1], 10, 28); geo.rotateX(Math.PI / 2); break;
    case 'cylinder': geo = new THREE.CylinderGeometry(s[0], s[0], 2 * s[1], 36); geo.rotateX(Math.PI / 2); break;
    case 'box': geo = new THREE.BoxGeometry(2 * s[0], 2 * s[1], 2 * s[2]); break;
    default: return null;
  }
  return geo;
}

export function resolveAssetUrl(url, assetBase) {
  if (!url) return null;
  const base = assetBase.endsWith('/') ? assetBase : assetBase + '/';
  if (url.startsWith('/static/assets/')) return base + url.slice('/static/assets/'.length);
  if (/^[a-z]+:/i.test(url) || url.startsWith('//')) return null;   // never leave the origin
  return url;
}

async function loadMeshes(manifest, assetBase) {
  const urls = new Set();
  for (const b of manifest.bodies || []) for (const g of b.geoms || []) if (g.type === 'mesh' && g.mesh_url) urls.add(g.mesh_url);
  const loader = new GLTFLoader(), out = new Map(), errors = [];
  await Promise.all([...urls].map(async (u) => {
    const r = resolveAssetUrl(u, assetBase);
    if (!r) { errors.push(`refused off-origin mesh url ${u}`); return; }
    try {
      const gltf = await loader.loadAsync(r);
      let geo = null;
      gltf.scene.traverse((o) => { if (!geo && o.isMesh) { geo = o.geometry; geo.applyMatrix4(o.matrixWorld); } });
      if (!geo) throw new Error('no mesh in glb');
      if (!geo.attributes.normal) geo.computeVertexNormals();
      out.set(u, geo);
    } catch (e) { errors.push(`mesh ${u}: ${e.message || e}`); }
  }));
  return { meshes: out, errors };
}

// Integrator: small procedural scene meshes (no .glb) arrive inline from the world manifest as unrolled triangles
// (+ UVs) in the compiled mesh frame. Cached per geom object.
const inlineCache = new WeakMap();
function inlineGeometry(m) {
  if (!m || !Array.isArray(m.pos) || m.pos.length < 9 || m.pos.length % 9) return null;
  if (inlineCache.has(m)) return inlineCache.get(m);
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.Float32BufferAttribute(m.pos, 3));
  if (Array.isArray(m.uv) && m.uv.length * 3 === m.pos.length * 2) {
    // MuJoCo texcoords have v pointing down the image; three.js samples with v up (flipY textures)
    geo.setAttribute('uv', new THREE.Float32BufferAttribute(m.uv.map((x, i) => (i % 2 ? 1 - x : x)), 2));
  }
  geo.computeVertexNormals();
  inlineCache.set(m, geo);
  return geo;
}

function makeGeomMesh(g, mats, meshes) {
  if ((g.group ?? 0) >= 3) return null;              // MuJoCo default hides groups >= 3 (collision)
  if (g.rgba && g.rgba[3] === 0) return null;
  let geo;
  if (g.type === 'mesh') {
    geo = g.mesh_url ? meshes.get(g.mesh_url) : inlineGeometry(g.mesh_inline);
    if (!geo) return null;
  } else geo = primitiveGeometry(g);
  if (!geo) return null;
  const mat = mats.get(g.material, g.rgba, 0, g.type === 'box' || g.type === 'plane' ? g.size : null);
  const kind = mat.userData.kind;
  // Boxes used as walls/ceilings: map texture repeat to the visible face size.
  const mesh = new THREE.Mesh(geo, mat);
  mesh.name = g.name;
  mesh.position.set(...(g.pos || [0, 0, 0]));
  if (g.quat) mesh.quaternion.copy(quatFromWxyz(g.quat));
  const big = kind === 'floor' || kind === 'wall' || kind === 'ceiling';
  mesh.castShadow = !big && g.type !== 'plane';
  mesh.receiveShadow = true;
  mesh.userData.geom = g;
  return mesh;
}

export async function buildWorld(manifest, { assetBase, quality }) {
  const root = new THREE.Group(); root.name = 'mujoco_world'; root.rotation.x = -Math.PI / 2;
  const mats = new MaterialLibrary(manifest, quality);
  const { meshes, errors } = await loadMeshes(manifest, assetBase);
  const byName = new Map((manifest.bodies || []).map((b) => [b.name, b]));
  const worldPose = new Map();                 // static body name -> Matrix4 (MuJoCo world)
  const local = new Map();                     // body name -> Matrix4 (relative to parent)
  for (const b of manifest.bodies || []) {
    const m = new THREE.Matrix4().compose(new THREE.Vector3(...(b.pos || [0, 0, 0])),
                                          quatFromWxyz(b.quat || [1, 0, 0, 0]), new THREE.Vector3(1, 1, 1));
    local.set(b.name, m);
  }
  const worldOf = (name) => {
    if (worldPose.has(name)) return worldPose.get(name);
    const b = byName.get(name); if (!b) return new THREE.Matrix4();
    const m = b.parent && b.parent !== name ? worldOf(b.parent).clone().multiply(local.get(name)) : local.get(name).clone();
    worldPose.set(name, m); return m;
  };
  const templates = new Map();               // moving body name -> Group (geoms in body frame)
  const staticGroup = new THREE.Group(); staticGroup.name = 'static'; root.add(staticGroup);
  for (const b of manifest.bodies || []) {
    const grp = new THREE.Group(); grp.name = b.name;
    for (const g of b.geoms || []) { const m = makeGeomMesh(g, mats, meshes); if (m) grp.add(m); }
    if (b.static) {
      if (!grp.children.length) continue;
      worldOf(b.name).decompose(grp.position, grp.quaternion, grp.scale);
      staticGroup.add(grp);
    } else {
      templates.set(b.name, grp);
    }
  }
  // Lights from the manifest (spots, shadow-casting) — strengths tuned for the PBR pipeline.
  const lights = new THREE.Group(); lights.name = 'lights'; root.add(lights);
  let nShadow = 0;
  // Integrator: the tuned 2.2 per spot assumed the synthetic fixture's few lights; the real ICU bay manifest has 8
  // spots (no distance decay), which washed the whole view out to white. Keep the total budget of ~3 spots.
  const nL = (manifest.lights || []).length;
  const spotI = 2.2 * Math.min(1, 3 / Math.max(1, nL));
  for (const L of manifest.lights || []) {
    const s = new THREE.SpotLight(new THREE.Color(...(L.diffuse || [1, 1, 1])), spotI, 0, Math.PI / 3.2, 0.65, 0.0);
    s.position.set(...L.pos);
    const d = L.dir || [0, 0, -1];
    s.target.position.set(L.pos[0] + d[0], L.pos[1] + d[1], L.pos[2] + d[2]);
    if (L.castshadow && nShadow < 2 && quality !== 'low') {
      s.castShadow = true; nShadow++;
      const ms = quality === 'high' ? 2048 : 1024; s.shadow.mapSize.set(ms, ms);
      s.shadow.bias = -0.0002; s.shadow.normalBias = 0.02; s.shadow.radius = 4; s.shadow.camera.near = 0.3; s.shadow.camera.far = 5;
    }
    lights.add(s, s.target);
  }
  // Sky/ground fill (the HDRI adds image-based light in index.js).
  const hemi = new THREE.HemisphereLight(0xe8f0ff, 0x6b6660, 0.3); hemi.position.set(0, 0, 3); lights.add(hemi);
  const key = new THREE.DirectionalLight(0xfff3e6, 0.9); key.position.set(1.8, -1.2, 2.6); key.target.position.set(0, -0.2, 0.8);
  if (quality !== 'low') {
    key.castShadow = true; const ms = quality === 'high' ? 2048 : 1024; key.shadow.mapSize.set(ms, ms);
    const c = key.shadow.camera; c.left = -2.2; c.right = 2.2; c.top = 2.2; c.bottom = -2.2; c.near = 0.5; c.far = 7;
    key.shadow.bias = -0.0003; key.shadow.normalBias = 0.02; key.shadow.radius = 5; key.shadow.blurSamples = 16;
  }
  lights.add(key, key.target);
  // Decorative ceiling LED panels (emissive; give the bloom pass something real-looking). Not in the physics.
  const ceil = (manifest.bodies || []).flatMap((b) => b.geoms || []).find((g) => /ceiling/.test(g.name || ''));
  if (ceil) {
    const z = (ceil.pos?.[2] ?? 2.8) - (ceil.size?.[2] ?? 0.03) - 0.004;
    const pm = new THREE.MeshStandardMaterial({ color: 0x000000, emissive: 0xf4f8ff, emissiveIntensity: 2.2 });
    for (const [x, y] of [[-1.2, 0.9], [1.2, 0.9], [-1.2, -0.9], [1.2, -0.9]]) {
      const p = new THREE.Mesh(new THREE.PlaneGeometry(0.6, 0.6), pm); p.position.set(x, y, z); p.rotation.x = Math.PI;
      staticGroup.add(p);
    }
  }
  staticGroup.traverse((o) => o.layers.set(LAYER.SHARED));
  return { root, mats, templates, worldOf, local, byName, errors, staticGroup };
}

// Translucent "AI intent" ghost material (fresnel rim, additive).
export function ghostMaterial(color = 0x38d7ff) {
  return new THREE.ShaderMaterial({
    uniforms: { uColor: { value: new THREE.Color(color) }, uAlpha: { value: 0.55 } },
    vertexShader: `varying vec3 vN; varying vec3 vV;
      void main(){ vec4 mv = modelViewMatrix*vec4(position,1.0); vN = normalize(normalMatrix*normal); vV = normalize(-mv.xyz);
      gl_Position = projectionMatrix*mv; }`,
    fragmentShader: `uniform vec3 uColor; uniform float uAlpha; varying vec3 vN; varying vec3 vV;
      void main(){ float f = pow(1.0-abs(dot(normalize(vN),normalize(vV))), 2.2);
      gl_FragColor = vec4(uColor*(0.25+1.6*f), uAlpha*(0.12+0.88*f)); }`,
    transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
  });
}
