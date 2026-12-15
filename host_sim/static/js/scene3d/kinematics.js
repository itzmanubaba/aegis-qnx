// Joint bookkeeping from the manifest + pose frames (manifest-only; no robot JSON needed).
//
// Joint j drives the j-th moving robot body in manifest (MuJoCo, depth-first) order, unless the manifest body
// carries an explicit `joint: {name, axis, pos}` (requested from scenarios; used when present).
// The hinge axis (child body frame) defaults to MuJoCo's default (0,0,1) and is re-estimated from streamed poses
// when a body is visibly rotated (|q| > 0.15 rad), which also covers robots whose joints use another axis.
import * as THREE from './vendor/three/three.module.js';
import { quatFromWxyz } from './world.js';

const _qa = new THREE.Quaternion(), _qb = new THREE.Quaternion(), _qc = new THREE.Quaternion();

export class Kinematics {
  constructor(manifest, robotBodies, worldOf) {
    this.manifest = manifest; this.worldOf = worldOf;
    const byName = new Map(manifest.bodies.map((b) => [b.name, b]));
    this.byName = byName;
    this.bodies = robotBodies;                                  // ordered moving robot body names
    const n = manifest.robot?.n ?? 0;
    this.n = n;
    const explicit = robotBodies.filter((b) => byName.get(b)?.joint);
    const jointBodies = explicit.length >= n ? explicit.slice(0, n) : robotBodies.slice(0, n);
    this.joints = jointBodies.map((name, j) => {
      const b = byName.get(name);
      const ax = b.joint?.axis ? new THREE.Vector3(...b.joint.axis).normalize() : new THREE.Vector3(0, 0, 1);
      return {
        j: b.joint?.qposadr ?? j, body: name, parent: b.parent, axis: ax, axisSource: b.joint?.axis ? 'manifest' : 'default(0,0,1)',
        jpos: new THREE.Vector3(...(b.joint?.pos || [0, 0, 0])),
        localPos: new THREE.Vector3(...(b.pos || [0, 0, 0])), localQuat: quatFromWxyz(b.quat || [1, 0, 0, 0]),
        votes: 0, qmin: manifest.robot?.q_min?.[j] ?? -Math.PI, qmax: manifest.robot?.q_max?.[j] ?? Math.PI,
        qhmin: manifest.robot?.q_hard_min?.[j] ?? null, qhmax: manifest.robot?.q_hard_max?.[j] ?? null,
      };
    });
    this.jointOfBody = new Map(this.joints.map((J) => [J.body, J]));
  }

  // Parent world quaternion/position for a body of a twin (moving parent from the frame, static from manifest).
  parentWorld(J, twinBodies, outPos, outQuat) {
    const p = twinBodies?.[J.parent];
    if (p) { outPos.set(p[0], p[1], p[2]); outQuat.set(p[4], p[5], p[6], p[3]); return; }
    const m = this.worldOf(J.parent); const s = new THREE.Vector3();
    m.decompose(outPos, outQuat, s);
  }

  // Refine hinge axes from a pose frame twin {q, bodies}.
  learn(tw) {
    if (!tw?.q || !tw.bodies) return;
    const pp = new THREE.Vector3();
    for (const J of this.joints) {
      if (J.axisSource === 'manifest') continue;
      const q = tw.q[J.j]; const c = tw.bodies[J.body];
      if (q == null || !c || Math.abs(q) < 0.15 || Math.abs(q) > Math.PI - 0.15) continue;
      this.parentWorld(J, tw.bodies, pp, _qa);
      _qb.set(c[4], c[5], c[6], c[3]);
      // D = Lq^-1 * Pq^-1 * Cq = rotation about the joint axis by q
      _qc.copy(J.localQuat).invert().multiply(_qa.clone().invert()).multiply(_qb);
      const s = Math.sqrt(Math.max(0, 1 - _qc.w * _qc.w)); if (s < 1e-6) continue;
      let ang = 2 * Math.acos(Math.min(1, Math.max(-1, _qc.w)));
      const ax = new THREE.Vector3(_qc.x / s, _qc.y / s, _qc.z / s);
      if (ang > Math.PI) { ang = 2 * Math.PI - ang; ax.negate(); }
      if (Math.abs(Math.abs(ang) - Math.abs(q)) > 0.05) continue;
      if (Math.sign(q) < 0) ax.negate();
      if (J.votes === 0) J.axis.copy(ax); else J.axis.lerp(ax, 0.1).normalize();
      J.votes++; J.axisSource = 'estimated from poses';
    }
  }

  // Forward kinematics of a hypothetical q (ghost): returns {body: [x,y,z,qw,qx,qy,qz]} for every robot body.
  fk(qv, refBodies) {
    const out = {}; const pos = new THREE.Vector3(), quat = new THREE.Quaternion(), rot = new THREE.Quaternion();
    for (const name of this.bodies) {
      const b = this.byName.get(name);
      const pb = out[b.parent] || refBodies?.[b.parent];
      if (pb) { pos.set(pb[0], pb[1], pb[2]); quat.set(pb[4], pb[5], pb[6], pb[3]); }
      else { const m = this.worldOf(b.parent); m.decompose(pos, quat, new THREE.Vector3()); }
      const lp = new THREE.Vector3(...(b.pos || [0, 0, 0])).applyQuaternion(quat);
      pos.add(lp); quat.multiply(quatFromWxyz(b.quat || [1, 0, 0, 0]));
      const J = this.jointOfBody.get(name);
      if (J && qv[J.j] != null) {
        rot.setFromAxisAngle(J.axis, qv[J.j]);
        if (J.jpos.lengthSq() > 0) {          // rotation about an offset joint origin
          const off = J.jpos.clone().applyQuaternion(quat);
          pos.add(off); quat.multiply(rot); pos.sub(J.jpos.clone().applyQuaternion(quat));
        } else quat.multiply(rot);
      }
      out[name] = [pos.x, pos.y, pos.z, quat.w, quat.x, quat.y, quat.z];
    }
    return out;
  }
}
